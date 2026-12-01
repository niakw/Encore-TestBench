# Coverage contract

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
