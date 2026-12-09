# Encore TestBench

Automated read-only source audit of the linked [engine](https://github.com/niakw/ProsperoEden-Encore) and [vendor](https://github.com/niakw/Prospero.Eden-Encore-vendor) repositories. The engine's vendor gitlink is authoritative. TestBench never pushes to or dispatches workflows on the linked repositories and never builds the PS5 package. After a successful canonical CMake qualification it builds only the existing Linux eden-headless target locally in its runner. Isolated source/component witnesses are run locally in the TestBench runner. RADV source checks are enabled; no automatic driver cross-build.

## One report per audit

[Reports](reports/) — GitHub Actions creates one consolidated Markdown file per run/attempt, with colored statuses, failures first, exact source line links, source excerpts, compiler logs, game readiness, and provenance. JSON and raw logs are transient workflow artifacts, not additional files committed to the repository. Historic reports are retained as archives. Runs start on TestBench code changes, every six hours, or via manual dispatch. No report commit triggers a new run.

The publisher runs separately with write access only to TestBench; the source test job has read-only access and does not persist checkout credentials.

## Reuse

Optional Actions variables ENCORE_ENGINE_REPO and ENCORE_VENDOR_REPO select compatible linked repositories. Defaults are the two original Encore repositories. The versioned installer in install/ skips already installed packages. The workflow reuses a single checkout of the exact source pair.

## Pool NS1/NS2 : 91 références, validation ciblée et rotation sans exception

Le recensement est conservé dans game_pool_catalog.json :
82 références de jeux (70 NS1, 12 NS2) et 9 témoins techniques. Ce **catalogue de découverte**
ne prétend pas disposer de 91 exécutables testés. Les binaires vérifiables restent
définis dans games.json avec leur release, taille et empreinte quand disponible.
Les deux témoins *Button Break* NS1 et NS2 v1.0 restent épinglés dans l'historique :
leurs interactions Plus/A/A ont été observées sur Linux, mais pas un gameplay prolongé
sur PS5. Les nouvelles entrées Bouncy Brawl, Pixel Wheels, Unlucky, Super Haxagon,
2048 (TooTallNate) et Pepper & Carrot Running Game sont désormais soumises
aux mêmes vérifications Vulkan que les autres titres NS1. Les nouvelles
entrées conservent chacune leur release et leur taille éditeur épinglées.

Le sélecteur game_pool.py maintient quatre états séparés :
* candidate : dépôt connu, binaire/licences/ressources encore à qualifier ;
* active : NRO épinglé, à qualifier dans les passes ciblées ;
* validated : **sort de toutes les rotations répétitives**, y compris 2048 NS1,
  après un PASS ciblé avec runtime, SHA exacts, capture et artefact conservé ;
  le niveau de preuve (image Vulkan ou réaction à une entrée) reste explicite ;
* graduated : preuve indépendante plus stricte de gameplay représentatif
  (30 frames après entrée, évolution RGB, durée, absence de crash et fin propre).

Un PASS de capture n'est **pas** un gameplay complet, ni une validation PS5.
La rotation retire cependant les jeux qui ont déjà passé leur
objectif TestBench : 2048 NS1, NCES NS2, Button Break NS1 et NS2, et ClanBomber2 NS1.
Les échecs Cave Story et Doom restent actifs. L'historique des 91 références
demeure intact, et aucune configuration n'impose le retour périodique de 2048
dans les campagnes courantes. Les tests Vulkan des autres NS1 restent actifs.
La passe ciblée sélectionne jusqu'à sept jeux actifs (jusqu'à trois NS2,
les autres NS1), avec rotation déterministe d'après GITHUB_RUN_NUMBER :
les jeux ajoutés sont sélectionnables sans code ni liste nominative.
La présence de nouvelles entrées ne déprogramme pas durablement une génération.

Le publisher retire désormais automatiquement les jeux dont le PASS Vulkan
dispose du rapport invité, de la capture PPM brute avec SHA-256 identique,
d'un NRO reconnu et de la bonne génération de processus. Les réussites
individuelles sont conservées même si la CI globale est rouge. Les jeux
encore en échec ne peuvent pas sortir du pool ; aucune validation PS5 n'est
déduite d'un test Linux.

Pour consulter la sélection : `python3 -B game_pool.py`. Le catalogue est
contrôlé par `test_bench.py` avant tout test lourd. Aucun build PS5 n'est déclenché.

## Limits

Homebrew game candidates are recorded in games.json. The input witness downloads only the original author releases into a temporary directory, verifies the asset size and publisher digest when supplied, then compiles and exercises the exact maintained NRO IdentifyType function with a minimal file adapter. Wrong magic and truncated header must be rejected. This is format recognition, not guest execution; the NRO files are never committed or uploaded. A linked, SHA-verified Linux build is required before execution can be certified; a PS5 package is not a Linux executable. No proprietary games, keys or firmware are redistributed.

The audit restores downloaded Ubuntu `.deb` archives using a recipe/OS/architecture-scoped cache. APT still resolves and authenticates packages against repository metadata. The cold run can be slow; later cache hits avoid downloading unchanged packages. The publisher uses the exact TestBench revision that ran, and per-case error excerpts never include other cases' global logs.

The audit manifest now includes 47 engine-owned source/component checks across source ownership, file formats, process admission, CPU/JIT, guest memory, kernel/HLE, GPU submission, display and teardown. The CPU6 selector case explicitly uses the existing selector-only mode. These are isolated witnesses (some use pinned upstream owners or stand-ins), not an integrated boot. Coverage per stage appears in the single Markdown report; missing cases are counted as not tested.

The six NRO input checks use pinned author-release URLs directly; the optional latest-build API lookup cannot prevent input qualification. Missing expected receipts appear as NOT_TESTED. The offline TestBench self-tests run before the external witnesses.

## Current native console reference

See the [2 December 2026 R457 console receipt](coverage.md#native-ps5-console-receipt--2026-12-02-r457) for the exact build, partial NS1 recovery and outstanding NS2 failures. This manual hardware evidence is independent of the automated report; TestBench still does not execute PS5 binaries on Linux.

The boot integration tier runs four existing Encore witnesses: public unsigned NSO/NPDM metadata and memory rollback; joined real KProcess/OS Process owner transaction; full CPU6 host behavioral witness (not selector-only); and actual host Dynarmic AArch64 execution from the public NSO using the existing JIT probe. These four witnesses compile only isolated dependencies and Dynarmic test targets; the separate Linux runtime gate links the existing engine, never PS5. The host JIT runs selected active A64 SVC wrappers and four extracted SVC implementations with explicit host adapters for time, memory, scheduling and exit; Break is simulated. It does not boot any of the six games. The report explicitly compares audited source SHA to the latest green native build and labels the actual game milestones NOT_TESTED.

The integration witness receives the pinned fmt include directory without modifying engine sources. The isolated Xbyak install uses the byte-exact maintained alias header selected by headless/jit-alias.cmake, with original pinned siblings. The staged Dynarmic A64 interface is copied byte-for-byte from a64_interface_standard.cpp; fixture and selected owner digests appear in logs. The existing JIT-host research harness still does not select the complete native PS5 allocator or HLE runtime.

The canonical Linux configure case invokes the existing engine script with `--configure-only`. It uses the engine-pinned vendor and separate host cache, checks the compile graph, and does not compile or link the full emulator. The Linux configuration uses system FFmpeg but the same pinned Boost/fmt as native. A green configuration is not a successful link or guest boot.

After the canonical configure gate passes on the exact pair, the guest tier links `eden-headless` using the existing `--runtime-only` engine script. It verifies ELF architecture, source-pair receipt, binary SHA-256 and compile graph, then builds and executes the existing `core-homebrew.nro` fixture. The engine's own `headless/check.py --services` validates the lifecycle, timers, synchronization, SM/FS IPC and storage. This is not a game boot or GPU proof. A failed configure blocks linking; a failed link blocks the guest fixture. All six game execution results remain independent and blocked until actual game evidence exists.

The Linux runtime tier also attempts the existing public unsigned research ExeFS (generated by the engine's pinned `build_public_nso_fixture.py` and `build_public_exefs_fixture.py`) on the same linked binary. It requires the actual KProcess generation to be Switch 2, the effective loader's extended NPDM receipt, the guest debug output and a clean exit. This is separate from the six NRO candidates, which use default metadata and cannot prove NS2 classification by their author labels alone. No metadata or runtime generation override is applied.

#### Campagnes P0 VI2 courtes

Le scope `ns2-vi2` exécute uniquement les titres **NS2 encore actifs** et les
prérequis du runtime Linux. Il partage la sélection catalogue stricte avec les
rapports et ne transforme aucun FAIL en PASS. Un commit de diagnostic ciblé portant
`[vi2-only]` déclenche ce scope une fois ; aucune campagne NS1 inchangée n'est
rejouée. Les runs complets et la rotation normale conservent les témoins NS1.
