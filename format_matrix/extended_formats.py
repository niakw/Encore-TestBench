#!/usr/bin/env python3
"""Real-source NSO -> NUP/KIP/ZBIC structural research packaging, not a game port.
Only trusted pinned upstream fixture/codec sources. No fabricated NCA, HFS0, NCZ or aliases.
The original NRO homebrew entry ABI is NOT converted by these containers.
"""
from __future__ import annotations
import ctypes
from hashlib import sha1,sha256
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile
import urllib.request

ENGINE_SHA='9a6aa57c70ea5f605216cf15b44dcaa05db205ea'
VENDOR_SHA='b6d122fb8537adbda21ef2cdbf8e1c8b5707fa87'
NUP_SOURCE=('tools/nup-v1-content-fixture.py','f6fe1ea6064c0de6ff577f2a78a432e022e95731')
ZBIC_BLOBS={
 'zstd.c':'72ea32f002daaf267429604d9d2d137a93668666',
 'zstd.h':'75d55829e7adc0d8d38819fe6641cd8d87096cf2',
 'zstd_errors.h':'f29c87e14bd693bfd01fbf5a3eabf95042743735',
}
MAX_SOURCE=3*1024*1024
MAX_IMAGE=512*1024*1024

def verified_source(url: str, expected_blob: str, max_bytes: int=MAX_SOURCE)->bytes:
    prefixes=(f'https://raw.githubusercontent.com/niakw/ProsperoEden-Encore/{ENGINE_SHA}/',
              f'https://raw.githubusercontent.com/niakw/Prospero.Eden-Encore-vendor/{VENDOR_SHA}/')
    if not url.startswith(prefixes):
        raise ValueError('Unpinned executable or codec source')
    with urllib.request.urlopen(url,timeout=45) as response:
        body=response.read(max_bytes+1)
    if len(body)>max_bytes or sha1(b'blob '+str(len(body)).encode()+b'\0'+body).hexdigest()!=expected_blob:
        raise ValueError('Pinned upstream source mismatch: '+url.rsplit('/',1)[-1])
    return body

def nup_builder():
    path,blob=NUP_SOURCE
    url=f'https://raw.githubusercontent.com/niakw/ProsperoEden-Encore/{ENGINE_SHA}/{path}'
    source=verified_source(url,blob,65536)
    with tempfile.TemporaryDirectory(prefix='encore-nup-src-') as name:
        filename=Path(name)/'nup_builder.py'
        filename.write_bytes(source)
        return runpy.run_path(str(filename))['build']

def package_nup(build, main:bytes,npdm:bytes, romfs:dict[str,bytes]|None=None)->bytes:
    if not main.startswith(b'NSO0') or not npdm.startswith(b'META') or len(npdm)<0x98:
        raise ValueError('NUP requires real NSO0 and research NPDM')
    title_id,=struct.unpack_from('<Q',npdm,0x90)
    files={'exefs/main':main,'exefs/main.npdm':npdm}
    for path,member in sorted((romfs or {}).items()):
        if not path or path.startswith('/') or any(p in ('','.', '..') for p in path.split('/')):
            raise ValueError('Unsafe actual RomFS member in NUP')
        files['romfs/'+path]=member
    image=build([{'title_id':title_id,'version':1,'kind':0,'files':files}])
    if not 0x80<=len(image)<=MAX_IMAGE or image[:4]!=b'NUP\x01':
        raise ValueError('NUP v1 header invalid')
    size,version,toc_offset,toc_size=struct.unpack_from('<HHQQ',image,4)
    if (size!=0x80 or version!=1 or toc_offset!=0x80 or toc_size<0x40
        or toc_size>len(image)-toc_offset
        or sha256(image[toc_offset:toc_offset+toc_size]).digest()!=image[0x18:0x38]):
        raise ValueError('NUP v1 TOC/hash mismatch')
    return image

def package_kip_research(nso:bytes)->bytes:
    """KIP parser fixture, NOT a valid game or firmware sysmodule."""
    if len(nso)<0x100 or nso[:4]!=b'NSO0' or struct.unpack_from('<I',nso,0x0c)[0]:
        raise ValueError('KIP fixture requires plain NSO0')
    h=bytearray(0x100)
    struct.pack_into('<4s12sQIBBBB',h,0,b'KIP1',b'EncoreProbe\0',0,0,0x2c,0,0,0x18)
    body=bytearray()
    last=0
    for i in range(3):
        off,virt,size,attr=struct.unpack_from('<IIII',nso,0x10+i*16)
        stored,=struct.unpack_from('<I',nso,0x60+i*4)
        if (size==0 or off<0x100 or stored!=size or off>len(nso)
                or size>len(nso)-off or virt%0x1000 or virt<last):
            raise ValueError('Unsafe NSO segment for KIP research representation')
        struct.pack_into('<IIII',h,0x20+i*16,virt,size,size,0x100000 if i==1 else 0)
        body+=nso[off:off+size]
        last=(virt+size+0xfff)&~0xfff
    bss_size,=struct.unpack_from('<I',nso,0x3c)
    if bss_size>MAX_IMAGE-last:
        raise ValueError('KIP BSS too large')
    struct.pack_into('<IIII',h,0x50,last,bss_size,0,0)
    struct.pack_into('<32I',h,0x80,*([0xffffffff]*32))
    if len(h)+len(body)>MAX_IMAGE:
        raise ValueError('KIP too large')
    return bytes(h+body)

def zbic_codec():
    """Compile the exact upstream ZBIC source once for this conversion batch."""
    work=tempfile.TemporaryDirectory(prefix='encore-zbic-')
    try:
        root=Path(work.name)
        for filename,expected in ZBIC_BLOBS.items():
            url=(f'https://raw.githubusercontent.com/niakw/Prospero.Eden-Encore-vendor/'
                 f'{VENDOR_SHA}/sources/zbic/src/{filename}')
            (root/filename).write_bytes(verified_source(url,expected))
        so=root/'libzbic.so'
        proc=subprocess.run(['cc','-O1','-fPIC','-shared','-DZSTD_ZBIC_SUPPORT=1',
                             str(root/'zstd.c'),'-o',str(so)],capture_output=True,timeout=180)
        if proc.returncode:
            raise ValueError('Pinned ZBIC compile failed: '+proc.stderr.decode('utf-8','replace')[-350:])
        lib=ctypes.CDLL(str(so))
        lib.ZSTD_compressBound.argtypes=[ctypes.c_size_t]
        lib.ZSTD_compressBound.restype=ctypes.c_size_t
        lib.ZSTD_compress.argtypes=[ctypes.c_void_p,ctypes.c_size_t,
                                    ctypes.c_void_p,ctypes.c_size_t,ctypes.c_int]
        lib.ZSTD_compress.restype=ctypes.c_size_t
        lib.ZSTD_isError.argtypes=[ctypes.c_size_t]
        lib.ZSTD_isError.restype=ctypes.c_uint
        return lib,work
    except Exception:
        work.cleanup()
        raise

def package_zbic_nso(nso:bytes,lib)->bytes:
    if len(nso)<0x100 or nso[:4]!=b'NSO0' or struct.unpack_from('<I',nso,0x0c)[0]:
        raise ValueError('ZBIC repackage expects plain NSO0')
    out=bytearray(nso[:0x100])
    struct.pack_into('<I',out,0x0c,0x87)
    for i in range(3):
        off,virt,size,attr=struct.unpack_from('<IIII',nso,0x10+i*16)
        stored,=struct.unpack_from('<I',nso,0x60+i*4)
        if not size or stored!=size or off<0x100 or off+size>len(nso):
            raise ValueError('Malformed NSO segment for ZBIC')
        src=nso[off:off+size]
        capacity=lib.ZSTD_compressBound(len(src))
        if capacity>MAX_IMAGE:
            raise ValueError('ZBIC bound too large')
        dest=ctypes.create_string_buffer(capacity)
        result=lib.ZSTD_compress(dest,capacity,src,len(src),3)
        if lib.ZSTD_isError(result) or not 0<result<=capacity:
            raise ValueError('Pinned ZBIC compressor failed')
        encoded=dest.raw[:result]
        if encoded[:4]!=b'ZBIC' or len(out)+len(encoded)>MAX_IMAGE:
            raise ValueError('ZBIC frame missing or out of bounds')
        struct.pack_into('<I',out,0x10+i*16,len(out))
        struct.pack_into('<I',out,0x60+i*4,len(encoded))
        out.extend(encoded)
    return bytes(out)
