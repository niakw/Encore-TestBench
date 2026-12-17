#!/usr/bin/env python3
"""Guest readiness and conditional Linux runtime qualification. Never build PS5."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import hashlib
import io
import shutil
import zipfile
from game_input import inspect_release
from game_pool import select_scope_games
import urllib.request
import urllib.error
from urllib.parse import urlparse
from bench import provenance, git
from host_runtime import qualify, observe_game, observe_vulkan_frame, BUILD_ID, FIXTURE_ID, EXEFS_ID

ROOT = Path(__file__).resolve().parent

def guest_suite_status(data, games, focused):
    """Report the same strict guest qualification as the process exit code.

    Targeted runs require their exact input and actual game renderer receipts;
    the independent ExeFS gate is required only in full campaigns. Optional
    out-of-scope witnesses must never convert a proven targeted PASS to FAIL.
    """
    cases = data.get("cases", [])
    if not isinstance(cases, list) or not all(isinstance(c, dict) for c in cases):
        return "FAIL"
    ids = [c.get("id") for c in cases]
    if any(not isinstance(ident, str) or not ident for ident in ids) or (
        len(ids) != len(set(ids))
    ):
        return "FAIL"
    status = {c["id"]: c.get("status") for c in cases}
    if any(v in ("FAIL", "TIMEOUT") for v in status.values()):
        return "FAIL"
    if data.get("error") or data.get("build") == "FAIL":
        return "FAIL"
    game_ids = [g.get("id") for g in games]
    if not game_ids or any(not isinstance(i, str) or not i for i in game_ids) or (
        len(game_ids) != len(set(game_ids))
    ):
        return "BLOCKED"
    required = {BUILD_ID, FIXTURE_ID}
    for ident in game_ids:
        required.add(ident)
        required.add(ident + "-input")
    if not focused:
        required.add(EXEFS_ID)
    if data.get("build") != "PASS" or not data.get("source_pair") or (
        any(status.get(ident) != "PASS" for ident in required)
    ):
        return "BLOCKED"
    return "PASS"


def api(path):
    req = urllib.request.Request("https://api.github.com/" + path,
                                 headers={"Accept": "application/vnd.github+json",
                                          "User-Agent": "Encore-TestBench"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)

# Public, BSD-licensed game data, pinned independently of the Doom executable.
# Read exactly one bounded ZIP member; never extract an archive into the SD tree.
def fetch_pinned(url, size, sha256):
    req = urllib.request.Request(url, headers={"User-Agent": "Encore-TestBench"})
    with urllib.request.urlopen(req, timeout=60) as response:
        payload = response.read(size + 1)
    if len(payload) != size or hashlib.sha256(payload).hexdigest() != sha256:
        raise ValueError("Pinned public asset size or digest mismatch")
    return payload

def prepare_doom_assets(folder):
    archive = fetch_pinned(
        "https://github.com/freedoom/freedoom/releases/download/v0.13.0/freedoom-0.13.0.zip",
        24143781, "3f9b264f3e3ce503b4fb7f6bdcb1f419d93c7b546f4df3e874dd878db9688f59")
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        member = bundle.getinfo("freedoom-0.13.0/freedoom1.wad")
        if not 12 <= member.file_size <= 64 * 1024 * 1024:
            raise ValueError("Unexpected Freedoom IWAD size")
        with bundle.open(member) as stream:
            wad = stream.read(member.file_size + 1)
    if len(wad) != member.file_size or wad[:4] != b"IWAD":
        raise ValueError("Invalid Freedoom IWAD header or size")
    folder.mkdir()
    (folder / "freedoom1.wad").write_bytes(wad)
    base = "https://github.com/kurumuz/chocolate-doom-nx/releases/download/20261114/"
    for name, size, digest in (
        ("default.cfg", 1523, "cb01c927e4addc28618ecb910b6042553e798030875f033a209e373d2fcb7dcb"),
        ("chocolate-doom.cfg", 4377, "a56a72e929bc435cbcc5b31dc1b012db39b4bc70f3387c88d9551e59551eefb3"),
    ):
        (folder / name).write_bytes(fetch_pinned(base + name, size, digest))
    return hashlib.sha256(wad).hexdigest()


def prepare_sidecar_assets(game, folder):
    """Unpack only a publisher-pinned game-data ZIP, preserving its SD layout.

    The official game NRO is verified separately and never provided by the
    sidecar. Reject unsafe paths, symlinks, duplicate/colliding names and
    unbounded expansion before copying to any guest-visible staging tree.
    """
    sidecar = game["asset_sidecar"]
    name = sidecar["folder"]
    nro_name = sidecar["nro_filename"]
    if (not isinstance(name, str) or not name or
            not name.replace("-", "").replace("_", "").isalnum() or
            not isinstance(nro_name, str) or not nro_name.endswith(".nro")
            or "/" in nro_name or "\\" in nro_name):
        raise ValueError("Invalid pinned sidecar folder or NRO filename")
    payload = fetch_pinned(sidecar["url"], sidecar["size"], sidecar["sha256"])
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        files = []
        seen = set()
        total = 0
        for member in archive.infolist():
            pathname = member.filename
            parts = PurePosixPath(pathname).parts
            mode = stat.S_IFMT(member.external_attr >> 16)
            if (not pathname or pathname.startswith("/") or
                    "\\" in pathname or ":" in pathname or
                    any(p in (".", "..") for p in parts) or
                    len(pathname) > 240 or mode not in
                    (0, stat.S_IFDIR, stat.S_IFREG)):
                raise ValueError("Unsafe game sidecar ZIP member")
            if member.is_dir():
                continue
            if (len(parts) < 2 or parts[0] != name or
                    parts[-1].lower().endswith(".nro") or
                    member.file_size > 32 * 1024 * 1024 or
                    (member.compress_size == 0 and member.file_size != 0)):
                raise ValueError("Invalid game data member or NRO in sidecar")
            canonical = pathname.casefold()
            if canonical in seen:
                raise ValueError("Casefold collision in game sidecar")
            seen.add(canonical)
            total += member.file_size
            if total > 64 * 1024 * 1024 or len(files) >= 4096:
                raise ValueError("Game data ZIP expansion exceeds budget")
            files.append((member, parts))
        if not files:
            raise ValueError("Empty game data ZIP")
        # No writes are made before the whole sidecar path/type inventory
        # has been validated. Files are staged in an isolated temporary tree.
        for member, parts in files:
            destination = folder.joinpath(*parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as stream:
                raw = stream.read(member.file_size + 1)
            if len(raw) != member.file_size:
                raise ValueError("Truncated game data member")
            destination.write_bytes(raw)
    return hashlib.sha256(payload).hexdigest()


def prepare_external_game_asset(asset, folder):
    """Stage only one SHA-pinned external shareware/IWAD member into guest SD."""
    target = asset["target"]
    parts = PurePosixPath(target).parts
    if (not isinstance(target, str) or "\\" in target or ":" in target
            or len(parts) < 2 or parts[0] != "switch"
            or any(p in (".", "..") for p in parts)
            or parts[-1].lower().endswith(".nro")):
        raise ValueError("Invalid external game-data target")
    raw_archive = fetch_pinned(asset["url"], asset["size"], asset["sha256"])
    if (asset.get("source_md5") and
            hashlib.md5(raw_archive).hexdigest() != asset["source_md5"]):
        raise ValueError("External shareware publisher MD5 mismatch")
    if asset.get("member") is None:
        # Official shareware releases can provide the MPQ/WAD directly rather
        # than inside ZIP. Still bound the size, independently pin its digest,
        # and verify the magic before exposing it to guest SD.
        raw = raw_archive
        member_size = len(raw)
        if (asset.get("member_size") is not None
                and member_size != asset["member_size"]):
            raise ValueError("Direct shareware asset size mismatch")
    else:
        with zipfile.ZipFile(io.BytesIO(raw_archive)) as bundle:
            matches = [z for z in bundle.infolist() if z.filename == asset["member"]]
            if len(matches) != 1:
                raise ValueError("External game-data member missing or duplicated")
            member = matches[0]
            member_size = member.file_size
            if (member.is_dir() or stat.S_IFMT(member.external_attr >> 16)
                    not in (0, stat.S_IFREG)
                    or (asset.get("member_size") is not None
                        and member_size != asset["member_size"])):
                raise ValueError("Unexpected external game-data member geometry")
            with bundle.open(member) as stream:
                raw = stream.read(member_size + 1)
    if not 12 <= member_size <= 64 * 1024 * 1024:
        raise ValueError("Unexpected external game-data member geometry")
    if (len(raw) != member_size or
            hashlib.sha256(raw).hexdigest() != asset["member_sha256"]):
        raise ValueError("External game-data member SHA-256 mismatch")
    if raw[:4] != asset["magic"].encode("ascii"):
        raise ValueError("External game-data magic mismatch")
    destination = folder.joinpath(*parts)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    return hashlib.sha256(raw_archive).hexdigest(), hashlib.sha256(raw).hexdigest()


def stage_verified_external_sd_nro(game, item, retained_root):
    """Prepare a pinned public data file beside a separately pinned SD NRO.

    Unlike a mock, the returned setup feeds the real Linux guest runtime.
    This is data-driven for any new NS2 homebrew with a declared SD location,
    and never rewrites guest bytes or creates per-title emulator exceptions.
    """
    relative = game.get("nro_sd_target")
    if (not isinstance(relative, str) or not relative
            or "\\" in relative or ":" in relative
            or relative.startswith("/")
            or PurePosixPath(relative).parts[0] != "switch"
            or any(p in (".", "..") for p in PurePosixPath(relative).parts)
            or not relative.lower().endswith(".nro")):
        raise ValueError("Invalid pinned guest NRO SD destination")
    asset = game["asset_external"]
    if relative.casefold() == asset["target"].casefold():
        raise ValueError("Game data cannot replace its verified NRO")
    original = retained_root / (game["id"] + ".nro")
    if not original.is_file():
        raise ValueError("Verified original NRO missing from retained corpus")
    external_root = retained_root / (game["id"] + "-external")
    (item["asset_external_archive_sha256"],
     item["asset_external_member_sha256"]) = prepare_external_game_asset(
         asset, external_root)

    def stage(work):
        destination = work / "user/sdmc" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, destination)
        shutil.copytree(external_root, work / "user/sdmc", dirs_exist_ok=True)
        with destination.open("rb") as actual, original.open("rb") as verified:
            if (hashlib.file_digest(actual, "sha256").digest() !=
                    hashlib.file_digest(verified, "sha256").digest()):
                raise ValueError("Externally-staged NRO changed")
        return destination

    item["stage_contract"] = (
        "Publisher-pinned NRO copied to sdmc:/" + relative +
        "; independently SHA-pinned lawful shareware data at sdmc:/" +
        asset["target"] + "; authentic guest runtime, no PS5 claim")
    return stage


def ns1_direct_gameplay_args(game: dict, scope: str):
    """Use the original game's CLI to reach a real map, not a modified ROM."""
    if (game.get("generation") == "NS1" and game.get("id") == "ns1-quakespasmnx"
            and scope in ("ns1-after-splash", "p0-regression")):
        return "+map e1m1"
    return None


def ns2_host_input_plan(game: dict, scope: str):
    """Use one real host-input contract for both legacy and generic NS2 owners.

    NCES/Cave Story are handled by a specialized NRO staging branch. That path
    must not skip the same real PadRead/NPad gate as the generic NS2 branch.
    """
    if game.get("generation") != "NS2":
        raise ValueError("NS2 host input plan requires an NS2 guest")
    if scope == "p0-regression":
        return ("gameplay-late", True)
    after_title = scope == "ns2-after-splash"
    post_profile = game.get("post_title_input_profile")
    if post_profile not in (None, "gameplay"):
        raise ValueError("Unreviewed native post-title input profile")
    explicit = game["id"] == "ns2-buttonbreak" or game.get("host_input_probe") is True
    diagnostic_only = game["id"] == "ns2-cavestory"
    return (("gameplay-late" if post_profile == "gameplay" else "late")
            if after_title else (explicit or diagnostic_only),
            after_title or explicit)


def run_gpu_bounded(slot, fn, *args, **kwargs):
    """Only one GPU-heavy process per Linux runner; other title preparation may overlap."""
    with slot:
        return fn(*args, **kwargs)


def map_guest_games(games, run_one, workers=2):
    """Run independent verified titles with bounded CPU/GPU/disk residency.

    This is only scheduling: it changes neither the per-game loader path,
    nor the input/image oracle, nor the selection/retirement contract.
    """
    if type(workers) is not int or not 1<=workers<=2:
        raise ValueError("Unsafe game-pool runtime concurrency")
    results={}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures={pool.submit(run_one, game):game["id"] for game in games}
        for future in as_completed(futures):
            name=futures[future]
            try:
                results[name]=future.result()
            except (OSError,ValueError,KeyError,subprocess.SubprocessError) as exc:
                # A failure in one isolated guest must not delete the other
                # completed titles' evidence. Never convert it to PASS.
                results[name]=[
                    {"id":name,"status":"FAIL",
                     "reason":"Isolated title orchestration failed: "+str(exc)[:450]},
                    {"id":name+"-input","status":"BLOCKED",
                     "reason":"Isolated title orchestration aborted"}]
    return [results[game["id"]] for game in games]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--engine", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--host-report", type=Path)
    p.add_argument("--scope", choices=("full", "ns2-graphics", "ns2-vi2", "ns1-gdx", "ns1-graphics",
                                     "ns1-after-splash", "ns2-after-splash", "ns1-late-title",
                                     "ns1-pixelwheels", "p0-regression"), default="full")
    args = p.parse_args()
    focused = args.scope != "full"
    # The prior 30-second NS2 witness reached QueueBuffer only at its deadline.
    # Observe the first compositor transition within one bounded, uniform window.
    # Keep the independent NS1 control at 30 seconds; never relax the frame oracle.
    ns2_capture_timeout = 105 if args.scope == "p0-regression" else 90 if args.scope == "ns1-pixelwheels" else 60 if focused else 90
    # A reviewed bounded targeted PASS exits routine rotation. Full gameplay
    # graduation remains an independent, stricter claim; no 2048 exception.
    games = select_scope_games(ROOT, json.loads((ROOT / "games.json").read_text()),
                               scope=args.scope,
                               rotation=int(os.environ.get("GITHUB_RUN_NUMBER", "0")))
    engine, out = args.engine.resolve(), args.output.resolve()
    if out.is_relative_to(engine):
        p.error("output must be outside engine")
    out.mkdir(parents=True, exist_ok=True)
    data = {"schema": 1, "source_pair": None, "scope": args.scope, "profile": "post-input-progression" if args.scope in ("p0-regression", "ns1-pixelwheels") else "existing-artifact-readiness",
            "build": "NOT_TESTED", "cases": [], "status": "FAIL",
            "gpu_first_frame": "NOT_TESTED", "ns2_guest": "NOT_TESTED", "ps5_hardware": "NOT_TESTED"}
    try:
        data["source_pair"] = provenance(engine)
        remote = urlparse(git(engine, "remote", "get-url", "origin"))
        if remote.scheme != "https" or remote.hostname != "github.com":
            raise ValueError("expected public GitHub HTTPS engine origin")
        repo = remote.path.strip("/").removesuffix(".git")
        if len(repo.split("/")) != 2:
            raise ValueError("invalid origin")
        try:
            runs = api(f"repos/{repo}/actions/workflows/build-040-zbic.yml/runs?status=success&per_page=20")["workflow_runs"]
            native = next((r for r in runs if r["name"] == "Encore native build and package"), None)
            if native:
                artifacts = api(f"repos/{repo}/actions/runs/{native['id']}/artifacts")["artifacts"]
                data["existing_native_run"] = {"run_id":native["id"], "engine_sha":native["head_sha"],
                                              "artifacts":[{"id":a["id"],"name":a["name"],"expired":a["expired"]} for a in artifacts]}
                reason = f"Existing green native PS5 run {native['id']} ({native['head_sha']}) is not a Linux host executable. Source revision match={native['head_sha']==data['source_pair']['engine']}. No native PS5 rebuild permitted."
            else:
                reason = "No successful native package run found in returned history. No native PS5 rebuild permitted."
        except (OSError, ValueError, KeyError) as exc:
            reason = "Existing build lookup unavailable: " + str(exc) + ". Input recognition remains independent."
        data["native_lookup_note"] = reason
        qualify(engine, out, args.host_report, data, include_exefs=not focused)
        # Native package lookup is contextual evidence, not the cause of
        # a Linux compiler failure or of an unexecuted NRO.
        states = {c["id"]: c for c in data["cases"]}
        # No fixed baseline Vulkan case: each active NS1/NS2 game has its
        # own full renderer witness. Historical 2048 stays in the catalogue.
        base_data = dict(data)
        base_states = dict(states)
        gpu_slot = threading.BoundedSemaphore(1)
        def observe_vulkan_capped(*pos, **kw):
            if args.scope == "p0-regression":
                kw["sustained"] = True
            return run_gpu_bounded(gpu_slot, observe_vulkan_frame, *pos, **kw)
        def one_game(game):
            # Per-title report and assets are private. Two concurrent titles
            # cannot mutate each other's outcomes or SDL/guest environment.
            data = dict(base_data, cases=[])
            states = dict(base_states)
            # Authenticate and exercise one complete game at a time. Large
            # publisher archives are deleted immediately after that guest;
            # otherwise a now-uncapped pool fills runner disk before runtime.
            with tempfile.TemporaryDirectory(prefix="encore-verified-game-") as game_root:
                retained = SimpleNamespace(name=game_root)
                item = {"id": game["id"], "status": "BLOCKED", "reason": reason}
                data["cases"].append(item)
                # Pinned author release URLs, byte lengths and available publisher
                # digests are authoritative for input qualification. No REST request
                # per title; rate limiting cannot suppress these independent probes.
                check={"id":game["id"]+"-input","status":"BLOCKED","reason":"Input probe not completed"}
                try:
                    check["reason"]=inspect_release(engine,game,out/(check["id"]+".log"),
                                                    Path(retained.name)/(game["id"]+".nro"))
                    check["status"]="PASS"
                except urllib.error.URLError as exc:
                    check["status"]="BLOCKED"
                    check["reason"]="Release download unavailable: "+str(exc)
                except (OSError,ValueError,subprocess.SubprocessError) as exc:
                    check["status"]="FAIL"
                    check["reason"]=str(exc)
                if check["status"]!="PASS":
                    with (out/(check["id"]+".log")).open("a",encoding="utf-8") as log:
                        log.write("\nInput qualification: "+check["reason"]+"\n")
                data["cases"].append(check)
                states[game["id"]] = item
                states[game["id"] + "-input"] = check
                item = states[game["id"]]
                stage_archive = None
                if game.get("archive") == "zip":
                    def stage_archive(work, game_id=game["id"]):
                        prepared = Path(retained.name) / (game_id + "-archive-stage") / "sdmc"
                        source_nros = [p for p in prepared.rglob("*")
                                       if p.is_file() and p.suffix.lower() == ".nro"]
                        if len(source_nros) != 1:
                            raise ValueError("Qualified ZIP lost its unique NRO")
                        rel = source_nros[0].relative_to(prepared)
                        target = work / "user/sdmc"
                        shutil.copytree(prepared, target, dirs_exist_ok=True)
                        staged_nro = target / rel
                        if game_id == "ns1-nxengine":
                            # Only relocate the verified SD copy: the v2.6.5
                            # upstream Switch port stores data at /switch/nxengine.
                            expected = "switch/nxengine-evo/NXEngine-Evo-v2.6.5-Switch.nro"
                            if rel.as_posix() != expected:
                                raise ValueError("NXEngine original archive layout changed")
                            old_dir = target / "switch/nxengine-evo"
                            game_dir = target / "switch/nxengine"
                            if not old_dir.is_dir() or game_dir.exists():
                                raise ValueError("NXEngine staged SD directory conflict")
                            old_dir.rename(game_dir)
                            staged_nro = game_dir / rel.name
                        original_nro = Path(retained.name) / (game_id + ".nro")
                        with staged_nro.open("rb") as staged, original_nro.open("rb") as original:
                            if hashlib.file_digest(staged, "sha256").digest() != hashlib.file_digest(original, "sha256").digest():
                                raise ValueError("SD-staged NRO differs from authenticated release")
                        return staged_nro
                    item["stage_contract"] = (
                        "SHA-256-pinned official ZIP; one NRO and original game "
                        "data copied into the private virtual sdmc:/switch tree")
                    if game["id"] == "ns1-nxengine":
                        item["stage_contract"] += (
                            "; unmodified guest data relocated in private SD copy "
                            "to the upstream v2.6.5 sdmc:/switch/nxengine path")
                if data["build"] != "PASS":
                    item["reason"] = "Linux runtime unavailable: " + states[BUILD_ID]["reason"]
                elif states[FIXTURE_ID]["status"] != "PASS":
                    item["reason"] = "Base guest IPC fixture not qualified; corpus observation withheld"
                elif states[game["id"]+"-input"]["status"] != "PASS":
                    item["reason"] = "Verified release input unavailable"
                elif game["id"] == "ns2-doom":
                    # A screenshot from an incorrect process generation must
                    # never satisfy the NS2 graphical qualification.
                    assets = Path(retained.name) / "doom-assets"
                    try:
                        item["iwad_sha256"] = prepare_doom_assets(assets)
                    except urllib.error.URLError as exc:
                        item["reason"] = "Pinned lawful game data unavailable: " + str(exc)
                        return data["cases"]
                    except (OSError, ValueError, zipfile.BadZipFile, KeyError) as exc:
                        item.update(status="FAIL", reason="Public IWAD qualification failed: " + str(exc))
                        return data["cases"]
                    executable = Path(retained.name)/(game["id"]+".nro")
                    def stage_doom(work):
                        directory = work / "user/sdmc/switch/doom"
                        shutil.copytree(assets, directory)
                        # Explicit interaction witness only: the pinned upstream
                        # default.cfg disables joystick input, so an otherwise
                        # valid NPad stimulus would never reach Chocolate Doom.
                        # Never mutate the verified source asset or game NRO.
                        cfg = directory / "default.cfg"
                        original_cfg = cfg.read_text()
                        disabled = "use_joystick                  0"
                        enabled = "use_joystick                  1"
                        if original_cfg.count(disabled) != 1 or enabled in original_cfg:
                            raise ValueError("Pinned Doom joystick fixture contract changed")
                        cfg.write_text(original_cfg.replace(disabled, enabled))
                        item["host_input_config"] = {
                            "path": "sdmc:/switch/doom/default.cfg",
                            "changed": "use_joystick: 0 -> 1",
                            "original_sha256": hashlib.sha256(original_cfg.encode()).hexdigest(),
                            "probe_sha256": hashlib.sha256(cfg.read_bytes()).hexdigest(),
                            "scope": "temporary TestBench copy, not game image or PS5",
                        }
                        staged = directory / "doom.nro"
                        shutil.copyfile(executable, staged)
                        return staged
                    observe_vulkan_capped(engine, out, data,
                                         executable, item,
                                         samples=1, title="Chocolate Doom / Freedoom",
                                         setup=stage_doom, expected_generation="NS2",
                                         input_probe=True,
                                         # The official Doom port handles -warp in D_DoomMain:
                                         # direct E1M1 launch distinguishes a title/menu-only
                                         # stall from a guest gameplay/rendering stall. Data,
                                         # NRO and Vulkan frame oracle remain unchanged.
                                         guest_args="-iwad sdmc:/switch/doom/freedoom1.wad "
                                                    "-config sdmc:/switch/doom/default.cfg "
                                                    "-extraconfig sdmc:/switch/doom/chocolate-doom.cfg "
                                                    "-warp 1 1 -skill 2",
                                         timeout=ns2_capture_timeout)
                elif game["id"] in ("ns2-nces", "ns2-cavestory"):
                    # Qualify both existing NS2 binaries with the same strict
                    # graphical oracle. A clean Null exit proves lifecycle only.
                    # No additional or redistributed game assets are introduced.
                    title = "Nic Cage Eats Stuff" if game["id"] == "ns2-nces" else "Cave Story / NXEngine-evo"
                    executable = Path(retained.name)/(game["id"]+".nro")
                    stage_cave = None
                    if game["id"] == "ns2-cavestory":
                        # The upstream Ounce release uses argv[0] to put
                        # userdata/debug.log *next to its NRO*. The historical
                        # /tmp corpus path is outside SDMC and causes Encore to
                        # supply argv[0]="homebrew", hiding the game's earliest
                        # initialization errors. Stage the identical verified
                        # bytes in the real Switch SDMC hierarchy instead.
                        def stage_cave(work):
                            directory = work / "user/sdmc/switch/nxengine"
                            directory.mkdir(parents=True, exist_ok=True)
                            (directory / "userdata").mkdir()
                            staged = directory / "Ounce-NXEngine-Evo-2.6.5.nro"
                            shutil.copyfile(executable, staged)
                            return staged

                        item["stage_contract"] = (
                            "Authenticated NRO staged at sdmc:/switch/nxengine/"
                            "Ounce-NXEngine-Evo-2.6.5.nro; upstream relative "
                            "userdata/debug.log captured; NRO and RomFS unchanged")
                    input_probe, after_input = ns2_host_input_plan(game, args.scope)
                    observe_vulkan_capped(engine, out, data,
                                         executable, item,
                                         samples=1, title=title, setup=stage_cave,
                                         expected_generation="NS2",
                                         # The specialized NCES/Cave Story path must use
                                         # the same post-title admission as generic NS2.
                                         input_probe=input_probe,
                                         capture_after_pad=after_input,
                                         timeout=ns2_capture_timeout)
                elif game["generation"] == "NS1":
                    stage_sidecar = None
                    if game.get("asset_sidecar") is not None:
                        try:
                            data_root = Path(retained.name) / (game["id"] + "-sidecar")
                            item["asset_sidecar_sha256"] = prepare_sidecar_assets(
                                game, data_root)
                        except urllib.error.URLError as exc:
                            item["reason"] = "Official game data unavailable: " + str(exc)
                            return data["cases"]
                        except (OSError, ValueError, zipfile.BadZipFile, KeyError) as exc:
                            item.update(status="FAIL",
                                        reason="Pinned game data invalid: " + str(exc))
                            return data["cases"]
                        sidecar = game["asset_sidecar"]
                        def stage_sidecar(work, game_id=game["id"],
                                          sidecar_folder=sidecar["folder"],
                                          nro_filename=sidecar["nro_filename"]):
                            original_nro = Path(retained.name) / (game_id + ".nro")
                            directory = work / "user/sdmc/switch"
                            shutil.copytree(
                                Path(retained.name) / (game_id + "-sidecar"),
                                directory, dirs_exist_ok=True)
                            guest_nro = directory / sidecar_folder / nro_filename
                            guest_nro.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(original_nro, guest_nro)
                            with guest_nro.open("rb") as staged, original_nro.open("rb") as original:
                                if hashlib.file_digest(staged, "sha256").digest() != hashlib.file_digest(original, "sha256").digest():
                                    raise ValueError("Sidecar-staged NRO changed")
                            return guest_nro
                        item["stage_contract"] = (
                            "Official SHA-256-pinned sidecar unpacked under "
                            "sdmc:/switch/" + sidecar["folder"] +
                            " with separately verified original NRO")
                    stage_external = None
                    if game.get("asset_external") is not None:
                        try:
                            external_root = Path(retained.name) / (
                                game["id"] + "-external")
                            (item["asset_external_archive_sha256"],
                             item["asset_external_member_sha256"]) = (
                                prepare_external_game_asset(
                                    game["asset_external"], external_root))
                        except urllib.error.URLError as exc:
                            item["reason"] = "Official game data unavailable: " + str(exc)
                            return data["cases"]
                        except (OSError, ValueError, zipfile.BadZipFile, KeyError) as exc:
                            item.update(status="FAIL",
                                        reason="Pinned external game data invalid: " + str(exc))
                            return data["cases"]
                        prior_setup = stage_archive or stage_sidecar
                        def stage_external(work, game_id=game["id"],
                                           original_setup=prior_setup):
                            if original_setup is None:
                                raise ValueError("External data needs a verified original NRO staging path")
                            guest_nro = original_setup(work)
                            src = Path(retained.name) / (game_id + "-external")
                            shutil.copytree(src, work / "user/sdmc",
                                            dirs_exist_ok=True)
                            return guest_nro
                        item["stage_contract"] = (
                            item.get("stage_contract", "") +
                            "; separately SHA-pinned lawful game-data file under original SD path")
                    # The first-frame GDX witness passed with authentic RomFS.
                    # This independent bounded pass requests Plus/A/A through
                    # the original host PadRead, then waits for a new compositor
                    # callback AFTER the last stimulus. A changed screenshot is
                    # evidence of progression, not by itself gameplay completion.
                    post_input_probe = args.scope in ("ns1-gdx", "ns1-after-splash",
                                                      "ns1-late-title", "ns1-pixelwheels", "p0-regression")
                    if post_input_probe:
                        item["capture_stage"] = ("late-post-title-pad-stimulus"
                                                 if args.scope == "ns1-late-title"
                                                 else "post-pad-stimulus")
                    launch_args = ns1_direct_gameplay_args(game, args.scope)
                    if launch_args:
                        item["guest_launch_args"] = launch_args
                        item["capture_stage"] = "direct-map-post-input-progression"
                    observe_vulkan_capped(engine, out, data,
                                         Path(retained.name)/(game["id"]+".nro"), item,
                                         samples=1, title=game["name"],
                                         guest_args=launch_args,
                                         sustained=bool(launch_args) or args.scope == "ns1-pixelwheels",
                                         setup=stage_external or stage_archive or stage_sidecar,
                                         expected_generation="NS1",
                                         host_players=game.get("host_players", 1),
                                         # Quake's original Solo -> New Game path needs
                                         # a second confirmation, and a third for a live game.
                                         input_probe=("menu-four" if args.scope == "ns1-pixelwheels" else
                                                      "menu-gameplay" if launch_args and game["id"] == "ns1-quakespasmnx" else
                                                      "gameplay" if args.scope in ("ns1-after-splash", "p0-regression") else
                                                      "late" if args.scope == "ns1-late-title" else
                                                      (game["id"] == "ns1-buttonbreak" or post_input_probe)),
                                         capture_after_pad=(game["id"] == "ns1-buttonbreak" or post_input_probe),
                                         nxlink_capture=(args.scope == "ns1-gdx" or
                                                         game.get("capture_nxlink") is True),
                                         timeout=ns2_capture_timeout if focused else 90)
                elif game["generation"] == "NS2":
                    if args.scope == "ns2-after-splash":
                        item["capture_stage"] = "post-title-pad-stimulus"
                    # Every additional Switch 2 NRO must run the same actual
                    # Vulkan guest-image oracle, not the legacy Null-renderer
                    # lifecycle check. Unknown titles need no game-specific
                    # emulator patches; missing game data stays a failed witness.
                    stage_ns2 = stage_archive
                    if game.get("asset_external") is not None:
                        try:
                            stage_ns2 = stage_verified_external_sd_nro(
                                game, item, Path(retained.name))
                        except urllib.error.URLError as exc:
                            item["reason"] = "Official shareware data unavailable: " + str(exc)
                            return data["cases"]
                        except (OSError, ValueError, zipfile.BadZipFile, KeyError) as exc:
                            item.update(status="FAIL",
                                        reason="Pinned NS2 shareware data invalid: " + str(exc))
                            return data["cases"]
                    input_probe, after_input = ns2_host_input_plan(game, args.scope)
                    observe_vulkan_capped(engine, out, data,
                                         Path(retained.name)/(game["id"]+".nro"), item,
                                         samples=1, title=game["name"],
                                         setup=stage_ns2,
                                         expected_generation="NS2",
                                         input_probe=input_probe,
                                         capture_after_pad=after_input,
                                         timeout=ns2_capture_timeout)
                else:
                    observe_game(engine, out, data, game, Path(retained.name)/(game["id"]+".nro"), item)
            return data["cases"]
        # One canonical Linux runtime, two private game observations max.
        # Preserve the manifest order in the final report even if a faster
        # guest finishes first. Full unbounded active selection is retained.
        for group in map_guest_games(games, one_game, workers=2):
            data["cases"].extend(group)
        if data["build"] != "PASS":
            data["error"] = states[BUILD_ID]["reason"]
        if provenance(engine) != data["source_pair"]:
            raise ValueError("source pair changed")
    except (OSError, ValueError, KeyError) as exc:
        data["error"] = str(exc)
    finally:
        # A reviewed NS2 post-title replay is never a first-frame replay.
        # Reject any seemingly green Vulkan capture that missed the actual
        # PadRead -> guest NPad publication and capture-after-pad boundary.
        # This also catches a future specialized branch that drops the input.
        if args.scope == "ns2-after-splash":
            selected_ids = {game["id"] for game in games}
            for item in data["cases"]:
                if item.get("id") in selected_ids and item.get("status") == "PASS":
                    pad = item.get("host_pad_input_path", {})
                    if (not item.get("paired_input_boundary") or
                            pad.get("boundary") != "GUEST_NPAD_PUBLISHED"):
                        item.update(
                            status="FAIL",
                            reason="NS2 post-title requires Plus/A guest NPad "
                                   "publication before the captured frame; "
                                   "first-frame evidence is not progression")
        # Persist an outcome computed from executed requirements, NOT the
        # default fail-closed placeholder in the initial report structure.
        # The CLI exit and uploaded JSON must agree for every scope.
        data["status"] = guest_suite_status(data, games, focused)
        (out/"guest-report.json").write_text(json.dumps(data, indent=2)+"\n")
    print(data.get("error", "Guest qualification complete" if data["status"] == "PASS"
                   else "Guest qualification " + data["status"].lower()),
          file=sys.stderr)
    return 0 if data["status"] == "PASS" else 1

if __name__ == "__main__":
    sys.exit(main())
