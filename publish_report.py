#!/usr/bin/env python3
"""Archive CI report data, never execute tested source or artifact contents."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
from report_markdown import render, FRONTIER_KEYS

SHA = re.compile(r"[0-9a-f]{40}")
HEX256 = re.compile(r"[0-9a-f]{64}")
IDENT = re.compile(r"[a-z0-9-]{1,100}")
STATES = {"PASS", "FAIL", "TIMEOUT", "BLOCKED", "NOT_TESTED"}
EVIDENCE = {"source-selection", "format-fixture", "host-component", "vulkan-component", "driver-cross-compile"}

def read_report(path, kind):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 1_000_000:
        raise ValueError("report unavailable or invalid")
    raw = json.loads(path.read_text())
    if not isinstance(raw, dict) or raw.get("schema") != 1 or raw.get("status") not in {"PASS", "FAIL"}:
        raise ValueError("invalid report schema/status")
    pair = raw.get("source_pair")
    if pair is not None:
        if not isinstance(pair, dict) or any(not SHA.fullmatch(str(pair.get(k, ""))) for k in ("engine", "vendor", "overrides_gitlink")):
            raise ValueError("invalid source pair")
        pair = {k: v for k, v in pair.items() if k in {"engine", "vendor", "overrides_gitlink", "overrides_checked_out", "engine_cmake_blob", "vendor_active_tree", "dependency_manifest_sha256"}}
        for k in ("engine_cmake_blob", "vendor_active_tree"):
            if k in pair and not SHA.fullmatch(str(pair[k])):
                raise ValueError("invalid source fingerprint")
        if "dependency_manifest_sha256" in pair and not HEX256.fullmatch(str(pair["dependency_manifest_sha256"])):
            raise ValueError("invalid dependency fingerprint")
        if type(pair.get("overrides_checked_out")) is not bool:
            raise ValueError("invalid checkout state")
    cases = raw.get("cases")
    if not isinstance(cases, list) or len(cases) > 500:
        raise ValueError("invalid cases")
    seen = set()
    normalized = []
    for case in cases:
        if not isinstance(case, dict) or not IDENT.fullmatch(str(case.get("id", ""))) or case["id"] in seen or case.get("status") not in STATES:
            raise ValueError("invalid case")
        seen.add(case["id"])
        item = {"id": case["id"], "status": case["status"]}
        if kind in ("host", "radv"):
            if case.get("evidence") not in EVIDENCE:
                raise ValueError("invalid evidence")
            item["evidence"] = case["evidence"]
            formats = case.get("formats", [])
            if not isinstance(formats, list) or len(formats) > 32 or any(not isinstance(f, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,24}", f) for f in formats):
                raise ValueError("invalid formats")
            item["formats"] = formats
        for key in ("seconds", "exit_code", "validator_exit_code", "negative_control"):
            if key in case and type(case[key]) in (int, float, bool):
                item[key] = case[key]
        if HEX256.fullmatch(str(case.get("fixture_sha256", ""))):
            item["fixture_sha256"] = case["fixture_sha256"]
        if isinstance(case.get("reason"), str):
            item["reason"] = case["reason"][:500]
        if kind == "guest" and isinstance(case.get("runtime_frontier"), dict):
            item["runtime_frontier"] = {
                k: "".join(c for c in value[:1000] if c == "\t" or 32 <= ord(c) != 127)
                for k, value in case["runtime_frontier"].items()
                if k in FRONTIER_KEYS and isinstance(value, str)
            }
        if kind == "guest" and case["id"] == "host-runtime-ns2-exefs" and "variants" in case:
            variants = case["variants"]
            if not isinstance(variants, dict) or len(variants) > 64:
                raise ValueError("invalid format variants")
            item["variants"] = {}
            for name, variant in variants.items():
                if not IDENT.fullmatch(str(name)) or not isinstance(variant, dict) or variant.get("status") not in STATES:
                    raise ValueError("invalid format variant")
                entry = {"status": variant["status"]}
                if HEX256.fullmatch(str(variant.get("sha256", ""))):
                    entry["sha256"] = variant["sha256"]
                if isinstance(variant.get("reason"), str):
                    entry["reason"] = variant["reason"][:500]
                item["variants"][name] = entry
            if item["status"] == "PASS" and (not variants or any(v["status"] != "PASS" or "sha256" not in v for v in item["variants"].values())):
                raise ValueError("inconsistent successful format aggregate")
        normalized.append(item)
    result = {"source_pair": pair, "status": raw["status"], "cases": normalized,
              "profile": {"host": "linux-host-components", "guest": "linux-host-guest", "radv": "ps5-radv"}[kind],
              "ps5_hardware": "NOT_TESTED", "gpu_first_frame": "NOT_TESTED",
              "ns2_guest": "NOT_TESTED"}
    if kind == "guest":
        native=raw.get("existing_native_run")
        if isinstance(native,dict) and type(native.get("run_id")) is int and native["run_id"]>0 and SHA.fullmatch(str(native.get("engine_sha",""))):
            result["existing_native_run"]={"run_id":native["run_id"],"engine_sha":native["engine_sha"]}
        result["build"] = raw.get("build") if raw.get("build") in STATES else "NOT_TESTED"
        for key in ("binary_sha256", "compile_commands_sha256"):
            if HEX256.fullmatch(str(raw.get(key, ""))):
                result[key] = raw[key]
        if type(raw.get("compile_units")) is int:
            result["compile_units"] = raw["compile_units"]
    if kind == "radv":
        result["driver_runtime"] = "NOT_TESTED"
        result["driver_build"] = raw.get("driver_build") if raw.get("driver_build") in STATES else "NOT_TESTED"
        result["compile_requested"] = raw.get("compile_requested") is True
        pins = raw.get("driver_pins", {})
        result["driver_pins"] = {k: v for k, v in pins.items() if k in ("boilerplate", "ps5-vulkan-tools", "ps5-mesa", "ps5-payload-sdk-fork") and SHA.fullmatch(str(v))} if isinstance(pins, dict) else {}
        result["driver_pins_verified"] = raw.get("driver_pins_verified") is True
        for key in ("driver_archive_sha256", "driver_active_inputs_sha256"):
            if HEX256.fullmatch(str(raw.get(key, ""))):
                result[key] = raw[key]
        if type(raw.get("driver_archive_members")) is int:
            result["driver_archive_members"] = raw["driver_archive_members"]
        if result["compile_requested"] and (result["driver_build"] != "PASS" or not result["driver_pins_verified"] or len(result["driver_pins"]) != 4 or not all(k in result for k in ("driver_archive_sha256", "driver_active_inputs_sha256", "driver_archive_members")) or result["driver_archive_members"] <= 0):
            result["status"] = "FAIL"
    for k in ("error", "runner", "vulkan_backend"):
        if isinstance(raw.get(k), str):
            result[k] = raw[k][:500]
    if isinstance(raw.get("errors"), list):
        result["errors"] = [s[:500] for s in raw["errors"][:10] if isinstance(s, str)]
    if not pair or not normalized or any(c["status"] != "PASS" for c in normalized):
        result["status"] = "FAIL"
    if kind == "guest" and result["build"] != "PASS":
        result["status"] = "FAIL"
    return result

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--kind", choices=("host", "guest", "radv"), required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--job-result", choices=("success", "failure", "cancelled", "skipped"), required=True)
    args = p.parse_args()
    run, attempt, sha = (os.environ[k] for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA"))
    if not run.isdigit() or not attempt.isdigit() or not SHA.fullmatch(sha):
        raise SystemExit("invalid CI identity")
    try:
        report = read_report(args.input, args.kind)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report = {"status": "BLOCKED", "source_pair": None, "cases": [],
                  "error": str(exc)[:500], "ps5_hardware": "NOT_TESTED"}
    report.update({"schema": 1, "suite": args.kind, "run_id": int(run),
                   "attempt": int(attempt), "testbench_sha": sha,
                   "ci_job_result": args.job_result,
                   "run_url": "https://github.com/" + os.environ["GITHUB_REPOSITORY"] + "/actions/runs/" + run})
    if args.job_result != "success" and report["status"] == "PASS":
        report["status"] = "FAIL"
    folder = Path("reports") / args.kind
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{run}-{attempt}.json"
    target.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    target.with_suffix('.md').write_text(render(report, args.input.parent), encoding='utf-8')
    print(target.with_suffix('.md'))
    print(target)

if __name__ == "__main__":
    main()
