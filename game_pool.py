#!/usr/bin/env python3
"""Fail-closed NS1/NS2 game corpus: discovery, runnable witnesses, and graduation.

The catalogue is a search pool, not evidence that an NRO runs. Only games.json
contains authenticated executable inputs. A guest frame/menu or green CI cannot
graduate a game; retirement from repeated diagnostics needs reviewed gameplay
and crash-free lifecycle evidence. Graduated titles remain documented.
"""
import json
from pathlib import Path
import re

CATALOG = "game_pool_catalog.json"
BASELINE = "ns1-2048"
FAST_WITNESSES = frozenset({
    BASELINE, "ns1-buttonbreak", "ns2-nces", "ns2-cavestory",
    "ns2-doom", "ns2-buttonbreak",
})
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
        if state not in ("candidate", "active", "graduated"):
            raise ValueError(f"{eid}: unrecognized pool stage")
        witness = entry.get("witness_id")
        if state in ("active", "graduated"):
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
    if seen != set(range(1, len(entries) + 1)):
        raise ValueError("Missing or nonsequential corpus entries")
    return entries


def select_games(root, runnable, focused=False):
    """Exclude graduated diagnostic titles, preserving NS1 smoke only."""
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
        if entry["state"] == "graduated" and gid != BASELINE:
            continue
        if not focused or gid in FAST_WITNESSES:
            selected.append(game)
    missing = {gid for gid, entry in known.items() if entry["state"] == "active"} - found
    if missing:
        raise ValueError(f"Active inputs absent from games.json: {sorted(missing)}")
    if BASELINE not in {g["id"] for g in selected}:
        raise ValueError("Mandatory cross-generation NS1 graphics sentinel missing")
    return selected


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    entries = load_catalog(root)
    selected = select_games(root, json.loads((root / "games.json").read_text()))
    print(json.dumps({
        "candidates": sum(e["state"] == "candidate" for e in entries),
        "active_games": [g["id"] for g in selected if g["id"] != BASELINE],
        "ns1_control": BASELINE,
        "graduated": [e["id"] for e in entries if e["state"] == "graduated"],
        "note": "A menu, framebuffer, source PASS or CI success never graduates a game.",
    }, indent=2))
