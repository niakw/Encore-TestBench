"""Fast structural gates for real-game format conversions; no game boot claims."""
import ctypes
import json
from pathlib import Path
import struct
import unittest
from format_matrix import convert


def example_nro(with_assets=True):
    blob=bytearray(0x3000)
    blob[0x10:0x14]=b'NRO0'
    blob[0x80:0x84]=b'MOD0'
    struct.pack_into('<III',blob,4,0x80,0,0)
    struct.pack_into('<I',blob,0x18,len(blob))
    struct.pack_into('<I',blob,0x38,0x1000)
    for i in range(3):
        struct.pack_into('<II',blob,0x20+i*8,i*0x1000,0x1000)
        blob[i*0x1000+0x100:i*0x1000+0x200]=bytes([i+1])*0x100
    if with_assets:
        asset=bytearray(0x38)
        asset[:4]=b'ASET'
        struct.pack_into('<QQ',asset,0x28,len(asset),8)
        return bytes(blob+asset+b'gameDATA')
    return bytes(blob)


class FormatConversionGates(unittest.TestCase):
    def test_exact_publisher_game_set(self):
        games=json.loads((Path(__file__).resolve().parents[1]/'games.json').read_text())
        selected={g['id']:g for g in games if g['id'] in convert.CASE_IDS}
        self.assertEqual(len(selected),4)
        self.assertEqual({selected[i]['generation'] for i in convert.CASE_IDS},
                         {'NS1','NS2'})
        for game in selected.values():
            self.assertEqual(len(game['sha256']),64)
            self.assertGreater(game['size'],0)

    def test_nro_to_nso_preserves_real_segments_and_original_romfs(self):
        nro=example_nro()
        nso,assets=convert.nro_to_nso(nro)
        convert.validate_nso(nso,nro)
        self.assertEqual(assets['romfs'],b'gameDATA')
        self.assertEqual(nso[:4],b'NSO0')
        self.assertEqual(nso[0x40:0x60],__import__('hashlib').sha256(nro).digest())
        self.assertEqual(struct.unpack_from('<I',nso,0x3c)[0],0x1000)
        # The guest source entry is copied byte-for-byte; this is NOT proof
        # that NSO startup uses NRO's homebrew configuration ABI.
        self.assertEqual(nso[0x100:0x104],nro[:4])

    def test_real_lz4_blocks_roundtrip_without_rewriting_code(self):
        nro=example_nro(False)
        plain,_=convert.nro_to_nso(nro)
        compressed=convert.compress_lz4(plain)
        self.assertEqual(struct.unpack_from('<I',compressed,0xC)[0],7)
        lib=ctypes.CDLL('liblz4.so.1')
        lib.LZ4_decompress_safe.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_int,ctypes.c_int]
        lib.LZ4_decompress_safe.restype=ctypes.c_int
        for i in range(3):
            offset,_,size=struct.unpack_from('<III',plain,0x10+i*16)
            packed_offset,_,packed_size=struct.unpack_from('<III',compressed,0x10+i*16)
            stored,=struct.unpack_from('<I',compressed,0x60+i*4)
            self.assertEqual(packed_size,size)
            expected=plain[offset:offset+size]
            output=ctypes.create_string_buffer(size)
            read=lib.LZ4_decompress_safe(compressed[packed_offset:packed_offset+stored],
                                         output,stored,size)
            self.assertEqual(read,size)
            self.assertEqual(output.raw[:size],expected)

    def test_extracted_pfs0_members_are_not_forwarder_nro(self):
        nro=example_nro()
        nso,_=convert.nro_to_nso(nro)
        source={'main':nso,'main.npdm':b'META'+bytes(0x200)}
        package=convert.pack_pfs0(source)
        magic,count,names_size,_=struct.unpack_from('<4sIII',package)
        self.assertEqual((magic,count),(b'PFS0',2))
        data_at=0x10+count*24+names_size
        names=package[0x10+count*24:data_at]
        recovered={}
        for i in range(count):
            off,size,name_offset,_=struct.unpack_from('<QQII',package,0x10+i*24)
            end=names.index(b'\x00',name_offset)
            recovered[names[name_offset:end].decode()]=package[data_at+off:data_at+off+size]
        self.assertEqual(recovered,dict(sorted(source.items())))
        self.assertNotEqual(recovered['main'][:4],b'NRO0')

    def test_corrupt_guest_and_relabelled_inputs_fail(self):
        original=bytearray(example_nro(False))
        cases=[]
        cases.append(bytes(original[:100]))
        a=bytearray(original);a[0x10:0x14]=b'NSO0';cases.append(bytes(a))
        a=bytearray(original);struct.pack_into('<II',a,0x28,0,0x1000);cases.append(bytes(a))
        a=bytearray(original);struct.pack_into('<I',a,0x4,0x2fff);cases.append(bytes(a))
        for bad in cases:
            with self.subTest(length=len(bad),hash=convert.digest(bad)[:8]):
                with self.assertRaises(ValueError):
                    convert.nro_to_nso(bad)
        with self.assertRaises(ValueError):
            convert.pack_pfs0({'main':b'NRO0','evil/x':b'bad'})

    def test_metadata_declares_exact_generation(self):
        source=b'''def synthetic_npdm():\n    a=bytearray(0x600)\n    a[:4]=b"META"\n    a[0x440:0x444]=b"ACID"\n    a[0x480]=1\n    return bytes(a)\n'''
        ns1=convert.synthetic_npdm('NS1',0,source)
        ns2=convert.synthetic_npdm('NS2',1,source)
        self.assertEqual(ns1[0x340:0x344],b'ACID')
        self.assertEqual(struct.unpack_from('<I',ns1,0x360)[0],0x240)
        self.assertNotEqual(ns1[0x140:0x144],b'ACID')
        self.assertNotEqual(ns1[0x440:0x444],b'ACID')
        self.assertEqual(ns2[0x440:0x444],b'ACID')
        self.assertNotEqual(struct.unpack_from('<Q',ns1,0x90)[0],
                            struct.unpack_from('<Q',ns2,0x90)[0])


if __name__=='__main__':
    unittest.main()
