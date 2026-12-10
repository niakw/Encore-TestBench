#!/usr/bin/env python3
"""Exercise the existing NRO recognition owner on official homebrew release bytes.
No guest execution, no full emulator build, no binary persistence."""
import hashlib
import io
import shutil
from pathlib import Path, PurePosixPath
import stat
import zipfile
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
#include <span>
#include <stdexcept>
#include <vector>
static_assert(std::endian::native == std::endian::little);
using u8 = std::uint8_t;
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
    std::cout << "NRO target declaration: " << Loader::DeclaredTarget(data->content) << "\n";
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


def archive_extraction_limits(game, source_length):
    """Authenticated-archive-scaled bounds; never allow unlimited ZIP expansion.

    Small homebrew keeps the original 256/512 MiB and 4096-file limits.
    Large published game releases have larger *finite* caps so complete
    archives can be checked without dropping real games from the pool.
    """
    size = game.get("size", source_length)
    if type(size) is not int or size < 1 or size > 1024 * 1024 * 1024:
        raise ValueError("Invalid bounded publisher ZIP size")
    mib = 1024 * 1024
    member_bytes = min(1024 * mib, max(256 * mib, size * 2))
    total_bytes = min(3 * 1024 * mib, max(512 * mib, size * 4))
    member_count = min(30000, max(4096, size // 4096))
    return member_bytes, total_bytes, member_count


def unpack_official_archive(archive, game, retained_path):
    """Bounded, checksum-qualified official Switch ZIP, preserving SD data paths.

    Accept exactly one NRO. Extract files only into a private, non-executable
    temporary SD root; never extract to the host filesystem's actual SD paths.
    """
    staging = retained_path.parent / (game["id"] + "-archive-stage") / "sdmc"
    source_size = len(archive) if isinstance(archive, bytes) else Path(archive).stat().st_size
    member_limit, expanded_limit, files_limit = archive_extraction_limits(
        game, source_size)
    # Accept both the old small in-memory test fixtures and a downloaded file.
    # Large official ZIPs stay disk-backed through inventory and extraction.
    source = io.BytesIO(archive) if isinstance(archive, bytes) else archive
    with zipfile.ZipFile(source) as bundle:
        records = []
        total = 0
        for member in bundle.infolist():
            name = member.filename
            parts = PurePosixPath(name).parts
            if (not name or name.startswith("/") or "\\" in name
                    or ":" in name or any(part in (".", "..") for part in parts)
                    or len(name) > 240 or not parts):
                raise ValueError("Unsafe ZIP member pathname")
            kind = stat.S_IFMT(member.external_attr >> 16)
            if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("Unsafe ZIP member file type")
            if member.is_dir():
                continue
            # Store metadata is authenticated by the archive digest, but must
            # not become guest SD content.
            if (game.get("source_distribution") == "homebrew_appstore"
                    and parts in (("manifest.install",), ("info.json",))):
                continue
            # A publisher SD-root package may include both switch/ and
            # atmosphere/ HTML applet files; retain their exact SD locations.
            if game.get("archive_sd_prefix") == "sd" and parts[0] != "sd":
                if parts not in (("LICENSE",), ("README.md",)):
                    raise ValueError("Unexpected publisher file outside sd/")
                continue
            if (member.file_size > member_limit or
                    member.compress_size == 0 and member.file_size != 0):
                raise ValueError("Oversized or invalid ZIP member")
            total += member.file_size
            if total > expanded_limit or len(records) >= files_limit:
                raise ValueError("ZIP expansion exceeds bounded corpus budget")
            records.append((member, parts))
        nro_members = [(m, parts) for m, parts in records
                       if parts[-1].lower().endswith(".nro")]
        if len(nro_members) != 1:
            raise ValueError("Official Switch archive must contain exactly one NRO")

        # Archives documented as "extract inside /switch" often contain an
        # original top-level game directory, which must not be double-nested.
        # Preserve an explicit /switch/ path whenever the publisher supplies it.
        first = nro_members[0][1][0]
        shared_root = (len(nro_members[0][1]) > 1 and
                       first.lower() not in ("switch", "sdmc") and
                       all(parts[0] == first for _, parts in records))
        def relative_sd_path(parts):
            if game.get("archive_sd_prefix") == "publisher-root":
                # Some complete homebrew SD packages have the game-data
                # directory alongside switch/, not underneath it. Preserve
                # only the exact root directories declared for the verified
                # publisher ZIP; never synthesize an emulator-specific path.
                roots = game.get("archive_sd_roots")
                if (not isinstance(roots, list) or not roots
                        or len(roots) != len(set(roots))
                        or any(not isinstance(root, str) or not root
                               or "/" in root or "\\" in root or ":" in root
                               or root in (".", "..") for root in roots)
                        or "switch" not in roots or parts[0] not in roots):
                    raise ValueError("Invalid publisher SD root inventory")
                return PurePosixPath(*parts)
            if game.get("archive_sd_prefix") == "sd":
                if (len(parts) < 3 or parts[0] != "sd" or
                        parts[1] not in ("switch", "atmosphere")):
                    raise ValueError("Invalid publisher sd/ root layout")
                return PurePosixPath(*parts[1:])
            lower = [part.lower() for part in parts]
            if "switch" in lower:
                at = lower.index("switch")
                return PurePosixPath(*parts[at:])
            if lower[0] == "sdmc":
                return PurePosixPath(*parts[1:])
            if shared_root:
                return PurePosixPath("switch", *parts)
            # Some official ZIPs place the NRO at archive root while storing
            # resources under an explicit switch/title directory. A verified
            # staging hint preserves the upstream SD path, never game bytes.
            sd_root = game.get("archive_sd_root")
            if sd_root is not None:
                if (not isinstance(sd_root, str) or
                        (sd_root and ("/" in sd_root or "\\" in sd_root or
                                      sd_root in (".", "..") or ":" in sd_root))):
                    raise ValueError("Invalid publisher SD root hint")
                return (PurePosixPath("switch", sd_root, *parts) if sd_root
                        else PurePosixPath("switch", *parts))
            return PurePosixPath("switch", game["id"], *parts)

        relative_nro = relative_sd_path(nro_members[0][1])
        if (len(relative_nro.parts) < 2 or
                relative_nro.parts[0].lower() != "switch"):
            raise ValueError("Archive NRO does not belong to Switch SD")
        paths = set()
        nro = None
        for member, parts in records:
            relative = relative_sd_path(parts)
            prefix = game.get("archive_sd_prefix")
            allowed_roots = (tuple(game["archive_sd_roots"])
                             if prefix == "publisher-root" else
                             ("switch", "atmosphere") if prefix == "sd" else
                             ("switch",))
            if (not relative.parts or
                    relative.parts[0] not in allowed_roots
                    or relative.as_posix().casefold() in paths):
                raise ValueError("Archive SD layout collision or invalid root")
            paths.add(relative.as_posix().casefold())
            output = staging.joinpath(*relative.parts)
            output.parent.mkdir(parents=True, exist_ok=True)
            # Stream verified ZIP members to bounded temporary SD files. A
            # 700 MiB asset must not allocate a second 700 MiB payload buffer.
            with bundle.open(member) as src, output.open("wb") as target:
                shutil.copyfileobj(src, target, 1024 * 1024)
            if output.stat().st_size != member.file_size:
                raise ValueError("Archive member size mismatch")
            if member is nro_members[0][0]:
                nro = output.read_bytes()
        if nro is None or len(nro) < 128:
            raise ValueError("Archive contains no valid-sized NRO")
        return nro, relative_nro.as_posix()

def inspect_release(engine, game, log_path, retained_path=None):
    with log_path.open("w",encoding="utf-8") as log, tempfile.TemporaryDirectory(prefix="encore-game-input-") as tmp:
        tmp=Path(tmp)
        # Exact source extraction: do not reimplement the IdentifyType function.
        source=(engine/OWNER).read_text()
        header=extract(source,"struct NroSegmentHeader {","struct ModHeader {")
        owner=extract(source,"FileType AppLoader_NRO::IdentifyType(","bool AppLoader_NRO::IsHomebrew(")
        # Execute the exact maintained platform parser on the same release
        # bytes, not a heuristic based on the author's release label.
        platform_start = "static bool NroTargetsSwitch2("
        if platform_start in source:
            platform = extract(source, platform_start,
                               "bool AppLoader_NRO::IsSwitch2Nro(")
            platform += r"""
static const char* DeclaredTarget(const std::vector<u8>& bytes) {
    std::vector<u8> fixture(0x1000);
    const auto put = [&](size_t at, u32 word) {
        for (unsigned i = 0; i < 4; ++i) fixture.at(at+i) = u8(word >> (8*i));
    };
    put(4, 0x100);
    put(0x10, Common::MakeMagic('N','R','O','0'));
    put(0x18, 0x2000);
    put(0x24, 0x1000);
    put(0x100, Common::MakeMagic('M','O','D','0'));
    put(0x11c, Common::MakeMagic('L','N','Y','0'));
    put(0x128, Common::MakeMagic('L','N','Y','1'));
    put(0x134, Common::MakeMagic('L','N','Y','2'));
    put(0x140, Common::MakeMagic('O','U','N','0'));
    put(0x144, 2);
    put(0x148, 1);
    if (!NroTargetsSwitch2(fixture, 0x2000))
        throw std::runtime_error("valid NS2 platform record rejected");
    for (size_t n = 0; n < 0x14c; ++n)
        if (NroTargetsSwitch2(std::span(fixture).first(n), 0x2000))
            throw std::runtime_error("truncated platform record accepted");
    put(0x144, 1);
    if (NroTargetsSwitch2(fixture, 0x2000))
        throw std::runtime_error("NS1 record classified as NS2");
    put(0x144, 2);
    put(0x148, 2);
    if (NroTargetsSwitch2(fixture, 0x2000))
        throw std::runtime_error("unknown platform version accepted");
    return NroTargetsSwitch2(bytes, bytes.size()) ? "NS2" : "legacy-or-unknown";
}
"""
        else:
            # Historical engine_ref: absence of the parser is not proof of NS1.
            platform = 'static const char* DeclaredTarget(const std::vector<u8>&) { return "unavailable"; }\n'
        (tmp/"owner.cpp").write_text(PRELUDE+header+owner+platform+POSTLUDE)
        log.write("Production owner: "+OWNER+"\n")
        log.flush()
        subprocess.run(["c++","-std=c++20","-O2",str(tmp/"owner.cpp"),"-o",str(tmp/"nro-check")],
                       check=True,stdout=log,stderr=subprocess.STDOUT,timeout=60)
        # Download from author's own release only; recognition is independent of execution.
        req=urllib.request.Request(game["url"],headers={"User-Agent":"Encore-TestBench"})
        expected_size = game["size"]
        if type(expected_size) is not int or not 1 <= expected_size <= 1024 * 1024 * 1024:
            raise ValueError("Invalid bounded publisher release size")
        download_path = tmp/"official-release"
        sha256 = hashlib.sha256()
        md5 = hashlib.md5() if game.get("source_distribution") == "homebrew_appstore" else None
        copied = 0
        with urllib.request.urlopen(req, timeout=60) as response, download_path.open("wb") as target:
            while chunk := response.read(min(1024 * 1024, expected_size + 1 - copied)):
                copied += len(chunk)
                if copied > expected_size:
                    raise ValueError("Official release exceeds pinned size")
                sha256.update(chunk)
                if md5 is not None:
                    md5.update(chunk)
                target.write(chunk)
        if copied != expected_size:
            raise ValueError("Official release size mismatch")
        release_digest = sha256.hexdigest()
        if game["sha256"] and release_digest != game["sha256"]:
            raise ValueError("Official release SHA-256 mismatch")
        if md5 is not None and (not game.get("source_md5")
                                or md5.hexdigest() != game["source_md5"]):
            raise ValueError("Homebrew store published MD5 mismatch")
        release_details = ""
        if game.get("archive") == "zip":
            if not game["sha256"]:
                raise ValueError("ZIP fixtures require a pinned publisher digest")
            data, archive_nro = unpack_official_archive(
                download_path, game, retained_path or (tmp/"unretained.nro"))
            release_details = (f"Official ZIP {expected_size} bytes SHA-256 "
                               f"{release_digest}; extracted NRO at {archive_nro}; ")
        elif game.get("archive") is not None:
            raise ValueError("Unsupported official release container")
        else:
            data = download_path.read_bytes()
        digest=hashlib.sha256(data).hexdigest()
        path=tmp/"game.nro"
        path.write_bytes(data)
        probe = subprocess.run([str(tmp/"nro-check"),str(path)],check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, timeout=30)
        log.write(probe.stdout)
        declarations = [line.removeprefix("NRO target declaration: ")
                        for line in probe.stdout.splitlines()
                        if line.startswith("NRO target declaration: ")]
        if len(declarations) != 1 or declarations[0] not in (
                "NS2", "legacy-or-unknown", "unavailable"):
            raise ValueError("Invalid NRO platform probe receipt")
        declared=struct.unpack_from("<I",data,24)[0]
        if not 0x80<=declared<=len(data):
            raise ValueError("NRO declared file size outside actual asset")
        aset=(data[declared:declared+4]==b"ASET")
        integrity=("NRO from verified publisher ZIP" if game.get("archive") == "zip" else
                   "publisher SHA-256 matched" if game["sha256"] else
                   "observed SHA-256 (no publisher digest)")
        reason=(f"Actual NRO bytes recognized by Encore IdentifyType; two negative controls passed. "
                f"{release_details}"
                f"{len(data)} bytes; SHA-256 {digest} ({integrity}); "
                f"declared NRO size {declared}; ASET present={aset}; "
                f"declared target={declarations[0]}. No guest execution.")
        log.write(reason+"\n")
        if retained_path is not None:
            # Keep only verified bytes, in the caller's private temporary directory.
            retained_path.write_bytes(data)
        return reason
