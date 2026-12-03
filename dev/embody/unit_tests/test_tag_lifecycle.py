"""
Test suite: Tag lifecycle - TagSetter toggle, re-tag cycles, applyTagToOperator edge cases.

Tests higher-level tag workflows:
  - TagSetter toggle on/off for COMPs and DATs
  - Color reset on toggle off
  - Parameter cleanup on toggle off
  - Re-tag after removal produces clean state
  - Full lifecycle: tag -> externalize -> untag -> re-tag
  - applyTagToOperator with existing externaltox
"""

# Import EmbodyTestCase (injected by runner, or from DAT for backwards compat)
try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass  # EmbodyTestCase already injected by test runner


class TestTagLifecycle(EmbodyTestCase):

    def setUp(self):
        """Create a clean workspace for each test."""
        super().setUp()
        self.workspace = self.sandbox.create(baseCOMP, 'workspace')

    def tearDown(self):
        """Drop the sandbox's table rows and the files they name. Only a
        file under the sandbox's own folder: a row here can name any path
        (the existing-externaltox tests)."""
        table = self.embody_ext.Externalizations
        folder = self.embody_ext.buildAbsolutePath(
            self.embody_ext._buildTDXNRelPath(
                self.sandbox)).with_suffix('').resolve()
        for i in range(table.numRows - 1, 0, -1):
            if not table[i, 'path'].val.startswith(self.sandbox.path + '/'):
                continue
            rel = table[i, 'rel_file_path'].val
            if rel:
                # resolved: a row can spell its way out with '..'
                path = self.embody_ext.buildAbsolutePath(rel).resolve()
                if folder in path.parents:
                    path.unlink(missing_ok=True)
                    self.embody_ext._removeEmptyParents(path)
            table.deleteRow(i)
        super().tearDown()

    # =========================================================================
    # TagSetter - toggle on
    # =========================================================================

    def test_tagSetter_toggle_on_comp(self):
        """TagSetter should add a tox tag to a COMP."""
        comp = self.workspace.create(baseCOMP, 'toggle_on')
        tox_tag = self.embody.par.Toxtag.val
        result = self.embody_ext.tagSetter(comp, tox_tag)
        self.assertTrue(result)
        self.assertIn(tox_tag, comp.tags)

    def test_tagSetter_toggle_on_dat(self):
        """TagSetter should add a py tag to a textDAT."""
        dat = self.workspace.create(textDAT, 'toggle_on_dat')
        py_tag = self.embody.par.Pytag.val
        result = self.embody_ext.tagSetter(dat, py_tag)
        self.assertTrue(result)
        self.assertIn(py_tag, dat.tags)

    # =========================================================================
    # TagSetter - toggle off
    # =========================================================================

    def test_tagSetter_toggle_off_comp(self):
        """TagSetter should remove tag when it's already present."""
        comp = self.workspace.create(baseCOMP, 'toggle_off')
        tox_tag = self.embody.par.Toxtag.val
        self.embody_ext.tagSetter(comp, tox_tag)
        self.assertIn(tox_tag, comp.tags)

        self.embody_ext.tagSetter(comp, tox_tag)
        self.assertNotIn(tox_tag, comp.tags)

    def test_tagSetter_toggle_off_dat(self):
        """TagSetter should remove tag from a DAT when toggled off."""
        dat = self.workspace.create(textDAT, 'toggle_off_dat')
        py_tag = self.embody.par.Pytag.val
        self.embody_ext.tagSetter(dat, py_tag)
        self.assertIn(py_tag, dat.tags)

        self.embody_ext.tagSetter(dat, py_tag)
        self.assertNotIn(py_tag, dat.tags)

    def test_tagSetter_toggle_off_resets_color(self):
        """Untagging gives a node back the colour TD creates its type with.
        That varies by type and build (0.67 for a Base COMP, 0.55 for a
        Button COMP on 2025.33230); a fixed 0.55 left every untagged node
        darker than a new one and wrote a colour into its parent's .tdxn."""
        tox_tag = self.embody.par.Toxtag.val
        for cls in (baseCOMP, buttonCOMP):
            comp = self.workspace.create(cls, f'color_reset_{cls.__name__}')
            fresh = tuple(comp.color)
            self.embody_ext.tagSetter(comp, tox_tag)
            self.assertIn(tox_tag, comp.tags, f'{cls.__name__}: tagged')
            self.assertNotEqual(tuple(comp.color), fresh,
                                f'{cls.__name__}: the tag recolours it')
            self.embody_ext.tagSetter(comp, tox_tag)
            close = all(abs(a - b) < 0.02 for a, b in zip(comp.color, fresh))
            self.assertTrue(
                close, f'{cls.__name__}: {tuple(comp.color)} is not {fresh}')

    def test_tagSetter_toggle_off_clears_externaltox(self):
        """TagSetter toggle off should clear the externaltox parameter."""
        comp = self.workspace.create(baseCOMP, 'clear_ext')
        tox_tag = self.embody.par.Toxtag.val
        self.embody_ext.tagSetter(comp, tox_tag)
        # Manually set externaltox to simulate externalization
        comp.par.externaltox.readOnly = False
        comp.par.externaltox = 'test/path.tox'

        self.embody_ext.tagSetter(comp, tox_tag)
        self.assertEqual(comp.par.externaltox.eval(), '',
                         'externaltox should be cleared after toggle off')

    def test_tagSetter_toggle_off_clears_dat_file(self):
        """TagSetter toggle off should clear the file parameter on a DAT."""
        dat = self.workspace.create(textDAT, 'clear_file')
        py_tag = self.embody.par.Pytag.val
        self.embody_ext.tagSetter(dat, py_tag)
        # Manually set file to simulate externalization
        dat.par.file.readOnly = False
        dat.par.file = 'test/path.py'

        self.embody_ext.tagSetter(dat, py_tag)
        self.assertEqual(dat.par.file.eval(), '',
                         'file should be cleared after toggle off')

    def test_tagSetter_toggle_off_unlocks_readonly(self):
        """TagSetter toggle off should unlock the readOnly flag."""
        comp = self.workspace.create(baseCOMP, 'unlock')
        tox_tag = self.embody.par.Toxtag.val
        self.embody_ext.tagSetter(comp, tox_tag)
        comp.par.externaltox.readOnly = True

        self.embody_ext.tagSetter(comp, tox_tag)
        self.assertFalse(comp.par.externaltox.readOnly)

    # =========================================================================
    # TagSetter - validation
    # =========================================================================

    def test_tagSetter_wrong_family_returns_false(self):
        """TagSetter should return False for tox tag on DAT."""
        dat = self.workspace.create(textDAT, 'wrong_family')
        tox_tag = self.embody.par.Toxtag.val
        result = self.embody_ext.tagSetter(dat, tox_tag)
        self.assertFalse(result)

    def test_tagSetter_dat_tag_on_comp_returns_false(self):
        """TagSetter should return False for DAT tag on COMP."""
        comp = self.workspace.create(baseCOMP, 'wrong_tag')
        py_tag = self.embody.par.Pytag.val
        result = self.embody_ext.tagSetter(comp, py_tag)
        self.assertFalse(result)

    # =========================================================================
    # Re-tag after removal
    # =========================================================================

    def test_retag_comp_after_removal_one_row(self):
        """Re-tagging a COMP after removal should produce exactly one table row."""
        comp = self.workspace.create(baseCOMP, 'retag_comp')
        tox_tag = self.embody.par.Toxtag.val

        comp.tags.add(tox_tag)
        self.embody_ext.handleAddition(comp)
        comp.tags.remove(tox_tag)
        self.embody_ext.handleSubtraction(comp)

        comp.tags.add(tox_tag)
        self.embody_ext.handleAddition(comp)

        count = 0
        for i in range(1, self.embody_ext.Externalizations.numRows):
            if self.embody_ext.Externalizations[i, 'path'].val == comp.path:
                count += 1
        self.assertEqual(count, 1, 'Should have exactly one row after re-tag')

    def test_retag_dat_after_removal_one_row(self):
        """Re-tagging a DAT after removal should produce exactly one table row."""
        dat = self.workspace.create(textDAT, 'retag_dat')
        py_tag = self.embody.par.Pytag.val

        dat.tags.add(py_tag)
        self.embody_ext.handleAddition(dat)
        dat.tags.remove(py_tag)
        self.embody_ext.handleSubtraction(dat)

        dat.tags.add(py_tag)
        self.embody_ext.handleAddition(dat)

        found = False
        for i in range(1, self.embody_ext.Externalizations.numRows):
            if self.embody_ext.Externalizations[i, 'path'].val == dat.path:
                found = True
                break
        self.assertTrue(found, 'Should have row after re-tag')

    # =========================================================================
    # Full lifecycle
    # =========================================================================

    def test_full_lifecycle_tag_externalize_untag_retag(self):
        """Full cycle: tag -> externalize -> untag + subtract -> re-tag -> re-externalize."""
        comp = self.workspace.create(baseCOMP, 'lifecycle')
        tox_tag = self.embody.par.Toxtag.val

        # Phase 1: Tag and externalize
        self.embody_ext.applyTagToOperator(comp, tox_tag)
        self.embody_ext.handleAddition(comp)
        self.assertIn(tox_tag, comp.tags)
        self.assertTrue(len(comp.par.externaltox.eval()) > 0)

        # Phase 2: Untag and subtract
        comp.tags.remove(tox_tag)
        self.embody_ext.handleSubtraction(comp)
        self.assertNotIn(tox_tag, comp.tags)
        self.assertFalse(comp.par.externaltox.readOnly)

        # Phase 3: Re-tag and re-externalize
        self.embody_ext.applyTagToOperator(comp, tox_tag)
        self.embody_ext.handleAddition(comp)
        self.assertIn(tox_tag, comp.tags)
        self.assertTrue(len(comp.par.externaltox.eval()) > 0)

    def test_applyTagToOperator_comp_with_existing_externaltox(self):
        """applyTagToOperator on a COMP with existing externaltox should add to table."""
        comp = self.workspace.create(baseCOMP, 'existing_ext')
        comp.par.externaltox = 'some/existing/path.tox'
        tox_tag = self.embody.par.Toxtag.val

        initial_rows = self.embody_ext.Externalizations.numRows
        self.embody_ext.applyTagToOperator(comp, tox_tag)

        # Should add a row because the COMP already has an externaltox
        self.assertGreater(self.embody_ext.Externalizations.numRows, initial_rows)

    # =========================================================================
    # TDXN tag rollback on failed initial export (issue #46)
    # =========================================================================

    def test_tdxn_tag_rollback_on_failed_export(self):
        """Failed initial TDXN export rolls the tag back so retag can retry.

        Without rollback, a tagged-but-untracked COMP is a dead end:
        applyTagToOperator no-ops while the tag is present, so every retry
        silently does nothing until the tag is stripped by hand.
        """
        comp = self.workspace.create(containerCOMP, 'rollback_victim')
        comp.color = (0.1, 0.2, 0.3)
        tdxn_tag = self.embody.par.Tdxntag.val
        initial_rows = self.embody_ext.Externalizations.numRows

        cls = type(self.embody.ext.TDXN)
        orig_export = cls.ExportNetwork
        attempts = []

        def failing_export(tdxn_self, *args, **kwargs):
            attempts.append(1)
            return {'error': 'forced failure (test)'}

        cls.ExportNetwork = failing_export
        try:
            self.assertFalse(
                self.embody_ext.applyTagToOperator(comp, tdxn_tag),
                'A rolled-back tag must not report itself applied')
            self.assertLen(attempts, 1, 'First tag must attempt an export')
            self.assertNotIn(tdxn_tag, comp.tags,
                'Tag must be rolled back after a failed export')
            self.assertEqual(
                self.embody_ext.Externalizations.numRows, initial_rows,
                'Failed export must not add a table row')

            # The rollback is what makes a retry possible: a second tag
            # attempt must re-run the export instead of no-oping.
            self.embody_ext.applyTagToOperator(comp, tdxn_tag)
            self.assertLen(attempts, 2,
                'Retag after rollback must re-attempt the export')
            self.assertNotIn(tdxn_tag, comp.tags,
                'Second failed export must roll back again')
            self.assertEqual(
                [round(c, 2) for c in comp.color], [0.1, 0.2, 0.3],
                'the rollback hands back the colour the tag replaced')

            # Any accepted spelling rolls back, not only the configured one.
            legacy = next(t for t in self.embody_ext._tdxnTags()
                          if t != tdxn_tag)
            self.assertFalse(
                self.embody_ext.applyTagToOperator(comp, legacy))
            self.assertNotIn(legacy, comp.tags)
        finally:
            cls.ExportNetwork = orig_export

    def test_a_failed_first_export_leaves_no_build_stamps(self):
        """The stamps and their About page are made for the export to
        read. One that failed took the tag back and left them on a COMP
        nothing tracks; a user's own About page is not Embody's to drop."""
        comp = self.workspace.create(containerCOMP, 'stamp_victim')
        mine = self.workspace.create(containerCOMP, 'stamp_mine')
        mine.appendCustomPage('About').appendStr('Author')[0].val = 'me'
        tdxn_cls = type(self.embody.ext.TDXN)
        orig_export = tdxn_cls.ExportNetwork
        tdxn_cls.ExportNetwork = lambda *a, **k: {'error': 'forced (test)'}
        try:
            for target in (comp, mine):
                self.assertFalse(self.embody_ext.applyTagToOperator(
                    target, self.embody.par.Tdxntag.val))
        finally:
            tdxn_cls.ExportNetwork = orig_export
        self.assertEqual([p.name for p in comp.customPages], [])
        self.assertEqual([p.name for p in comp.customPars], [])
        self.assertEqual([p.name for p in mine.customPages], ['About'])
        self.assertEqual([p.name for p in mine.customPars], ['Author'])
        self.assertEqual(mine.par.Author.eval(), 'me')

    def test_a_failed_export_hands_a_stamp_back_whole(self):
        """A stamp there before the tagging (a TOX COMP's, or a Str Date
        of the user's own on a page they called About) is rewritten for
        the export. The rollback gave back its value alone: the label, the
        lock and the expression it had stayed as the stamp left them."""
        comp = self.workspace.create(containerCOMP, 'own_date')
        par = comp.appendCustomPage('About').appendStr(
            'Date', label='Show Date')[0]
        par.expr = "'opening night'"
        par.mode = type(par.mode).EXPRESSION

        def state():
            p = comp.par.Date
            return (p.label, p.readOnly, p.mode, p.expr, p.eval(), p.page.name)
        before = state()
        tdxn_cls = type(self.embody.ext.TDXN)
        orig_export = tdxn_cls.ExportNetwork
        tdxn_cls.ExportNetwork = lambda *a, **k: {'error': 'forced (test)'}
        try:
            self.assertFalse(self.embody_ext.applyTagToOperator(
                comp, self.embody.par.Tdxntag.val))
        finally:
            tdxn_cls.ExportNetwork = orig_export
        self.assertEqual(state(), before)
        self.assertEqual([p.name for p in comp.customPars], ['Date'])

    def test_a_stamp_that_cannot_be_made_fails_the_tagging_whole(self):
        """Stamping that raises left the tag on, the colour changed and
        nothing tracked: the dead end the rollback exists for."""
        comp = self.workspace.create(containerCOMP, 'stamp_clash')
        comp.color = (0.1, 0.2, 0.3)
        rows = self.embody_ext.Externalizations.numRows
        cls = type(self.embody_ext)
        orig = cls.setupBuildParameters

        def refuse(*args, **kwargs):
            raise ValueError('forced (test)')
        cls.setupBuildParameters = refuse
        try:
            self.assertFalse(self.embody_ext.applyTagToOperator(
                comp, self.embody.par.Tdxntag.val))
        finally:
            cls.setupBuildParameters = orig
        self.assertFalse(self.embody_ext._hasTDXNTag(comp))
        self.assertEqual([round(c, 2) for c in comp.color], [0.1, 0.2, 0.3])
        self.assertEqual(self.embody_ext.Externalizations.numRows, rows)
        self.assertEqual([p.name for p in comp.customPages], [])

    def _own_stamp_names(self, name):
        """A COMP whose own parameters carry the three stamp names, none
        of them a stamp (another page, or another style). Returns
        (comp, state), state() reading every custom parameter whole."""
        comp = self.workspace.create(containerCOMP, name)
        comp.create(textDAT, 'inside')
        page = comp.appendCustomPage('Show')
        date = page.appendStr('Date', label='Show Date')[0]
        date.expr = "'opening night'"
        date.mode = type(date.mode).EXPRESSION
        page.appendStr('Touchbuild', label='Rig')[0].val = 'b-stage'
        comp.appendCustomPage('About').appendFloat(
            'Build', label='Build Hours')[0].val = 2.5

        def state():
            return [(p.name, p.page.name, p.label, p.readOnly, p.mode.name,
                     p.expr, p.eval()) for p in comp.customPars]
        return comp, state

    def _build_cell(self, comp):
        return self.embody_ext.Externalizations[comp.path, 'build'].val

    def test_tdxn_leaves_a_users_parameter_named_like_a_stamp_alone(self):
        """Build, Date and Touchbuild are ordinary names. A user's own
        parameter carrying one was relabelled, locked and overwritten on
        tagging, on every save and on every rebuild; the table row carries
        the build when there is no stamp to hold it."""
        comp, state = self._own_stamp_names('own_names_tdxn')
        before = state()
        self.assertTrue(self.embody_ext.applyTagToOperator(
            comp, self.embody.par.Tdxntag.val))
        self.assertEqual(state(), before)
        self.assertEqual(self._build_cell(comp), '1')
        comp.create(textDAT, 'added')
        self.assertTrue(self.embody.Save(comp.path))
        self.assertEqual(state(), before)
        self.assertEqual(self._build_cell(comp), '2')
        self.embody_ext._reconstructAboutPage(comp, comp.path)
        self.assertEqual(state(), before)

    def test_tox_leaves_a_users_parameter_named_like_a_stamp_alone(self):
        comp, state = self._own_stamp_names('own_names_tox')
        before = state()
        self.assertTrue(self.embody_ext.applyTagToOperator(
            comp, self.embody.par.Toxtag.val))
        self.embody_ext.externalizeImmediate(comp)
        self.assertEqual(state(), before)
        self.assertEqual(self._build_cell(comp), '1')
        self.assertTrue(self.embody.Save(comp.path))
        self.assertEqual(state(), before)
        self.assertEqual(self._build_cell(comp), '2')

    def test_the_stamps_a_user_does_not_hold_are_still_made(self):
        comp = self.workspace.create(containerCOMP, 'one_own_name')
        comp.appendCustomPage('Show').appendStr('Date')[0].val = 'friday'
        self.assertTrue(self.embody_ext.applyTagToOperator(
            comp, self.embody.par.Tdxntag.val))
        self.assertEqual(comp.par.Date.eval(), 'friday')
        self.assertFalse(comp.par.Date.readOnly)
        self.assertEqual(
            [(p.name, p.page.name) for p in comp.customPars
             if p.page.name == 'About'],
            [('Build', 'About'), ('Touchbuild', 'About')])

    def test_a_build_kept_in_the_table_survives_a_strategy_switch(self):
        """With no stamp to hold it (the user's own Build), the number
        lives in the row a switch drops: either way it restarted at 1."""
        comp, _state = self._own_stamp_names('switch_build')
        tox, tdxn = self.embody.par.Toxtag.val, self.embody.par.Tdxntag.val
        self.assertTrue(self.embody_ext.applyTagToOperator(comp, tox))
        self.embody_ext.externalizeImmediate(comp)
        self.assertTrue(self.embody.Save(comp.path))
        self.assertEqual(self._build_cell(comp), '2')
        self.assertTrue(self.embody_ext.applyTagToOperator(comp, tdxn))
        self.assertEqual(self._build_cell(comp), '2')
        written = self.embody_ext.buildAbsolutePath(
            self.embody_ext._getStrategyFilePath(comp.path, 'tdn'))
        self.assertIn('\nbuild: 2\n', written.read_text(encoding='utf-8')[:400],
                      'the file written mid-switch carries it too')
        self.assertTrue(self.embody_ext.applyTagToOperator(comp, tox))
        self.embody_ext.externalizeImmediate(comp)
        self.assertEqual(self._build_cell(comp), '2')

    def test_a_build_a_switch_carried_goes_to_no_other_comp(self):
        """The number waited under the COMP's path: once the switch was
        over it stayed, for a new COMP made at that path to start from."""
        ext = self.embody_ext
        comp, _rel = self._tox_comp('switch_leak')
        self.assertTrue(ext.applyTagToOperator(
            comp, self.embody.par.Tdxntag.val))
        self.assertNotIn(comp.path, ext._switch_builds)
        fresh = self.workspace.create(containerCOMP, 'never_tagged')
        try:
            ext._switch_builds[fresh.path] = (fresh.id + 1, 7)
            self.assertEqual(ext.buildOf(fresh), 1, 'another COMP was here')
            ext._switch_builds[fresh.path] = (fresh.id, 7)
            self.assertEqual(ext.buildOf(fresh), 7)
        finally:
            ext._switch_builds.pop(fresh.path, None)

    def test_a_tox_linked_already_takes_the_build_a_switch_carried(self):
        """Its row went in with no build and the carried number stayed
        under the path: with no stamp to hold it (a Build parameter of
        the user's own) the next reinit took the count back to 1."""
        ext = self.embody_ext
        comp, _state = self._own_stamp_names('linked_already')
        comp.par.externaltox = 'some/existing/linked_already.tox'
        ext._switch_builds[comp.path] = (comp.id, 4)
        try:
            self.assertTrue(ext.applyTagToOperator(
                comp, self.embody.par.Toxtag.val))
            self.assertEqual(self._build_cell(comp), '4')
            self.assertNotIn(comp.path, ext._switch_builds)
        finally:
            ext._switch_builds.pop(comp.path, None)

    def test_a_build_carried_for_another_operator_is_not_taken(self):
        """A number left under the path by a COMP that is gone belongs to
        that COMP: the one now at the path starts with none."""
        ext = self.embody_ext
        comp, _state = self._own_stamp_names('linked_other')
        comp.par.externaltox = 'some/existing/linked_other.tox'
        ext._switch_builds[comp.path] = (-1, 4)
        try:
            self.assertTrue(ext.applyTagToOperator(
                comp, self.embody.par.Toxtag.val))
            self.assertEqual(self._build_cell(comp), '')
            self.assertNotIn(comp.path, ext._switch_builds)
        finally:
            ext._switch_builds.pop(comp.path, None)

    def test_a_file_adopted_for_an_empty_comp_keeps_the_build(self):
        """The row was written with build 1 whatever the COMP held, and
        the next rebuild took the stamp down to it."""
        ext = self.embody_ext
        comp, _rel = self._tox_comp('adopt_build')
        self.assertTrue(self.embody.Save(comp.path))
        self.assertEqual(self._build_cell(comp), '2')
        comp.op('inside').destroy()
        cls = type(ext)
        orig = cls._refusesEmptyTDXNOverwrite
        cls._refusesEmptyTDXNOverwrite = lambda self, oper, path: True
        table = ext.Externalizations

        def tdxn_rows():
            return [i for i in range(1, table.numRows)
                    if ext._cellVal(i, 'path', table=table) == comp.path
                    and ext._rowStrategy(i, table)
                    == ext._normalizeStrategy('tdn')]

        try:
            ext._handleTDXNAddition(comp)
            builds = [ext._cellVal(i, 'build', table=table)
                      for i in tdxn_rows()]
        finally:
            cls._refusesEmptyTDXNOverwrite = orig
            for i in reversed(tdxn_rows()):
                table.deleteRow(i)
        self.assertEqual(builds, ['2'])

    def test_a_clone_reference_with_no_stamps_gets_its_row(self):
        """The row read Build and Touchbuild straight off the COMP: with
        neither it raised, and a user's own Build became the build."""
        comp, state = self._own_stamp_names('clone_ref')
        before = state()
        self.embody_ext._handleDuplicateAsReference(comp)
        self.assertEqual(self._build_cell(comp), '1')
        self.assertEqual(state(), before)

    def _tox_comp(self, name):
        """A COMP externalized as TOX, its .tox written. Returns
        (comp, rel path of the .tox)."""
        comp = self.workspace.create(containerCOMP, name)
        comp.create(textDAT, 'inside')
        tox_tag = self.embody.par.Toxtag.val
        self.assertTrue(self.embody_ext.applyTagToOperator(comp, tox_tag))
        self.embody_ext.externalizeImmediate(comp)
        rel = comp.par.externaltox.eval()
        self.assertTrue(rel, 'test setup: the .tox link is set')
        self.assertTrue(self.embody_ext.buildAbsolutePath(rel).is_file(),
                        'test setup: the .tox is on disk')
        return comp, rel

    def _tox_state(self, comp):
        """Everything a switch away from TOX would change on the COMP."""
        return {
            'tagged': self.embody.par.Toxtag.val in comp.tags,
            'link': comp.par.externaltox.eval(),
            'row': self.embody_ext._getStrategyFilePath(comp.path, 'tox'),
            'colour': tuple(comp.color),
            'stamps': (comp.par.Build.eval(), comp.par.Date.eval(),
                       comp.par.Touchbuild.eval()),
        }

    def test_failed_switch_to_tdxn_leaves_the_comp_tox(self):
        """The .tox, its row, link, tag and build stamps outlive a TDXN
        export that fails: they used to go before the export ran, and the
        stamps were rewritten (issue #209 review)."""
        comp, rel = self._tox_comp('switch_victim')
        comp.par.Date.val = '2001-01-01 00:00:00 UTC'
        comp.par.Touchbuild.val = 'a build long gone'
        before = self._tox_state(comp)
        tdxn_cls = type(self.embody.ext.TDXN)
        orig_export = tdxn_cls.ExportNetwork
        tdxn_cls.ExportNetwork = lambda *a, **k: {'error': 'forced (test)'}
        try:
            self.embody_ext.handleStrategySwitch(comp)
        finally:
            tdxn_cls.ExportNetwork = orig_export
        self.assertFalse(self.embody_ext._hasTDXNTag(comp))
        self.assertEqual(self._tox_state(comp), before)
        self.assertTrue(self.embody_ext.buildAbsolutePath(rel).is_file())

    def test_switch_to_tdxn_before_the_project_is_saved_leaves_the_comp_tox(self):
        """An unsaved project puts the TDXN export off. The .tox is then the
        only copy on disk, and it used to be dropped with the tag switched."""
        comp, rel = self._tox_comp('switch_unsaved')
        before = self._tox_state(comp)
        cls = type(self.embody_ext)
        orig_saved = cls._projectSavedOnDisk
        cls._projectSavedOnDisk = lambda self: False
        try:
            self.assertFalse(self.embody_ext.applyTagToOperator(
                comp, self.embody.par.Tdxntag.val))
        finally:
            cls._projectSavedOnDisk = orig_saved
        self.assertFalse(self.embody_ext._hasTDXNTag(comp))
        self.assertEqual(self._tox_state(comp), before)
        self.assertTrue(self.embody_ext.buildAbsolutePath(rel).is_file())

    def test_switch_to_tdxn_drops_the_tox_once_the_export_lands(self):
        comp, rel = self._tox_comp('switch_ok')
        self.embody_ext.handleStrategySwitch(comp)
        self.assertTrue(self.embody_ext._hasTDXNTag(comp))
        self.assertNotIn(self.embody.par.Toxtag.val, comp.tags)
        self.assertEqual(comp.par.externaltox.eval(), '')
        self.assertIsNone(
            self.embody_ext._getStrategyFilePath(comp.path, 'tox'))
        tdxn_rel = self.embody_ext._getStrategyFilePath(comp.path, 'tdn')
        self.assertTrue(tdxn_rel)
        self.assertTrue(self.embody_ext.buildAbsolutePath(tdxn_rel).is_file())
        self.assertEqual(
            [round(c, 3) for c in comp.color],
            [round(float(c), 3) for c in self.embody_ext._getTagColor(
                comp, self.embody.par.Tdxntag.val)])

    def test_a_comp_just_switched_to_tdxn_is_not_dirty(self):
        """The baseline is taken at export, while the .tox link is still on
        the COMP; dropping the link afterwards must not read as an edit."""
        comp, rel = self._tox_comp('switch_clean')
        self.assertTrue(self.embody_ext.applyTagToOperator(
            comp, self.embody.par.Tdxntag.val))
        self.assertEqual(comp.par.externaltox.eval(), '')
        self.assertFalse(self.embody_ext._isTDXNDirty(comp))

    # =========================================================================
    # _getTagColor edge cases
    # =========================================================================

    def test_getTagColor_comp_tox_returns_tuple(self):
        """_getTagColor should return a color tuple for valid COMP + tox tag."""
        comp = self.workspace.create(baseCOMP, 'color_valid')
        tox_tag = self.embody.par.Toxtag.val
        color = self.embody_ext._getTagColor(comp, tox_tag)
        self.assertIsNotNone(color)
        self.assertLen(color, 3)

    def test_getTagColor_dat_py_returns_tuple(self):
        """_getTagColor should return a color tuple for valid DAT + py tag."""
        dat = self.workspace.create(textDAT, 'color_dat')
        py_tag = self.embody.par.Pytag.val
        color = self.embody_ext._getTagColor(dat, py_tag)
        self.assertIsNotNone(color)
        self.assertLen(color, 3)

    def test_getTagColor_invalid_returns_none(self):
        """_getTagColor should return None for invalid family/tag combination."""
        dat = self.workspace.create(textDAT, 'color_invalid')
        tox_tag = self.embody.par.Toxtag.val
        color = self.embody_ext._getTagColor(dat, tox_tag)
        self.assertIsNone(color)
