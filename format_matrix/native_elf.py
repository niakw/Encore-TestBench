#!/usr/bin/env python3
"""Publisher ELF -> real NSO via pinned switchbrew/elf2nso; no NRO repackaging.
Original AArch64 segments are independently checked after official LZ4 encoding.
Native NSO startup ABI is NOT assumed functional by structural proof.
"""
import argparse
import ctypes
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import convert
import parameter_bench

PUBLISHERS={
 'ns1-buttonbreak':{'file':'ButtonBreakSwitch.elf','size':3105896,
 'blob':'65e0fcecd95105f94b337965f1385f52ef7da5d1','generation':'NS1'},
 'ns2-buttonbreak':{'file':'ButtonBreakSwitch2.elf','size':5608064,
 'blob':'ab4b6ff10011ee3dcae3ebaee554e95486f11a94','generation':'NS2'},
}
SWITCH_TOOLS_SHA='22756068dd0ed6ff9734c59cb4f99ebd3f62555b'
MAX=8*1024*1024

def segments(elf):
    if len(elf)<64 or len(elf)>MAX or elf[:7]!=b'\x7fELF\x02\x01\x01' or struct.unpack_from('<H',elf,18)[0]!=183:
        raise ValueError('Not a bounded AArch64 little-endian ELF')
    phoff,=struct.unpack_from('<Q',elf,32)
    shoff,=struct.unpack_from('<Q',elf,40)
    phentsize,phnum,shentsize,shnum=struct.unpack_from('<HHHH',elf,54)
    if phentsize!=56 or not 1<=phnum<=32 or phoff>len(elf) or phnum*phentsize>len(elf)-phoff:
        raise ValueError('ELF program header bounds incorrect')
    if shentsize!=64 or not 1<=shnum<=4096 or shoff>len(elf) or shnum*shentsize>len(elf)-shoff:
        raise ValueError('ELF section header bounds incorrect')
    loads=[]
    for i in range(phnum):
        kind,flags,off,vaddr,paddr,filesz,memsz,align=struct.unpack_from('<IIQQQQQQ',elf,phoff+56*i)
        if kind!=1:continue
        if not filesz or off>len(elf) or filesz>len(elf)-off or vaddr>0xffffffff or memsz<filesz or memsz>0xffffffff:
            raise ValueError('ELF loadable segment is outside bounded NSO layout')
        if loads and vaddr<loads[-1]['vaddr']+loads[-1]['memsz']:
            raise ValueError('ELF loadable segments overlap')
        loads.append({'offset':off,'vaddr':vaddr,'filesz':filesz,'memsz':memsz})
    if len(loads)!=3 or loads[0]['vaddr']!=0:
        raise ValueError('elf2nso requires exactly three PT_LOAD with initial address zero')
    entry,=struct.unpack_from('<Q',elf,24)
    if entry>=loads[0]['filesz']:
        raise ValueError('ELF entry outside first code segment')
    return loads

def validate_nso(nso,elf):
    loads=segments(elf)
    if len(nso)>MAX or len(nso)<0x100 or nso[:4]!=b'NSO0' or struct.unpack_from('<I',nso,12)[0]!=0x3f:
        raise ValueError('Official elf2nso output lacks compressed/hashed NSO header')
    lib=ctypes.CDLL('liblz4.so.1')
    lib.LZ4_decompress_safe.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_int,ctypes.c_int]
    lib.LZ4_decompress_safe.restype=ctypes.c_int
    next_at=0x100
    for i,p in enumerate(loads):
        off,vaddr,length,attr=struct.unpack_from('<IIII',nso,0x10+i*16)
        stored,=struct.unpack_from('<I',nso,0x60+i*4)
        expected_attr=p['memsz']-p['filesz'] if i==2 else 1
        if (off!=next_at or vaddr!=p['vaddr'] or length!=p['filesz'] or attr!=expected_attr
            or not stored or off>len(nso) or stored>len(nso)-off):
            raise ValueError('Output NSO segment metadata differs from publisher ELF')
        original=elf[p['offset']:p['offset']+p['filesz']]
        dest=ctypes.create_string_buffer(length)
        if lib.LZ4_decompress_safe(nso[off:off+stored],dest,stored,length)!=length or dest.raw[:length]!=original:
            raise ValueError('Official NSO decompressed segment differs from original ELF')
        if nso[0xA0+i*32:0xC0+i*32]!=hashlib.sha256(original).digest():
            raise ValueError('Official NSO segment SHA-256 failed')
        next_at=off+stored
    if next_at!=len(nso):raise ValueError('Trailing bytes after verified NSO segments')
    return loads

def build(args):
    tool=Path(args.elf2nso).resolve()
    if not tool.is_file() or tool.is_symlink():raise ValueError('elf2nso executable missing')
    roots={'ns1-buttonbreak':Path(args.src_ns1),'ns2-buttonbreak':Path(args.src_ns2)}
    output=Path(args.out)
    if output.exists():raise ValueError('Refuse to overwrite original artifacts')
    builder=convert.fetch_npdm_builder()
    cases=[]
    for index,(ident,config) in enumerate(PUBLISHERS.items()):
        source=roots[ident]/config['file']
        if source.is_symlink() or source.stat().st_size!=config['size']:raise ValueError('ELF source size/path mismatch')
        elf=source.read_bytes()
        blob=hashlib.sha1(b'blob '+str(len(elf)).encode()+b'\0'+elf).hexdigest()
        if blob!=config['blob']:raise ValueError('Publisher ELF original Git SHA-1 mismatch')
        loads=segments(elf)
        folder=output/ident
        folder.mkdir(parents=True,exist_ok=False)
        nso=folder/'native.elf.nso'
        subprocess.run([str(tool),str(source.resolve()),str(nso.resolve())],check=True,timeout=60)
        converted=nso.read_bytes()
        validate_nso(converted,elf)
        npdm=convert.synthetic_npdm(config['generation'],index+2,builder)
        package=convert.pack_pfs0({'main':converted,'main.npdm':npdm})
        (folder/'native.elf.nsp').write_bytes(package)
        exefs=folder/'exefs'
        exefs.mkdir()
        (exefs/'main').write_bytes(converted)
        (exefs/'main.npdm').write_bytes(npdm)
        record={'id':ident,'generation':config['generation'],'status':'STRUCTURAL_CONVERSION_ONLY',
                'official_elf2nso_revision':SWITCH_TOOLS_SHA,'original_elf_git_blob':blob,
                'original_elf_sha256':hashlib.sha256(elf).hexdigest(),'pt_loads':loads,
                'original_code_verified_after_lz4':True,
                'guest_boot':'UNVERIFIED','PS5':'NOT_TESTED',
                'warning':'Publisher ELF may use homebrew CRT0/ABI; converted NSP is not proof of boot.',
                'outputs':{
                  'native.elf.nso':{'bytes':len(converted),'sha256':hashlib.sha256(converted).hexdigest()},
                  'native.elf.nsp':{'bytes':len(package),'sha256':hashlib.sha256(package).hexdigest()}}}
        (folder/'conversion.json').write_text(json.dumps(record,indent=2)+'\n')
        cases.append(record)
        print(json.dumps({'converted':ident,'pt_loads':len(loads),
                          'official_nso_bytes':len(converted),'nsp_bytes':len(package)}),flush=True)
    (output/'report.json').write_text(json.dumps({'schema':1,'source_elfs':2,
           'structural_nso_and_nsp_verified':2,'guest_boots':0,'cases':cases},indent=2)+'\n')

def run(args):
    output=Path(args.out)
    if output.exists():raise ValueError('Refuse to overwrite previous guest observations')
    output.mkdir()
    observations=[]
    for ident in PUBLISHERS:
        case={'id':'official-elf-'+ident,'game':ident,'file':'native.elf.nsp',
              'backend':'vulkan','players':1,'pad':'confirm','timeout':32}
        result=parameter_bench.run_case(case,Path(args.source).resolve(),
                    Path(args.runtime).resolve(),output)
        observations.append(result)
        print(json.dumps({'case':case['id'],'status':result['status'],
            'generation':result.get('observed_process_generation'),
            'image_nonuniform':result.get('image',{}).get('nonuniform',False),
            'pad_events':result.get('host_mock_pad_steps',[])}),flush=True)
    (output/'results.json').write_text(json.dumps({'schema':1,'cases':observations,
            'guest_playability_confirmed':0,'PS5':'NOT_TESTED'},indent=2)+'\n')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    subs=p.add_subparsers(dest='operation',required=True)
    a=subs.add_parser('build')
    for flag in ('src-ns1','src-ns2','elf2nso','out'):a.add_argument('--'+flag,required=True)
    a=subs.add_parser('run')
    for flag in ('source','runtime','out'):a.add_argument('--'+flag,required=True)
    args=p.parse_args()
    return build(args) if args.operation=='build' else run(args)

if __name__=='__main__':main()
