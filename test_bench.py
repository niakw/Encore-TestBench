#!/usr/bin/env python3
"""Offline checks for the TestBench orchestrator, not the emulator."""
import json
import os
import hashlib
from pathlib import Path
import tempfile
import struct
import threading
import time
import unittest
from bench import load_cases
from publish_report import read_report
from radv import CHECKS
from unified_report import complete_inventory,suite_status,jit_witness_status,exact_diagnostics,diagnostic_cases,syncpoint_evidence,focused_guest_ids
from report_markdown import findings, location, runtime_frontier, scan_runtime_streams, bounded_capture, archive_runtime_streams
from host_runtime import services_exefs, validate_exefs_receipt, classify_game_observation, GAME_PREFIX, lifecycle_receipt, validate_vulkan_frame, require_ns2_graph, NS2_GRAPH_OWNERS, NS2_GRAPH_REQUIRED_DEFINITIONS, ns2_gpu_image_boundary, ns2_gpu_draw_coverage, ns2_gpu_tic_resolution, ns2_unverified_capture_history, ns2_first_low_guest_read, ns2_host_pad_stimulus_receipt, read_host_input_receipts
from game_pool import load_catalog, select_games, select_scope_games, is_ns1_post_input_recovery, has_reviewed_sustained_host_pass, require_proof, require_validation, RECEIPTS, GATES
from retire_passed import retire_verified
from frame_evidence import qualifies_frame
from guest import guest_suite_status, prepare_external_game_asset, stage_verified_external_sd_nro, ns2_host_input_plan, map_guest_games, run_gpu_bounded
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent

class Gate(unittest.TestCase):
    def test_pool_executes_two_isolated_titles_and_preserves_receipt_order(self):
        titles=[{'id':f'game-{i}'} for i in range(5)]
        lock=threading.Lock()
        live=0
        peak=0
        def run_one(game):
            nonlocal live,peak
            with lock:
                live+=1
                peak=max(peak,live)
            time.sleep(.025)
            with lock:
                live-=1
            return {'id':game['id'],'status':'BLOCKED'}
        observed=map_guest_games(titles,run_one,workers=2)
        self.assertEqual([x['id'] for x in observed],[x['id'] for x in titles])
        self.assertEqual(peak,2)
        self.assertTrue(all(x['status']=='BLOCKED' for x in observed))
        with self.assertRaisesRegex(ValueError,'Unsafe game-pool'):
            map_guest_games(titles,run_one,workers=3)

    def test_single_gpu_per_runner_with_two_active_input_workers(self):
        titles=[{'id':f'vulkan-{i}'} for i in range(4)]
        input_lock=threading.Lock()
        gpu_slot=threading.BoundedSemaphore(1)
        active_input=0
        peak_input=0
        active_gpu=0
        peak_gpu=0
        def fake_game(g):
            nonlocal active_input,peak_input,active_gpu,peak_gpu
            with input_lock:
                active_input+=1
                peak_input=max(peak_input,active_input)
            time.sleep(.025)
            def capture():
                nonlocal active_gpu,peak_gpu
                with input_lock:
                    active_gpu+=1
                    peak_gpu=max(peak_gpu,active_gpu)
                time.sleep(.025)
                with input_lock:
                    active_gpu-=1
            run_gpu_bounded(gpu_slot,capture)
            with input_lock:
                active_input-=1
            return {'id':g['id'],'status':'PASS'}
        observed=map_guest_games(titles,fake_game,workers=2)
        self.assertEqual([x['id'] for x in observed],[x['id'] for x in titles])
        self.assertEqual(peak_input,2)
        self.assertEqual(peak_gpu,1)

    def test_parallel_pool_keeps_successes_when_one_title_raises(self):
        games=[{'id':f'case-{i}'} for i in range(4)]
        def fake(g):
            if g['id']=='case-2':
                raise ValueError('bad guest fixture')
            return [{'id':g['id'],'status':'PASS'}]
        results=map_guest_games(games,fake,workers=2)
        self.assertEqual([x[0]['id'] for x in results],
                         [g['id'] for g in games])
        self.assertEqual(results[2][0]['status'],'FAIL')
        self.assertEqual(results[2][1]['status'],'BLOCKED')
        self.assertEqual([results[i][0]['status'] for i in (0,1,3)],
                         ['PASS']*3)

    def test_native_late_pad_receipts_survive_renderer_log_over_2mb(self):
        # The real NS2 post-title stimulus starts after 26 seconds. A Vulkan
        # prefix-only reader could drop every PadRead/NPad receipt while
        # accepting an unrelated first-frame image.
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "stderr.log"
            guest = Path(td) / "guest.log"
            prefix = b"ordinary Vulkan diagnostics before post-title input\n" * 55000
            self.assertGreater(len(prefix), 2_000_000)
            out.write_bytes(prefix + (
                b"EDEN_HOST_PAD_STIMULUS stage=mock_read step=1 button=plus\n"
                b"EDEN_HOST_PAD_STIMULUS stage=mock_read step=2 button=a\n"
                b"EDEN_HOST_PAD_STIMULUS stage=mock_read step=3 button=a\n"))
            guest.write_bytes(b"ordinary guest telemetry\n" * 100000 + (
                b"[ 27.101] Service.HID <Info> EDEN_HOST_GUEST_HID_EDGE "
                b"buttons=0000000000000400 rising=0000000000000400 "
                b"sample=101 wrote=true\n"
                b"[ 29.101] Service.HID <Info> EDEN_HOST_GUEST_HID_EDGE "
                b"buttons=0000000000000001 rising=0000000000000001 "
                b"sample=201 wrote=true\n"))
            mock = read_host_input_receipts(out,
                b"EDEN_HOST_PAD_STIMULUS stage=mock_read")
            published = read_host_input_receipts(guest,
                b"EDEN_HOST_GUEST_HID_EDGE buttons=")
            proof = ns2_host_pad_stimulus_receipt(mock, published)
            self.assertEqual(proof["mock_read_steps"], [1, 2, 3])
            self.assertEqual(proof["boundary"], "GUEST_NPAD_PUBLISHED")
            self.assertEqual({int(edge["rising"], 16)
                              for edge in proof["guest_hid_edges"]}, {0x400, 0x1})
            with self.assertRaisesRegex(ValueError, "bounded evidence budget"):
                read_host_input_receipts(out, b"EDEN_HOST_PAD_STIMULUS",
                                         max_bytes=2_000_000)
            out.write_bytes(b"EDEN_HOST_PAD_STIMULUS stage=mock_read step=1 "
                            b"button=plus\n" * 40)
            with self.assertRaisesRegex(ValueError, "Unbounded"):
                read_host_input_receipts(out, b"EDEN_HOST_PAD_STIMULUS",
                                         max_lines=32)

    def test_ns1_after_splash_avoids_plus_exit_without_weaker_npad_proof(self):
        # The publisher's 2048 exits on Plus. A/Up/Right uses the same
        # real NPad publication, and must not validate missing right input.
        mock = "".join(
            f"EDEN_HOST_PAD_STIMULUS stage=mock_read step={i} button={button}\n"
            for i,button in enumerate(("a", "up", "right"),1))
        guest = "".join(
            "[ 18.101] Service.HID <Info> EDEN_HOST_GUEST_HID_EDGE "
            f"buttons={mask:016X} rising={mask:016X} sample={100+i} wrote=true\n"
            for i,mask in enumerate((0x1, 0x2000, 0x4000),1))
        proof = ns2_host_pad_stimulus_receipt(mock, guest, profile="gameplay")
        self.assertEqual(proof["mock_read_steps"], [1, 2, 3])
        self.assertEqual({int(x["rising"],16) for x in proof["guest_hid_edges"]},
                         {0x1,0x2000,0x4000})
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            ns2_host_pad_stimulus_receipt(mock.replace("step=1 button=a",
                "step=1 button=plus"), guest, profile="gameplay")
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            ns2_host_pad_stimulus_receipt(mock, guest, profile="confirm")

    def test_menu_gameplay_receipt_requires_reviewed_four_step_profile(self):
        mock = "".join(
            f"EDEN_HOST_PAD_STIMULUS stage=mock_read step={i} button={button}\n"
            for i, button in enumerate(("a", "a", "a", "up"), 1))
        guest = "".join(
            f"EDEN_HOST_GUEST_HID_EDGE buttons={mask:016X} rising={mask:016X} sample={i} wrote=true\n"
            for i, mask in enumerate((1, 1, 1, 0x2000), 1))
        proof = ns2_host_pad_stimulus_receipt(mock, guest, profile="menu-gameplay")
        self.assertEqual(proof["mock_read_steps"], [1, 2, 3, 4])
        self.assertEqual([int(edge["rising"], 16) for edge in proof["guest_hid_edges"]],
                         [1, 1, 1, 0x2000])
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            ns2_host_pad_stimulus_receipt(mock.replace("step=2 button=a", "step=2 button=up"),
                                         guest, profile="menu-gameplay")
        with self.assertRaises(ValueError):
            ns2_host_pad_stimulus_receipt(mock, guest, profile="gameplay")

    def test_four_confirmation_race_menu_receipt(self):
        mock = "".join(
            f"EDEN_HOST_PAD_STIMULUS stage=mock_read step={i} button=a\n"
            for i in range(1, 5))
        guest = "".join(
            f"EDEN_HOST_GUEST_HID_EDGE buttons={1:016X} rising={1:016X} sample={i} wrote=true\n"
            for i in range(1, 5))
        proof = ns2_host_pad_stimulus_receipt(mock, guest, profile="menu-four")
        self.assertEqual(proof["mock_read_steps"], [1, 2, 3, 4])
        self.assertEqual([int(edge["rising"], 16) for edge in proof["guest_hid_edges"]],
                         [1, 1, 1, 1])
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            ns2_host_pad_stimulus_receipt(mock.replace("step=4 button=a",
                "step=4 button=up"), guest, profile="menu-four")
        with self.assertRaises(ValueError):
            ns2_host_pad_stimulus_receipt(mock, guest, profile="menu-gameplay")

    def test_five_confirmation_original_vehicle_menu_receipt(self):
        mock = "".join(
            f"EDEN_HOST_PAD_STIMULUS stage=mock_read step={i} button=a\n"
            for i in range(1, 6))
        guest = "".join(
            f"EDEN_HOST_GUEST_HID_EDGE buttons={1:016X} rising={1:016X} sample={i} wrote=true\n"
            for i in range(1, 6))
        result = ns2_host_pad_stimulus_receipt(mock, guest, profile="menu-five")
        self.assertEqual(result["mock_read_steps"], [1, 2, 3, 4, 5])
        self.assertEqual([int(edge["rising"], 16) for edge in result["guest_hid_edges"]],
                         [1, 1, 1, 1, 1])
        with self.assertRaisesRegex(ValueError, "Duplicated"):
            ns2_host_pad_stimulus_receipt(mock + mock.splitlines(True)[0],
                                         guest, profile="menu-five")
        with self.assertRaises(ValueError):
            ns2_host_pad_stimulus_receipt(mock, guest, profile="menu-four")
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            ns2_host_pad_stimulus_receipt(
                mock.replace("step=5 button=a", "step=5 button=up"),
                guest, profile="menu-five")

    def test_pixelwheels_scoped_post_input_witness_only(self):
        # The original five-confirmation run now has its independent visual
        # review and clean core exit. It leaves P0 rotation without being
        # misclassified as a PS5 or full-duration gameplay graduation.
        manifest = json.loads((ROOT / "games.json").read_text())
        entry = next(e for e in load_catalog(ROOT)
                     if e.get("witness_id") == "ns1-pixelwheels")
        self.assertTrue(has_reviewed_sustained_host_pass(entry))
        with self.assertRaisesRegex(ValueError, "No unfinished Pixel Wheels post-input witness"):
            select_scope_games(ROOT, manifest, scope="ns1-pixelwheels")

    def test_native_pad_guest_memory_proof_is_distinct_from_mock_read(self):
        mock = ("EDEN_HOST_PAD_STIMULUS stage=mock_read step=1 button=plus\n"
                "EDEN_HOST_PAD_STIMULUS stage=mock_read step=2 button=a\n"
                "EDEN_HOST_PAD_STIMULUS stage=mock_read step=3 button=a\n")
        prior = ns2_host_pad_stimulus_receipt(mock, "")
        self.assertEqual(prior["boundary"], "MOCK_ONLY")
        self.assertEqual(prior["mock_read_steps"], [1, 2, 3])
        self.assertFalse(prior["guest_hid_edges"])
        guest = ("[  8.101] Service.HID <Info> "
                 "EDEN_HOST_GUEST_HID_EDGE buttons=0000000000000400"
                 " rising=0000000000000400 sample=813 wrote=true\n")
        after = ns2_host_pad_stimulus_receipt(mock, guest)
        self.assertEqual(after["boundary"], "GUEST_NPAD_PUBLISHED")
        self.assertEqual(after["guest_hid_edges"][0]["sample"], 813)
        self.assertIn("not game consumption", after["qualification"])
        guest_a = ("[  9.101] Service.HID <Info> "
                   "EDEN_HOST_GUEST_HID_EDGE buttons=0000000000000001"
                   " rising=0000000000000001 sample=912 wrote=true\n")
        paired = ns2_host_pad_stimulus_receipt(mock, guest + guest_a)
        self.assertEqual(paired["boundary"], "GUEST_NPAD_PUBLISHED")
        self.assertEqual({int(edge["rising"], 16) for edge in paired["guest_hid_edges"]},
                         {0x400, 0x1})
        with self.assertRaisesRegex(ValueError, "Duplicated"):
            ns2_host_pad_stimulus_receipt(mock + mock.splitlines()[0] + "\n", "")
        with self.assertRaisesRegex(ValueError, "Invalid"):
            ns2_host_pad_stimulus_receipt(mock, guest.replace(
                "rising=0000000000000400", "rising=0000000000000800"))

    def test_game_pool_all_registered_and_conservative_runtime_selection(self):
        catalogue = load_catalog(ROOT)
        self.assertEqual(len(catalogue), 93)
        self.assertEqual(sum(e["kind"] == "game" for e in catalogue), 84)
        self.assertEqual(sum(e["kind"] == "technical" for e in catalogue), 9)
        self.assertEqual(sum(e["generation"] == "NS1" and e["kind"] == "game" for e in catalogue), 70)
        self.assertEqual(sum(e["generation"] == "NS2" and e["kind"] == "game" for e in catalogue), 14)
        self.assertFalse(any(e["state"] == "graduated" for e in catalogue))
        manifest = json.loads((ROOT / "games.json").read_text())
        active = {e["witness_id"] for e in catalogue if e["state"] == "active"}
        validated = {e["witness_id"] for e in catalogue if e["state"] == "validated"}
        self.assertEqual({x["id"] for x in select_games(ROOT, manifest)}, active)
        focused = {x["id"] for x in select_games(ROOT, manifest, focused=True)}
        self.assertTrue(focused <= active)
        self.assertEqual(focused, active)
        self.assertFalse(focused & validated)
        for item in catalogue:
            if item["state"] == "validated":
                require_validation(item)
                self.assertEqual(item["validation"]["tier"], "vulkan_frame")
        for retired in ("ns1-2048","ns1-buttonbreak","ns2-nces","ns2-buttonbreak",
                        "ns1-clanbomber"):
            self.assertIn(retired, validated)
        button_break = next(x for x in manifest if x["id"] == "ns2-buttonbreak")
        self.assertEqual(button_break["sha256"],
                         "9b294f303d44dc0e5c71f18087609e1be9e6cf8897bc1366ba785c31743c2947")
        self.assertEqual(button_break["size"], 525828)
        self.assertEqual(button_break["generation"], "NS2")
        paired = next(x for x in manifest if x["id"] == "ns1-buttonbreak")
        self.assertEqual(paired["sha256"],
                         "f0e3d4ade58ea20cc2e3d03d8104dfb548bbb07b40cb0b5a686ea4ce8081e487")
        self.assertEqual(paired["size"], 305104)
        self.assertEqual(paired["generation"], "NS1")
        self.assertNotEqual(paired["sha256"], button_break["sha256"])


    def test_all_six_waiting_release_games_are_authenticated_and_not_silently_capped(self):
        games = json.loads((ROOT / "games.json").read_text())
        catalog = {e["witness_id"]: e for e in load_catalog(ROOT) if e.get("witness_id")}
        expected = {
            "ns1-enigma": (76358156, "1826ba51f8090d0627121ab2cc42054bc04b7fc1581e11f56c9f50a523179f95"),
            "ns1-switchfunkin": (328556163, "c55705da4fb049685a9663e35f6beee3f5682fdad6a1fabb2a6bd4f42540c28e"),
            "ns2-ounsu": (186145460, "f8ee9fdbb015dd516141382b25f6dd3a2d82c26119f6a92f2156b55eec169f8d"),
            "ns1-funkinnx": (737899156, "9bc8fb05ad59b4d85fa32fe8141f00a0bdb1dfe0eb322d23afa6019fb82ff81d"),
            "ns2-ringracers": (762891506, "0c1b2a5952b74024cd86d5f774a86c01dcee582f655ceac343f4519fc17406bc"),
            "ns1-supertuxkart": (728994451, "12d7c0c5d9dde2953270df5938b515ad3aebd4c049b39aebc2a866a403affb84"),
        }
        for gid, (size, checksum) in expected.items():
            item = next(g for g in games if g["id"] == gid)
            self.assertEqual(item["size"], size)
            self.assertEqual(item["sha256"], checksum)
            self.assertEqual(item["archive"], "zip")
            self.assertIn(catalog[gid]["state"], ("active", "validated"))
            if catalog[gid]["state"] == "validated":
                # A reviewed image retires a game from first-frame repeats;
                # it must carry the original auditable runtime receipt.
                require_validation(catalog[gid])
            if gid in ("ns2-ounsu", "ns2-ringracers"):
                # Both failed their first independent integrated NS2 run.
                # Hold only these proved cases, preserving the original case
                # IDs, run, artifact and source pair for future causal fixes.
                self.assertTrue(item.get("diagnostic_hold"))
                receipt = catalog[gid]["diagnostic_hold_observation"]
                self.assertEqual(receipt["run_id"], 48486890486)
                self.assertEqual(receipt["artifact_id"], 16373700588)
                self.assertEqual(receipt["case_id"], gid)
                self.assertEqual(receipt["engine_sha"],
                                 "96dc21aa3b79a4ee60159587389c539f18946be8")
                self.assertEqual(receipt["vendor_sha"],
                                 "d17eac64e152a598a04f787dc1431dd19fd31cfd")
            elif gid == "ns1-funkinnx":
                # Preserve the first authenticated regression: the unqualified
                # renderer frame is not a PASS and must not silently rerun.
                self.assertTrue(item.get("diagnostic_hold"))
                receipt = catalog[gid]["diagnostic_hold_observation"]
                self.assertEqual(receipt["run_id"], 48612698474)
                self.assertEqual(receipt["artifact_id"], 16437337990)
                self.assertEqual(receipt["case_id"], gid)
                self.assertEqual(receipt["engine_sha"],
                                 "318b578a1dc9d3d549581b63dea2e5f4bd4a4c71")
                self.assertEqual(receipt["vendor_sha"],
                                 "e9789ba9eee437efc0f6febfba57ffe200472214")
                self.assertFalse(receipt["full_gameplay"])
            else:
                self.assertFalse(item.get("diagnostic_hold", False))
        for gid in ("ns1-sdl-lopan", "ns1-tetrisnx", "ns1-nxquake2"):
            item = next(g for g in games if g["id"] == gid)
            self.assertTrue(item.get("diagnostic_hold"))
            receipt = catalog[gid]["diagnostic_hold_observation"]
            self.assertEqual(receipt["run_id"], 48612698474)
            self.assertEqual(receipt["artifact_id"], 16437337990)
            self.assertEqual(receipt["case_id"], gid)
            self.assertEqual(receipt["engine_sha"],
                             "318b578a1dc9d3d549581b63dea2e5f4bd4a4c71")
            self.assertEqual(receipt["vendor_sha"],
                             "e9789ba9eee437efc0f6febfba57ffe200472214")
            self.assertFalse(receipt["full_gameplay"])
        ns1_eligible = {g["id"] for g in games
                        if g["generation"] == "NS1"
                        and catalog[g["id"]]["state"] == "active"
                        and not g.get("diagnostic_hold")
                        and catalog[g["id"]].get("splash_only_observation") is None}
        ns2_eligible = {g["id"] for g in games
                        if g["generation"] == "NS2"
                        and catalog[g["id"]]["state"] == "active"
                        and not g.get("diagnostic_hold")}
        if ns1_eligible:
            ns1_selected = {g["id"] for g in select_scope_games(ROOT, games, scope="ns1-graphics")}
        else:
            with self.assertRaisesRegex(ValueError, "No active unheld NS1"):
                select_scope_games(ROOT, games, scope="ns1-graphics")
            ns1_selected = set()
        self.assertEqual(ns1_selected, ns1_eligible)
        if ns2_eligible:
            ns2_selected = {g["id"] for g in select_scope_games(
                ROOT, games, scope="ns2-graphics")}
            self.assertEqual(ns2_selected, ns2_eligible)
        else:
            with self.assertRaisesRegex(ValueError, "No active unheld NS2"):
                select_scope_games(ROOT, games, scope="ns2-graphics")
        for gid in expected:
            if catalog[gid]["state"] == "validated":
                self.assertNotIn(gid, ns1_selected | ns2_eligible)
            elif not next(g for g in games if g["id"] == gid).get("diagnostic_hold"):
                if catalog[gid]["generation"] == "NS1":
                    if catalog[gid].get("splash_only_observation") is not None:
                        # A reviewed LOADING-only image must never return
                        # to initial-frame qualification. Its original raw
                        # PASS remains readable on the separate post-input
                        # path instead of counting as first game content.
                        self.assertNotIn(gid, ns1_selected)
                        self.assertIn(gid, {g["id"] for g in select_scope_games(
                            ROOT, games, scope="ns1-after-splash")})
                        self.assertEqual(
                            catalog[gid]["splash_only_observation"]["proof"]["status"],
                            "PASS")
                    else:
                        self.assertIn(gid, ns1_selected)
                else:
                    self.assertIn(gid, ns2_eligible)
        from game_input import archive_extraction_limits
        self.assertGreaterEqual(archive_extraction_limits(
            next(g for g in games if g["id"] == "ns1-enigma"), 76358156)[2], 10015)
        self.assertGreaterEqual(archive_extraction_limits(
            next(g for g in games if g["id"] == "ns1-supertuxkart"), 728994451)[1],
            2 * 1024 * 1024 * 1024)
        self.assertEqual(archive_extraction_limits({"id": "tiny"}, 256),
                         (256 * 1024 * 1024, 512 * 1024 * 1024, 4096))

    def test_late_ns1_title_stage_requires_reviewed_distinct_proofs(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT)
                     if e.get("witness_id")}
        expected = {"ns1-switchfunkin", "ns1-supertuxkart"}
        for gid in expected:
            entry = catalogue[gid]
            require_validation(entry)
            self.assertFalse(entry.get("post_title_pending", False))
            self.assertEqual(entry["post_input_observation"]["run_id"], 48490470601)
            self.assertEqual(entry["post_input_observation"]["artifact_id"], 16374068813)
            self.assertEqual(entry["post_input_observation"]["host_padread_steps"],
                             [1, 2, 3])
            self.assertFalse(entry["post_input_observation"]["full_gameplay"])
            observed = entry["post_title_observation"]
            self.assertEqual(observed["run_id"], 48491921873)
            self.assertEqual(observed["artifact_id"], 16375707339)
            self.assertEqual(observed["host_padread_steps"], [1, 2, 3])
            self.assertFalse(observed["real_gameplay_confirmed"])
            self.assertFalse(observed["ps5_validated"])
        with self.assertRaisesRegex(ValueError, "No reviewed NS1 post-title input"):
            select_scope_games(ROOT, manifest, scope="ns1-late-title")
        kart = catalogue["ns1-supertuxkart"]
        self.assertEqual(kart["splash_only_observation"]["proof"]["run_id"],
                         48488782049)
        self.assertEqual(kart["validation"]["run_id"], 48490470601)
        self.assertNotEqual(
            kart["splash_only_observation"]["proof"]["frame_sha256"],
            kart["validation"]["frame_sha256"])
        self.assertEqual(kart["post_input_observation"]["classification"],
                         "PROFILE_SETUP_TEXT_MISSING")
        self.assertEqual(kart["post_title_observation"]["classification"],
                         "GUEST_CLEAN_EXIT_AFTER_THIRD_A_NO_IMAGE")
        self.assertEqual(catalogue["ns1-switchfunkin"]["post_input_observation"]
                         ["classification"], "TITLE_PRESS_ENTER")
        self.assertEqual(catalogue["ns1-switchfunkin"]["post_title_observation"]
                         ["classification"], "PSYCH_ENGINE_INTRO_SPLASH")
        self.assertEqual(catalogue["ns1-switchfunkin"]["post_title_observation"]
                         ["frame_sha256"],
                         "f8b526d9b4f4a5bfe2a88e9a32148a1e8731ac656e3ebd37f615653ccfb6cc65")
        self.assertFalse(catalogue["ns1-enigma"].get("post_title_pending", False))
        self.assertFalse(catalogue["ns2-devilutionx"].get("post_title_pending", False))

    def test_uzdoom_self_contained_ns2_freedoom_joins_live_gpu_witnesses(self):
        games = json.loads((ROOT / "games.json").read_text())
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT)
                     if e.get("witness_id")}
        game = next(g for g in games if g["id"] == "ns2-uzdoom")
        self.assertEqual(game["archive"], "zip")
        self.assertEqual(game["size"], 54037132)
        self.assertEqual(game["sha256"],
                         "477f65b7a85bc35994556466e04b5a9177f17249d32dfcf48c1b195ea6ef07d8")
        self.assertEqual(game["generation"], "NS2")
        self.assertEqual(catalogue[game["id"]]["state"], "active")
        self.assertTrue(game["host_input_probe"])
        self.assertNotIn("asset_external", game)
        # One real integrated renderer run obtained no GPFIFO/draw/present
        # and timed out. Preserving that failure does not certify the NRO
        # or permit another identical NS2-only CI run.
        self.assertTrue(game["diagnostic_hold"])
        observation = catalogue[game["id"]]["diagnostic_hold_observation"]
        self.assertEqual(observation["run_id"], 48489107971)
        self.assertEqual(observation["artifact_id"], 16374098589)
        self.assertEqual(observation["guest_status"], "TIMEOUT")
        self.assertEqual(observation["classification"],
                         "NO_DRAW_SYNCPT_192_PRODUCER_ONLY")
        eligible = {g["id"] for g in games
                    if g["generation"] == "NS2"
                    and catalogue[g["id"]]["state"] == "active"
                    and not g.get("diagnostic_hold")}
        if eligible:
            selected = select_scope_games(ROOT, games, scope="ns2-graphics")
            self.assertEqual({g["id"] for g in selected}, eligible)
        else:
            with self.assertRaisesRegex(ValueError, "No active unheld NS2"):
                select_scope_games(ROOT, games, scope="ns2-graphics")

    def test_publisher_zip_staging_keeps_sidecars_and_rejects_unsafe_layout(self):
        import io
        import zipfile
        from game_input import unpack_official_archive

        def bundle(members):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, payload in members.items():
                    archive.writestr(name, payload)
            return buffer.getvalue()

        with tempfile.TemporaryDirectory(prefix="encore-archive-fixture-") as temp:
            path = Path(temp) / "game.nro"
            nro = b"NRO0" + b"\0" * 256
            good = bundle({
                "release/switch/puzzle/puzzle.nro": nro,
                "release/switch/puzzle/data/level.dat": b"level",
            })
            extracted, relative = unpack_official_archive(
                good, {"id": "ns1-puzzle"}, path)
            self.assertEqual(extracted, nro)
            self.assertEqual(relative, "switch/puzzle/puzzle.nro")
            # Publisher ZIP targets SD root: preserve web applet files under
            # atmosphere/ and the actual NRO under switch/.
            dino = bundle({"LICENSE": b"license", "README.md": b"readme",
                           "sd/switch/dino.nro": nro,
                           "sd/atmosphere/hbl_html/html-document/.htdocs/dino_run/index.html": b"html"})
            raw, staged = unpack_official_archive(
                dino, {"id": "ns1-dinorun", "archive_sd_prefix": "sd"}, path)
            self.assertEqual(raw, nro)
            self.assertEqual(staged, "switch/dino.nro")
            self.assertEqual((Path(temp)/
                "ns1-dinorun-archive-stage/sdmc/atmosphere/hbl_html/html-document/.htdocs/dino_run/index.html").read_bytes(),
                b"html")
            self.assertFalse((Path(temp)/
                "ns1-dinorun-archive-stage/sdmc/switch/ns1-dinorun/sd").exists())
            with self.assertRaises(ValueError):
                unpack_official_archive(
                    bundle({"sd/switch/dino.nro": nro, "outside.txt": b"bad"}),
                    {"id": "ns1-dinorun-bad", "archive_sd_prefix": "sd"}, path)

            # Store metadata is authenticated inside the pinned ZIP, but it
            # must never become arbitrary extra files inside the guest SD.
            packaged = bundle({"manifest.install": b"metadata",
                               "info.json": b"metadata",
                               "switch/game/game.nro": nro,
                               "switch/game/data/level.dat": b"level"})
            raw, staged = unpack_official_archive(
                packaged, {"id": "ns1-store",
                           "source_distribution": "homebrew_appstore"}, path)
            self.assertEqual(raw, nro)
            self.assertEqual(staged, "switch/game/game.nro")
            self.assertFalse((Path(temp) /
                "ns1-store-archive-stage/sdmc/switch/ns1-store/info.json").exists())
            self.assertEqual((Path(temp) /
                "ns1-store-archive-stage/sdmc/switch/game/data/level.dat").read_bytes(),
                b"level")
            # Original SuperTuxKart 1.5 Switch release ships /stk-data
            # beside /switch/stk.nro. Misplacing it inside /switch/ causes the
            # guest FileManager to exit before its first draw.
            kart = bundle({"switch/stk.nro": nro,
                           "stk-data/supertuxkart.1.5": b"version",
                           "stk-data/textures/texture.png": b"texture"})
            kart_manifest = next(g for g in json.loads(
                (ROOT / "games.json").read_text()) if g["id"] == "ns1-supertuxkart")
            raw, staged = unpack_official_archive(
                kart, kart_manifest, path)
            self.assertEqual(raw, nro)
            self.assertEqual(staged, "switch/stk.nro")
            self.assertEqual(
                (Path(temp) / "ns1-supertuxkart-archive-stage/sdmc/"
                 "stk-data/supertuxkart.1.5").read_bytes(), b"version")
            self.assertFalse((Path(temp) / "ns1-supertuxkart-archive-stage/sdmc/"
                              "switch/ns1-supertuxkart/stk-data").exists())
            for wrong in (
                bundle({"switch/stk.nro": nro, "outside.txt": b"unapproved"}),
                bundle({"switch/stk.nro": nro, "../stk-data/escape": b"unsafe"}),
                bundle({"switch/stk.nro": nro, "stk-data/../../../evil": b"unsafe"}),
            ):
                with self.assertRaises(ValueError):
                    unpack_official_archive(
                        wrong, kart_manifest, Path(temp) / "bad.nro")
            with self.assertRaises(ValueError):
                unpack_official_archive(
                    kart, dict(kart_manifest, archive_sd_roots=["switch"]),
                    Path(temp) / "bad.nro")

            # Publisher layouts with a root NRO must not accidentally hide
            # its resources behind an invented per-game directory.
            flat = bundle({"opentyrian.nro": nro, "data/level.dat": b"level"})
            raw, staged = unpack_official_archive(
                flat, {"id": "ns1-opentyrian", "archive_sd_root": ""}, path)
            self.assertEqual(raw, nro)
            self.assertEqual(staged, "switch/opentyrian.nro")
            self.assertEqual(
                (Path(temp) / "ns1-opentyrian-archive-stage/sdmc/switch/data/level.dat").read_bytes(),
                b"level")
            split = bundle({
                "supertux-switch.nro": nro,
                "switch/supertux-switch/data/config.txt": b"config",
            })
            raw, staged = unpack_official_archive(
                split, {"id": "ns1-supertux",
                        "archive_sd_root": "supertux-switch"}, path)
            self.assertEqual(staged, "switch/supertux-switch/supertux-switch.nro")
            self.assertEqual(
                (Path(temp) / "ns1-supertux-archive-stage/sdmc/switch/supertux-switch/data/config.txt").read_bytes(),
                b"config")

            # Publisher packages may target /switch and already include one
            # top-level game directory. Do not insert another game-id folder.
            direct = bundle({"StepMania/stepmania.nro": nro,
                             "StepMania/Data/theme.txt": b"theme"})
            extracted, relative = unpack_official_archive(
                direct, {"id": "ns1-stepmania"}, path)
            self.assertEqual(extracted, nro)
            self.assertEqual(relative, "switch/StepMania/stepmania.nro")
            self.assertEqual(
                (Path(temp) / "ns1-stepmania-archive-stage/sdmc/switch/StepMania/Data/theme.txt").read_bytes(),
                b"theme")
            self.assertEqual(
                (Path(temp) / "ns1-puzzle-archive-stage/sdmc/switch/puzzle/data/level.dat").read_bytes(),
                b"level")
            for bad in (
                bundle({"release/switch/title/../../evil.txt": b"unsafe",
                        "release/switch/title/title.nro": nro}),
                bundle({"switch/title/one.nro": nro,
                        "switch/title/two.nro": nro}),
                bundle({"switch/title/info.txt": b"no executable"}),
                bundle({"release/switch/title/title.nro": nro,
                        "switch/title/title.nro": nro}),
            ):
                with self.assertRaises(ValueError):
                    unpack_official_archive(bad, {"id": "ns1-bad"}, path)

    def test_direct_mpq_shareware_staged_beside_verified_ns2_nro(self):
        # Exercise the actual generic SD staging owner without a download.
        # The real release is independently size/SHA pinned in games.json.
        raw = b"MPQ\x1a" + b"shareware-data"
        sha = hashlib.sha256(raw).hexdigest()
        asset = {
            "url": "https://example.invalid/spawn.mpq", "size": len(raw),
            "sha256": sha, "member": None, "member_size": len(raw),
            "member_sha256": sha, "target": "switch/spawn.mpq",
            "magic": "MPQ\x1a",
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            original = root / "ns2-test.nro"
            original.write_bytes(b"NRO0-demo-verified")
            game = {"id": "ns2-test", "nro_sd_target": "switch/devilutionx.nro",
                    "asset_external": asset}
            item = {}
            with patch("guest.fetch_pinned", return_value=raw):
                setup = stage_verified_external_sd_nro(game, item, root)
            work = root / "run"
            nro = setup(work)
            self.assertEqual(nro.read_bytes(), original.read_bytes())
            self.assertEqual(
                (work / "user/sdmc/switch/spawn.mpq").read_bytes(), raw)
            self.assertEqual(item["asset_external_member_sha256"], sha)
            self.assertEqual(item["asset_external_archive_sha256"], sha)
            with patch("guest.fetch_pinned", return_value=raw):
                for invalid in (
                    dict(asset, magic="IWAD"),
                    dict(asset, member_size=len(raw) + 1),
                    dict(asset, member_sha256="0" * 64),
                    dict(asset, target="../spawn.mpq"),
                ):
                    with self.assertRaises(ValueError):
                        prepare_external_game_asset(invalid, root / "bad")
                for bad_path in ("../outside.nro", "switch/../escape.nro",
                                 "sdmc:/switch/a.nro", "switch/asset.txt"):
                    with self.assertRaises(ValueError):
                        stage_verified_external_sd_nro(
                            dict(game, nro_sd_target=bad_path), {}, root)
                with self.assertRaises(ValueError):
                    stage_verified_external_sd_nro(
                        dict(game, nro_sd_target="switch/spawn.mpq"),
                        {}, root)

    def test_replenished_corpus_seven_ns1_and_new_ns2_are_real_candidates(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT)
                     if e.get("witness_id")}
        fresh = {"ns1-dinorun", "ns1-wiiero", "ns1-asquare",
                 "ns1-chunkintercept", "ns1-ddlc",
                 "ns1-quakespasmnx", "ns1-chocolate-doom"}
        active = {gid for gid in fresh if catalogue[gid]["state"] == "active"}
        eligible = {g["id"] for g in manifest
                    if g["generation"] == "NS1"
                    and catalogue[g["id"]]["state"] == "active"
                    and not g.get("diagnostic_hold")
                    and catalogue[g["id"]].get("splash_only_observation") is None}
        if not eligible:
            with self.assertRaisesRegex(
                    ValueError, "No active unheld NS1 first-frame witnesses"):
                select_scope_games(ROOT, manifest, scope="ns1-graphics")
            chosen = []
        else:
            chosen = select_scope_games(ROOT, manifest, scope="ns1-graphics")
        self.assertEqual(len(chosen), len(eligible))
        ids = {g["id"] for g in chosen}
        self.assertTrue(ids <= eligible)
        self.assertEqual(ids, eligible)
        self.assertTrue(all(catalogue[gid]["state"] == "active" for gid in ids))
        self.assertFalse(any(g.get("diagnostic_hold") for g in chosen))
        # Existing 'fresh' candidates are only a *subset* of the selected
        # active pool. The exact equality with 'eligible' above is the
        # required no-cap invariant; held titles must never leak in.
        self.assertEqual(ids, eligible)
        for g in manifest:
            if g["id"] in fresh:
                self.assertEqual(len(g["sha256"]), 64)
                self.assertIn(catalogue[g["id"]]["state"],
                              ("active", "validated"))
        self.assertEqual(next(g for g in manifest
                              if g["id"] == "ns1-dinorun")["archive_sd_prefix"], "sd")
        for gid, magic, member in (
                ("ns1-quakespasmnx", "PACK", "pak0.pak"),
                ("ns1-chocolate-doom", "IWAD", "doom1.wad")):
            asset = next(g for g in manifest if g["id"] == gid)["asset_external"]
            self.assertEqual(asset["magic"], magic)
            self.assertTrue(asset["target"].endswith(member))
            self.assertEqual(len(asset["sha256"]), 64)
            self.assertEqual(len(asset["member_sha256"]), 64)
        # New NS2 libounce game uses the same authentic input and renderer
        # oracle, and lawful shareware data is independent of its NRO.
        demo = next(g for g in manifest if g["id"] == "ns2-devilutionx")
        self.assertEqual(demo["nro_sd_target"], "switch/devilutionx.nro")
        self.assertEqual(demo["asset_external"]["target"], "switch/spawn.mpq")
        self.assertIsNone(demo["asset_external"]["member"])
        self.assertEqual(demo["asset_external"]["magic"], "MPQ\\x1a".encode().decode("unicode_escape"))
        self.assertEqual(demo["asset_external"]["sha256"],
                         demo["asset_external"]["member_sha256"])
        self.assertIn(catalogue[demo["id"]]["state"], ("active", "validated"))
        if catalogue[demo["id"]]["state"] == "validated":
            require_validation(catalogue[demo["id"]])
        eligible_ns2 = {g["id"] for g in manifest
                        if g["generation"] == "NS2"
                        and catalogue[g["id"]]["state"] == "active"
                        and not g.get("diagnostic_hold")}
        if eligible_ns2:
            selected_ns2 = {g["id"] for g in select_scope_games(
                ROOT, manifest, scope="ns2-graphics")}
        else:
            # Holding every diagnosed NS2 no-draw input must not invent an
            # executable witness or block unrelated NS1 title follow-ups.
            with self.assertRaisesRegex(ValueError, "No active unheld NS2"):
                select_scope_games(ROOT, manifest, scope="ns2-graphics")
            selected_ns2 = set()
        self.assertEqual(selected_ns2, eligible_ns2)
        self.assertEqual("ns2-devilutionx" in selected_ns2,
                         catalogue["ns2-devilutionx"]["state"] == "active"
                         and not demo.get("diagnostic_hold", False))

        # Reopening an older held NRO is legitimate only when the catalog
        # records its original failure and the changed native owner/SHAs.
        for gid in ("ns1-nxquake2", "ns1-nxengine"):
            game = next(g for g in manifest if g["id"] == gid)
            if gid == "ns1-nxengine":
                # The first nonuniform LOADING-only image remains an
                # unqualified historical splash. A distinct reviewed narrative
                # dialogue now qualifies the first recognizable game image.
                self.assertEqual(catalogue[gid]["state"], "validated")
                self.assertEqual(
                    catalogue[gid]["splash_only_observation"]["proof"]["run_id"],
                    48482705841)
                self.assertEqual(
                    catalogue[gid]["post_input_observation"]["classification"],
                    "INTRO_DIALOGUE")
                self.assertEqual(catalogue[gid]["validation"]["run_id"], 48483612244)
                self.assertEqual(catalogue[gid]["validation"]["artifact_id"], 16371618266)
                self.assertFalse(catalogue[gid]["validation"]["full_gameplay"])
                self.assertFalse(catalogue[gid]["validation"]["ps5_validated"])
            entry = catalogue[gid]
            retest = entry["runtime_diagnostic"].get("domain_reply_retest")
            if gid == "ns1-nxquake2" and game["diagnostic_hold"]:
                # The earlier VI domain-IPC fix legitimately reopened Quake II,
                # but the current real NRO retest still exited before first
                # framebuffer. Verify BOTH immutable provenance stages rather
                # than pretending the earlier retest never happened.
                self.assertIsNotNone(retest)
                self.assertEqual(retest["original_run_id"], 48419454370)
                self.assertEqual(retest["source_pair"]["vendor_gitlink"],
                                 "51a8b0c7cd3000d1c52aa85f2c8a770dcbb8daf2")
                self.assertEqual(retest["claim"], "RETEST_EXECUTED_STILL_FAIL")
                receipt = entry["diagnostic_hold_observation"]
                self.assertEqual(receipt["run_id"], 48612698474)
                self.assertEqual(receipt["artifact_id"], 16437337990)
                self.assertEqual(receipt["engine_sha"],
                                 "318b578a1dc9d3d549581b63dea2e5f4bd4a4c71")
                self.assertFalse(receipt["full_gameplay"])
            elif game["diagnostic_hold"]:
                self.assertIsNone(retest)
            else:
                self.assertIsNotNone(retest)
                self.assertEqual(retest["original_run_id"], 48419454370)
                self.assertEqual(
                    retest["source_pair"]["vendor_gitlink"],
                    "51a8b0c7cd3000d1c52aa85f2c8a770dcbb8daf2")
                self.assertEqual(
                    retest["claim"],
                    ("POST_SPLASH_REVIEWED: Cave Story native intro dialogue, "
                     "no gameplay or PS5 validation") if gid == "ns1-nxengine" else
                    "RETEST_PENDING; no new first image or gameplay asserted")
        self.assertEqual(catalogue["ns1-asquare"]["state"], "active")
        self.assertTrue(next(g for g in manifest if g["id"] == "ns1-asquare")
                        ["diagnostic_hold"])
        self.assertEqual(catalogue["ns1-asquare"]["rejected_first_frame"]
                         ["qualification"], "UNVERIFIED_BY_HUMAN_REVIEW")

    def test_authentic_external_shareware_data_is_bounded_and_independent(self):
        import io
        import zipfile
        from unittest.mock import patch
        from guest import prepare_external_game_asset

        def packed(name, raw):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(name, raw)
            return stream.getvalue()

        with tempfile.TemporaryDirectory(prefix="encore-external-probe-") as tmp:
            raw = b"PACK" + b"\x00" * 28
            data = packed("switch/nxquake/id1/pak0.pak", raw)
            asset = {
                "url": "https://switch.cdn.fortheusers.org/zips/nxquake.zip",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "member": "switch/nxquake/id1/pak0.pak",
                "member_size": len(raw),
                "member_sha256": hashlib.sha256(raw).hexdigest(),
                "target": "switch/quakespasm/id1/pak0.pak",
                "magic": "PACK"}
            with patch("guest.fetch_pinned", return_value=data):
                outer, member = prepare_external_game_asset(asset, Path(tmp))
            self.assertEqual(outer, asset["sha256"])
            self.assertEqual(member, asset["member_sha256"])
            self.assertEqual((Path(tmp) / asset["target"]).read_bytes(), raw)
            for changed in (
                dict(asset, target="../escape/pak0.pak"),
                dict(asset, target="switch/../../escape.pak"),
                dict(asset, member_sha256="b" * 64),
                dict(asset, magic="IWAD"),
                dict(asset, member_size=5),
            ):
                with patch("guest.fetch_pinned", return_value=data):
                    with self.assertRaises(ValueError):
                        prepare_external_game_asset(changed, Path(tmp))
            wad = b"IWAD" + b"\x00" * 8
            wad_archive = packed("freedoom-0.13.0/freedoom1.wad", wad)
            item = dict(asset, url="https://github.com/freedoom/freedoom",
                        size=len(wad_archive),
                        sha256=hashlib.sha256(wad_archive).hexdigest(),
                        member="freedoom-0.13.0/freedoom1.wad",
                        member_size=None,
                        member_sha256=hashlib.sha256(wad).hexdigest(),
                        target="switch/Doom/doom1.wad", magic="IWAD")
            with patch("guest.fetch_pinned", return_value=wad_archive):
                outer, member = prepare_external_game_asset(item, Path(tmp))
            self.assertEqual(member, item["member_sha256"])
            self.assertTrue((Path(tmp) / item["target"]).is_file())

    def test_sidecar_zip_is_staged_with_data_and_never_accepted_unpinned(self):
        import io
        import zipfile
        from unittest.mock import patch
        from guest import prepare_sidecar_assets
        from retire_passed import retire_verified

        game = {
            "id": "ns1-rocksndiamonds",
            "asset_sidecar": {
                "folder": "rocksndiamonds",
                "nro_filename": "rocksndiamonds.nro",
                "size": 100,
                "sha256": "a" * 64,
                "url": "https://github.com/rsn8887/rocksndiamonds/releases/download/1.15/rocksndiamonds_data.zip",
            },
        }
        def archive_of(members):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
                for path, data in members.items():
                    archive.writestr(path, data)
            return stream.getvalue()

        with tempfile.TemporaryDirectory(prefix="encore-sidecar-test-") as tmp:
            root = Path(tmp)
            valid = archive_of({"rocksndiamonds/music/music.mod": b"original",
                                "rocksndiamonds/levels/level1": b"one"})
            with patch("guest.fetch_pinned", return_value=valid) as fetch:
                result = prepare_sidecar_assets(game, root / "switch")
            fetch.assert_called_once_with(
                game["asset_sidecar"]["url"],
                game["asset_sidecar"]["size"],
                game["asset_sidecar"]["sha256"])
            self.assertEqual(result, hashlib.sha256(valid).hexdigest())
            self.assertEqual(
                (root/"switch/rocksndiamonds/music/music.mod").read_bytes(),
                b"original")
            for bad in (
                archive_of({"../escape": b"x"}),
                archive_of({"mirrormagic/music/sound": b"wrong game"}),
                archive_of({"rocksndiamonds/music/a.nro": b"wrong executable"}),
                archive_of({"rocksndiamonds/music/Sound": b"one",
                            "rocksndiamonds/music/sound": b"two"}),
                archive_of({}),
            ):
                with patch("guest.fetch_pinned", return_value=bad):
                    with self.assertRaises((ValueError, zipfile.BadZipFile)):
                        prepare_sidecar_assets(game, root/"invalid")

    def test_guest_suite_status_matches_exact_executed_receipts(self):
        # Before the fix a successful 3-game run returned exit code 0 but
        # wrote a persistent root "FAIL" into guest-report.json. A green
        # qualification must be reflected in the uploaded JSON, never
        # inferred from a missing or merely planned game case.
        games = [{"id": x} for x in ("arkanoid", "connect4", "pong")]
        needed = ("host-runtime-link", "host-runtime-ipc-fixture")
        ids = list(needed) + [id_ for g in games for id_ in (g["id"], g["id"] + "-input")]
        report = {"build": "PASS", "source_pair": {"engine": "a" * 40,
                   "vendor": "b" * 40}, "status": "FAIL",
                  "cases": [{"id": id_, "status": "PASS"} for id_ in ids]}
        self.assertEqual(guest_suite_status(report, games, focused=True), "PASS")
        self.assertEqual(guest_suite_status(report, games, focused=False), "BLOCKED")
        report["cases"].append({"id": "host-runtime-ns2-exefs", "status": "PASS"})
        self.assertEqual(guest_suite_status(report, games, focused=False), "PASS")
        report["cases"][-1]["status"] = "BLOCKED"
        self.assertEqual(guest_suite_status(report, games, focused=False), "BLOCKED")
        report["cases"][-1]["status"] = "PASS"
        for state, expected in (("BLOCKED", "BLOCKED"), ("TIMEOUT", "FAIL"),
                                ("FAIL", "FAIL")):
            report["cases"][3]["status"] = state
            self.assertEqual(guest_suite_status(report, games, focused=True), expected)
        report["cases"][3]["status"] = "PASS"
        report["cases"].append(dict(report["cases"][3]))
        self.assertEqual(guest_suite_status(report, games, focused=True), "FAIL")
        report["cases"].pop()
        report["error"] = "Incomplete source provenance"
        self.assertEqual(guest_suite_status(report, games, focused=True), "FAIL")
        report.pop("error")
        report["source_pair"] = None
        self.assertEqual(guest_suite_status(report, games, focused=True), "BLOCKED")

    def test_post_splash_input_scope_only_selects_existing_unfinished_witnesses(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT) if e.get("witness_id")}
        expected = {id_ for id_, e in catalogue.items()
                    if e["generation"] == "NS1"
                    and ((e.get("post_input_observation") is None
                          and ((e["state"] == "active"
                                and e.get("splash_only_observation") is not None)
                               or (e["state"] == "validated"
                                   and e.get("post_input_pending") is True)))
                         or is_ns1_post_input_recovery(e))}
        if not expected:
            # Empty unfinished pool must fail closed instead of re-running
            # seven previously reviewed post-input menus or stalling.
            with self.assertRaisesRegex(
                    ValueError, "No unfinished NS1 post-splash witnesses"):
                select_scope_games(ROOT, manifest, scope="ns1-after-splash")
            return
        selected = select_scope_games(ROOT, manifest, scope="ns1-after-splash")
        self.assertEqual(len(selected), len(expected))
        self.assertEqual({g["id"] for g in selected}, expected)
        self.assertTrue({g["id"] for g in selected} <= expected)
        self.assertTrue(all(g["generation"] == "NS1" for g in selected))
        # Never replay a reviewed post-input UI scene inside a first-frame
        # continuation. A new menu/gameplay transition needs a different,
        # explicit input witness and cannot reuse the same Plus/A/A case.
        self.assertTrue(all(catalogue[g["id"]].get("post_input_observation") is None
                            or is_ns1_post_input_recovery(catalogue[g["id"]])
                            for g in selected))
        self.assertTrue(all(catalogue[g["id"]].get("post_input_pending") is True
                            or catalogue[g["id"]].get("splash_only_observation") is not None
                            or is_ns1_post_input_recovery(catalogue[g["id"]])
                            for g in selected))
        recovered = {g["id"] for g in selected
                     if is_ns1_post_input_recovery(catalogue[g["id"]])}
        # The six reviewed graphics successes and unsupported offline-WebApplet
        # title are archived. Only TooTall remains for the new active FS fix;
        # never replay all previously qualified screens.
        self.assertEqual(recovered, set())  # all eight one-shot recovery receipts archived
        # One verified source-level change replaces the former Plus-to-quit
        # input; fail closed if replay flags leak to previously passed scenes.
        self.assertNotIn("ns1-bouncy-brawl", recovered)
        self.assertNotIn("ns1-pong", recovered)
        for gid in recovered:
            entry = catalogue[gid]
            self.assertEqual(entry["post_input_observation"]["status"], "FAIL")
            self.assertFalse(entry["post_input_observation"]["full_gameplay"])
            self.assertFalse(entry["post_input_observation"]["ps5_validated"])
            self.assertFalse(is_ns1_post_input_recovery(
                dict(entry, post_input_recovery_pending=False)))
        # No identical Plus/A/A replays after both raw post-input screens
        # were reviewed. Neither an intro dialogue nor a port disclaimer
        # can ever certify sustained gameplay or responsiveness.
        for gid, classification in (
                ("ns1-nxengine", "INTRO_DIALOGUE"),
                ("ns1-ddlc", "UNOFFICIAL_PORT_DISCLAIMER")):
            observation = catalogue[gid]["post_input_observation"]
            self.assertEqual(observation["classification"], classification)
            self.assertEqual(observation["run_id"], 48483612244)
            self.assertEqual(observation["artifact_id"], 16371618266)
            self.assertFalse(observation["full_gameplay"])
            self.assertFalse(observation["ps5_validated"])
            self.assertNotIn(gid, expected)
        self.assertNotIn("ns1-shiromino", expected)
        self.assertFalse({"ns1-sudokul", "ns1-broguece",
                          "ns1-triplane", "ns1-arkanoidnx",
                          "ns1-tilnx", "ns1-trekt", "ns1-whatsbox"} & expected)
        for gid in ("ns1-sudokul", "ns1-triplane"):
            self.assertEqual(catalogue[gid]["post_input_observation"]
                             ["lifecycle"], "PASS")
            self.assertFalse(catalogue[gid]["post_input_observation"]
                             ["full_gameplay"])
        # Rotation must eventually cover all title/splash receipts without
        # confusing first-frame clearance with guest gameplay completion.
        rounds = [select_scope_games(ROOT, manifest, scope="ns1-after-splash",
                                     rotation=i) for i in range(len(expected))]
        self.assertEqual({g["id"] for row in rounds for g in row}, expected)

    def test_reviewed_ns1_post_input_cases_and_ns2_forward_control_preserve_provenance(self):
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT) if e.get("witness_id")}
        archived = ["ns1-haxagon","ns1-bouncy-brawl","ns1-tootall-2048","ns1-klooni","ns1-2048","ns1-sdl-snake","ns1-pong","ns1-connect4","ns1-dinorun","ns1-bomberman-gdx"]
        self.assertEqual(len(archived), 10)
        for gid in archived:
            entry = catalogue[gid]
            self.assertEqual(entry["state"], "validated")
            self.assertFalse(entry.get("post_input_pending", False))
            receipt = entry["post_input_observation"]
            self.assertEqual(receipt["run_id"], 48615034566)
            self.assertEqual(receipt["artifact_id"], 16439382000)
            self.assertEqual(receipt["source_pair"]["engine"],
                             "318b578a1dc9d3d549581b63dea2e5f4bd4a4c71")
            self.assertEqual(receipt["source_pair"]["vendor"],
                             "e9789ba9eee437efc0f6febfba57ffe200472214")
            self.assertFalse(receipt["full_gameplay"])
            self.assertFalse(receipt["ps5_validated"])
            self.assertTrue(receipt["first_image_remains_valid"])
            require_validation(entry)
        bouncy = catalogue["ns1-bouncy-brawl"]["post_input_observation"]
        self.assertEqual(bouncy["classification"], "RECOGNIZABLE_BOUNCY_BRAWL_ARENA_AFTER_HID_EDGES")
        self.assertEqual(bouncy["guest_npad_rising"], ["0x400", "0x1", "0x1"])
        self.assertEqual(bouncy["frame_sha256"],
                         "bc2661ef940073d2172f91bc9a717bc0f687878bb035cea4b7d6fcffd84d7ca2")
        pong = catalogue["ns1-pong"]["post_input_observation"]
        self.assertEqual(pong["classification"], "PONG_GAME_SCENE_WITH_UNPUBLISHED_NPAD_INPUT")
        self.assertEqual(pong["status"], "FAIL")
        self.assertIs(pong["npad_wrote"], False)
        self.assertEqual(pong["frame_sha256"],
                         "f86d6f1462ebb375993307bce9461edb6c30acd24b47278687eb2c6f8cf1c55e")
        movement = catalogue["ns2-izdoom"]["movement_observation"]
        self.assertEqual(movement["classification"], "VISUAL_FORWARD_MOVEMENT_E1M1")
        self.assertEqual(movement["run_id"], 48615461231)
        self.assertEqual(movement["artifact_id"], 16437523043)
        self.assertEqual(movement["source_pair"]["engine"],
                         "c97784473437201d0bcdcce0f2551469e04d3b79")
        self.assertEqual(movement["host_mock_pad_steps"], [1,2,3,4,5])
        self.assertNotEqual(movement["baseline_frame_sha256"],
                            movement["after_forward_frame_sha256"])
        self.assertFalse(movement["sustained_gameplay"])
        self.assertFalse(movement["ps5_validated"])

    def test_ns2_specialized_nro_loader_retains_post_title_hid_contract(self):
        # The earlier NCES run reproduced a menu because its special-case
        # loader never passed host input or capture-after-pad to the runtime.
        nces = {"id": "ns2-nces", "generation": "NS2",
                "post_title_input_profile": "gameplay"}
        cave = {"id": "ns2-cavestory", "generation": "NS2"}
        button = {"id": "ns2-buttonbreak", "generation": "NS2"}
        other = {"id": "ns2-ringracers", "generation": "NS2"}
        self.assertEqual(ns2_host_input_plan(nces, "ns2-after-splash"), ("gameplay-late", True))
        self.assertEqual(ns2_host_input_plan(
            dict(nces, post_title_input_profile=None), "ns2-after-splash"),
            ("late", True))
        with self.assertRaisesRegex(ValueError, "Unreviewed native"):
            ns2_host_input_plan(dict(nces, post_title_input_profile="unsafe"),
                                "ns2-after-splash")
        self.assertEqual(ns2_host_input_plan(nces, "ns2-graphics"), (False, False))
        self.assertEqual(ns2_host_input_plan(cave, "ns2-graphics"), (True, False))
        self.assertEqual(ns2_host_input_plan(button, "ns2-graphics"), (True, True))
        self.assertEqual(ns2_host_input_plan(other, "ns2-graphics"), (False, False))
        self.assertEqual(ns2_host_input_plan(
            dict(other, host_input_probe=True), "ns2-graphics"), (True, True))
        with self.assertRaisesRegex(ValueError, "requires an NS2 guest"):
            ns2_host_input_plan({"id": "ns1-pong", "generation": "NS1"},
                                "ns2-after-splash")
        catalog = {e["witness_id"]: e for e in load_catalog(ROOT) if e.get("witness_id")}
        nces_receipt = catalog["ns2-nces"]["post_input_probe_invalid_observation"]
        self.assertEqual(nces_receipt["run_id"], 48617545314)
        self.assertEqual(nces_receipt["artifact_id"], 16438139299)
        self.assertEqual(nces_receipt["failure"], "NO_HOST_PAD_STIMULUS")
        self.assertFalse(catalog["ns2-nces"]["post_input_pending"])
        # Real post-title attempt already timed out. A new test must be
        # explicitly re-enabled after a causal runtime change, not repeated
        # by an automatic push against the identical quarantined guest.
        # The newer authentic post-title attempt did reach A/Up/Right in
        # shared NPad memory, but rendering had already stopped well BEFORE
        # these inputs. Never erase this timeout or mistake the historical
        # missing-stimulus issue for the later renderer stall.
        observation = catalog["ns2-nces"]["post_input_observation"]
        self.assertEqual(observation["run_id"], 48628979741)
        self.assertEqual(observation["artifact_id"], 16445512935)
        self.assertEqual(observation["status"], "TIMEOUT")
        self.assertEqual(observation["classification"],
                         "NATIVE_GPU_PROGRESS_HALTS_BEFORE_POST_TITLE_INPUT")
        self.assertEqual(observation["host_mock_pad_steps"], [1, 2, 3])
        self.assertEqual(observation["guest_npad_published_rising"],
                         ["0x1", "0x2000", "0x4000"])
        self.assertEqual(observation["vi2_renderer_present_return_before_stall"], 11)
        self.assertEqual(observation["gpu_syncpoint"],
                         {"id": 1, "last_submitted_target": 26,
                          "last_guest_query": 26, "last_retired_query": 24})
        self.assertEqual(observation["first_frame_preserved_from_run"],
                         catalog["ns2-nces"]["validation"]["run_id"])
        self.assertLess(observation["gpu_first_stall_guest_time_s"], 26)
        self.assertTrue(observation["causal_retest_required"])
        boundary = observation["producer_boundary_observation"]
        end = boundary["vi2_end_sequence"]
        self.assertEqual((end["availability_replies"], end["present_calls"],
                          end["accepted_queues"], end["release_available"]),
                         (12, 11, 11, 11))
        self.assertEqual(end["client_slot_capacity"], 15)
        self.assertEqual(end["max_concurrent_pending_frames"], 8)
        self.assertEqual(end["concurrent_pending_at_final_availability"], 8)
        self.assertEqual(end["final_pending_frames"], 0)
        self.assertEqual(end["notifications_drained"], 3)
        guest = boundary["guest_wait_at_timeout"]
        self.assertEqual(guest["sampled_waiting_threads"], 9)
        self.assertEqual(guest["thread_85"]["cv_key"], "0x21037c8228")
        self.assertEqual(guest["thread_85"]["wait_reason"], "ConditionVar")
        self.assertEqual(guest["thread_94"]["wait_reason"], "SynchronizationObject")
        self.assertFalse(observation["full_gameplay"])
        self.assertFalse(observation["ps5_validated"])

    def test_ns2_post_title_scope_preserves_first_frame_and_requires_pending(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT)
                     if e.get("witness_id")}
        expected = {g["id"] for g in manifest
                    if g["generation"] == "NS2"
                    and catalogue[g["id"]]["state"] == "validated"
                    and catalogue[g["id"]].get("post_input_pending") is True
                    and catalogue[g["id"]].get("post_input_observation") is None}
        for gid in ("ns2-srb2-ounce", "ns2-supermariowar"):
            entry = catalogue[gid]
            self.assertEqual(entry["validation"]["tier"], "vulkan_frame")
            observation = entry.get("post_input_observation")
            if observation is not None:
                self.assertFalse(entry.get("post_input_pending", False))
                self.assertEqual(
                    observation["status"], "TIMEOUT_60S_POST_TITLE_UNVERIFIED")
                self.assertFalse(observation["post_title_progress"])
                self.assertFalse(observation["full_gameplay"])
        if not expected:
            # Previously executed, failed post-title experiments must not be
            # scheduled again without a new causal owner change.
            with self.assertRaisesRegex(
                    ValueError, "No reviewed NS2 post-title witnesses pending"):
                select_scope_games(ROOT, manifest, scope="ns2-after-splash")
            return
        selected = select_scope_games(ROOT, manifest, scope="ns2-after-splash")
        self.assertEqual({g["id"] for g in selected}, expected)
        self.assertTrue(all(g["generation"] == "NS2" for g in selected))
        self.assertTrue(all(catalogue[g["id"]]["validation"]["tier"] == "vulkan_frame"
                            for g in selected))
        self.assertTrue(all(catalogue[g["id"]].get("post_input_observation") is None
                            for g in selected))
        self.assertEqual(len(selected), len(expected))
        try:
            ordinary = select_scope_games(ROOT, manifest, scope="ns2-graphics")
        except ValueError as exc:
            self.assertIn("No active unheld NS2 graphics witnesses", str(exc))
        else:
            self.assertNotIn("ns2-srb2-ounce", {g["id"] for g in ordinary})

    def test_first_frame_scope_prioritizes_authenticated_new_witnesses(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT) if e.get("witness_id")}
        eligible = {g["id"] for g in manifest
                    if g["generation"] == "NS1"
                    and catalogue[g["id"]]["state"] == "active"
                    and not g.get("diagnostic_hold")
                    and catalogue[g["id"]].get("splash_only_observation") is None}
        if not eligible:
            with self.assertRaisesRegex(
                    ValueError, "No active unheld NS1 first-frame witnesses"):
                select_scope_games(ROOT, manifest, scope="ns1-graphics")
            # An empty first-frame cohort is legitimate only when every
            # remaining active game is held for a proved issue or has an
            # already reviewed splash and belongs to a different scope.
            self.assertTrue(all(
                g.get("diagnostic_hold") or
                catalogue[g["id"]].get("splash_only_observation") is not None
                for g in manifest
                if g["generation"] == "NS1" and
                catalogue[g["id"]]["state"] == "active"))
            return
        selected = select_scope_games(ROOT, manifest, scope="ns1-graphics")
        expected = {g["id"] for g in manifest
                    if g.get("diagnostic_priority") is True
                    and g["generation"] == "NS1"
                    and catalogue[g["id"]]["state"] == "active"
                    and not g.get("diagnostic_hold")
                    and catalogue[g["id"]].get("splash_only_observation") is None}
        if expected:
            self.assertTrue(expected <= {g["id"] for g in selected})
        eligible = {g["id"] for g in manifest
                    if g["generation"] == "NS1"
                    and catalogue[g["id"]]["state"] == "active"
                    and not g.get("diagnostic_hold")
                    and catalogue[g["id"]].get("splash_only_observation") is None}
        self.assertEqual(len(selected), len(eligible))
        self.assertTrue({g["id"] for g in selected} <= eligible)
        self.assertEqual({g["id"] for g in selected}, eligible)
        self.assertFalse(any(g.get("diagnostic_hold") for g in selected))
        self.assertTrue(all(catalogue[g["id"]]["state"] == "active" for g in selected))
        self.assertTrue(all(g["generation"] == "NS1" for g in selected))
        # A reviewed single-frame PASS stays excluded even when an older
        # publisher manifest still carries its former diagnostic priority.
        self.assertNotIn("ns1-klooni", {g["id"] for g in selected})
        without_priority = [dict(g, diagnostic_priority=False) for g in manifest]
        ordinary = select_scope_games(ROOT, without_priority, scope="ns1-graphics")
        self.assertNotIn("ns1-space-nx", {g["id"] for g in ordinary})
        self.assertNotIn("ns1-klooni", {g["id"] for g in ordinary})
        self.assertEqual({g["id"] for g in ordinary}, eligible)

    def test_ns2_first_frame_scope_excludes_qualified_izdoom_and_ns1(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT)
                     if e.get("witness_id")}
        self.assertEqual(catalogue["ns2-izdoom"]["state"], "validated")
        runnable = {g["id"] for g in manifest
                    if g["generation"] == "NS2"
                    and catalogue[g["id"]]["state"] == "active"
                    and not g.get("diagnostic_hold")}
        if not runnable:
            with self.assertRaisesRegex(ValueError, "No active unheld NS2"):
                select_scope_games(ROOT, manifest, scope="ns2-graphics")
            return
        selected = select_scope_games(ROOT, manifest, scope="ns2-graphics")
        self.assertEqual({g["id"] for g in selected}, runnable)
        self.assertTrue(all(g["generation"] == "NS2" for g in selected))
        baseline = [dict(g, diagnostic_priority=False) for g in manifest]
        self.assertEqual({g["id"] for g in select_scope_games(
            ROOT, baseline, scope="ns2-graphics")}, runnable)
        self.assertNotIn("ns2-nces", runnable)
        self.assertNotIn("ns2-izdoom", runnable)
        # Reprioritizing a held title cannot accidentally rerun a known
        # timeout without an upstream comparison or causal engine patch.
        override = [dict(g, diagnostic_priority=True) for g in manifest]
        self.assertEqual({g["id"] for g in select_scope_games(
            ROOT, override, scope="ns2-graphics")}, runnable)

    def test_focused_report_inventory_tracks_all_runnable_games(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        catalogue_by_id = {e["witness_id"]: e for e in load_catalog(ROOT)
                           if e.get("witness_id")}
        eligible = {g["id"] for g in manifest
                    if g["generation"] == "NS2"
                    and catalogue_by_id[g["id"]]["state"] == "active"
                    and not g.get("diagnostic_hold")}
        if not eligible:
            # First-frame rotation is exhausted after the last reviewed
            # title; its selector and reporting inventory must fail closed,
            # while the separate post-title scope retains its own witnesses.
            with self.assertRaisesRegex(ValueError, "No active unheld NS2"):
                select_scope_games(ROOT, manifest, scope="ns2-graphics")
            with self.assertRaisesRegex(ValueError, "No active unheld NS2"):
                focused_guest_ids(ROOT, manifest)
            return
        selected_games = select_scope_games(
            ROOT, manifest, scope="ns2-graphics",
            rotation=int(os.environ.get("GITHUB_RUN_NUMBER", "0")))
        expected = {"host-runtime-link", "host-runtime-ipc-fixture"}
        expected.update(game["id"] + "-input" for game in selected_games)
        expected.update(game["id"] for game in selected_games)
        selected = focused_guest_ids(ROOT, manifest)
        self.assertEqual(selected, expected)
        catalogue = load_catalog(ROOT)
        retired = {e["witness_id"] for e in catalogue
                   if e["state"] in ("validated", "graduated")}
        self.assertFalse(selected & retired)
        self.assertNotIn("host-runtime-vulkan-frame", selected)
        self.assertEqual({g["id"] for g in selected_games},
                         selected - {"host-runtime-link", "host-runtime-ipc-fixture"}
                                  - {g["id"] + "-input" for g in selected_games})
        # Reproduces old incorrect 6 "unexpected" receipts when all active
        # graphical games actually have their own input + runtime evidence.
        report = {"cases": [{"id": gid, "status": "BLOCKED"}
                            for gid in selected], "status": "BLOCKED"}
        complete_inventory(report, selected, selected)
        self.assertNotIn("errors", report)
        self.assertEqual(len(report["cases"]), len(selected))

    def test_game_pool_rejects_ci_green_without_real_gameplay(self):
        catalogue = load_catalog(ROOT)
        nces = next(x for x in catalogue if x.get("witness_id") == "ns2-nces")
        self.assertEqual(nces["state"], "validated")  # A visible menu is NOT full gameplay.
        require_validation(nces)
        with self.assertRaisesRegex(ValueError, "missing independent gameplay"):
            require_proof(dict(nces, state="graduated"))
        with self.assertRaisesRegex(ValueError, "invalid integrated runtime"):
            require_proof(dict(nces, state="graduated",
                               graduation={"status": "PASS", "run_id": 1}))
        invalid = dict(nces, validation=dict(nces["validation"], status="TIMEOUT"))
        with self.assertRaisesRegex(ValueError, "not a successful runtime"):
            require_validation(invalid)
        with tempfile.TemporaryDirectory(prefix="encore-pool-no-false-green-") as tmp:
            pool = json.loads((ROOT / "game_pool_catalog.json").read_text())
            pool["entries"][1]["state"] = "graduated"
            pool["entries"][1]["graduation"] = {"status": "PASS"}
            (Path(tmp) / "game_pool_catalog.json").write_text(json.dumps(pool))
            with self.assertRaisesRegex(ValueError, "invalid integrated runtime"):
                select_games(Path(tmp), json.loads((ROOT / "games.json").read_text()))

    def test_game_pool_graduation_needs_full_proof_and_retires_only_that_game(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        data = json.loads((ROOT / "game_pool_catalog.json").read_text())
        nces = next(entry for entry in data["entries"] if entry["id"] == "g002")
        nces["state"] = "graduated"
        nces["graduation"] = {
            "runtime": "linux_vulkan", "run_id": 123,
            "source_pair": {"engine": "a" * 40, "vendor": "b" * 40,
                            "testbench": "c" * 40},
            "guest_sha256": "d" * 64,
            "duration_seconds": 30, "post_input_frames": 30,
            "distinct_post_input_rgb_frames": 3,
            "gates": {key: True for key in GATES},
            "receipts": {key: ("1" if key != "gameplay_after_sha256" else "2") * 64
                         for key in RECEIPTS},
            "reviewed_by": "SYNTHETIC TEST ONLY, NOT A REAL PLAYABILITY RESULT",
        }
        with tempfile.TemporaryDirectory(prefix="encore-pool-graduation-test-") as tmp:
            root = Path(tmp)
            (root / "game_pool_catalog.json").write_text(json.dumps(data))
            selected = select_games(root, manifest)
            self.assertNotIn("ns2-doom", {g["id"] for g in selected})
            self.assertNotIn("ns1-2048", {g["id"] for g in selected})
            self.assertEqual(len(selected), sum(e["state"] == "active" for e in data["entries"]))
            focused = select_games(root, manifest, focused=True)
            self.assertNotIn("ns2-doom", {g["id"] for g in focused})
            nces["graduation"]["gates"]["no_timeout"] = False
            (root / "game_pool_catalog.json").write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "gameplay gates unverified"):
                select_games(root, manifest)
            nces["graduation"]["gates"]["no_timeout"] = True
            nces["graduation"]["receipts"]["gameplay_after_sha256"] = "1" * 64
            (root / "game_pool_catalog.json").write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "identical screenshots"):
                select_games(root, manifest)

    def test_unlimited_focused_pool_never_drops_authenticated_unfinished_titles(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        data = json.loads((ROOT / "game_pool_catalog.json").read_text())
        # Add a new synthetic future game, not a bypass for a real publisher
        # input. Every eligible game must be selected regardless of count.
        number = len(data["entries"]) + 1
        future = {
            "number": number, "id": f"g{number:03d}", "name": "Future game selection witness",
            "kind": "game", "generation": "NS1", "repo": "example/FutureGame",
            "url": "https://github.com/example/FutureGame", "state": "active",
            "witness_id": "test-future-game",
        }
        data["entries"].append(future)
        manifest.append({"id": "test-future-game", "generation": "NS1"})
        with tempfile.TemporaryDirectory(prefix="encore-unlimited-pool-test-") as tmp:
            root = Path(tmp)
            (root / "game_pool_catalog.json").write_text(json.dumps(data))
            all_active = {e["witness_id"] for e in data["entries"]
                          if e["state"] == "active"}
            already_validated = {e["witness_id"] for e in data["entries"]
                                 if e["state"] in ("validated", "graduated")}
            for rotation in (0, 1, len(manifest) * 2):
                chosen = {g["id"] for g in select_games(
                    root, manifest, focused=True, rotation=rotation)}
                self.assertEqual(chosen, all_active)
                self.assertIn("test-future-game", chosen)
                self.assertFalse(chosen & already_validated)
            with self.assertRaisesRegex(ValueError, "Invalid nonnegative rotation index"):
                select_games(root, manifest, focused=True, rotation=-1)

    def test_automatic_retirement_checks_authentic_ppm_and_avoids_false_gameplay(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        # Use a synthetic active copy. The real first-frame PASS may have
        # already moved this entry into validated status; tests must not
        # depend on CI run order or discard that reviewed proof.
        observed = next(e for e in load_catalog(ROOT)
                        if e.get("witness_id") == "ns1-pixelwheels")
        if observed["state"] == "validated":
            require_validation(observed)
            self.assertFalse(observed["validation"]["full_gameplay"])
        def fresh_candidate():
            fresh = json.loads((ROOT / "game_pool_catalog.json").read_text())
            candidate = next(e for e in fresh["entries"]
                             if e.get("witness_id") == "ns1-pixelwheels")
            candidate["state"] = "active"
            candidate.pop("validation", None)
            return fresh
        data = fresh_candidate()
        entry = next(e for e in data["entries"] if e.get("witness_id") == "ns1-pixelwheels")
        self.assertEqual(entry["state"], "active")
        guest = next(x for x in manifest if x["id"] == "ns1-pixelwheels")
        # A real two-color scene qualifies (Pong-style monochrome);
        # a one-pixel difference or a dithered white clear does not.
        # A first-frame retirement needs substantial actual interior
        # image geometry. A bottom loading strip is not sufficient.
        scene = bytearray(b"\x00" * (1280 * 720 * 3))
        for y in range(260, 380):
            begin = 3 * (1280 * y + 480)
            scene[begin:begin + 480] = b"\xff" * 480
        ppm = b"P6\n1280 720\n255\n" + bytes(scene)
        frame_sha = hashlib.sha256(ppm).hexdigest()
        report = {"build": "PASS", "binary_sha256": "c" * 64,
                  "source_pair": {"engine": "a" * 40, "vendor": "d" * 40},
                  "cases": [
                      {"id": "host-runtime-link", "status": "PASS"},
                      {"id": "host-runtime-ipc-fixture", "status": "PASS"},
                      {"id": guest["id"] + "-input", "status": "PASS",
                       "reason": "NRO recognized; SHA-256 " + "b" * 64 + " (verified)"},
                      {"id": guest["id"], "status": "PASS", "process_generation": "NS1",
                       "seconds": 4.5, "reason": "Vulkan frame SHA-256=" + frame_sha +
                                                "; clean exit; no gameplay"},
                  ]}
        with tempfile.TemporaryDirectory(prefix="encore-retirement-test-") as tmp:
            root = Path(tmp)
            (root / "guest").mkdir()
            frame_path = root / "guest" / (guest["id"] + ".ppm")
            frame_path.write_bytes(ppm)
            def run(d, r):
                return retire_verified(d, manifest, r, root, run_id=123,
                                       attempt=1, artifact_id=456,
                                       testbench_sha="e" * 40)
            self.assertEqual(run(data, report), ["ns1-pixelwheels"])
            self.assertEqual(entry["state"], "validated")
            require_validation(entry)
            self.assertFalse(entry["validation"]["full_gameplay"])
            self.assertFalse(entry["validation"]["ps5_validated"])
            self.assertEqual(run(data, report), [])
            # Human-rejected first images must never be auto-reintroduced,
            # even if a later run supplies a syntactically valid bright PPM.
            reviewed = fresh_candidate()
            rejected = next(e for e in reviewed["entries"]
                            if e.get("witness_id") == "ns1-pixelwheels")
            rejected["rejected_first_frame"] = {
                "reason": "Not a recognizable game scene", "original_ppm_verified": True}
            self.assertEqual(run(reviewed, report), [])
            self.assertEqual(rejected["state"], "active")
            for variant in (
                dict(report, binary_sha256="garbage"),
                dict(report, cases=[dict(c, status="TIMEOUT") if c["id"] == guest["id"]
                                    else c for c in report["cases"]]),
                dict(report, cases=[dict(c, process_generation="NS2")
                                    if c["id"] == guest["id"] else c
                                    for c in report["cases"]]),
            ):
                candidate = fresh_candidate()
                self.assertEqual(run(candidate, variant), [])
            candidate = fresh_candidate()
            frame_path.write_bytes(ppm[:-1] + b"x")
            self.assertEqual(run(candidate, report), [])
            frame_path.write_bytes(ppm)
            candidate = fresh_candidate()
            damaged = dict(report, cases=[
                dict(c, reason="invalid NRO") if c["id"] == guest["id"] + "-input" else c
                for c in report["cases"]])
            self.assertEqual(run(candidate, damaged), [])
            # The presence of original game data must be authenticated
            # independently from the NRO and PPM before automatic retirement.
            with_data = [dict(g, asset_sidecar={"sha256": "f" * 64,
                                                "folder": "pixelwheels"})
                         if g["id"] == guest["id"] else g for g in manifest]
            candidate = fresh_candidate()
            self.assertEqual(retire_verified(
                candidate, with_data, report, root, run_id=123,
                attempt=1, artifact_id=456, testbench_sha="e" * 40), [])
            marked = dict(report, cases=[
                dict(c, asset_sidecar_sha256="f" * 64)
                if c["id"] == guest["id"] else c
                for c in report["cases"]])
            self.assertEqual(retire_verified(
                candidate, with_data, marked, root, run_id=123,
                attempt=1, artifact_id=456, testbench_sha="e" * 40),
                [guest["id"]])
            validated = next(e for e in candidate["entries"]
                             if e.get("witness_id") == guest["id"])
            self.assertEqual(validated["validation"]["asset_sidecar_sha256"],
                             "f" * 64)


    def test_zip_first_frame_retirement_requires_independent_archive_and_nro_receipts(self):
        from retire_passed import verified_nro_digest

        games = json.loads((ROOT / "games.json").read_text())
        zip_game = next(g for g in games if g["id"] == "ns1-sudokul")
        nro_sha = "d" * 64
        reason = (
            "Actual NRO bytes recognized by Encore IdentifyType; two negative controls passed. "
            f"Official ZIP {zip_game['size']} bytes SHA-256 {zip_game['sha256']}; "
            "extracted NRO at switch/SuDokuL/SuDokuL.nro; "
            f"34567 bytes; SHA-256 {nro_sha} (NRO from verified publisher ZIP); "
            "declared NRO size 34000; ASET present=True; declared target=legacy-or-unknown. "
            "No guest execution."
        )
        self.assertEqual(verified_nro_digest(zip_game, reason), nro_sha)
        self.assertNotEqual(nro_sha, zip_game["sha256"])
        self.assertIsNone(verified_nro_digest(
            zip_game, reason.replace(zip_game["sha256"], "0" * 64)))
        self.assertIsNone(verified_nro_digest(
            zip_game, reason.replace(f"ZIP {zip_game['size']}", "ZIP 10")))
        self.assertIsNone(verified_nro_digest(zip_game, reason.replace(
            "(NRO from verified publisher ZIP)", "(unverified NRO)")))
        self.assertIsNone(verified_nro_digest(zip_game, reason.replace(
            "NRO at switch/", "NRO at ../")))
        self.assertIsNone(verified_nro_digest(
            zip_game, "NRO recognized; SHA-256 " + zip_game["sha256"]))
        self.assertIsNone(verified_nro_digest(
            dict(zip_game, archive="tar"), reason))
        direct = next(g for g in games if g["id"] == "ns1-mazenx")
        self.assertEqual(verified_nro_digest(
            direct, f"NRO recognized; SHA-256 {direct['sha256']} (verified)"),
            direct["sha256"])
        self.assertIsNone(verified_nro_digest(direct, reason))

    def test_first_real_nvmap_failure_preserved_without_new_instrumentation(self):
        # Actual Space Game NX first fatal from Linux run 48365369256.
        # Keep the first ioctl mismatch even when the final process reason
        # only says that xvfb-run returned exit code 1.
        first = ("[   2.217982] Service.NVDRV <Warning> "
                 "core/hle/service/nvdrv/devices/nvhost_as_gpu.cpp:2165:MapBufferEx: "
                 "MapBufferEx rejected: subrange outside NvMap allocation, "
                 "flags=0x5, original_size=4096, aligned_size=131072, "
                 "buffer_offset=0, requested_size=65536")
        fatal = ("[   2.220051] Service.Fatal <Error> "
                 "core/hle/service/fatal/fatal.cpp:115:ThrowFatalError: "
                 "Threw fatal error type 0 with error code 0x2559")
        with tempfile.TemporaryDirectory(prefix="encore-map-frontier-") as tmp:
            root = Path(tmp)
            (root / "result.tsv").write_text("")
            (root / "stderr.log").write_text("")
            (root / "eden_log.txt").write_text(first + "\n" + fatal + "\n" + first + "\n")
            frontier = scan_runtime_streams(
                root / "result.tsv", root / "stderr.log", root / "eden_log.txt")
            self.assertEqual(frontier["first_gpu_map_rejection"], first)
            self.assertEqual(frontier["first_guest_fatal"], fatal)
            # If the legacy padded reservation is still rejected, its
            # detailed geometry is retained instead of losing the owner.
            padded = ("[   1.820195] Service.NVDRV <Warning> "
                      "core/hle/service/nvdrv/devices/nvhost_as_gpu.cpp:2240:"
                      "MapBufferEx: Legacy private NVMap mapping refused: "
                      "pin=0x10000 gpu_va=0x200000 size=0x10000 "
                      "physical_reserved=0x20000 page_size=0x20000 fixed=true "
                      "destination_allocation=0x10000 in_heap=false")
            (root / "eden_log.txt").write_text(padded + "\n" + fatal + "\n")
            frontier = scan_runtime_streams(
                root / "result.tsv", root / "stderr.log", root / "eden_log.txt")
            self.assertEqual(frontier["first_gpu_map_rejection"], padded)

    def test_first_low_unmapped_write_is_preserved_once_with_producer_pc(self):
        # The real G11 callback emits this one-shot receipt. Check the
        # on-disk scanner that will preserve it after a large noisy guest log.
        original = ("[   2.454903] Core.ARM <Error> "
                    "core/arm/dynarmic/g11/arm_dynarmic_64_host_normal.cpp:101:MemoryWrite64: "
                    "EDEN_GUEST_FIRST_UNMAPPED_WRITE core=1 pc=0x00000080fcae1c "
                    "lr=0x00000080fcae1c sp=0x000010a2a37b10 "
                    "address=0x1103f0 bytes=8 value=0x00002102b9d810 "
                    "x0=0x00000000001103e0 x1=0x0000000000000001")
        with tempfile.TemporaryDirectory(prefix="encore-first-unmapped-write-") as tmp:
            root = Path(tmp)
            for name in ("result.tsv", "stderr.log"):
                (root / name).write_text("")
            (root / "eden_log.txt").write_text(
                original + "\n" + original.replace("0x1103f0", "0x1104f0") + "\n")
            frontier = scan_runtime_streams(
                root / "result.tsv", root / "stderr.log", root / "eden_log.txt")
            self.assertEqual(frontier["first_unmapped_write"], original)
            self.assertEqual(frontier["last_record"].count("EDEN_GUEST_FIRST_UNMAPPED_WRITE"), 1)

    def test_vi2_scope_never_replays_unrelated_ns1_and_preserves_receipt_inventory(self):
        manifest = json.loads((ROOT / "games.json").read_text())
        # VI2 must retain ALL original active NS2 witnesses, even if a
        # new-title first-frame scope temporarily prioritizes a fresh NRO.
        normal = select_games(ROOT, manifest, focused=False, rotation=0)
        vi2 = select_scope_games(ROOT, manifest, scope="ns2-vi2", rotation=0)
        self.assertTrue(vi2)
        self.assertEqual({g["id"] for g in vi2},
                         {g["id"] for g in normal if g["generation"] == "NS2"})
        self.assertTrue(all(g["generation"] == "NS2" for g in vi2))
        expected = {"host-runtime-link", "host-runtime-ipc-fixture"}
        expected.update(g["id"] for g in vi2)
        expected.update(g["id"] + "-input" for g in vi2)
        self.assertEqual(focused_guest_ids(ROOT, manifest, scope="ns2-vi2"),
                         expected)
        self.assertNotIn("ns1-space-nx", expected)
        self.assertNotIn("ns1-pixelwheels", expected)
        catalogue = {e["witness_id"]: e for e in load_catalog(ROOT)
                     if e.get("witness_id")}
        eligible_ns1 = {g["id"] for g in manifest
                        if g["generation"] == "NS1"
                        and catalogue[g["id"]]["state"] == "active"
                        and not g.get("diagnostic_hold")
                        and catalogue[g["id"]].get("splash_only_observation") is None}
        if not eligible_ns1:
            with self.assertRaisesRegex(
                    ValueError, "No active unheld NS1 first-frame witnesses"):
                select_scope_games(ROOT, manifest, scope="ns1-graphics")
            with self.assertRaisesRegex(
                    ValueError, "No active unheld NS1 first-frame witnesses"):
                focused_guest_ids(ROOT, manifest, scope="ns1-graphics")
        else:
            ns1 = select_scope_games(
                ROOT, manifest, scope="ns1-graphics",
                rotation=int(os.environ.get("GITHUB_RUN_NUMBER", "0")))
            self.assertTrue(ns1)
            self.assertTrue(all(g["generation"] == "NS1" for g in ns1))
            self.assertTrue({g["id"] for g in ns1} <= eligible_ns1)
            self.assertFalse({g["id"] for g in ns1} &
                             {e["witness_id"] for e in load_catalog(ROOT)
                              if e["state"] in ("validated", "graduated")})
            self.assertEqual(
                focused_guest_ids(ROOT, manifest, scope="ns1-graphics"),
                {"host-runtime-link", "host-runtime-ipc-fixture"} |
                {gid for g in ns1 for gid in (g["id"], g["id"] + "-input")})
        # A reviewed graphics PASS leaves ordinary rotation but retains
        # a dedicated, explicit input-to-gameplay follow-up opportunity.
        gdx = select_scope_games(ROOT, manifest, scope="ns1-gdx", rotation=0)
        self.assertEqual({g["id"] for g in gdx},
                         {"ns1-pixelwheels", "ns1-unlucky", "ns1-peppercarrot"})
        self.assertFalse({g["id"] for g in gdx} & {g["id"] for g in normal})
        with self.assertRaisesRegex(ValueError, "Invalid TestBench scope"):
            select_scope_games(ROOT, manifest, scope="invalid")

    def test_wait_stack_preserves_only_first_eight_main_guest_frames(self):
        with tempfile.TemporaryDirectory(prefix="encore-guest-wait-stack-") as tmp:
            root = Path(tmp)
            (root / "result.tsv").write_text("")
            (root / "eden_log.txt").write_text("")
            frames = [
                "EDEN_HOST_GUEST_UNWIND tid=85 depth={} fp=0x{:x} ra=0x{:x}".format(
                    i, 0x1081d000 + i * 0x10, 0x81130000 + i * 4)
                for i in range(8)
            ]
            (root / "stderr.log").write_text(
                "\n".join(frames + [
                    "EDEN_HOST_GUEST_UNWIND tid=89 depth=0 fp=0x1082d000 ra=0x81140000",
                ]) + "\n")
            frontier = scan_runtime_streams(
                root / "result.tsv", root / "stderr.log", root / "eden_log.txt")
            self.assertEqual(frontier["main_wait_stack"], "\n".join(frames))
            self.assertNotIn("tid=89", frontier["main_wait_stack"])

    def test_guest_wait_snapshot_exposes_real_pending_syncpoint_count(self):
        with tempfile.TemporaryDirectory(prefix="encore-syncpoint-snapshot-") as tmp:
            root = Path(tmp)
            for name in ("result.tsv", "eden_log.txt"):
                (root / name).write_text("")
            (root / "stderr.log").write_text(
                "EDEN_BOOT_STAGE stage=guest_run_begin\n"
                "EDEN_HOST_GUEST_WAIT_SYNCPT id=1 guest=14 retired=10 native_retired=14 outstanding=1\n"
                "EDEN_HOST_GUEST_WAIT_SYNCPT pending_ids=1 captured=1\n")
            frontier = scan_runtime_streams(
                root / "result.tsv", root / "stderr.log", root / "eden_log.txt")
            self.assertEqual(frontier["pending_syncpoints"],
                             "EDEN_HOST_GUEST_WAIT_SYNCPT pending_ids=1 captured=1")
            self.assertEqual(frontier["last_stage"], "EDEN_BOOT_STAGE stage=guest_run_begin")

    def test_guest_first_low_read_records_real_pc_without_guest_success(self):
        record = ("[  7.649990] Core.ARM <Error> "
                  "EDEN_GUEST_FIRST_UNMAPPED_READ core=2"
                  " pc=0x0000011122223333 lr=0x0000011122224444"
                  " sp=0x0000002233334444 address=0x8 bytes=8")
        fault = ns2_first_low_guest_read(record)
        self.assertEqual(fault["core"], 2)
        self.assertEqual(fault["guest_pc"], "0x0000011122223333")
        self.assertEqual(fault["fault_address"], "0x8")
        self.assertIn("not the corrupt pointer", fault["qualification"])
        self.assertIsNone(ns2_first_low_guest_read(
            "Unmapped Read64 @ 0x00000000000008"))
        with self.assertRaisesRegex(ValueError, "Duplicated"):
            ns2_first_low_guest_read(record + "\\n" + record)
        with self.assertRaisesRegex(ValueError, "Invalid"):
            ns2_first_low_guest_read(record.replace("address=0x8", "address=0x1000"))

    def test_native_late_rgb_screenshot_is_evidence_not_a_pass(self):
        first = "EDEN_HOST_FRAME stage=unverified_frame_saved success=1\n"
        callback = "EDEN_HOST_FRAME stage=capture_callback varied=0\n"
        late = "EDEN_HOST_FRAME stage=capture_callback varied=1\n"
        early = ns2_unverified_capture_history(first + callback)
        after = ns2_unverified_capture_history(first + callback + first + late)
        self.assertEqual(early["successful_readbacks"], 1)
        self.assertFalse(early["late_rgb_readback_replaced_initial"])
        self.assertEqual(after["successful_readbacks"], 2)
        self.assertTrue(after["late_rgb_readback_replaced_initial"])
        self.assertIn("DIAGNOSTIC ONLY", after["qualification"])
        with self.assertRaisesRegex(ValueError, "Unbounded"):
            ns2_unverified_capture_history(first * 25)

    def test_native_tic_resolution_requires_actual_draw_bindings(self):
        def receipt(null, first_index, first_view):
            return ("EDEN_HOST_GPU_TIC stage=resolved pipeline=a2119cff35055351"
                    f" descriptors=1 null={null} first_index={first_index}"
                    f" first_view={first_view} first_sampler=1"
                    " tic_limit=1023 tsc_limit=4095\n")
        # A shader's texture declaration alone cannot certify a bound image.
        blank = ns2_gpu_tic_resolution(receipt(1, 0, 0))
        resolved = ns2_gpu_tic_resolution(receipt(0, 7, 42))
        self.assertEqual(blank[0]["resolution"], "ALL_NULL")
        self.assertEqual(resolved[0]["resolution"], "ALL_RESOLVED")
        self.assertEqual(resolved[0]["first_tic_index"], 7)
        self.assertEqual(resolved[0]["first_image_view"], 42)
        self.assertIn("DIAGNOSTIC ONLY", resolved[0]["qualification"])
        self.assertEqual(ns2_gpu_tic_resolution(
            "EDEN_HOST_GPU_SHADER stage=resources textures=1\n"), [])
        with self.assertRaisesRegex(ValueError, "Invalid"):
            ns2_gpu_tic_resolution(receipt(2, 0, 0))
        with self.assertRaisesRegex(ValueError, "Invalid"):
            ns2_gpu_tic_resolution(receipt(0, 1024, 42))
        with self.assertRaisesRegex(ValueError, "Unbounded"):
            ns2_gpu_tic_resolution(receipt(1, 0, 0) * 13)

    def test_gpu_occlusion_readback_requires_actual_query_completion(self):
        positive = "EDEN_HOST_GPU_OCCLUSION stage=draw_complete status=0 samples=2048\n"
        zero = "EDEN_HOST_GPU_OCCLUSION stage=draw_complete status=0 samples=0\n"
        bad = "EDEN_HOST_GPU_OCCLUSION stage=draw_complete status=-4 samples=0\n"
        self.assertEqual(
            [x["coverage"] for x in ns2_gpu_draw_coverage(positive + zero)],
            ["POSITIVE", "ZERO"])
        self.assertEqual(ns2_gpu_draw_coverage(bad)[0]["coverage"], "UNKNOWN")
        self.assertEqual(ns2_gpu_draw_coverage("EDEN_HOST_GPU_DRAW stage=configured"), [])
        with self.assertRaisesRegex(ValueError, "Unbounded"):
            ns2_gpu_draw_coverage(positive * 3)

    def test_ns2_gpu_source_boundary_is_not_a_qualified_screenshot(self):
        log = (
            "EDEN_HOST_GPU_SOURCE stage=pre_vi2_readback visit=1"
            " width=2 height=2 pixels=4 different=0 first=ff:ff:ff:ff"
            " format=1 rgb_valid=1 alpha_valid=1"
            " rgb_diff=0 alpha_diff=0 rgb_nonzero=4 alpha_nonzero=4\n"
            "EDEN_HOST_GPU_SOURCE stage=pre_vi2_readback visit=4"
            " width=2 height=2 pixels=4 different=2 first=00:00:00:ff"
            " format=1 rgb_valid=1 alpha_valid=1"
            " rgb_diff=2 alpha_diff=0 rgb_nonzero=2 alpha_nonzero=4\n"
            "EDEN_HOST_GPU_SOURCE stage=pre_vi2_readback visit=120"
            " width=2 height=2 pixels=4 different=3 first=00:00:00:ff"
            " format=1 rgb_valid=1 alpha_valid=1"
            " rgb_diff=0 alpha_diff=3 rgb_nonzero=0 alpha_nonzero=1\n")
        evidence = ns2_gpu_image_boundary(log)
        self.assertEqual([item["source_image"] for item in evidence],
                         ["UNIFORM", "NONUNIFORM", "NONUNIFORM"])
        self.assertEqual([item["rgb_image"] for item in evidence],
                         ["UNIFORM", "NONUNIFORM", "UNIFORM"])
        self.assertEqual([item["alpha_image"] for item in evidence],
                         ["UNIFORM", "UNIFORM", "NONUNIFORM"])
        self.assertEqual([item["layer_visit"] for item in evidence], [1, 4, 120])
        self.assertEqual([item["rgb_nonzero_pixels"] for item in evidence], [4, 2, 0])
        self.assertTrue(all("DIAGNOSTIC ONLY" in e["qualification"] for e in evidence))
        self.assertEqual(ns2_gpu_image_boundary("guest_shader_draw PASS"), [])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            ns2_gpu_image_boundary(log + log.splitlines()[0] + "\n")
        with self.assertRaisesRegex(ValueError, "Invalid"):
            ns2_gpu_image_boundary(log.replace("rgb_diff=2", "rgb_diff=5"))
        with self.assertRaisesRegex(ValueError, "Invalid"):
            ns2_gpu_image_boundary(log.replace(
                "pixels=4", "pixels=5", 1))

    def test_trace_archive_is_separate_and_reports_incompleteness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            normal = root/"normal.log"
            replay = root/"replay.log"
            normal.write_bytes(b"first\npartial")
            replay.write_bytes(b"row\n"*100)
            a = archive_runtime_streams(root/"out/normal", {
                "eden_log.txt": normal, "missing.log": root/"missing"},
                phase="ordinary-run", limit=64)
            b = archive_runtime_streams(root/"out/replay", {
                "eden_log.txt": replay}, phase="separate-timeout-replay", limit=64)
            self.assertEqual(a["streams"][0]["status"], "COMPLETE")
            self.assertFalse(a["streams"][0]["final_line_complete"])
            self.assertEqual(a["streams"][1]["status"], "MISSING")
            self.assertEqual(b["streams"][0]["status"], "CAPPED")
            self.assertEqual((root/"out/normal/eden_log.txt").read_bytes(), normal.read_bytes())
            self.assertIn(b"middle omitted", (root/"out/replay/eden_log.txt").read_bytes())
            self.assertEqual(json.loads((root/"out/replay/manifest.json").read_text()), b)

    def test_linker_diagnostics_not_capped_at_five(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"link.log"
            errors = [f"ld.lld-18: error: undefined symbol: symbol_{i}" for i in range(8)]
            p.write_text("\n".join(errors + errors))
            self.assertEqual(exact_diagnostics([p], runtime_link=True), errors)
            self.assertEqual(len(exact_diagnostics([p])), 5)

    def test_corpus_failure_diagnostics(self):
        cases=[{"id":"game","status":"FAIL"},{"id":"other","status":"BLOCKED"},
               {"id":"fixture","status":"BLOCKED"}]
        self.assertEqual(diagnostic_cases({"cases":cases},"guest",{"game","other"}),
                         [cases[0],cases[2]])
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"game.log"
            p.write_text("Input <Error> ordinary warning\nDebug <Critical> guest fault\n")
            self.assertEqual(exact_diagnostics([p]),["Debug <Critical> guest fault"])

    def test_runtime_frontier_is_capture_local_and_timeout_is_not_configuration(self):
        info = "[   4.433249] Service.NVDRV <Info> core/hle/service/nvdrv/devices/nvhost_gpu.cpp:1546:ChannelSetTimeout: called, timeout=0x3e8"
        error = "[   4.500000] Service <Error> core/hle/service/service.cpp:343:HandleSyncRequest: recoverable"
        critical = "[   4.600000] Debug <Critical> video_core/gpu.cpp:42:Run: guest fault"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"game.log"
            p.write_text("\n".join(["--- capture 1/2 ---", "--- eden_log.txt ---", critical,
                                   "--- capture 2/2 ---", "--- result.tsv ---",
                                   "game_loaded\tPASS", "cpu_manager_ready\tPASS",
                                   "--- stderr.log ---", "EDEN_BOOT_STAGE stage=guest_run_begin",
                                   "--- eden_log.txt ---", info, error,
                                   "--- timeout-gdb.log ---", "GDB timeout capture rc=1"]))
            frontier = runtime_frontier([p])
            self.assertEqual(frontier["last_pass"], "cpu_manager_ready\tPASS")
            self.assertEqual(frontier["last_stage"], "EDEN_BOOT_STAGE stage=guest_run_begin")
            self.assertEqual(frontier["first_error"], error)
            self.assertEqual(frontier["last_record"], error)
            self.assertIsNone(frontier["first_critical"])
            self.assertIsNone(frontier["first_fail"])
            p.write_text(info + "\nGDB timeout capture rc=1\n")
            self.assertEqual(exact_diagnostics([p]), [])
            self.assertEqual(findings([p], {}), ([], []))
            self.assertEqual(runtime_frontier([p]), {})
            p.write_text("--- result.tsv ---\ngame_loaded\tPASS\ncpu_manager_ready\tFAIL\n"
                         "--- eden_log.txt ---\n" + critical + "\n")
            frontier = runtime_frontier([p])
            self.assertEqual(frontier["first_fail"], "cpu_manager_ready\tFAIL")
            self.assertEqual(frontier["first_critical"], critical)
            self.assertEqual(exact_diagnostics([p]), [critical])

    def test_runtime_evidence_survives_capture_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result, stderr, guest = (root/name for name in ("result.tsv", "stderr.log", "eden_log.txt"))
            result.write_text("game_loaded\tPASS\ncpu_manager_ready\tPASS\n")
            stderr.write_text("EDEN_BOOT_STAGE stage=guest_run_begin\n")
            info = b"[   0.000001] Service <Info> core/service.cpp:10:Run: normal\n"
            critical = b"[   12.100000] GPU <Critical> video_core/gpu.cpp:42:Run: fault\n"
            target = b"[   29.100000] Service <Info> core/nv.cpp:51:Submit: EDEN_HOST_NS2_SYNCPT_TARGET sample=512 id=1 target=1024\n"
            last = b"[   29.950000] Service.HID <Info> hid_core/npad.cpp:721:OnUpdate: alive\n"
            guest.write_bytes(info*38000 + critical + info*38000 + target + last + b"partial")
            evidence = scan_runtime_streams(result, stderr, guest)
            self.assertEqual(evidence["first_critical"], critical.decode().strip())
            self.assertEqual(evidence["last_record"], last.decode().strip())
            self.assertEqual(evidence["last_syncpoint_target"], target.decode().strip())
            self.assertEqual(evidence["last_pass"], "cpu_manager_ready\tPASS")
            self.assertEqual(evidence["last_stage"], "EDEN_BOOT_STAGE stage=guest_run_begin")
            retained = bounded_capture(guest)
            self.assertIn(last, retained)
            self.assertNotIn(critical, retained)
            self.assertIn(b"[... middle omitted at capture ...]", retained)
            self.assertLess(len(retained), 2_000_100)
            report = root/"report.json"
            report.write_text(json.dumps({"schema": 1, "status": "FAIL", "source_pair": None,
                "cases": [{"id": "ns2-nces", "status": "TIMEOUT", "runtime_frontier": evidence}]}))
            self.assertEqual(read_report(report, "guest")["cases"][0]["runtime_frontier"], evidence)
            guest.write_bytes(b"X"*100000 + b"\n" + last + b"partial")
            self.assertEqual(scan_runtime_streams(result, stderr, guest)["last_record"], last.decode().strip())
            guest.write_bytes(info)
            self.assertEqual(bounded_capture(guest), info)

    def test_syncpoint_evidence_keeps_target_and_query_separate(self):
        target = "EDEN_HOST_NS2_SYNCPT_TARGET sample=1 id=4 target=17 increment=2 completion=2 entries=1"
        query = "EDEN_HOST_NS2_SYNCPT_QUERY sample=1 id=4 guest=15 retired=15"
        middle = query.replace("sample=1", "sample=2")
        last = query.replace("sample=1", "sample=32").replace("guest=15", "guest=16")
        other = query.replace("id=4", "id=5")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"ns2.log"
            p.write_text("\n".join([target, query, middle, last, other, target,
                                    "EDEN_HOST_NS2_SYNCPT_QUERY sample=bad id=4 guest=0 retired=0"]))
            self.assertEqual(syncpoint_evidence([p,p]), [query,last,target,other])
            self.assertEqual(syncpoint_evidence([Path(tmp)/"missing.log"]), [])

    def test_focused_host_coverage_does_not_reject_extra_known_checks(self):
        # Actual run #48299445046: 51 host checks ran even though the
        # graphical scope designated five mandatory checks. Preserve all
        # authentic receipts without marking the report as malformed.
        complete = {"ns2-vi2", "ns2-gpfifo", "host-optional"}
        focused = {"ns2-vi2", "ns2-gpfifo"}
        report = {"cases": [{"id": name, "status": "PASS"} for name in sorted(complete)],
                  "status": "PASS"}
        complete_inventory(report, complete, focused)
        self.assertNotIn("errors", report)
        self.assertEqual(suite_status(report, "host"), "PASS")
        poisoned = {"cases": [{"id": "unknown", "status": "PASS"}], "status": "PASS"}
        complete_inventory(poisoned, complete, focused)
        self.assertTrue(poisoned.get("errors"))
        self.assertEqual(poisoned["status"], "BLOCKED")

    def test_focused_inventory_is_not_full_qualification(self):
        report={"cases":[{"id":"gpu","status":"PASS"}],"status":"PASS"}
        complete_inventory(report, {"gpu","cpu"}, {"gpu"})
        self.assertEqual(report["cases"][1]["status"],"NOT_TESTED")
        self.assertFalse(report.get("errors"))
        self.assertEqual(suite_status(report,"host"),"BLOCKED")
        missing={"cases":[],"status":"PASS"}
        complete_inventory(missing, {"gpu","cpu"}, {"gpu"})
        self.assertTrue(missing.get("errors"))
        self.assertEqual(missing["status"],"BLOCKED")

    def test_ns2_linux_graph(self):
        rows = [{"file": "/src/" + owner, "arguments": ["clang++"] +
                 (["-DEDEN_HOST_GSV=1"] if i == 0 else []) +
                 list(NS2_GRAPH_REQUIRED_DEFINITIONS.get(owner, ()))}
                for i, owner in enumerate(NS2_GRAPH_OWNERS)]
        require_ns2_graph(rows)
        # Each presentation owner is mandatory even if all GSV IPC owners
        # are present. Missing/duplicate portable layer must identify itself.
        self.assertIn("video_core/renderer_vulkan/present/layer.cpp", NS2_GRAPH_OWNERS)
        self.assertIn("video_core/renderer_vulkan/renderer_vulkan.cpp", NS2_GRAPH_OWNERS)
        self.assertIn("video_core/renderer_vulkan/vk_pipeline_cache.cpp", NS2_GRAPH_OWNERS)
        with self.assertRaisesRegex(ValueError, "renderer_vulkan/renderer_vulkan.cpp"):
            require_ns2_graph([row for row in rows
                               if not row["file"].endswith("/renderer_vulkan/renderer_vulkan.cpp")])
        with self.assertRaisesRegex(ValueError, "renderer_vulkan/renderer_vulkan.cpp"):
            require_ns2_graph(rows + [next(row for row in rows
                                           if row["file"].endswith("/renderer_vulkan/renderer_vulkan.cpp"))])
        with self.assertRaisesRegex(ValueError, "renderer_vulkan/vk_pipeline_cache.cpp"):
            require_ns2_graph([row for row in rows
                               if not row["file"].endswith("/renderer_vulkan/vk_pipeline_cache.cpp")])
        with self.assertRaisesRegex(ValueError, "renderer_vulkan/vk_pipeline_cache.cpp"):
            require_ns2_graph(rows + [next(row for row in rows
                                           if row["file"].endswith("/renderer_vulkan/vk_pipeline_cache.cpp"))])
        with self.assertRaisesRegex(ValueError, "renderer_vulkan/present/layer.cpp"):
            require_ns2_graph(rows[:-1])
        with self.assertRaisesRegex(ValueError, "renderer_vulkan/present/layer.cpp"):
            require_ns2_graph(rows + [rows[-1]])
        for invalid in (rows[1:], rows + [rows[1]],
                        [{**rows[0], "arguments": ["clang++"]}, *rows[1:]],
                        [rows[0], {**rows[1], "arguments": ["clang++", "-DPS5_NATIVE=1"]}, *rows[2:]]):
            with self.assertRaises(ValueError):
                require_ns2_graph(invalid)
        for owner, definitions in NS2_GRAPH_REQUIRED_DEFINITIONS.items():
            for definition in definitions:
                altered = [{**row, "arguments": [a for a in row["arguments"] if a != definition]}
                           if row["file"].endswith("/" + owner) else row for row in rows]
                with self.assertRaisesRegex(ValueError, "lacks " + definition):
                    require_ns2_graph(altered)

    def test_vulkan_frame_receipt(self):
        stages = GAME_PREFIX + ["game_capture_shutdown", "core_shutdown", "core_destroyed", "HEADLESS_COMPLETE"]
        receipt = "\n".join(stage + "\tPASS" for stage in stages)
        stderr = "EDEN_HOST_PROCESS_GENERATION switch2=0\nEDEN_BOOT_STAGE stage=guest_run_begin\n"
        log = "Render.Vulkan <Info> Device: llvmpipe\n"
        header = b"P6\n1280 720\n255\n"
        blank = b"\x00" * (1280 * 720 * 3)
        # This fixture represents actual interior foreground geometry,
        # not a narrow bottom-edge marker that must be rejected.
        scene = bytearray(blank)
        for y in range(260, 380):
            begin = 3 * (1280 * y + 480)
            scene[begin:begin + 480] = b"\xff" * 480
        frame = header + bytes(scene)
        validate_vulkan_frame(receipt, stderr, log, frame)
        # Reproduce the four-color off-white captures independently of
        # source byte ordering (no hard-coded frame SHA or title).
        white = bytes((255, 255, 255)) * 874845
        white += bytes((255, 254, 252)) * 39861
        white += bytes((255, 254, 253)) * 4626
        white += bytes((255, 255, 254)) * 2268
        self.assertEqual(len(white), len(blank))
        self.assertFalse(qualifies_frame(header + white))
        with self.assertRaisesRegex(ValueError, "near-flat"):
            validate_vulkan_frame(receipt, stderr, log, header + white)
        one_pixel = header + b"\xff\xff\xff" + blank[3:]
        self.assertFalse(qualifies_frame(one_pixel))
        # A tiny high-contrast corner marker passed the old contrast-only
        # oracle, despite no meaningful source image. Check spatial breadth.
        corner = bytearray(blank)
        for y in range(24):
            for x in range(17):
                at = 3 * (1280 * y + x)
                corner[at:at + 3] = b"\xfc\x9c\x00"
        self.assertFalse(qualifies_frame(header + bytes(corner)))
        with self.assertRaisesRegex(ValueError, "near-flat"):
            validate_vulkan_frame(receipt, stderr, log, header + bytes(corner))
        # Black-frame dither may exceed the old 16-bit contrast and
        # spatial-footprint rules but be completely indecipherable.
        # Reject the generic case, while permitting bright thin pixel art.
        dark_row = b"".join(bytes((v, v, v)) for v in (0, 7, 18, 23)) * 320
        dark_frame = header + dark_row * 720
        self.assertFalse(qualifies_frame(dark_frame))
        with self.assertRaisesRegex(ValueError, "near-flat"):
            validate_vulkan_frame(receipt, stderr, log, dark_frame)
        # A faint colored motif on a black/gray checker has enough channel
        # contrast and footprint for the previous oracle, but no readable
        # luminance. This is not a qualified first game image.
        dim = bytearray((b"\x00\x00\x00" + b"\x12\x12\x12") * (1280 * 720 // 2))
        for y in range(270, 350):
            for x in range(450, 530):
                if y < 278 or y >= 342 or x < 458 or x >= 522:
                    at = 3 * (1280 * y + x)
                    dim[at:at + 3] = b"\x24\x0f\x24"
        dim_frame = header + bytes(dim)
        self.assertFalse(qualifies_frame(dim_frame))
        with self.assertRaisesRegex(ValueError, "near-flat"):
            validate_vulkan_frame(receipt, stderr, log, dim_frame)
        # DDLC displayed a 256x10 white bottom-edge bar on a black screen
        # after its ACC crash was fixed. This is not a game image.
        thin = bytearray(blank)
        for y in range(710, 720):
            for x in range(256):
                at = 3 * (1280 * y + x)
                thin[at:at + 3] = b"\xff\xff\xff"
        self.assertFalse(qualifies_frame(header + bytes(thin)))
        with self.assertRaisesRegex(ValueError, "near-flat"):
            validate_vulkan_frame(receipt, stderr, log, header + bytes(thin))
        # A thin line in the middle of a genuinely drawn scene must not be
        # mistaken for an edge-only loading marker.
        center = bytearray(blank)
        for y in range(355, 365):
            for x in range(100, 356):
                at = 3 * (1280 * y + x)
                center[at:at + 3] = b"\xff\xff\xff"
        self.assertTrue(qualifies_frame(header + bytes(center)))
        self.assertTrue(qualifies_frame(frame))
        # The NS2 first-frame oracle now requires *real* sustained
        # compositor activity. Do not weaken the host validator to make this
        # formerly startup-only fixture pass.
        ns2_base = stderr.replace("switch2=0", "switch2=1")
        steady = "EDEN_HOST_FRAME stage=ns2_steady_frame frames=30 age_ms=10000 nonuniform=1\n"
        ns2_stderr = ns2_base + steady
        validate_vulkan_frame(receipt, ns2_stderr, log, frame, expected_generation="NS2")
        for invalid in (
            stderr, ns2_base, ns2_stderr + stderr, ns2_stderr + ns2_stderr, "",
            ns2_base + steady.replace("frames=30", "frames=29"),
            ns2_base + steady.replace("age_ms=10000", "age_ms=9999"),
            ns2_base + steady.replace("nonuniform=1", "nonuniform=0"),
            ns2_base + steady + steady,
        ):
            with self.assertRaises(ValueError):
                validate_vulkan_frame(receipt, invalid, log, frame, expected_generation="NS2")
        with self.assertRaises(ValueError):
            validate_vulkan_frame(receipt, ns2_stderr, log, header + blank, expected_generation="NS2")
        for args in ((receipt, stderr, log, header + blank),
                     (receipt, stderr, log, frame[:-1]),
                     (receipt.replace("core_shutdown\tPASS", "core_shutdown\tFAIL"), stderr, log, frame),
                     (receipt, stderr.replace("switch2=0", "switch2=1"), log, frame),
                     (receipt, stderr, "Null renderer", frame)):
            with self.assertRaises(ValueError):
                validate_vulkan_frame(*args)

    def test_focused_consolidated_status_never_reuses_full_audit(self):
        suite = {"status": "PASS",
                 "cases": [{"id": "executed", "status": "PASS"},
                           {"id": "skipped", "status": "NOT_TESTED"}]}
        self.assertEqual(suite_status(suite, "guest"), "BLOCKED")
        self.assertEqual(suite_status(suite, "guest", {"executed"}), "PASS")
        self.assertEqual(suite_status(suite, "host", {"executed"}), "PASS")
        self.assertEqual(suite_status({"status": "BLOCKED", "cases": []},
                                      "radv", set()), "NOT_TESTED")
        # A focused report fills the unselected RADV inventory with
        # NOT_TESTED rows; this must remain explicitly untested, not blocked.
        unselected = {"status": "BLOCKED",
                      "cases": [{"id": "radv-api", "status": "NOT_TESTED"},
                                {"id": "radv-pipeline", "status": "NOT_TESTED"}]}
        self.assertEqual(suite_status(unselected, "radv", set()), "NOT_TESTED")
        unselected["cases"][1]["status"] = "FAIL"
        self.assertEqual(suite_status(unselected, "radv", set()), "FAIL")
        suite["cases"][0]["status"] = "FAIL"
        self.assertEqual(suite_status(suite, "guest", {"executed"}), "FAIL")
        suite["cases"][0]["status"] = "PASS"
        suite["errors"] = ["missing selected receipt"]
        self.assertEqual(suite_status(suite, "guest", {"executed"}), "BLOCKED")
        suite.pop("errors")
        self.assertEqual(suite_status(suite, "guest", {"missing"}), "BLOCKED")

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

    def test_host_stdout_lifecycle(self):
        raw = ("session_start\tPASS\n"
               "EDEN_SOCKET_PRIME write=1 write_errno=0 read=1 read_errno=0 value=90\n"
               "EDEN_GPU_WORKER_STACK bytes=1048576\n"
               "guest_fault\tFAIL\nunknown\n")
        self.assertEqual(lifecycle_receipt(raw), "session_start\tPASS\nguest_fault\tFAIL\nunknown")
        self.assertIn("write_errno=1", lifecycle_receipt(raw.replace("write_errno=0", "write_errno=1")))

    def test_services_exefs(self):
        nro = bytearray(3*4096)
        struct.pack_into("<I", nro, 0, 0x14000020)
        nro[8:24] = b"HOMEBREWNRO0\0\0\0\0"
        struct.pack_into("<I", nro, 24, len(nro))
        struct.pack_into("<7I", nro, 32, 0, 4096, 4096, 4096, 8192, 4096, 4096)
        npdm = bytearray(0x600)
        npdm[:4] = b"META"
        npdm[0x440:0x444] = b"ACID"
        nso, meta = services_exefs(nro, npdm)
        self.assertEqual(nso[0x100:], nro)
        self.assertEqual(struct.unpack_from("<IIII", nso, 0x30), (0x2100,8192,4096,4096))
        self.assertEqual(struct.unpack_from("<I", meta, 0xb4)[0], 16)
        self.assertEqual(struct.unpack_from("<III", meta, 0x104),
                         tuple(0xf | (group << 29) | sum(1 << (5+s%24) for s in
                               (7,8,9,10,11,17,22,23,24,30,31,33,38,39,69) if s//24==group)
                               for group in range(3)))
        with self.assertRaises(ValueError):
            services_exefs(nro[:-1], npdm)
        _, extended = services_exefs(nro, npdm, integration=True)
        self.assertEqual(struct.unpack_from("<I", extended, 0x100)[0] >> 24, 3)
        masks = struct.unpack_from("<III", extended, 0x104)
        for svc in (1,4,5,6,16,41):
            self.assertTrue(masks[svc//24] & (1 << (5+svc%24)))

    def test_variant_report_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"report.json"
            case = {"id":"host-runtime-ns2-exefs", "status":"FAIL",
                    "variants":{"plain-exefs":{"status":"PASS","sha256":"a"*64},
                                "blz-kip":{"status":"FAIL","reason":"decoder failed"}}}
            raw = {"schema":1,"status":"FAIL","source_pair":None,"cases":[case]}
            path.write_text(json.dumps(raw))
            self.assertEqual(read_report(path,"guest")["cases"][0]["variants"], case["variants"])
            case["status"] = "PASS"
            path.write_text(json.dumps(raw))
            with self.assertRaises(ValueError):
                read_report(path,"guest")

    def test_exefs_receipt(self):
        stages = ["session_start", "core_constructed", "core_initialized",
                  "game_loaded", "cpu_manager_ready", "guest_exit_callback",
                  "core_shutdown", "core_destroyed", "HEADLESS_COMPLETE"]
        result = "\n".join(stage + "\tPASS" for stage in stages)
        stderr = "EDEN_HOST_PROCESS_GENERATION switch2=1\n"
        log = "EDEN_EXEFS_GENERATION title=fixture switch2=1 extended_acid=1\nhello from HOS\n"
        validate_exefs_receipt(result, stderr, log)
        service_log = log.replace("hello from HOS", "\n".join(("EDEN_CORE_FIXTURE_PASS",
            "EDEN_GUEST_TIMER_PASS", "EDEN_GUEST_SYNC_PASS", "EDEN_GUEST_SERVICE_PASS", "EDEN_GUEST_STORAGE_PASS")))
        validate_exefs_receipt(result, stderr, service_log, services=True)
        for marker in ("TIMER", "SYNC", "SERVICE", "STORAGE"):
            with self.assertRaises(ValueError):
                validate_exefs_receipt(result, stderr, service_log.replace(f"EDEN_GUEST_{marker}_PASS", ""), services=True)
        with self.assertRaises(ValueError):
            validate_exefs_receipt(result, stderr, service_log+"EDEN_CORE_FIXTURE_FAIL", services=True)
        for args in ((result, stderr.replace("=1", "=0"), log),
                     (result, stderr, log.replace("hello from HOS", "")),
                     (result, stderr, log.replace("extended_acid=1", "extended_acid=0")),
                     (result.replace("guest_exit_callback", "game_observation_complete"), stderr, log),
                     (result, stderr, log + "<Critical>")):
            with self.assertRaises(ValueError):
                validate_exefs_receipt(*args)

    def test_game_observation_receipts(self):
        prefix = "\n".join(stage + "\tPASS" for stage in GAME_PREFIX)
        complete = prefix + "\n" + "\n".join(stage + "\tPASS" for stage in
            ("guest_exit_callback", "core_shutdown", "core_destroyed", "HEADLESS_COMPLETE"))
        stderr = "EDEN_HOST_PROCESS_GENERATION switch2=0\nEDEN_BOOT_STAGE stage=guest_run_begin\n"
        classify = classify_game_observation
        self.assertEqual(classify(complete, stderr, "guest log", "exit")[0], "PASS")
        second = stderr.replace("switch2=0", "switch2=1")
        self.assertEqual(classify(complete, second, "guest log", "exit",
                                  expected_generation="NS2")[0], "PASS")
        self.assertEqual(classify(complete, stderr, "guest log", "exit",
                                  expected_generation="NS2")[0], "FAIL")
        self.assertEqual(classify(complete, second, "guest log", "exit",
                                  expected_generation="NS1")[0], "FAIL")
        self.assertEqual(classify(prefix, stderr, "guest log", "deadline",
                                  expected_generation="NS2")[0], "FAIL")
        self.assertEqual(classify(prefix, second, "guest log", "deadline",
                                  expected_generation="NS2")[0], "BLOCKED")
        self.assertEqual(classify(prefix, stderr, "guest log", "deadline")[0], "BLOCKED")
        self.assertEqual(classify(prefix, "", "guest log", "deadline")[0], "TIMEOUT")
        self.assertEqual(classify(complete, stderr, "guest log", "error")[0], "FAIL")
        self.assertEqual(classify(complete, stderr, "<Critical>", "exit")[0], "FAIL")
        self.assertEqual(classify(complete.replace("guest_exit_callback", "game_observation_complete"),
                                  stderr, "guest log", "exit")[0], "FAIL")
        self.assertEqual(classify(complete, stderr + stderr, "guest log", "exit")[0], "FAIL")
        self.assertEqual(classify(prefix + "\nguest_fault\tPASS", stderr, "guest log", "deadline")[0], "FAIL")
        self.assertEqual(classify(prefix + "\ncore_shutdown\tFAIL", stderr, "guest log", "deadline")[0], "FAIL")
        self.assertEqual(classify(prefix, stderr, "<Critical>", "deadline")[0], "FAIL")
        self.assertEqual(classify(prefix + "\nguest_exit_callback\tPASS", stderr, "guest log", "deadline")[0], "TIMEOUT")
        self.assertEqual(classify(prefix + "\ngame_observation_complete\tPASS", stderr, "guest log", "deadline")[0], "TIMEOUT")
        self.assertEqual(classify(prefix, stderr + stderr, "guest log", "deadline")[0], "TIMEOUT")
        self.assertEqual(classify(complete, stderr, "guest log", "deadline")[0], "TIMEOUT")

    def test_canonical_staged_location(self):
        pair = {"source_pair":{"engine":"a"*40,"vendor":"b"*40}}
        path = "/home/runner/.cache/encore-linux-headless."+"c"*24+"/source/src/video_core/gpu_thread.cpp"
        self.assertIn("mapping unverified", location(path,3,pair))
        self.assertIn("/blob/"+"b"*40+"/encore-active/eden/src/video_core/gpu_thread.cpp#L3", location(path,3,pair,True))
        self.assertIn("mapping unverified", location(path.replace("/source/src/","/build/"),3,pair,True))
        self.assertIn("mapping unverified", location(path.replace("video_core/","../"),3,pair,True))

    def test_manifest(self):
        self.assertGreaterEqual(len(load_cases(ROOT/"cases.json")),41)
        games=json.loads((ROOT/"games.json").read_text())
        catalogue=load_catalog(ROOT)
        mapped={e["witness_id"]:e for e in catalogue if e.get("witness_id")}
        ids=[g["id"] for g in games]
        self.assertEqual(len(ids),len(set(ids)), "duplicate executable fixture IDs")
        self.assertEqual(set(ids),set(mapped), "executable fixtures and catalogue diverged")
        for game in games:
            self.assertEqual(game["generation"],mapped[game["id"]]["generation"])
            self.assertIn(mapped[game["id"]]["state"],("active","validated"))
        self.assertEqual(len(CHECKS),5)

    def test_p0_regression_scope_preserves_selected_witnesses(self):
        games = json.loads((ROOT/"games.json").read_text())
        selected = select_scope_games(ROOT, games, scope="p0-regression")
        self.assertEqual([x["id"] for x in selected],
                         ["ns1-pixelwheels", "ns2-nces", "ns2-cavestory", "ns2-ringracers"])
        from game_pool import has_reviewed_sustained_host_pass
        import copy
        quake = next(e for e in load_catalog(ROOT) if e.get("witness_id") == "ns1-quakespasmnx")
        self.assertTrue(has_reviewed_sustained_host_pass(quake))
        self.assertEqual(quake["state"], "validated")  # not graduated
        broken = copy.deepcopy(quake)
        broken["post_input_observation"]["clean_lifecycle"] = False
        with self.assertRaisesRegex(ValueError, "incomplete sustained host receipt"):
            has_reviewed_sustained_host_pass(broken)
        for game in selected:
            if game["generation"] == "NS2":
                self.assertEqual(ns2_host_input_plan(game, "p0-regression"), ("gameplay-late", True))

    def test_direct_quake_map_uses_original_guest_cli_only(self):
        from guest import ns1_direct_gameplay_args
        quake = {"id": "ns1-quakespasmnx", "generation": "NS1"}
        self.assertEqual(ns1_direct_gameplay_args(quake, "ns1-after-splash"), "+map e1m1")
        self.assertEqual(ns1_direct_gameplay_args(quake, "p0-regression"), "+map e1m1")
        self.assertIsNone(ns1_direct_gameplay_args(quake, "full"))
        self.assertIsNone(ns1_direct_gameplay_args(quake, "ns1-graphics"))
        self.assertIsNone(ns1_direct_gameplay_args(
            {"id": "ns1-pixelwheels", "generation": "NS1"}, "ns1-after-splash"))
        self.assertIsNone(ns1_direct_gameplay_args(
            {"id": "ns1-quakespasmnx", "generation": "NS2"}, "p0-regression"))

    def test_sustained_progression_rejects_bad_evidence(self):
        from host_runtime import validate_progression
        stderr = ("EDEN_HOST_FRAME stage=progress_sample index=1 frames=0 age_ms=0\n"
                  "EDEN_HOST_FRAME stage=progress_sample index=2 frames=15 age_ms=5000\n"
                  "EDEN_HOST_FRAME stage=progress_sample index=3 frames=30 age_ms=10000\n")
        with patch("host_runtime.qualifies_frame", return_value=True):
            self.assertEqual(validate_progression(stderr, [b"a", b"b", b"c"], b"c")["duration_ms"], 10000)
            for log, images, final in (
                (stderr.replace("age_ms=10000", "age_ms=9999"), [b"a", b"b", b"c"], b"c"),
                (stderr.replace("frames=30", "frames=29"), [b"a", b"b", b"c"], b"c"),
                (stderr, [b"a", b"a", b"c"], b"c"),
                (stderr, [b"a", b"b", b"c"], b"d"),
                (stderr, [b"a", b"b"], b"b"),
            ):
                with self.assertRaises(ValueError):
                    validate_progression(log, images, final)
        with patch("host_runtime.qualifies_frame", return_value=False):
            with self.assertRaises(ValueError):
                validate_progression(stderr, [b"a", b"b", b"c"], b"c")

if __name__=="__main__":
    unittest.main()
