# Testing

Embody includes a comprehensive automated test suite with **174 test suites** and **6,162 tests** (the three agent-tier suites run only on request) covering core externalization, MCP tools, TDXN format, the community/Collection safe-import path, the auto-save checkpoint engine, Envoy server/session coordination, launch/config generation, install/uninstall paths, and palette catalogs. Tests run inside TouchDesigner using a custom test runner with sandbox isolation; the pure-Python suites also run under pytest, and about twenty run only there.

## Running Tests

### Local pytest tier

Most suites run only inside TouchDesigner, but the TD-import-free ones
(listed in `pytest.ini`: the Convoy host app plus the pure-Python Embody
suites) also run headless under pytest -- the same set CI runs on the
windows + macOS matrix. Suites written as plain pytest functions run only
there (the pytest-only table under [Test Coverage](#test-coverage) lists
most of them).

Use a **dedicated venv built from TouchDesigner's own interpreter**. The
version has to match what ships (`conftest.py` refuses any other), but the
venv must not inherit TD's bundled packages -- whatever is importable in
the running interpreter can change a test's verdict:

```bash
"<TD>/bin/python.exe" -m venv dev/.venv-tests
dev/.venv-tests/Scripts/python.exe -m pip install -r dev/embody/unit_tests/requirements-test.txt
dev/.venv-tests/Scripts/python.exe -m pytest
```

`requirements-test.txt` is the single source of truth for that dependency
set -- CI installs from the same file. Do **not** install test packages
into `dev/.venv`: that is Embody's live Envoy runtime venv, and test-only
packages there can mask a missing dependency in the shipped path.

### From TouchDesigner

```python
# All tests, one per frame (non-blocking, default)
op.unit_tests.RunTests()

# Single suite
op.unit_tests.RunTests(suite_name='test_path_utils')

# Single test method
op.unit_tests.RunTests(suite_name='test_path_utils', test_name='test_normalizePath_backslashes_converted')

# All in one frame (blocks TD until complete)
op.unit_tests.RunTestsSync()

# One suite per frame
op.unit_tests.RunTestsDeferred()

# Get results
results = op.unit_tests.GetResults()
# Example after a full successful run:
# {'total': 3684, 'passed': 3684, 'failed': 0, 'errors': 0, 'skipped': 0, 'results': [...]}
```

### Via MCP

Use the `run_tests` Envoy tool:

```
run_tests()                              # Run all suites
run_tests(suite_name='test_path_utils')  # Run one suite
```

### Fresh-install smoke (release gate)

Unit tests run inside a project that already has Embody in it. The release
smoke runs the other path: the shipped `.tox` dropped into a **virgin**
project and driven headlessly to a verdict. One command, the same on Windows
and macOS:

```bash
dev/.venv-tests/Scripts/python.exe dev/release_testing/smoke_run.py
# python3 dev/release_testing/smoke_run.py    # CI runner / macOS
```

Options: `--tox` (smoke a specific build instead of the manifest's asset),
`--td` (TouchDesigner executable or `.app`), `--out` (where run directories
go -- default `RUNNER_TEMP` or the system temp dir; a path inside the repo is
refused), `--timeout` (overall ceiling, default 900 s), `--no-mcp`,
`--keep-td`.

The orchestrator, `dev/release_testing/smoke_run.py`:

1. picks the `.tox` that `release/embody-release.json` names and verifies its
   sha256 and size -- a mismatch is refused, and it is never a directory glob
   (`Embody-v6.2.9.tox` sorts after `v6.2.56`);
2. stages a fresh `<out>/embody-smoke/<platform>-<timestamp>/` holding
   `smoke_template.toe`, `smoke_bootstrap.py` and a `smoke_run.json` sidecar
   (run id, platform, repo root, tox path, flags dir) -- old run directories
   are never deleted. The template needs the script beside it: the copy baked
   into the `.toe` is an inert stub, because the script clears its own folder
   and a template opened anywhere else must do nothing
   (`dev/release_testing/README.md`);
3. launches TouchDesigner on the template by explicit absolute path -- a
   direct spawn of the executable on both platforms (on macOS the bundle's
   own binary under `Contents/MacOS`, so the `.toe` is in argv and the
   sidecar is found without the shell environment), giving a real pid and
   TD's stdout in `td-console.log`;
4. waits for `ready.flag` (startup health, `verdict=PASS` required; the flag
   also stamps `run_id=`, `platform=` and `tox=`), then for `features.flag` --
   all seven legs must read PASS (`embody_core`, `tdn_roundtrip`,
   `autosave_checkpoint`, `portable_export`, `viz_status`, `envoy_config`,
   `convoy`), where `PENDING` means keep waiting and `SKIP` is "not reached",
   a failure. Both flags are written into the run directory (`flags_dir` from
   the sidecar); a hand-run without a sidecar still writes them to
   `dev/release_testing/`;
5. probes the MCP server over HTTP -- `initialize`, `tools/list`, then a
   `create_op` / `set_parameter` / `query_network` / `get_op_errors` /
   `delete_op` round-trip;
6. quits only the TD it launched (its pid must name the run directory in its
   command line), writes `result.json` in the run directory and prints a
   one-screen summary.

Exit codes: **0** every verdict PASS, **1** a verdict failed, **2** the smoke
could not run (no TouchDesigner, bad manifest, no flag by the deadline). 2 is
deliberately not 0 -- a run that never happened must never read as green.

#### Release legs: `--legs wizard,roundtrip,upgrade,faults,uninstall`

After the fresh-install verdict and the MCP probe, `--legs` runs extra legs --
always in this order, whatever the flag lists
(`dev/release_testing/smoke_legs/`, one module per leg; the contract is its
`__init__.py` docstring). The release gate is all five:

- **`wizard`** -- a first-time drag-in, in a second virgin TD of its own on
  the build under test (its own run directory beside the smoke's, Convoy
  isolated). The project already holds two COMPs carrying the External .tox
  link TouchDesigner writes on drag-in; the leg clicks through the real setup
  wizard and passes only when no dropped-.tox dialog fired before or during
  it, the wizard asked about the links (naming both COMPs, Keep preselected),
  and Unlink cleared every one. v6.3.4 opened that dialog before the wizard,
  the first thing a new user saw. The leg leaves `wizard_check.json` and a
  picture of the step, `wizard_toxdrop.png`, in its run directory.
- **`roundtrip`** -- every TouchDesigner palette component and every committed
  specimen through `op.Embody.VerifyRoundTrip`, in a third virgin TD on the
  build under test. A palette component is loaded from its `.tox` into a COMP
  that does not cook; a specimen exists only as its `.tdxn`, so its check is
  import, export, import. Palette components the catalog scan also skips
  (ones that open a dialog, force the frame rate or wedge TD) are skipped and
  listed. Each difference is keyed by item, operator path and what changed,
  never its value, and judged against
  `dev/release_testing/roundtrip_baseline.json`, which lists the differences
  that may stand, each with a reason: TD cannot recreate it from Python
  (`td_limit`), a parameter named before TD's naming rule (`legacy_name`),
  missing hardware (`hardware`), state the component only has once it cooks
  or runs (`runtime`), or a known Embody bug with its issue in the note
  (`bug`). An entry's item, path and what may be wildcard patterns
  (`*/docsHelper`), so one entry covers a class of differences, and an entry
  may name the `platforms` it holds on. The leg fails on a difference the
  baseline does not list, on any item that errored or was not reached, and on
  a sweep of the wrong build. It also fails when a `td_limit`, `legacy_name` or
  `bug` entry no longer reproduces on the platform and TD build it was
  recorded on: delete it, the baseline only shrinks. A `hardware` or `runtime`
  entry that stops reproducing is reported, not failed, since what is plugged
  in or running decides it. The leg leaves `roundtrip.jsonl` in its run
  directory. To refresh the baseline from a run:
  `python dev/release_testing/smoke_legs/roundtrip.py <run_dir>/roundtrip.jsonl`
  (kept entries keep their reason and gain or lose this platform, new ones
  arrive `UNCLASSIFIED` and fail the leg until a person gives them one).
- **`upgrade`** -- the run first installs the PREVIOUS release (the asset
  extracted from git history by tag, or `--upgrade-from <tag|tox>`), then the
  leg drives that build's own self-updater to the build under test: a real
  `ApplyUpdate` (backup export, in-place swap, `VerifyUpdate`), the
  leftover-sentinel recovery back to the backup (`VerifyRollback`), then a
  second update so the project ends on the new build. Hermetic: the manifest
  and the asset come from the checkout, never GitHub. Proof is the component's
  identity (a fingerprint of the extension DATs, a new `EmbodyExt` op id, the
  cleared sentinel), 0 errors, Envoy running and the externalization table
  intact -- never `Updatestatus`, which the reloaded component's own startup
  check overwrites within seconds.
- **`faults`** -- breaks four things Embody claims to self-heal and proves each
  recovery from the run's files and logs: a venv interpreter that no longer
  runs (system-Python fallback, then the in-place repair -- site-packages
  count unchanged, `.mcp.json` pointing back at the venv), an occupied port
  (Envoy moves), a dead socket while `Envoyenable` stays on (the liveness
  watchdog revives it -- the watchdog's log line is the proof, not the
  comeback), and a corrupt `.embody/envoy.json` (rewritten valid). Every kill
  is deferred through `run()`, every corrupted file is copied to
  `faults_backup/` first, and nothing is injected until the port answers for
  the run directory.
- **`uninstall`** -- removes Embody the way a user does, then checks what
  survives. It plants four pieces of USER content first (a plain file, a
  hand-written rule inside Embody's own `.claude/rules/`, a second server
  in `.mcp.json`, a key in `settings.local.json`), takes the plan from
  `PreviewUninstall`, drives the real `Uninstall`, then reads the answer
  off the filesystem -- Embody stops Envoy on its way out, so nothing
  after that can be an MCP call and the in-TD side hands its summary back
  through a file. The plan has to come from `.embody/manifest.json` (a
  file Embody recorded creating appears in it; a file the user wrote never
  does), the externalized `.tdxn`/`.tox`/`.py` and the `.toe` have to
  survive, and every Embody-owned file in the repo checkout is hashed
  before and after -- the fence for the 2026-07-27 incident, where a smoke
  rooted in the repo stripped 16 committed files. The leg deletes nothing
  itself.

A failed `upgrade` or `faults` leg stops the chain (a project in an unknown
state proves nothing about uninstall); a failed `wizard` leg stops nothing,
since it never touched the smoke TD. Any failed leg is a FAIL verdict (exit
1); the summary prints the failed step, and every leg's steps land in
`result.json` under `legs`. The CI workflow runs all four on every push.

Two things to know before starting one:

- **The Convoy leg installs and starts the real per-user Convoy host app** on
  the machine that runs the smoke. That is the point (a virgin install's
  host-app install is exactly what can break behind a green boot), but it is a
  real installation, not a sandbox. On a developer machine that already runs a
  host app, pass `--isolate-convoy`: the smoke TD gets
  `EMBODY_CONVOY_DATA_DIR=<run dir>/convoy-data`, every Convoy data-dir
  resolver (TD side, bridge, installer, daemon) honours it, Embody refuses to
  install a login host app for an isolated directory, and the leg passes on
  `No Convoy host app` with the summary line `convoy isolated`. The enable
  path runs; the install path does not, and the summary says so.
- **The pytest tier is isolated the same way automatically**: its conftest
  points `EMBODY_CONVOY_DATA_DIR` at an empty directory for the whole run, so
  a bridge test that forgets to patch the transport refuses locally instead of
  heartbeating the developer's live host app (30 `relay_refused` audit lines
  in a real log, 2026-09-21).
- **The macOS leg is verified on real hardware** (first run 2026-09-18: PASS on
  the default port, teardown via Envoy). It launches the bundle's inner
  executable directly rather than `open -a`, so the `.toe` is in argv for the
  ownership check and the sidecar is found without the shell environment.

Why a sidecar rather than an environment variable: `EMBODY_SMOKE_REPO` does
not survive `open` on macOS -- LaunchServices drops the shell's environment --
and the bootstrap's failure mode for a missing repo root is to return before
scheduling anything, so there is no flag and no error. The variable still
works for a hand-run (see the `smoke_bootstrap.py` docstring).

`dev/embody/unit_tests/test_smoke_run.py` pins the pure halves under pytest:
manifest selection, flag parsing, staging, exit codes, and the seeded dialog
titles -- those are module constants checked against the source, and a
`__smoke_sentinel__` key keeps the seeded response store non-empty so an
unattended run can never fall through to a blocking modal.

## Test Coverage

The tables below cover 170 suites. The remaining three are the
AI-client connectivity tier, listed separately under
[Agent Tier](#agent-tier-ai-client-connectivity-tests).

### Core Embody (44 suites, 863 tests)

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_startup_progress` | 111 | The status readout's signals: the state each subsystem's status string maps to (including the idle states that used to read as work in progress), the age an auto-save stamp becomes, the elapsed clock a wedged step must show, and the rows `viz_status` renders -- including the predicate that decides whether the panel may re-arm a tick at all, and the mutation guard over the removed publish machinery. Pure module, so it also runs under plain pytest on the CI matrix |
| `test_duplicate_handling` | 44 | Duplicate / clone / replicant resolution |
| `test_custom_parameters` | 32 | Custom parameter behavior (Folder, Disable/Enable, Update, TDXN controls, Logs, Envoy) |
| `test_tag_management` | 29 | Tagging operators for externalization |
| `test_rename_move_lifecycle` | 28 | Rename and move tracking |
| `test_crud_operators` | 23 | Create, read, update, delete operations |
| `test_git_status` | 23 | Git status / uncommitted-file detection |
| `test_param_tracker` | 20 | Parameter change tracking |
| `test_v6_hardening` | 20 | v6 community-paste + strip/restore hardening |
| `test_ancestor_rename` | 19 | Ancestor-rename detection and folder migration |
| `test_path_utils` | 20 | Path normalization and utilities |
| `test_autosave` | 35 | Auto-save checkpoint engine (skip_cleanup, idle-settle drain, crash recovery, gates) |
| `test_tag_lifecycle` | 34 | Tag application and removal |
| `test_annotation_focus` | 6 | Annotations Embody creates never take the keyboard: the helper, Envoy `create_annotation`, TDXN import and the install seat |
| `test_delete_cleanup` | 20 | Deletion and file cleanup |
| `test_auto_externalize` | 17 | Auto-externalization flow and eligible operator handling |
| `test_shortcuts` | 48 | Editable keyboard shortcuts: combo normalization, dispatch, TD reserved-list parsing, duplicate blocking, recorder state machine, parexec handlers, persistence whitelist |
| `test_strategy_handlers` | 22 | TOX/TDXN strategy switch, remove, DAT convert |
| `test_issue21_safe_cell` | 14 | Safe table-cell handling |
| `test_glsl_externalize` | 11 | GLSL shader auto-externalization |
| `test_setup_wizard` | 24 | Setup Wizard flow and first-run prompts |
| `test_toxdrop_expr` | 18 | Dropped `.tox` expression cleanup choices |
| `test_layout_lint` | 16 | `execute_python` layout-warning linting |
| `test_logging` | 10 | Logging system and ring buffer |
| `test_advanced_guard` | 9 | Advanced-mode and guarded operation behavior |
| `test_externalization` | 9 | Externalization lifecycle |
| `test_file_management` | 8 | File I/O, path handling, tracked-file delete safety |
| `test_os_label` | 8 | OS label resolution (Win10/11 build thresholds, macOS) |
| `test_dialog_suppression` | 8 | File-cleanup dialog suppression during tests |
| `test_update_sync` | 7 | Sync between .toe and externalized files |
| `test_operator_queries` | 6 | Operator discovery and queries |
| `test_embody_mode_guard` | 5 | Mode guard behavior around Embody operations |
| `test_settings_persistence` | 4 | Settings serialization (byte-stable, sorted keys) |
| `test_annotation_guards` | 20 | Annotations and their internals are never tagged, externalized, tracked, or enumerated as per-op boundaries |
| `test_component_presentation` | 4 | Shipped-component presentation invariants |
| `test_verify_upgrade` | 5 | Upgrade-path validation (the removed Skip/Re-scan dialog) |
| `test_annotate_continuity` | 7 | Continuity sweep vs utility `annotateCOMP` rows: bare `op()` cannot resolve a utility annotate, so a legacy row at one read as a vanished operator and had its row + `.tdxn` deleted on every save |
| `test_project_saved_gate` | 11 | The one "is this project saved?" authority (`_projectSavedOnDisk`), keyed on the project name rather than a file at `project.folder` |
| `test_promoted_surface` | 14 | Promoted-surface census: every capitalized extension member is deliberate public API, and every documented `op.Embody` method still resolves (issue #94) |
| `test_pardef` | 15 | Get-or-create custom pages and parameters: an extension reinit never replaces a parameter the user set (issue #94) |
| `test_save_path_contracts` | 20 | Save-path write contracts: `_updateRowCells` is the sole writer of the build, timestamp, dirty and position cells |
| `test_no_console_window` | 3 | No stray console windows when Embody spawns console programs (git, uv, pip, schtasks) on Windows |
| `test_thread_safety_guards` | 7 | Runtime guards from the 2026-08-17 Derivative threading advisory; TD-import-free, so they also run on the pytest matrix |
| `test_project_externalize_scope` | 49 | Externalize Full Project keeps Embody and system COMPs out (issue #176) |

### MCP Tools (24 suites, 475 tests)

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_envoy_tool_guards` | 67 | Envoy tool safety guards (undo blocks, parameter guards/search, rollback, docs, sample grid, host-destroy refusals) |
| `test_recovery_hints` | 22 | Recovery-hint match table vs. real error strings + the additive `_attachRecoveryHints` decorator |
| `test_mcp_externalization` | 29 | Embody integration via MCP (tag, save, status) |
| `test_mcp_operators` | 27 | Create, delete, copy, rename, query, find |
| `test_mcp_annotations` | 31 | Creating and managing annotations |
| `test_mcp_dat_content` | 19 | DAT text/table ops + surgical `edit_dat_content` + wipe guards |
| `test_mcp_diagnostics` | 31 | Error checking across all three surfaces (cook, script tracebacks, shader), class introspection, module help, log retrieval |
| `test_mcp_flags_position` | 17 | Operator flags, positioning, and `get_network_layout` |
| `test_mcp_project_performance` | 14 | Project-level FPS, memory, hotspots |
| `test_mcp_parameters` | 16 | Get/set parameters, modes, expressions |
| `test_mcp_top_capture` | 15 | TOP image capture (format, quality, resolution) + black/flat/transparent quality verdict |
| `test_mcp_tdxn_tools` | 15 | `verify_roundtrip`, `read_tdn`, `export_network`/`import_network` round-trip |
| `test_mcp_batch` | 9 | Batched multi-operation requests |
| `test_mcp_connections` | 10 | Wiring operators together |
| `test_mcp_code_execution` | 7 | Executing Python in TD |
| `test_mcp_extensions` | 7 | Extension creation and setup |
| `test_mcp_performance` | 5 | Per-operator performance monitoring |
| `test_tool_permissions` | 15 | Tool-permissions posture writer (EnvoyExt) |
| `test_envoy_viz_gates` | 54 | Issue-57 viz activation gates in `envoy_viz` |
| `test_envoy_tool_schema` | 8 | Tool-wrapper/handler signature conformance across every registered MCP tool (forwarded-but-unaccepted, required-but-unforwarded, advertised-but-ignored, duplicate dispatch). Static AST analysis -- invokes no tools |
| `test_data_readers` | 22 | `get_chop_data` / `get_pop_data`: reduced reads (per-channel stats, channel globs and caps, relational diffs), never a raw dump |
| `test_mcp_capture_op` | 9 | `capture_op`: any operator through a transient OP Viewer TOP, waiting out the empty frames a freshly aimed viewer returns |
| `test_shader_diagnostics` | 16 | GLSL compile failures surfaced on `get_op_errors` (TD only warns; the details live in the Info DAT) |
| `test_mcp_describe_op_type` | 10 | `describe_op_type`: the parameter catalog for an operator type |

### TDXN Format (26 suites, 1105 tests)

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_tdxn_reconstruction` | 243 | Reconstruction round-trip fidelity + script-error reporting in the rebuild report |
| `test_tdxn_file_io` | 109 | TDXN file output, per-comp splitting, tdn_ref / tox_ref pointers, the save cycle |
| `test_tdxn_helpers` | 120 | TDXN serialization utility functions, locked-content source classification and Switch to TOX |
| `test_tdxn_export_import` | 68 | Network export/import + storage round-trip |
| `test_tdxn_roundtrip_fidelity` | 141 | Round trips judged by the live network before and after, not by re-export: parameter modes, creation state, clones, storage values, stale errors, exports, menus, plugin parameters, late wires, legacy field text, locked viewers |
| `test_tdxn_verify` | 37 | The round-trip differ behind `verify_roundtrip`: what it compares, what it leaves out, and losses it must report |
| `test_tdxn_crash_safety` | 50 | Atomic writes, backup rotation, validation |
| `test_tdxn_sequences` | 31 | Parameter / operator sequence round-trip |
| `test_tdxn_diff_engine` | 25 | TDXN structural diff engine |
| `test_tdxn_palette_catalog` | 37 | Palette-clone detection and handling |
| `test_tdxn_exclude` | 27 | `tdxn_exclude` tag (app-managed subtree invisibility) |
| `test_tdxn_stability_hardening` | 20 | Import validation, DAT editability capture, flag defaults, orphan shell recovery |
| `test_tdxn_mode` | 16 | Tdxnmode gating (off / export / full) |
| `test_dat_restoration` | 23 | DAT restoration from disk on startup |
| `test_tdxn_safety_guards` | 35 | Save-time TDXN content report: storage severity per mode, the DAT tripwire, deferred filing, managed-type filters |
| `test_tdxn_yaml` | 14 | TDXN v2.0 YAML emitter / parser |
| `test_tdxn_diff` | 12 | `diff_tdn` tool (live-vs-disk, project-wide) |
| `test_tdxn_fingerprint` | 24 | Param-aware dirty detection (fingerprint) |
| `test_tdxn_annotation_export` | 10 | Annotation-only `.tdxn` export (annotateCOMP not double-captured) |
| `test_tdxn_external_connections` | 6 | External wire capture/restore across strip |
| `test_tdxn_export_progress` | 7 | Chunked TDXN export progress dialog + cancellation (and that it leaves no transient state behind) |
| `test_tdxn_roundtrip_invariant` | 7 | Writer/reader contract: the exporter must never emit a document its own importer rejects (no empty sequence lists, no sequence silently dropped from an uncooked POP) |
| `test_tdxn_migration` | 18 | The v6.1 migration of existing `.tdn` files (`migrateToTDXN`), the one path that moves user files, on a full three-level project |
| `test_tdxn_par_key_migration` | 7 | `config.json` key migration for the renamed TDXN parameters, so a stored setting survives the rename |
| `test_tdxn_schema` | 2 | Every committed TDXN document validates against the shipped `docs/tdxn.schema.yaml` (contract C7) |
| `test_tdxn_op_refs` | 16 | Constant OP references written as authored (sequence blocks, custom pars, unresolved names, patterns); absolute in-root values repaired owner-relative on export and on import; clone re-sync and rename (issue #132) |

### Community & Collection (7 suites, 134 tests)

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_clipboard_paste` | 45 | Clipboard auto-paste import flow |
| `test_collection_scanner` | 22 | Capability scanner verdicts (clean / flagged / blocked) |
| `test_specimen_publish` | 19 | Specimen publish hook |
| `test_collection_safe_import` | 19 | Safe-import `make_inert` disarming |
| `test_collection_pure` | 14 | Pure-value-expression preservation (live-if-clean) |
| `test_clipboard_watch` | 10 | Clipboard watcher poll + gating (incl. outbound-copy suppression, empty reads) |
| `test_scanner_parity` | 5 | Capability-scanner parity between `scanner.py` and `scanner-ts` over the shared fixture corpus (contract C8) |

### Envoy Server & Bridge (20 suites, 1327 tests)

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_envoy_bridge` | 563 | STDIO bridge: forwarding, reconciler, registry, meta-tools, and `crash_detected` lifecycle TRANSITIONS (reconnect clears, pid re-resolution honours the session pin, a foreign instance on the port never clears a real crash) |
| `test_claude_config` | 142 | AI client config generation and the restore-on-open probes (Claude Code/OpenCode/Codex/Gemini/VS Code/Cursor/Windsurf/GitHub Copilot) |
| `test_envoy_sessions` | 61 | Multi-session awareness, scope claims, peer advisories, destructive-operation gates |
| `test_server_lifecycle` | 24 | Envoy MCP server start/stop |
| `test_envoy_watchdog` | 83 | Envoy liveness watchdog (revive on dropped socket / save) |
| `test_version_sync` | 22 | Version badge / minimum-build statements stay in lock-step with `par.Version` and `app.build` |
| `test_envoy_thread_comm` | 20 | Worker/main thread queues and throttling |
| `test_launch_aiclient` | 54 | Launch AI Client launcher (launch table with per-OS install specs, CLI resolution, `.command`/`.bat` generation, missing-CLI install guards and their shell escaping, failure dialogs, env sanitization) |
| `test_envoy_setup_environment` | 47 | MCP import verification (pydantic_core safety) |
| `test_envoy_registry` | 18 | Instance registry and PID liveness |
| `test_opencode_config` | 20 | OpenCode client config writer (`envoy_setup.write_opencode_config`) |
| `test_ai_clients` | 58 | The `ai_clients` registry (row schema, launch-alias resolution, uninstall footprint) and the per-client MCP config writers -- Cursor/VS Code/Copilot/Gemini/Codex/Antigravity dialects, conservative merging, JSONC safety, and the launch-target vs Configure-For split |
| `test_agent_runner` | 15 | AGENT-tier runner machinery in TestRunnerExt (the runner itself, no LLM) |
| `test_envoy_lifecycle_hardening` | 15 | Save/reinit lifecycle hardening, and the cached-repo-root guard (a non-absolute root must never reach the job layer, task ledger, or docs catalog) |
| `test_envoy_agent_ux` | 62 | Agent-ergonomics surface: `get_guidance`, the write-effect footer, `get_focus` |
| `test_job_layer` | 59 | Background-job layer backing `get_job_status` / `save_project` / `run_tests background=True` -- the operations that outlive the 30 s MCP timeout |
| `test_task_ledger` | 15 | Shared task ledger (`.embody/tasks.json`): work-STATE across AI sessions, including `done_uncommitted` |
| `test_envoy_bridge_dialogs` | 23 | `list_dialogs` / `dismiss_dialog` bridge meta-tools: finding TD-drawn dialogs by window ownership and closing them |
| `test_envoy_bridge_instance_arg` | 12 | Per-call `instance` routing in the STDIO bridge: one call reaches a named instance without moving the session pin |
| `test_envoy_first_run` | 14 | The first-run Envoy consent decision |

### Convoy (10 suites, 914 tests)

The LAN work relay: the node-side reconciler, the host-app client and installer, and the panel contracts. The host app itself is stdlib-only by design, so most of this tier also runs under plain pytest on the windows+macos CI matrix -- see `pytest.ini`.

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_convoy_install` | 308 | Host-app installer: Scheduled Task XML, LaunchAgent plist, the launcher, and the per-user daemon venv preference |
| `test_convoy_client` | 180 | Host-app client, and its PARITY with the daemon-side probe the two copies must not drift from |
| `test_convoy_host_install` | 119 | ConvoyExt's host-app orchestration (install plan) |
| `test_convoy_ext` | 90 | ConvoyExt, the node-side Convoy reconciler |
| `test_convoy_parameter_contract` | 47 | Off-TD contract for Convoy's user-facing parameter scaffold |
| `test_convoy_host_ladder` | 86 | The runtime ladder that decides WHICH interpreter the daemon runs under, the register-success revive, the spawn-blocked verdict (supervisor-launched TD), and the startup construction kick |
| `test_convoy_realm_recovery` | 23 | The TD-side realm-conflict recovery: `Resolve Realm Conflict` / `Join Other Realm` worker bodies and the rejoin rebind |
| `test_wizard_convoy_contract` | 23 | Plain-Python contracts for Convoy's setup-wizard routing |
| `test_convoy_forget_ux` | 5 | The Forget Offline Nodes daemon -> panel contract |
| `test_convoy_machine_rows` | 33 | The Convoy Machines page and project auto-join |

### Install, Uninstall & Release (28 suites, 1099 tests)

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_smoke_release` | 36 | Release smoke checks (extensions loaded, Envoy state, Uninstall pulse/handler shipped) |
| `test_install_manifest` | 12 | Generated install manifest and packaged config coverage |
| `test_uninstall_execute` | 11 | Uninstall execution path and cleanup safety |
| `test_uninstall_preview` | 13 | Uninstall preview plan and protected-file handling |
| `test_uninstall_handler` | 5 | Uninstall pulse confirm gate (cancel/suppress/confirm/review) |
| `test_catalog_bootstrap_palette` | 10 | Bootstrap palette table parsing + build coverage |
| `test_catalog_palette_scan` | 40 | Palette scan time-state snapshot/restore |
| `test_template_sync` | 6 | Template map, disk, release-table, and orphan allowlist sync |
| `test_release_hooks` | 59 | `ExportPortableTox` release hooks (issue #74) |
| `test_updater` | 116 | UpdaterExt self-update logic (no network, no swap) |
| `test_config_migration` | 49 | Repo-config writers across a VERSION BUMP -- the migration axis a single-run test cannot see (duplicate managed headers, block consolidation that never swallows user content, `.gitattributes` backfill, the order-dependent `.embody/*` / `!.embody/project.json` pair, and the `git check-ignore` respect for a repo that deliberately ignores `project.json`), and retiring the old `.tdxn` git diff driver |
| `test_embody_pyenv` | 81 | The shared project Python environment -- constraints, declared extras stewardship, DLL-path parity, tdPyEnvManager detection, the venv interpreter probe and in-place repair |
| `test_smoke_run` | 106 | The fresh-install smoke orchestrator and the pure helpers of its in-TD bootstrap: manifest-driven `.tox` selection, seeded-dialog parity + sentinel, sidecar/flag directory, flag parsing (PENDING vs SKIP), staging, the MCP probe with an injected transport (identity check, fail-closed replies, delete verification, budget), the pid ownership guard and the quit ladder, exit codes |
| `test_smoke_leg_upgrade` | 55 | The `upgrade` smoke leg on a scripted TD: staged asset, `ApplyUpdate` driven through the product API, the port re-read across a swap, identity/health/rollback failure modes, a busy updater, a foreign project on the port |
| `test_smoke_leg_wizard` | 23 | The `wizard` smoke leg on recorded results: each claim has a broken result that turns it red, and a failed leg halts no other |
| `test_smoke_leg_roundtrip` | 30 | The `roundtrip` smoke leg and its committed baseline: an unlisted or stale difference turns it red, wildcard entries, errored or unfinished sweeps, the refresh that keeps reasons |
| `test_smoke_leg_faults` | 105 | The `faults` smoke leg on a fake TD (fake clock, fake ports, a real temp run dir): each of the four recoveries is a switch a test flips off, deferred-only kills, the target gate, the probe kit |
| `test_smoke_leg_uninstall` | 84 | The `uninstall` smoke leg on a fake TD with a real run directory: the manifest-derived plan, planted user content that must survive, the summary handed back through a file once Envoy dies, the run-dir and plan-root gates, and the repo-checkout fence |
| `test_pyenv_context` | 36 | TD pre-cook venv context authoring -- render/classify/status/refresh, the foreign-context hands-off contract, gitignore + manifest footprint helpers |
| `test_wizard_externalize` | 20 | The setup wizard's externalize step, its recovery point, and the already-externalized detection |
| `test_dialog_wrap` | 5 | Every dialog's prose wraps to readable lines (`ui.messageBox` sizes itself to its longest line) |
| `test_embody_bootstrap` | 29 | `embody_bootstrap.py`: offline install of Embody into a `.toe` (toc parsing, graft planning, provisioning DAT, manifest verification), run end to end against `starter/Embody-starter.toe`; the starter's install script on faked TouchDesigner globals (download and sha256 on a worker that touches no TD object, the pick-a-tox fallback, self-removal) and the committed `.toe` against its source; the smoke template's baked script deletes nothing |
| `test_release_artifact_contract` | 2 | What the shipped `.tox` must not carry: expands the newest release with `toeexpand` and checks its storage and table link |
| `test_release_toe` | 95 | `ExportReleaseToe` planners, off-TD: one test per refusal, the save path, and the scrub plan |
| `test_release_toe_live` | 4 | The read side of `ExportReleaseToe`, in TD (the export itself destroys Embody and quits, so it never runs under the runner) |
| `test_catalog_default_patch` | 6 | CatalogManager cross-build default repair (`_patchComp`) for parameters whose default TD changed between builds |
| `test_pyenv_context_live` | 9 | The live gating state machine around the TD pre-cook venv context (`_ensurePyEnvContext`) |
| `test_smoke_bootstrap` | 52 | The in-TD half of the fresh-install smoke, on a frame-scheduled fake TouchDesigner |

### pytest-only suites (12 suites, 232 tests)

Suites that run only under pytest, locally and on the CI matrix. Most are plain pytest functions, which the in-TD runner does not collect; `test_pytest_kill_fence` is class-based and skips itself in TouchDesigner. Nine more function-only suites are listed with their subject above: `test_convoy_forget_ux`, `test_convoy_machine_rows`, `test_convoy_parameter_contract`, `test_convoy_realm_recovery`, `test_envoy_first_run`, `test_project_saved_gate`, `test_release_toe`, `test_thread_safety_guards` and `test_wizard_convoy_contract`.

| Suite | Tests | Coverage |
|-------|-------|----------|
| `test_host_destroy_lint` | 66 | The `execute_python` host-destroy lint (`envoy_guard.py`) and the structured guard in EnvoyExt (issue #110) |
| `test_save_warnings` | 19 | The save-time report: which lines a `save_project` job record lists, and when storage earns a WARNING (issue #109) |
| `test_worker_run_lint` | 26 | Static lint for the global `run()` reached from a worker thread (2026-08-17 Derivative advisory) |
| `test_release_preflight` | 18 | The `/release` GitHub preflight: open alerts, Dependabot PRs, red CI and unmerged hotfixes block a release |
| `test_pytest_kill_fence` | 20 | The repo-root `conftest.py` fence: a run may terminate only processes it spawned, and gets its own temp dir |
| `test_specimen_bindings` | 6 | Published Specimens carry no dev-only file bindings, so a pasted Specimen never writes into the user project |
| `test_skill_surface` | 15 | The shipped guidance surface as files: skill frontmatter, every shipped skill routed in the prerequisites table, the CLAUDE.md and AGENTS.md templates and the docs, reference files mapped both ways, client-neutral wording, dev-only rules declared, release sync table in step with the maps |
| `test_envoy_soak` | 18 | The `run_soak_test` verdict math: perturbation exclusion, dropped-frame ratio, fps floor share, memory slope, GPU headroom, downsampling, heartbeat-aware staleness (its in-TD lifecycle class runs only in TouchDesigner) |
| `test_envoy_lifecycle_state` | 14 | What a node tells the host before Convoy restarts it |
| `test_install_seat` | 13 | Where a fresh install and a pasted COMP land (`envoy_layout.seat_install` / `beside_network`), on fake ops |
| `test_embody_audit_guards` | 6 | EmbodyExt defects found by reading, pinned on a fake `self` (audit 2026-11-10) |
| `test_envoy_audit_guards` | 11 | EnvoyExt paths that failed inside their own error handling (audit 2026-11-10) |

## Execution Modes

| Mode | Method | Behavior |
|------|--------|----------|
| Per-test deferred | `RunTests()` | One test per frame. Best for heavy suites. Non-blocking. **Default.** |
| Per-suite deferred | `RunTestsDeferred()` | One suite per frame. Keeps TD responsive. |
| Synchronous | `RunTestsSync()` | All tests in one frame. Blocks TD. Use for MCP. |
| Destructive batch | `RunDestructiveTests(confirm_saved=True)` | Save-gated, isolated run of `DESTRUCTIVE` suites only. |
| Agent tier | `RunAgentTests()` | Opt-in, async run of `AGENT` suites only (AI-client subprocesses). |

## Test Tiers

Suites are segregated into three tiers by class attribute. Normal runs
(`RunTests` and friends) NEVER pick up the tagged tiers.

| Tier | Tag | Entry point | What it is |
|------|-----|-------------|------------|
| Normal | (none) | `RunTests()` | Everything above: fast, safe, sandboxed. |
| Destructive | `DESTRUCTIVE = True` | `RunDestructiveTests(confirm_saved=True)` | Whole-project mutators (Disable / ExternalizeProject / Reset). Save first; reopen the saved `.toe` after. |
| Agent | `AGENT = True` (via `AgentTestCase`) | `RunAgentTests()` | External AI clients driving Envoy over MCP (below). |

### Agent Tier (AI-client connectivity tests)

Two layers verify that AI clients can actually reach and use Envoy's MCP
tools, end to end:

| Suite | Layer | What it proves |
|-------|-------|----------------|
| `test_agent_contract` | Tier 1 - deterministic, no LLM | Spawns the exact bridge command from `.mcp.json` via a stdlib MCP client (`agent_clients/mcp_contract_client.py`): handshake, full tool inventory vs manifest, create/write/read-back/batch/delete round-trip. |
| `test_agent_smoke_claude` | Tier 2 - Claude Code headless | `claude -p` (subscription auth) discovers and correctly uses Envoy tools on scripted micro-tasks; verified against live TD state. |
| `test_agent_smoke_codex` | Tier 2 - Codex CLI | `codex exec` with an inline `-c mcp_servers.envoy.*` config (Codex does not read `.mcp.json`); auth-gated by `codex login status`. |
| `test_agent_runner` | Normal tier | Unit tests for the async agent-runner machinery itself (gating, job lifecycle, timeout kill, verdicts). Runs in every normal pass. |

Prerequisites and behavior:

- **CLIs + login**: `claude` and/or `codex` must be installed and logged in on
  this machine. A missing CLI or failed `codex login status` reports a loud
  **SKIP**, never a silent pass.
- **Subscription usage, zero API billing**: the child environment strips
  `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `CODEX_API_KEY`, so headless runs
  use the stored Pro/Max (Claude) or ChatGPT (Codex) login.
- **Async by design**: `RunAgentTests()` returns immediately and polls each
  subprocess across frames -- MCP requests drain on TD's main thread, so a
  blocking runner would deadlock the tools under test. Poll `GetResults()`
  or watch the results DAT; a full run takes minutes.
- **Verdicts come from primary evidence**: live TD state (the ops the agent
  created, with exact token content) plus structured CLI output -- never the
  agent's prose alone.
- When the Envoy tool surface changes, update `EXPECTED_ENVOY_TOOLS` in
  `test_agent_contract.py` deliberately; the inventory check fails on drift
  in either direction. (The live server only re-registers tools on an Envoy
  restart -- a mismatch right after editing `EnvoyExt.py` means "restart
  Envoy" first.)

See `.claude/skills/agent-tests/SKILL.md` for the full conventions.

## Test Framework Features

- **Sandbox isolation**: Each suite gets a fresh `baseCOMP` for test fixtures
- **unittest-based**: Supports all assertions, lifecycle hooks and other features unittest supports
- **Results tracking**: Table DAT with pass/fail/error/skip counts and durations

## Writing New Tests

Create a test file in the unit tests directory:

```python
"""Test suite: description of what this tests."""

# Base class is auto-injected by the test runner
class TestMyFeature(EmbodyTestCase):

    def test_something(self):
        """Test description."""
        # Create test fixtures in self.sandbox
        op = self.sandbox.create(baseCOMP, 'test_op')

        # Access Embody extension
        result = self.embody_ext.someMethod(op)

        # Assertions
        self.assertEqual(result, expected_value)
        self.assertTrue(op.valid)
        self.assertIn('foo', result)

    def setUp(self):
        """Called before each test (optional)."""
        pass

    def tearDown(self):
        """Called after each test (auto-destroys sandbox children)."""
        super().tearDown()
```

### Available Objects

| Object | Description |
|--------|-------------|
| `self.sandbox` | baseCOMP for creating temporary operators |
| `self.embody` | Reference to `op.Embody` |
| `self.embody_ext` | Direct access to `op.Embody.ext.Embody` |
| `self.runner` | TestRunnerExt instance |
| `op`, `parent`, `root` | All TD globals available |

## What Cannot Be Unit Tested

Some areas require manual testing:

- UI interactions (clicking, dragging, network editor)
- Cross-session persistence (requires closing/reopening `.toe`)
- Keyboard shortcuts (actual key press detection)
- Modal dialogs (file pickers, prompts)
- Undo/redo behavior
- Graphics rendering (visual output validation)
- Real-time performance (sustained load, frame-rate stability)
- External hardware (MIDI, OSC, DMX, serial)
