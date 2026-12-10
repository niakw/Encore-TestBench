"""Independent AArch64 ELF bounds and conversion header safeguards."""
import struct
import unittest
from format_matrix import native_elf

def make_valid():
    b=bytearray(0x7000)
    b[:7]=b'\x7fELF\x02\x01\x01'
    struct.pack_into('<H',b,18,183)
    struct.pack_into('<Q',b,24,0x100)
    struct.pack_into('<Q',b,32,0x40)
    struct.pack_into('<Q',b,40,0x6000)
    struct.pack_into('<HHHH',b,54,56,3,64,1)
    for i in range(3):
        struct.pack_into('<IIQQQQQQ',b,0x40+i*56,1,5 if i==0 else 4,
                         0x1000*(i+1),0x1000*i,0,0x200,0x1000,0x1000)
    return bytes(b)

class ELFChecks(unittest.TestCase):
    def test_exact_three_segments(self):
        x=native_elf.segments(make_valid())
        self.assertEqual(len(x),3)
        self.assertEqual([p['vaddr'] for p in x],[0,4096,8192])
    def test_wrong_cpu_rejected(self):
        a=bytearray(make_valid());struct.pack_into('<H',a,18,62)
        with self.assertRaisesRegex(ValueError,'AArch64'):native_elf.segments(a)
    def test_overlapping_virtual_segments_rejected(self):
        a=bytearray(make_valid());struct.pack_into('<Q',a,0x40+56+16,0)
        with self.assertRaisesRegex(ValueError,'overlap'):native_elf.segments(a)
    def test_bad_program_header_rejected(self):
        a=bytearray(make_valid());struct.pack_into('<H',a,56,100)
        with self.assertRaisesRegex(ValueError,'program header'):native_elf.segments(a)
    def test_bad_output_nso_rejected(self):
        with self.assertRaises(ValueError):native_elf.validate_nso(b'NRO0'+bytes(0x300),make_valid())

if __name__=='__main__':unittest.main()
