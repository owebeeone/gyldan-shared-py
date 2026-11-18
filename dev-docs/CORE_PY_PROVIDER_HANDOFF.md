# Core Py provider handoff — 18 November 2026

Status at 05:07 Australia/Sydney: implementation is complete for the current
native first-build capabilities; the complete GCI qualification is unfinished.
The user requested this work be wrapped up and switched to Windows durable
directory creation. Existing background GCI jobs have been handed to the
coordinating Core agent; no pending test is counted as a pass.

## Delivered

- Native Core Py storage, handle, instance, builder and cursor adapters, using
  actual Shared/Engine operations, including condition trees, immutable schema
  metadata, typed keys/values, combined cached readings, transactions, snapshots,
  single-parent COW/overlay handles, merges and selected-layer history.
- Unrestricted typed Python bigint transport through sign/magnitude bytes,
  preserving null/reference distinctions, embedded NULs and floating payloads.
- Historical instances bound to the source publication's read-only handle.
- Explicit session close revokes native handle/cursor/history payloads and
  breaks the Python root-handle cache cycle, independently of garbage collection.
- `docs/examples/books.py` now uses ObjectHandle and YIDL-generated classes,
  native queries, folders, persistence and historical reads. The earlier
  scripting example remains `books_scripting.py`.
- Installed-wheel regressions and reusable Core Py conformance cases. Supporting
  Core/Engine additions expose captured views, revision identities, ancestor
  selection and changed-property inspection. Conformance corrections use actual
  returned change numbers and generate valid removals under CORE-59, with a
  separate absent-removal refusal test.

## Observed validation

Ten GCI profile aliases have independently verified Debug and Release pytest
reports: **1,348 passed, 12 expected Windows creation skips** across twenty
configurations. Every configuration includes ten integer-boundary cases and
two explicit-close lifetime cases.

| Profile | Installed CPython | Debug and Release |
| --- | --- | --- |
| `wsl-gcc` | 3.14.4 x64 | 68 passed each |
| `wsl-clang` | 3.14.4 x64 | 68 passed each |
| `macos-arm` | 3.14.3 ARM64 | 68 passed each |
| `macos-x86` | 3.13.12 x64 through Rosetta | 68 passed each |
| `win-x86` | 3.13.5 x64 | 67 passed, one expected skip each |
| `win-x86-refs` | 3.13.5 x64 | 67 passed, one expected skip each |
| `win11-x64-ntfs` | 3.13.5 x64 | 67 passed, one expected skip each |
| `win11-x64-refs` | 3.13.5 x64 | 67 passed, one expected skip each |
| `win-x86-magenta` | 3.14.0rc3 x64 | 67 passed, one expected skip each |
| `win-x86-magenta-refs` | 3.14.0rc3 x64 | 67 passed, one expected skip each |

The legacy `win-x86` names select x64, not 32-bit Windows. Windows skips concern
the genuine production durable-directory creation refusal; prepared native
fixtures do not qualify fresh creation. That refusal is the next task.

Additional completed checks:

- C++ Core: 56/56 tests, including standalone headers, API contracts, updated
  provider stubs, package/subdirectory consumers and source rules.
- Installed Core Py contracts: 30 passed.
- Native Engine captured-view/ancestor-cutoff regression: passed.
- Fresh installed history/lifetime regression: four passed.
- Both 700-step native query seeds and integer boundaries: 17 passed.
- `books.py` also passed with the default YIDL environment and no
  `ASTICHI_LOWER_ENGINE`, `PYTHONPATH` or `PYTHONHOME` overrides.

## Still running or awaiting final verification

At the wrap-up snapshot:

- `win10-x64-ntfs`: GCI reports both presets passed; independent artifact
  verification remains to be collected.
- `win10-x64-refs`: Debug passed; Release remains running.
- `rpi`, `rpi-xfs`, `rpi-btrfs`: full installed Debug stress suites are running
  with the longer budget; Release and final artifact verification remain.

The background controllers are tool sessions `69935` (remaining Windows rows)
and `14545` (the three Pi filesystem profiles). Their logs and summary files
are under the coordinating Windows account's `~/.gci/runs/`:

| Run | Meaning |
| --- | --- |
| `20261118-035129-yh6oy3ey` | Original corrected non-Pi matrix; replace its failed low-limit Mac rows with the Mac rerun below |
| `20261118-041820-2spdkulq` | Both Mac architectures passed with worker descriptor budget 8,192 |
| `20261118-044051-5ar672r_` | Final Pi rerun: all three filesystems, 7,200-second CTest budget |

Private task config: `build/gci-core-provider.yml`. Read-only installed-artifact
collector: `build/collect-native-core-evidence.py`; completed evidence JSON
files are also under `build/`. These are local ignored files, not checked-in
login details. The coordinating agent owns completion of the pending evidence.

## Exact sources and environment adjustments

Non-Pi source collection, 870 files:
`8d74f9599b25b788934eee0102cb312771428b5efefbe6cf5181ad686dfb1992`.

Final Pi source collection, 870 files:
`fda49587258b671808ec8edb671138e4161b49ad5d0985e7b6540d5dacd99e83`.

Their manifest differences are exactly Shared Py's CMakeLists, README and
validation document. Runtime and test source is identical. The CMake change
makes the existing test timeout configurable; Pi uses 7,200 seconds and a
10,800-second worker deadline. A global Pi compiler lock serializes memory-heavy
C++ compilations while its filesystem test processes run in parallel. Compiler
scratch/cache placement avoids the full Pi system filesystem; ext4 database
test files remain on ext4.

Mac and Pi workers use a private bootstrap with an inherited open-file limit
of 8,192. The library does not change application limits. A measured live
350-step history used 1,054 descriptors across 27 paths, then returned to its
original three descriptors on explicit close while 35 handles remained alive,
without garbage collection. Shared's retained per-publication mapped contexts
explain the live duplicate descriptors. Coalescing them is a separate scaling
improvement and must preserve integrity checks for every open/mapping.

## Boundaries and follow-up

- Multi-parent native handles remain explicitly unsupported under CORE-144.
- Windows fresh durable-directory creation remains unqualified and refused in
  this captured baseline. Do not remove its skip until the production path works.
- This matrix does not inject a genuine UnitFiles append failure or certify
  physical power-cut recovery. Journal error translation preserves native causes
  and cleanup diagnostics, but that is not a native fault-injection result.
- Legacy explicit decimal JSON bigint tags retain Python's decimal conversion
  guard; unrestricted typed Core bigint transport is qualified separately.
- Existing background results qualify only their captured source. Any new
  Windows Files fix requires its own fresh-creation and regression qualification.

See [VALIDATION.md](VALIDATION.md) for the detailed evidence and earlier
checkpoints. No GitHub Actions were run or checked. No commit or push is part of
this handoff.

## Final baseline qualification — 18 November 2026

The previously pending verification is complete. All fifteen configured GCI
profile aliases passed Debug and Release, with **2,024 passed cases, 16 expected
Windows creation skips, zero failures and zero errors** across thirty
configurations. The aliases cover eleven distinct OS/compiler/filesystem
combinations; paired Windows aliases were executed separately.

The final independent check covered all twelve non-Pi aliases: 1,616 passes
and 16 expected skips across 24 configurations. The three Pi profiles added
408 passes with no skips across six configurations.

| Remaining profile at handoff | Installed CPython | Debug | Release | Actual test filesystem |
| --- | --- | --- | --- | --- |
| `win10-x64-ntfs` | 3.14.0rc3 x64 | 67 passed, one expected skip | 67 passed, one expected skip | NTFS |
| `win10-x64-refs` | 3.14.0rc3 x64 | 67 passed, one expected skip | 67 passed, one expected skip | ReFS |
| `rpi` | 3.13.5 ARM64 | 68 passed | 68 passed | ext4 |
| `rpi-xfs` | 3.13.5 ARM64 | 68 passed | 68 passed | XFS |
| `rpi-btrfs` | 3.13.5 ARM64 | 68 passed | 68 passed | Btrfs |

Every installed report contains 68 cases, including all ten integer-boundary
cases and both explicit-close lifetime cases. Verification checked the worker
source manifests, adapter/test source digests, installed interpreter versions
and architecture, and actual temporary-directory filesystems. The Pi reports
confirm `aarch64`, a 64-bit process, inherited descriptor limit 8,192 and a
generated CTest timeout of 7,200 seconds in both presets.

Pi pytest durations, in seconds:

| Filesystem | Debug | Release |
| --- | --- | --- |
| ext4 | 2637.371 | 170.138 |
| XFS | 2843.784 | 163.216 |
| Btrfs | 2641.281 | 167.158 |

The final source hashes remain the two captures above. Their only differences
are CMake timeout configurability and README/validation documentation; runtime
and test source is byte-identical. Selected passed rows come from the original
non-Pi report, its successful Mac rerun and the final Pi report. Earlier
low-resource and timeout attempts remain diagnostic records and contribute no
passes to these totals.

Local ignored audit records are `build/native-core-evidence-nonpi-final.json`,
`build/native-core-evidence-pi-final.json` and the combined
`build/native-core-evidence-final.json`. All provider-baseline GCI jobs have
finished. The separate Windows durable-directory fix is outside these captures
and requires its own fresh-creation and regression evidence. No GitHub Actions
were run or checked, and no commit or push was performed for this completion.
