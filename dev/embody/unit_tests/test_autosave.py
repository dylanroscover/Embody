"""
Test suite: Auto-save / crash checkpoint engine.

Covers the synchronous checkpoint path and its supporting machinery:
- ExportNetwork skip_cleanup (TDXNExt) -- skips the save-time warnings
- EmbodyExt.checkpoint() -- frame-cheap synchronous .tdn write + clean mark
- the touched-boundary recorder (NoteCheckpointTouch walk-up resolution)
- the idle-settle drain queue (_pending_checkpoint_roots)
- export-mode missing-only recovery (_recoverMissingTDXNComps)
- the checkpoint-relevant mutating set (EnvoyExt)
- the pre-risky guard

Each test that externalizes a COMP cleans up its .tdn + tsv row in tearDown.
"""

import os
import inspect
from pathlib import Path

runner_mod = op.unit_tests.op('TestRunnerExt').module
EmbodyTestCase = runner_mod.EmbodyTestCase


class TestAutosave(EmbodyTestCase):

    def setUp(self):
        self._tdxn_cleanup = []  # (comp_path, abs_tdxn)
        ext = self.embody_ext
        ext._pending_checkpoint_roots.clear()
        ext._autosave_armed = False
        ext._coarse_checkpoint_due = False
        ext._coarse_sweep_cursor = None
        ext._coarse_sweep_ctx = None
        # Several tests below reach code that early-returns when auto-save is
        # off, so they would pass or fail on a USER PREFERENCE rather than on
        # the behaviour under test. Force it on for the suite and put the
        # user's setting back in tearDown.
        self._autosave_par_was = None
        par = getattr(self.embody.par, 'Autosave', None)
        if par is not None:
            self._autosave_par_was = par.eval()
            par.val = True

    def tearDown(self):
        ext = self.embody_ext
        tdxn = self.embody.ext.TDXN
        for comp_path, abs_tdxn in self._tdxn_cleanup:
            try:
                ext._removeTDXNStrategy(comp_path, delete_file=True)
            except Exception:
                pass
            try:
                if abs_tdxn and os.path.isfile(abs_tdxn):
                    os.remove(abs_tdxn)
            except OSError:
                pass
            try:
                # EXACT mirrored paths, never an rglob on the basename:
                # this is the LIVE project's backup dir, and a test COMP
                # that happens to share a basename with a real one would
                # unlink the real project's only recovery copy.
                # _backup_candidates covers both dirs, both generations,
                # and both network suffixes.
                for bak in tdxn._backup_candidates(
                        abs_tdxn, str(project.folder)):
                    if bak.is_file():
                        bak.unlink()
            except Exception:
                pass
        ext._pending_checkpoint_roots.clear()
        ext._autosave_armed = False
        # DISARM, do not merely un-flag. Arming schedules a real run() drain
        # against the LIVE project, and clearing the flags does not cancel it:
        # a drain that fires after the suite has moved on sweeps every tracked
        # root and can write .tdn files mid-run -- with Filecleanup forced to
        # 'delete' by the runner, which is the amplifier behind the 2026-07-01
        # data loss. Bumping the generation is the invalidation the code itself
        # provides (_autosaveDrain returns immediately on a stale gen).
        ext._coarse_checkpoint_due = False
        # A live cursor would let a later drain resume THIS suite's sweep.
        ext._coarse_sweep_cursor = None
        ext._coarse_sweep_ctx = None
        ext._autosave_gen += 1
        if getattr(self, '_autosave_par_was', None) is not None:
            par = getattr(self.embody.par, 'Autosave', None)
            if par is not None:
                par.val = self._autosave_par_was
        super().tearDown()

    def _make_tdxn(self, name):
        """Create + externalize a small TDXN COMP in the sandbox; track for cleanup."""
        ext = self.embody_ext
        comp = self.sandbox.create(baseCOMP, name)
        comp.create(noiseTOP, 'n1')
        ext.applyTagToOperator(comp, self.embody.par.Tdxntag.val)
        ext.externalizeImmediate(comp)
        rel = ext._getStrategyFilePath(comp.path, 'tdn')
        abs_tdxn = str(ext.buildAbsolutePath(rel)) if rel else None
        self._tdxn_cleanup.append((comp.path, abs_tdxn))
        return comp, abs_tdxn

    def _make_nested_tdxn(self, parent_name, child_name):
        """A TDXN COMP holding a child that is SEPARATELY TDXN-externalized.

        The parent's .tdn carries only a tdn_ref for that child, so the child's
        contents live in the child's own file -- the boundary the fingerprint
        must respect.
        """
        ext = self.embody_ext
        parent = self.sandbox.create(baseCOMP, parent_name)
        child = parent.create(baseCOMP, child_name)
        child.create(noiseTOP, 'inner')
        for comp in (child, parent):     # child first: parent refs it
            ext.applyTagToOperator(comp, self.embody.par.Tdxntag.val)
            ext.externalizeImmediate(comp)
            rel = ext._getStrategyFilePath(comp.path, 'tdn')
            self._tdxn_cleanup.append(
                (comp.path, str(ext.buildAbsolutePath(rel)) if rel else None))
        return parent, child

    # --- Stage 1: skip_cleanup ---

    def test_export_network_has_skip_cleanup_param(self):
        sig = inspect.signature(self.embody.ext.TDXN.ExportNetwork)
        self.assertIn('skip_cleanup', sig.parameters)
        self.assertEqual(sig.parameters['skip_cleanup'].default, False)

    # --- Core: Checkpoint ---

    def test_checkpoint_writes_and_marks_clean(self):
        comp, abs_tdxn = self._make_tdxn('cp_writes')
        ok = self.embody_ext.checkpoint(comp.path)
        self.assertTrue(ok)
        self.assertTrue(os.path.isfile(abs_tdxn))
        self.assertEqual(self.embody_ext.Externalizations[comp.path, 'dirty'].val, '',
                         'tsv dirty cell stays blank (runtime-only, 2026-08-20)')
        self.assertEqual(self.embody_ext.dirtyState(comp.path), '',
                         'checkpoint clears the runtime dirty flag')

    def test_checkpoint_captures_current_state(self):
        comp, abs_tdxn = self._make_tdxn('cp_state')
        comp.op('n1').par.period = 12.5
        self.embody_ext.checkpoint(comp.path)
        doc = self.embody.ext.TDXN.tdxn_load(open(abs_tdxn).read())
        period = None
        for o in doc.get('operators', []):
            if o.get('name') == 'n1':
                period = o.get('parameters', {}).get('period')
        self.assertEqual(period, 12.5)

    def test_checkpoint_returns_false_for_untracked(self):
        comp = self.sandbox.create(baseCOMP, 'cp_untracked')
        self.assertFalse(self.embody_ext.checkpoint(comp.path))

    # --- Stage 2: touched-boundary recorder ---

    def test_note_touch_resolves_child_to_boundary(self):
        comp, _ = self._make_tdxn('touch_res')
        ext = self.embody_ext
        ext._pending_checkpoint_roots.clear()
        ext.noteCheckpointTouch(comp.path + '/n1')
        self.assertIn(comp.path, ext._pending_checkpoint_roots)

    def test_note_touch_ignores_untracked_path(self):
        ext = self.embody_ext
        ext._pending_checkpoint_roots.clear()
        ext.noteCheckpointTouch('/no/such/op')
        self.assertEqual(len(ext._pending_checkpoint_roots), 0)

    # --- Stage 2b: the COARSE arm (execute_python has no path to resolve) ---

    def test_coarse_arm_sets_the_flag_and_arms_the_drain(self):
        """execute_python cannot name what it touched, so it arms a FLAG rather
        than a root -- the drain does the discovery once, after the burst."""
        ext = self.embody_ext
        ext._coarse_checkpoint_due = False
        ext._autosave_armed = False
        ext.noteCoarseCheckpointTouch()
        self.assertTrue(ext._coarse_checkpoint_due,
                        'coarse touch must mark a sweep due')
        self.assertTrue(ext._autosave_armed,
                        'coarse touch must arm the settle-drain')
        self.assertEqual(len(ext._pending_checkpoint_roots), 0,
                         'coarse touch queues NO root -- that is the point')

    def test_coarse_expansion_queues_only_dirty_roots(self):
        """The sweep must not enqueue every tracked root: writing a .tdn per
        agent call is the churn this design exists to avoid."""
        comp, _ = self._make_tdxn('coarse_dirty')
        ext = self.embody_ext
        # Scoped to OUR sandbox root, never a project-wide count: the live
        # project legitimately carries dirty roots from other work, and an
        # assertion of global cleanliness fails for reasons that have nothing
        # to do with the sweep (observed: 3 unrelated dirty roots).
        ext._pending_checkpoint_roots.clear()
        ext._queueDirtyTDXNRoots()
        self.assertNotIn(comp.path, ext._pending_checkpoint_roots,
                         'a freshly externalized (clean) root must NOT be queued')
        comp.op('n1').par.period = 9.0          # now genuinely dirty
        ext._pending_checkpoint_roots.clear()
        ext._queueDirtyTDXNRoots()
        self.assertIn(comp.path, ext._pending_checkpoint_roots,
                      'a changed root must be discovered by the sweep')

    def test_coarse_sweep_is_bounded(self):
        """One sweep can never become the frame cost it exists to avoid.

        Asserting the constant exists proves nothing -- the property is that
        the sweep RESPECTS it. Two genuinely dirty roots against a cap of one:
        drop the slice and both are queued.
        """
        ext = self.embody_ext
        a, _ = self._make_tdxn('cap_a')
        b, _ = self._make_tdxn('cap_b')
        a.op('n1').par.period = 4.0
        b.op('n1').par.period = 5.0
        ext._pending_checkpoint_roots.clear()
        ext._COARSE_SWEEP_CAP = 1        # instance shadow; removed below
        try:
            queued = ext._queueDirtyTDXNRoots()
        finally:
            del ext._COARSE_SWEEP_CAP    # back to the class attribute
        self.assertLessEqual(queued, 1,
                             'the sweep examined more roots than its cap allows')
        self.assertGreater(type(ext)._COARSE_SWEEP_CAP, 0,
                           'the shipped cap must still bound a real sweep')

    # --- the fingerprint's recursion boundary (must match the exporter) ---

    def test_boundary_tags_match_the_exporter(self):
        """TDXNExt stops the export at _hasTDXNTag / _hasTOXTag. If the
        fingerprint's boundary drifts from those tags the two disagree about
        what a .tdxn actually holds -- the whole class of bug here.

        The exporter accepts BOTH tag spellings (tdxnTags), so the boundary
        must too, or a COMP tagged with the other one is re-walked as
        content."""
        ext = self.embody_ext
        exporter = frozenset(op.Embody.ext.TDXN.tdxnTags())
        self.assertEqual(
            ext._extBoundaryTags(),
            exporter | frozenset((self.embody.par.Toxtag.eval(),)),
            "boundary tags must be exactly the exporter's TDXN + TOX tags")

    def test_fingerprint_boundary_honors_the_tag_not_just_the_path_set(self):
        """The regression this fixes.

        _getTDXNStrategyComps deliberately omits Embody, its ancestors and its
        descendants -- correct for strip/reconstruct, wrong as a fingerprint
        boundary. Driving the boundary off that path set made a parent re-walk
        a child whose content its own file merely references (/embody re-walked
        the entire Embody subtree: 188ms in one frame, and a byte-identical
        re-export every burst). The TAG is the authority.
        """
        parent, child = self._make_nested_tdxn('fp_tagonly', 'fp_tagchild')
        ext = self.embody_ext
        tags = ext._extBoundaryTags()
        # An EMPTY path set stands in for the excluded region: the child is
        # tagged, but absent from the set -- exactly the Embody-descendant case.
        before = ext._computeTDXNFingerprint(parent, set(), None, tags)
        child.op('inner').par.period = 3.25
        after = ext._computeTDXNFingerprint(parent, set(), None, tags)
        self.assertEqual(
            before, after,
            'a TDXN-tagged child must bound the walk even when the path set '
            'omits it')
        # ...and without the tag boundary it does NOT hold. This half fails if
        # the fix is ever reverted to a path-set-only boundary.
        before_old = ext._computeTDXNFingerprint(parent, set(), None, None)
        child.op('inner').par.period = 7.5
        after_old = ext._computeTDXNFingerprint(parent, set(), None, None)
        self.assertNotEqual(
            before_old, after_old,
            'path-set-only boundary should still over-walk -- if this passes, '
            'the test no longer proves the tag boundary does anything')

    def test_fingerprint_still_walks_an_untagged_child(self):
        """Guard against over-fixing: a child with no file of its own IS
        embedded in the parent's .tdn, so its edits must still dirty it."""
        comp, _ = self._make_tdxn('fp_embedded')
        inner = comp.create(baseCOMP, 'plain')
        inner.create(noiseTOP, 'deep')
        ext = self.embody_ext
        args = (ext._getTDXNPaths(), None, ext._extBoundaryTags())
        before = ext._computeTDXNFingerprint(comp, *args)
        inner.op('deep').par.period = 6.5
        after = ext._computeTDXNFingerprint(comp, *args)
        self.assertNotEqual(before, after,
                            'an embedded child must still move the fingerprint')

    # --- the sweep runs in per-frame slices ---

    def test_coarse_sweep_resumes_across_frames(self):
        """_COARSE_SWEEP_CAP bounds how MANY roots a sweep examines, never how
        long one frame spends: a single big root fingerprints in ~62ms, so the
        cap alone still left a 188ms frame. A budgeted call must leave the rest
        on the cursor, and resuming must not lose a dirty root."""
        comp, _ = self._make_tdxn('chunk_resume')
        comp.op('n1').par.period = 11.0          # genuinely dirty
        ext = self.embody_ext
        ext._pending_checkpoint_roots.clear()
        ext._coarse_sweep_cursor = None
        # Lift the cap for this test: it slices the roots alphabetically, and
        # the live project already carries more than the shipped 60, so our
        # sandbox root's presence in the slice would otherwise depend on how
        # many roots the project happens to have.
        ext._COARSE_SWEEP_CAP = 100000       # instance shadow; removed below
        try:
            ext._queueDirtyTDXNRoots(budget_ms=0.0)   # smallest possible slice
            self.assertIsNotNone(ext._coarse_sweep_cursor,
                                 'a budgeted sweep must leave a live cursor')
            self.assertIn(comp.path, ext._coarse_sweep_cursor,
                          'the dirty root must be in the sweep to begin with')
            guard = 0
            while ext._coarse_sweep_cursor is not None and guard < 100000:
                ext._queueDirtyTDXNRoots(budget_ms=0.0)
                guard += 1
        finally:
            del ext._COARSE_SWEEP_CAP        # back to the class attribute
        self.assertIsNone(ext._coarse_sweep_cursor,
                          'the sweep must finish and drop its cursor')
        self.assertIn(comp.path, ext._pending_checkpoint_roots,
                      'chunking must not lose a dirty root')

    def test_coarse_sweep_unbudgeted_completes_in_one_call(self):
        """Back-compat: no budget means the whole sweep, so every existing
        caller keeps its one-shot contract."""
        ext = self.embody_ext
        ext._coarse_sweep_cursor = None
        ext._queueDirtyTDXNRoots()
        self.assertIsNone(ext._coarse_sweep_cursor,
                          'an unbudgeted sweep must complete in one call')

    def test_coarse_sweep_drops_its_cursor_on_failure(self):
        """A sweep that raises must not leave a live cursor: the drain stays
        armed while one exists, so a broken sweep would resume every frame
        forever."""
        ext = self.embody_ext
        ext._coarse_sweep_cursor = None
        ext._queueDirtyTDXNRoots(budget_ms=0.0)
        self.assertIsNotNone(ext._coarse_sweep_cursor)
        ext._coarse_sweep_ctx = None        # force the context unpack to raise
        ext._queueDirtyTDXNRoots(budget_ms=0.0)
        self.assertIsNone(ext._coarse_sweep_cursor,
                          'a failed sweep must clear its cursor')

    # --- Stage 2d: the WIRING (the chokepoint must actually call all this) ---

    def test_arbitrary_code_tools_arm_the_coarse_sweep(self):
        """The wiring, not the helper: the MCP chokepoint must arm coarsely for
        BOTH tools that run arbitrary code. Deleting the branch leaves an agent
        session checkpointing nothing, which is the bug this whole stage fixes."""
        ext = self.embody_ext
        for operation in ('execute_python', 'exec_op_method'):
            ext._coarse_checkpoint_due = False
            ext._autosave_armed = False
            op.Embody.ext.Envoy._noteCheckpointActivity(operation, {}, None)
            self.assertTrue(ext._coarse_checkpoint_due,
                            f'{operation} must arm the coarse sweep')
            self.assertTrue(ext._autosave_armed,
                            f'{operation} must arm the settle-drain')
            self.assertEqual(len(ext._pending_checkpoint_roots), 0,
                             f'{operation} must queue NO root -- it has no path')

    def test_a_typed_op_still_arms_by_path_not_coarsely(self):
        """The coarse arm must not swallow the path-resolving branch: a tool
        that CAN name its root still queues that root and sweeps nothing."""
        comp, _ = self._make_tdxn('wired_typed')
        ext = self.embody_ext
        ext._coarse_checkpoint_due = False
        ext._pending_checkpoint_roots.clear()
        op.Embody.ext.Envoy._noteCheckpointActivity(
            'set_parameter', {'op_path': comp.op('n1').path}, None)
        self.assertIn(comp.path, ext._pending_checkpoint_roots,
                      'a typed op must queue the root it touched')
        self.assertFalse(ext._coarse_checkpoint_due,
                         'a typed op must NOT trigger the project-wide sweep')

    def test_both_arbitrary_code_tools_share_one_guard_set(self):
        """The arm and the pre-flush read the SAME set. Two literals would drift
        into 'one tool is guarded, the other is not' -- which is how
        exec_op_method sat unwatched while execute_python was fixed."""
        coarse = op.Embody.ext.Envoy._COARSE_CHECKPOINT_OPS
        self.assertIn('execute_python', coarse)
        self.assertIn('exec_op_method', coarse)
        # Read the DAT, not inspect.getsource: an extension class backed by a
        # DAT has no file the inspect module can find ("source code not
        # available"), which is why this assertion has to go to the source of
        # truth TD actually loaded.
        src = op.Embody.op('EnvoyExt').text
        self.assertIn('elif operation in self._COARSE_CHECKPOINT_OPS:', src,
                      'the pre-flush must gate on the shared set, not a literal')

    # --- Stage 2c: the pre-flush (ordering guard before arbitrary code) ---

    def test_flush_writes_queued_roots_and_clears_them(self):
        """A root queued by an earlier tool sits unwritten for up to the settle
        window; execute_python can crash TD inside it. Flush first."""
        comp, abs_tdxn = self._make_tdxn('flush_q')
        ext = self.embody_ext
        comp.op('n1').par.period = 3.0
        ext._pending_checkpoint_roots.clear()
        ext._pending_checkpoint_roots.add(comp.path)
        written = ext.flushPendingCheckpoints()
        self.assertGreaterEqual(written, 1, 'a queued root must be written')
        self.assertNotIn(comp.path, ext._pending_checkpoint_roots,
                         'a written root must leave the queue')

    def test_flush_is_a_no_op_when_nothing_is_queued(self):
        """The steady state: this runs before EVERY execute_python, so it must
        cost an empty-set check and never sweep for new dirt."""
        ext = self.embody_ext
        ext._pending_checkpoint_roots.clear()
        self.assertEqual(ext.flushPendingCheckpoints(), 0)
        self.assertEqual(len(ext._pending_checkpoint_roots), 0)

    # --- Stage 6: export-mode missing-only recovery ---

    def test_recover_missing_rebuilds_crash_lost_comp(self):
        comp, abs_tdxn = self._make_tdxn('recov')
        comp.op('n1').par.period = 4.0
        self.embody_ext.checkpoint(comp.path)
        comp_path = comp.path
        comp.destroy()  # simulate a crash: net loses it, .tdn + row persist
        self.assertIsNone(op(comp_path))
        self.embody_ext._recoverMissingTDXNComps()
        rebuilt = op(comp_path)
        self.assertIsNotNone(rebuilt)
        self.assertIsNotNone(rebuilt.op('n1'))

    def test_delete_purges_tracking_no_resurrection(self):
        # Deleting a tracked TDXN COMP must purge its row so recovery can't
        # resurrect it (the delete-undo guard). _delete_op calls
        # _purgeExternalizationTracking.
        comp, abs_tdxn = self._make_tdxn('del_undo')
        self.embody_ext.checkpoint(comp.path)
        comp_path = comp.path
        self.embody_ext._purgeExternalizationTracking(comp_path)
        comp.destroy()
        tracked = [cp for cp, _ in self.embody_ext._getTDXNStrategyComps()]
        self.assertNotIn(comp_path, tracked)
        self.embody_ext._recoverMissingTDXNComps()
        self.assertIsNone(op(comp_path))  # NOT resurrected

    # --- EnvoyExt: checkpoint-relevant mutating set ---

    def test_checkpoint_mutating_set_covers_destructive_ops(self):
        s = self.embody.ext.Envoy._CHECKPOINT_MUTATING_OPS
        for o in ('create_op', 'delete_op', 'disconnect_op', 'layout_children',
                  'set_annotation', 'set_parameter', 'import_network'):
            self.assertIn(o, s)
        # The two arbitrary-code tools stay out of THIS set because it resolves
        # a path and they have none to resolve -- they are armed coarsely
        # instead (see the Stage 2d wiring tests), not left unwatched.
        self.assertNotIn('execute_python', s)
        self.assertNotIn('exec_op_method', s)

    # --- pre-risky guard ---

    def test_prerisky_noop_on_nonclearing_import(self):
        # A non-clearing import destroys no state -> no checkpoint, no exception.
        before = set(self.embody_ext._pending_checkpoint_roots)
        self.embody_ext._preRiskyCheckpoint(
            'import_network', {'target_path': '/x', 'clear_first': False})
        self.assertEqual(set(self.embody_ext._pending_checkpoint_roots), before)

    # --- gates: save window + Perform Mode ---

    def test_save_window_gates_checkpoint(self):
        # Table mutation during the save window is fatal -- Checkpoint must bail.
        comp, abs_tdxn = self._make_tdxn('savewin')
        self.embody.store('_suppress_dialogs', True)
        try:
            ok = self.embody_ext.checkpoint(comp.path)
            self.assertFalse(ok)
        finally:
            self.embody.unstore('_suppress_dialogs')

    def test_perform_mode_bypasses_engine(self):
        comp, _ = self._make_tdxn('perf')
        ext = self.embody_ext
        par = self.embody.par.Performmode  # _performMode reads this par
        old = par.eval()
        par.val = True
        try:
            self.assertTrue(ext._performMode)
            self.assertFalse(ext.checkpoint(comp.path))
            ext._pending_checkpoint_roots.clear()
            ext.noteCheckpointTouch(comp.path + '/n1')
            self.assertEqual(len(ext._pending_checkpoint_roots), 0)
        finally:
            par.val = old

    # --- delete-undo prefix-sibling safety ---

    def test_purge_does_not_over_purge_prefix_sibling(self):
        comp, _ = self._make_tdxn('cp')
        sib, _ = self._make_tdxn('cp2')   # shares the 'cp' prefix
        self.embody_ext._purgeExternalizationTracking(comp.path)
        tracked = [p for p, _ in self.embody_ext._getTDXNStrategyComps()]
        self.assertNotIn(comp.path, tracked)
        self.assertIn(sib.path, tracked)  # sibling must survive

    def test_purge_removes_non_tdxn_rows(self):
        # delete_op on an externalized DAT must remove its table row --
        # previously only TDXN rows were purged, leaving an orphan row + file
        # behind until a Refresh sweep (issue #57 follow-up, 2026-07-16).
        # The row removal is synchronous (asserted here); the file deletion
        # is deferred via run(..., delayFrames=5) like the TDXN path, so it
        # cannot be observed inside a synchronous test -- clean it manually.
        dat = self.sandbox.create(textDAT, 'purge_dat')
        dat.text = '# purge me'
        ext = self.embody_ext
        ext.applyTagToOperator(dat, self.embody.par.Pytag.eval())
        ext.externalizeImmediate(dat)
        dat_path = dat.path
        table = ext.Externalizations
        rows = [i for i in range(1, table.numRows)
                if table[i, 'path'].val == dat_path]
        self.assertEqual(len(rows), 1, 'externalize should add one row')
        rel = table[rows[0], 'rel_file_path'].val
        abs_file = ext.buildAbsolutePath(ext.normalizePath(rel)).resolve()
        try:
            self.assertTrue(abs_file.is_file(),
                            'externalized file should exist')
            ext._purgeExternalizationTracking(dat_path)
            dat.destroy()
            rows_after = [i for i in range(1, table.numRows)
                          if table[i, 'path'].val == dat_path]
            self.assertEqual(rows_after, [],
                             'row must be purged with the op (any strategy)')
        finally:
            # The deferred _delete fires ~5 frames later and no-ops if the
            # file is already gone; remove it now so no orphan outlives the
            # test regardless of assertion outcome. Same for the table row:
            # a failed assertion must not leave an orphan row for a destroyed
            # sandbox op in the LIVE externalizations table.
            try:
                abs_file.unlink()
            except OSError:
                pass
            for i in range(table.numRows - 1, 0, -1):
                if table[i, 'path'].val == dat_path:
                    table.deleteRow(i)

    # --- recorder end-to-end (through _noteCheckpointActivity) ---

    def test_recorder_endtoend_resolves_and_queues(self):
        comp, _ = self._make_tdxn('rec_e2e')
        ext = self.embody_ext
        ext._pending_checkpoint_roots.clear()
        # drive the EnvoyExt chokepoint recorder for a real op shape
        self.embody.ext.Envoy._noteCheckpointActivity(
            'set_parameter', {'op_path': comp.path + '/n1'}, {'success': True})
        self.assertIn(comp.path, ext._pending_checkpoint_roots)

    def test_recorder_ignores_readonly_ops(self):
        comp, _ = self._make_tdxn('rec_ro')
        ext = self.embody_ext
        ext._pending_checkpoint_roots.clear()
        self.embody.ext.Envoy._noteCheckpointActivity(
            'get_op', {'op_path': comp.path + '/n1'}, {'success': True})
        self.assertEqual(len(ext._pending_checkpoint_roots), 0)

    # --- drain gen-token (superseded re-arm collapses) ---

    def test_drain_stale_gen_is_noop(self):
        ext = self.embody_ext
        comp, _ = self._make_tdxn('gen')
        ext._pending_checkpoint_roots.clear()
        ext._pending_checkpoint_roots.add(comp.path)
        ext._autosave_gen = 5
        # a stale generation must NOT drain
        ext._autosaveDrain(3)
        self.assertIn(comp.path, ext._pending_checkpoint_roots)

    # --- nested TDXN child recovery (the missing-at-start fix) ---

    def test_recover_nested_tdxn_child(self):
        ext = self.embody_ext
        parent = self.sandbox.create(baseCOMP, 'np')
        parent.create(noiseTOP, 'pn')
        child = parent.create(baseCOMP, 'nc')
        child.create(rampTOP, 'cn')
        for c in (parent, child):
            ext.applyTagToOperator(c, self.embody.par.Tdxntag.val)
            ext.externalizeImmediate(c)
            rel = ext._getStrategyFilePath(c.path, 'tdn')
            self._tdxn_cleanup.append((c.path, str(ext.buildAbsolutePath(rel)) if rel else None))
        ext.checkpoint(parent.path)
        ext.checkpoint(child.path)
        ppath, cpath = parent.path, child.path
        parent.destroy()  # destroys child too -- both missing
        self.assertIsNone(op(ppath))
        ext._recoverMissingTDXNComps()
        # parent AND nested child must be rebuilt with their OWN content
        self.assertIsNotNone(op(ppath))
        self.assertIsNotNone(op(cpath), 'nested child not rebuilt')
        self.assertIsNotNone(op(cpath + '/cn'), 'nested child left an empty shell')

    # --- enabled toggle ---

    def test_coarse_sweep_rotates_so_a_capped_project_starves_nothing(self):
        """TDXN review 2026-08-30: the cap was a fixed sorted PREFIX, so with
        more roots than the cap every /specimen_lab root was never examined.
        Consecutive sweeps must rotate through the whole ring."""
        ext = self.embody_ext
        a, _ = self._make_tdxn('rot_a')
        b, _ = self._make_tdxn('rot_b')
        a.op('n1').par.period = 4.0
        b.op('n1').par.period = 5.0
        ext._pending_checkpoint_roots.clear()
        ext._coarse_sweep_cursor = None
        ext._COARSE_SWEEP_CAP = 1        # instance shadow; removed below
        try:
            total = len(set(ext._getTDXNPaths()) | set(ext._tdn_fingerprints.keys()))
            for _ in range(total + 2):
                ext._queueDirtyTDXNRoots()
                if {a.path, b.path} <= ext._pending_checkpoint_roots:
                    break
        finally:
            del ext._COARSE_SWEEP_CAP
        self.assertIn(a.path, ext._pending_checkpoint_roots,
                      'rotation must reach every root within one full ring')
        self.assertIn(b.path, ext._pending_checkpoint_roots,
                      'rotation must reach every root within one full ring')

    def test_coarse_sweep_prunes_baselines_of_deleted_comps(self):
        """Dead fingerprint keys rode in COMP storage forever and consumed
        sweep slots (14 of them in the dev project, TDXN review 2026-08-30)."""
        ext = self.embody_ext
        ext._tdn_fingerprints['/nonexistent_fp_probe_root'] = ('x',)
        ext._coarse_sweep_cursor = None
        ext._queueDirtyTDXNRoots()
        self.assertNotIn('/nonexistent_fp_probe_root', ext._tdn_fingerprints,
                         'a baseline whose COMP is gone must be pruned by the sweep')

    def test_autosave_enabled_reflects_toggle(self):
        p = getattr(self.embody.par, 'Autosave', None)
        self.assertIsNotNone(p)
        old = p.eval()
        try:
            p.val = True
            self.assertTrue(self.embody_ext._autosaveEnabled())
            p.val = False
            self.assertFalse(self.embody_ext._autosaveEnabled())
        finally:
            p.val = old

    def test_a_copy_moves_into_its_own_file_when_it_gets_a_row(self):
        """Tag and no row: the copy is content of its parent's file. The
        row an Update gives it turns that into a reference, and the parent
        reads dirty until its file says so (issue #209)."""
        import hashlib
        ext = self.embody_ext
        load = self.embody.op('TDXNExt').module.tdxn_load
        parent, child = self._make_nested_tdxn('cp_parent', 'cp_child')
        files = dict(self._tdxn_cleanup)

        def entry(name):
            doc = load(Path(files[parent.path]).read_text(encoding='utf-8'))
            return [o for o in doc['operators'] if o['name'] == name][0]

        def digest(path):
            return hashlib.sha1(Path(path).read_bytes()).hexdigest()

        original = digest(files[child.path])
        copy = parent.copy(child, name='cp_copy')
        self.assertTrue(ext._isTDXNDirty(parent))
        self.assertTrue(ext.saveTDXN(parent.path))
        self.assertEqual(
            [c['name'] for c in entry('cp_copy')['children']], ['inner'])
        self.assertNotIn('tdn_ref', entry('cp_copy'))
        self.assertFalse(ext._isTDXNDirty(parent))

        ext.externalizeImmediate(copy)      # what the Update sweep does
        rel = ext._getStrategyFilePath(copy.path, 'tdn')
        own = str(ext.buildAbsolutePath(rel))
        self._tdxn_cleanup.append((copy.path, own))
        self.assertNotEqual(own, files[child.path])
        self.assertTrue(os.path.isfile(own))
        self.assertTrue(ext._isTDXNDirty(parent),
                        'its file still holds the copy')
        self.assertTrue(ext.saveTDXN(parent.path))
        self.assertEqual(entry('cp_copy').get('tdn_ref'), rel)
        self.assertNotIn('children', entry('cp_copy'))
        self.assertFalse(ext._isTDXNDirty(parent))
        self.assertEqual(digest(files[child.path]), original)
