#!/usr/bin/env python3
"""Qualify Encore's PS5 RADV source and cross-build its real archive by default."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from bench import provenance, run_case, git

PINS = ("boilerplate", "ps5-vulkan-tools", "ps5-mesa", "ps5-payload-sdk-fork")
CHECKS = (
    ("radv-integration-contract", ["python", "tools/check-ps5-mihawk-radv-contract.py"], "source-selection"),
    ("radv-maintained-inputs", ["python", "tools/radv-active-inputs.py", "--self-test"], "source-selection"),
    ("radv-vendor-installer", ["python", "tools/check-vendored-radv-fork.py"], "source-selection"),
    ("radv-ngg-mesh", ["python", "tools/check-ps5-radv-ngg-mesh-zero-host.py"], "host-component"),
    ("radv-arithmetic", ["python", "tools/check-ps5-radv-64bit-arithmetic-host.py"], "host-component"),
)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--compile-driver", dest="compile_driver", action="store_true",
                      help="cross-compile the driver (default; no emulator package)")
    mode.add_argument("--source-only", dest="compile_driver", action="store_false",
                      help="diagnostic source checks only")
    parser.set_defaults(compile_driver=True)
    args = parser.parse_args()
    engine, out = args.engine.resolve(), args.output.resolve()
    if out.is_relative_to(engine):
        parser.error("output must be outside engine checkout")
    out.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "source_pair": None, "profile": "ps5-radv",
              "status": "FAIL", "cases": [], "driver_build": "NOT_TESTED",
              "driver_runtime": "NOT_TESTED", "gpu_first_frame": "NOT_TESTED",
              "ps5_hardware": "NOT_TESTED", "compile_requested": args.compile_driver}
    def save():
        (out / "radv-report.json").write_text(json.dumps(report, indent=2) + "\n")
    save()
    def case(name, commands, level, timeout):
        result = run_case(engine, {"id": name, "commands": commands,
                                   "evidence": level, "formats": [],
                                   "timeout": timeout}, out)
        report["cases"].append(result)
        print(name, result["status"], flush=True)
        save()
        return result["status"] == "PASS"
    try:
        report["source_pair"] = provenance(engine)
        manifest = json.loads((engine / "tools/deps.json").read_text())
        items = {x["name"]: x for x in manifest["items"]}
        report["driver_pins"] = {name: items[name]["commit"] for name in PINS}
        for name, cmd, level in CHECKS:
            case(name, [cmd], level, 240)
        if args.compile_driver:
            # Existing Encore build uses sibling pinned dependency checkouts.
            # Do not silently relocate them or use a host system Mesa archive.
            os.environ.pop("PROSPEROEDEN_GIT_DEPS_ROOT", None)
            os.environ["PROSPEROEDEN_DEPS_OFFLINE"] = "1"
            os.environ.setdefault("EDEN_BUILD_JOBS", "4")
            ok = case("radv-pinned-deps", [["python", "tools/deps.py", "fetch", *PINS]],
                      "source-selection", 1800)
            if ok:
                report["driver_pins_verified"] = all(
                    git((engine / items[name]["path"]).resolve(), "rev-parse", "HEAD")
                    == items[name]["commit"] for name in PINS)
                if not report["driver_pins_verified"]:
                    raise ValueError("driver dependency pin mismatch")
                release = engine.parent / "mihawk-vulkan-review/.deps/native/radv-release"
                archive = release / "lib/libvulkan_radeon.ps5.a"
                stamp = release / "EDEN_ACTIVE_INPUTS_SHA256"
                ok = case("radv-cross-build", [["bash", "tools/build-radv-dependencies.sh"],
                           ["python", "tools/radv-active-inputs.py", "--check", str(stamp)]],
                          "driver-cross-compile", 9600)
                if ok:
                    source_hash = stamp.read_text().strip()
                    if not re.fullmatch(r"[a-f0-9]{64}", source_hash):
                        raise ValueError("invalid active source stamp")
                    members = subprocess.check_output(["llvm-ar-18", "t", str(archive)], text=True, timeout=60).splitlines()
                    symbols = subprocess.check_output(["llvm-nm-18", "--defined-only", "--extern-only", str(archive)], text=True, timeout=120)
                    if not members or not any(line.split()[-1:] == ["radv_GetInstanceProcAddr"] for line in symbols.splitlines()):
                        raise ValueError("missing RADV entry point or empty driver archive")
                    with archive.open("rb") as stream:
                        report["driver_archive_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
                    report["driver_active_inputs_sha256"] = source_hash
                    report["driver_archive_members"] = len(members)
                    report["driver_build"] = "PASS"
                else:
                    report["driver_build"] = "FAIL"
            else:
                report["driver_build"] = "BLOCKED"
        if provenance(engine) != report["source_pair"]:
            raise ValueError("source pair changed")
        if all(c["status"] == "PASS" for c in report["cases"]) and (
                not args.compile_driver or report["driver_build"] == "PASS"):
            report["status"] = "PASS"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
        if args.compile_driver and report["driver_build"] == "NOT_TESTED":
            report["driver_build"] = "BLOCKED"
        print(str(exc), file=sys.stderr)
    finally:
        save()
    return 0 if report["status"] == "PASS" else 1

if __name__ == "__main__":
    sys.exit(main())
