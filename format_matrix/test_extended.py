"""Independent gates for additional non-NRO format fixtures."""
import hashlib
import json
from pathlib import Path
import struct
import unittest
from format_matrix import extended_formats as ext
from format_matrix import convert

def example_nro():
    blob=bytearray(0x3000)
    blob[0x10:0x14]=b'NRO0'
    blob[0x80:0x84]=b'MOD0'
    struct.pack_into('<I',blob,4,0x80)
    struct.pack_into('<I',blob,0x18,len(blob))
    struct.pack_into('<I',blob,0x38,0x1000)
    for i in range(3):
        struct.pack_into('<II',blob,0x20+i*8,i*0x1000,0x1000)
        blob[i*0x1000+0x100:i*0x1000+0x200]=bytes([i+1])*0x100
    return bytes(blob)

class ExtendedFormatGates(unittest.TestCase):
    def test_pinned_sources(self):
        self.assertEqual(len(ext.NUP_SOURCE[1]),40)
        self.assertEqual(len(ext.ZBIC_BLOBS),3)
        self.assertTrue(all(len(x)==40 for x in ext.ZBIC_BLOBS.values()))

    def test_nup_content_integrity_and_corruption(self):
        nso,_=convert.nro_to_nso(example_nro())
        npdm=b'META'+bytes(0x8c)+struct.pack('<Q',0x0100000000010000)+bytes(0x100)
        seen=[]
        def builder(pkgs):
            seen.extend(pkgs)
            toc=b'TOC\x01'+bytes(64)
            header=bytearray(0x80)
            header[:4]=b'NUP\x01'
            struct.pack_into('<HHQQ',header,4,0x80,1,0x80,len(toc))
            header[0x18:0x38]=hashlib.sha256(toc).digest()
            return bytes(header)+toc
        image=ext.package_nup(builder,nso,npdm)
        self.assertEqual(image[:4],b'NUP\x01')
        self.assertEqual(seen[0]['files'],{'exefs/main':nso,'exefs/main.npdm':npdm})
        def invalid(pkgs):
            data=bytearray(builder(pkgs));data[0x18]^=1;return bytes(data)
        with self.assertRaisesRegex(ValueError,'TOC/hash'):
            ext.package_nup(invalid,nso,npdm)

    def test_kip_segments_preserved_without_game_claim(self):
        nso,_=convert.nro_to_nso(example_nro())
        kip=ext.package_kip_research(nso)
        self.assertEqual(kip[:4],b'KIP1')
        expected=b''
        for i in range(3):
            off,virt,size,_=struct.unpack_from('<IIII',nso,0x10+i*16)
            a,b,c,_=struct.unpack_from('<IIII',kip,0x20+i*16)
            self.assertEqual((a,b,c),(virt,size,size))
            expected+=nso[off:off+size]
        self.assertEqual(expected,kip[0x100:])
        self.assertEqual(struct.unpack_from('<I',kip,0x54)[0],0x1000)

    def test_every_format_classified_without_renaming_as_support(self):
        matrix=json.loads((Path(__file__).with_name('capabilities.json')).read_text())['matrix']
        required={'NSP','XCI','NSZ','XCZ','ExeFS','NSO','NCA','NAX',
                  'KIP','NUP','NX','DNSP','DXCI','NCZ','LZ4','ZBIC','Zstd','BLZ'}
        self.assertTrue(required.issubset(matrix))
        for fmt in ('XCI','NSZ','XCZ','NCA','NAX','DNSP','DXCI','NCZ'):
            self.assertEqual(matrix[fmt]['from_nro'],'NOT_DERIVABLE',fmt)
            self.assertNotIn('output',matrix[fmt])
        self.assertEqual(matrix['BLZ']['from_nro'],'NOT_QUALIFIED')
        self.assertEqual(matrix['KIP']['status'],'INVALID_AS_NORMAL_GAME')

if __name__=='__main__':
    unittest.main()
