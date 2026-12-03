"""
Test suite: annotations Embody creates never take the keyboard.

TDAnnotate's OnCreate runs inside COMP.create(annotateCOMP): it sets
Editing and gives the title keyboard focus with its text selected, so the
first key the user presses after the note draws replaces its title (field
2026-11-28). Editing is the observable mark of OnCreate; a copy of the
master (envoy_layout.new_annotation) skips it. Every creation path is
checked here: the helper, Envoy create_annotation, TDXN import, and the
install seat.
"""

try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass


class TestAnnotationFocus(EmbodyTestCase):

    def setUp(self):
        super().setUp()
        self.workspace = self.sandbox.create(baseCOMP, 'ann_focus_ws')

    def _annotations(self, comp):
        return comp.findChildren(type=annotateCOMP, depth=1,
                                 includeUtility=True)

    def test_td_create_still_runs_oncreate(self):
        """Control: if TD stops focusing the title, this fails first and
        new_annotation can go back to create()."""
        ann = self.workspace.create(annotateCOMP)
        self.assertTrue(ann.Editing)

    def test_new_annotation_skips_oncreate(self):
        ann = self.embody.op('envoy_layout').module.new_annotation(
            self.workspace, name='note_a')
        self.assertFalse(ann.Editing)
        self.assertEqual(ann.name, 'note_a')
        self.assertEqual(ann.type, 'annotate')
        self.assertEqual(ann.par.clone.eval(), op.TDAnnotate.op('annotate'))

    def test_new_annotation_leaves_the_current_op_alone(self):
        keep = self.workspace.create(baseCOMP, 'keep')
        keep.current = True
        self.embody.op('envoy_layout').module.new_annotation(self.workspace)
        self.assertEqual(self.workspace.currentChild, keep)

    def test_envoy_create_annotation_skips_oncreate(self):
        for mode in ('annotate', 'comment', 'networkbox'):
            result = self.embody.ext.Envoy._create_annotation(
                parent_path=self.workspace.path, mode=mode,
                name='env_' + mode, title='T')
            self.assertTrue(result.get('success'), result)
        anns = self._annotations(self.workspace)
        self.assertEqual(len(anns), 3)
        for ann in anns:
            self.assertFalse(ann.Editing, ann.name)
            self.assertTrue(ann.utility, ann.name)

    def test_tdxn_import_skips_oncreate(self):
        src = self.sandbox.create(baseCOMP, 'ann_focus_src')
        note = self.embody.op('envoy_layout').module.new_annotation(
            src, name='annotate1')
        note.par.Titletext = 'Plasma'
        note.utility = True  # as the TD UI makes one; the file keeps either
        doc = self.embody.ext.TDXN.ExportNetwork(
            src.path, output_file=None, embed_all=True)
        doc = doc.get('tdn', doc)
        result = self.embody.ext.TDXN.ImportNetwork(
            self.workspace.path, doc, clear_first=True)
        self.assertTrue(result.get('success'), result.get('error'))
        anns = self._annotations(self.workspace)
        self.assertEqual([a.par.Titletext.eval() for a in anns], ['Plasma'])
        self.assertFalse(anns[0].Editing)
        self.assertTrue(anns[0].utility)

    def test_install_seat_note_skips_oncreate(self):
        embody = self.workspace.create(baseCOMP, 'fake_embody')
        table = self.workspace.create(tableDAT, 'fake_table')
        note = self.embody.op('envoy_layout').module.seat_install(
            self.workspace, embody, table, 'body')
        self.assertFalse(note.Editing)
        self.assertTrue(note.utility)
        self.assertTrue(note.activeViewer)  # TD's normal state; it draws
