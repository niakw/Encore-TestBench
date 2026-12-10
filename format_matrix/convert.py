#!/usr/bin/env python3
"""Bounded Eden Encore REAL publisher NRO -> structural NSO/ExeFS/NSP conversion.

Copies real authenticated executable sections and original ASET RomFS where present.
An NRO uses a different homebrew entry ABI (x0 config, x1=-1) than an NSO.
These artifacts test parsing/routing, NOT proven game boots; no keys or forwarders.
"""
from __future__ import annotations
import argparse
import ctypes
import hashlib
import io
import json
from pathlib import Path
import runpy
import shutil
import struct
import tempfile
import urllib.request
import zipfile

if __package__:
    from . import extended_formats as extra
    from . import romfs_extract
else:
    import extended_formats as extra
    import romfs_extract

ROOT = Path(__file__).resolve().parents[1]
CASE_IDS = ('ns1-enigma', 'ns2-izdoom', 'ns1-buttonbreak', 'ns2-buttonbreak')
MAX_SOURCE = 900_000_000
MAX_IMAGE = 512_000_000
TOOL_REV = '9a6aa57c70ea5f605216cf15b44dcaa05db205ea'
TOOL_BLOB = '9172a7bf12b9b248b005dc1cf94b1dbf186efc52'


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verified_download(game: dict) -> bytes:
    if game['id'] not in CASE_IDS or not game.get('sha256') or not game.get('size'):
        raise ValueError('Unapproved or unpinned game source')
    url = game['url']
    if not url.startswith(('https://github.com/', 'https://raw.githubusercontent.com/')):
        raise ValueError('Unsupported publisher source')
    if game['size'] > MAX_SOURCE:
        raise ValueError('Source exceeds matrix byte budget')
    req = urllib.request.Request(url, headers={'User-Agent':'EdenEncore-FormatBench/1.0'})
    with urllib.request.urlopen(req, timeout=90) as response:
        payload = response.read(game['size'] + 1)
    if len(payload) != game['size'] or digest(payload) != game['sha256']:
        raise ValueError('Publisher release size or SHA-256 mismatch: ' + game['id'])
    if game.get('archive') == 'zip':
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            entries = z.infolist()
            if len(entries) > 16000 or sum(x.file_size for x in entries) > 2_000_000_000:
                raise ValueError('Publisher ZIP exceeds bounded inventory')
            selected = [x for x in entries if x.filename.lower().endswith('.nro') and not x.is_dir()]
            if len(selected) != 1 or selected[0].file_size > MAX_IMAGE:
                raise ValueError('ZIP lacks unique bounded original NRO')
            nro = z.read(selected[0])
    else:
        nro = payload
    if not 0x80 <= len(nro) <= MAX_IMAGE or nro[0x10:0x14] != b'NRO0':
        raise ValueError('Authenticated publisher source is not an NRO image')
    return nro


def split_nro(nro: bytes) -> tuple[list[tuple[int,bytes]], dict[str, bytes], int]:
    """Encore NroHeader + MOD0 + ASET offsets, with bounded extent checks."""
    if len(nro) < 0x80 or nro[0x10:0x14] != b'NRO0':
        raise ValueError('NRO0 header missing')
    mod_offset, = struct.unpack_from('<I', nro, 0x4)
    file_size, = struct.unpack_from('<I', nro, 0x18)
    bss_size, = struct.unpack_from('<I', nro, 0x38)
    if not 0x80 <= file_size <= len(nro) or file_size > MAX_IMAGE or bss_size > MAX_IMAGE:
        raise ValueError('NRO code/BSS size malformed')
    if mod_offset > file_size - 0x1c:
        raise ValueError('NRO MOD0 location outside code image')
    if nro[mod_offset:mod_offset+4] != b'MOD0':
        raise ValueError('NRO missing original MOD0; cannot preserve module metadata')
    segments, previous_end = [], 0
    for i in range(3):
        offset, size = struct.unpack_from('<II', nro, 0x20+i*8)
        if (not size or offset < previous_end or offset > file_size or
                size > file_size - offset or offset % 0x1000):
            raise ValueError('NRO segment is out of bounds, overlapping or unaligned')
        segments.append((offset, nro[offset:offset+size]))
        previous_end = offset + size
    if segments[0][0] != 0:
        raise ValueError('NRO entry segment is not at offset zero')
    if mod_offset >= segments[0][0] + len(segments[0][1]):
        raise ValueError('NRO MOD0 not contained in text segment')
    assets = {}
    if file_size + 0x38 <= len(nro) and nro[file_size:file_size+4] == b'ASET':
        for name, at in (('icon', 0x8), ('nacp', 0x18), ('romfs', 0x28)):
            off, length = struct.unpack_from('<QQ', nro, file_size + at)
            if length:
                if (off < 0x38 or length > MAX_IMAGE or off > len(nro) - file_size or
                        length > len(nro) - file_size - off):
                    raise ValueError('ASET asset out of source bounds: ' + name)
                assets[name] = nro[file_size+off:file_size+off+length]
    return segments, assets, bss_size


def nro_to_nso(nro: bytes) -> tuple[bytes, dict[str, bytes]]:
    segments, assets, bss = split_nro(nro)
    output = bytearray(0x100)
    output[:4] = b'NSO0'
    output[0x40:0x60] = hashlib.sha256(nro).digest()  # research fingerprint, not original build ID
    for i,(location,body) in enumerate(segments):
        if len(output) + len(body) > MAX_IMAGE:
            raise ValueError('Converted NSO exceeds byte budget')
        struct.pack_into('<IIII', output, 0x10+i*16,
                         len(output), location, len(body), bss if i == 2 else 0)
        struct.pack_into('<I', output, 0x60+i*4, len(body))
        output[0xA0+i*0x20:0xC0+i*0x20] = hashlib.sha256(body).digest()
        output.extend(body)
    return bytes(output), assets


def validate_nso(nso: bytes, nro: bytes) -> None:
    original, _, bss = split_nro(nro)
    if nso[:4] != b'NSO0':
        raise ValueError('NSO format conversion failed')
    if struct.unpack_from('<I',nso,0x3c)[0] != bss:
        raise ValueError('Converted BSS mismatch')
    for i,(location,segment) in enumerate(original):
        offset,virt,size = struct.unpack_from('<III',nso,0x10+i*16)
        if virt != location or size != len(segment) or nso[offset:offset+size] != segment:
            raise ValueError('NSO segment altered original game code')


def synthetic_npdm(guest_generation: str, game_index: int, generator: bytes) -> bytes:
    """Unsigned research NPDM from pinned engine fixture, never publisher metadata."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)/'source.py'
        p.write_bytes(generator)
        build = runpy.run_path(str(p))['synthetic_npdm']
        meta = bytearray(build())
    title_id = 0x0100000000010000 + game_index * 0x10000
    struct.pack_into('<Q', meta, 0x90, title_id)
    if guest_generation == 'NS1':
        # The real maintained NPDM parser checks a legacy 0x200-byte
        # signature/key prefix: body = acid_offset (0x140) + 0x200.
        # Switch 2 instead uses the 0x300 prefix. Both offsets are
        # relative to the same declared ACID container, not the file start.
        meta[0x340:0x440] = meta[0x440:0x540]
        meta[0x440:0x540] = bytes(0x100)
        # FAC now lives at 0x380: relative to ACID container 0x140.
        struct.pack_into('<I', meta, 0x360, 0x240)
        acid = 0x340
    elif guest_generation == 'NS2':
        acid = 0x440
    else:
        raise ValueError('Unknown generation')
    struct.pack_into('<QQ',meta,acid+0x10,title_id,title_id)
    return bytes(meta)


def pack_pfs0(members: dict[str,bytes]) -> bytes:
    if not 2 <= len(members) <= 8:
        raise ValueError('Unbounded PFS0 member count')
    table,names,data = bytearray(),bytearray(),bytearray()
    for key in sorted(members):
        content = members[key]
        if not key.isascii() or not key or '/' in key or '\\' in key or '\x00' in key:
            raise ValueError('Bad PFS0 filename')
        if len(data) + len(content) > MAX_IMAGE:
            raise ValueError('PFS0 image exceeds byte budget')
        table += struct.pack('<QQII',len(data),len(content),len(names),0)
        names += key.encode()+b'\x00'
        data += content
    return struct.pack('<4sIII',b'PFS0',len(members),len(names),0)+table+names+data


def fetch_npdm_builder() -> bytes:
    url = ('https://raw.githubusercontent.com/niakw/ProsperoEden-Encore/' + TOOL_REV +
           '/tools/ns2/build_public_exefs_fixture.py')
    with urllib.request.urlopen(url, timeout=30) as resp:
        src = resp.read(16_384)
    got = hashlib.sha1(b'blob '+str(len(src)).encode()+b'\x00'+src).hexdigest()
    if got != TOOL_BLOB:
        raise ValueError('Engine research NPDM source is not pinned')
    return src


def compress_lz4(nso: bytes) -> bytes:
    lib = ctypes.CDLL('liblz4.so.1')
    lib.LZ4_compressBound.argtypes = [ctypes.c_int]
    lib.LZ4_compressBound.restype = ctypes.c_int
    lib.LZ4_compress_default.argtypes = [ctypes.c_void_p,ctypes.c_void_p,ctypes.c_int,ctypes.c_int]
    lib.LZ4_compress_default.restype = ctypes.c_int
    out = bytearray(nso[:0x100])
    struct.pack_into('<I',out,0xC,7)
    for i in range(3):
        off,_,size = struct.unpack_from('<III',nso,0x10+i*16)
        source = nso[off:off+size]
        capacity = lib.LZ4_compressBound(len(source))
        dest = ctypes.create_string_buffer(capacity)
        result = lib.LZ4_compress_default(source,dest,len(source),capacity)
        if result <= 0:
            raise ValueError('LZ4 compressor failed')
        struct.pack_into('<I',out,0x10+i*16,len(out))
        struct.pack_into('<I',out,0x60+i*4,result)
        out.extend(dest.raw[:result])
    return bytes(out)



NX_REV = '5945353a297884108240dd496ad00462961942a4'
NX_BLOB = '233281ea756c6fac67bcb22be1bd305a666ef28f'


class NxZstd:
    """Optional independent compression; original pinned writer is unchanged."""
    @staticmethod
    def compress(blob: bytes) -> bytes:
        lib = ctypes.CDLL('libzstd.so.1')
        lib.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
        lib.ZSTD_compressBound.restype = ctypes.c_size_t
        lib.ZSTD_compress.argtypes = [ctypes.c_void_p,ctypes.c_size_t,
                                      ctypes.c_void_p,ctypes.c_size_t,ctypes.c_int]
        lib.ZSTD_compress.restype = ctypes.c_size_t
        lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
        lib.ZSTD_isError.restype = ctypes.c_uint
        capacity = lib.ZSTD_compressBound(len(blob))
        dest = ctypes.create_string_buffer(capacity)
        stored = lib.ZSTD_compress(dest,capacity,blob,len(blob),3)
        if lib.ZSTD_isError(stored) or stored == 0:
            raise ValueError('NX zstd codec rejected a block')
        return dest.raw[:stored]


def pinned_nx_writer():
    url = ('https://raw.githubusercontent.com/fab918/nxformat/' + NX_REV +
           '/tests/conformance/build_fixtures.py')
    with urllib.request.urlopen(url,timeout=40) as response:
        source=response.read(128 * 1024 + 1)
    if len(source)>128 * 1024:
        raise ValueError('NX writer exceeds pinned source budget')
    blob=hashlib.sha1(b'blob '+str(len(source)).encode()+b'\x00'+source).hexdigest()
    if blob!=NX_BLOB:
        raise ValueError('NX format writer source changed')
    source_text=source.decode('utf-8')
    dependency='from compression import zstd\n'
    if source_text.count(dependency)!=1:
        raise ValueError('NX writer import contract changed')
    with tempfile.TemporaryDirectory() as td:
        filename=Path(td)/'nx_writer.py'
        filename.write_text(source_text.replace(dependency,''),encoding='utf-8')
        return runpy.run_path(str(filename),init_globals={'zstd':NxZstd})['assemble']


def package_nx(assemble,nso:bytes,npdm:bytes,generation:str,game_name:str,
               *,compress=False,romfs:dict[str,bytes]|None=None)->bytes:
    """Snapshot from full authentic program segments and any extracted NRO RomFS."""
    title_id,=struct.unpack_from('<Q',npdm,0x90)
    directories=[[('exefs',1,1)], [('main',2,0),('main.npdm',2,1)]]
    file_bytes=[nso,npdm]
    if romfs:
        directories[0].append(('romfs',1,2))
        directories.append([])
        for name,payload in sorted(romfs.items()):
            names=name.split('/')
            current=2
            for part in names[:-1]:
                existing=next((target for entry,kind,target in directories[current]
                               if entry==part and kind==1),None)
                if existing is None:
                    existing=len(directories)
                    directories[current].append((part,1,existing))
                    directories.append([])
                current=existing
            directories[current].append((names[-1],2,len(file_bytes)))
            file_bytes.append(payload)
    directories=[sorted(entries,key=lambda item:item[0].encode('utf-8')) for entries in directories]
    archive=assemble(app_id=title_id,platform=1 if generation=='NS1' else 2,
                     program_ids=[title_id],title=game_name,publisher=None,
                     directories=directories,file_bytes=file_bytes,
                     snapshots=[{'program':0,'type':0,'version':1,'root':0}],
                     compress=compress)
    if len(archive)>MAX_IMAGE or archive[:4]!=b'NXAR' or archive[4096:4100]!=b'NXAR':
        raise ValueError('NX archive lacks two valid header signatures or exceeds bound')
    return archive

def convert_game(game: dict, builder: bytes, assemble, nup_builder, zbic_lib, target: Path, index: int) -> dict:
    nro = verified_download(game)
    nso, assets = nro_to_nso(nro)
    validate_nso(nso,nro)
    npdm = synthetic_npdm(game['generation'], index, builder)
    romfs_members=romfs_extract.extract(assets['romfs']) if 'romfs' in assets else {}
    files = {'main':nso,'main.npdm':npdm}
    if 'romfs' in assets:
        files['game.romfs'] = assets['romfs']
    if 'nacp' in assets:
        files['control.nacp'] = assets['nacp']
    pfs = pack_pfs0(files)
    lz4 = compress_lz4(nso)
    lz4nsp = pack_pfs0({**files,'main':lz4})
    zbic=extra.package_zbic_nso(nso,zbic_lib)
    zbicnsp=pack_pfs0({**files,'main':zbic})
    nup=extra.package_nup(nup_builder,nso,npdm,romfs_members)
    target.mkdir(parents=True,exist_ok=False)
    paths = {
        'main.nso':nso, 'main.lz4.nso':lz4,
        'main.nsp':pfs, 'main.lz4.nsp':lz4nsp,
        'main.nup':nup,
        'main.zbic.nso':zbic,
        'main.zbic.nsp':zbicnsp,
        'exefs/main':nso,
        'exefs/main.npdm':npdm,
        'main.nx':package_nx(assemble,nso,npdm,game['generation'],game['name'],romfs=romfs_members),
        'main.zstd.nx':package_nx(assemble,nso,npdm,game['generation'],game['name'],
                                  compress=True,romfs=romfs_members),
    }
    for filename,payload in romfs_members.items():
        paths['romfs/'+filename]=payload
    if game['id']=='ns1-buttonbreak':
        paths['research.kip']=extra.package_kip_research(nso)
    for name,payload in paths.items():
        output=target/name
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_bytes(payload)
    meta = {
        'id':game['id'],'generation':game['generation'],
        'publisher_nro_sha256':digest(nro),'publisher_asset_sha256':game['sha256'],
        'source_segments_equal':True,'aset_assets':{k:digest(v) for k,v in assets.items()},
        'nup_exefs_only':not bool(romfs_members),'original_romfs_reconstructed_for_nup_nx':bool(romfs_members),
        'romfs_member_count':len(romfs_members),
        'romfs_members_sha256':{k:digest(v) for k,v in romfs_members.items()},
        'kip_game_boot_supported':False,'nca_based_formats_tested_from_nro':False,
        'status':'STRUCTURAL_CONVERSION_ONLY',
        'homebrew_abi':'NRO homebrew entry x0=ConfigEntry*, x1=-1; NSO main entry ABI is different',
        'native_guest_boot':'NOT_TESTED','playability':'NOT_TESTED','PS5':'NOT_TESTED',
        'outputs':{k:{'bytes':len(v),'sha256':digest(v)} for k,v in paths.items()}
    }
    (target/'conversion.json').write_text(json.dumps(meta,sort_keys=True,indent=2)+'\n')
    return meta


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=ROOT)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--family',choices=('all','ns1','ns2','crossgen'),default='all')
    args=p.parse_args(argv)
    if args.out.exists():
        p.error('Output directory must not already exist')
    source=json.loads((args.root/'games.json').read_text())
    by_id={x['id']:x for x in source}
    families={'ns1':['ns1-enigma'],'ns2':['ns2-izdoom'],
              'crossgen':['ns1-buttonbreak','ns2-buttonbreak']}
    ids=[g for family,values in families.items() if args.family in ('all',family) for g in values]
    builder=fetch_npdm_builder()
    nx_writer=pinned_nx_writer()
    nup_builder=extra.nup_builder()
    zbic_lib,zbic_work=extra.zbic_codec()
    args.out.mkdir(parents=True)
    results=[]
    failures=[]
    for i,id_ in enumerate(CASE_IDS):
        if id_ not in ids: continue
        target=args.out/id_
        try:
            result=convert_game(by_id[id_],builder,nx_writer,nup_builder,zbic_lib,target,i)
            results.append(result)
            print(json.dumps({'converted':id_,'outputs':list(result['outputs'])}),flush=True)
        except (ValueError, KeyError, OSError, zipfile.BadZipFile) as error:
            # A broken upstream release or unsupported image must not
            # suppress the other three independently authenticated games.
            if target.exists():
                shutil.rmtree(target)
            failure={'game':id_,'status':'BLOCKED_NOT_CONVERTED',
                     'reason':str(error)[:450]}
            failures.append(failure)
            print(json.dumps(failure),flush=True)
    zbic_work.cleanup()
    summary={'converted':len(results),'blocked':len(failures),
             'format_capabilities':json.loads((ROOT/'format_matrix/capabilities.json').read_text())['matrix'],
             'runtime_boot_proven':0,'PS5_boot_proven':0,
             'families':args.family,'outcomes':results,'failures':failures}
    (args.out/'matrix-report.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps({'converted':len(results),'blocked':len(failures),
                      'structural_only':True,'out':str(args.out)}))
    return 0 if len(results)==len(ids) else 1


if __name__=='__main__':
    raise SystemExit(main())
