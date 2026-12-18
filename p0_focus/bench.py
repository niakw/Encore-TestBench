#!/usr/bin/env python3
"""Five-title P0 focus: real native C++ owners, no copyrighted ROM and no PS5 build."""
from pathlib import Path
import argparse, json, shutil, subprocess, sys, time

def run(argv,timeout=150,cwd=None):
    start=time.monotonic()
    p=subprocess.run(argv,cwd=cwd,capture_output=True,text=True,errors="replace",timeout=timeout)
    return dict(ok=p.returncode==0,exit_code=p.returncode,
                seconds=round(time.monotonic()-start,3),
                stdout=p.stdout[-3000:],stderr=p.stderr[-6000:])

def extract(engine,template,target):
    src=(engine/"vendor/encore-active/eden/src/video_core/engines/puller.cpp").read_text()
    qmd=(engine/"vendor/encore-active/eden/src/video_core/native_qmd.h").read_text()
    a=src.index("void Puller::CallNativeCompute(")
    b=src.index("\nvoid Puller::ProcessNativeComputeInlineQmd(",a)
    method=src[a:b]
    dispatch=src.index("void Puller::CallEngineMultiMethod(")
    branch_start=src.index("    if (engine == static_cast<EngineID>(0xc7c0)) {",dispatch)
    branch_end=src.index("    if (engine == static_cast<EngineID>(0xc7b5)) {",branch_start)
    compute_branch=src[branch_start:branch_end].rstrip()
    assert "MaxNativeGpMethodWords = (1u << 13) - 1u" in compute_branch
    a=qmd.index("[[nodiscard]] constexpr bool NativeComputePlainRegister(")
    b=qmd.index("\n}\n",a)+2
    plain=qmd[a:b]
    assert "compute_macro->ExecuteStaged(" in method
    assert "native_compute_upper_registers[index - NativeComputeLegacyEnd]" in method
    assert "native_compute_parameters.insert(" in method
    assert "cause=%.*s macro=0x%x pc=0x%x consumed=%zu/%zu" in method
    assert "native_macro_method && method" not in method
    assert "native_compute ? native_compute.get() : native_3d.get()" in method
    target.write_text(template.read_text().replace("__PRODUCTION_COMPUTE_METHOD__",method)
                      .replace("__PRODUCTION_PLAIN_REGISTER_PREDICATE__",plain)
                      .replace("__PRODUCTION_COMPUTE_MULTI_BRANCH__",compute_branch))

def extract_graphics(engine, template, target):
    src=(engine/"vendor/encore-active/eden/src/video_core/engines/puller.cpp").read_text()
    a=src.index("void Puller::CallNative3D(")
    b=src.index("\nvoid Puller::CallNativeCompute(",a)
    method=src[a:b]
    assert "native_3d->ExecuteStagedWithEffects(" in method
    assert "pusher.memory_manager.IsFullyMappedRange(source, bytes)" in method
    assert "Tegra::NativeCombinedDraw" in method
    target.write_text(template.read_text().replace("__PRODUCTION_3D_METHOD__",method))

def extract_index_estimate(engine, template, target):
    # Compile BOTH shipping owners. NS2 supplies a class-specific 40-bit
    # byte count, whereas NS1 still uses its legacy end address. Testing only
    # EstimateIndexBufferSize previously failed at setup after the owner
    # moved the guest-extent calculation into GetIndexBufferByteSize.
    src=(engine/"vendor/encore-active/eden/src/video_core/engines/maxwell_3d.cpp").read_text()
    header=(engine/"vendor/encore-active/eden/src/video_core/engines/maxwell_3d.h").read_text()
    a=src.index("u64 Maxwell3D::GetIndexBufferByteSize(")
    b=src.index("\nu32 Maxwell3D::ProcessShadowRam(",a)
    methods=src[a:b]
    decoder_start=header.index("    static constexpr u64 DecodeNativeVertexSize(")
    decoder_end=header.index("\n    u64 GetVertexStreamByteSize(",decoder_start)
    decoder=header[decoder_start:decoder_end]
    native_index_base="    static constexpr u32 NativeIndexSizeMethodBase = 0x0238 / sizeof(u32);"
    assert header.count(native_index_base)==1
    assert "const u64 address_size = GetIndexBufferByteSize(regs.index_buffer);" in methods
    assert "const u64 index_range = address_size / byte_size;" in methods
    assert "DecodeNativeVertexSize(regs.reg_array[NativeIndexSizeMethodBase]" in methods
    assert "const u64 vertex_cap = max_vertices ? u64{max_vertices} * 4ULL : index_range;" in methods
    template_source=template.read_text()
    assert template_source.count("__PRODUCTION_NATIVE_INDEX_SIZE_ABI__")==1
    assert template_source.count("__PRODUCTION_MAXWELL_INDEX_BYTE_SIZE_AND_ESTIMATE_METHODS__")==1
    target.write_text(template_source
        .replace("__PRODUCTION_NATIVE_INDEX_SIZE_ABI__",decoder+"\n"+native_index_base)
        .replace("__PRODUCTION_MAXWELL_INDEX_BYTE_SIZE_AND_ESTIMATE_METHODS__",methods))

def extract_cbuf(engine, template, target):
    # Compile the exact production Maxwell3D CBUF owner, not a copied
    # interpretation of the bounds behavior.
    src=(engine/"vendor/encore-active/eden/src/video_core/engines/maxwell_3d.cpp").read_text()
    a=src.index("void Maxwell3D::ProcessCBMultiData(")
    b=src.index("\nvoid Maxwell3D::ProcessCBData(",a)
    method=src[a:b]
    assert "memory_manager.WriteBlockCached(address, start_base, write_size)" in method
    assert "regs.const_buffer.offset += static_cast<u32>(copy_size);" in method
    target.write_text(template.read_text().replace("__PRODUCTION_MAXWELL_CBUF_METHOD__",method))

def extract_macro_bind(engine, template, target):
    # Compile shipping Maxwell3D::ProcessMacroBind (NS1): an out-of-range
    # guest pointer must not corrupt the adjacent engine, but its visible
    # u32 cursor must still advance, as in Lichii and Eglantine.
    src=(engine/"vendor/encore-active/eden/src/video_core/engines/maxwell_3d.cpp").read_text()
    a=src.index("void Maxwell3D::ProcessMacroBind(")
    b=src.index("\nvoid Maxwell3D::ProcessFirmwareCall4(",a)
    method=src[a:b]
    assert "const u32 index = regs.load_mme.start_address_ptr++;" in method
    assert "if (index < macro_positions.size())" in method
    target.write_text(template.read_text().replace("__PRODUCTION_MAXWELL_MACRO_BIND__",method))

def extract_kepler_uploads(engine, template, target):
    # Compile the real KeplerCompute upload case, bounded-history constant
    # and native cleanup method. No duplicated algorithm in the witness.
    source=(engine/"vendor/encore-active/eden/src/video_core/engines/kepler_compute.cpp").read_text()
    header=(engine/"vendor/encore-active/eden/src/video_core/engines/kepler_compute.h").read_text()
    puller=(engine/"vendor/encore-active/eden/src/video_core/engines/puller.cpp").read_text()
    cmake=(engine/"headless/CMakeLists.txt").read_text()
    a=source.index("    case KEPLER_COMPUTE_REG_INDEX(exec_upload): {")
    b=source.index("    case KEPLER_COMPUTE_REG_INDEX(data_upload): {",a)
    block=source[a:b]
    cap="    static constexpr std::size_t MaxPendingUploads = 4096;"
    retire="    void RetireNativeUploads() noexcept { uploads.clear(); }"
    assert header.count(cap)==1 and header.count(retire)==1
    assert "uploads.erase(uploads.begin(), uploads.begin() + MaxPendingUploads / 2);" in block
    assert "uploads.push_back(info);" in block
    assert puller.count("kepler_compute.RetireNativeUploads();")==1
    assert 'list(REMOVE_ITEM video_sources "engines/kepler_compute.cpp")' in cmake
    assert 'list(APPEND video_sources "${EDEN_MAINTAINED_KEPLER_CPP}")' in cmake
    target.write_text(template.read_text()
        .replace("__PRODUCTION_MAX_UPLOADS__",cap)
        .replace("__PRODUCTION_RETIRE_METHOD__",retire)
        .replace("__PRODUCTION_UPLOAD_CASE__",block))

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--engine",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    engine=args.engine.resolve()
    out=args.output.resolve();out.mkdir(parents=True,exist_ok=True)
    report=dict(schema=1,status="FAIL",gameplay="NOT_TESTED",
                ps5_hardware="NOT_TESTED",checks=[],
                game_targets={"pokopia":"0400a3a01ee4c000","dkb":"040074a01bf12000",
                "mkw":"0400c3f00006e000","fc27":"0100c49025d3e000","za":"0100f43008c44000"},
                game_frontiers={name:{"status":"NOT_TESTED","ps5_visual":"NOT_TESTED",
                                      "guest_gameplay":"NOT_TESTED"}
                               for name in ("pokopia","dkb","mkw","fc27","za")})
    def check(name,cmd,timeout=150):
        try:r=run(cmd,timeout=timeout,cwd=engine)
        except (OSError,subprocess.TimeoutExpired) as e:
            r=dict(ok=False,error=str(e)[:400])
        report["checks"].append(dict(name=name,**r))
        print(name,"PASS" if r["ok"] else "FAIL",flush=True)
        if not r["ok"]:print((r.get("stderr") or r.get("error",""))[-2400:],file=sys.stderr)
        return bool(r["ok"])
    try:
        sha=run(["git","-C",str(engine),"rev-parse","HEAD"],10)
        vendor=run(["git","-C",str(engine/"vendor"),"rev-parse","HEAD"],10)
        link=run(["git","-C",str(engine),"ls-tree","HEAD","vendor"],10)
        if not (sha["ok"] and vendor["ok"] and link["ok"] and
                vendor["stdout"].strip() in link["stdout"]):
            raise RuntimeError("Engine gitlink does not match checked-out vendor")
        report["engine_sha"]=sha["stdout"].strip()
        report["vendor_sha"]=vendor["stdout"].strip()
        active=engine/"vendor/encore-active/eden/src"
        # P0 Pokopia/DKB: the shipping TU104 Puller MUST reconstruct
        # the frozen G20 NS1/NS2 owner. Fail if a new vendor revision
        # bypasses the reviewed historical parity, even when shader probes pass.
        check("gpu-g20-owner-parity",
              [sys.executable,"-B",str(engine/"tools/check-maintained-guest-gpu-sync.py")],60)
        # Run the source-extracted Maxwell algebraic folding oracle through the
        # exact gitlink selected above. This also covers the prior AND32
        # witness; the actual game shader output remains NOT TESTED.
        bitwise_oracle=engine/"vendor/tests/fc27_bitwise_or_xor_fold_host.py"
        bitwise_and=engine/"vendor/tests/fc27_bitwise_and_zero_fold_host.py"
        contextual_zero=engine/"vendor/tests/fc27_bindless_zero_mask_host.py"
        wide_cbuf_lane=engine/"vendor/tests/fc27_wide_cbuf_lane_host.py"
        if not (bitwise_oracle.is_file() and bitwise_and.is_file()
                and contextual_zero.is_file() and wide_cbuf_lane.is_file()):
            report["checks"].append(dict(
                name="fc27-selected-bitwise-oracle",ok=False,
                error="selected vendor is missing algebraic fold host witness"))
        else:
            check("fc27-selected-or-xor-source-compile",
                  [sys.executable,"-B",str(bitwise_oracle)],150)
            check("fc27-selected-and-source-compile",
                  [sys.executable,"-B",str(bitwise_and)],150)
            check("fc27-selected-contextual-zero-source-compile",
                  [sys.executable,"-B",str(contextual_zero)],150)
            # The pinned production compiler must reflect the second 32-bit
            # word of a wide CBUF read without losing dynamic-table bounds.
            # Test both correct source and deliberately broken source mutations.
            check("fc27-selected-wide-cbuf-lane-source-compile",
                  [sys.executable,"-B",str(wide_cbuf_lane)],150)
        fixture=out/"native-compute-real.cpp"
        extract(engine,Path(__file__).with_name("native_compute_owner.cpp"),fixture)
        for compiler in ("clang++","g++"):
            if not shutil.which(compiler):raise RuntimeError("Missing "+compiler)
            exe=out/("puller-"+compiler.replace("+","p"))
            flags=["-std=c++20","-O1","-Wall","-Wextra","-Werror",
                   "-UNDEBUG","-fsanitize=undefined","-fno-sanitize-recover=all"]
            if check(compiler+"-puller-compile",
                     [compiler,*flags,"-I"+str(active),str(fixture),"-o",str(exe)],180):
                check(compiler+"-puller-execute",[str(exe)],20)
        # The shader ISA and lowerer come from the shipping vendor, not a
        # duplicated Python model. Run the exact native Ampere->Maxwell
        # C++ test including FSEL.B uniform source and full reviewed ingress.
        shader_files=[
            engine/"tools/ns2/test_ampere_lower_bridge.cpp",
            active/"shader_recompiler/frontend/ampere/probe.cpp",
            active/"shader_recompiler/frontend/ampere/lower_bridge.cpp",
            active/"shader_recompiler/frontend/ampere/maxwell_image.cpp",
        ]
        for compiler in ("clang++","g++"):
            label=compiler.replace("+","p")
            exe=out/("ampere-lower-"+label)
            if check("ampere-lower-"+label+"-compile",
                     [compiler,*flags,"-Wno-unused-parameter",
                      "-I"+str(active),*[str(f) for f in shader_files],
                      "-o",str(exe)],180):
                check("ampere-lower-"+label+"-execute",[str(exe)],45)
        # The real shader test must fail if F16-to-U16 support disappears.
        # Shadow only the active header under a temporary include root;
        # compile and execute the SAME engine C++ witness. Never count a
        # compilation error as evidence of a detected shader regression.
        lower_path=active/"shader_recompiler/frontend/ampere/lower_to_maxwell.h"
        lower_source=lower_path.read_text()
        expected="const bool half_short_trunc = opcode == 0x305 && control == 0x0010e800;"
        counter_name="negative-missing-native-f2i-f16-u16-detected"
        if lower_source.count(expected)!=1:
            report["checks"].append(dict(name=counter_name,ok=False,
                                         error="F2I lowerer owner anchor drift"))
        else:
            shadow=out/"missing-f2i-header/shader_recompiler/frontend/ampere"
            shadow.mkdir(parents=True,exist_ok=True)
            (shadow/"lower_to_maxwell.h").write_text(
                lower_source.replace(expected,"const bool half_short_trunc = false;",1))
            negative_exe=out/"ampere-lower-without-f2i"
            if check("negative-missing-native-f2i-f16-u16-compile",
                     ["g++",*flags,"-Wno-unused-parameter",
                      "-I"+str(out/"missing-f2i-header"),"-I"+str(active),
                      *[str(p) for p in shader_files],"-o",str(negative_exe)],180):
                negative=run([str(negative_exe)],timeout=45,cwd=engine)
                detected=(not negative["ok"] and
                          "NS2 Ampere lowering FAIL: F2I.U16.F16.TRUNC.NTZ" in
                          negative["stderr"])
                report["checks"].append(dict(
                    name=counter_name,ok=detected,expected_failure=True,
                    exit_code=negative["exit_code"],
                    stderr=negative["stderr"][-400:]))
                print(counter_name,"DETECTED" if detected else "MISSED",flush=True)
        # Counterfactuals prove the SAME extracted C++ test would fail on
        # three historical mistakes. Never modify production or accept a
        # compiler error as a valid negative control.
        baseline=fixture.read_text()
        mutations={
            "legacy-4096-batch-limit":(
                "constexpr u32 MaxNativeGpMethodWords = (1u << 13) - 1u;",
                "constexpr u32 MaxNativeGpMethodWords = 4096;"),
            "legacy-narrow-mme-read-window":(
                "constexpr u32 NativeComputeReadRegisterEnd = 0x1000;",
                "constexpr u32 NativeComputeReadRegisterEnd = NativeComputeRegisterEnd;"),
            "rejected-high-register":(
                "NativeComputeRegisterEnd=0xe00;",
                "NativeComputeRegisterEnd=0xcf8;"),
            "wrong-fallback-bank":(
                "            &native_mme_dram, banks->graphics);",
                "            &native_mme_dram, banks->compute);"),
            "reject-split-method":(
                "        native_compute_parameters.insert(native_compute_parameters.end(),",
                "        if (method != native_compute_macro_method &&\n"
                "            method != native_compute_macro_method + 1u)\n"
                "            fail(\"compute MME FIFO continuation method mismatch\");\n"
                "        native_compute_parameters.insert(native_compute_parameters.end(),"),
            "drop-compute-first-cause":(
                "            fail(detail.data());",
                '            fail("compute MME interpreter or register access rejected");'),
            "legacy-compute-mme-upload-owner":(
                "                upload_native(reg, value);",
                "                engine.CallMethod(pusher.system, reg, value, true);"),
            "drop-pcas-mme-register":(
                "                engine.regs.reg_array[reg] = value;\n"
                "                ProcessNativeComputeQmd(pusher, reg, value, subchannel);",
                "                ProcessNativeComputeQmd(pusher, reg, value, subchannel);"),
        }
        for name,(before,after) in mutations.items():
            if baseline.count(before)!=1:
                report["checks"].append(dict(name="negative-"+name,ok=False,
                                              error="mutant anchor drift"))
                continue
            mutant=out/(name+".cpp")
            mutant.write_text(baseline.replace(before,after,1))
            output=out/(name+"-exe")
            if check("negative-"+name+"-compile",
                     ["clang++",*flags,"-I"+str(active),
                      str(mutant),"-o",str(output)],180):
                try:
                    negative=run([str(output)],timeout=20,cwd=engine)
                    fail_detected=not negative["ok"]
                    report["checks"].append(dict(name="negative-"+name+"-detected",
                                                 ok=fail_detected,
                                                 expected_failure=True,
                                                 exit_code=negative["exit_code"],
                                                 stderr=negative["stderr"][-400:]))
                    print("negative-"+name,
                          "DETECTED" if fail_detected else "MISSED",flush=True)
                except (OSError,subprocess.TimeoutExpired) as e:
                    report["checks"].append(dict(name="negative-"+name+"-detected",
                                                 ok=False,error=str(e)[:400]))
        graphics=out/"native-graphics-real.cpp"
        extract_graphics(engine,Path(__file__).with_name("native_graphics_owner.cpp"),graphics)
        graphics_exe=out/"puller-native-3d"
        if check("native-3d-puller-compile",
                 ["g++",*flags,"-I"+str(active),str(graphics),"-o",str(graphics_exe)],180):
            check("native-3d-puller-execute",[str(graphics_exe)],25)
        # The previous real DKB/Pokopia PS5 crash is consistent with the
        # 65,536-method staged MME ceiling. Run the exact newly selected vendor
        # TU104 interpreter + atomic staging owner on a >64K guest-style loop,
        # including a late rejected output and a legacy 64K negative mutant.
        # This remains source/host evidence, NEVER proof of PS5 gameplay.
        staging_budget=engine/"vendor/tests/ns2_mme_staging_budget_host.py"
        if staging_budget.is_file():
            check("native-3d-long-staged-mme-atomic-budget",
                  [sys.executable,"-B",str(staging_budget)],150)
        else:
            report["checks"].append(dict(
                name="native-3d-long-staged-mme-atomic-budget",ok=False,
                error="selected vendor missing bounded MME staging witness"))
        # FC27's black 3D world still has real bindless Phi rejects.
        # Compile the exact production SameHandleExpression and handle-word
        # transform; accept only identities proved for all input bits, and
        # verify that distinct source bits or CBUF indices remain rejected.
        # This is source proof, never an assertion of correct PS5 pixels.
        phi_masks=engine/"vendor/tests/fc27_handle_phi_effective_mask_host.py"
        if phi_masks.is_file():
            check("fc27-selected-phi-effective-mask-equivalence",
                  [sys.executable,"-B",str(phi_masks)],150)
        else:
            report["checks"].append(dict(
                name="fc27-selected-phi-effective-mask-equivalence",ok=False,
                error="selected vendor missing exact effective-mask Phi witness"))
        # The R457 FC27 4.3-second cold-build tail can overlap Vulkan GPU
        # and shader workers. Count actual graphics+compute build completion,
        # even if the FIFO GPU worker steals RunBuild before a queued worker.
        # Test compiled selected C++ and the legacy early-decrement mutant.
        # This is NOT a native PS5 frame-time benchmark.
        first_use_budget=engine/"vendor/tests/ps5_pipeline_first_use_completion_host.py"
        if first_use_budget.is_file():
            check("fc27-selected-first-use-build-accounting",
                  [sys.executable,"-B",str(first_use_budget)],150)
        else:
            report["checks"].append(dict(
                name="fc27-selected-first-use-build-accounting",ok=False,
                error="selected vendor missing exact graphics+compute first-use owner fixture"))
        # A GPU FIFO callback can finish a cold pipeline before the queued
        # shader worker wakes. Replay the exact selected native callbacks
        # after pipeline teardown with AddressSanitizer, including unsafe
        # original callbacks as negative controls. Host-only, not PS5 FPS.
        lifetime_script=engine/"vendor/tests/ps5_pipeline_queued_callback_lifetime_host.py"
        if lifetime_script.is_file():
            check("fc27-selected-queued-pipeline-lifetime-asan",
                  [sys.executable,"-B",str(lifetime_script)],150)
        else:
            report["checks"].append(dict(
                name="fc27-selected-queued-pipeline-lifetime-asan",ok=False,
                error="selected vendor missing post-destruction Vulkan queue oracle"))
        # Host-compile the selected post-console FC27 shader Phi owner, not a
        # hand-transcribed helper. Its identity loops were absent from the
        # vendor embedded in the last PS5 build; no visual success is claimed.
        texture_path=active/"shader_recompiler/ir_opt/texture_pass.cpp"
        texture=texture_path.read_text()
        # The selected owner calls SkipMaskedPhiIdentityAlias before its
        # definition. Extract its actual forward declaration too, exactly
        # as vendor/tests/fc27_phi_select_identity_host.py does.
        phi_start=("const IR::Inst* SkipMaskedPhiIdentityAlias(IR::Value value);\n"
                   "bool IsUnchangedPhiBackedge(IR::Value incoming, const IR::Inst* phi) {")
        phi_end="\nstd::optional<ConstBufferAddr> TryGetConstBuffer("
        if texture.count(phi_start)!=1 or texture[texture.index(phi_start):].count(phi_end)!=1:
            report["checks"].append(dict(name="fc27-native-phi-owner-drift",
                                         ok=False,error="Phi source owner anchor drift"))
        else:
            phi_method=texture.split(phi_start,1)[1].split(phi_end,1)[0]
            phi_method=phi_start+phi_method
            phi_template=Path(__file__).with_name("fc27_phi_backedge.cpp").read_text()
            # This P0 witness must be identical to the validated vendor fixture;
            # otherwise a stale bench can falsely qualify different shader IR.
            assert phi_template == (engine/"vendor/tests/fixtures/fc27_phi_backedge_owner.cpp").read_text(), (
                "P0 Phi oracle drift from selected vendor fixture")
            assert phi_template.count("__PRODUCTION_PHI_BACKEDGE__")==1
            phi_real=phi_template.replace("__PRODUCTION_PHI_BACKEDGE__",phi_method)
            phi_src=out/"fc27-phi-native.cpp"
            phi_src.write_text(phi_real)
            phi_exe=out/"fc27-phi-native"
            if check("fc27-native-phi-compile",
                     ["g++",*flags,"-o",str(phi_exe),str(phi_src)],90):
                check("fc27-native-phi-execute",[str(phi_exe)],10)
            # A synthetic regression must fail *because* a proven
            # invariant was discarded; an unrelated exit proves nothing.
            real_arm="if (source == phi) return true;"
            if phi_real.count(real_arm)!=1:
                report["checks"].append(dict(name="negative-fc27-phi-regression",
                                             ok=False,error="phi invariant anchor drift"))
            else:
                bad_src=out/"fc27-phi-neg.cpp"
                bad_src.write_text(phi_real.replace(real_arm,
                                                       "if (source == phi) return false;",1))
                bad_exe=out/"fc27-phi-neg"
                if check("negative-fc27-phi-compile",
                         ["g++",*flags,"-o",str(bad_exe),str(bad_src)],90):
                    bad=run([str(bad_exe)],timeout=10,cwd=engine)
                    detected=bad["exit_code"]==17 and (
                        "P0_FC27_PHI_INVARIANT_REGRESSION" in bad["stderr"])
                    report["checks"].append(dict(
                        name="negative-fc27-phi-regression",
                        ok=detected,expected_failure=True,
                        exit_code=bad["exit_code"],stderr=bad["stderr"][-400:]))
                    print("negative-fc27-phi",
                          "DETECTED" if detected else "MISSED",flush=True)
            # Counterfactual of the new FC27 repair: remove only the
            # branch-identical SelectU32 case from the ACTUAL extracted
            # function. The changing-arm negatives in the fixture must still
            # pass while the lost neutral loop identity yields exit 17.
            select_start="        case IR::Opcode::SelectU32: {"
            select_end="        case IR::Opcode::IMul32:"
            if phi_real.count(select_start)!=1:
                report["checks"].append(dict(
                    name="negative-fc27-select-phi-regression",ok=False,
                    error="selected source missing exact SelectU32 backedge case"))
            else:
                start=phi_real.index(select_start)
                stop=phi_real.index(select_end,start)
                bad_select=out/"fc27-select-phi-neg.cpp"
                bad_select.write_text(phi_real[:start]+phi_real[stop:])
                bad_exe=out/"fc27-select-phi-neg"
                if check("negative-fc27-select-phi-compile",
                         ["g++",*flags,"-o",str(bad_exe),str(bad_select)],90):
                    bad=run([str(bad_exe)],timeout=10,cwd=engine)
                    detected=bad["exit_code"]==17 and (
                        "P0_FC27_PHI_INVARIANT_REGRESSION" in bad["stderr"])
                    report["checks"].append(dict(
                        name="negative-fc27-select-phi-regression",
                        ok=detected,expected_failure=True,
                        exit_code=bad["exit_code"],stderr=bad["stderr"][-400:]))
                    print("negative-fc27-select-phi",
                          "DETECTED" if detected else "MISSED",flush=True)
        # Counterfactual: restore the historical NS1 Maxwell method
        # routing only for macro-emitted native C797 uploads.
        real_graphics=graphics.read_text()
        correct_owner="                upload_native(addr, value);"
        legacy_owner="                write_native_register(addr, value, true);"
        if real_graphics.count(correct_owner)!=1:
            report["checks"].append(dict(name="negative-legacy-3d-mme-upload-detected",
                                         ok=False,error="native owner anchor drift"))
        else:
            mutant=out/"legacy-3d-mme-upload.cpp"
            mutant.write_text(real_graphics.replace(correct_owner,legacy_owner,1))
            negative_exe=out/"legacy-3d-mme-upload"
            if check("negative-legacy-3d-mme-upload-compile",
                     ["g++",*flags,"-I"+str(active),str(mutant),"-o",str(negative_exe)],180):
                try:
                    negative=run([str(negative_exe)],timeout=25,cwd=engine)
                    fail_detected=not negative["ok"]
                    report["checks"].append(dict(
                        name="negative-legacy-3d-mme-upload-detected",
                        ok=fail_detected, expected_failure=True,
                        exit_code=negative["exit_code"],
                        stderr=negative["stderr"][-400:]))
                    print("negative-legacy-3d-mme-upload",
                          "DETECTED" if fail_detected else "MISSED",flush=True)
                except (OSError,subprocess.TimeoutExpired) as e:
                    report["checks"].append(dict(
                        name="negative-legacy-3d-mme-upload-detected",
                        ok=False,error=str(e)[:400]))
        # Pokopia/DKB both failed with "unsupported emitted method"; the
        # same string was formerly used for a failed guest DMA read.
        # Removing the precise DMA cause MUST fail the real graphics
        # program's unmapped-GMMU assertion, not just a source grep.
        first_dma_cause=(
            '                         : native_dma_rejection\\n'
            '                               ? std::string_view{native_dma_rejection}\\n'
            '                         : outcome.error.empty()'
        ).replace('\\n','\n')
        if real_graphics.count(first_dma_cause)!=1:
            report["checks"].append(dict(
                name="negative-mme-dma-cause-detected",ok=False,
                error="first native MME DMA cause anchor drift"))
        else:
            mutant=out/"mme-mislabel-dma-as-method.cpp"
            mutant.write_text(real_graphics.replace(
                first_dma_cause,'                         : outcome.error.empty()',1))
            negative_exe=out/"mme-mislabel-dma-as-method"
            if check("negative-mme-dma-cause-compile",
                     ["g++",*flags,"-I"+str(active),
                      str(mutant),"-o",str(negative_exe)],180):
                try:
                    negative=run([str(negative_exe)],timeout=25,cwd=engine)
                    fail_detected=(not negative["ok"] and
                                  "P0_DMA_CAUSE_MISCLASSIFIED"
                                  in negative["stderr"])
                    report["checks"].append(dict(
                        name="negative-mme-dma-cause-detected",
                        ok=fail_detected, expected_failure=True,
                        exit_code=negative["exit_code"],
                        stderr=negative["stderr"][-400:]))
                    print("negative-mme-dma-cause",
                          "DETECTED" if fail_detected else "MISSED",
                          "exit="+str(negative["exit_code"]),
                          "detail="+negative["stderr"][-360:].replace("\\n"," | "),
                          flush=True)
                except (OSError,subprocess.TimeoutExpired) as e:
                    report["checks"].append(dict(
                        name="negative-mme-dma-cause-detected",
                        ok=False,error=str(e)[:400]))
        # Counterfactual for the P0 FIFOED regression: the old C797
        # shared the 4096-word trigger argument limit with all DMA appends.
        # An MME call carrying even one parameter and a 4096-word DMA
        # then failed before producing its first guest draw.
        fifo_guard=(
            '                     words > Tegra::NativeAmpereMacroState::MaxDynamicFifo - fifo.size()'
        )
        fifo_old='                     words > Tegra::NativeAmpereMacroState::MaxFifo - fifo.size()'
        if real_graphics.count(fifo_guard)!=1:
            report["checks"].append(dict(
                name="negative-mme-fifoed-4096-regression",ok=False,
                error="native FIFOED bound owner drift"))
        else:
            mutant=out/"mme-fifoed-old-total-cap.cpp"
            mutant.write_text(real_graphics.replace(fifo_guard,fifo_old,1))
            negative_exe=out/"mme-fifoed-old-total-cap"
            if check("negative-mme-fifoed-4096-compile",
                     ["g++",*flags,"-I"+str(active),
                      str(mutant),"-o",str(negative_exe)],180):
                try:
                    negative=run([str(negative_exe)],timeout=25,cwd=engine)
                    fail_detected=(not negative["ok"] and
                                  "P0_FIFOED_4096_REGRESSION" in negative["stderr"])
                    report["checks"].append(dict(
                        name="negative-mme-fifoed-4096-regression",
                        ok=fail_detected, expected_failure=True,
                        exit_code=negative["exit_code"],
                        stderr=negative["stderr"][-400:]))
                    print("negative-mme-fifoed-4096",
                          "DETECTED" if fail_detected else "MISSED",
                          "exit="+str(negative["exit_code"]),
                          "detail="+negative["stderr"][-360:].replace("\\n"," | "),
                          flush=True)
                except (OSError,subprocess.TimeoutExpired) as e:
                    report["checks"].append(dict(
                        name="negative-mme-fifoed-4096-regression",
                        ok=False,error=str(e)[:400]))
        # Counterfactual: remove the upstream-required visible cursor
        # advancement from the ACTUAL native TU104 code-upload method.
        # The updated P0 owner asserts exact post-upload cursor values,
        # so the old PushCode-only implementation must fail execution,
        # not merely fail compilation or a static string check.
        stable_code_upload="""            if (!native_3d->PushCodeAndAdvanceGuestCursor(
                    value, engine.regs.reg_array[MAXWELL3D_REG_INDEX(load_mme.instruction_ptr)]))
                fail("native MME upload outside code RAM");"""
        old_code_upload="""            if (!native_3d->PushCode(value))
                fail("native MME upload outside code RAM");"""
        if real_graphics.count(stable_code_upload)!=1:
            report["checks"].append(dict(
                name="negative-visible-mme-code-cursor-detected",ok=False,
                error="native MME code cursor anchor drift"))
        else:
            mutant=out/"visible-mme-code-cursor.cpp"
            mutant.write_text(real_graphics.replace(
                stable_code_upload,old_code_upload,1))
            negative_exe=out/"visible-mme-code-cursor"
            if check("negative-visible-mme-code-cursor-compile",
                     ["g++",*flags,"-I"+str(active),str(mutant),"-o",str(negative_exe)],180):
                try:
                    negative=run([str(negative_exe)],timeout=25,cwd=engine)
                    fail_detected=(not negative["ok"] and
                                   "P0_NATIVE_MME_REPEATED_POINTER" in negative["stderr"])
                    report["checks"].append(dict(
                        name="negative-visible-mme-code-cursor-detected",
                        ok=fail_detected, expected_failure=True,
                        exit_code=negative["exit_code"],
                        stderr=negative["stderr"][-400:]))
                    print("negative-visible-mme-code-cursor",
                          "DETECTED" if fail_detected else "MISSED",flush=True)
                except (OSError,subprocess.TimeoutExpired) as e:
                    report["checks"].append(dict(
                        name="negative-visible-mme-code-cursor-detected",
                        ok=False,error=str(e)[:400]))
        exe=out/"mme-turing"
        if check("mme-turing-compile",["g++","-std=c++20","-O1","-Wall",
                   "-Wextra","-Werror","-UNDEBUG","-fsanitize=undefined",
                   "-fno-sanitize-recover=all","-I"+str(active),
                   str(engine/"tools/ns2/test_ampere_turing_macro.cpp"),
                   "-o",str(exe)],180):
            if check("mme-turing-execute",[str(exe)],25):
                # Negative control for the actual Pokopia/DKB MME owner:
                # old code stored the code-upload cursor per GPU channel,
                # although Lichii's NativeMacroContext shares that cursor.
                # Compile the SAME real C++ witness against just the one
                # mutated production header. A compiler failure is not proof.
                state_path=active/"video_core/native_ampere_macro_state.h"
                state_source=state_path.read_text()
                cursor="bank->write_offset"
                private_member="    Word position_pointer{};\n    std::shared_ptr<CodeBank> bank;"
                if state_source.count(cursor)<4 or state_source.count(private_member)!=1:
                    report["checks"].append(dict(
                        name="negative-private-mme-cursor-detected",ok=False,
                        error="native MME code cursor owner drift"))
                else:
                    mutant_root=out/"mme-private-cursor-include"
                    mutant_header=mutant_root/"video_core/native_ampere_macro_state.h"
                    mutant_header.parent.mkdir(parents=True,exist_ok=True)
                    mutant_source=state_source.replace(cursor,"write_offset").replace(
                        private_member,
                        "    std::size_t write_offset{};\n"+private_member,1)
                    mutant_header.write_text(mutant_source)
                    negative_exe=out/"mme-turing-private-cursor"
                    if check("negative-private-mme-cursor-compile",
                             ["g++","-std=c++20","-O1","-Wall",
                              "-Wextra","-Werror","-UNDEBUG",
                              "-fsanitize=undefined","-fno-sanitize-recover=all",
                              "-I"+str(mutant_root),"-I"+str(active),
                              str(engine/"tools/ns2/test_ampere_turing_macro.cpp"),
                              "-o",str(negative_exe)],180):
                        try:
                            negative=run([str(negative_exe)],timeout=25,cwd=engine)
                            detected=(not negative["ok"] and
                                      "UploadedWords()==default_program.size()" in negative["stderr"])
                            report["checks"].append(dict(
                                name="negative-private-mme-cursor-detected",
                                ok=detected, expected_failure=True,
                                exit_code=negative["exit_code"],
                                stderr=negative["stderr"][-400:]))
                            print("negative-private-mme-cursor",
                                  "DETECTED" if detected else "MISSED",flush=True)
                        except (OSError,subprocess.TimeoutExpired) as e:
                            report["checks"].append(dict(
                                name="negative-private-mme-cursor-detected",
                                ok=False,error=str(e)[:400]))
        # Bounded Kepler history is a P1/OOM contract. Exercise actual C++
        # compiled with two compilers, plus mutants that remove both guards.
        kepler=out/"kepler-native-uploads.cpp"
        extract_kepler_uploads(engine,Path(__file__).with_name("native_kepler_upload_owner.cpp"),kepler)
        for compiler in ("clang++","g++"):
            name=compiler.replace("+","p")
            exe=out/("kepler-upload-"+name)
            if check("kepler-upload-"+name+"-compile",
                     [compiler,*flags,str(kepler),"-o",str(exe)],180):
                check("kepler-upload-"+name+"-execute",[str(exe)],20)
        case=kepler.read_text()
        for name, old, new in (
                ("unbounded-history",
                 "if (uploads.size() >= MaxPendingUploads)", "if (false)"),
                ("missing-native-retire",
                 "void RetireNativeUploads() noexcept { uploads.clear(); }",
                 "void RetireNativeUploads() noexcept {}")):
            if case.count(old)!=1:
                report["checks"].append(dict(name="negative-"+name+"-detected",
                                             ok=False,error="native Kepler mutant anchor drift"))
                continue
            mutant=out/(name+".cpp")
            mutant.write_text(case.replace(old,new,1))
            exe=out/(name+"-exec")
            if check("negative-"+name+"-compile",
                     ["g++",*flags,str(mutant),"-o",str(exe)],180):
                negative=run([str(exe)],timeout=20,cwd=engine)
                detected=not negative["ok"] and "Assertion" in negative["stderr"]
                report["checks"].append(dict(name="negative-"+name+"-detected",
                                             ok=detected,expected_failure=True,
                                             exit_code=negative["exit_code"],
                                             stderr=negative["stderr"][-400:]))
                print("negative-"+name,"DETECTED" if detected else "MISSED",flush=True)
        # Compile the exact production A64 decoder on two host compilers.
        # The guest fault path is PS5-only and is checked for its one-shot,
        # mapped 4-byte read by the maintained engine's recovery source gate.
        for compiler in ("clang++","g++"):
            label=compiler.replace("+","p")
            target=out/("mkw-callsite-"+label)
            if check("mkw-callsite-"+label+"-compile",
                     [compiler,*flags,"-I"+str(active),
                      str(Path(__file__).with_name("mkw_callsite_owner.cpp")),
                      "-o",str(target)],180):
                check("mkw-callsite-"+label+"-execute",[str(target)],20)
        # First observable NV Maxwell/Ampere CBUF owner: preserve
        # complete in-bounds words, clip the overflowing tail, and still
        # advance the guest cursor by the full submitted word count.
        cbuf=out/"maxwell-cbuf-real.cpp"
        extract_cbuf(engine,Path(__file__).with_name("native_cbuf_owner.cpp"),cbuf)
        for compiler in ("clang++","g++"):
            exe=out/("maxwell-cbuf-"+compiler.replace("+","p"))
            if check("maxwell-cbuf-"+compiler.replace("+","p")+"-compile",
                     [compiler,*flags,str(cbuf),"-o",str(exe)],180):
                check("maxwell-cbuf-"+compiler.replace("+","p")+"-execute",[str(exe)],20)
        # Counterfactual: restore unbounded writing while preserving the
        # cursor advance. This must compile and fail the real memory owner.
        original_cbuf=cbuf.read_text()
        bounded="const size_t write_size = (std::min)(copy_size, room / sizeof(u32) * sizeof(u32));"
        unbounded="const size_t write_size = (std::max)(copy_size, room / sizeof(u32) * sizeof(u32));"
        if original_cbuf.count(bounded) != 1:
            report["checks"].append(dict(name="negative-cbuf-unbounded-detected",
                                         ok=False,error="production bounds anchor drift"))
        else:
            mutant=out/"cbuf-unbounded.cpp"
            mutant.write_text(original_cbuf.replace(bounded,unbounded,1))
            mutant_exe=out/"cbuf-unbounded"
            if check("negative-cbuf-unbounded-compile",
                     ["clang++",*flags,str(mutant),"-o",str(mutant_exe)],180):
                try:
                    negative=run([str(mutant_exe)],timeout=20,cwd=engine)
                    fail_detected=not negative["ok"]
                    report["checks"].append(dict(
                        name="negative-cbuf-unbounded-detected",
                        ok=fail_detected, expected_failure=True,
                        exit_code=negative["exit_code"],
                        stderr=negative["stderr"][-400:]))
                    print("negative-cbuf-unbounded",
                          "DETECTED" if fail_detected else "MISSED",flush=True)
                except (OSError,subprocess.TimeoutExpired) as e:
                    report["checks"].append(dict(
                        name="negative-cbuf-unbounded-detected",
                        ok=False,error=str(e)[:400]))
        # P0 graphics target correctness: compile the actual PS5-selected
        # multi-RT clear fragment and reject the old scalar output mutant.
        # This is SPIR-V interface coverage, NOT FC27 gameplay/PS5 pixels.
        check("fc27-masked-clear-spirv",
              ["python3","-B",str(Path(__file__).with_name("masked_clear_spirv_owner.py")),
               "--engine",str(engine)],180)
        # P0 NS1 macro bind position RAM: replay the REAL 128-entry owner,
        # not a pseudocode model. A source-only green check is insufficient.
        macro_bind=out/"maxwell-macro-bind-real.cpp"
        extract_macro_bind(engine,Path(__file__).with_name(
            "native_macro_bind_owner.cpp"),macro_bind)
        for compiler in ("clang++","g++"):
            label=compiler.replace("+","p")
            exe=out/("maxwell-macro-bind-"+label)
            if check("maxwell-macro-bind-"+label+"-compile",
                     [compiler,*flags,"-D_GLIBCXX_ASSERTIONS",
                      str(macro_bind),"-o",str(exe)],180):
                check("maxwell-macro-bind-"+label+"-execute",[str(exe)],20)
        # Reintroduce the old unchecked operator[] into the same shipping
        # method. Libstdc++ bounds assertions must reject this mutation;
        # compilation failure alone does not count as detection.
        original_macro=macro_bind.read_text()
        guarded="if (index < macro_positions.size()) {\n        macro_positions[index] = data;\n    }"
        unchecked="macro_positions[index] = data;"
        if original_macro.count(guarded)!=1:
            report["checks"].append(dict(
                name="negative-macro-bind-out-of-bounds-detected",ok=False,
                error="native Maxwell bind guard anchor drift"))
        else:
            mutant=out/"maxwell-macro-bind-unguarded.cpp"
            mutant.write_text(original_macro.replace(guarded,unchecked,1))
            output=out/"maxwell-macro-bind-unguarded"
            if check("negative-macro-bind-unguarded-compile",
                     ["g++",*flags,"-D_GLIBCXX_ASSERTIONS",
                      str(mutant),"-o",str(output)],180):
                try:
                    negative=run([str(output)],timeout=20,cwd=engine)
                    detected=(not negative["ok"] and
                              ("Assertion" in negative["stderr"] or
                               "assertion" in negative["stderr"]))
                    report["checks"].append(dict(
                        name="negative-macro-bind-out-of-bounds-detected",
                        ok=detected,expected_failure=True,
                        exit_code=negative["exit_code"],
                        stderr=negative["stderr"][-400:]))
                    print("negative-macro-bind-unguarded",
                          "DETECTED" if detected else "MISSED",flush=True)
                except (OSError,subprocess.TimeoutExpired) as e:
                    report["checks"].append(dict(
                        name="negative-macro-bind-out-of-bounds-detected",
                        ok=False,error=str(e)[:400]))
        # Indexed-indirect P1: compile Encore's exact Maxwell3D runtime
        # estimator under both compilers. This covers vertex pulling (no
        # enabled classic vertex streams) and element-vs-byte caps. Keep
        # Sonic Frontiers/Civ VII upstream symptoms distinct from FC27 proof.
        index_owner=out/"maxwell-index-estimate-real.cpp"
        extract_index_estimate(engine,Path(__file__).with_name(
            "native_index_estimate_owner.cpp"),index_owner)
        for compiler in ("clang++","g++"):
            label=compiler.replace("+","p")
            exe=out/("maxwell-index-"+label)
            if check("maxwell-index-"+label+"-compile",
                     [compiler,*flags,str(index_owner),"-o",str(exe)],180):
                check("maxwell-index-"+label+"-execute",[str(exe)],20)
        index_cpp=index_owner.read_text()
        index_mutations={
            "zero-vertex-index-cap":(
                "const u64 vertex_cap = max_vertices ? u64{max_vertices} * 4ULL : index_range;",
                "const u64 vertex_cap = u64{max_vertices} * 4ULL;"),
            "byte-unit-index-cap":(
                "const u64 index_range = address_size / byte_size;",
                "const u64 index_range = address_size;"),
        }
        for name,(before,after) in index_mutations.items():
            label="negative-"+name+"-detected"
            if index_cpp.count(before)!=1:
                report["checks"].append(dict(name=label,ok=False,
                                              error="index estimator anchor drift"))
                continue
            mutant=out/(name+".cpp")
            mutant.write_text(index_cpp.replace(before,after,1))
            output=out/(name+"-exe")
            if check("negative-"+name+"-compile",
                     ["g++",*flags,str(mutant),"-o",str(output)],180):
                negative=run([str(output)],timeout=20,cwd=engine)
                detected=not negative["ok"]
                report["checks"].append(dict(
                    name=label,ok=detected,expected_failure=True,
                    exit_code=negative["exit_code"],stderr=negative["stderr"][-400:]))
                print(label,"DETECTED" if detected else "MISSED",flush=True)
        # Cross the post-MME boundary: actual Puller QMD3 + semaphore
        # ownership extracted from the shipping C++, real host vkCmdDispatch
        # and VkFence into a second guest channel. The shader and GMMU
        # adapters remain mocked and MUST NOT count as NS2 gameplay.
        check("ns2-qmd3-host-vulkan-fence",
              ["python3","-B",str(engine/"tools/ns2/check_native_qmd3_joined_vulkan_host.py")],240)
        # Native graphics: real ISA probe -> physical AL2P/ALD/AST lowering.
        # Reject unknown addressing modes rather than hiding shader failures.
        check("ns2-ampere-physical-attributes",
              ["python3","-B",str(engine/"tools/ns2/check_ampere_physical_attributes_host.py")],180)
        for name,script in [
           ("mkw-a64-compile","tools/check-native-a64-default-phases-host.py"),
           ("mkw-fault-boundary","tools/check-ps5-guest-fault-recovery.py"),
           ("fc27-shader-retry","tools/check-ps5-f07-bounded-failed-shader-retry-host.py"),
           ("fc27-compute-retry","tools/check-ps5-f07-bounded-failed-compute-retry-host.py"),
           ("fc27-cold-stall-timing","tools/check-ps5-f07-cold-stalls-host.py"),
           ("fc27-keyed-failures","tools/check-ps5-cold-shader-miss-analysis-host.py"),
           ("fc27-keyed-stages","tools/check-ps5-f07-keyed-shader-stages-host.py")
        ]:
            check(name,["python3","-B",str(engine/script)],180)
    except Exception as e:
        report["checks"].append(dict(name="setup",ok=False,error=str(e)[:800]))
    finally:
        # A green host owner is not a game boot. Explicit per-title frontiers
        # prevent aggregate PASS from accidentally grading MKW/FC27 gameplay.
        by_name={check["name"]:check for check in report["checks"]}
        native_mme=(
            "clang++-puller-execute","g++-puller-execute",
            "mme-turing-execute",
            "negative-private-mme-cursor-detected",
            "negative-legacy-4096-batch-limit-detected",
            "negative-legacy-compute-mme-upload-owner-detected",
            "negative-rejected-high-register-detected",
            "negative-legacy-narrow-mme-read-window-detected",
            "negative-wrong-fallback-bank-detected",
            "negative-reject-split-method-detected",
            "negative-drop-compute-first-cause-detected",
            "ns2-qmd3-host-vulkan-fence",
            "ns2-ampere-physical-attributes",
            "native-3d-puller-execute",
            "negative-legacy-3d-mme-upload-detected",
            "negative-visible-mme-code-cursor-detected",
        )
        cbuf_owner=("maxwell-cbuf-clangpp-execute","maxwell-cbuf-gpp-execute",
                    "negative-cbuf-unbounded-detected")
        index_owner=("maxwell-index-clangpp-execute",
                     "maxwell-index-gpp-execute",
                     "negative-zero-vertex-index-cap-detected",
                     "negative-byte-unit-index-cap-detected")
        macro_bind_owner=(
            "maxwell-macro-bind-clangpp-execute",
            "maxwell-macro-bind-gpp-execute",
            "negative-macro-bind-out-of-bounds-detected")
        owners={
            "pokopia":native_mme+cbuf_owner+index_owner,
            "dkb":native_mme+cbuf_owner+index_owner,
            "mkw":("mkw-a64-compile","mkw-fault-boundary",
                   "mkw-callsite-clangpp-execute","mkw-callsite-gpp-execute"),
            "fc27":("fc27-shader-retry","fc27-compute-retry",
                    "fc27-selected-phi-effective-mask-equivalence",
                    "fc27-selected-first-use-build-accounting",
                    "fc27-selected-queued-pipeline-lifetime-asan",
                    "fc27-selected-or-xor-source-compile",
                    "fc27-selected-and-source-compile",
                    "fc27-selected-contextual-zero-source-compile",
                    "fc27-selected-wide-cbuf-lane-source-compile",
                    "fc27-cold-stall-timing","fc27-keyed-failures",
                    "fc27-keyed-stages","fc27-masked-clear-spirv")+cbuf_owner+index_owner+macro_bind_owner,
            "za":(),
        }
        next_guest={
            "pokopia":"guest_mme_no_fatal_then_guest_image",
            "dkb":"guest_mme_no_fatal_then_guest_image",
            "mkw":"guest_thread_pc_not_0x4_then_guest_image",
            "fc27":"translated_world_shaders_then_scene_outside_hud",
            "za":"guest_frametimes_p95_p99_and_playback",
        }
        for title,required in owners.items():
            completed=[name for name in required if by_name.get(name,{}).get("ok") is True]
            failed=[name for name in required if by_name.get(name,{}).get("ok") is False]
            missing=[name for name in required if name not in by_name]
            evidence=("NOT_TESTED" if not required else
                      "HOST_OWNER_FAIL" if failed else
                      "HOST_OWNER_INCOMPLETE" if missing else
                      "HOST_COMPONENTS_PASS_NOT_GAMEPLAY")
            report["game_frontiers"][title].update({
                "host_evidence":evidence,
                "host_required":list(required),
                "host_passed":completed,
                "host_failed":failed,
                "host_missing":missing,
                "next_guest_milestone":next_guest[title],
            })
            print("P0_TITLE_FRONTIER",title,"host="+evidence,
                  "guest=NOT_TESTED","next="+next_guest[title],flush=True)
        report["status"]="PASS" if report["checks"] and all(c["ok"] for c in report["checks"]) else "FAIL"
        (out/"host-checks.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
        print("P0_HOST_CHECKS",report["status"],"PS5_GAMEPLAY=NOT_TESTED",flush=True)
    return 0 if report["status"]=="PASS" else 1

if __name__=="__main__":
    sys.exit(main())
