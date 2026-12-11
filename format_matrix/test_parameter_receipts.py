"""Receipts must survive large Vulkan logs without equating mock input to gameplay."""
import copy
import json
import tempfile
import threading
import time
from pathlib import Path
import unittest
from format_matrix import parameter_bench as bench

class HostEventCapture(unittest.TestCase):
    def test_late_pad_edges_beyond_short_preview_and_verified_frame(self):
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)/'stdout.log'
            err=Path(td)/'stderr.log'
            with out.open('wb') as stream:
                stream.write((b'ordinary renderer output\n')*50000)
                stream.write(b'EDEN_HOST_FRAME stage=renderer_raw_pixels mapped=1 valid=1 varied=1\n')
                stream.write(b'EDEN_HOST_FRAME stage=capture_callback varied=1\n')
                stream.write(b'EDEN_HOST_FRAME stage=swapchain_present_return\n')
            with err.open('wb') as stream:
                # The live headless C++ emits generation and mock pad edges to stderr.
                stream.write(b'EDEN_HOST_PROCESS_GENERATION switch2=0\n')
                for i,key in enumerate(('plus','a','a','a'),1):
                    stream.write(f'EDEN_HOST_PAD_STIMULUS stage=mock_read step={i} button={key}\n'.encode())
            self.assertGreater(out.stat().st_size,131072)
            x=bench.scan_runtime_events((out,err))
            self.assertEqual(x['process_generation'],'NS1')
            self.assertEqual(x['pad_steps'],[(1,'plus'),(2,'a'),(3,'a'),(4,'a')])
            self.assertTrue(x['raw_pixels_varied'])
            self.assertTrue(x['capture_varied'])
            self.assertEqual(x['present_returns'],1)


    def test_post_level_up_edge_is_collected_from_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)/'stdout.log'
            err=Path(td)/'stderr.log'
            out.write_bytes(b'EDEN_HOST_FRAME stage=renderer_raw_pixels mapped=1 valid=1 varied=1\\n'.replace(b'\\n',b'\n'))
            err.write_bytes(
                b'EDEN_HOST_PROCESS_GENERATION switch2=1\n' +
                b''.join(
                    f'EDEN_HOST_PAD_STIMULUS stage=mock_read step={index} button={button}\n'.encode()
                    for index,button in enumerate(('plus','a','a','a','up'),1)
                )
            )
            evidence=bench.scan_runtime_events((out,err))
            self.assertEqual(evidence['process_generation'],'NS2')
            self.assertEqual(evidence['pad_steps'],
                             [(1,'plus'),(2,'a'),(3,'a'),(4,'a'),(5,'up')])
            self.assertTrue(evidence['raw_pixels_varied'])

    def test_post_move_fire_requires_six_real_pad_receipts(self):
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)/'stdout.log'
            err=Path(td)/'stderr.log'
            out.write_bytes(b'EDEN_HOST_FRAME stage=renderer_raw_pixels mapped=1 valid=1 varied=1\\n'.replace(b'\\n',b'\n'))
            seq=('plus','a','a','a','up','zr')
            err.write_bytes(
                b'EDEN_HOST_PROCESS_GENERATION switch2=1\n' +
                b''.join(
                    f'EDEN_HOST_PAD_STIMULUS stage=mock_read step={i} button={button}\n'.encode()
                    for i,button in enumerate(seq,1)
                )
            )
            e=bench.scan_runtime_events((out,err))
            expected=list(enumerate(seq,1))
            self.assertEqual(e['pad_steps'],expected)
            self.assertEqual(e['process_generation'],'NS2')
            self.assertNotEqual(e['pad_steps'][:-1],expected)
            self.assertTrue(e['raw_pixels_varied'])

    def test_two_host_player_slots_require_distinct_real_opens(self):
        actual = (
            '[   0.1] Input: EDEN_PAD_OPEN player=1 user=84 handle=7\n'
            '[   0.2] Input: EDEN_PAD_OPEN player=2 user=85 handle=8\n'
        )
        slots=bench.read_guest_pad_slots(actual)
        self.assertTrue(bench.pad_slots_verified(slots,2))
        self.assertFalse(bench.pad_slots_verified(slots,1))
        self.assertFalse(bench.pad_slots_verified(slots[:1],2))
        self.assertFalse(bench.pad_slots_verified(slots[:1]+[dict(slots[1],user=84)],2))
        self.assertFalse(bench.pad_slots_verified(slots[:1]+[dict(slots[1],handle=7)],2))
        self.assertFalse(bench.pad_slots_verified(slots[:1]+[dict(slots[1],player=1)],2))

    def test_parameter_pairs_reject_mixed_contents_and_backend(self):
        plan=bench.validate_plan()
        self.assertEqual(len(plan['scenarios']),11)
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            folder=root/'format_matrix'
            folder.mkdir()
            changed=copy.deepcopy(plan)
            for s in changed['scenarios']:
                if s['id']=='buttonbreak-two-users':
                    s['file']='main.lz4.nsp'
            (folder/'scenarios.json').write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError,'Confounded parameter pair'):
                bench.validate_plan(root)
            changed=copy.deepcopy(plan)
            for s in changed['scenarios']:
                if s['id']=='buttonbreak-nsp-null-renderer':
                    s['backend']='vulkan'
                    # Remove the Null-only observation knob so this mutation
                    # reaches the independent paired-backend guard.
                    s.pop('null_observe_ms')
            (folder/'scenarios.json').write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError,'does not vary'):
                bench.validate_plan(root)

    def test_null_observation_requires_real_bounded_teardown_budget(self):
        plan=bench.validate_plan()
        nulls=[s for s in plan['scenarios'] if s['backend']=='null']
        self.assertEqual(len(nulls),2)
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            folder=root/'format_matrix'
            folder.mkdir()
            for broken in (0,1999,30001,30000):
                changed=copy.deepcopy(plan)
                for s in changed['scenarios']:
                    if s['id']=='buttonbreak-nsp-null-renderer':
                        s['null_observe_ms']=broken
                (folder/'scenarios.json').write_text(json.dumps(changed))
                with self.assertRaisesRegex(ValueError,'Null renderer needs bounded'):
                    bench.validate_plan(root)

    def test_parallel_scheduler_is_bounded_and_results_remain_ordered(self):
        plan=bench.validate_plan()
        self.assertEqual(plan['budget']['max_parallel'],1)
        self.assertEqual(plan['budget']['max_vulkan_parallel'],1)
        self.assertEqual(plan['budget']['max_shards'],3)
        self.assertEqual({s['pad'] for s in plan['scenarios'] if s['suite']=='post-menu'},
                         {'confirm-four-move','confirm-four-move-fire'})
        self.assertEqual(sum(map(len,plan['shards'])),11)
        cases=[
            {'id':f'v{i}','game':'ns1-buttonbreak','backend':'vulkan'} for i in range(5)
        ]+[
            {'id':f'n{i}','game':'ns2-buttonbreak','backend':'null'} for i in range(2)
        ]
        lock=threading.Lock()
        active=0
        gpu=0
        peak=0
        peak_gpu=0
        def fake_one(s,source,runtime,out):
            nonlocal active,gpu,peak,peak_gpu
            with lock:
                active+=1
                gpu+=int(s['backend']=='vulkan')
                peak=max(peak,active)
                peak_gpu=max(peak_gpu,gpu)
            time.sleep(.025)
            with lock:
                active-=1
                gpu-=int(s['backend']=='vulkan')
            return {'id':s['id'],'status':'RUNTIME_EXIT_0',
                    'image':{'nonuniform':False}}
        results=bench.execute_scenarios(cases,None,None,None,1,1,fake_one)
        self.assertEqual([x['id'] for x in results],[x['id'] for x in cases])
        self.assertEqual(peak,1)
        self.assertEqual(peak_gpu,1)

    def test_shard_coverage_rejects_duplicate_and_missing_games(self):
        plan=bench.validate_plan()
        self.assertEqual({name for group in plan['shards'] for name in group},
                         {s['id'] for s in plan['scenarios']})
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            folder=root/'format_matrix'
            folder.mkdir()
            for mutation in ('duplicate','missing','split-pair'):
                changed=copy.deepcopy(plan)
                if mutation=='duplicate':
                    changed['shards'][1].append(changed['shards'][0][0])
                elif mutation=='missing':
                    changed['shards'][1].pop()
                else:
                    a=changed['shards'][0][0]
                    b=changed['shards'][1][0]
                    changed['shards'][0][0]=b
                    changed['shards'][1][0]=a
                (folder/'scenarios.json').write_text(json.dumps(changed))
                with self.assertRaisesRegex(ValueError,
                        'Shard coverage|Matched renderer'):
                    bench.validate_plan(root)

    def test_lifecycle_after_large_stdout_preview_is_detected(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'stdout.log'
            p.write_bytes(b'noise\n'*35000+
                          b'session_start\tPASS\ncore_shutdown\tPASS\n'
                          b'core_destroyed\tPASS\nHEADLESS_COMPLETE\tPASS\n')
            events=bench.scan_runtime_events(p)
            self.assertIn('core_shutdown',events['lifecycle_reached'])
            self.assertIn('core_destroyed',events['lifecycle_reached'])

    def test_conflicting_generation_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)/'stdout.log'
            err=Path(td)/'stderr.log'
            out.write_bytes(b'EDEN_HOST_PROCESS_GENERATION switch2=0\n')
            err.write_bytes(b'EDEN_HOST_PROCESS_GENERATION switch2=1\n')
            with self.assertRaisesRegex(ValueError,'Contradictory'):
                bench.scan_runtime_events((out,err))

    def test_file_budget_not_silently_truncated(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'stdout.log'
            p.write_bytes(b'EDEN_HOST_PAD_STIMULUS stage=mock_read step=1 button=plus\n')
            with self.assertRaisesRegex(ValueError,'bounded evidence budget'):
                bench.scan_runtime_events(p,max_bytes=16)

if __name__=='__main__':
    unittest.main()
