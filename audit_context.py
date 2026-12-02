#!/usr/bin/env python3
"""Locate source anchors in the actual checked-out revisions, without changing them."""
import argparse
import json
from pathlib import Path

# Navigation anchors, not assumptions that the lines are defective.
ANCHORS = {
    "nso-zbic-owner": [
        ("engine","tools/check-maintained-nso.py","assert expected.encode(\"utf-8\") == maintained.read_bytes()"),
        ("vendor","encore-active/eden/src/core/loader/nso.cpp","PreflightNso(header_bytes"),
        ("vendor","encore-active/eden/src/core/loader/nso.cpp","DecompressDataZBIC("),
    ],
    "ns2-qmd-deferred-fence": [
        ("engine","tools/ns2/check_native_qmd_deferred_fence_host.py",'assert body.count(token) == 1, token'),
        ("vendor","encore-active/eden/src/video_core/engines/puller.cpp","The deferred fence may execute after a sparse GMMU unmap."),
        ("vendor","encore-active/eden/src/video_core/engines/puller.cpp","Eden::RecordGpuFailure(failure);"),
    ],
    "ns2-qmd-vulkan-compute": [
        ("engine","tools/ns2/check_native_qmd3_joined_vulkan_host.py",'assert "pusher.rasterizer->DispatchNativeCompute(*launch)"'),
        ("vendor","encore-active/eden/src/video_core/engines/puller.cpp","struct NativeSemaphoreReleaseLease {"),
        ("vendor","encore-active/eden/src/video_core/engines/puller.cpp","void Puller::ProcessNativeComputeQmdAt("),
        ("vendor","encore-active/eden/src/video_core/rasterizer_interface.h","virtual bool SignalNativeFence("),
    ],
    "ns2-ampere-vulkan-semaphore": [
        ("engine","tools/ns2/check_native_ampere_sem_real_vulkan_host.py","class NativeGpuChannelRegistry"),
        ("vendor","encore-active/eden/src/video_core/engines/puller.cpp","bool Puller::PendingNativeAcquireHasGpuProducer("),
        ("vendor","encore-active/eden/src/video_core/dma_pusher.h","void NoteNativeAcquireResolved("),
        ("vendor","encore-active/eden/src/video_core/dma_pusher.h","void FailNativeSubmission("),
    ],
    "ns2-kprocess-owner": [
        ("engine","tools/ns2/ps5_kprocess_postload_receipt.py","assert observed == REVIEWED_BLOB"),
        ("engine","tools/ns2/check_process_run_owner.py","normalize_process_receipt(SRC.read_text())"),
        ("vendor","encore-active/eden/src/core/hle/service/os/process.cpp","if (m_process && m_process->IsSwitch2())"),
        ("vendor","encore-active/eden/src/core/hle/service/os/process.cpp","Kernel::KProcess::Register(m_system.Kernel(), process);"),
    ],
    "ns1-2048": [
        ("vendor","encore-active/eden/src/core/loader/loader.cpp","IdentifyFileLoader<AppLoader_NRO>"),
        ("vendor","encore-active/eden/src/core/loader/nro.cpp","AppLoader_NRO::Load(Kernel::KProcess&"),
    ],
    "ns2-nces": [
        ("vendor","encore-active/eden/src/core/loader/nro.cpp","NROs always have a 39-bit address space."),
        ("vendor","encore-active/eden/src/core/loader/nro.cpp","AppLoader_NRO::ReadRomFS("),
    ],
}

for game in ("ns1-2048","ns1-space-nx","ns1-clanbomber","ns2-nces","ns2-cavestory","ns2-doom"):
    ANCHORS[game+"-input"]=[("vendor","encore-active/eden/src/core/loader/nro.cpp","FileType AppLoader_NRO::IdentifyType("),("vendor","encore-active/eden/src/core/loader/nro.cpp","nro_header.magic == Common::MakeMagic(")]

# Additional reviewed witnesses: their navigation anchors live with the case manifest.
for item in json.loads(Path(__file__).with_name("cases.json").read_text()):
    if item.get("anchors"):
        ANCHORS[item["id"]]=[tuple(a) for a in item["anchors"]]

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--engine",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    roots={"engine":a.engine,"vendor":a.engine/"vendor"}
    result={}
    for case, anchors in ANCHORS.items():
        result[case]=[]
        for owner, path, needle in anchors:
            try:
                lines=(roots[owner]/path).read_text().splitlines()
            except (OSError, UnicodeError):
                continue
            hits=[i for i,line in enumerate(lines) if needle in line]
            for i in hits[:3]:
                start=max(0,i-2)
                end=min(len(lines),i+4)
                result[case].append({"owner":owner,"path":path,"line":i+1,
                    "code":"\n".join(f"{n+1}: {lines[n][:500]}" for n in range(start,end))})
    a.output.parent.mkdir(parents=True,exist_ok=True)
    a.output.write_text(json.dumps(result,indent=2)+"\n")
if __name__=="__main__":
    main()
