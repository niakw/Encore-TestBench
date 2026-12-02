#!/usr/bin/env python3
"""Exercise the existing NRO recognition owner on official homebrew release bytes.
No guest execution, no full emulator build, no binary persistence."""
import hashlib
from pathlib import Path
import struct
import subprocess
import tempfile
import urllib.request

OWNER = "vendor/encore-active/eden/src/core/loader/nro.cpp"

def extract(source, start, end):
    if source.count(start) != 1:
        raise ValueError("NRO owner moved: " + start)
    body = source[source.index(start):]
    if end not in body:
        raise ValueError("NRO owner end moved: " + end)
    return body.split(end, 1)[0]

PRELUDE = r"""
#include <algorithm>
#include <array>
#include <bit>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <vector>
static_assert(std::endian::native == std::endian::little);
using u32 = std::uint32_t;
using u32_le = std::uint32_t;
#define JOIN1(a,b) a##b
#define JOIN(a,b) JOIN1(a,b)
#define INSERT_PADDING_BYTES(n) unsigned char JOIN(pad_,__COUNTER__)[n]
namespace Common {
constexpr u32 MakeMagic(char a,char b,char c,char d) {
    return u32(static_cast<unsigned char>(a)) |
           (u32(static_cast<unsigned char>(b)) << 8) |
           (u32(static_cast<unsigned char>(c)) << 16) |
           (u32(static_cast<unsigned char>(d)) << 24);
}
}
namespace FileSys {
struct Bytes {
    std::vector<unsigned char> content;
    template<class T> std::size_t ReadObject(T* out) const {
        const auto n=std::min(sizeof(T),content.size());
        if (n) std::memcpy(out,content.data(),n);
        return n;
    }
};
using VirtualFile=std::shared_ptr<Bytes>;
}
namespace Loader {
enum class FileType { Error, NRO };
struct AppLoader_NRO {
    static FileType IdentifyType(const FileSys::VirtualFile&);
};
"""
POSTLUDE = r"""
}
int main(int argc,char** argv) {
    if(argc!=2) return 2;
    std::ifstream f(argv[1],std::ios::binary);
    if(!f) return 3;
    auto data=std::make_shared<FileSys::Bytes>();
    data->content.assign(std::istreambuf_iterator<char>(f),{});
    using Loader::AppLoader_NRO;
    using Loader::FileType;
    if(AppLoader_NRO::IdentifyType(data)!=FileType::NRO) {
        std::cerr<<"Encore AppLoader_NRO::IdentifyType rejected official asset\n";
        return 4;
    }
    data->content.at(16)^=0xff;
    if(AppLoader_NRO::IdentifyType(data)!=FileType::Error) {
        std::cerr<<"Negative control: changed magic incorrectly accepted\n";
        return 5;
    }
    data->content.resize(0x7f);
    if(AppLoader_NRO::IdentifyType(data)!=FileType::Error) {
        std::cerr<<"Negative control: truncated header incorrectly accepted\n";
        return 6;
    }
    std::cout<<"NRO recognition PASS; wrong magic and truncated header rejected\n";
}
"""

def inspect_release(engine, game, log_path, retained_path=None):
    with log_path.open("w",encoding="utf-8") as log, tempfile.TemporaryDirectory(prefix="encore-game-input-") as tmp:
        tmp=Path(tmp)
        # Exact source extraction: do not reimplement the IdentifyType function.
        source=(engine/OWNER).read_text()
        header=extract(source,"struct NroSegmentHeader {","struct ModHeader {")
        owner=extract(source,"FileType AppLoader_NRO::IdentifyType(","bool AppLoader_NRO::IsHomebrew(")
        (tmp/"owner.cpp").write_text(PRELUDE+header+owner+POSTLUDE)
        log.write("Production owner: "+OWNER+"\n")
        log.flush()
        subprocess.run(["c++","-std=c++20","-O2",str(tmp/"owner.cpp"),"-o",str(tmp/"nro-check")],
                       check=True,stdout=log,stderr=subprocess.STDOUT,timeout=60)
        # Download from author's own release only; recognition is independent of execution.
        req=urllib.request.Request(game["url"],headers={"User-Agent":"Encore-TestBench"})
        with urllib.request.urlopen(req,timeout=60) as response:
            data=response.read(game["size"]+1)
        if len(data)!=game["size"]:
            raise ValueError("Official release size mismatch")
        digest=hashlib.sha256(data).hexdigest()
        if game["sha256"] and digest!=game["sha256"]:
            raise ValueError("Official release SHA-256 mismatch")
        path=tmp/"game.nro"
        path.write_bytes(data)
        subprocess.run([str(tmp/"nro-check"),str(path)],check=True,stdout=log,
                       stderr=subprocess.STDOUT,timeout=30)
        declared=struct.unpack_from("<I",data,24)[0]
        if not 0x80<=declared<=len(data):
            raise ValueError("NRO declared file size outside actual asset")
        aset=(data[declared:declared+4]==b"ASET")
        integrity="publisher SHA-256 matched" if game["sha256"] else "observed SHA-256 (no publisher digest)"
        reason=(f"Actual NRO bytes recognized by Encore IdentifyType; two negative controls passed. "
                f"{len(data)} bytes; SHA-256 {digest} ({integrity}); "
                f"declared NRO size {declared}; ASET present={aset}. No guest execution.")
        log.write(reason+"\n")
        if retained_path is not None:
            # Keep only verified bytes, in the caller's private temporary directory.
            retained_path.write_bytes(data)
        return reason
