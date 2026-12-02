#!/usr/bin/env python3
"""Orchestrate existing Encore boot component witnesses, never the full emulator.

All generated files and isolated component builds live outside the source checkout.
The public unsigned ExeFS fixture is not retail software. The existing Dynarmic
host probe executes real AArch64 instructions but uses a test SVC handler.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

def run(*args, cwd, env=None):
    argv=[str(a) for a in args]
    print("INTEGRATION STEP:", " ".join(argv), flush=True)
    subprocess.run(argv,cwd=cwd,env=env,check=True)
    print("INTEGRATION STEP PASS:", " ".join(argv),flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage",choices=("metadata","joined","jit"),required=True)
    parser.add_argument("--work",type=Path,required=True)
    a=parser.parse_args()
    engine=Path.cwd().resolve()
    work=a.work.resolve()
    if work.is_relative_to(engine) or not work.is_dir():
        parser.error("work directory must exist outside engine checkout")
    tools=engine/"tools/ns2"
    nso=work/"public-nso/hello.nso"
    exefs=work/"public-exefs"
    deps=engine/"vendor/sources/eden-cpm"
    fmt=deps/"fmt/12.1.0/include"
    if not (fmt/"fmt/ranges.h").is_file():
        raise SystemExit("Pinned fmt headers missing: "+str(fmt))
    # The upstream metadata witness refers to build-ns2-jit/prefix/include.
    # Supply the exact pinned fmt headers without generating files in engine.
    env={**os.environ,"CPLUS_INCLUDE_PATH":str(fmt)}
    def py(script,*args):
        run(sys.executable,"-B",tools/script,*args,cwd=engine,env=env)
    py("build_public_nso_fixture.py","--output",nso)
    py("build_public_exefs_fixture.py","--nso",nso,"--output-dir",exefs)
    npdm=exefs/"main.npdm"
    main_nso=exefs/"main"
    for path in (main_nso,npdm):
        print("INTEGRATION FIXTURE SHA256:",path.name,hashlib.sha256(path.read_bytes()).hexdigest(),flush=True)
    if a.stage=="metadata":
        py("test_real_kcapabilities.py","--npdm",npdm)
        py("test_real_kprocess_metadata.py","--npdm",npdm,"--nso",main_nso)
        py("test_real_kprocess_loadmodule.py","--nso",main_nso)
        py("test_real_kprocess_init_guest_rollback.py","--npdm",npdm,"--nso",main_nso)
    elif a.stage=="joined":
        py("check_native_process_full_kprocess_handoff_host.py","--npdm",npdm,"--nso",main_nso)
        py("check_h01_joined_kprocess_process_host.py",npdm,main_nso)
    else:
        # Use the exact vendor-pinned dependencies; no extra upstream clone.
        prefix=work/"prefix"
        for name,src in (("fmt",deps/"fmt/12.1.0"),("xbyak",deps/"xbyak/v7.40.1")):
            if name=="xbyak":
                # headless/jit-alias.cmake selects this exact maintained header
                # for the W^X constant-pool ABI on Linux as well as PS5.
                # Preserve all pinned sibling headers and copy the real owner.
                maintained=engine/"vendor/encore-active/eden-cpm/xbyak/v7.40.1/xbyak/xbyak.h"
                if not maintained.is_file() or "writableAddress(" not in maintained.read_text():
                    raise SystemExit("Maintained Xbyak alias owner missing or changed")
                if not (src/"xbyak/xbyak.h").is_file():
                    raise SystemExit("Pinned Xbyak sibling tree missing")
                overlay=work/"xbyak-source"
                shutil.copytree(src,overlay)
                shutil.copyfile(maintained,overlay/"xbyak/xbyak.h")
                print("INTEGRATION SOURCE:",maintained.relative_to(engine),
                      hashlib.sha256(maintained.read_bytes()).hexdigest(),flush=True)
                src=overlay
            build=work/(name+"-build")
            if not (src/"CMakeLists.txt").is_file():
                raise SystemExit("Pinned dependency missing: "+str(src))
            run("cmake","-S",src,"-B",build,"-G","Ninja",
                "-DCMAKE_BUILD_TYPE=Release","-DFMT_TEST=OFF",
                "-DCMAKE_INSTALL_PREFIX="+str(prefix),cwd=work)
            run("cmake","--build",build,"--parallel","2",cwd=work)
            run("cmake","--install",build,cwd=work)
        # The existing host probe's CMake selects the x86-64 JIT test owner,
        # not the native PS5 ABI or complete application.
        active=engine/"vendor/encore-active/eden/src/dynarmic"
        staged=work/"dynarmic"
        shutil.copytree(active,staged)
        # Reuse the A64 owner selected by headless/CMakeLists.txt. This
        # research probe still uses its own host BlockOfCode configuration;
        # it is NOT the full PS5 sparse allocator/runtime.
        selected=active/"src/dynarmic/backend/x64/a64_interface_standard.cpp"
        selected_dest=staged/"src/dynarmic/backend/x64/a64_interface.cpp"
        if not selected.is_file():
            raise SystemExit("Maintained A64 owner missing")
        shutil.copyfile(selected,selected_dest)
        print("INTEGRATION SOURCE:",selected.relative_to(engine),
              hashlib.sha256(selected.read_bytes()).hexdigest(),flush=True)
        installed=prefix/"include/xbyak/xbyak.h"
        if not installed.is_file() or installed.read_bytes()!=maintained.read_bytes():
            raise SystemExit("Installed Xbyak owner does not match maintained header")
        runtime=work/"jit"
        run("cmake","-S",tools/"jit-host","-B",runtime,"-G","Ninja",
            "-DCMAKE_BUILD_TYPE=Release","-DCMAKE_PREFIX_PATH="+str(prefix),
            "-DDYN="+str(staged),cwd=work)
        run("cmake","--build",runtime,"--target","ns2_lse_jit_test",
            "ns2_public_nso_jit_test","--parallel","2",cwd=work)
        run(runtime/"ns2_lse_jit_test",cwd=work)
        run(runtime/"ns2_public_nso_jit_test",nso,cwd=work)
    print("INTEGRATION PASS:",a.stage,
          "| host witness only; no complete guest game boot or PS5 GPU frame",flush=True)

if __name__=="__main__":
    main()
