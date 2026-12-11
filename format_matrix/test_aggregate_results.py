"""The distributed matrix must reject missing runtime, input or capture proof.

These tests use synthetic receipts deliberately: no synthesized frame is
counted as actual gameplay or as a PS5 validation.
"""
import copy
import hashlib
import tempfile
from pathlib import Path
import json
import unittest

from format_matrix import parameter_bench
from format_matrix import aggregate_results


def receipts(plan, root):
    digest=hashlib.sha256(b"test-runtime-pinned").hexdigest()
    for shard, names in enumerate(plan["shards"]):
        folder=root/("eden-format-parameter-results-shard-"+str(shard))
        folder.mkdir(parents=True)
        cases=[]
        for name in names:
            spec=next(s for s in plan["scenarios"] if s["id"]==name)
            pad_edges={
                "neutral":[],"confirm":["1","2","3"],
                "confirm-four":["1","2","3","4"],
                "confirm-four-move":["1","2","3","4","5"],
                "confirm-four-move-fire":["1","2","3","4","5","6"],
            }[spec["pad"]]
            cases.append({
                "id":name,"game":spec["game"],"format":spec["file"],
                "backend":spec["backend"],"players":spec["players"],
                "pad":spec["pad"],"generation":spec["game"][:3].upper(),
                "observed_process_generation":spec["game"][:3].upper(),
                "status":"RUNTIME_EXIT_0","exit_code":0,
                "process_generation_verified":True,
                "host_pad_slots_verified":True,
                "host_mock_pad_steps":pad_edges,
                "host_pad_stimulus_delivered":spec["pad"]!="neutral",
                "lifecycle_reached":["core_shutdown","core_destroyed","HEADLESS_COMPLETE"],
                "guest_consumed_input":False,"sustained_gameplay":False,
                "PS5_validated":False,
                "host_vulkan_presented_nonuniform_frame":spec["backend"]=="vulkan",
                "image":({"present":True,"valid_ppm":True,"nonuniform":True}
                         if spec["backend"]=="vulkan" else {"present":False}),
                "null_observe_ms":spec.get("null_observe_ms"),
            })
        (folder/"results.json").write_text(json.dumps({
            "schema":1,"shard_index":shard,"runtime_sha256":digest,
            "shard_status":"EXECUTED","cases":cases,
        }))
    return digest


class DistributedEvidenceContract(unittest.TestCase):
    def setUp(self):
        self.plan=parameter_bench.validate_plan()
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.digest=receipts(self.plan,self.root)

    def report(self):
        return aggregate_results.merge(self.root,self.plan)

    def mutate(self,case_id,field,value):
        shard=next(i for i,names in enumerate(self.plan["shards"])
                   if case_id in names)
        path=self.root/("eden-format-parameter-results-shard-"+str(shard))/"results.json"
        report=json.loads(path.read_text())
        case=next(c for c in report["cases"] if c["id"]==case_id)
        case[field]=value
        path.write_text(json.dumps(report))

    def test_exact_ten_cases_still_pass_without_gameplay_claim(self):
        r=self.report()
        self.assertEqual((r["status"],r["expected_scenarios"],
                          r["actually_executed"]),( "PASS",11,11))
        self.assertEqual(r["runtime_sha256"],self.digest)
        self.assertFalse(r["PS5_validated"])
        self.assertFalse(r["sustained_gameplay"])

    def test_paired_move_and_fire_proofs_remain_distinct(self):
        r=self.report()
        move=next(x for x in r["cases"] if x["id"]=="izdoom-nsp-level-move-only")
        fire=next(x for x in r["cases"] if x["id"]=="izdoom-nsp-level-move-fire")
        self.assertEqual(move["host_mock_pad_steps"],["1","2","3","4","5"])
        self.assertEqual(fire["host_mock_pad_steps"],["1","2","3","4","5","6"])
        self.assertEqual(move["format"],fire["format"])
        self.assertFalse(move["guest_consumed_input"])
        self.assertFalse(fire["sustained_gameplay"])

    def test_neutral_does_not_claim_a_delivered_pad_event(self):
        self.mutate("buttonbreak-zbic-nsp-vulkan","host_pad_stimulus_delivered",True)
        self.assertIn("pad_stimulus",str(self.report()["errors"]))

    def test_post_menu_missing_fire_is_not_silently_qualified(self):
        self.mutate("izdoom-nsp-level-move-fire","host_mock_pad_steps",
                    ["1","2","3","4","5"])
        r=self.report()
        self.assertEqual(r["status"],"FAIL")
        self.assertIn("pad_stimulus",str(r["errors"]))

    def test_missing_native_teardown_is_not_a_pass(self):
        self.mutate("izdoom-pfs0-vulkan","lifecycle_reached",["core_shutdown"])
        self.assertIn("native_teardown",str(self.report()["errors"]))

    def test_wrong_game_and_format_are_rejected(self):
        self.mutate("buttonbreak-nx-pad","format","main.nsp")
        self.assertIn("wrong_format",str(self.report()["errors"]))

    def test_missing_renderer_frame_is_not_accepted(self):
        self.mutate("buttonbreak-ns2-nsp-pad",
                    "host_vulkan_presented_nonuniform_frame",False)
        self.assertIn("vulkan_capture",str(self.report()["errors"]))

    def test_neutral_means_no_host_pad_stimulus(self):
        self.mutate("buttonbreak-zbic-nsp-vulkan","host_mock_pad_steps",["1"])
        self.assertIn("pad_stimulus",str(self.report()["errors"]))

    def test_unfounded_gameplay_claim_is_not_accepted(self):
        self.mutate("buttonbreak-two-users","guest_consumed_input",True)
        self.assertIn("unsubstantiated_gameplay_claim",str(self.report()["errors"]))

    def test_missing_worker_digest_is_rejected(self):
        f=self.root/"eden-format-parameter-results-shard-1"/"results.json"
        x=json.loads(f.read_text()); x["runtime_sha256"]="0"*64
        f.write_text(json.dumps(x))
        self.assertIn("identical runtime SHA-256",str(self.report()["errors"]))


if __name__=="__main__":
    unittest.main()
