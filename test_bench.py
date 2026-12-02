#!/usr/bin/env python3
"""Offline checks for the TestBench orchestrator, not the emulator."""
import json
from pathlib import Path
import tempfile
import unittest
from bench import load_cases
from radv import CHECKS
from unified_report import complete_inventory,suite_status,jit_witness_status
from report_markdown import findings

ROOT=Path(__file__).resolve().parent

class Gate(unittest.TestCase):
    def test_inventory(self):
        report={"status":"PASS","cases":[{"id":"a","status":"PASS"}]}
        complete_inventory(report,["a","b"])
        self.assertEqual(report["cases"][1]["status"],"NOT_TESTED")
        self.assertEqual(suite_status(report,"host"),"BLOCKED")

    def test_failure_not_hidden(self):
        report={"status":"PASS","cases":[{"id":"a","status":"FAIL"}]}
        complete_inventory(report,["a"])
        self.assertEqual(suite_status(report,"host"),"FAIL")

    def test_runtime_independent(self):
        report={"status":"FAIL","cases":[{"id":"game","status":"BLOCKED"},
                {"id":"game-input","status":"PASS"}]}
        self.assertEqual(suite_status(report,"guest"),"BLOCKED")
        report["cases"][1]["status"]="FAIL"
        self.assertEqual(suite_status(report,"guest"),"FAIL")

    def test_independent_jit_receipts(self):
        log="\n".join(("INTEGRATION WITNESS: public-nso",
                       "NSO actual receipt",
                       "INTEGRATION WITNESS PASS: public-nso",
                       "INTEGRATION WITNESS: lse",
                       "INTEGRATION WITNESS FAIL: lse exit 1"))
        self.assertEqual(jit_witness_status(log,"public-nso","NSO actual receipt"),"PASS")
        self.assertEqual(jit_witness_status(log,"public-nso","missing receipt"),"NOT_TESTED")
        self.assertEqual(jit_witness_status(log,"lse","LSE receipt"),"FAIL")
        self.assertEqual(jit_witness_status("INTEGRATION WITNESS PASS: public-nso","public-nso","NSO actual receipt"),"NOT_TESTED")
        self.assertEqual(jit_witness_status(log+"\nINTEGRATION WITNESS: public-nso","public-nso","NSO actual receipt"),"NOT_TESTED")

    def test_manifest(self):
        self.assertGreaterEqual(len(load_cases(ROOT/"cases.json")),41)
        games=json.loads((ROOT/"games.json").read_text())
        self.assertEqual(len({g["id"] for g in games}),6)
        for generation in ("NS1","NS2"):
            self.assertEqual(sum(g["generation"]==generation for g in games),3)
        self.assertEqual(len(CHECKS),5)

if __name__=="__main__":
    unittest.main()
