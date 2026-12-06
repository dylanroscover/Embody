# me - this DAT
# 
# frame - the current frame
# state - True if the timeline is paused
# 
# Make sure the corresponding toggle is enabled in the Execute DAT.

def init():
	# Log version info for debugging user issues
	parent.Embody.Log(
		f"Embody v{parent.Embody.par.Version.eval()} | "
		f"TouchDesigner {app.version}.{app.build} | "
		f"{parent.Embody.ext.Embody._osLabel()}"
	)
	# Prevent Envoy from auto-starting before init completes.
	# The release .tox may bake in Envoyenable=True and Envoystatus=Running;
	# reset both so the git dialog doesn't fire before the externalizations
	# table is ready and Start() isn't blocked by a stale status.
	# Do NOT store _init_complete here -- keep parexec suppressed until
	# _restoreSettings completes.  TD defers onValueChange callbacks to the
	# next cook cycle, so if _init_complete is stored before those callbacks
	# fire, parexec processes init()'s Envoyenable=False and calls Stop(),
	# disabling Envoy on every startup.  _restoreSettings stores
	# _init_complete when it finishes (or immediately if it returns early).
	# LOAD-BEARING for EmbodyExt.verify(): because this runs at frame 0 and
	# verify() at frame 30, a True there can only be a deliberate enable made
	# since load, which verify() honours instead of scrubbing. Replacing this
	# write with a storage boot guard would silently invert that meaning.
	parent.Embody.par.Envoyenable = False
	parent.Embody.par.Envoystatus = 'Disabled'
	parent.Embody.par.Performmode = False
	# Updatestatus is a transient read-out; a release .tox bakes in whatever
	# the dev session last set (e.g. the dev-checkout refusal). Reset it to
	# the truthful Auto-Update-off resting state -- 'Disabled', never a blank
	# (an empty read-only field on a fresh install reads as broken). Through
	# the readOnly dance: direct assignment to a locked par is not reliable.
	p = parent.Embody.par.Updatestatus
	was_ro = p.readOnly
	p.readOnly = False
	p.val = 'Disabled'
	p.readOnly = was_ro
	# Autosavestatus is the same class of transient read-out and was missing
	# from this scrub, so a release .tox shipped whatever the dev session's
	# last checkpoint left there (e.g. 'Saved 09:04:54 UTC' -- a timestamp
	# from another machine, on a fresh install).
	p = parent.Embody.par.Autosavestatus
	was_ro = p.readOnly
	p.readOnly = False
	p.val = 'Idle'
	p.readOnly = was_ro
	# Convoy: the same baked-value scrub that protects Envoyenable above.
	# A released .tox must NEVER auto-enable Convoy -- enabling it mints a
	# convoy id into a tracked file and registers the session with a local
	# host app, both of which require an explicit human yes (A-13). Off on
	# every open; _restoreSettings puts the user's own choice back a few
	# frames later, and parexec stays suppressed until it finishes.
	# getattr-guarded because init() also runs on an upgraded .tox that
	# predates the Convoy page.
	p = getattr(parent.Embody.par, 'Convoyenable', None)
	if p is not None:
		p.val = 0
	p = getattr(parent.Embody.par, 'Convoystatus', None)
	if p is not None:
		was_ro = p.readOnly
		p.readOnly = False
		p.val = 'Disabled'
		p.readOnly = was_ro
	# Clear any save-time dialog suppression that baked into the .toe/.tox.
	# _suppress_dialogs is a save-window-only flag; a fresh open must start with
	# dialogs enabled so genuine first-run onboarding can prompt.
	parent.Embody.unstore('_suppress_dialogs')


def onStart():
	init()
	# Show WHEN the work last reached disk, straight away. init() above
	# left Autosavestatus at its resting value, and on a project that is
	# not being edited that is what it stays -- so the row whose whole job
	# is answering "is my work safe?" would say nothing all session.
	parent.Embody.ext.Embody.seedAutosaveStatus()
	# Restore settings from .embody/config.json -- recovers user config after
	# crash, force-quit, or any unsaved session. On normal open where
	# .toe was saved, values match and this is a no-op.
	run(f"op('{parent.Embody}').ext.Embody._restoreSettings(kick_envoy=True)", delayFrames=5)
	# Ensure op-type defaults + palette catalog are loaded (loads from
	# .embody/catalog_<build>.json if present, otherwise async scan).
	# Must run before ReconstructTDXNComps (frame 60) for best results,
	# but the embedded tableDAT covers exports during the scan window.
	# Skip entirely in Off mode -- catalogs exist for TDXN export compaction
	# and palette-clone detection; both are dormant when Tdxnmode=off.
	run(
		f"op('{parent.Embody}').ext.CatalogManager.EnsureCatalogs() "
		f"if op('{parent.Embody}').ext.Embody._tdxnMode() != 'off' else None",
		delayFrames=10)
	# On project open, silently extract CLAUDE.md if Envoy is
	# enabled but the file is missing (handles upgrades from older versions)
	run(f"op('{parent.Embody}').ext.Embody._upgradeEnvoy()", delayFrames=30)
	# Restore missing TOX-strategy COMPs from .tox files on disk
	run(f"op('{parent.Embody}').ext.Embody.restoreTOXComps()", delayFrames=45)
	# Restore missing standalone DATs from externalized files on disk
	run(f"op('{parent.Embody}').ext.Embody.restoreDATs()", delayFrames=50)
	# Reconstruct TDXN-strategy COMPs from .tdn files
	run(f"op('{parent.Embody}').ext.Embody.reconstructTDXNComps()", delayFrames=60)
	# A project can open with a table link that resolves to nothing: one
	# provisioned offline by embody_bootstrap (no onCreate ever fired), or
	# one whose network was renamed. ensure* reconnects a sibling or builds
	# a fresh table and is a no-op when the link is fine. (2026-09-05)
	run(f"op('{parent.Embody}').ext.Embody.ensureExternalizationsTable()", delayFrames=20)
	# Reconcile metadata for operators that exist but lost tags/colors/file params
	run(f"op('{parent.Embody}').ext.Embody.reconcileMetadata()", delayFrames=75)
	# Offer to restore TDXN-tagged empty shells whose table row was lost
	# (tsv truncation/crash) but whose .tdn survives on disk. Additive +
	# consent-gated; after ReconcileMetadata so tags are re-applied first.
	run(f"op('{parent.Embody}').ext.Embody.recoverOrphanShells()", delayFrames=90)
	# Untrack what Externalize Full Project wrongly tagged through 6.2.75
	# (system COMPs, Embody's own operators; issue #176). After reconcile.
	run(f"op('{parent.Embody}').ext.Embody.untrackStrayExternalizations()", delayFrames=100)
	# Pin current TD build into .embody/project.json so the Envoy bridge can
	# pick a matching install on fresh clones (committed; survives git clone).
	run(f"op('{parent.Embody}').ext.Embody._writeProjectJson()", delayFrames=80)
	# Self-update startup sweep (UpdaterExt): crash-sentinel recovery first,
	# then the Autoupdate-gated check. After every restore phase (frame 90)
	# with margin -- the check itself is a background worker and never blocks
	# startup. Guarded so pre-updater toes (no 'updater' child) skip quietly.
	run(
		f"op('{parent.Embody}').op('updater').ext.UpdaterExt.StartupCheck() "
		f"if op('{parent.Embody}').op('updater') else None",
		delayFrames=150)
	return

def onCreate():
	init()
	# Same seed as onStart -- see there.
	parent.Embody.ext.Embody.seedAutosaveStatus()
	# Auto-create (or reconnect) the externalizations table before Verify().
	# ensure* is the non-destructive path: reconnect or build fresh, never
	# clear an existing table (createExternalizationsTable resets).
	run(f"op('{parent.Embody}').ext.Embody.ensureExternalizationsTable()", delayFrames=15)
	# Verify handles update-scenario detection and Envoy opt-in
	run(f"op('{parent.Embody}').ext.Embody.verify()", delayFrames=30)
	# Ensure catalogs load on fresh-project drops too, not just onStart.
	# Delayed past Verify() so the setup dialog isn't fighting the scan.
	# Skip in Off mode -- see onStart() for rationale.
	run(
		f"op('{parent.Embody}').ext.CatalogManager.EnsureCatalogs() "
		f"if op('{parent.Embody}').ext.Embody._tdxnMode() != 'off' else None",
		delayFrames=45)
	# An in-place update lands here too: its reload strips the tags from
	# Embody's own operators, and each save then rewrites Embody's whole
	# network into one .tdxn until the cleanup runs (issue #176).
	run(f"op('{parent.Embody}').ext.Embody.untrackStrayExternalizations()", delayFrames=100)
	# The Autoupdate-gated check on the FRESH-INSTALL path too. It was
	# scheduled only from onStart (project open) -- but on a first install
	# the open happened before Embody existed, so a user with 'Check and
	# Notify' set watched Updatestatus rest at the scrub's 'Disabled' for
	# the whole first session (field report, 2026-08-12; every fresh-load
	# smoke flag showed the same). Background worker, no dialogs on the
	# auto path; deferred well past Verify()'s dialog window.
	run(
		f"op('{parent.Embody}').op('updater').ext.UpdaterExt.StartupCheck() "
		f"if op('{parent.Embody}').op('updater') else None",
		delayFrames=300)
	return

def onExit():
	# Convoy: clear this node's Envoy port on the local host app so the
	# dispatcher stops aiming jobs at a port that dies with this process.
	# Best-effort by contract (one attempt, 1s timeout, every outcome a
	# value) and BLOCKING, because no run() callback will ever fire again
	# on a TD that is closing. Costs nothing at all when Convoy was never
	# enabled -- unregister() returns before touching the filesystem when
	# this process holds no node id.
	#
	# NOT suppressed for an in-flight Convoy-relayed job, deliberately.
	# Two reasons: (1) node-side job records carry no Convoy provenance --
	# only an optional idempotency_key any caller may supply -- so "is a
	# relayed job running" is not knowable here; and (2) any job running
	# in THIS process dies with it, so holding the stale port back would
	# preserve a route to work that cannot survive the exit. The honest
	# tradeoff of clearing it: the host defers dispatch to this node until
	# it re-registers on next launch, which is exactly the Stage A
	# landing note's position.
	try:
		convoy = parent.Embody.op('convoy')
		if convoy:
			convoy.ext.ConvoyExt.unregister(blocking=True, reason='TD exit')
	except Exception:
		# A shutting-down TD must never be blocked or broken by this.
		pass
	return

def onFrameStart(frame):
	return

def onFrameEnd(frame):
	return

def onPlayStateChange(state):
	return

def onDeviceChange():
	return

def onProjectPreSave():
	# Wrap EVERYTHING in a fail-safe boundary. By the time onProjectPreSave
	# fires, TD has already opened the .toe target for writing; any unhandled
	# exception here truncates the save to 0 bytes (issue #21). The boundary
	# must include the unstores and the Perform Mode check, not just the
	# externalization pipeline -- a crash in any of them is equally fatal.
	try:
		# Clear runtime-only storage that must not bake into the .tox.
		# _git_root is computed fresh at Start() time -- baking it in would cause
		# every user's project to inherit the dev repo path from the release .tox.
		parent.Embody.unstore('_git_root')
		parent.Embody.unstore('_init_complete')
		# Clear session-only stores before the save so they never bake into the
		# .tox. _tdn_stripped_paths and _tdn_pane_restore are written and consumed
		# within a single Ctrl+S cycle -- they have no meaning across sessions.
		parent.Embody.unstore('_tdn_stripped_paths')
		parent.Embody.unstore('_tdn_restore_extras')
		parent.Embody.unstore('_tdn_pane_restore')
		parent.Embody.unstore('_perform_state')

		# Retire any live build-visualization artifacts (the follow bot + node
		# colour pulses) BEFORE the .toe write / .tox export, so they can never
		# bake into a saved file. Guarded so it can never break the save.
		try:
			_envoy = getattr(parent.Embody.ext, 'Envoy', None)
			if _envoy is not None:
				_envoy._vizCleanup()
				# Issue #86: _vizCleanup is the fast bookkeeping flush; this is
				# the structural backstop that almost always finds zero. Every
				# _viz_* field is a plain instance attribute reset by
				# EnvoyExt.__init__, so an extension reinit (any .py edit
				# hot-syncs), a COMP rename, an undo resurrection or a
				# crash-recovered session can leave bot parts nothing points at.
				# One traversal, inside the SAME guarded boundary -- by now TD
				# has the .toe open for writing and an unhandled exception here
				# truncates the save to 0 bytes (issue #21).
				#
				# A non-zero count is the single highest-value diagnostic this
				# feature can emit: it means the bookkeeping flush above MISSED
				# a real leak (and, for a user annotation that happens to carry
				# the reserved name, that the sweep deleted an operator). Never
				# swallow it -- a backstop that succeeds silently and fails
				# silently is indistinguishable from one that is switched off.
				_purged = _envoy._purgeVizArtifacts()
				if _purged:
					parent.Embody.ext.Embody.Log(
						f"Purged {_purged} orphaned Embot part(s) at save "
						f"-- viz bookkeeping missed them", "WARNING")
		except Exception:
			pass

		# Suppress interactive modals (the Envoy onboarding prompt AND the
		# file-cleanup / continuity prompts) for the whole save window. The
		# post-save Refresh + Envoy restart can reach a _messageBox/ui.messageBox
		# while the save is mid-flight; a modal then freezes TD. _suppressDialogs()
		# reads this flag, so every gated dialog returns its safe default instead.
		# Cleared after the save settles (onProjectPostSave, delayFrames=120) and
		# again on next open (init). NOTE: unlike the session keys unstored above,
		# this is set BEFORE the .toe write / release .tox export, so it DOES bake
		# into both -- intentionally. init()'s unstore scrubs it on open before any
		# dialog could read it (same baked-value-scrub pattern as Envoyenable).
		parent.Embody.store('_suppress_dialogs', True)

		# Skip all pre-save processing in Perform Mode.
		# The .toe still saves normally via TD -- Embody's externalization pipeline is bypassed.
		if parent.Embody.ext.Embody._performMode:
			parent.Embody.ext.Embody.Log('Perform Mode -- skipping pre-save externalization', 'INFO')
			return

		try:
			_runPreSaveExternalization()
		finally:
			# The save's unanswered palette prompts as ONE WARNING, after
			# every export ran (issue #109 review).
			try:
				parent.Embody.ext.TDXN.flushPaletteUnanswered()
			except Exception:
				pass
	except Exception as e:
		try:
			parent.Embody.ext.Embody.Log(
				f'Pre-save externalization failed (save will continue): {e}',
				'ERROR')
		except Exception:
			# Log itself failed -- fall back to print so the message reaches textport
			print(f'Embody > Pre-save externalization failed: {e}')


def _runPreSaveExternalization():
	# An async export still in flight would race the strip: its worker's
	# os.replace lands after Phase 1 exported, tracked and
	# fingerprinted the same file, and its success hook then tracks a COMP
	# the strip has just emptied (TDXN review 2026-08-30). The save
	# re-exports everything anyway, so cancel it.
	try:
		tdxn = parent.Embody.ext.TDXN
		# Per-save report state: each save's job record names its own
		# unanswered palette clones and dropped companions (issue #109).
		for name in ('_palette_unanswered_warned', '_palette_unanswered_pending',
					 '_companion_drop_logged'):
			bucket = getattr(tdxn, name, None)
			if bucket is not None:
				bucket.clear()
		state = getattr(tdxn, '_export_state', None)
		if state and not state.get('done'):
			parent.Embody.ext.Embody.Log(
				'Cancelling an in-flight async TDXN export: the save '
				'exports every tracked COMP itself', 'WARNING')
			tdxn.cancelExport()
	except Exception as e:
		parent.Embody.ext.Embody.Log(
			f'Could not cancel the async export before save: {e}', 'WARNING')

	# Suppress the delayed Refresh pulse - the continuity check must NOT
	# fire during the strip/restore window or it will delete files for
	# temporarily-missing operators inside TDXN COMPs.
	parent.Embody.ext.Embody.Update(suppress_refresh=True)

	# Master TDXN mode: when Off, skip the entire TDXN pre-save pipeline
	# (export, strip, restore). .tdn files on disk stay untouched.
	mode = parent.Embody.ext.Embody._tdxnMode()
	if mode == 'off':
		parent.Embody.ext.Embody.Log(
			'TDXN mode=off -- skipping pre-save TDXN strip/export', 'INFO')
		return

	# TDXN content report: storage a .tdxn cannot hold, DATs no copy keeps.
	# Its own boundary -- a bug here must never skip Phase 1 or the strip,
	# which would leave every .tdxn stale (issue #109).
	try:
		parent.Embody.ext.Embody._checkTDXNContentSafety()
	except Exception as e:
		try:
			parent.Embody.ext.Embody.Log(
				f'TDXN content check failed (export continues): {e}', 'ERROR')
		except Exception:
			print(f'Embody > TDXN content check failed (export continues): {e}')

	tdxn_comps = parent.Embody.ext.Embody._getTDXNStrategyComps()
	if not tdxn_comps:
		return

	# Phase 1: Export current in-memory state to .tdn files, but only
	# if the content actually changed. Skipping unchanged COMPs avoids
	# noisy git diffs from volatile header fields (build, generator,
	# td_build).
	exported = []
	not_landed = []   # tracked COMPs whose save-time export did not land
	for comp_path, rel_tdxn_path in tdxn_comps:
		comp = op(comp_path)
		if not comp:
			continue
		# An empty COMP has nothing to strip, but its file must stay current:
		# a stripped ancestor's restore re-imports it from that file
		# (_postSaveRestoreExtras). The empty guard keeps a transiently
		# emptied shell from overwriting a good file.
		has_children = bool(comp.findChildren(depth=1, includeUtility=True))
		try:
			abs_path = str(parent.Embody.ext.Embody.buildAbsolutePath(rel_tdxn_path))
			if not has_children and parent.Embody.ext.Embody._refusesEmptyTDXNOverwrite(
					comp, abs_path, log=False):
				not_landed.append(comp_path)
				continue

			# Export to dict only (no file write yet)
			result = parent.Embody.ext.TDXN.ExportNetwork(
				root_path=comp_path, output_file=None)
			if not result.get('success'):
				parent.Embody.ext.Embody.Log(
					f'Pre-save export failed for {comp_path}: '
					f'{result.get("error")}', 'ERROR')
				not_landed.append(comp_path)
				continue

			new_tdxn = result['tdn']

			# Compare against existing file - skip write if content unchanged
			existing_tdxn = parent.Embody.ext.TDXN._read_existing_tdxn(abs_path)
			if existing_tdxn and parent.Embody.ext.TDXN._tdxn_content_equal(
					new_tdxn, existing_tdxn):
				if has_children:
					exported.append((comp_path, rel_tdxn_path))
				continue

			# Content changed (or first export) - write to disk
			content = parent.Embody.ext.TDXN._compact_json_dumps(new_tdxn)
			backup_root = str(project.folder)
			write_result = parent.Embody.ext.TDXN._safe_write_tdxn(
				abs_path, content, backup_root)
			if not write_result.get('success'):
				parent.Embody.ext.Embody.Log(
					f'Pre-save write failed for {comp_path}: '
					f'{write_result.get("error")}', 'ERROR')
				not_landed.append(comp_path)
				continue
			# Rotation failed but the write landed -- that file has no
			# recovery copy. Main thread here (TD's save handler).
			if write_result.get('backup_error'):
				parent.Embody.ext.Embody.Log(
					f'Backup rotation FAILED for {abs_path} '
					f'({write_result["backup_error"]}) -- the write '
					f'succeeded but had no recovery copy', 'WARNING')

			# Track export and update fingerprint
			parent.Embody.ext.TDXN._trackTDXNExport(
				comp_path, abs_path,
				build_num=new_tdxn.get('build'),
				touch_build=f'{app.version}.{app.build}')
			parent.Embody.ext.Embody._storeTDXNFingerprint(comp)
			if has_children:
				exported.append((comp_path, rel_tdxn_path))
		except Exception as e:
			parent.Embody.ext.Embody.Log(
				f'Pre-save export error for {comp_path}: {e}', 'ERROR')
			not_landed.append(comp_path)

	# A stripped root destroys every COMP inside it. One whose own export
	# did not land would come back from a stale (or no) file, so its root
	# stays unstripped this save: a larger .toe, nothing lost.
	if not_landed:
		kept = [p for p, _ in exported
			if any(n.startswith(p.rstrip('/') + '/') for n in not_landed)]
		if kept:
			exported = [e for e in exported if e[0] not in kept]
			parent.Embody.ext.Embody.Log(
				f'Not stripping {", ".join(kept)} this save: a TDXN COMP '
				f'inside did not export ({", ".join(not_landed)})', 'WARNING')

	# Phase 2: Strip children from exported COMPs so the .toe stays small.
	# Only strip COMPs whose export succeeded - stripping without a valid
	# .tdn on disk would permanently destroy the children.
	# Gated on Tdxnmode: Export mode skips strip entirely (.toe is truth).
	# Full mode runs strip when Tdxnstriponsave is on.
	if mode != 'full':
		parent.Embody.ext.Embody.Log(
			'TDXN mode=export -- skipping Phase 2 strip', 'DEBUG')
		return
	if not parent.Embody.par.Tdxnstriponsave.eval():
		return

	# Save pane owner paths that fall inside TDXN COMPs before stripping.
	# After restore, we re-navigate orphaned panes back to the rebuilt COMP.
	tdxn_paths = [cp for cp, _ in exported]
	pane_restore = {}
	try:
		for pane in ui.panes:
			if hasattr(pane, 'owner') and pane.owner:
				owner_path = pane.owner.path
				for tp in tdxn_paths:
					if owner_path == tp or owner_path.startswith(tp + '/'):
						pane_restore[pane.id] = owner_path
						break
	except Exception:
		pass  # Non-critical -- pane restoration is best-effort
	if pane_restore:
		parent.Embody.store('_tdn_pane_restore', pane_restore)

	# Sort deepest-first so nested TDXN COMPs (e.g. /META/geo1) are
	# stripped before their parent (/META) destroys them. Without this,
	# the parent's StripCompChildren destroys the nested COMP before it
	# can be tracked in stripped_info, so post-save never restores it.
	exported_by_depth = sorted(
		exported, key=lambda x: x[0].count('/'), reverse=True)

	# Pre-stage the restore list BEFORE stripping. Each entry in `exported`
	# corresponds to a successful .tdn export (Phase 1 only appended after
	# successful write/track/fingerprint), so every entry is safe for post-save
	# reconstruction. Storing up-front means a mid-strip crash -- caught by
	# onProjectPreSave's fail-safe boundary -- still leaves post-save with a
	# complete restore list. Entries already-stripped get rebuilt from .tdn;
	# entries not-yet-reached are no-op rebuilds (their children survive
	# untouched in the live session because strip never ran on them).
	# Without this pre-stage, a mid-strip crash destroyed children with no
	# recovery list, leaving the live session broken until manual
	# ReconstructTDXNComps() or reopen (the .tdn files on disk are still the
	# source of truth, so saved data is never lost -- but session integrity is).
	if exported_by_depth:
		parent.Embody.store('_tdn_stripped_paths', list(exported_by_depth))
		extras = _postSaveRestoreExtras(tdxn_comps, exported_by_depth)
		if extras:
			parent.Embody.store('_tdn_restore_extras', extras)
	# read once for the whole strip: see TDXNExt.exportingCHOPs
	exporting = parent.Embody.ext.TDXN.exportingCHOPs()
	for comp_path, rel_tdxn_path in exported_by_depth:
		comp = op(comp_path)
		if comp:
			parent.Embody.ext.Embody.stripCompChildren(comp, exporting)
	return

def _postSaveRestoreExtras(tdxn_comps, exported):
	"""(path, rel, op id) of every live tracked TDXN COMP under a stripped
	one that was not stripped itself. The ancestor's strip destroys it and
	the ancestor's file holds only its tdn_ref -- no custom pars since
	6.2.71 -- so a rebuilt shell must be re-imported from its own file (a
	childless parameter holder lost its pars on every Ctrl+S). The id tells
	post-save whether the strip really destroyed it."""
	roots = [p for p, _ in exported]
	done = set(roots)
	extras = []
	for p, rel in tdxn_comps:
		if p in done or not any(
				p.startswith(r.rstrip('/') + '/') for r in roots):
			continue
		comp = op(p)
		if comp is not None:
			extras.append((p, rel, comp.id))
	return extras

def _restoreStrippedComp(comp_path, rel_path, expect_id=None,
		still_erroring=None, exporters=None):
	"""Re-import one COMP from its .tdxn after the save. A failure,
	including an {'error'} result, falls back to the newest backup -- only
	while the COMP is still empty, so a late failure never swaps a built
	network for an older file. expect_id (an extra): the op id before the
	strip; the same op means the strip never destroyed it, so live work is
	kept."""
	abs_path = None
	try:
		if not rel_path:
			parent.Embody.ext.Embody.Log(
				f'Post-save restore: no TDXN file path for {comp_path}', 'WARNING')
			return False
		if expect_id is not None:
			comp = op(comp_path)
			if comp is None:
				parent.Embody.ext.Embody.Log(
					f'Post-save restore: {comp_path} is missing', 'WARNING')
				return False
			if comp.id == expect_id:
				return False
		abs_path = parent.Embody.ext.Embody.buildAbsolutePath(rel_path)
		if not abs_path.is_file():
			parent.Embody.ext.Embody.Log(
				f'Post-save restore: .tdn file missing: {rel_path}', 'WARNING')
			return False
		tdxn_doc = parent.Embody.ext.TDXN.tdxn_load(
			abs_path.read_text(encoding='utf-8'))
		# restore_tdxn_shells=False: _restoreStripped imports every COMP
		# itself -- Phase 8.6 would double-import nested comps on every Ctrl+S.
		result = parent.Embody.ext.TDXN.ImportNetwork(
			target_path=comp_path, tdn=tdxn_doc, clear_first=True,
			restore_file_links=True, restore_tdxn_shells=False)
		if result.get('error'):
			raise RuntimeError(result['error'])
		if still_erroring is not None:
			still_erroring.extend(result.get('still_erroring', ()))
		if exporters is not None:
			exporters.extend(result.get('exporters', ()))
		return True
	except Exception as e:
		# print() as backup - Log may fail if extensions are reinitializing
		print(f'Embody > Post-save restore failed for {comp_path}: {e}')
		try:
			parent.Embody.ext.Embody.Log(
				f'Post-save restore failed for {comp_path}: {e}', 'ERROR')
		except Exception:
			pass
		if abs_path is None:
			return False
		comp = op(comp_path)
		if comp is not None and any(
				c.type != 'annotate' for c in comp.children):
			parent.Embody.ext.Embody.Log(
				f'Post-save restore of {comp_path} failed after building '
				f'its network: kept it, no rollback to an older backup. '
				f'Reload it from {abs_path.name} to be sure.', 'ERROR')
			return False
		# Attempt rollback from backup .tdn
		try:
			# Finder, not the raw path builder: falls back to .bak2
			# and to the legacy .tdn_backup/ dir, so an upgraded
			# project keeps its recovery net.
			backup_path = parent.Embody.ext.TDXN._find_existing_backup_instance(
				str(abs_path))
			if backup_path is not None:
				backup_tdxn = parent.Embody.ext.TDXN.tdxn_load(
					backup_path.read_text(encoding='utf-8'))
				rb = parent.Embody.ext.TDXN.ImportNetwork(
					target_path=comp_path, tdn=backup_tdxn,
					clear_first=True, restore_file_links=True,
					restore_tdxn_shells=False)
				if rb.get('error'):
					raise RuntimeError(rb['error'])
				# Name the file: the fallback chain can land on an
				# older generation, and a silent revert to a stale
				# network is its own data loss.
				import datetime as _dt
				when = _dt.datetime.fromtimestamp(
					backup_path.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
				parent.Embody.ext.Embody.Log(
					f'Rolled back {comp_path} from {backup_path} (saved '
					f'{when})', 'ERROR')
		except Exception as rb_e:
			print(f'Embody > Rollback also failed for {comp_path}: {rb_e}')
			try:
				parent.Embody.ext.Embody.Log(
					f'Rollback also failed for {comp_path}: {rb_e}', 'ERROR')
			except Exception:
				pass
		return False

def _restoreStripped():
	"""Rebuild every COMP the pre-save strip emptied, plus the extras that
	came back as bare shells, shallowest first: a parent recreates a nested
	COMP's shell before that COMP's own import fills it. Returns whether
	anything was stripped."""
	stripped = parent.Embody.fetch('_tdn_stripped_paths', [], search=False)
	extras = parent.Embody.fetch('_tdn_restore_extras', [], search=False)
	parent.Embody.unstore('_tdn_stripped_paths')
	parent.Embody.unstore('_tdn_restore_extras')
	entries = [tuple(e) for e in extras]   # (path, rel, op id)
	for entry in stripped:
		# Stored (comp_path, rel_tdxn_path) pairs; a plain string is legacy.
		if isinstance(entry, (list, tuple)) and len(entry) == 2:
			comp_path, rel_path = entry
		else:
			comp_path = entry
			try:
				rel_path = parent.Embody.ext.Embody._getStrategyFilePath(
					comp_path, 'tdn')
			except Exception:
				rel_path = None
		entries.append((comp_path, rel_path, None))
	still_erroring, exporters = [], []
	for comp_path, rel_path, expect_id in sorted(
			entries, key=lambda e: e[0].count('/')):
		_restoreStrippedComp(
			comp_path, rel_path, expect_id, still_erroring, exporters)
	# once every COMP is back: see TDXNExt.rearmExports, recookStaleErrors
	parent.Embody.ext.TDXN.rearmExports(exporters)
	parent.Embody.ext.TDXN.recookStaleErrors(still_erroring)
	return bool(stripped)

def onProjectPostSave():
	# Lift the save-time dialog suppression once the post-save restore AND the
	# deferred Envoy restart (delayFrames=30 below) + its reinit/Verify/deferred
	# prompt window have all elapsed. Generous delay so no late reinit re-queues a
	# modal; scheduled up-front via run() so every return path still clears it and
	# a stuck flag can never outlive the save.
	run(f"op('{parent.Embody}').unstore('_suppress_dialogs')", delayFrames=120)

	# The save that just completed is the strongest form of "work reached
	# disk" -- reset the Saved counter to NOW. Only the auto-checkpoint
	# engine and the startup seed wrote this status before, so the readout
	# kept the last checkpoint's age straight through a Ctrl+S and told a
	# user who had JUST saved that their work was hours old (field
	# question, 2026-08-11; the smoke's ready flag showed the same:
	# autosavestatus stayed 'Idle' across the harness's own save).
	try:
		parent.Embody.ext.Embody._setAutosaveStatus(
			'Saved ' + parent.Embody.ext.Embody._autosaveClock())
	except Exception as e:
		print(f'Embody > post-save Saved stamp failed: {e}')
	# Restore children that were stripped during pre-save.
	# Re-import from the just-exported .tdn files to keep the session intact.
	# In Export/Off modes no strip runs, so stripped is empty -- but we still
	# need to re-store _init_complete and restart Envoy below.
	try:
		stripped = _restoreStripped()
	except Exception as e:
		# never skip _init_complete or the Envoy restart below
		print(f'Embody > Post-save restore failed: {e}')
		stripped = True
	# Restore pane owners that were orphaned during strip
	pane_restore = parent.Embody.fetch('_tdn_pane_restore', {}, search=False)
	if pane_restore:
		parent.Embody.unstore('_tdn_pane_restore')
		try:
			for pane in ui.panes:
				saved_path = pane_restore.get(pane.id)
				if saved_path:
					target = op(saved_path)
					if target:
						pane.owner = target
		except Exception:
			pass  # Non-critical -- pane restoration is best-effort

	# Re-store _init_complete -- pre-save cleared it to avoid baking into
	# the .tox, but the running session still needs it for parexec.
	parent.Embody.store('_init_complete', True)

	# Refresh td_build pin -- the TD that just saved is the one downstream
	# users should launch with on a fresh clone.
	try:
		parent.Embody.ext.Embody._writeProjectJson()
	except Exception as e:
		print(f'Embody > project.json update failed: {e}')

	# A catalog scanned while the project was unsaved was held in memory
	# (the unsaved-project write gate); the project now has its real
	# root, so land it there.
	try:
		parent.Embody.ext.CatalogManager._flushDeferredCatalog()
	except Exception as e:
		print(f'Embody > deferred catalog flush failed: {e}')

	# Additions deferred by the same gate (the fresh-install
	# externalizations table, at minimum) self-heal on the next Update
	# sweep -- but the post-save Refresh does not process additions, so
	# on the FIRST save give them one. The never-externalized table
	# (empty file par) is the marker of that deferred state; on every
	# ordinary save this is False and nothing extra runs.
	try:
		_tbl = parent.Embody.ext.Embody.Externalizations
		if _tbl is not None and not _tbl.par.file.eval():
			run(f"op('{parent.Embody}').ext.Embody.Update()", delayFrames=10)
	except Exception as e:
		print(f'Embody > deferred additions kick failed: {e}')

	# Walk the envoy.json registry forward across TD's save-time version
	# bump (e.g. Foo-5.398.toe -> Foo-5.399.toe). When Envoy doesn't
	# restart (Off/Export modes, no strip), the registry would otherwise
	# stay pointed at the now-renamed .toe, leaving the bridge unable to
	# locate the live instance. Idempotent when the basename hasn't
	# changed.
	try:
		if parent.Embody.par.Envoyenable.eval():
			parent.Embody.ext.Envoy.RefreshRegistry()
	except Exception as e:
		print(f'Embody > RefreshRegistry failed: {e}')

	# In Perform Mode, nothing was stripped, so skip post-save refresh/restart.
	if parent.Embody.ext.Embody._performMode:
		return

	# Safe to refresh now - all stripped COMPs have been restored
	run(f"op('{parent.Embody}').par.Refresh.pulse()", delayFrames=1)

	# Restart Envoy only if the save strip actually ran (Full mode with
	# tracked TDXN COMPs). The strip triggers an extension reinit that
	# signals Envoy's shutdown event -- the server thread exits and must
	# be restarted. In Off/Export modes nothing is stripped, no reinit
	# fires, and Envoy stays healthy -- don't tear down the MCP server
	# for no reason.
	if stripped and parent.Embody.par.Envoyenable.eval():
		# Clear stale state so Start() doesn't bail with "already running"
		parent.Embody.store('envoy_running', False)
		parent.Embody.par.Envoystatus = 'Restarting after save...'
		run(f"op('{parent.Embody}').ext.Envoy.Start()",
			fromOP=parent.Embody, delayFrames=30)
	return
