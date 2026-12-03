"""
Test suite: Strategy handlers - _removeExternalization, HandleStrategySwitch,
_dispatchTaggerButton, and manage-mode button dispatch logic.

Covers the manage-mode UI code paths that were missing test coverage:
  - _removeExternalization removes TOX/TDXN without converting
  - HandleStrategySwitch converts TOX<->TDXN
  - _dispatchTaggerButton routes by label text
  - Regression: Remove does NOT convert to the other strategy
  - Regression (issue #48): RemoveTDXNEntry (lister X button) strips the
    tdn tag so the save-time Update sweep cannot resurrect the entry
"""

try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass


class TestRemoveExternalization(EmbodyTestCase):

    def setUp(self):
        self.workspace = self.sandbox.create(baseCOMP, 'workspace')

    def tearDown(self):
        for i in range(self.embody_ext.Externalizations.numRows - 1, 0, -1):
            path = self.embody_ext.Externalizations[i, 'path'].val
            if path.startswith(self.sandbox.path):
                self.embody_ext.Externalizations.deleteRow(i)
        super().tearDown()

    # =========================================================================
    # _removeExternalization - TOX
    # =========================================================================

    def test_remove_tox_removes_tag(self):
        """_removeExternalization should remove the tox tag from a COMP."""
        comp = self.workspace.create(baseCOMP, 'rem_tox_tag')
        tox_tag = self.embody.par.Toxtag.val
        self.embody_ext.applyTagToOperator(comp, tox_tag)
        self.embody_ext.handleAddition(comp)

        self.embody_ext._removeExternalization(comp)
        self.assertNotIn(tox_tag, comp.tags)

    def test_remove_tox_clears_externaltox(self):
        """_removeExternalization should clear externaltox parameter."""
        comp = self.workspace.create(baseCOMP, 'rem_tox_ext')
        tox_tag = self.embody.par.Toxtag.val
        self.embody_ext.applyTagToOperator(comp, tox_tag)
        self.embody_ext.handleAddition(comp)

        self.embody_ext._removeExternalization(comp)
        self.assertEqual(comp.par.externaltox.eval(), '')

    def test_remove_tox_unlocks_readonly(self):
        """_removeExternalization should unlock externaltox readOnly."""
        comp = self.workspace.create(baseCOMP, 'rem_tox_ro')
        tox_tag = self.embody.par.Toxtag.val
        self.embody_ext.applyTagToOperator(comp, tox_tag)
        self.embody_ext.handleAddition(comp)
        comp.par.externaltox.readOnly = True

        self.embody_ext._removeExternalization(comp)
        self.assertFalse(comp.par.externaltox.readOnly)

    def test_remove_tox_resets_color(self):
        """_removeExternalization should reset operator color to default."""
        comp = self.workspace.create(baseCOMP, 'rem_tox_color')
        tox_tag = self.embody.par.Toxtag.val
        self.embody_ext.applyTagToOperator(comp, tox_tag)
        self.embody_ext.handleAddition(comp)

        self.embody_ext._removeExternalization(comp)
        default_color = tuple(
            self.workspace.create(baseCOMP, 'fresh_color').color)
        close = all(abs(a - b) < 0.02 for a, b in zip(comp.color, default_color))
        self.assertTrue(close, f'Color should reset, got {comp.color}')

    def test_remove_tox_does_not_add_tdxn_tag(self):
        """REGRESSION: _removeExternalization must NOT add the other strategy tag."""
        comp = self.workspace.create(baseCOMP, 'rem_no_convert')
        tox_tag = self.embody.par.Toxtag.val
        tdxn_tag = self.embody.par.Tdxntag.val
        self.embody_ext.applyTagToOperator(comp, tox_tag)
        self.embody_ext.handleAddition(comp)

        self.embody_ext._removeExternalization(comp)
        self.assertNotIn(tox_tag, comp.tags)
        self.assertNotIn(tdxn_tag, comp.tags)

    # =========================================================================
    # _removeExternalization - TDXN
    # =========================================================================

    def test_remove_tdxn_removes_tag(self):
        """_removeExternalization should remove the tdn tag from a COMP."""
        comp = self.workspace.create(baseCOMP, 'rem_tdn_tag')
        tdxn_tag = self.embody.par.Tdxntag.val
        self.embody_ext.applyTagToOperator(comp, tdxn_tag)

        self.embody_ext._removeExternalization(comp)
        self.assertNotIn(tdxn_tag, comp.tags)

    def test_remove_tdxn_does_not_add_tox_tag(self):
        """REGRESSION: _removeExternalization must NOT add tox tag when removing TDXN."""
        comp = self.workspace.create(baseCOMP, 'rem_tdn_no_tox')
        tox_tag = self.embody.par.Toxtag.val
        tdxn_tag = self.embody.par.Tdxntag.val
        self.embody_ext.applyTagToOperator(comp, tdxn_tag)

        self.embody_ext._removeExternalization(comp)
        self.assertNotIn(tdxn_tag, comp.tags)
        self.assertNotIn(tox_tag, comp.tags)

    def test_remove_tdxn_resets_color(self):
        """_removeExternalization should reset color after TDXN removal."""
        comp = self.workspace.create(baseCOMP, 'rem_tdn_color')
        tdxn_tag = self.embody.par.Tdxntag.val
        self.embody_ext.applyTagToOperator(comp, tdxn_tag)

        self.embody_ext._removeExternalization(comp)
        default_color = tuple(
            self.workspace.create(baseCOMP, 'fresh_color').color)
        close = all(abs(a - b) < 0.02 for a, b in zip(comp.color, default_color))
        self.assertTrue(close, f'Color should reset, got {comp.color}')


class TestRemoveTDXNEntry(EmbodyTestCase):
    """RemoveTDXNEntry is the lister X button's TDXN removal path (issue #48).

    It must fully de-externalize the COMP -- strip the tag, remove the row,
    reset the color -- because the Update sweep that runs on every save
    re-externalizes any tagged-but-untracked COMP, resurrecting the row and
    .tdn file the user just removed.
    """

    def setUp(self):
        self.workspace = self.sandbox.create(baseCOMP, 'workspace')

    def tearDown(self):
        for i in range(self.embody_ext.Externalizations.numRows - 1, 0, -1):
            path = self.embody_ext.Externalizations[i, 'path'].val
            if path.startswith(self.sandbox.path):
                self.embody_ext.Externalizations.deleteRow(i)
        super().tearDown()

    def _externalizedTDXN(self, name):
        """Create a TDXN-externalized COMP with a live table row."""
        comp = self.workspace.create(baseCOMP, name)
        tdxn_tag = self.embody.par.Tdxntag.val
        self.embody_ext.applyTagToOperator(comp, tdxn_tag)
        self.assertIn(tdxn_tag, comp.tags, 'Precondition: comp must be tagged')
        return comp, tdxn_tag

    def test_remove_tdxn_entry_strips_tag(self):
        """REGRESSION (issue #48): RemoveTDXNEntry must strip the tdn tag."""
        comp, tdxn_tag = self._externalizedTDXN('x_strip_tag')
        self.embody_ext.removeTDXNEntry(comp.path)
        self.assertNotIn(tdxn_tag, comp.tags,
            'RemoveTDXNEntry must strip the tdn tag or the next Update '
            'sweep resurrects the externalization')

    def test_remove_tdxn_entry_removes_row(self):
        """RemoveTDXNEntry must delete the tracking row."""
        comp, _ = self._externalizedTDXN('x_remove_row')
        self.embody_ext.removeTDXNEntry(comp.path)
        rows = [self.embody_ext.Externalizations[i, 'path'].val
                for i in range(1, self.embody_ext.Externalizations.numRows)]
        self.assertNotIn(comp.path, rows)

    def test_remove_tdxn_entry_resets_color(self):
        """RemoveTDXNEntry must reset the operator color to default."""
        comp, _ = self._externalizedTDXN('x_reset_color')
        self.embody_ext.removeTDXNEntry(comp.path)
        default_color = tuple(
            self.workspace.create(baseCOMP, 'fresh_color').color)
        close = all(abs(a - b) < 0.02
                    for a, b in zip(comp.color, default_color))
        self.assertTrue(close, f'Color should reset, got {comp.color}')

    def test_remove_tdxn_entry_stops_resurrection(self):
        """REGRESSION (issue #48): the save-time sweep must not re-add.

        The Update additions sweep re-externalizes any op returned by
        getOpsToExternalize that has no table row. After RemoveTDXNEntry the
        COMP must no longer be a sweep candidate.
        """
        comp, _ = self._externalizedTDXN('x_no_resurrect')
        candidates = [o.path for o in self.embody_ext.getOpsToExternalize(COMP)]
        self.assertIn(comp.path, candidates,
            'Precondition: tagged comp must be a sweep candidate')

        self.embody_ext.removeTDXNEntry(comp.path)
        candidates = [o.path for o in self.embody_ext.getOpsToExternalize(COMP)]
        self.assertNotIn(comp.path, candidates,
            'A removed COMP must not be re-externalized by the next '
            'Update sweep (issue #48)')

    def test_remove_tdxn_entry_missing_op_safe(self):
        """RemoveTDXNEntry must tolerate a path with no live operator.

        Full Project entries track paths (e.g. '/') that carry no tag, and
        stale rows can outlive their operators.
        """
        self.embody_ext.removeTDXNEntry('/nonexistent_issue48_probe')

    def test_remove_tdxn_entry_clears_breadcrumb(self):
        """REGRESSION (2026-07-24): must unstore the _tdn_rel_path breadcrumb.

        A leftover breadcrumb lets ReconcileMetadata / RecoverOrphanShells
        resurrect the externalization the user just removed.
        """
        comp, _ = self._externalizedTDXN('x_breadcrumb')
        comp.store('_tdn_rel_path', 'embody/fake_breadcrumb.tdn')
        self.embody_ext.removeTDXNEntry(comp.path)
        self.assertIsNone(comp.fetch('_tdn_rel_path', None, search=False),
            'RemoveTDXNEntry must clear the _tdn_rel_path breadcrumb')

    def test_remove_tdxn_entry_keep_file(self):
        """delete_file=False removes tracking but skips file deletion.

        This is the MCP remove_externalization_tag default: agents untag
        non-destructively; only the lister X button deletes by default.
        """
        comp, tdxn_tag = self._externalizedTDXN('x_keep_file')
        self.embody_ext.removeTDXNEntry(comp.path, delete_file=False)
        self.assertNotIn(tdxn_tag, comp.tags)
        rows = [self.embody_ext.Externalizations[i, 'path'].val
                for i in range(1, self.embody_ext.Externalizations.numRows)]
        self.assertNotIn(comp.path, rows,
            'delete_file=False must still remove the tracking row')


class TestHandleStrategySwitch(EmbodyTestCase):

    def setUp(self):
        self.workspace = self.sandbox.create(baseCOMP, 'workspace')

    def tearDown(self):
        for i in range(self.embody_ext.Externalizations.numRows - 1, 0, -1):
            path = self.embody_ext.Externalizations[i, 'path'].val
            if path.startswith(self.sandbox.path):
                self.embody_ext.Externalizations.deleteRow(i)
        super().tearDown()

    def test_switch_tox_to_tdxn(self):
        """HandleStrategySwitch should convert a TOX COMP to TDXN."""
        comp = self.workspace.create(baseCOMP, 'switch_to_tdn')
        tox_tag = self.embody.par.Toxtag.val
        tdxn_tag = self.embody.par.Tdxntag.val
        self.embody_ext.applyTagToOperator(comp, tox_tag)

        self.embody_ext.handleStrategySwitch(comp)
        self.assertNotIn(tox_tag, comp.tags)
        self.assertIn(tdxn_tag, comp.tags)

    def test_switch_tdxn_to_tox(self):
        """HandleStrategySwitch should convert a TDXN COMP to TOX."""
        comp = self.workspace.create(baseCOMP, 'switch_to_tox')
        tox_tag = self.embody.par.Toxtag.val
        tdxn_tag = self.embody.par.Tdxntag.val
        self.embody_ext.applyTagToOperator(comp, tdxn_tag)

        self.embody_ext.handleStrategySwitch(comp)
        self.assertNotIn(tdxn_tag, comp.tags)
        self.assertIn(tox_tag, comp.tags)


class TestDispatchTaggerButton(EmbodyTestCase):
    """Test _dispatchTaggerButton label routing logic.

    These tests verify that the dispatch correctly identifies Remove vs
    Convert vs Switch actions based on the button label text, including
    labels with Unicode prefix characters (x, <->).
    """

    def setUp(self):
        self.workspace = self.sandbox.create(baseCOMP, 'workspace')
        # Track whether handlers were called
        self._called = None
        self._original_remove = self.embody_ext.handleStrategyRemove
        self._original_switch = self.embody_ext.handleStrategySwitch
        self._original_convert = self.embody_ext.handleDATConvert
        self._original_exiter = self.embody_ext.tagExiter

    def tearDown(self):
        # Restore original methods
        self.embody_ext.handleStrategyRemove = self._original_remove
        self.embody_ext.handleStrategySwitch = self._original_switch
        self.embody_ext.handleDATConvert = self._original_convert
        self.embody_ext.tagExiter = self._original_exiter
        for i in range(self.embody_ext.Externalizations.numRows - 1, 0, -1):
            path = self.embody_ext.Externalizations[i, 'path'].val
            if path.startswith(self.sandbox.path):
                self.embody_ext.Externalizations.deleteRow(i)
        super().tearDown()

    def _mock_handlers(self):
        """Replace handlers with tracking stubs."""
        self.embody_ext.handleStrategyRemove = lambda oper: setattr(self, '_called', 'remove')
        self.embody_ext.handleStrategySwitch = lambda oper: setattr(self, '_called', 'switch')
        self.embody_ext.handleDATConvert = lambda oper, tag: setattr(self, '_called', 'convert')
        self.embody_ext.tagExiter = lambda: None

    def test_dispatch_remove_tox_label(self):
        """Label 'x  Remove tox' should route to HandleStrategyRemove."""
        self._mock_handlers()
        comp = self.workspace.create(baseCOMP, 'disp_rem_tox')
        self.embody_ext._dispatchTaggerButton(comp, 'tox', '\u00d7  Remove tox')
        self.assertEqual(self._called, 'remove')

    def test_dispatch_remove_tdxn_label(self):
        """Label 'x  Remove tdxn' should route to HandleStrategyRemove."""
        self._mock_handlers()
        comp = self.workspace.create(baseCOMP, 'disp_rem_tdn')
        self.embody_ext._dispatchTaggerButton(comp, 'tdn', '\u00d7  Remove tdxn')
        self.assertEqual(self._called, 'remove')

    def test_dispatch_convert_label(self):
        """Label '<->  Convert to py' should route to HandleDATConvert."""
        self._mock_handlers()
        dat = self.workspace.create(textDAT, 'disp_convert')
        self.embody_ext._dispatchTaggerButton(dat, 'py', '\u21c4  Convert to py')
        self.assertEqual(self._called, 'convert')

    def test_dispatch_switch_fallback(self):
        """Unrecognized label should fall through to HandleStrategySwitch."""
        self._mock_handlers()
        comp = self.workspace.create(baseCOMP, 'disp_switch')
        self.embody_ext._dispatchTaggerButton(comp, 'tox', 'Some other action')
        self.assertEqual(self._called, 'switch')

    def test_dispatch_plain_remove_label(self):
        """Label 'Remove externalization' (no icon) should route to remove."""
        self._mock_handlers()
        comp = self.workspace.create(baseCOMP, 'disp_plain_rem')
        self.embody_ext._dispatchTaggerButton(comp, 'tox', 'Remove externalization')
        self.assertEqual(self._called, 'remove')
