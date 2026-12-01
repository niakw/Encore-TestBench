# Verified failure review — 2026-12-01 UTC

Engine b44876d5ec5c4b58282cc3067e248cabcf7ca447; vendor b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf.

| Suite | Result | CI |
|---|---|---|
| Host | 16/20 | [46765210609](https://github.com/niakw/Encore-TestBench/actions/runs/46765210609) |
| Guest | build FAIL, 0 guest cases | [46765851356](https://github.com/niakw/Encore-TestBench/actions/runs/46765851356) |
| RADV source | 5/5, driver build not requested | [46765210597](https://github.com/niakw/Encore-TestBench/actions/runs/46765210597) |

## P0: Linux host build — mixed source/header ABI

- [Original uuid.cpp:211](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/sources/eden/src/common/uuid.cpp#L211): `UUID UUID::MakeRFC4122V5(std::span<u8, 20> sha1)`. Compiler: out-of-line definition does not match declaration.
- [Maintained uuid.h:107](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/common/uuid.h#L107): `static UUID MakeRFC4122V5(std::span<u8, 16> sha1)`.
- [Original cpu_features.cpp:247](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/sources/eden/src/common/cpu_features.cpp#L247): initializer `rdtsc_ns_factor` does not name a member; [line 294](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/sources/eden/src/common/cpu_features.cpp#L294): use of undeclared identifier. [Maintained header](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/common/cpu_features.h) has no such member.
- CMake source-selection areas: [UUID](https://github.com/niakw/ProsperoEden-Encore/blob/b44876d5ec5c4b58282cc3067e248cabcf7ca447/headless/CMakeLists.txt#L1437-L1452), [clock](https://github.com/niakw/ProsperoEden-Encore/blob/b44876d5ec5c4b58282cc3067e248cabcf7ca447/headless/CMakeLists.txt#L1628-L1645).

Actual compilation failure. Likely mixed source/header selection; confirm include resolution, pair compatible source and header owners. No guest execution occurred.

## P1: NSO/ZBIC parity

[check-maintained-nso.py:30](https://github.com/niakw/ProsperoEden-Encore/blob/b44876d5ec5c4b58282cc3067e248cabcf7ca447/tools/check-maintained-nso.py#L30): `assert derived.read_bytes() == maintained.read_bytes(), "G15: byte parity changed"`.

Actual AssertionError; [maintained NSO loader](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/core/loader/nso.cpp) diverges from retired generator. Compare intentional changes; retain decoding and bounds coverage. Not proof of a decompression bug.

## P1: Deferred QMD fence

[check_native_qmd_deferred_fence_host.py:23](https://github.com/niakw/ProsperoEden-Encore/blob/b44876d5ec5c4b58282cc3067e248cabcf7ca447/tools/ns2/check_native_qmd_deferred_fence_host.py#L23): `assert body.count("Eden::RecordGpuFailure(std::current_exception());") == 1`. Called at line 28; extraction anchor [puller.cpp:1373](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/video_core/engines/puller.cpp#L1373). Failed before compiling witness. Review current callback and error propagation semantics.

## P1: Ampere semaphore Vulkan harness

Generated owner.cpp:312:14: out-of-line definition of PendingNativeAcquireHasGpuProducer does not match any declaration in Puller. Actual owner [puller.cpp:501](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/video_core/engines/puller.cpp#L501). Other missing fixture interfaces: NativeGpuProcessRegistry, ProcessTicket, DmaPusher::system, FailNativeSubmission, NoteNativeAcquireResolved. Harness ABI is stale; reconcile without dropping production fault coverage. No Vulkan execution occurred.

## P1: QMD3 compute Vulkan

[check_native_qmd3_joined_vulkan_host.py:35](https://github.com/niakw/ProsperoEden-Encore/blob/b44876d5ec5c4b58282cc3067e248cabcf7ca447/tools/ns2/check_native_qmd3_joined_vulkan_host.py#L35): `assert "pusher.rasterizer->SignalFence(" in qmd_dispatch`. Current [ProcessNativeComputeQmdAt](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/video_core/engines/puller.cpp#L1502) must be reviewed against the current completion owner. Assertion fails before actual dispatch. Do not equate this with a physical GPU failure.

## Limits

No physical PS5 test, no first-frame proof, no NS2 guest execution. Generated or staged source lines must not be presented as verified production lines without mapping.
