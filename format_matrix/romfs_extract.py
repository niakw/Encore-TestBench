"""Read the actual bounded flat RomFS in authenticated NRO ASET data.

Restores nested file paths for NUP/NX and deconstructed-directory fixtures,
rather than copying an opaque embedded.romfs file the guest cannot address.
"""
from __future__ import annotations
import struct

SENTINEL=0xffffffff
DIR=struct.Struct('<6I')
FILE=struct.Struct('<IIQQII')
HEADER=struct.Struct('<10Q')

def extract(data:bytes,*,max_files=8192,max_depth=40,max_bytes=512*1024*1024)->dict[str,bytes]:
    if not HEADER.size<=len(data)<=max_bytes:
        raise ValueError('Flat RomFS bounded header/size invalid')
    head,dh,dh_size,dmeta,dmeta_size,fh,fh_size,fmeta,fmeta_size,blob=HEADER.unpack_from(data)
    if head!=0x50 or (dmeta%4 or fmeta%4 or blob%16):
        raise ValueError('Unknown RomFS header or alignment')
    for off,size in ((dh,dh_size),(dmeta,dmeta_size),(fh,fh_size),(fmeta,fmeta_size)):
        if off>len(data) or size>len(data)-off:
            raise ValueError('RomFS table extent outside file')
    if blob>len(data) or dmeta_size<DIR.size:
        raise ValueError('RomFS data or root directory missing')
    def safe_name(raw):
        name=raw.decode('utf-8')
        if not name or len(name.encode('utf-8'))>255 or name in ('.','..') or any(c in name for c in ('/','\\','\x00')):
            raise ValueError('Unsafe RomFS name')
        return name
    def read_dir(offset):
        if offset==SENTINEL:
            return None
        if offset%4 or offset>dmeta_size or dmeta_size-offset<DIR.size:
            raise ValueError('RomFS directory offset outside table')
        parent,sibling,first_child,first_file,hashed,namelen=DIR.unpack_from(data,dmeta+offset)
        if namelen>dmeta_size-offset-DIR.size or namelen>255:
            raise ValueError('RomFS directory name outside table')
        name=safe_name(data[dmeta+offset+DIR.size:dmeta+offset+DIR.size+namelen]) if namelen else ''
        return parent,sibling,first_child,first_file,name
    def read_file(offset):
        if offset%4 or offset>fmeta_size or fmeta_size-offset<FILE.size:
            raise ValueError('RomFS file record outside table')
        parent,sibling,at,size,hashed,namelen=FILE.unpack_from(data,fmeta+offset)
        if namelen>fmeta_size-offset-FILE.size or namelen>255:
            raise ValueError('RomFS file name outside table')
        name=safe_name(data[fmeta+offset+FILE.size:fmeta+offset+FILE.size+namelen])
        if at>len(data)-blob or size>len(data)-blob-at:
            raise ValueError('RomFS file payload outside image')
        return parent,sibling,at,size,name
    root=read_dir(0)
    if root is None or root[-1] or root[1]!=SENTINEL:
        raise ValueError('RomFS root directory record unexpected')
    files={}
    visited_dir=set()
    visited_file=set()
    total=0
    def visit_dir(offset,path,depth):
        nonlocal total
        if depth>max_depth or offset in visited_dir:
            raise ValueError('RomFS cyclic/overdeep directory')
        visited_dir.add(offset)
        parent,sibling,child,child_file,name=read_dir(offset)
        fileoffset=child_file
        while fileoffset!=SENTINEL:
            if fileoffset in visited_file or len(files)>=max_files:
                raise ValueError('RomFS file loop or count limit')
            visited_file.add(fileoffset)
            owner,next_file,at,size,filename=read_file(fileoffset)
            if owner!=offset:
                raise ValueError('RomFS file parent mismatch')
            relative=f'{path}/{filename}' if path else filename
            if relative in files or total+size>max_bytes:
                raise ValueError('RomFS duplicate or cumulative size limit')
            files[relative]=data[blob+at:blob+at+size]
            total+=size
            fileoffset=next_file
        childoffset=child
        while childoffset!=SENTINEL:
            node=read_dir(childoffset)
            if node is None or node[0]!=offset or not node[4]:
                raise ValueError('RomFS child parent/name mismatch')
            next_child=node[1]
            visit_dir(childoffset,f'{path}/{node[4]}' if path else node[4],depth+1)
            childoffset=next_child
    visit_dir(0,'',0)
    if not files:
        raise ValueError('Empty RomFS cannot prove correct content restoration')
    return dict(sorted(files.items()))
