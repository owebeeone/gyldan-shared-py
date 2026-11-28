# Validation

## Installed suite collection — 29 November 2026

The `installed-shared-python` CTest launcher again collects the whole suite.
It now installs the `gyldan-test-py` reference provider, which the migration
bridge and preflight tests compare against. It also runs pytest in its default
import mode, so migration tests can import their sibling helper modules.
Before this fix, six migration files failed to collect. On Windows 11 (MSVC
Release, CPython 3.13, NTFS temp volume), `ctest -C Release` in
`build/bpw` passed: **198 collected, 190 passed, 8 skipped**. Of the skips,
6 are opt-in performance cases, 1 is the local-ReFS fallback warning, and 1
needs POSIX `resource`. This checks the launcher only and does not requalify
other profiles.

## Current Windows creation status — 18 November 2026

The separate Files fix now supports fresh production `Catalog.create` on local
NTFS, preserving the directory durability contract. ReFS and remote/unqualified
Windows routes retain the named refusal. Fresh typed objects, references,
folders, queries, history and the books example passed with independent-process
persistence checks. The focused GCI suite passed 448 cases with no skips; Files
passed 2,598 checks with 48 expected filesystem-profile skips. See
[Windows creation validation](WINDOWS_CREATION_VALIDATION.md) for exact source,
commands, environments, failures/retries and limitations.

The provider and scripting results below describe earlier captured sources;
their Windows refusal/skip results are historical, not the current NTFS
capability. Both Windows hosts in the new audit proved to be Windows 11 build
26200; legacy `win10` profile labels do not establish Windows 10 execution.
Physical power-cut survival is not certified by these functional checks.

## Core Py provider and generated objects — 18 November 2026

Status: the captured provider baseline is qualified across all fifteen GCI
profile aliases in Debug and Release: **2,024 passed, 16 expected Windows
creation skips, zero failures and zero errors** across thirty configurations.
Installed test artifacts and environment metadata were independently verified.
The [handoff completion addendum](CORE_PY_PROVIDER_HANDOFF.md#final-baseline-qualification--18-november-2026)
records completion of the previously pending runs.

These results qualify the captured provider baseline below. Later workspace
changes, including the separate Windows durable-directory implementation,
require their own checks; they do not inherit this baseline's qualification.

The corrected native source is frozen in an 870-file, 22-repository collection:
`8d74f9599b25b788934eee0102cb312771428b5efefbe6cf5181ad686dfb1992`.
The coordinating machine's reports are:

- `~/.gci/runs/20261118-035129-yh6oy3ey/`: ten passed Windows/WSL aliases;
  its two low-limit Mac failures are superseded by the Mac rerun below.
- `~/.gci/runs/20261118-035152-3z1a5r65/`: superseded Pi resource/timeout
  diagnostics, excluded from the pass totals.
- `~/.gci/runs/20261118-035420-pjmrer2z/`: superseded Pi ext4 timeout
  diagnostic with GCC `-pipe`, excluded from the pass totals.
- `~/.gci/runs/20261118-041820-2spdkulq/`: Mac ARM and Rosetta x86 retry with
  an inherited worker open-file budget of 8,192.
- `~/.gci/runs/20261118-044051-5ar672r_/`: final Pi filesystem rerun with a
  7,200-second per-test budget and an inherited open-file budget of 8,192.

The final Pi capture differs only in the CMake timeout setting's configurability
and README/validation documentation; all runtime and test source is byte-identical
to the frozen collection above. Its collection hash is
`fda49587258b671808ec8edb671138e4161b49ad5d0985e7b6540d5dacd99e83`.
Both Debug and Release build real Core Py,
object-layer and native-provider wheels and install them into isolated Python
environments. The suite includes reusable model/query/single-parent history
conformance, generated classes and folders, captured query/schema metadata,
cached readings, pending snapshots, rollback, separate-process persistence,
the generated `books.py` example and existing CLI/catalog/logging regressions.
Typed bigint values and integer keys exceed CPython's decimal-digit conversion
limit without modifying that process-wide guard.

Completed GCI rows verified against the installed pytest reports:

| Profile | Compiler | Debug | Release | Expected skips per configuration |
| --- | --- | --- | --- | --- |
| WSL x64 GCC | GCC 14.3 | 68 passed | 68 passed | 0 |
| WSL x64 Clang | Clang 18.1 | 68 passed | 68 passed | 0 |
| Windows 11 x64 NTFS (`win-x86`, `win11-x64-ntfs`) | MSVC 19.44 | 67 passed per alias | 67 passed per alias | 1: native durable-directory creation |
| Windows 10 x64 NTFS (`win-x86-magenta`, `win10-x64-ntfs`) | MSVC 19.33 | 67 passed per alias | 67 passed per alias | 1: native durable-directory creation |
| Windows 11 x64 ReFS (`win-x86-refs`, `win11-x64-refs`) | MSVC 19.44 | 67 passed per alias | 67 passed per alias | 1: native durable-directory creation |
| Windows 10 x64 ReFS (`win-x86-magenta-refs`, `win10-x64-refs`) | MSVC 19.33 | 67 passed per alias | 67 passed per alias | 1: native durable-directory creation |
| macOS ARM, worker descriptor budget 8,192 | Apple Clang 21 | 68 passed | 68 passed | 0 |
| macOS x86 through Rosetta, worker descriptor budget 8,192 | Apple Clang 21 | 68 passed | 68 passed | 0 |
| Raspberry Pi ARM64 / ext4 | GCC 14.2 | 68 passed | 68 passed | 0 |
| Raspberry Pi ARM64 / XFS | GCC 14.2 | 68 passed | 68 passed | 0 |
| Raspberry Pi ARM64 / Btrfs | GCC 14.2 | 68 passed | 68 passed | 0 |

The fifteen aliases represent eleven distinct OS/compiler/filesystem
combinations; the paired Windows aliases each executed their own two runs.
The non-Pi matrix contributes 1,616 passes and 16 expected skips across 24
configurations; the Pi contributes 408 passes with no skips across six.
Each installed pytest report contains 68 cases. Independent artifact checks
verified worker manifests, adapter/test source digests, actual interpreter
architecture and the configured temporary test directory's ext4, XFS, Btrfs,
NTFS or ReFS filesystem where applicable. The local audit records are
`build/native-core-evidence-nonpi-final.json`,
`build/native-core-evidence-pi-final.json` and the combined
`build/native-core-evidence-final.json`.

The historical `win-x86` profile name selects an x64 compiler and interpreter;
it is not a 32-bit Windows qualification. Completed profiles include all ten
integer-boundary cases and both explicit-close lifetime cases in each preset.
Installed interpreters for these rows are CPython 3.14.4 on WSL, 3.13.5 on
Windows 11 and **3.14.0rc3** on Windows 10; the Windows 10 result is explicitly
for that prerelease interpreter, not a final 3.14.0 build.
The macOS ARM row uses CPython 3.14.3; the installed interpreter's inherited
descriptor budget was also independently verified as 8,192.
The Rosetta row uses CPython 3.13.12, reporting `x86_64` and a 64-bit process;
its inherited descriptor budget was independently verified as 8,192 too.
All three Pi profiles use CPython 3.13.5, reporting `aarch64` and a 64-bit
process. Their installed interpreters inherited 8,192 descriptors, and their
generated CTest files each specify the 7,200-second timeout. The ext4, XFS and
Btrfs directories were checked independently of their profile labels.

Fresh installed Windows Debug checks have already passed:

| Check | Result | Local evidence |
| --- | --- | --- |
| Generated Book objects, folders, reopen and example | 7 passed | Agent's isolated installed-wheel run |
| Selected layer/history, two 700-step random query traces and integer boundaries | 17 passed, 47 deselected | `build/core-provider-native/python-checks/pytest.xml` |
| Final history binding and explicit-close resource lifetime | 4 passed, 64 deselected | `build/lifetime-check/pytest.xml` |
| Installed Core Py contracts | 30 passed | `../gyldan-core-py/build/shared-provider-regression/` |
| C++ Core public headers, API contracts and package consumers | 56 passed | `../gyldan-core/build/shared-py-api-check/core-own-debug.xml` |

The installed `books.py` example also passed separately with
`ASTICHI_LOWER_ENGINE`, `PYTHONPATH` and `PYTHONHOME` absent. It reported generated
class `Book`, current title `Dune Messiah`, historical title `Dune` and the
persisted folder membership after reopen, with exit status zero and no stderr.

The Engine's native capture regression also built and passed. It checks pending
snapshot immutability, rollback, selected changes and the ancestor cutoff while
a child transaction is active. Formatting was checked with clang-format 19.1.5.

The first GCI attempt exposed file retention after explicit session close on
macOS. Connection close now revokes native handle, cursor and history payloads
before releasing storage, and clears the Python handle cache. The regression
retains native and generated-object/query/history facades across thirty reopen
cycles, checks named closed-session refusals and bounds OS resource counts by
the initial count plus eight. It does not claim a measured literal zero delta.
The Pi's initial compilation also exhausted its system filesystem. The retry
keeps database test files on ext4 while placing build caches elsewhere and
avoiding temporary assembly files; it does not delete user data or change the
source under test. Earlier failing runs are diagnostic evidence, not passes.
The Pi stress suite subsequently exceeded the old 2,400-second CTest budget.
`GYLDAN_SHARED_PY_TEST_TIMEOUT` now permits an explicit 7,200-second CTest budget
for the Pi, with a separate 10,800-second GCI worker deadline. A shared compiler
launcher lock limits peak compiler memory while allowing the three filesystem
test runs to overlap.
The Pi's inherited descriptor limit was 1,024; its GCI bootstrap now supplies
8,192 for the same live-history resource demands described below.

The Mac stress workload also exceeds the shell's default 256-descriptor limit
while a database is live. A separate 350-step seven-layer diagnostic measured
1,054 descriptors across 27 database paths, returning from that peak to the
original three descriptors on explicit close while 35 handles were retained,
without garbage collection. Native publication history pins distinct mapped
contexts, including repeated descriptors for the same physical file. The Mac
rerun therefore gives only its GCI worker process an 8,192-descriptor budget;
the library does not change application limits. Both Mac architectures rerun
the exact verified frozen archive. Sharing descriptors across live historical
contexts is a separate Shared scaling improvement and must preserve integrity
validation for every open and mapping. Acceptance at a 256-descriptor limit
is not claimed for this workload.

### Qualification boundaries

- Multi-parent handle inheritance remains explicitly unsupported by native
  CORE-144; the suite checks the named refusal rather than pretending to run
  the reference provider's multi-parent behavior.
- In this captured baseline, Windows fresh catalog creation refuses durable
  recursive-directory creation. Prepared native UnitFiles fixtures qualify
  opening existing databases and model operations, not production catalog creation.
- Native journal errors preserve staging/unknown-outcome classification and
  cleanup diagnostics. This matrix does not inject an actual UnitFiles append
  failure and does not qualify that failure path or physical power-cut recovery.
- The typed Core boundary accepts unrestricted Python bigint values. Legacy
  explicit decimal `$bigint` JSON remains subject to Python's configured decimal
  conversion guard.
- macOS x86 uses Rosetta on Apple Silicon, not native Intel hardware.

No GitHub Actions were run or checked.

## Native scripting, CLI and user documentation — 18 November 2026

This earlier scripting/CLI checkpoint passed its then-current regression suite:

| Local environment | Configuration | Result |
| --- | --- | --- |
| Windows 11, MSVC 19.44, CPython 3.13.5 | Debug wheel | 25 passed, one expected Windows creation-capability skip |
| WSL Linux, GCC 14.3, CPython 3.14.4 | Debug wheel | 26 passed, zero skips |
| Windows 11, MSVC 19.44 | Release extension build | Built successfully with strict warnings |

Both test runs build real wheels, install into isolated environments, run pip
dependency checks and exercise the existing catalog/logging regressions plus
native concepts, properties, bigint/reference transport, folders, rollback,
read-only history and separate-process CLI reopening. The installed console
entry point and `python -m gyldan_shared` are exercised. WSL also creates a
fresh database and executes `docs/examples/books.py` against real native files.
At that earlier checkpoint, Windows creation reported the inherited durability
refusal. The later local NTFS qualification is recorded above.

Evidence: `build/user-cli/python-checks/pytest.xml` and
`build/user-cli-wsl/python-checks/pytest.xml`. These are local results, not a new
seven-profile GCI matrix. The earlier matrix below qualifies only the initial
catalog/logging source. Mac/Pi and all-profile Release execution have not been
rerun for this model/CLI expansion. No GitHub Actions were run or checked.

At that checkpoint the scripting handle did not yet implement the complete
Core Py/ObjectHandle provider. The provider work described above supersedes
that limitation. Historical reads do not restore or rewrite data.

## Initial catalog/logging plugin matrix — 18 November 2026

All seven GCI profiles passed in both Debug and Release using the same source
snapshot, `807da8b772292000a7771029144428c67a2a52cc8727ecabc5fef598f3bba1fd`.
The report is `~/.gci/runs/20261118-005840-079thn85/summary.json` on the
coordinating Windows machine.

| Profile | C++ compiler | Extension Python | Result |
| --- | --- | --- | --- |
| Windows 11 x64 / NTFS | MSVC 19.44 | CPython 3.13.5 | Debug and Release passed |
| Windows 10 x64 / NTFS | MSVC 19.33 | CPython 3.14.0 | Debug and Release passed |
| macOS ARM | Apple Clang 21 | CPython 3.14.3 | Debug and Release passed |
| macOS x86 | Apple Clang 21 | CPython 3.13.12 | Debug and Release passed |
| WSL GCC | GCC 14.3 | CPython 3.14.4 | Debug and Release passed |
| WSL Clang | Clang 18.1 | CPython 3.14.4 | Debug and Release passed |
| Raspberry Pi ARM64 | GCC 14.2 | CPython 3.13.5 | Debug and Release passed |

The macOS x86 profile runs Intel binaries through Rosetta on Apple Silicon;
it is not a native Intel-hardware result. GCI's coordinator Python can differ
from the extension Python selected by CMake; the table lists the latter.

Each configuration builds real Core Py and native-plugin wheels, installs them
into an isolated Python environment, checks dependencies, and runs the 22 plugin
tests. The wheel build preserves the selected compiler, architecture and build
configuration. Import checks confirm there is no reference-provider import,
native-extension load or Python worker creation merely from importing the plugin.

Tests cover native catalog inventory, all selector forms, opening/closing,
default/custom logging directories, appending, explicit thresholds, terminal
shutdown, per-database output routing, Unicode paths, environment values and
overrides, native logs during opening, threaded control calls, real
interpreter-exit drain, and creation's real native capability result.

## Additional local checks

The installed Windows CPython 3.13 Debug wheel passed all 22 tests with no
failures, errors or skips. An initial fixture-cleanup error compared two
spellings of the same temporary directory; cleanup now checks filesystem
identity, and the complete rerun passed.

The existing Core Py, reference-provider and Python-facade suite passed
184 tests with one existing platform skip. An additional installed-wheel smoke
check forwarded `gyldan.enable_logging`, level changes and disable to a real
native Shared session, read back its log, and confirmed the reference provider
was not imported.

## Historical initial limits

At the initial checkpoint, Windows creation reported the native refusal for
durable recursive-directory creation: `operation == "sync_folder"` and
`unsupported_capability == True`. Those tests verified refusal; existing-database
operations were tested separately. The later local NTFS creation qualification
and continuing ReFS/remote restrictions are recorded above.

The initial qualification covered catalog administration, session ownership and
logging only; model/provider results are recorded separately above. Diagnostic logs
do not request power-loss durability, and forced process termination cannot
guarantee a drained logging queue.
