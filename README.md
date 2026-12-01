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

The initial corpus is defined in [cases.json](cases.json). See [coverage.md](coverage.md) for the format and guest-runtime roadmap. Default GitHub Actions checks include Linux host suites and a separate PS5 RADV driver cross-compilation.

## Real guest execution (Linux host)

```sh
python3 guest.py --engine ../engine --output guest-results
```

This invokes the engine's own `make test` (offline dependency restoration and Linux host compilation), then runs the existing NRO fixtures with its built `eden-headless` and validates receipts with `headless/check.py`. Two positive and two deliberately failing fixtures must give the expected guest results. This is intentionally a separate, longer CI workflow. It does not certify native PS5 or NS2 guest execution; the host and PS5 source selections are not identical.

## Permanent reports

All CI runs publish a structured receipt under [reports/](reports/), including failed or blocked runs. Full logs remain in the corresponding Actions artifact. The report publisher is isolated from engine execution and commits only normalized JSON data. No report commit triggers a new test.

To reuse the bench, set repository Actions variables `ENCORE_ENGINE_REPO` and `ENCORE_VENDOR_REPO` to the two linked GitHub owner/repository names. The engine's vendor gitlink remains authoritative; its declared vendor URL must match the configured vendor repository. The CLI continues to accept a local engine checkout.

Vulkan component cases use maintained Encore/vendor GPU code and a real Linux Vulkan API with Mesa Lavapipe. The reports distinguish component-level queue/fence evidence from full guest rendering and PS5-specific RADV/driver qualification. No Linux result is promoted into a PS5 pass.

## PS5 RADV qualification on Linux (enabled by default)

The RADV workflow automatically runs five original Encore source/component witnesses and cross-compiles the actual PS5 driver. No repository variable or manual activation is required. A manual diagnostic dispatch may explicitly set `source_only=true` to skip compilation. Locally, use a fresh isolated Linux checkout with the production RADV toolchain prerequisites:

```sh
python3 -B radv.py --engine ../engine --output radv-results
```

This invokes the engine-owned offline dependency restoration and `tools/build-radv-dependencies.sh`, checks its source stamp and actual static archive entry point, and archives only report data under `reports/radv/`. No driver or SDK binaries are published. This is cross-compilation, not executing PS5 VideoOut or GPU commands on Linux. A true Linux execution of the PS5 driver requires a separate compatible platform backend and appropriate GPU; Mesa Lavapipe is not that driver. No PS5 app is built or deployed.

## Reports and installation

Each new run commits both a human-readable Markdown report and a machine-readable JSON receipt. The Markdown contains reported file/line links at the tested SHA, compiler/assertion excerpts and explicit limits. Generated source locations are not misrepresented as production lines. Versioned package lists and a shared installer live in `install/`; already installed packages are skipped. RADV reuses content-keyed ccache objects and pip downloads; no SDK or driver binary is committed and no cached PASS is reused. Cold runners still need package installation and actual compilation. Caches are best-effort, subject to GitHub retention.
