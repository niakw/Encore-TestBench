# Encore TestBench

Source-bound, ROM-free regression qualification for Nintendo Switch 1 and Switch 2 emulation.

Encore TestBench is an orchestrator, not a second emulator. All production implementations and existing test harnesses remain owned by:

- [ProsperoEden-Encore](https://github.com/niakw/ProsperoEden-Encore)
- [Prospero.Eden-Encore-vendor](https://github.com/niakw/Prospero.Eden-Encore-vendor)

The engine's committed vendor gitlink is authoritative. Never substitute an independently moving vendor HEAD. The report records both commits and the overrides gitlink. The production tree is not patched, and no PS5 package is built.

## Run

On Linux with Python 3, Git, C++20 (GCC), CMake and the dependencies required by the upstream tests:

```sh
git clone https://github.com/niakw/Encore-TestBench.git
git clone https://github.com/niakw/ProsperoEden-Encore.git engine
git -C engine submodule update --init -- vendor
cd Encore-TestBench
python3 bench.py --engine ../engine --report report.json
```

The same command works with another compatible engine checkout: change the repository URL and ensure its vendor gitlink is checked out. Use an immutable engine commit for reproducible comparisons. A mismatched or dirty source pair is rejected.

## Evidence levels

- **Source selection:** checks production ownership, dispatch, or format classification.
- **Format fixture:** independent structural or fixture-generation evidence, not execution.
- **Host component:** exercises maintained production components with synthetic fixtures.
- **Guest execution:** requires an actual Encore CPU/HLE execution path with observable guest results.
- **GPU completion / first frame:** requires an actual guest submission and completed presentation.
- **PS5 qualification:** requires separate hardware evidence.

No lower level can certify a higher level. A missing test is not a pass. No proprietary firmware, keys, commercial game data, or downloaded game packages are required or redistributed.

The initial corpus is defined in [cases.json](cases.json). See [coverage.md](coverage.md) for the format and guest-runtime roadmap. Default GitHub Actions checks include isolated host and RADV source/component witnesses, not full emulator builds.

## Existing-build guest readiness (read only)

The former automatic full Linux engine compilation is disabled. The guest workflow is manual and only reads the engine's successful build history and official public release metadata for the two legal homebrew games in games.json. It never invokes make, dispatches an Encore workflow, or writes to engine/vendor. The last green native PS5 artifact is not a Linux executable; runtime remains BLOCKED until a compatible already-built executable and matching provenance are available. No game is counted as executed based on release metadata or a source check.

## Permanent reports

All CI runs publish a structured receipt under [reports/](reports/), including failed or blocked runs. Full logs remain in the corresponding Actions artifact. The report publisher is isolated from engine execution and commits only normalized JSON data. No report commit triggers a new test.

To reuse the bench, set repository Actions variables `ENCORE_ENGINE_REPO` and `ENCORE_VENDOR_REPO` to the two linked GitHub owner/repository names. The engine's vendor gitlink remains authoritative; its declared vendor URL must match the configured vendor repository. The CLI continues to accept a local engine checkout.

Vulkan component cases use maintained Encore/vendor GPU code and a real Linux Vulkan API with Mesa Lavapipe. The reports distinguish component-level queue/fence evidence from full guest rendering and PS5-specific RADV/driver qualification. No Linux result is promoted into a PS5 pass.

## PS5 RADV qualification on Linux (source checks enabled by default)

The RADV workflow runs five original Encore source/component witnesses by default. A separate driver-only cross-compile in TestBench requires explicit manual opt-in; the latest verified archive remains recorded in reports. No Encore CI is invoked. For source checks locally:

```sh
python3 -B radv.py --engine ../engine --output radv-results
```

With explicit `--compile-driver`, the isolated TestBench checkout can invoke the existing offline driver recipe. The default does not rebuild the driver or the full engine. Reports remain under `reports/radv/`. No driver or SDK binaries are published. This is cross-compilation, not executing PS5 VideoOut or GPU commands on Linux. A true Linux execution of the PS5 driver requires a separate compatible platform backend and appropriate GPU; Mesa Lavapipe is not that driver. No PS5 app is built or deployed.

## Reports and installation

Each new run commits both a human-readable Markdown report and a machine-readable JSON receipt. The Markdown contains reported file/line links at the tested SHA, compiler/assertion excerpts and explicit limits. Generated source locations are not misrepresented as production lines. Versioned package lists and a shared installer live in `install/`; already installed packages are skipped. RADV reuses content-keyed ccache objects and pip downloads; no SDK or driver binary is committed and no cached PASS is reused. Cold runners still need package installation and actual compilation. Caches are best-effort, subject to GitHub retention.
