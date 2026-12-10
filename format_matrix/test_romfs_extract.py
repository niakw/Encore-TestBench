"""Actual bounded Switch flat RomFS tree decoding tests."""
import struct
import unittest
from format_matrix import romfs_extract

class FlatRomfsTests(unittest.TestCase):
    def fixture(self):
        data=bytearray(0x250)
        struct.pack_into('<10Q',data,0,0x50,0x80,4,0x90,0x18,0xa8,4,0xb0,0x28,0x200)
        struct.pack_into('<6I',data,0x90,0,0xffffffff,0xffffffff,0,0xffffffff,0)
        struct.pack_into('<IIQQII',data,0xb0,0,0xffffffff,0,5,0xffffffff,5)
        data[0xd0:0xd5]=b'hello'
        data[0x200:0x205]=b'hello'
        return data

    def test_exact_member_tree(self):
        self.assertEqual(romfs_extract.extract(self.fixture()),{'hello':b'hello'})

    def test_bad_extents_file_cycle_and_missing_root_rejected(self):
        bad=bytearray(self.fixture())
        struct.pack_into('<Q',bad,0x40,0xffffffff)
        with self.assertRaises(ValueError):romfs_extract.extract(bad)
        bad=bytearray(self.fixture())
        struct.pack_into('<I',bad,0x90+0xc,0xffffffff)
        with self.assertRaises(ValueError):romfs_extract.extract(bad)
        bad=bytearray(self.fixture())
        struct.pack_into('<I',bad,0xb0+4,0)
        with self.assertRaises(ValueError):romfs_extract.extract(bad)

if __name__=='__main__':
    unittest.main()
