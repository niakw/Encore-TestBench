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
        # Match the production A64 translator gate, not the old research
        # macro still supplied by the standalone engine probe's CMake.
        native_graph=(engine/"headless/CMakeLists.txt").read_text()
        translator=staged/"src/dynarmic/frontend/A64/translate/a64_translate.cpp"
        gate="EDEN_NS2_A64_V81_V85"
        if (f"target_compile_definitions(dynarmic PRIVATE {gate}=1)" not in native_graph
                or f"#if defined({gate})" not in translator.read_text()):
            raise SystemExit("Canonical A64 production gate changed; review witness")
        # Keep the actual active native SpinLock implementation. Reuse the
        # engine's existing host-only sleep adapter verbatim, not a no-op.
        shim_source=engine/"tools/check-exclusive-monitor.py"
        shim_text=shim_source.read_text()
        shim_start='extern "C" int sceKernelUsleep(unsigned int microseconds) {'
        if shim_text.count(shim_start)!=1:
            raise SystemExit("Engine exclusive-monitor sleep adapter changed")
        start=shim_text.index(shim_start)
        end=shim_text.index("\n}",start)+2
        shim_body=shim_text[start:end]
        if "std::this_thread::sleep_for(std::chrono::microseconds(microseconds));" not in shim_body:
            raise SystemExit("Engine sleep adapter no longer models elapsed time")
        shim=staged/"src/dynarmic/testbench_host_sleep.cpp"
        shim.write_text("#include <chrono>\n#include <thread>\n"+shim_body+"\n")
        print("INTEGRATION HOST ADAPTER:",shim_source.relative_to(engine),
              hashlib.sha256(shim_body.encode()).hexdigest(),flush=True)
        cmake=staged/"src/dynarmic/CMakeLists.txt"
        with cmake.open("a") as out:
            out.write("\ntarget_compile_definitions(dynarmic PRIVATE "+gate+"=1)\n"
                      'target_sources(dynarmic PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/testbench_host_sleep.cpp")\n')
        print("INTEGRATION PRODUCTION A64 GATE:",gate,flush=True)
        installed=prefix/"include/xbyak/xbyak.h"
        if not installed.is_file() or installed.read_bytes()!=maintained.read_bytes():
            raise SystemExit("Installed Xbyak owner does not match maintained header")
        runtime=work/"jit"
        run("cmake","-S",tools/"jit-host","-B",runtime,"-G","Ninja",
            "-DCMAKE_BUILD_TYPE=Release","-DCMAKE_PREFIX_PATH="+str(prefix),
            "-DDYN="+str(staged),cwd=work)
        run("cmake","--build",runtime,"--target","ns2_lse_jit_test",
            "ns2_public_nso_jit_test","--parallel","2",cwd=work)
        # These are independent behavioral witnesses. A stale LSE fixture
        # must not suppress the public NSO execution, or vice versa.
        failures=[]
        for label,argv in (("public-nso",(runtime/"ns2_public_nso_jit_test",nso)),
                           ("lse",(runtime/"ns2_lse_jit_test",))):
            try:
                print("INTEGRATION WITNESS:",label,flush=True)
                subprocess.run([str(x) for x in argv],cwd=work,check=True,timeout=60)
                print("INTEGRATION WITNESS PASS:",label,flush=True)
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as exc:
                print("INTEGRATION WITNESS FAIL:",label,str(exc),flush=True)
                failures.append(label)
        if failures:
            raise SystemExit("Behavioral JIT witnesses failed: "+", ".join(failures))
    print("INTEGRATION PASS:",a.stage,
          "| host witness only; no complete guest game boot or PS5 GPU frame",flush=True)

if __name__=="__main__":
    main()
