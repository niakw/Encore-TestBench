#!/usr/bin/env python3
"""Classify actual PS5 P0 sessions without equating host checkmarks with gameplay.

Optional local-only input: original PS5 log ZIP. Never ship this archive to CI.
Every result is scoped by Title ID, attempt and engine SHA. Heap shader misses
without title attribution stay UNATTRIBUTED, never silently assigned to FC27.
"""
from __future__ import annotations
import argparse
import json
import re
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

TARGETS = {
    "za": ("0100f43008c44000", "positive control: gameplay confirmation requires console"),
    "pokopia": ("0400a3a01ee4c000", "native GPU 3D/Compute MME"),
    "dkb": ("040074a01bf12000", "native GPU 3D/Compute MME"),
    "mkw": ("0400c3f00006e000", "guest A64 thread and JIT target"),
    "fc27": ("0100c49025d3e000", "shader translation and world-versus-HUD image"),
}
KV = re.compile(r"(?:^| )([a-z_]+)=([^ ]+)")
HEX = re.compile(r"^[0-9a-f]{40}$")
TITLE = re.compile(r"^[0-9a-f]{16}$")
# Shipping Puller fatal format. The diagnostic precedes "macro=" and may
# contain spaces; ordinary KV parsing would incorrectly truncate its cause.
MME_DETAIL = re.compile(
    r"cause=(.{1,96}?) macro=(0x[0-9a-f]+) pc=(0x[0-9a-f]+) consumed=([0-9]+)/([0-9]+)",
    re.IGNORECASE,
)
# Added by the maintained Puller on the fatal path only. This is the
# rejected OUTPUT register, distinct from the invoked macro number.
MME_EMITTED = re.compile(r"(?:^| )emitted=(0x[0-9a-f]+)\b", re.IGNORECASE)

def fields(line):
    return dict(KV.findall(line))

def read_zip(path):
    if not zipfile.is_zipfile(path):
        raise ValueError("not a ZIP archive")
    output={}
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.is_dir(): continue
            if info.filename not in {"session-boundaries.log","session-failures.log","heap.log"}:
                continue
            if info.file_size > 2_000_000 or info.compress_size > 2_000_000:
                raise ValueError("oversized log member")
            if info.filename in output: raise ValueError("duplicate log member")
            output[info.filename]=archive.read(info).decode("utf-8","replace")
    if not {"session-boundaries.log","session-failures.log"} <= output.keys():
        raise ValueError("missing canonical session receipts")
    return output

def classify(raw):
    sessions=defaultdict(lambda: {"phases":set(),"failures":[],"first_gpu":None,
                                   "last_gpu":None,"sha":set(),"guest_fault":False,
                                   "first_mme_rejection":None})
    ids={value[0] for value in TARGETS.values()}
    unscoped_pc_faults=defaultdict(int)
    for line in raw.get("session-boundaries.log","").splitlines():
        if not line.startswith("EDEN_SESSION_BOUNDARY_V1 "): continue
        f=fields(line)
        title=f.get("title","").lower()
        if title not in ids or not TITLE.fullmatch(title): continue
        try: attempt=int(f["attempt"])
        except (ValueError,KeyError):continue
        if not 0 < attempt < 1000: continue
        s=sessions[(title,attempt)]
        if HEX.fullmatch(f.get("sha","")):s["sha"].add(f["sha"])
        s["phases"].add(f.get("phase","unknown"))
        try:
            gpu=int(f["gpu_completed"])
            if gpu >= 0:
                if s["first_gpu"] is None: s["first_gpu"]=gpu
                s["last_gpu"]=gpu
        except (KeyError,ValueError):pass
    for line in raw.get("session-failures.log","").splitlines():
        if line.startswith("EDEN_NS2_GUEST_FAULT_V1 "):
            f=fields(line)
            title=f.get("title","").lower()
            if title in ids and f.get("pc")=="0x4":
                # A guest fault is evidence of a failed attempt even when
                # session-failures.log lacks a separate failure envelope.
                # Never attribute an unnumbered fault to every title attempt.
                try:
                    attempt=int(f["attempt"])
                    match=(title,attempt) if 0 < attempt < 1000 else None
                except (KeyError,ValueError):
                    matches=[key for key in sessions if key[0]==title]
                    match=matches[0] if len(matches)==1 else None
                if match is not None and match in sessions:
                    sessions[match]["guest_fault"]=True
                else:
                    unscoped_pc_faults[title]+=1
            continue
        if not line.startswith("EDEN_SESSION_FAILURE_V1 "):continue
        f=fields(line)
        title=f.get("title","").lower()
        if title not in ids: continue
        try: attempt=int(f["attempt"])
        except (KeyError,ValueError):continue
        if not 0 < attempt < 1000:continue
        s=sessions[(title,attempt)]
        if HEX.fullmatch(f.get("sha","")):s["sha"].add(f["sha"])
        reason=line.split(" reason=",1)[-1].lower() if " reason=" in line else ""
        if "mme interpreter" in reason or "macro fifo" in reason:
            reason_code="MME_FATAL"
            detail=MME_DETAIL.search(reason)
            # Never attribute an unscoped GPU error to another Title ID,
            # attempt or build. Preserve the earliest specific rejection.
            if detail and s["first_mme_rejection"] is None:
                cause,macro,pc,consumed,total=detail.groups()
                s["first_mme_rejection"]={
                    "cause":cause.strip(), "macro":macro.lower(), "pc":pc.lower(),
                    "consumed":int(consumed), "fifo_words":int(total),
                }
                emitted=MME_EMITTED.search(reason)
                if emitted:
                    s["first_mme_rejection"]["emitted_method"]=emitted.group(1).lower()
        elif "guest thread" in reason and ("pc=0x4" in reason or "unmapped" in reason):
            reason_code="GUEST_PC_FATAL"
        elif "shader" in reason:
            reason_code="SHADER_FATAL"
        else:
            reason_code="OTHER_FATAL"
        s["failures"].append(reason_code)
    results={}
    for name,(title,frontier) in TARGETS.items():
        attempts=sorted(k for k in sessions if k[0]==title)
        failures=[f for k in attempts for f in sessions[k]["failures"]]
        failures.extend("GUEST_PC_FATAL" for k in attempts if sessions[k]["guest_fault"])
        mixed=any(len(sessions[k]["sha"])>1 for k in attempts)
        known_shas=sorted({sha for k in attempts for sha in sessions[k]["sha"]})
        if len(known_shas)>1:mixed=True
        if not attempts and not unscoped_pc_faults[title]:status="NOT_TESTED"
        elif mixed:status="INVALID_MIXED_SHA"
        elif failures:status="FAIL"
        elif unscoped_pc_faults[title]:status="INDETERMINATE_GUEST_FAULT"
        else:status="NO_FATAL_UNQUALIFIED"
        graphics=sum(max(0,(sessions[k]["last_gpu"] or 0)-
                            (sessions[k]["first_gpu"] or 0)) for k in attempts)
        results[name]={
            "title":title,"attempts":len(attempts),"status":status,
            "first_missing":("mme_execution" if "MME_FATAL" in failures else
                             "guest_a64_thread_dispatch" if "GUEST_PC_FATAL" in failures or
                             unscoped_pc_faults[title] else
                             "faithful_frame_and_gameplay_unverified"),
            "failure_kinds":sorted(set(failures)),
            "mme_rejections":[
                {"attempt":key[1], **sessions[key]["first_mme_rejection"]}
                for key in attempts if sessions[key]["first_mme_rejection"] is not None
            ],
            "unscoped_guest_pc_faults":unscoped_pc_faults[title],
            "gpu_completed_delta":graphics,
            "destroyed_attempts":sum("title_destroyed" in sessions[k]["phases"] for k in attempts),
            "source_shas":known_shas,
            "frontier":frontier,
        }
    # The heap stream does not associate these shader keys with a Title ID.
    lines=raw.get("heap.log","").splitlines()
    misses=[line for line in lines if "EDEN_VULKAN_SHADER_MISS " in line]
    failures=[line for line in misses if "success=0 " in line]
    reasons=[line for line in lines if "EDEN_VULKAN_SHADER_REJECT " in line]
    return {"schema":1,"scope":"PS5 console receipts (not visual gameplay)",
            "gameplay":"NOT_QUALIFIED_BY_LOGS",
            "results":results,
            "shader_failures_unattributed":len(failures),
            "shader_miss_attempts_unattributed":len(misses),
            "shader_rejection_reasons_unattributed":len(reasons)}

def selftest():
    s1="a"*40
    a=("EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400a3a01ee4c000 "
       "attempt=2 phase=title_resolved gpu_completed=10\n"
       "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400c3f00006e000 "
       "attempt=3 phase=title_resolved gpu_completed=12\n"
       "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0100f43008c44000 "
       "attempt=1 phase=title_resolved gpu_completed=0\n"
       "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0100f43008c44000 "
       "attempt=1 phase=title_destroyed gpu_completed=200\n")
    b=("EDEN_SESSION_FAILURE_V1 sha="+s1+" title=0400a3a01ee4c000 "
       "attempt=2 reason=Rendering failed: native MME interpreter failure\n"
       "EDEN_NS2_GUEST_FAULT_V1 sha="+s1+" title=0400c3f00006e000 pc=0x4\n"
       "EDEN_SESSION_FAILURE_V1 sha="+s1+" title=0400c3f00006e000 "
       "attempt=3 reason=guest thread Prepare Thread pc=0x4 unmapped\n")
    x=classify({"session-boundaries.log":a,"session-failures.log":b,
                "heap.log":"EDEN_VULKAN_SHADER_MISS kind=graphics success=0 cpu_ns=100\n"})
    assert x["results"]["pokopia"]["status"]=="FAIL"
    assert x["results"]["pokopia"]["first_missing"]=="mme_execution"
    assert x["results"]["mkw"]["first_missing"]=="guest_a64_thread_dispatch"
    assert x["results"]["za"]["status"]=="NO_FATAL_UNQUALIFIED"
    assert x["results"]["za"]["gpu_completed_delta"]==200
    assert x["results"]["fc27"]["status"]=="NOT_TESTED"
    assert x["shader_failures_unattributed"]==1
    assert classify({})["results"]["za"]["status"]=="NOT_TESTED"
    # The first fatal A64 record can arrive without a session-failure envelope.
    # One known MKW attempt is unambiguous and must never be scored healthy.
    only_pc=classify({"session-boundaries.log":(
        "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400c3f00006e000 "
        "attempt=3 phase=title_resolved gpu_completed=12\n"),
        "session-failures.log":(
        "EDEN_NS2_GUEST_FAULT_V1 title=0400c3f00006e000 pc=0x4\n")})
    assert only_pc["results"]["mkw"]["status"]=="FAIL"
    assert only_pc["results"]["mkw"]["failure_kinds"]==["GUEST_PC_FATAL"]
    # Multiple attempts: an unnumbered failure may not contaminate both.
    multi_pc=classify({"session-boundaries.log":(
        "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400c3f00006e000 "
        "attempt=1 phase=title_resolved gpu_completed=10\n"
        "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400c3f00006e000 "
        "attempt=2 phase=title_resolved gpu_completed=12\n"),
        "session-failures.log":(
        "EDEN_NS2_GUEST_FAULT_V1 title=0400c3f00006e000 pc=0x4\n")})
    assert multi_pc["results"]["mkw"]["status"]=="INDETERMINATE_GUEST_FAULT"
    assert multi_pc["results"]["mkw"]["unscoped_guest_pc_faults"]==1
    assert multi_pc["results"]["mkw"]["failure_kinds"]==[]
    # An explicit attempt remains attributable even when another attempt exists.
    numbered=classify({"session-boundaries.log":(
        "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400c3f00006e000 "
        "attempt=1 phase=title_resolved gpu_completed=10\n"
        "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400c3f00006e000 "
        "attempt=2 phase=title_resolved gpu_completed=12\n"),
        "session-failures.log":(
        "EDEN_NS2_GUEST_FAULT_V1 title=0400c3f00006e000 attempt=2 pc=0x4\n")})
    assert numbered["results"]["mkw"]["status"]=="FAIL"
    assert numbered["results"]["mkw"]["unscoped_guest_pc_faults"]==0
    # The current fatal Puller supplies a bounded causal fingerprint.
    # An older generic error must remain an MME fatal with NO invented cause.
    details=classify({"session-boundaries.log":(
        "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=0400a3a01ee4c000 "
        "attempt=2 phase=title_resolved gpu_completed=10\n"
        "EDEN_SESSION_BOUNDARY_V1 sha="+s1+" title=040074a01bf12000 "
        "attempt=1 phase=title_resolved gpu_completed=4\n"),
        "session-failures.log":(
        "EDEN_SESSION_FAILURE_V1 sha="+s1+" title=0400a3a01ee4c000 "
        "attempt=2 reason=Rendering failed: native MME interpreter or register "
        "access failure: cause=invalid guest MME register read "
        "macro=0xe10 pc=0x14 consumed=3/8 emitted=0xe25\n"
        "EDEN_SESSION_FAILURE_V1 sha="+s1+" title=040074a01bf12000 "
        "attempt=1 reason=Rendering failed: native MME interpreter or register access failure\n")})
    p=details["results"]["pokopia"]
    assert p["status"]=="FAIL" and p["mme_rejections"]==[{
        "attempt":2,"cause":"invalid guest mme register read",
        "macro":"0xe10","pc":"0x14","consumed":3,"fifo_words":8,
        "emitted_method":"0xe25"}]
    assert details["results"]["dkb"]["status"]=="FAIL"
    assert details["results"]["dkb"]["mme_rejections"]==[]
    assert details["results"]["mkw"]["mme_rejections"]==[]
    print("P0_CONSOLE_FRONTIER_SELFTEST_PASS attempts=1 title_isolation=1 "
          "mme=1 mme_detail=1 emitted_register=1 pc4=1 pc4_unscoped=1 "
          "not_gameplay=1 no_shader_misattribution=1")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--selftest",action="store_true")
    parser.add_argument("--console-zip",type=Path)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.selftest:selftest()
    if args.console_zip:
        result=classify(read_zip(args.console_zip))
        rendered=json.dumps(result,sort_keys=True,indent=2)+"\n"
        if args.output:
            args.output.parent.mkdir(parents=True,exist_ok=True)
            args.output.write_text(rendered)
        else:sys.stdout.write(rendered)
    elif not args.selftest:
        parser.error("--console-zip or --selftest required")

if __name__=="__main__":
    main()
