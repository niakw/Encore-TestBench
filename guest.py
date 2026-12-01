#!/usr/bin/env python3
"""Execute original Encore NRO fixtures using the engine's own Linux host build."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from bench import provenance

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    engine, out = args.engine.resolve(), args.output.resolve()
    if out.is_relative_to(engine):
        parser.error("output must be outside engine")
    out.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "source_pair": None, "profile": "linux-host",
              "generation": "NS1-style NRO", "build": "NOT_TESTED",
              "cases": [], "gpu_first_frame": "NOT_TESTED", "ns2_guest": "NOT_TESTED",
              "ps5_hardware": "NOT_TESTED", "status": "FAIL"}
    path = out / "guest-report.json"
    def save():
        path.write_text(json.dumps(report, indent=2) + "\n")
    save()
    try:
        report["source_pair"] = provenance(engine)
        save()
        start = time.monotonic()
        # The existing engine Makefile explicitly selects offline dependencies
        # and a Linux host build. No native package, SDK build or source patch.
        with (out / "build.log").open("w") as log:
            build = subprocess.run(["make", "test"], cwd=engine, stdout=log,
                                   stderr=subprocess.STDOUT, timeout=6000)
        report["build"] = "PASS" if build.returncode == 0 else "FAIL"
        report["build_seconds"] = round(time.monotonic() - start, 2)
        save()
        if build.returncode:
            with (out / "build.log").open("rb") as stream:
                stream.seek(max(0, (out / "build.log").stat().st_size - 8000))
                print(stream.read().decode("utf-8", errors="replace"), file=sys.stderr)
            raise RuntimeError(f"engine host build/test failed: {build.returncode}; see build.log")
        exe = engine / "build/headless-host/eden-headless"
        with exe.open("rb") as f:
            report["binary_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
        database = engine / "build/headless-host/compile_commands.json"
        with database.open("rb") as f:
            report["compile_commands_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
        report["compile_units"] = len(json.loads(database.read_text()))
        save()
        # Every session starts with a fresh user directory. The engine's receipt
        # validator, not a TestBench emulator, checks the guest and lifecycle.
        for name, flags, negative in (
            ("core-homebrew", ["--services"], False),
            ("core-integration", ["--services", "--integration"], False),
            ("core-fp-wrong", ["--services"], True),
            ("core-threads-wrong", ["--services"], True),
        ):
            session = out / name
            session.mkdir()
            (session / "user").mkdir()
            item = {"id": name, "negative_control": negative, "status": "FAIL"}
            report["cases"].append(item)
            save()
            fixture = engine / "build/fixture" / (name + ".nro")
            with fixture.open("rb") as f:
                item["fixture_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
            try:
                with (session / "result.tsv").open("w") as stdout, (session / "stderr.log").open("w") as stderr:
                    run = subprocess.run([str(exe), str(fixture)], cwd=session,
                                         stdout=stdout, stderr=stderr, timeout=120)
                item["exit_code"] = run.returncode
                with (session / "validator.log").open("w") as log:
                    check = subprocess.run([sys.executable, "-B", str(engine / "headless/check.py"),
                                            str(session), *flags], stdout=log,
                                           stderr=subprocess.STDOUT, timeout=30)
                item["validator_exit_code"] = check.returncode
                if negative:
                    guest_log = (session / "user/log/eden_log.txt").read_text()
                    receipt = (session / "result.tsv").read_text().splitlines()
                    # A crash, timeout or unrelated loader failure is not a
                    # successful negative control.
                    ok = (run.returncode == 0 and check.returncode != 0 and
                          guest_log.count("EDEN_CORE_FIXTURE_FAIL") == 1 and
                          "EDEN_CORE_FIXTURE_PASS" not in guest_log and
                          "guest_exit_callback\tPASS" in receipt and
                          receipt[-2:] == ["core_destroyed\tPASS", "HEADLESS_COMPLETE\tPASS"])
                else:
                    ok = run.returncode == 0 and check.returncode == 0
                item["status"] = "PASS" if ok else "FAIL"
            except subprocess.TimeoutExpired:
                item["status"] = "TIMEOUT"
            except (OSError, ValueError) as exc:
                item["reason"] = str(exc)
            print(name, item["status"], flush=True)
            save()
        if provenance(engine) != report["source_pair"]:
            raise RuntimeError("source pair changed during qualification")
        if all(c["status"] == "PASS" for c in report["cases"]) and len(report["cases"]) == 4:
            report["status"] = "PASS"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
        print(str(exc), file=sys.stderr)
    finally:
        save()
    return 0 if report["status"] == "PASS" else 1

if __name__ == "__main__":
    sys.exit(main())
