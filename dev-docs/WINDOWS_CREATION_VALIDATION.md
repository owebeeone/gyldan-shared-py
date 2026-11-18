# Windows fresh database creation

18 November 2026. Local NTFS acceptance, the full Files matrix and all eight
GCI creation profiles passed. This note qualifies the Files directory fix
separately from the
captured Core Py provider baseline in [VALIDATION.md](VALIDATION.md).

## Change and controlling contract

Production `Catalog.create` previously refused a completely new Windows path
with `sync_folder` / `operation_not_supported`. The directories could already
exist after refusal, but no database files had been created. Reproduction
covered both a fresh call and an existing-path retry on real NTFS and ReFS.

The implementation stays in Files. Shared model code, the Python provider,
the journal format and the public durability requirements are unchanged.
See [FILES-25/26/27 and FILES-67](../../gyldan-files/dev-docs/REQUIREMENTS.md),
the [Files implementation and Microsoft rationale](../../gyldan-files/dev-docs/WINDOWS_DIRECTORY_DURABILITY.md),
and [SHR-19](../../gyldan-shared/dev-docs/REQUIREMENTS.md).

- Recursive creation flushes the containing directories deepest first. Existing
  paths still repair the specified possibly unsynchronized chain.
- The strict Windows operation qualifies the actual directory handle as local
  NTFS, acquires a `GENERIC_WRITE` directory handle, verifies its volume and file
  identity against the pinned original, then calls `FlushFileBuffers`.
- ReFS and unqualified Windows routes refuse the strict directory barrier.
  Successful flush syscalls on ReFS were observed but do not establish its
  directory-structure persistence guarantee. No volume-wide flush or privilege
  enablement is introduced.
- The precise preexisting-parent permission exception includes failure to
  acquire the synchronization handle. Actual synchronization failures propagate.
  Failures retain operation, path and native error information. General Windows
  file publication keeps its existing post-name file protocol.
- Existing ancestors no longer require premature listing access in `mkdir`.
  Opening a folder now explicitly refuses regular files. These narrow defects
  were demonstrated by the feasibility probe before the fixes.

The NTFS guarantee is an explicit composition of Microsoft's Win32 dispatch,
filesystem flush and NTFS product contracts, described in the Files rationale.
Neither a successful syscall nor ordinary process exit/reopen is being used
alone as proof of directory durability.

## Local evidence

The initial probe recorded Windows kernel 10.0 build 26200 (Windows 11), MSVC
19.44.35228.0 x64, CPython 3.13.5 and CMake 4.4.5. The process token was
non-elevated with only `SeChangeNotifyPrivilege` enabled; the probe enabled no
privileges. Volumes were C: NTFS and E: ReFS. Subsequent GCI runs use their
configured tool versions, recorded below rather than inferred from this probe.

Original source heads and exact source hashes are recorded in
[`environment.json`](../../gyldan-files/build/windows-durable-probe/environment.json).
Files was at `d31def7db4a7ba22580b56cd12f4050dfcee73d0`, with the matching
Windows and common source hashes recorded there. The
[`summary.json`](../../gyldan-files/build/windows-durable-probe/summary.json)
and follow-up probe records preserve the syscall, ACL, identity and locality
observations. The rejected `ReOpenFile` candidate failed all 392 probed variants;
the production path uses identity-checked `CreateFileW` instead.

| Check | Result and evidence |
| --- | --- |
| Common directory regressions before the common fix | 10 passed, 4 failed; [pre-fix XML](../../gyldan-files/build/windows-durable-probe/directory-make-before.xml). |
| Common directory regressions after the fix, including two additional cases | 16 passed; [XML](../../gyldan-files/build/windows-durable-probe/directory-make-after.xml). Covers interrupted create/sync retries, crash images, order and permission/error boundaries. |
| Native Windows directory regressions before the Windows fix | NTFS: 4 failures plus 1 ReFS-only skip. ReFS: 1 pass, 1 wrong-type failure and 3 NTFS-only skips. [NTFS XML](../../gyldan-files/build/windows-durable-probe/windows-directory-before-ntfs.xml), [ReFS XML](../../gyldan-files/build/windows-durable-probe/windows-directory-before-refs.xml). |
| Complete Files suite after the fix, MSVC 19.44 Debug | NTFS: 90 passed, 1 ReFS-profile skip. ReFS: 86 passed, 5 NTFS-profile skips. No failures. [NTFS XML](../../gyldan-files/build/windows-durable-regressions/files-suite-ntfs.xml), [ReFS XML](../../gyldan-files/build/windows-durable-regressions/files-suite-refs.xml). |
| Public C++ Shared creation | NTFS: fresh several-ancestor creation, two writes, history, close, read-only reopen, writable reopen/commit and another read-only reopen passed. ReFS: exact unsupported refusal and empty inventory passed. [NTFS XML](../../gyldan-shared/build/debug-native/fresh-creation-ntfs.xml), [ReFS XML](../../gyldan-shared/build/debug-native/fresh-creation-refs.xml), [boundary](../../gyldan-shared/build/debug-native/fresh-creation-boundary.json). |
| Installed Python production creation | NTFS: both new tests passed, no skips, 31.603s. [XML](../build/windows-directory-native/python-checks/pytest.xml). |
| Updated existing creation tests plus both new Python tests | NTFS: 4 passed, no skips, 56.81s. [XML](../build/windows-directory-native/python-checks/updated-creation-expectations.xml). |
| Installed Python unsupported profile | Actual ReFS: both new tests passed the strict refusal branch, no skips. [XML](../build/windows-directory-native/fresh-python-refs.xml). |

The Python positive tests start with multiple absent ancestors and call public
`Catalog.create`, without the seeded `native_catalog` fixture or a database
selector. A creator process defines schema and uses YIDL-generated classes,
arbitrary-size integers, references, folder membership, queries and historical
values. It closes and exits; a separate isolated reader process verifies the
persisted data and schema. The second test runs `docs/examples/books.py` on
another fresh path and independently verifies its persisted result.

Tests discover the actual Windows filesystem in test-only code and assert it
matches any configured expectation. NTFS and POSIX require success; unqualified
Windows filesystems require the exact unsupported operation and empty inventory.
An initial sandboxed ReFS attempt fell back to the NTFS system temp directory
and was rejected by this assertion; it is not ReFS acceptance evidence. The
listed ReFS pass used the intended configured volume.

All touched maintained C++ passed clang-format **19.1.5** checks. Files' syntax
checks include inactive platform sources and reject preprocessor conditionals
and unbraced control bodies. The Shared fresh-creation source also passes its
source-rule check. The independent production review found no blocking defects.

## GCI source and commands

Files' new source/dependency bundle snapshot is
`675da1dcaae6489dc5f75aa3a33ea534d72e2d5889e744a29490b6ac62e78f4a`
(151 files: Files, Base, Log and Testing). The full configured Files matrix
completed Debug and Release, including Windows NTFS/ReFS, Linux and macOS.

The fresh Python collection snapshot is
`d3ab43d5abc26c69cc3691a63650cd80f5737d367834f14f6006bdf57e08025e`
(875 files, 22 members). It runs Debug and Release on the configured Windows
x64 NTFS/ReFS profiles on two hosts,
WSL GCC, macOS ARM, macOS x86 through Rosetta, and Pi GCC. The Pi run reuses the
verified frozen source archive. Rosetta is not native Intel hardware.

Commands run from the workspace root through the existing GCI collection
route, with private configs and isolated caches under ignored build directories
(`python` below is the GCI virtual environment's interpreter):

```text
python -m gyldan_gci test --config gyldan-files/build/gci-windows-durable.yml \
  --repo gyldan-files --dependency gyldan-base=gyldan-base \
  --dependency gyldan-log=gyldan-log --dependency gyldan-testing=gyldan-testing \
  --parallel --max-workers 15

python -m gyldan_gci test --config gyldan-shared-py/build/gci-windows-creation.yml \
  --repo gyldan-shared-py --repo gyldan-core-py --repo gyldan-python \
  --repo gyldan-shared --repo gyldan-engine --repo gyldan-core \
  --repo gyldan-base --repo gyldan-bigint --repo gyldan-key-encoding \
  --repo gyldan-query --repo gyldan-store --repo gyldan-radix-map \
  --repo gyldan-object-table --repo gyldan-generations --repo gyldan-bplus-tree \
  --repo gyldan-grow-list --repo gyldan-files --repo gyldan-catalog \
  --repo gyldan-journal --repo gyldan-mapped --repo gyldan-log --repo gyldan-testing \
  --platforms wsl-gcc,macos-arm,macos-x86,win11-x64-ntfs,win10-x64-ntfs,win11-x64-refs,win10-x64-refs \
  --parallel
```

The installed-wheel test command retains package construction, clean-environment
installation, dependency checks and generator provenance checks. Its pytest
selection is `fresh_creation or test_model_cli or test_plugin`. This is targeted
creation/integration regression coverage, not a repeat claim for every provider
stress test. The captured provider baseline remains separately documented.

All eight creation profiles completed: **16 configurations, 448 passing
pytest cases, zero failures/errors/skips**. Every configuration includes both
new fresh-creation tests and the updated old API/CLI creation tests. ReFS cases
pass explicit refusal assertions; they do not claim successful ReFS creation.
The independent collector verified each cache's source manifest and matched the
installed native binary hash to the module in its wheel.

| Platform | Compiler | Actual installed-wheel Python | Runtime filesystem |
| --- | --- | --- | --- |
| Windows 11 x64 build 26200, `win11-x64-*` profiles | MSVC 19.44.35228.0 | 3.13.5 | NTFS and ReFS, separate profiles |
| Windows 11 x64 build 26200, legacy `win10-x64-*` profiles | MSVC 19.33.31630.0 | **3.14.0rc3**, not a final CPython release | NTFS and ReFS, separate profiles |
| WSL x86-64 | GCC 14.3.0 | 3.14.4 | ext4 |
| macOS ARM64 | Apple Clang 21.0.0.21000099 | 3.14.3 | APFS |
| macOS x86-64 through Rosetta | Apple Clang 21.0.0.21000099 | 3.13.12 | APFS |
| Raspberry Pi ARM64 | GCC 14.2.0 | 3.13.5 | ext4 |

Evidence: [raw non-Pi GCI summary](../build/windows-creation-gci-reports/20261118-055441-7bzgh1xq/summary.json),
[raw Pi GCI summary](../build/windows-creation-gci-reports/20261118-055606-us3rndqy/summary.json),
[final independent source/wheel/JUnit/runtime audit](../build/windows-creation-evidence-final.json)
and [selected frozen source file hashes](../build/windows-creation-source-boundary.json).
The Pi's 28-case pytest runs took 132.774s Debug and 14.092s Release; the CTest
phases also build and install the wheels. All 16 installed native binaries match
their wheel members. Pi compiler processes shared the existing private compiler
lock with other jobs; no system configuration was changed.

The Files audit covers **15 configured aliases, 30 effective Debug/Release
reports: 2,646 registered checks, 2,598 passed, 48 expected filesystem-profile
skips, zero failures**. These aliases contain 11 distinct compiler/target/filesystem
combinations. Each NTFS run passed 90 checks and skipped the ReFS-specific
negative test. Each ReFS run passed 86 and skipped five NTFS-only positive
tests. Each POSIX run passed all 85 checks. Pi exercised actual ext4, XFS and
Btrfs; WSL used ext4 and both Mac targets used APFS. Both Windows hosts ran
build 26200, using MSVC 19.44 and 19.33 respectively. This does not add Windows
10 qualification.

The [final Files audit](../../gyldan-files/build/gci-windows-durable-evidence/final.json)
records every XML path/hash, compiler identity, actual filesystem and verified
source manifest. All 151 captured files matched on all 15 effective caches.
All runtime, test and CMake inputs still match the tested snapshots; later
documentation edits are not being presented as new runtime changes.

The original Files controller returned failure for one alias's MSBuild consumer
compiler-detection check. Functional directory checks had passed. An unchanged
source/worker replay with only a shorter private NTFS build-cache path then
passed the complete Debug and Release suite. The original failed attempt and
[successful exact-source retry](../../gyldan-files/build/gci-windows-durable-short-retry/summary.json)
are retained; the 30 effective reports above use that retry, rather than
relabeling the failed original attempt.
Validation used no global package installation, infrastructure change or
GitHub Actions operation. Commit/push of the reviewed fix is a separate
publication step; it does not change these captured test results.

## Remaining limits

Actual remote Windows storage has not been qualified; a remote NTFS name cannot
select the local barrier. ReFS and other unqualified Windows filesystems remain
unsupported for strict recursive creation. Normal directory permissions still
apply; this is not an administrator bypass.

Functional tests, injected faults and process reopen verify their stated
behavior. They do not certify physical power-cut survival, every filter driver,
firmware implementation or storage device. The documented contract assumes
storage honors the required flush operations. No additional unrelated defect
was confirmed as a blocker for this outcome.

## Separate environment finding

The legacy `win10-x64-*` aliases are not sufficient evidence of Windows 10.
Their installed-wheel test interpreter reports Windows 11, while the older
worker interpreter labels the system differently. Independent `RtlGetVersion`
probes on both hosts returned **10.0.26200**, and the registry reports 25H2,
UBR 9974: both are Windows 11. The current report qualifies these observed
machines and toolchains, and does not claim Windows 10 execution. This affects
coverage labeling rather than the directory implementation; no machine or GCI
infrastructure change is part of this fix. An actual Windows 10 host would be
needed to add that qualification.

Separately, the path-sensitive MSBuild scratch-directory failure affected test
consumer configuration at the original cache path. The same inputs passed at a
shorter private path while other jobs were still running. The evidence does not
establish an exact path-length ceiling or a production Files defect. The retry
removes this validation blocker without a toolchain or infrastructure change.

## Opt-in ReFS creation validation

The best-effort change uses `Catalog.create(..., directory_durability="allow_best_effort")`
and preserves strict creation as the default. On local ReFS the option permits
two directory flush passes, before and after publishing the database files. A
successful fallback returns the warning on the session. The CLI sends it to
stderr unless `--quiet-warnings` is set. This setting affects output only.

The installed-wheel GCI selection is `fresh_creation or test_model_cli or
test_plugin`. It covers strict refusal on ReFS, creation and reopen with the
opt-in, the structured warning, and CLI suppression. The suppression check is
specific to ReFS and intentionally skips elsewhere. On supported durable
routes, the same opt-in exercises creation without a warning. Files runs its
full CTest suite. The Shared assembly regression also injects failure into the
second directory flush after publication and checks the published database ID
and underlying I/O error.

The final Files bundle is
`83420f2c9fece5f0e07a9175f3128620234c3bb7d9e4455ae11931c8c610fd66`
(151 files). The installed Python collection is
`3c4a7800c1b6413865cfec31aa329f11177e3417467ff556ccba6effd9eeccd6`
(876 files across 22 repos). The first Files attempt uncovered a Release-only
MSVC unreachable-code warning in the Files test adapter that always refuses
directory synchronization. The corrected implementation compiles the second
pass only for adapters that accept the creation policy. Both matrices were
rerun on the corrected source. The NTFS consumer case that hit the MSBuild
scratch path limit used the established shorter private cache path.

The Pi consumer builds also exceeded the default 240-second CTest budget
while sharing the compiler lock. For the corrected Pi Files runs, the
controller increased the two generated consumer test timeouts to 1,200
seconds. The source, build commands, test commands and selection stayed the
same. The ext4 Debug package consumer completed in 283 seconds.

The collection captures the dependencies present when the run started. The
results apply to those frozen inputs and the ReFS code and tests checked
against them. Later Engine and Python changes have their own validation.

The installed Python suite passed **878 tests with 22 expected skips** over
15 profile aliases and 30 Debug/Release configurations. All eight ReFS
configurations passed 30 tests each, including the CLI suppression check.
Linux, macOS and NTFS passed 29 each and skipped that ReFS-only check. The Pi
ran ext4, XFS and Btrfs. The Mac x86 profile ran under Rosetta. The audit
verified worker source manifests and the individual JUnit cases.

The Files suite passed **2,628 checks with 48 expected filesystem-profile
skips** over the same 15 aliases and 30 Debug/Release configurations. Each of
the six Pi configurations passed all 86 checks, including both consumer
checks and the two-pass directory regression. Neither corrected matrix had
a test failure or error. The three targeted Shared C++ checks passed locally.

Controller reports and audits are in `build/windows-creation-gci-reports/20261118-225151-2v452lqw`,
`~/.gci/runs/20261118-225151-jrr4g1qn`, `build/refs/audit-final.json` and
`../gyldan-files/build/refs/audit-final.json`. The earlier failed Files attempt
is retained in `~/.gci/runs/20261118-224738-_jmuvgd0`.

These are functional tests of the best-effort protocol. Directory persistence
after power loss on ReFS remains unconfirmed, including when both flushes
report success.
