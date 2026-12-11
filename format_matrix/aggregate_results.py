#!/usr/bin/env python3
"""Merge the three independent Linux runners without inventing gameplay PASS."""
import argparse
import hashlib
import json
from pathlib import Path
try:
    from .parameter_bench import validate_plan
except ImportError:
    from parameter_bench import validate_plan


def merge(shards, plan, generation="all", suite="all"):
    expected=[s for s in plan["scenarios"] if
              (generation=="all" or s["game"].startswith(generation.lower()+"-")) and
              (suite=="all" or s["suite"]==suite)]
    grouped={s["id"]:i for i,names in enumerate(plan["shards"]) for s in
             plan["scenarios"] if s["id"] in names}
    by_id={}
    digests=set()
    errors=[]
    for shard in range(3):
        receipt=shards / ("eden-format-parameter-results-shard-"+str(shard)) / "results.json"
        if not receipt.is_file() or receipt.is_symlink():
            errors.append("Missing actual runner receipt for shard "+str(shard))
            continue
        report=json.loads(receipt.read_text())
        if report.get("schema")!=1 or report.get("shard_index")!=shard:
            errors.append("Invalid shard identity "+str(shard))
            continue
        digest=report.get("runtime_sha256")
        if not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):
            errors.append("Invalid runtime SHA-256 for shard "+str(shard))
        else:
            digests.add(digest)
        actual=report.get("cases")
        if not isinstance(actual,list):
            errors.append("Missing game cases in shard "+str(shard))
            continue
        for case in actual:
            if not isinstance(case,dict) or not isinstance(case.get("id"),str):
                errors.append("Malformed game evidence on shard "+str(shard))
                continue
            key=case["id"]
            if key in by_id or grouped.get(key)!=shard:
                errors.append("Duplicate or misrouted case "+key)
            else:
                by_id[key]=case
    required={s["id"] for s in expected}
    missing=required-set(by_id)
    extra=set(by_id)-required
    if missing: errors.append("Unexecuted expected scenarios: "+str(sorted(missing)))
    if extra: errors.append("Unexpected scenarios: "+str(sorted(extra)))
    if len(digests)!=1: errors.append("Workers did not execute identical runtime SHA-256")
    observed=[by_id[s["id"]] for s in expected if s["id"] in by_id]
    expected_pad_edges={
        "neutral": [], "confirm": ["1","2","3"],
        "confirm-four": ["1","2","3","4"],
        "confirm-four-move": ["1","2","3","4","5"],
        "confirm-four-move-fire": ["1","2","3","4","5","6"],
    }
    # The runner must prove more than an exit code: validate the exact case
    # identity, pad stimuli, orderly native teardown and real capture contract.
    # An image or mock pad read is never a gameplay/PS5 qualification.
    bad=[]
    for spec in expected:
        case=by_id.get(spec["id"])
        if case is None:
            continue
        reasons=[]
        identity={"game":spec["game"],"format":spec["file"],
                  "backend":spec["backend"],"players":spec["players"],
                  "pad":spec["pad"],
                  "generation":spec["game"].split("-",1)[0].upper()}
        for field,value in identity.items():
            if case.get(field)!=value:
                reasons.append("wrong_"+field)
        if case.get("status")!="RUNTIME_EXIT_0" or case.get("exit_code")!=0:
            reasons.append("native_exit")
        if not case.get("process_generation_verified") or (
                case.get("observed_process_generation")!=identity["generation"]):
            reasons.append("guest_generation")
        if not case.get("host_pad_slots_verified"):
            reasons.append("pad_slots")
        lifecycle=case.get("lifecycle_reached",[])
        if not isinstance(lifecycle,list) or not {
                "core_shutdown","core_destroyed","HEADLESS_COMPLETE"
            }.issubset(lifecycle):
            reasons.append("native_teardown")
        if (case.get("host_mock_pad_steps")!=expected_pad_edges[spec["pad"]] or
                case.get("host_pad_stimulus_delivered") is not (spec["pad"]!="neutral")):
            reasons.append("pad_stimulus")
        if case.get("guest_consumed_input") is not False or (
                case.get("sustained_gameplay") is not False or
                case.get("PS5_validated") is not False):
            reasons.append("unsubstantiated_gameplay_claim")
        if spec["backend"]=="vulkan":
            frame=case.get("image")
            if (not isinstance(frame,dict) or
                    not frame.get("valid_ppm") or
                    not frame.get("nonuniform") or
                    not case.get("host_vulkan_presented_nonuniform_frame")):
                reasons.append("vulkan_capture")
        else:
            if (case.get("image",{}).get("present") is not False or
                    case.get("null_observe_ms")!=spec["null_observe_ms"]):
                reasons.append("null_observation")
        if reasons:
            bad.append({"id":spec["id"],"reasons":reasons})
    if bad: errors.append("Unqualified runtime outcomes: "+str(bad))
    return {"schema":1,"status":"PASS" if not errors else "FAIL",
            "expected_scenarios":len(expected),"actually_executed":len(observed),
            "runtime_sha256":next(iter(digests)) if len(digests)==1 else None,
            "PS5_validated":False,"sustained_gameplay":False,
            "cases":observed,"errors":errors}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shards",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    parser.add_argument("--generation",choices=("all","NS1","NS2"),default="all")
    parser.add_argument("--suite",choices=("all","new-format","legacy-param","route-next",
                        "ns2-format-return","nsp-romfs-causal","post-menu"),default="all")
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    report=merge(args.shards,validate_plan(),args.generation,args.suite)
    (args.out/"results.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps({k:report[k] for k in ("status","expected_scenarios","actually_executed","errors")}))
    return 0 if report["status"]=="PASS" else 1


if __name__=="__main__":
    raise SystemExit(main())
