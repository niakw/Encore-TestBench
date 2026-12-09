"""Render human-readable diagnostics from bounded CI report and log data."""
from collections import Counter
import html
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import quote

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
TRACE = re.compile(r'File "([^"\n]+)", line (\d+)')
COMPILER = re.compile(r"([^\s:]+):(\d+)(?::\d+)?:\s*(?:fatal )?error:")
CMAKE = re.compile(r"CMake Error at ([^:\s]+):(\d+)")
ERROR = re.compile(r"AssertionError|(?:fatal )?error:|CMake Error|Traceback|FAILED:|No space left|undefined reference|ninja: build stopped|(?:Runtime|Value|FileNotFound|Key|Type|OSError)Error:|EDEN_GUEST_FAIL|EDEN_CORE_FIXTURE_FAIL|\bTIMEOUT\b|timed out after|Segmentation fault|AddressSanitizer|UndefinedBehaviorSanitizer", re.I)

# Runtime configuration messages can contain 'timeout' or 'error:' without
# representing a failure. Severity is supplied by the actual log producer.
RUNTIME_RECORD = re.compile(r"^\[\s*\d+(?:\.\d+)?\]\s+\S+\s+<(Trace|Debug|Info|Warning|Error|Critical)>\s+([^\s:]+):(\d+):(\S+):")
ACTUAL_TIMEOUT = re.compile(r"^\s*(?:TIMEOUT(?:\s|:|$)|.*\btimed out after \d+)", re.I)


def diagnostic_match(line, pattern):
    record = RUNTIME_RECORD.match(line)
    if record and record.group(1) in ("Trace", "Debug", "Info", "Warning"):
        return False
    # Delimiters in the merged artifact are not diagnostic records.
    if line.startswith("--- "):
        return False
    if re.search(r"\btimeout\b", line, re.I) and not ACTUAL_TIMEOUT.search(line):
        return bool(pattern.search(re.sub(r"\btimeout\b", "", line, flags=re.I)))
    return bool(pattern.search(line))


FRONTIER_KEYS = ("last_pass", "first_fail", "last_stage", "first_critical", "first_error",
                 "first_unmapped_write", "last_record", "last_ipc_reply",
                 "last_syncpoint_target", "last_syncpoint_query",
                 "pending_syncpoints", "main_wait_stack")


def scan_runtime_streams(result, stderr, guest_log):
    """Scan complete emitted records before temp files or bounded logs disappear."""
    found = {}
    for kind, path in (("result", result), ("stderr", stderr), ("guest", guest_log)):
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as stream:
            while raw := stream.readline(65536):
                if not raw.endswith(b"\n"):
                    # Discard an incomplete/oversized line, not subsequent records.
                    while raw and not raw.endswith(b"\n"):
                        raw = stream.readline(65536)
                    continue
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                line = "".join(c for c in line if c == "\t" or 32 <= ord(c) != 127)
                if kind == "result" and re.fullmatch(r"[A-Za-z0-9_]+\t(?:PASS|FAIL)", line):
                    if line.endswith("\tFAIL"):
                        found.setdefault("first_fail", line[:1000])
                    else:
                        found["last_pass"] = line[:1000]
                elif kind == "stderr":
                    if re.fullmatch(r"EDEN_BOOT_STAGE stage=[A-Za-z0-9_]+", line):
                        found["last_stage"] = line[:1000]
                    elif re.fullmatch(r"EDEN_HOST_GUEST_WAIT_SYNCPT pending_ids=[0-9]+ captured=[0-9]+", line):
                        found["pending_syncpoints"] = line[:1000]
                    elif re.fullmatch(
                            r"EDEN_HOST_GUEST_UNWIND tid=85 depth=[0-7] fp=0x[0-9a-f]+ ra=0x[0-9a-f]+",
                            line):
                        # Preserve the existing one-shot main guest stack,
                        # never a synthetic pass or an unbounded log stream.
                        frames = found.setdefault("main_wait_stack", [])
                        if len(frames) < 8:
                            frames.append(line[:1000])
                elif kind == "guest":
                    record = RUNTIME_RECORD.match(line)
                    if not record:
                        continue
                    found["last_record"] = line[:1000]
                    if record.group(1) == "Critical":
                        found.setdefault("first_critical", line[:1000])
                    elif record.group(1) == "Error":
                        found.setdefault("first_error", line[:1000])
                    if record.group(1) == "Error" and "EDEN_GUEST_FIRST_UNMAPPED_WRITE " in line:
                        found.setdefault("first_unmapped_write", line[:1000])
                    # No new native logging. Preserve the earliest existing
                    # NVMap/GMMU range rejection instead of reducing a genuine
                    # ioctl failure to an opaque xvfb-run exit status.
                    if ("MapBufferEx rejected: subrange outside NvMap allocation" in line
                            or "Legacy private NVMap mapping refused:" in line
                            or "Fixed GPU map outside allocation" in line):
                        found.setdefault("first_gpu_map_rejection", line[:1000])
                    if "ThrowFatalError: Threw fatal error" in line:
                        found.setdefault("first_guest_fatal", line[:1000])
                    for key, marker in (("last_ipc_reply", "EDEN_HOST_NS2_IPC_REPLY "),
                                        ("last_syncpoint_target", "EDEN_HOST_NS2_SYNCPT_TARGET "),
                                        ("last_syncpoint_query", "EDEN_HOST_NS2_SYNCPT_QUERY ")):
                        if marker in line:
                            found[key] = line[:1000]
    if "main_wait_stack" in found:
        found["main_wait_stack"] = "\n".join(found["main_wait_stack"])
    return found


def bounded_capture(path, limit=2_000_000):
    """Keep both ends of a stream, with complete line boundaries and an honest gap."""
    if not path.is_file() or path.is_symlink():
        return b""
    with path.open("rb") as stream:
        head = stream.read(limit)
        if stream.read(1) == b"":
            return head
        half = limit // 2
        head = head[:half]
        head = head[:head.rfind(b"\n") + 1]
        stream.seek(-half, 2)
        tail = stream.read(half)
        split = tail.find(b"\n")
        tail = tail[split+1:] if split >= 0 else b""
        return head + b"[... middle omitted at capture ...]\n" + tail



def archive_runtime_streams(folder, streams, *, phase, limit=16_000_000):
    """Preserve each allowlisted test log separately; never archive guest storage.
    A cap or a partial final line is recorded, not silently called complete.
    """
    folder.mkdir(parents=True, exist_ok=True)
    records = []
    for name, path in streams.items():
        record = {"name": name, "status": "MISSING"}
        records.append(record)
        if not path.is_file() or path.is_symlink():
            continue
        try:
            size = path.stat().st_size
            payload = bounded_capture(path, limit)
            dest = folder / name
            dest.write_bytes(payload)
            with path.open("rb") as stream:
                if size:
                    stream.seek(-1, 2)
                    final_newline = stream.read(1) == b"\n"
                else:
                    final_newline = True
            record.update(status="COMPLETE" if size <= limit else "CAPPED",
                          original_bytes=size, retained_bytes=len(payload),
                          retained_sha256=hashlib.sha256(payload).hexdigest(),
                          final_line_complete=final_newline)
        except OSError as exc:
            record.update(status="ERROR", reason=str(exc)[:240])
    receipt = {"phase": phase, "streams": records,
               "scope": "emitted host test logs only; producer sampling and abrupt-stop losses remain possible"}
    (folder / "manifest.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def runtime_frontier(paths):
    """Report only observations within the last capture; never infer causal order
    across separate stdout, stderr and guest log streams."""
    for path in paths:
        streams = {}
        stream = None
        for line in read_log(path).splitlines():
            if re.fullmatch(r"--- capture \d+/\d+ ---", line):
                streams = {}
                stream = None
            elif line.startswith("--- ") and line.endswith(" ---"):
                stream = line[4:-4]
            elif stream in ("result.tsv", "stderr.log", "eden_log.txt"):
                streams.setdefault(stream, []).append(line)
        if not streams:
            continue
        receipts = [line for line in streams.get("result.tsv", [])
                    if re.fullmatch(r"[A-Za-z0-9_]+\t(?:PASS|FAIL)", line)]
        stages = [line for line in streams.get("stderr.log", [])
                  if re.fullmatch(r"EDEN_BOOT_STAGE stage=[A-Za-z0-9_]+", line)]
        records = [line for line in streams.get("eden_log.txt", [])
                   if RUNTIME_RECORD.match(line)]
        first_fail = next((line for line in receipts if line.endswith("\tFAIL")), None)
        first_critical = next((line for line in records
                               if RUNTIME_RECORD.match(line).group(1) == "Critical"), None)
        first_error = next((line for line in records
                            if RUNTIME_RECORD.match(line).group(1) == "Error"), None)
        first_unmapped_write = next((line for line in records
                                     if RUNTIME_RECORD.match(line).group(1) == "Error"
                                     and "EDEN_GUEST_FIRST_UNMAPPED_WRITE " in line), None)
        last_pass = next((line for line in reversed(receipts) if line.endswith("\tPASS")), None)
        if receipts or stages or records:
            return {"last_pass": last_pass, "first_fail": first_fail,
                    "last_stage": stages[-1] if stages else None,
                    "first_critical": first_critical, "first_error": first_error,
                    "first_unmapped_write": first_unmapped_write,
                    "last_record": records[-1] if records else None}
    return {}


def plain(value):
    s = html.escape(str(value), quote=False).replace("\n", " ").replace("\r", " ")
    for c in "|[]*_" + chr(96):
        s = s.replace(c, "&#" + str(ord(c)) + ";")
    return s

def read_log(path):
    if not path.is_file() or path.is_symlink() or any(p.is_symlink() for p in path.parents):
        return ""
    with path.open("rb") as f:
        data = f.read(2_000_000)
        if path.stat().st_size > 2_000_000:
            f.seek(max(2_000_000, path.stat().st_size-2_000_000))
            data += b"\n[... middle omitted; full log in artifact ...]\n" + f.read(2_000_000)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", data.decode("utf-8", errors="replace"))
    return "".join(c for c in text if c in "\n\t" or 32 <= ord(c) != 127).replace("\\n", "\n").replace("\\'", "'")

def location(raw, line, report, staged_canonical=False):
    pair = report.get("source_pair") or {}
    rel = raw.split("/engine/", 1)[1] if "/engine/" in raw else raw
    staged = re.fullmatch(r"/[^\r\n]*/encore-linux-headless\.[a-f0-9]{24}/source/(src/[^/\r\n]+(?:/[^/\r\n]+)*)", raw)
    if staged_canonical and staged:
        rel = "vendor/encore-active/eden/" + staged.group(1)
    if not rel.startswith(("tools/", "headless/", "vendor/", "src/")) or ".." in rel.split("/"):
        return plain(raw) + ":" + str(line) + " (generated/staged/external; production mapping unverified)"
    if rel.startswith("vendor/"):
        repo = os.environ.get("REPORT_VENDOR_REPO", "niakw/Prospero.Eden-Encore-vendor")
        sha = pair.get("vendor")
        rel = rel[7:]
    else:
        repo = os.environ.get("REPORT_ENGINE_REPO", "niakw/ProsperoEden-Encore")
        sha = pair.get("engine")
    if not REPO.fullmatch(repo) or not re.fullmatch(r"[a-f0-9]{40}", str(sha)):
        return plain(raw) + ":" + str(line)
    return f"[{plain(rel)}:{line}](https://github.com/{repo}/blob/{sha}/{quote(rel, safe='/')}#L{line}) (reported location)"

def findings(paths, report, staged_canonical=False):
    locations, excerpts, seen = [], [], set()
    for path in paths:
        lines = read_log(path).splitlines()
        hits = [i for i, line in enumerate(lines) if diagnostic_match(line, ERROR)]
        for i in dict.fromkeys(hits[:12] + hits[-3:]):
            context = lines[max(0, i-2):i+4]
            for line in context:
                m = TRACE.search(line) or COMPILER.search(line) or CMAKE.search(line)
                if m and m.groups()[:2] not in seen and len(locations)<15:
                    seen.add(m.groups()[:2])
                    locations.append(location(m.group(1), int(m.group(2)), report, staged_canonical))
            snippet = "\n".join(l[:1000] for l in context)
            if snippet and snippet not in excerpts and len(excerpts)<12:
                excerpts.append(snippet)
    return locations, excerpts

def render(report, root):
    root = Path(root)
    cases = report.get("cases", [])
    counts = Counter(c["status"] for c in cases)
    kind = report["suite"]
    out = [f"# Encore TestBench — {kind.upper()} — run {report['run_id']} / attempt {report['attempt']}", "",
           f"**Result: {plain(report['status'])}** · CI: {plain(report['ci_job_result'])} · [Original CI and full artifacts]({report['run_url']})", "",
           "## 1. Summary", "",
           f"**{counts['PASS']}/{len(cases)}** recorded checks passed; {counts['FAIL']} failed; {counts['TIMEOUT']} timed out; {counts['BLOCKED']} blocked.", "",
           "## 2. Source provenance", "", "| Field | Value |", "|---|---|"]
    for k,v in (report.get("source_pair") or {}).items():
        out.append(f"| {plain(k)} | {plain(v)} |")
    for k in ("testbench_sha","profile","vulkan_backend","build","driver_build","compile_requested","driver_pins_verified","driver_archive_sha256","driver_active_inputs_sha256","driver_archive_members","binary_sha256","compile_commands_sha256","compile_units"):
        if k in report:
            out.append(f"| {plain(k)} | {plain(report[k])} |")
    for k,v in report.get("driver_pins", {}).items():
        out.append(f"| {plain(k)} | {plain(v)} |")
    out += ["","## 3. Individual checks","","| Test | Status | Evidence | Seconds |","|---|---|---|---:|"]
    for c in cases:
        out.append(f"| {plain(c['id'])} | **{plain(c['status'])}** | {plain(c.get('evidence','guest fixture'))} | {plain(c.get('seconds','—'))} |")
    if not cases:
        out.append("| No case executed | NOT_TESTED | Preparation/build blocked | — |")
    out += ["","## 4. Failure diagnostics",""]
    failures = [(c["id"],c.get("reason",""),[root/"report-logs"/(c["id"]+".log"),root/(c["id"]+".log"),root/c["id"]/"validator.log",root/c["id"]/"stderr.log",root/c["id"]/"user/log/eden_log.txt"]) for c in cases if c["status"]!="PASS"]
    if kind=="guest" and report.get("build")!="PASS":
        failures.insert(0,("host-build",report.get("error",""),[root/"build.log"]))
    if not failures and report["status"]!="PASS":
        failures.append(("suite-preparation-or-publication",report.get("error",""),[]))
    if not failures:
        out += ["No failed checks recorded.",""]
    for name,reason,paths in failures:
        loc, snippets = findings(paths,report)
        out += [f"### {plain(name)}","",f"**Recorded failure:** {plain(reason or 'non-passing result')}","","**Reported file / line:**",""]
        out += ["- "+x for x in loc] if loc else ["Not established by available log evidence."]
        out += ["","**Diagnostic and code context from original logs:**",""]
        for snippet in snippets:
            out += ["    "+line for line in snippet.splitlines()]+[""]
        if not snippets:
            out += ["No matching diagnostic excerpt retained; consult the original CI artifact.",""]
        out += ["**Triage:** root cause not automatically certified. Reconcile generated harnesses and production source ownership before modifying the engine; resolve the first causal error and rerun.",""]
    if report.get("error") or report.get("errors"):
        out += ["### Suite-level errors","",plain(report.get("error","")),""] + ["- "+plain(s) for s in report.get("errors",[])]+[""]
    out += ["## 5. Qualification limits","","| Capability | State |","|---|---|","| Physical PS5 | NOT_TESTED |","| Full guest GPU first frame | NOT_TESTED |","| NS2 guest execution | NOT_TESTED |"]
    if kind=="radv":
        out.append("| Physical RADV driver runtime | NOT_TESTED |")
    return "\n".join(out)+"\n"
