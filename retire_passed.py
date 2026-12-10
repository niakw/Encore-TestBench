#!/usr/bin/env python3
"""Archive verified Vulkan PASS games and free their TestBench rotation slots.

Read exact raw guest-report JSON and raw PPM from the SAME uploaded artifact.
Never promote a menu/frame to gameplay or PS5 proof. Do not modify the engine.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
from game_pool import HEX40, HEX64, load_catalog, require_validation
from frame_evidence import qualifies_frame

FRAME = re.compile(r"frame SHA-256=([0-9a-f]{64})(?:[;,]|$)")
NRO = re.compile(r"\bSHA-256 ([0-9a-f]{64})\b")
ZIP = re.compile(
    r"\bOfficial ZIP ([0-9]+) bytes SHA-256 ([0-9a-f]{64}); "
    r"extracted NRO at (switch/[A-Za-z0-9._/-]+); "
    r"([0-9]+) bytes; SHA-256 ([0-9a-f]{64}) "
    r"\(NRO from verified publisher ZIP\)"
)

def verified_nro_digest(game, reason):
    """Distinguish the pinned publisher ZIP checksum from its executable.

    A ZIP digest is the origin receipt, but must never become the guest image
    digest on the permanent validation record.
    """
    if game.get("archive") == "zip":
        m = ZIP.search(reason)
        if not m or not game.get("sha256"):
            return None
        container_bytes, archive_hash, guest_path, nro_bytes, nro_hash = m.groups()
        if (int(container_bytes) != game.get("size") or
                archive_hash != game["sha256"] or int(nro_bytes) < 128 or
                not guest_path.lower().endswith(".nro")):
            return None
        return nro_hash
    if game.get("archive") is not None or "Official ZIP " in reason:
        return None
    m = NRO.search(reason)
    guest_sha = m.group(1) if m else None
    if game.get("sha256") and game["sha256"] != guest_sha:
        return None
    return guest_sha
HEADER = b"P6\n1280 720\n255\n"
FRAME_BYTES = len(HEADER) + 1280 * 720 * 3

def retire_verified(catalogue, games, report, incoming, *, run_id, attempt,
                    artifact_id, testbench_sha):
    """Pure in-memory transition. Fail closed if receipt or pixels disagree."""
    if any(type(x) is not int or x <= 0 for x in (run_id, attempt, artifact_id)):
        raise ValueError("Invalid run/artifact receipt")
    if not isinstance(testbench_sha, str) or not HEX40.fullmatch(testbench_sha):
        raise ValueError("Invalid TestBench commit SHA")
    pair = report.get("source_pair")
    if report.get("build") != "PASS" or not isinstance(pair, dict) or any(
        not isinstance(pair.get(k), str) or not HEX40.fullmatch(pair[k])
        for k in ("engine", "vendor")
    ):
        return []
    if not isinstance(report.get("binary_sha256"), str) or not HEX64.fullmatch(
        report["binary_sha256"]
    ):
        return []
    records = report.get("cases")
    if not isinstance(records, list) or not all(isinstance(x, dict) for x in records):
        return []
    ids = [x.get("id") for x in records]
    if not all(isinstance(x, str) for x in ids) or len(ids) != len(set(ids)):
        raise ValueError("Malformed or duplicated runtime case IDs")
    by_id = {x["id"]: x for x in records}
    if any(by_id.get(x, {}).get("status") != "PASS" for x in (
        "host-runtime-link", "host-runtime-ipc-fixture"
    )):
        return []
    manifest = {x["id"]: x for x in games}
    if len(manifest) != len(games):
        raise ValueError("Duplicated runnable input ID")
    archived = Path(incoming) / "guest"
    retired = []
    for entry in catalogue["entries"]:
        if entry.get("state") != "active" or entry.get("kind") != "game":
            continue
        # An already observed publisher splash is not first gameplay
        # evidence, even when it passes RGB contrast thresholds. Keep the
        # title in the active pool until an independent post-input/scene
        # qualification is reviewed and recorded.
        if entry.get("splash_only_observation") is not None:
            continue
        # A reviewed rejection is stronger than an automated RGB PASS.
        # It must be resolved by an explicit new human review, never erased
        # by a later full audit that re-captures the same faint scene.
        if entry.get("rejected_first_frame") is not None:
            continue
        gid = entry.get("witness_id")
        game = manifest.get(gid)
        case = by_id.get(gid, {})
        input_case = by_id.get(str(gid) + "-input", {})
        if not game or game.get("generation") != entry.get("generation"):
            continue
        if case.get("status") != "PASS" or input_case.get("status") != "PASS":
            continue
        if case.get("process_generation") != game["generation"]:
            continue
        if type(case.get("seconds")) not in (int, float) or case["seconds"] <= 0:
            continue
        frame_reason, nro_reason = case.get("reason"), input_case.get("reason")
        if not isinstance(frame_reason, str) or not isinstance(nro_reason, str):
            continue
        frame = FRAME.search(frame_reason)
        guest_sha = verified_nro_digest(game, nro_reason)
        if not frame or not guest_sha:
            continue
        sidecar = game.get("asset_sidecar")
        if sidecar is not None and (
                not isinstance(sidecar, dict) or
                case.get("asset_sidecar_sha256") != sidecar.get("sha256")):
            # Successful executable recognition cannot establish that the
            # original companion game data was present in the guest SD tree.
            continue
        external = game.get("asset_external")
        if external is not None and (
                not isinstance(external, dict) or
                case.get("asset_external_archive_sha256") != external.get("sha256") or
                case.get("asset_external_member_sha256") != external.get("member_sha256")):
            # A real screenshot cannot qualify a game whose authentic
            # external shareware/IWAD data were not staged and hashed.
            continue
        frame_sha = frame.group(1)
        image = archived / (str(gid) + ".ppm")
        if not image.is_file() or image.is_symlink() or image.stat().st_size != FRAME_BYTES:
            continue
        pixels = image.read_bytes()
        if not pixels.startswith(HEADER) or hashlib.sha256(pixels).hexdigest() != frame_sha:
            continue
        # The independent retirement owner must inspect the original pixels.
        # A previous PASS receipt cannot promote a near-white dithered clear.
        if not qualifies_frame(pixels):
            continue
        proof = {
            "tier": "vulkan_frame", "case_id": gid, "runtime": "linux_vulkan",
            "run_id": run_id, "run_attempt": attempt, "artifact_id": artifact_id,
            "source_pair": {"engine": pair["engine"], "vendor": pair["vendor"],
                            "testbench": testbench_sha},
            "guest_sha256": guest_sha, "frame_sha256": frame_sha,
            "status": "PASS",
            "url": f"https://github.com/niakw/Encore-TestBench/actions/runs/{run_id}",
            "scope": ("Linux Vulkan screenshot and clean lifecycle; raw PPM and "
                      "NRO SHA-256 verified; not guest gameplay or PS5 proof."),
            "full_gameplay": False, "ps5_validated": False,
        }
        if sidecar is not None:
            proof["asset_sidecar_sha256"] = sidecar["sha256"]
            proof["asset_sidecar_folder"] = sidecar["folder"]
        if external is not None:
            proof["asset_external_archive_sha256"] = external["sha256"]
            proof["asset_external_member_sha256"] = external["member_sha256"]
            proof["asset_external_target"] = external["target"]
        next_entry = dict(entry, state="validated", validation=proof)
        require_validation(next_entry)
        entry.update(state="validated", validation=proof)
        retired.append(gid)
    return retired

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--incoming", required=True, type=Path)
    ap.add_argument("--catalog", default="game_pool_catalog.json", type=Path)
    ap.add_argument("--games", default="games.json", type=Path)
    ap.add_argument("--run-id", type=int, required=True)
    ap.add_argument("--attempt", type=int, required=True)
    ap.add_argument("--artifact-id", type=int, required=True)
    ap.add_argument("--testbench-sha", required=True)
    args = ap.parse_args()
    guest_report = args.incoming / "guest/guest-report.json"
    if not guest_report.is_file():
        print("No guest report; no retirement")
        return 0
    catalog_root = args.catalog.resolve().parent
    load_catalog(catalog_root)
    data = json.loads(args.catalog.read_text())
    changed = retire_verified(data, json.loads(args.games.read_text()),
                              json.loads(guest_report.read_text()), args.incoming,
                              run_id=args.run_id, attempt=args.attempt,
                              artifact_id=args.artifact_id,
                              testbench_sha=args.testbench_sha)
    if changed:
        args.catalog.write_text(json.dumps(data, indent=2) + "\n")
        load_catalog(catalog_root)
    print("New verified Vulkan retirements:", changed)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
