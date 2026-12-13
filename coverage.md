# Coverage contract

## FC27 SelectU32 / Phi loop — verified P0 host receipt (2026-12-13)

[Focused P0 run #49083222536](https://github.com/niakw/Encore-TestBench/actions/runs/49083222536) passed using TestBench `e361a4dc`, selected engine `fef7f9c2` and selected vendor `9150a5ab` (all identities recovered from actual CI checkout logs, not inferred from later branch heads). The real selected C++ shader `IsUnchangedPhiBackedge` helper and masked Phi helper compiled and executed; **`negative-fc27-phi DETECTED`** and **`negative-fc27-select-phi DETECTED`** prove both counterfactuals fail instead of silently passing. The selected fixture in `p0_focus/fc27_phi_backedge.cpp` is compared byte-for-byte to the vendor-owned fixture. The same run passed G20 Puller parity, MME and MKW host boundaries, masked clear SPIR-V, and FC27 pipeline diagnostics. **P0_HOST_CHECKS PASS PS5_GAMEPLAY=NOT_TESTED**. FC27, DKB, Pokopia and MKW only achieved `HOST_COMPONENTS_PASS_NOT_GAMEPLAY`; Z-A had no new guest playback. This repair can eliminate a mathematically neutral `SelectU32(cond,Phi,Phi)` false cycle, but the **19 historical FC27 cyclic shader keys** have not been replayed from guest instruction bytes; the actual stadium/3D picture, native FPS and boot of NS2 games are not certified. **0 newly certified PS5 gameplay fixes**. No PS5 build or game reinstall. This is a persistent coverage record, not another host run.

The manifest executes maintained tests from the checked-out engine/vendor; it contains no emulator implementation. Evidence is intentionally conservative.

| Format | Initial evidence target | Missing qualification |
|---|---|---|
| NSP | filename route, partition host witness | full title launch |
| XCI | filename route, owner selection | cartridge-to-guest |
| NSZ / XCZ | route and NCZ owner selection | compressed container-to-guest |
| ExeFS / NSO | discovery, header preflight and synthetic handoff | real guest entry and exit |
| NRO | classification and original upstream guest fixture generation | actual guest execution |
| NCA | classification and storage contract | full content-to-guest |
| NAX / KIP / NX / DNSP / DXCI | classification | actual loader and execution |
| NUP | structural/payload fixtures, VFS and discovery | full NS2 guest execution |
| LZ4 / ZBIC | build policy / NSO source ownership only | actual maintained decompression and guest path |
| zstd-NCZ | NCZ round-trip against synthetic bytes | compressed container-to-guest |

RomFS tree checks provide additional component evidence. Every format remains **not qualified for boot** until an actual guest receipt exists. A host test pass is not a game pass.

## Guest execution stages

1. Initial Linux host execution orchestration now exists in `guest.py` (qualification pending). Use engine-owned `fixtures/core-homebrew.S`, `fixtures/core-services.c` and existing receipt validation as the initial guest corpus. No copied source.
2. Expose a host guest execution entry point in the engine itself if the existing path cannot run the active production owners. Use the same code, not a TestBench emulator.
3. Add independently licensed NS1 and NS2 homebrew sources with pinned revisions, separate asset-license checks, and deterministic expected results. No commercial games, firmware or keys.
4. Require actual guest entry, expected exit, completed GPU work/first frame where applicable, and clean shutdown. Distinguish host evidence from native PS5 evidence.
5. Link qualification receipts to exact engine/vendor commits; integrate into the release gate only after proving the gate and obtaining maintainer approval.

A changed or missing upstream test must fail visibly. Keep implementation changes in the engine/vendor, not in this repository.

## Vulkan component track

The host manifest now invokes the engine-owned deferred QMD fence, Ampere semaphore and joined QMD3 Vulkan tests. The last two execute real host Vulkan work with source-derived production owners and test fixtures. They do not execute the full PS5 rasterizer, actual guest shader workload or native driver stack. Source fingerprints identify the engine CMake, active vendor tree and dependency manifest. Full Linux compile database and binary fingerprints are recorded when the guest build completes.

## Native PS5 console receipt — 2026-12-02 (R457)

Manual hardware observations supplied by the maintainer, separate from the automated host report. Raw private console logs are not committed. Exact installed engine `1f12f8ffebf02eaa2a0f10e91a13d5b7e5f99cce`, vendor `99747f5aa4ede3b3db971597ec0e616c560a9f1b`, override `cfb46f7307e3d1f1c4daa70acaf540cfed78082a`, PS5 FW 13.60. [Native build 46803242146](https://github.com/niakw/ProsperoEden-Encore/actions/runs/46803242146) succeeded; FTP artifact 15569445161; compiled tree is identical to source-tested engine `e9feaaa8c7b95ad9d680cefbf9bca858496cbb2a` (tree `5e92365a9cc9a15266a9624db83befe504238ffe`). [Automated report 46789119331](reports/audit-46789119331-1.md): 42/42 source/component + 5/5 RADV; 6/12 game preparation (6 blocked). That report predates the native build and lists an older native run. It is not a hardware test.

| Title | Title ID | Observed on PS5 | GPU completion at final recorded boundary |
|---|---|---|---:|
| FC27 NS1 | 0100C49025D3E000 | Gameplay restored; HUD delay, micro-stutters; return to launcher after 528.328 s | 90304 |
| Donkey Kong Bananza | 040074A01BF12000 | No gameplay; stop watchdog timeout | 0 at run return; no final boundary |
| Mario Kart World | 0400C3F00006E000 | Guest fault in Prepare Thread; no gameplay | 0 |
| Pokopia | 0400A3A01EE4C000 | Two native GPFIFO submissions observed; repeated syncpt requests; stop watchdog timeout | 0 at run return; no final boundary |
| Pokémon Legends Z-A Switch 2 Edition | 0100F43008C44000 | Loaded modules, classified=0 active=0, no sampled guest submission/first frame; returned to launcher | 0 |

FC27 frame-window totals: 101 windows, 14,695 frames in 511.034 s (28.755 FPS weighted), 34 intervals >100 ms, worst 4338.432 ms. Pipeline wait maximum 4152.287 ms. Buffer cache contention 563,686 events vs 1,581 texture; wait sums 16,361.3 vs 39.398 ms across workers (not elapsed freeze duration). No blanket NS1 compatibility or NS2 pass. Do not equate GPFIFO admission with GPU completion. No new automated run or native build is implied by this receipt.
