# Encore execution audit — 2026-12-02

## Executive verdict

BLOCKED for full game execution. No new full engine build is authorized. Source audit and isolated witnesses must precede game execution; only existing green compatible executables may be used. No PS5 hardware result is asserted.

| Evidence | Status | Receipt |
|---|---|---|
| Host source/component checks | 16/20 | [run 46767566955](host/46767566955-1.md) |
| RADV source and cross-compilation | 7/7 | [run 46765851222](radv/46765851222-1.json) |
| Full game runtime NS1 | BLOCKED | No compatible green Linux executable certified |
| Full game runtime NS2 | BLOCKED | Same, and native NS2 dispatch not demonstrated |

The above receipts tested engine b44876d5ec5c4b58282cc3067e248cabcf7ca447 and vendor b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf. The current engine head ea459d016d11e4cb6e46ddf732839b89ca091351 is different: do not transfer the older pass to it.

## Legal game corpus (release metadata verified, not executed)

| Generation | Game | Release | Expected format | Evidence |
|---|---|---|---|---|
| NS1 | 2048 | [author release 1.1.0](https://github.com/BernardoGiordano/2048/releases/tag/1.1.0) | NRO | MIT, asset 243805662, 1365830 bytes; publisher digest unavailable |
| NS2 | Nic Cage Eats Stuff | [author release](https://github.com/PennyLoafer5/nces-switch2/releases/tag/release) | NRO | MIT code, libounce Switch 2 build, asset 748935474, 22086845 bytes, publisher SHA-256 recorded in games.json |

No binary copied into TestBench. The author states the second release runs on Switch 2 hardware; asset rights beyond code are not independently audited. Do not redistribute it. Both use NRO; NS2 target origin does not itself establish execution of Encore's native NS2 runtime.

## Existing green build

Latest successful native package run found: [46687938715](https://github.com/niakw/ProsperoEden-Encore/actions/runs/46687938715), engine a1001033be80fceaa013a26e38369acbadd46007. Available artifacts: Eden-Encore-PS5-FTP-PPSA99008 (15513266521), Prospero.Eden-Encore-release (15512782345). Neither is certified as a Linux runnable executable. No rebuild or emulation of PS5 platform is implied.

## Source execution chain

Vendor commit b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf:
- [loader.cpp:149](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/core/loader/loader.cpp#L149): NRO detection.
- [loader.cpp:355](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/core/loader/loader.cpp#L355): NRO dispatch.
- [nro.cpp:244](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/core/loader/nro.cpp#L244): 39-bit NRO address-space assumption; verify NS2 libounce requirements before treating this as a bug.
- [nro.cpp:335](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/core/loader/nro.cpp#L335): process loader.
- [nro.cpp:374](https://github.com/niakw/Prospero.Eden-Encore-vendor/blob/b7a45b37d9b2b69193787fe1d49b67dc2efaf0bf/encore-active/eden/src/core/loader/nro.cpp#L374): RomFS access.
- [headless/main.cpp:2451](https://github.com/niakw/ProsperoEden-Encore/blob/ea459d016d11e4cb6e46ddf732839b89ca091351/headless/main.cpp#L2451): CPU readiness, not proof of guest frame.
- [headless/main.cpp:2881](https://github.com/niakw/ProsperoEden-Encore/blob/ea459d016d11e4cb6e46ddf732839b89ca091351/headless/main.cpp#L2881): guest exit/fault/observation classification. Observation alone is not success.

Known failures and precise locations: [failure review](failure-review-2026-12-01.md). No runtime result for either title yet.

## Guardrail

TestBench may read engine/vendor, run existing isolated source/component witnesses on its own runner, and write its own reports. It must not push, dispatch workflows, rebuild the complete emulator, or substitute a new native package.
