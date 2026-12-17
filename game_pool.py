#!/usr/bin/env python3
"""Fail-closed NS1/NS2 game corpus: discovery, runnable witnesses, and graduation.

The catalogue is a search pool, not evidence that an NRO runs. Only games.json
contains authenticated executable inputs. A reviewed PASS of the targeted
Vulkan/interaction witness moves a title to 'validated' and removes it from
routine rotation, not from the historical catalogue. 'graduated' still means
full, sustained gameplay proof; these levels must never be conflated.
"""
import json
from pathlib import Path
import re

CATALOG = "game_pool_catalog.json"
BASELINE = "ns1-2048"
# A validated title cannot occupy a slot again merely because it was once
# a baseline. Draw from all currently active, authenticated games instead.
RECEIPTS = frozenset({
    "launch_log_sha256", "input_log_sha256",
    "gameplay_before_sha256", "gameplay_after_sha256",
})
GATES = frozenset({
    "authenticated_guest", "full_guest_boot",
    "real_input_delivered", "guest_input_effect_observed",
    "playable_scene_after_input", "continuous_visual_updates",
    "no_graphics_corruption", "no_guest_crash", "no_host_crash",
    "no_timeout", "clean_lifecycle",
})
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


def require_proof(entry):
    """Reviewable runtime receipts, NOT an assertion inferred from CI success."""
    proof = entry.get("graduation")
    if not isinstance(proof, dict):
        raise ValueError(f"{entry['id']}: missing independent gameplay graduation proof")
    if proof.get("runtime") != "linux_vulkan" or type(proof.get("run_id")) is not int or proof["run_id"] <= 0:
        raise ValueError(f"{entry['id']}: invalid integrated runtime/run ID")
    shas = proof.get("source_pair", {})
    for key in ("engine", "vendor", "testbench"):
        if not isinstance(shas, dict) or not HEX40.fullmatch(shas.get(key, "")):
            raise ValueError(f"{entry['id']}: missing exact {key} source SHA")
    if not isinstance(proof.get("guest_sha256"), str) or not HEX64.fullmatch(proof["guest_sha256"]):
        raise ValueError(f"{entry['id']}: missing authenticated NRO digest")
    if type(proof.get("duration_seconds")) not in (int, float) or proof["duration_seconds"] < 30:
        raise ValueError(f"{entry['id']}: insufficient observed guest duration")
    if type(proof.get("post_input_frames")) is not int or proof["post_input_frames"] < 30:
        raise ValueError(f"{entry['id']}: insufficient post-input presented frames")
    if type(proof.get("distinct_post_input_rgb_frames")) is not int or proof["distinct_post_input_rgb_frames"] < 3:
        raise ValueError(f"{entry['id']}: no sustained RGB scene changes")
    gates = proof.get("gates", {})
    if not isinstance(gates, dict) or any(gates.get(k) is not True for k in GATES):
        raise ValueError(f"{entry['id']}: one or more integrated gameplay gates unverified")
    receipts = proof.get("receipts", {})
    if not isinstance(receipts, dict) or any(
        not isinstance(receipts.get(k), str) or not HEX64.fullmatch(receipts[k])
        for k in RECEIPTS
    ):
        raise ValueError(f"{entry['id']}: missing raw input/frame/log checksums")
    if receipts["gameplay_before_sha256"] == receipts["gameplay_after_sha256"]:
        raise ValueError(f"{entry['id']}: identical screenshots are not gameplay")
    if not isinstance(proof.get("reviewed_by"), str) or not proof["reviewed_by"].strip():
        raise ValueError(f"{entry['id']}: no reviewer for raw guest evidence")

# These are bounded Linux guest observations, never PS5 or full gameplay proof.
VALIDATION_TIERS = frozenset({"vulkan_frame", "input_response"})

def require_validation(entry):
    """Auditable PASS receipt for removal from *repeated* diagnostic runs."""
    proof = entry.get("validation")
    eid = entry["id"]
    if not isinstance(proof, dict):
        raise ValueError(f"{eid}: missing reviewed targeted validation")
    if proof.get("tier") not in VALIDATION_TIERS or proof.get("runtime") != "linux_vulkan":
        raise ValueError(f"{eid}: invalid validation tier/runtime")
    for field in ("run_id", "run_attempt", "artifact_id"):
        if type(proof.get(field)) is not int or proof[field] <= 0:
            raise ValueError(f"{eid}: missing valid {field}")
    if proof.get("case_id") not in {entry.get("witness_id"), "host-runtime-vulkan-frame"}:
        raise ValueError(f"{eid}: invalid observed runtime case")
    if proof.get("case_id") == "host-runtime-vulkan-frame" and entry.get("witness_id") != BASELINE:
        raise ValueError(f"{eid}: unrelated graphics baseline")
    if proof.get("status") != "PASS":
        raise ValueError(f"{eid}: validation is not a successful runtime observation")
    source = proof.get("source_pair")
    if not isinstance(source, dict) or any(
        not isinstance(source.get(k), str) or not HEX40.fullmatch(source[k])
        for k in ("engine", "vendor", "testbench")
    ):
        raise ValueError(f"{eid}: missing source provenance")
    for field in ("guest_sha256", "frame_sha256"):
        if not isinstance(proof.get(field), str) or not HEX64.fullmatch(proof[field]):
            raise ValueError(f"{eid}: missing {field} checksum")
    if proof.get("url") != (
        f"https://github.com/niakw/Encore-TestBench/actions/runs/{proof['run_id']}"
    ):
        raise ValueError(f"{eid}: invalid audit source URL")
    if not isinstance(proof.get("scope"), str) or not proof["scope"].strip():
        raise ValueError(f"{eid}: targeted qualification not described")
    if proof.get("full_gameplay") is not False or proof.get("ps5_validated") is not False:
        raise ValueError(f"{eid}: targeted Linux PASS cannot certify gameplay/PS5")


def load_catalog(root):
    data = json.loads((Path(root) / CATALOG).read_text())
    if data.get("schema") != 1 or not isinstance(data.get("entries"), list):
        raise ValueError("Invalid game pool schema")
    entries, seen, witnesses = data["entries"], set(), set()
    for entry in entries:
        number = entry.get("number")
        if type(number) is not int or number < 1:
            raise ValueError("Invalid catalogue reference number")
        eid = entry.get("id")
        if eid != f"{'t' if entry.get('kind') == 'technical' else 'g'}{number:03d}":
            raise ValueError(f"{eid}: unstable catalogue ID")
        if number in seen:
            raise ValueError(f"Duplicated catalogue number {number}")
        seen.add(number)
        if entry.get("kind") not in ("game", "technical") or entry.get("generation") not in ("NS1", "NS2"):
            raise ValueError(f"{eid}: invalid platform or kind")
        if not isinstance(entry.get("name"), str) or not entry["name"].strip():
            raise ValueError(f"{eid}: missing title")
        repository = entry.get("repo", "")
        if not isinstance(repository, str) or not REPO.fullmatch(repository):
            raise ValueError(f"{eid}: invalid GitHub repository")
        if entry.get("url") != "https://github.com/" + repository:
            raise ValueError(f"{eid}: invalid source URL")
        state = entry.get("state")
        if state not in ("candidate", "active", "validated", "graduated"):
            raise ValueError(f"{eid}: unrecognized pool stage")
        witness = entry.get("witness_id")
        if state in ("active", "validated", "graduated"):
            if entry["kind"] != "game" or not isinstance(witness, str) or not witness:
                raise ValueError(f"{eid}: no executable game witness for active pool")
            if witness in witnesses:
                raise ValueError(f"{eid}: duplicated executable witness")
            witnesses.add(witness)
        elif witness is not None:
            raise ValueError(f"{eid}: unqualified candidate incorrectly claims a witness")
        if state == "graduated":
            require_proof(entry)
        elif entry.get("graduation") is not None:
            raise ValueError(f"{eid}: ungraduated entry has a graduation receipt")
        if state == "validated":
            require_validation(entry)
        elif entry.get("validation") is not None:
            raise ValueError(f"{eid}: validation receipt not associated with a validated entry")
    if seen != set(range(1, len(entries) + 1)):
        raise ValueError("Missing or nonsequential corpus entries")
    return entries


def select_games(root, runnable, focused=False, rotation=0):
    """Bounded, deterministic rotation of unfinished, authenticated games.

    Focused CI keeps up to three NS2 and four NS1 games when both generations
    are plentiful. An archived targeted PASS never silently re-enters.
    """
    if type(rotation) is not int or rotation < 0:
        raise ValueError("Invalid nonnegative rotation index")
    entries = load_catalog(root)
    known = {e["witness_id"]: e for e in entries if e.get("witness_id")}
    found = set()
    selected = []
    for game in runnable:
        gid = game.get("id", "")
        if gid in found:
            raise ValueError(f"Duplicate runnable guest {gid}")
        found.add(gid)
        entry = known.get(gid)
        if entry is None or entry["generation"] != game.get("generation"):
            raise ValueError(f"{gid}: no matching registered guest generation")
        if entry["state"] in ("validated", "graduated"):
            # Retired from routine runs, including the old mandatory 2048 smoke.
            continue
        if entry["state"] != "active":
            raise ValueError(f"{gid}: candidate incorrectly claims an executable")
        selected.append(game)
    missing = {gid for gid, entry in known.items() if entry["state"] == "active"} - found
    if missing:
        raise ValueError(f"Active inputs absent from games.json: {sorted(missing)}")
    if not selected:
        raise ValueError("No unvalidated executable witnesses selected")
    # Do not silently drop authenticated games because of an arbitrary slot limit.
    return selected


def is_ns1_post_input_recovery(entry):
    """One explicit, causally changed A/Up/Right retry of prior Plus exits.

    Do not reopen an existing successful post-input scene, missing-NPad
    failure, unreviewed title, or an identical Plus/A/A attempt.
    The catalogue flag is cleared after the new run's raw result is reviewed.
    """
    prior = entry.get("post_input_observation")
    return (entry.get("generation") == "NS1"
            and entry.get("state") == "validated"
            and entry.get("post_input_recovery_pending") is True
            and isinstance(prior, dict)
            and prior.get("run_id") == 48615034566
            and prior.get("status") == "FAIL"
            and "Do not retry identical Plus/A/A until causal change." in prior.get("reason", "")
            and prior.get("full_gameplay") is False
            and prior.get("ps5_validated") is False)


def has_reviewed_sustained_host_pass(entry):
    """Retire a bounded P0 replay only on a complete independent host receipt."""
    proof = entry.get("post_input_observation")
    if not isinstance(proof, dict) or proof.get("classification") != (
            "SUSTAINED_HOST_SCENE_AFTER_REAL_INPUT_AND_CLEAN_EXIT"):
        return False
    source = proof.get("source_pair", {})
    frames = proof.get("progress_frames")
    if (entry.get("state") != "validated" or proof.get("status") != "PASS"
            or entry.get("post_input_pending") is not False
            or proof.get("full_gameplay") is not False
            or proof.get("ps5_validated") is not False
            or proof.get("clean_lifecycle") is not True
            or any(type(proof.get(k)) is not int or proof[k] <= 0
                   for k in ("run_id", "run_attempt", "artifact_id"))
            or not isinstance(source, dict)
            or any(not HEX40.fullmatch(source.get(k, "")) for k in ("engine", "vendor", "testbench"))
            or proof.get("guest_sha256") != entry["validation"]["guest_sha256"]
            or not HEX64.fullmatch(proof.get("result_tsv_sha256", ""))
            or not isinstance(frames, list) or len(frames) != 3
            or any(not isinstance(frame, str) or not HEX64.fullmatch(frame) for frame in frames)
            or len(set(frames)) != 3 or frames[-1] != proof.get("frame_sha256")
            or type(proof.get("post_input_duration_ms")) is not int
            or proof["post_input_duration_ms"] < 10000
            or type(proof.get("post_input_compositor_callbacks")) is not int
            or proof["post_input_compositor_callbacks"] < 30):
        raise ValueError(f"{entry['id']}: incomplete sustained host receipt")
    return True


def select_scope_games(root, runnable, *, scope="full", rotation=0):
    """Reuse the active catalogue; a VI2 diagnostic never replays unrelated NS1 crashes."""
    if scope not in ("full", "ns2-graphics", "ns2-vi2", "ns2-after-splash",
                      "ns1-gdx", "ns1-graphics", "ns1-after-splash", "ns1-late-title",
                      "ns1-pixelwheels", "p0-regression"):
        raise ValueError("Invalid TestBench scope")
    if scope == "ns1-pixelwheels":
        # One original SwitchGDX release, not a rescan of held NS2 titles.
        known = {e["witness_id"]: e for e in load_catalog(root) if e.get("witness_id")}
        entry = known.get("ns1-pixelwheels")
        targets = [g for g in runnable if g.get("id") == "ns1-pixelwheels"]
        if (not entry or entry["generation"] != "NS1" or
                len(targets) != 1 or targets[0].get("generation") != "NS1" or
                entry.get("state") != "validated"):
            raise ValueError("Missing authenticated Pixel Wheels guest")
        require_validation(entry)
        if entry.get("post_input_observation") is not None:
            raise ValueError("No unfinished Pixel Wheels post-input witness")
        return targets
    if scope == "p0-regression":
        # Explicit causal replay, independent of routine first-image retirement.
        cohort = ("ns1-quakespasmnx", "ns1-pixelwheels", "ns2-nces",
                  "ns2-cavestory", "ns2-ringracers")
        known = {e["witness_id"]: e for e in load_catalog(root) if e.get("witness_id")}
        by_id = {game["id"]: game for game in runnable}
        if len(by_id) != len(runnable):
            raise ValueError("Duplicate executable fixture")
        selected = []
        for gid in cohort:
            entry, game = known.get(gid), by_id.get(gid)
            if not entry or not game or entry["generation"] != game.get("generation"):
                raise ValueError("Missing authenticated P0 regression guest: " + gid)
            if entry["state"] == "graduated":
                continue
            if entry["state"] == "validated":
                require_validation(entry)
                if has_reviewed_sustained_host_pass(entry):
                    continue
            elif entry["state"] != "active":
                raise ValueError("Unqualified P0 regression guest: " + gid)
            selected.append(game)
        if not selected:
            raise ValueError("No unfinished P0 regression guests")
        return selected
    if scope == "ns2-after-splash":
        # A reviewed NS2 first frame retires its graphical witness, not its
        # unfinished gameplay. The separate stage preserves the first proof.
        registered = {e["witness_id"]: e for e in load_catalog(root)
                      if e.get("witness_id")}
        candidates = []
        for game in runnable:
            if game.get("generation") != "NS2":
                continue
            entry = registered.get(game.get("id"))
            if (entry and entry["state"] == "validated"
                    and entry.get("post_input_pending") is True
                    and entry.get("post_input_observation") is None):
                require_validation(entry)
                candidates.append(game)
        if not candidates:
            raise ValueError("No reviewed NS2 post-title witnesses pending")
        return candidates
    if scope == "ns1-after-splash":
        # A first-frame screenshot is not game progression. Preserve the
        # original active splash cases and reviewed first-frame title cases
        # in a separate bounded post-input route, without reintroducing them
        # into repetitive first-frame qualification.
        registered = {e["witness_id"]: e for e in load_catalog(root)
                      if e.get("witness_id")}
        candidates = []
        for game in runnable:
            if game.get("generation") != "NS1":
                continue
            entry = registered.get(game.get("id"))
            if entry is None:
                continue
            new_scene = (entry.get("post_input_observation") is None
                         and ((entry["state"] == "active"
                               and entry.get("splash_only_observation") is not None)
                              or (entry["state"] == "validated"
                                  and entry.get("post_input_pending") is True)))
            recovery = is_ns1_post_input_recovery(entry)
            if new_scene or recovery:
                if entry["state"] == "validated":
                    require_validation(entry)
                candidates.append(game)
        if not candidates:
            raise ValueError("No unfinished NS1 post-splash witnesses")
        return candidates
    if scope == "ns1-late-title":
        # Separate, single bounded follow-up after the game's actual title
        # or player-selection UI was visually reviewed. Never erase the
        # earlier post-input evidence or rerun an already recorded transition.
        registered = {e["witness_id"]: e for e in load_catalog(root)
                      if e.get("witness_id")}
        candidates = []
        for game in runnable:
            if game.get("generation") != "NS1":
                continue
            entry = registered.get(game.get("id"))
            if (entry and entry["state"] == "validated"
                    and entry.get("post_input_observation") is not None
                    and entry.get("post_title_pending") is True
                    and entry.get("post_title_observation") is None):
                require_validation(entry)
                candidates.append(game)
        if not candidates:
            raise ValueError("No reviewed NS1 post-title input witnesses pending")
        return candidates
    if scope == "ns1-gdx":
        # Explicit follow-up AFTER authenticated first-frame qualification.
        # These titles must leave normal first-frame rotation, but an
        # input-to-gameplay test still needs their exact NROs. This scope
        # alone may revisit reviewed Vulkan-frame validations; graduated
        # titles never return and unrelated validated titles stay excluded.
        targeted = {"ns1-pixelwheels", "ns1-unlucky", "ns1-peppercarrot"}
        known = {e["witness_id"]: e for e in load_catalog(root) if e.get("witness_id")}
        chosen = []
        for game in runnable:
            if game.get("id") not in targeted:
                continue
            entry = known.get(game["id"])
            if not entry or game.get("generation") != "NS1" or entry["generation"] != "NS1":
                raise ValueError("Invalid SwitchGDX registered generation")
            if entry["state"] in ("active", "validated"):
                chosen.append(game)
        if not chosen:
            raise ValueError("No unfinished SwitchGDX input witnesses")
        return chosen
    selected = select_games(
        root, runnable,
        focused=scope not in ("full", "ns1-graphics", "ns2-graphics", "ns2-vi2"),
        rotation=rotation)
    if scope == "ns2-graphics":
        # Keep the graphical NS2 scope strictly NS2, including after the last
        # newly prioritized NRO has obtained its reviewed first-frame receipt.
        # Otherwise select_games' mixed-generation rotation leaks unrelated
        # NS1 witnesses into an NS2-only qualification.
        selected = [g for g in selected if g["generation"] == "NS2"
                    and not g.get("diagnostic_hold")]
        if not selected:
            raise ValueError("No active unheld NS2 graphics witnesses to execute")
        # Newly authenticated native NS2 titles take priority over existing
        # Doom/Cave Story timeouts. Neither priority nor a past validation
        # bypasses the real Vulkan and guest-lifecycle assertions.
        priority = [g for g in selected if g.get("diagnostic_priority") is True]
        backlog = [g for g in selected if not g.get("diagnostic_priority")
                   and not g.get("diagnostic_hold")]
        if priority:
            offset = rotation % len(priority)
            priority = priority[offset:] + priority[:offset]
        if backlog:
            offset = rotation % len(backlog)
            backlog = backlog[offset:] + backlog[:offset]
        selected = (priority + backlog)
    if scope == "ns2-vi2":
        selected = [g for g in selected if g["generation"] == "NS2"]
        if not selected:
            raise ValueError("No active NS2 VI2 witnesses to execute")
    if scope == "ns1-graphics":
        # Only unfinished authenticated NS1 NROs enter first-frame runs.
        catalogue = {e["witness_id"]: e for e in load_catalog(root)
                     if e.get("witness_id")}
        selected = [g for g in selected
                    if g["generation"] == "NS1"
                    and not g.get("diagnostic_hold")
                    and catalogue[g["id"]].get("splash_only_observation") is None]
        if not selected:
            raise ValueError("No active unheld NS1 first-frame witnesses")
        # A known failed first frame is not an excuse to rerun it during
        # new-title qualification. Explicitly prioritize a bounded cohort
        # of *authenticated, still-active* NROs from the verified manifest.
        # The priority is independent of optional NXLink stderr collection.
        # Without a priority, rotate over all unfinished NS1 witnesses.
        priority = [g for g in selected if g.get("diagnostic_priority") is True]
        backlog = [g for g in selected if not g.get("diagnostic_priority")
                   and not g.get("diagnostic_hold")]
        if priority:
            offset = rotation % len(priority)
            priority = priority[offset:] + priority[:offset]
        if backlog:
            offset = rotation % len(backlog)
            backlog = backlog[offset:] + backlog[:offset]
        selected = (priority + backlog)
    return selected


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    entries = load_catalog(root)
    selected = select_games(root, json.loads((root / "games.json").read_text()))
    print(json.dumps({
        "candidates": sum(e["state"] == "candidate" for e in entries),
        "active_games": [g["id"] for g in selected],
        "validated": [e["witness_id"] for e in entries if e["state"] == "validated"],
        "graduated": [e["witness_id"] for e in entries if e["state"] == "graduated"],
        "note": "A reviewed test PASS exits routine rotation. It is not complete gameplay or PS5 proof.",
    }, indent=2))
