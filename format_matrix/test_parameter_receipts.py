"""Receipts must survive large Vulkan logs without equating mock input to gameplay."""
import tempfile
from pathlib import Path
import unittest
from format_matrix import parameter_bench as bench

class HostEventCapture(unittest.TestCase):
    def test_late_pad_edges_beyond_short_preview_and_verified_frame(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'stdout.log'
            with p.open('wb') as out:
                out.write(b'EDEN_HOST_PROCESS_GENERATION switch2=0\n')
                out.write((b'ordinary renderer output\n')*50000)
                out.write(b'EDEN_HOST_FRAME stage=renderer_raw_pixels mapped=1 valid=1 varied=1\n')
                out.write(b'EDEN_HOST_FRAME stage=capture_callback varied=1\n')
                out.write(b'EDEN_HOST_FRAME stage=swapchain_present_return\n')
                for i,key in enumerate(('plus','a','a'),1):
                    out.write(f'EDEN_HOST_PAD_STIMULUS stage=mock_read step={i} button={key}\n'.encode())
            self.assertGreater(p.stat().st_size,131072)
            x=bench.scan_runtime_events(p)
            self.assertEqual(x['process_generation'],'NS1')
            self.assertEqual(x['pad_steps'],[(1,'plus'),(2,'a'),(3,'a')])
            self.assertTrue(x['raw_pixels_varied'])
            self.assertTrue(x['capture_varied'])
            self.assertEqual(x['present_returns'],1)

    def test_conflicting_generation_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'stdout.log'
            p.write_bytes(b'EDEN_HOST_PROCESS_GENERATION switch2=0\nEDEN_HOST_PROCESS_GENERATION switch2=1\n')
            with self.assertRaisesRegex(ValueError,'Contradictory'):
                bench.scan_runtime_events(p)

    def test_file_budget_not_silently_truncated(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'stdout.log'
            p.write_bytes(b'EDEN_HOST_PAD_STIMULUS stage=mock_read step=1 button=plus\n')
            with self.assertRaisesRegex(ValueError,'bounded evidence budget'):
                bench.scan_runtime_events(p,max_bytes=16)

if __name__=='__main__':
    unittest.main()
