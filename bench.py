#!/usr/bin/env python3
"""Run existing Encore checks on one exact engine/vendor pair; never build PS5."""
import argparse
import hashlib
import platform
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
SHA = re.compile(r"[0-9a-f]{40}")
LEVELS = {"source-selection", "format-fixture", "host-component", "vulkan-component"}

def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args],
                                   text=True, timeout=30).strip()

def clean(path):
    if git(path, "status", "--porcelain", "--untracked-files=normal",
           "--ignore-submodules=all"):
        raise ValueError(f"dirty checkout: {path}")

def provenance(engine):
    if Path(git(engine, "rev-parse", "--show-toplevel")).resolve() != engine:
        raise ValueError("engine must be the checkout root")
    vendor = engine / "vendor"
    if Path(git(vendor, "rev-parse", "--show-toplevel")).resolve() != vendor:
        raise ValueError("vendor submodule is not initialized")
    if not (vendor / "encore-active").is_dir():
        raise ValueError("missing active vendor source tree")
    e, v = git(engine, "rev-parse", "HEAD"), git(vendor, "rev-parse", "HEAD")
    pin = git(engine, "rev-parse", "HEAD:vendor")
    override = git(engine, "rev-parse", "HEAD:encore-overrides")
    if not all(SHA.fullmatch(x) for x in (e, v, pin, override)) or v != pin:
        raise ValueError("engine/vendor gitlink mismatch")
    clean(engine)
    clean(vendor)
    ov = engine / "encore-overrides"
    if (ov / ".git").exists():
        if git(ov, "rev-parse", "HEAD") != override:
            raise ValueError("overrides gitlink mismatch")
        clean(ov)
    return {"engine": e, "vendor": v, "overrides_gitlink": override,
            "overrides_checked_out": (ov / ".git").exists(),
            "engine_cmake_blob": git(engine, "rev-parse", "HEAD:headless/CMakeLists.txt"),
            "vendor_active_tree": git(vendor, "rev-parse", "HEAD:encore-active"),
            "dependency_manifest_sha256": hashlib.sha256((engine / "tools/deps.json").read_bytes()).hexdigest()}

def load_cases(path):
    cases = json.loads(path.read_text())
    ids = set()
    for c in cases:
        if not re.fullmatch(r"[a-z0-9-]+", c["id"]) or c["id"] in ids:
            raise ValueError("invalid or duplicate case ID")
        ids.add(c["id"])
        if c["evidence"] not in LEVELS or not c["commands"] or not 1 <= c["timeout"] <= 900:
            raise ValueError("invalid case specification")
    if not cases:
        raise ValueError("empty corpus")
    return cases

def run_case(engine, case, logs):
    start = time.monotonic()
    log = logs / (case["id"] + ".log")
    status, reason = "PASS", ""
    with tempfile.TemporaryDirectory(prefix="encore-bench-") as tmp, log.open("w") as out:
        for command in case["commands"]:
            args = [x.replace("{tmp}", tmp).replace("{bench}", str(ROOT)) for x in command]
            if args[0] == "python":
                args = [sys.executable, "-B", *args[1:]]
            out.write(repr(args) + "\n")
            out.flush()
            try:
                remaining = case["timeout"] - (time.monotonic() - start)
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, case["timeout"])
                proc = subprocess.Popen(args, cwd=engine, stdout=out,
                                        stderr=subprocess.STDOUT, start_new_session=True,
                                        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
                try:
                    code = proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
                    raise
                if code:
                    status, reason = "FAIL", f"exit {code}"
                    break
            except subprocess.TimeoutExpired:
                status, reason = "TIMEOUT", "case deadline exceeded"
                break
            except OSError as exc:
                status, reason = "BLOCKED", str(exc)
                break
    if status != "PASS":
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 4000))
            tail = stream.read().decode("utf-8", errors="replace")
        print(case["id"], "failure log tail:", tail, flush=True)
    return {"id": case["id"], "evidence": case["evidence"],
            "formats": case["formats"], "status": status, "reason": reason,
            "seconds": round(time.monotonic() - start, 2), "log": log.name}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--report", type=Path, default=Path("report.json"))
    parser.add_argument("--case", action="append", default=[])
    args = parser.parse_args()
    engine, report = args.engine.resolve(), args.report.resolve()
    if report.is_relative_to(engine):
        parser.error("report must be outside engine checkout")
    report.parent.mkdir(parents=True, exist_ok=True)
    logs = report.parent / (report.stem + "-logs")
    logs.mkdir(exist_ok=True)
    data = {"schema": 1, "source_pair": None, "cases": [], "errors": [],
            "profile": "linux-host-components",
            "runner": platform.platform(),
            "vulkan_backend": os.environ.get("ENCORE_TEST_VULKAN_BACKEND", "unverified host ICD"),
            "guest_execution": "NOT_TESTED", "gpu_first_frame": "NOT_TESTED",
            "ps5_hardware": "NOT_TESTED"}
    try:
        cases = load_cases(ROOT / "cases.json")
        requested = set(args.case)
        if requested - {c["id"] for c in cases}:
            raise ValueError("unknown case ID")
        data["source_pair"] = provenance(engine)
        for case in cases:
            if not requested or case["id"] in requested:
                result = run_case(engine, case, logs)
                data["cases"].append(result)
                print(result["id"], result["status"], result["reason"], flush=True)
        if provenance(engine) != data["source_pair"]:
            raise ValueError("source provenance changed during run")
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        data["errors"].append(str(exc))
    data["status"] = ("PASS" if data["cases"] and not data["errors"] and
                      all(c["status"] == "PASS" for c in data["cases"]) else "FAIL")
    report.write_text(json.dumps(data, indent=2) + "\n")
    print("Host suite:", data["status"], "| Guest/PS5: NOT_TESTED")
    return 0 if data["status"] == "PASS" else 1

if __name__ == "__main__":
    sys.exit(main())
