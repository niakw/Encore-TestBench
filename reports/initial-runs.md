# Initial run receipts (2026-12-01)

## Host lot 01

[Run 46761777798](https://github.com/niakw/Encore-TestBench/actions/runs/46761777798) — FAIL, 14/15. Engine `e1865f880a076f89d44ec2f9a7594d3844e7636d`, vendor `b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf`. VFS owner check failed (outdated six-owner test).

## Host lot 02

[Run 46762722468](https://github.com/niakw/Encore-TestBench/actions/runs/46762722468) — FAIL, 16/17. Engine `da26ba76d8e43005ce2302593569e481196483bd`, same vendor; overrides gitlink `cfb46f7307e3d1f1c4daa70acaf540cfed78082a`, not checked out. TestBench `0b05a0fbbd4bc05db62cd5e7f2d270431ade3f83`.

| Case | Result |
|---|---|
| format-routing | PASS |
| nso-preflight | PASS |
| nso-handoff | PASS |
| vfs-owner | PASS |
| ncz-owner | PASS |
| ncz-roundtrip | PASS |
| nup-structure | PASS |
| nup-payload | PASS |
| nup-vfs | PASS |
| nup-discovery | PASS |
| nca-storage | PASS |
| partition-vfs | PASS |
| romfs-tree | PASS |
| nro-fixtures | PASS |
| exefs-discovery | PASS |
| lz4-policy | PASS |
| nso-zbic-owner | FAIL |

Artifact 15546309766 was inspected. The failing G15 historical generator parity assertion is not evidence that ZBIC decoding itself failed. VFS owner passes after the test fix. No guest or GPU first-frame claim.

## Guest lot 01

[Run 46762722619](https://github.com/niakw/Encore-TestBench/actions/runs/46762722619) — FAIL, 0 guest cases executed. Same source pair and TestBench SHA as host lot 02. Artifact 15547058585 was inspected: CMake failed at headless/CMakeLists.txt:3231, missing EDEN_LAUNCHER_BUILD_LABEL. The existing engine host build script was subsequently corrected to derive the exact revision in commit b44876d5ec5c4b58282cc3067e248cabcf7ca447. Retest pending; no PS5 build or game boot was performed.
