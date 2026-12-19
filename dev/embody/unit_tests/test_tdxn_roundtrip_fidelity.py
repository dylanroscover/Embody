"""
Test suite: TDXN round-trip fidelity, judged by an INDEPENDENT oracle.

Every test here exports a network, imports it into a fresh COMP and compares
the two LIVE networks through tdxn_verify, the differ the product ships: it
reads every parameter, flag, wire, custom page and definition straight from
TD, never through the exporter's output or its skip tables. An oracle that
shares the implementation's exclusions cannot see what the implementation
drops.

Born from issue #209 (Function Store, 2026-12-02): an outside comparator run
over a 3,700-operator project found six losses the example-based suites had
never asked about. The differ's few exclusions are in tdxn_verify, each with
its reason; adding one is a statement that the loss is intended.
"""

import enum

# Import EmbodyTestCase (injected by runner, or from DAT for backwards compat)
try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass  # EmbodyTestCase already injected by test runner


class Colour(enum.IntEnum):
    RED = 3


class Label(str):
    pass


class TestTDXNRoundtripFidelity(EmbodyTestCase):

    @property
    def tdn(self):
        """Resolved inline every access: TDXNExt reinits on any source edit."""
        return self.embody.ext.TDXN

    @property
    def modes(self):
        """The ParMode enum, which TD does not expose as a module global."""
        return type(self.sandbox.par.clone.mode)

    # --- the oracle --------------------------------------------------------

    @property
    def verify(self):
        """Resolved every access, like the extension."""
        return self.embody.op('tdxn_verify').module

    def _flags(self, o):
        return self.verify.flagNames(o, self.sandbox)

    def _roundtrip(self, src, name='rt_dst'):
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_storage=True, include_dat_content=True)
        self.assertTrue(doc.get('success'), doc.get('error'))
        # The document must survive its own serializer and parser.
        mod = self.embody.op('TDXNExt').module
        tdn = mod.tdxn_load(mod.tdxn_dump(doc['tdn']))
        dst = self.sandbox.create(baseCOMP, name)
        r = self.tdn.ImportNetwork(
            target_path=dst.path, tdn=tdn, clear_first=True)
        self.assertTrue(r.get('success'), r.get('error'))
        return dst

    def _assert_same_network(self, src, dst):
        v = self.verify
        diffs = v.diff(v.snapshot(src, self.sandbox),
                       v.snapshot(dst, self.sandbox))
        self.assertEqual([], diffs, 'lost in the round trip:\n'
                         + '\n'.join(v.describe(d) for d in diffs))

    # --- issue #209 finding 2: Pulse expressions and binds -----------------

    def test_custom_pulse_expression_and_bind_survive(self):
        """A Pulse forwarded by expression, and buttons bound to it, is a
        common component pattern; every one came back a dead constant."""
        src = self.sandbox.create(baseCOMP, 'pulse_src')
        pg = src.appendCustomPage('Custom')
        pg.appendPulse('Go')
        pg.appendToggle('Flag')
        kid = src.create(baseCOMP, 'child')
        kp = kid.appendCustomPage('Custom')
        pe = kp.appendPulse('Viaexpr')[0]
        pe.expr = 'parent().par.Go'
        pe.mode = self.modes.EXPRESSION
        pb = kp.appendPulse('Viabind')[0]
        pb.bindExpr = 'parent().par.Go'
        pb.mode = self.modes.BIND
        me_ = kp.appendMomentary('Momexpr')[0]
        me_.expr = 'parent().par.Flag'
        me_.mode = self.modes.EXPRESSION
        dst = self._roundtrip(src)
        k2 = dst.op('child')
        self.assertEqual(k2.par.Viaexpr.mode, self.modes.EXPRESSION)
        self.assertEqual(k2.par.Viaexpr.expr, 'parent().par.Go')
        self.assertEqual(k2.par.Viabind.mode, self.modes.BIND)
        self.assertEqual(k2.par.Viabind.bindExpr, 'parent().par.Go')
        self.assertEqual(k2.par.Momexpr.mode, self.modes.EXPRESSION)
        self._assert_same_network(src, dst)

    def test_builtin_pulse_expression_and_bind_survive(self):
        """Same loss on built-ins: a Timer CHOP started by an expression, a
        Feedback TOP reset bound to a custom Pulse."""
        src = self.sandbox.create(baseCOMP, 'bpulse_src')
        src.appendCustomPage('Custom').appendPulse('Go')
        timer = src.create(timerCHOP, 'timer1')
        timer.par.start.expr = "parent().par.Go"
        timer.par.start.mode = self.modes.EXPRESSION
        fb = src.create(feedbackTOP, 'feedback1')
        fb.par.resetpulse.bindExpr = 'parent().par.Go'
        fb.par.resetpulse.mode = self.modes.BIND
        dst = self._roundtrip(src)
        self.assertEqual(dst.op('timer1').par.start.mode, self.modes.EXPRESSION)
        self.assertEqual(dst.op('timer1').par.start.expr, 'parent().par.Go')
        self.assertEqual(dst.op('feedback1').par.resetpulse.mode, self.modes.BIND)
        self.assertEqual(dst.op('feedback1').par.resetpulse.bindExpr,
                         'parent().par.Go')

    def test_a_constant_pulse_value_in_a_file_is_never_applied(self):
        """A file carrying `value: true` on a Pulse or Momentary must not
        fire or latch it on load. The Momentary is the observable one: a
        constant holds on it, where a Pulse reads 0 again at once."""
        doc = {'format': 'tdn', 'version': '2.0', 'type': 'baseCOMP',
               'operators': [{
                   'name': 'host', 'type': 'baseCOMP',
                   'custom_pars': {'Custom': [
                       {'name': 'Go', 'style': 'Pulse', 'value': True},
                       {'name': 'Hold', 'style': 'Momentary',
                        'value': True}]},
                   'children': [{
                       'name': 'timer1', 'type': 'timerCHOP',
                       'parameters': {'start': True}}]}]}
        dst = self.sandbox.create(baseCOMP, 'latched_dst')
        r = self.tdn.ImportNetwork(target_path=dst.path, tdn=doc,
                                   clear_first=True)
        self.assertTrue(r.get('success'), r.get('error'))
        host = dst.op('host')
        for par in (host.par.Hold, host.par.Go,
                    host.op('timer1').par.start):
            self.assertEqual(par.mode, self.modes.CONSTANT)
            self.assertFalse(par.val, f'{par.name}: a constant pulse was applied')

    def test_an_action_par_in_a_sequence_block_ships_only_its_reference(self):
        """Sequence blocks are written by their own path: a held Momentary
        there still shipped `true`, which the reader then had to refuse."""
        src = self.sandbox.create(baseCOMP, 'seqpulse_src')
        host = src.create(baseCOMP, 'host')
        page = host.appendCustomPage('Items')
        page.appendPulse('Go')
        page.appendSequence('Items')
        page.appendPulse('Itemfire')
        page.appendMomentary('Itemhold')
        page.appendStr('Itemlabel')
        host.seq.Items.blockSize = 3
        host.seq.Items.numBlocks = 2
        host.par.Items0itemlabel = 'a'
        host.par.Items0itemhold.val = 1
        host.par.Items1itemfire.expr = 'me.par.Go'
        host.par.Items1itemfire.mode = self.modes.EXPRESSION
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        self.assertEqual(doc['operators'][0]['sequences']['Items'],
                         [{'itemlabel': 'a'}, {'itemfire': '=me.par.Go'}])
        dst = self._roundtrip(src)
        fire = dst.op('host').par.Items1itemfire
        self.assertEqual(fire.mode, self.modes.EXPRESSION)
        self.assertEqual(fire.expr, 'me.par.Go')
        self._assert_same_network(src, dst)

    # --- issue #209 finding 4: external .tox toggles -----------------------

    def test_external_tox_toggles_turned_off_stay_off(self):
        src = self.sandbox.create(baseCOMP, 'toggles_src')
        kid = src.create(baseCOMP, 'child')
        kid.par.enableexternaltox = False
        kid.par.reloadcustom = False
        kid.par.savebackup = False
        dst = self._roundtrip(src)
        k2 = dst.op('child')
        self.assertFalse(k2.par.enableexternaltox.eval())
        self.assertFalse(k2.par.reloadcustom.eval())
        self.assertFalse(k2.par.savebackup.eval())
        self._assert_same_network(src, dst)

    def test_external_tox_toggle_on_a_widget_is_judged_by_its_creation_value(self):
        """A Button COMP is created with Enable External .tox OFF although
        the parameter's default reads True. Turned ON it must come back on;
        left alone it must not be written at all."""
        src = self.sandbox.create(baseCOMP, 'btn_src')
        src.create(buttonCOMP, 'fresh1')
        on = src.create(buttonCOMP, 'turned_on1')
        on.par.enableexternaltox = True
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        fresh = next(o for o in doc['operators'] if o['name'] == 'fresh1')
        self.assertNotIn('enableexternaltox', fresh.get('parameters', {}),
                         'a creation value is not authored state')
        dst = self._roundtrip(src)
        self.assertFalse(dst.op('fresh1').par.enableexternaltox.eval())
        self.assertTrue(dst.op('turned_on1').par.enableexternaltox.eval())
        self._assert_same_network(src, dst)

    # --- issue #209 finding 4, second half: creation expressions -----------

    def test_a_creation_expression_set_back_to_a_constant_stays_constant(self):
        """TD creates some parameters in expression mode (a Button COMP's
        clone, a Movie File In's index, a CHOP's rate). Switched to a
        constant that equals the parameter default, the value was omitted
        and the creation expression came back: a cleared clone re-armed, a
        frozen movie played."""
        src = self.sandbox.create(baseCOMP, 'creation_src')
        btn = src.create(buttonCOMP, 'btn1')
        btn.par.clone.mode = self.modes.CONSTANT
        btn.par.clone = ''
        movie = src.create(moviefileinTOP, 'movie1')
        movie.par.index.mode = self.modes.CONSTANT
        movie.par.index = 0
        const = src.create(constantCHOP, 'const1')
        const.par.rate.mode = self.modes.CONSTANT
        const.par.rate = const.par.rate.default
        src.create(constantCHOP, 'untouched')
        dst = self._roundtrip(src)
        self.assertEqual(dst.op('btn1').par.clone.mode, self.modes.CONSTANT)
        self.assertEqual(dst.op('btn1').par.clone.val, '')
        self.assertEqual(dst.op('movie1').par.index.mode, self.modes.CONSTANT)
        self.assertEqual(dst.op('const1').par.rate.mode, self.modes.CONSTANT)
        self.assertEqual(dst.op('untouched').par.rate.mode, self.modes.EXPRESSION)
        self._assert_same_network(src, dst)

    # --- companions TD spawns with an operator ------------------------------

    def test_a_companion_dat_the_author_removed_stays_removed(self):
        """TD docks a callbacks DAT to a new Timer CHOP and to the text
        inside a Button COMP. Deleted by the author (the Button ships
        without one), it grew back on every rebuild."""
        src = self.sandbox.create(baseCOMP, 'companion_src')
        src.create(buttonCOMP, 'btn1')
        bare = src.create(timerCHOP, 'bare1')
        src.op('bare1_callbacks').destroy()
        bare.par.callbacks = ''
        # deleted and nothing else: TD leaves the parameter naming it
        src.create(timerCHOP, 'dangling1')
        src.op('dangling1_callbacks').destroy()
        # an info DAT is named by no parameter of its host at all
        src.create(glslTOP, 'glsl1')
        src.op('glsl1_info').destroy()
        src.create(timerCHOP, 'kept1')
        dst = self._roundtrip(src)
        self.assertIsNone(dst.op('bare1_callbacks'))
        self.assertIsNone(dst.op('dangling1_callbacks'))
        self.assertIsNone(dst.op('glsl1_info'))
        self.assertIsNotNone(dst.op('glsl1_pixel'))
        self.assertEqual(dst.op('dangling1').par.callbacks.val,
                         'dangling1_callbacks')
        self.assertIsNotNone(dst.op('kept1_callbacks'))
        self._assert_same_network(src, dst)

    def test_a_companion_is_removed_only_on_the_word_of_a_full_file(self):
        """A host naming a sibling the file does not list proves a removal
        only where the exporter lists every child (6.3.12 on). An older
        file, or an entry written by hand without the parameter, keeps
        what TD creates."""
        named = {'name': 'timer1', 'type': 'timerCHOP',
                 'parameters': {'callbacks': 'timer1_callbacks'}}
        cases = (('Embody/6.3.12', named, False),
                 ('Embody/6.3.11', named, True),
                 (None, named, True),
                 ('Embody/6.3.12', {'name': 'timer1', 'type': 'timerCHOP'},
                  True))
        for n, (generator, entry, kept) in enumerate(cases):
            dst = self.sandbox.create(baseCOMP, f'word_dst{n}')
            doc = {'operators': [dict(entry)]}
            if generator:
                doc['generator'] = generator
            r = self.tdn.ImportNetwork(
                target_path=dst.path, clear_first=True, tdn=doc)
            self.assertTrue(r.get('success'), r.get('error'))
            self.assertEqual(dst.op('timer1_callbacks') is not None, kept,
                             (generator, entry))

    def test_a_companion_the_author_undocked_stays_undocked(self):
        """An entry reuses the DAT TD docked to its host: an export that
        wrote no `dock` for it means the author undocked it. A file no
        export wrote says nothing either way and keeps TD's dock."""
        src = self.sandbox.create(baseCOMP, 'undock_src')
        src.create(timerCHOP, 'timer1')
        src.op('timer1_callbacks').dock = None
        src.create(timerCHOP, 'timer2')
        dst = self._roundtrip(src, 'undock_dst')
        self.assertIsNone(dst.op('timer1_callbacks').dock)
        self.assertEqual(dst.op('timer2_callbacks').dock, dst.op('timer2'))
        # written by hand, or before an export wrote `dock` (5.0.203)
        for n, generator in enumerate((None, 'Embody/5.0.190')):
            hand = self.sandbox.create(baseCOMP, f'undock_hand{n}')
            doc = {'operators': [
                {'name': 'timer1', 'type': 'timerCHOP'},
                {'name': 'timer1_callbacks', 'type': 'textDAT'}]}
            if generator:
                doc['generator'] = generator
            r = self.tdn.ImportNetwork(
                target_path=hand.path, clear_first=True, tdn=doc)
            self.assertTrue(r.get('success'), r.get('error'))
            self.assertEqual(
                hand.op('timer1_callbacks').dock, hand.op('timer1'),
                generator)

    def test_only_a_colour_an_author_set_is_written(self):
        """TD colours a new operator by its type (0.67 for most, 0.55 for a
        Button COMP on 2025.33230). Compared with one fixed grey, every
        untouched operator wrote its colour and a colour near that grey
        was dropped."""
        src = self.sandbox.create(baseCOMP, 'colour_src')
        src.create(noiseTOP, 'noise1')
        src.create(buttonCOMP, 'btn1')
        # never create(): that takes the keyboard in the live session
        self.embody.op('envoy_layout').module.new_annotation(src, 'note1')
        grey = src.create(nullTOP, 'grey1')
        grey.color = (0.545, 0.545, 0.545)
        grey.nodeWidth, grey.nodeHeight = 200, 100
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)
        self.assertTrue(doc.get('success'), doc.get('error'))
        tdn = doc['tdn']
        entries = {e['name']: e for e in tdn['operators']}
        self.assertNotIn('color', tdn)
        self.assertNotIn('color', entries['noise1'])
        self.assertNotIn('color', entries['btn1'])
        self.assertIn('color', entries['grey1'])
        self.assertEqual(entries['grey1']['size'], [200, 100])
        self._assert_same_network(src, self._roundtrip(src))

    def test_an_untouched_operator_takes_nothing_from_its_siblings(self):
        """type_defaults lifts a colour or size only when every operator of
        the type carries it. With absent now meaning "as TD made it", one
        lifted from the painted ones would repaint the untouched one."""
        src = self.sandbox.create(baseCOMP, 'mixed_src')
        for i, name in enumerate(('painted1', 'painted2')):
            painted = src.create(noiseTOP, name)
            painted.nodeX = 400 * i
            painted.color = (0.2, 0.6, 0.9)
            painted.nodeWidth, painted.nodeHeight = 300, 150
        plain = src.create(noiseTOP, 'plain')
        plain.nodeX = 800
        created = (tuple(plain.color), plain.nodeWidth, plain.nodeHeight)
        dst = self._roundtrip(src)
        back = dst.op('plain')
        self.assertEqual(
            (tuple(back.color), back.nodeWidth, back.nodeHeight), created)
        self._assert_same_network(src, dst)

    def test_an_untouched_operator_is_still_written(self):
        """An entry with nothing but a name and a type was left out as
        something TD recreates. Only the stale grey kept that from costing
        every untouched operator: each one wrote a colour."""
        src = self.sandbox.create(baseCOMP, 'bare_src')
        src.create(noiseTOP, 'noise1')
        inner = src.create(baseCOMP, 'inner1')
        inner.create(nullCHOP, 'null1')
        dst = self._roundtrip(src)
        self.assertIsNotNone(dst.op('noise1'))
        self.assertIsNotNone(dst.op('inner1/null1'))
        self._assert_same_network(src, dst)

    def test_what_td_creates_inside_a_comp_stays_deleted(self):
        """A Geometry COMP is created with torus1 inside. Deleted by the
        author and nothing put in its place, it came back on a rebuild;
        left alone, it must still be there."""
        src = self.sandbox.create(baseCOMP, 'spawn_src')
        src.create(geometryCOMP, 'emptied1').op('torus1').destroy()
        src.create(geometryCOMP, 'stock1')
        dst = self._roundtrip(src)
        self.assertEqual(dst.op('emptied1').children, [])
        self.assertIsNotNone(dst.op('stock1/torus1'))
        self._assert_same_network(src, dst)

    def test_a_file_that_lists_no_children_keeps_what_td_creates(self):
        """Older files have no `children` key on a COMP
        whose contents were left out as defaults."""
        dst = self.sandbox.create(baseCOMP, 'old_file_dst')
        r = self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=True,
            tdn={'operators': [{'name': 'geo1', 'type': 'geometryCOMP'}]})
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertIsNotNone(dst.op('geo1/torus1'))

    def test_children_with_nothing_under_it_is_no_list_of_children(self):
        """`children:` followed by nothing loads as None. The import
        cleared the destination, emptied the new COMP and then raised."""
        for doc in (
                [{'name': 'geo1', 'type': 'geometryCOMP', 'children': None}],
                {'type_defaults': {'geometryCOMP': {'flags': ['-viewer']}},
                 'operators': [{'name': 'geo1', 'type': 'geometryCOMP',
                                'children': None}]}):
            dst = self.sandbox.create(baseCOMP, 'null_children_dst')
            r = self.tdn.ImportNetwork(
                target_path=dst.path, clear_first=True, tdn=doc)
            self.assertTrue(r.get('success'), r.get('error'))
            self.assertIsNotNone(dst.op('geo1/torus1'))
            dst.destroy()

    def test_docks_into_a_comp_being_cleared_are_released_first(self):
        """TD raises past any except when a dock target goes before the
        operator docked to it. A kept pair stays docked."""
        comp = self.sandbox.create(baseCOMP, 'undock_src')
        doomed = comp.create(textDAT, 'doomed_dock')
        doomed.dock = comp.create(nullTOP, 'doomed_host')
        host = comp.create(nullTOP, 'kept_host')
        kept = comp.create(textDAT, 'kept_dock')
        kept.dock = host
        self.tdn._undockChildren(comp, keep={host.path, kept.path})
        self.assertIsNone(doomed.dock)
        self.assertEqual(kept.dock, host)

    def test_a_rebuild_resets_a_root_colour_the_file_leaves_out(self):
        """A file says nothing about a colour TD gives the type itself. The
        COMP it rebuilds is not recreated, so one painted since (or on
        another machine) kept its paint. A merge leaves it alone."""
        src = self.sandbox.create(baseCOMP, 'root_colour_src')
        src.create(noiseTOP, 'noise1')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)
        self.assertTrue(doc.get('success'), doc.get('error'))
        self.assertNotIn('color', doc['tdn'])
        dst = self.sandbox.create(baseCOMP, 'root_colour_dst')
        created = tuple(dst.color)
        painted = (0.9, 0.1, 0.1)
        dst.color = painted
        r = self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=False, tdn=doc['tdn'])
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual([round(c, 2) for c in dst.color], list(painted))
        r = self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=True, tdn=doc['tdn'])
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(tuple(dst.color), created)

    def test_a_rebuild_resets_no_colour_the_document_has_no_say_in(self):
        """A dict of operators alone says nothing of the COMP they go
        into, and a file imported into a COMP Embody painted for its tag
        is not that COMP's own (its own carries the tag's colour)."""
        painted = [0.9, 0.1, 0.1]
        dst = self.sandbox.create(baseCOMP, 'no_say_dst')
        dst.color = painted
        r = self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=True,
            tdn={'operators': [{'name': 'noise1', 'type': 'noiseTOP'}]})
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual([round(c, 2) for c in dst.color], painted)
        src = self.sandbox.create(baseCOMP, 'no_say_src')
        src.create(noiseTOP, 'noise1')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)
        self.assertNotIn('color', doc['tdn'])
        for tag in (self.tdn.tdxnTags()[0], self.embody.par.Toxtag.eval()):
            dst.tags = [tag]
            r = self.tdn.ImportNetwork(
                target_path=dst.path, clear_first=True, tdn=doc['tdn'])
            self.assertTrue(r.get('success'), r.get('error'))
            self.assertEqual([round(c, 2) for c in dst.color], painted, tag)
        dst.tags = []

    def test_an_annotation_keeps_more_than_its_summary(self):
        """An annotation entry held nine properties. A rebuild lost the
        rest: the OP Viewer page, alignment, word wrap, an expression,
        tags, a comment, the utility flag, and the background's link to
        the node colour."""
        src = self.sandbox.create(baseCOMP, 'note_src')
        src.create(noiseTOP, 'noise1')
        new_annotation = self.embody.op('envoy_layout').module.new_annotation
        linked = new_annotation(src, 'linked1')
        linked.color = (0.2, 0.4, 0.6)
        fixed = new_annotation(src, 'fixed1')
        fixed.utility = True
        fixed.color = (0.9, 0.1, 0.1)
        fixed.par.Backcolorr, fixed.par.Backcolorg = 0.3, 0.5
        fixed.par.Backcolorb = 0.7
        fixed.par.Titlealign = 'center'
        fixed.par.Bodywordwrap = False
        fixed.par.Opviewerdisplay = True
        fixed.par.Opviewer = 'noise1'
        fixed.par.Titletext.expr = "me.parent().name"
        fixed.par.Titletext.mode = self.modes.EXPRESSION
        fixed.tags.add('keep')
        fixed.comment = 'why this is here'
        dst = self._roundtrip(src)
        self.assertFalse(dst.op('linked1').utility)
        self._assert_same_network(src, dst)

    def test_a_reused_annotation_follows_its_node_colour_again(self):
        """An import that finds the annotation already there (clear_first
        off) left constants in a background the file says follows the node
        colour."""
        new_annotation = self.embody.op('envoy_layout').module.new_annotation
        src = self.sandbox.create(baseCOMP, 'relink_src')
        new_annotation(src, 'note1').color = (0.2, 0.4, 0.6)
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)
        self.assertTrue(doc.get('success'), doc.get('error'))
        dst = self.sandbox.create(baseCOMP, 'relink_dst')
        stale = new_annotation(dst, 'note1')
        for name in self.tdn._ANNOTATION_BACKCOLOR:
            stale.par[name] = 0.9
        r = self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=False, tdn=doc['tdn'])
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(len(dst.findChildren(
            type=annotateCOMP, depth=1, includeUtility=True)), 1)
        stale.color = (0.1, 0.8, 0.3)
        self.assertEqual(
            [round(stale.par[name].eval(), 2)
             for name in self.tdn._ANNOTATION_BACKCOLOR], [0.1, 0.8, 0.3])

    def test_a_reused_annotation_takes_the_colour_with_no_master_to_copy(self):
        """With no TDAnnotate master to copy the expressions from, the
        background kept whatever constants it held."""
        layout = self.embody.op('envoy_layout').module
        src = self.sandbox.create(baseCOMP, 'nomaster_src')
        layout.new_annotation(src, 'note1').color = (0.2, 0.4, 0.6)
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)
        self.assertTrue(doc.get('success'), doc.get('error'))
        self.assertTrue(doc['tdn']['annotations'][0].get('colorFromNode'))
        dst = self.sandbox.create(baseCOMP, 'nomaster_dst')
        stale = layout.new_annotation(dst, 'note1')
        for name in self.tdn._ANNOTATION_BACKCOLOR:
            stale.par[name] = 0.9
        real = layout.annotate_master
        layout.annotate_master = lambda: None
        try:
            r = self.tdn.ImportNetwork(
                target_path=dst.path, clear_first=False, tdn=doc['tdn'])
        finally:
            layout.annotate_master = real
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(
            [round(stale.par[name].eval(), 2)
             for name in self.tdn._ANNOTATION_BACKCOLOR], [0.2, 0.4, 0.6])

    def test_a_creation_probe_that_failed_is_retried_at_the_next_export(self):
        """A probe that raised once pinned its type to the par.default diff
        for the rest of the session, and the issue #209 losses with it."""
        src = self.sandbox.create(baseCOMP, 'probe_src')
        bare = src.create(timerCHOP, 'bare1')
        src.op('bare1_callbacks').destroy()
        bare.par.callbacks = ''
        tdn = self.tdn
        tdn._creation_state_cache.pop('timerCHOP', None)
        tdn._creation_probe_retried.discard('timerCHOP')

        def entry():
            doc = tdn.ExportNetwork(
                root_path=src.path, output_file=None, interactive=False)
            self.assertTrue(doc.get('success'), doc.get('error'))
            return doc['tdn']['operators'][0]

        def broken():
            raise RuntimeError('forced (test)')

        tdn._scanWorkspace = broken
        try:
            self.assertNotIn('callbacks', entry().get('parameters', {}))
        finally:
            del tdn._scanWorkspace
        self.assertEqual(entry()['parameters']['callbacks'], '')

    def test_a_failed_probe_is_retried_once(self):
        """The next export retries it, so one bad moment cannot flip a file
        for the session. A type that fails again keeps its fallback: every
        export after that paid a failing create() and a WARNING for it."""
        tdn = self.tdn
        marker = '_noSuchTypeForTest'
        fallback = {'spawns': None}
        tdn._creation_probe_failed.add(marker)
        tdn._creation_state_cache[marker] = fallback
        tdn._runtime_creation_cache[marker] = {}
        try:
            tdn._beginExport()
            self.assertNotIn(marker, tdn._creation_probe_failed)
            self.assertNotIn(marker, tdn._creation_state_cache)
            self.assertNotIn(marker, tdn._runtime_creation_cache)
            tdn._creation_probe_failed.add(marker)
            tdn._creation_state_cache[marker] = fallback
            tdn._beginExport()
            self.assertIs(tdn._creation_state_cache.get(marker), fallback)
        finally:
            tdn._creation_probe_failed.discard(marker)
            tdn._creation_probe_retried.discard(marker)
            tdn._creation_state_cache.pop(marker, None)
            tdn._runtime_creation_cache.pop(marker, None)

    def test_an_export_hook_that_runs_late_leaves_the_next_export_alone(self):
        """An async export may start once the one before it has handed its
        batches to the worker. That one's completion hook then cleared the
        new export's state: it never finished and timed out 5 minutes on."""
        tdn = self.tdn
        prev = tdn._export_state
        running = {'done': False, 'result': None}
        tdn._export_state = running
        tdn._log = lambda *args, **kwargs: None
        try:
            tdn._onExportSuccess({'done': True, 'result': None})
            self.assertIs(tdn._export_state, running)
            tdn._onExportError(RuntimeError('forced (test)'),
                               {'done': True, 'result': None})
            self.assertIs(tdn._export_state, running)
        finally:
            del tdn._log
            tdn._export_state = prev

    def test_both_exports_begin_with_the_reset(self):
        """The async export once skipped it, so a probe that failed stayed
        failed for every shortcut export and project snapshot."""
        tdn = self.tdn
        src = self.sandbox.create(baseCOMP, 'reset_src')
        calls = []
        reset = tdn._beginExport

        class Stop(Exception):
            pass

        def stop(*args, **kwargs):
            raise Stop()
        prev_state = tdn._export_state
        tdn._export_state = None
        tdn._beginExport = lambda: (calls.append(1), reset())
        try:
            tdn.ExportNetwork(root_path=src.path)
            self.assertEqual(len(calls), 1, 'the sync export')
            tdn._collectAllPaths = stop  # before any frame or thread starts
            with self.assertRaises(Stop):
                tdn.ExportNetworkAsync(root_path=src.path)
            self.assertEqual(len(calls), 2, 'the async export')
        finally:
            del tdn._beginExport
            tdn.__dict__.pop('_collectAllPaths', None)
            tdn._export_state = prev_state

    def _both_exports(self, src, max_depth=None):
        """(sync, async) documents for src, each written to a file by its
        own export: ExportNetwork, and ExportNetworkAsync with its real
        worker, the frames it would take driven here."""
        import time
        tdn = self.tdn
        folder = self.embody.ext.Embody.buildAbsolutePath(
            self.embody.ext.Embody._buildTDXNRelPath(
                self.sandbox)).with_suffix('')
        folder.mkdir(parents=True, exist_ok=True)
        files = [folder / 'parity_sync.tdxn', folder / 'parity_async.tdxn']
        try:
            done = tdn.ExportNetwork(
                root_path=src.path, output_file=str(files[0]),
                max_depth=max_depth, interactive=False)
            self.assertTrue(done.get('success'), done.get('error'))
            refused = tdn.ExportNetworkAsync(
                root_path=src.path, output_file=str(files[1]),
                max_depth=max_depth, show_progress=False)
            self.assertIsNone(refused, refused)
            state = tdn._export_state
            self.assertEqual((state or {}).get('root_path'), src.path,
                             'the async export did not start')
            for _ in range(1000):
                if state['done']:
                    break
                tdn._onExportRefresh()
            self.assertTrue(state['done'], 'the batches never finished')
            self.assertIsNone(state['error'])
            # the worker writes off the main thread; a ceiling, not a budget
            deadline = time.monotonic() + 60
            while state['result'] is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual((state['result'] or {}).get('error'), None,
                             state['result'])
            docs = [tdn.tdxn_load(f.read_text(encoding='utf-8'))
                    for f in files]
        finally:
            for f in files:
                if f.is_file():
                    f.unlink()
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        for doc in docs:
            doc.pop('exported_at', None)
        return docs

    def test_an_async_export_that_cannot_read_an_operator_writes_no_file(self):
        """The sync export fails whole when one operator cannot be read. The
        async one logged it and wrote the file without that operator, which
        the next rebuild then destroyed."""
        import time
        tdn = self.tdn
        src = self.sandbox.create(baseCOMP, 'async_fail_src')
        src.create(nullTOP, 'ok1')
        src.create(nullTOP, 'bad1')
        folder = self.embody.ext.Embody.buildAbsolutePath(
            self.embody.ext.Embody._buildTDXNRelPath(
                self.sandbox)).with_suffix('')
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / 'async_fail.tdxn'
        real = tdn._exportSingleOp

        def failing(target, *args, **kwargs):
            if target.name == 'bad1':
                raise RuntimeError('forced (test)')
            return real(target, *args, **kwargs)
        tdn._exportSingleOp = failing
        tdn._log = lambda *args, **kwargs: None
        try:
            refused = tdn.ExportNetworkAsync(
                root_path=src.path, output_file=str(out),
                show_progress=False)
            self.assertIsNone(refused, refused)
            state = tdn._export_state
            for _ in range(1000):
                if state['done']:
                    break
                tdn._onExportRefresh()
            self.assertIn('bad1', state['error'] or '')
            # the worker wakes on the error at once; give a write the time
            # to land if it wrongly happens
            deadline = time.monotonic() + 1
            while not out.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(out.is_file(), 'a file was written anyway')
        finally:
            del tdn._exportSingleOp
            del tdn._log
            if out.is_file():
                out.unlink()
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()

    def _async_parity_network(self):
        src = self.sandbox.create(baseCOMP, 'parity_src')
        src.create(geometryCOMP, 'emptied1').op('torus1').destroy()
        src.create(geometryCOMP, 'stock1')
        self.embody.op('envoy_layout').module.new_annotation(
            src, 'root_note').color = (0.2, 0.4, 0.6)
        src.create(baseCOMP, 'excluded_top').tags.add(
            self.embody.par.Tdxnexcludetag.eval())
        plain = src.create(baseCOMP, 'plain1')
        plain.create(noiseTOP, 'noise1')
        self.embody.op('envoy_layout').module.new_annotation(plain, 'note1')
        hidden = plain.create(baseCOMP, 'nested_excluded')
        hidden.tags.add(self.embody.par.Tdxnexcludetag.eval())
        hidden.create(nullCHOP, 'null1')
        master = src.create(baseCOMP, 'master1')
        master.create(nullTOP, 'null1')
        clone = src.create(baseCOMP, 'clone1')
        clone.par.enablecloning = True
        clone.par.clone = master.name
        clone.cook(force=True)
        self.assertIsNotNone(clone.op('null1'), 'the clone did not sync')
        return src

    def test_the_async_export_writes_what_the_sync_export_writes(self):
        """Two walks decided what goes in a file. The async one (the
        re-export shortcuts, the project snapshot) wrote no `children: []`
        for an emptied Geometry COMP, so its torus came back; it also
        dropped a nested excluded COMP the sync one keeps, and wrote out
        the children of a sibling clone."""
        src = self._async_parity_network()
        sync, late = self._both_exports(src)
        self.assertEqual(late, sync)
        by_name = {e['name']: e for e in late['operators']}
        self.assertEqual(by_name['emptied1']['children'], [])
        self.assertNotIn('children', by_name['clone1'])
        self.assertNotIn('excluded_top', by_name)
        names = [c['name'] for c in by_name['plain1']['children']]
        self.assertIn('nested_excluded', names)
        self.assertEqual([a['name'] for a in late['annotations']],
                         ['root_note'])
        self.assertEqual([a['name'] for a in by_name['plain1']['annotations']],
                         ['note1'])

    def test_the_async_export_stops_where_the_sync_export_stops(self):
        """Past max_depth neither walk says anything about a COMP's
        contents: an empty list there would clear them on import."""
        src = self._async_parity_network()
        sync, late = self._both_exports(src, max_depth=0)
        self.assertEqual(late, sync)
        for entry in late['operators']:
            self.assertNotIn('children', entry, entry['name'])
            self.assertNotIn('annotations', entry, entry['name'])

    def test_only_an_annotations_own_parameters_are_applied(self):
        """An entry's `parameters` were set by name on the annotateCOMP,
        which also has the extension slots and global shortcut every COMP
        has: a pasted file could mount code there, past the scanner."""
        dst = self.sandbox.create(baseCOMP, 'ann_pars_dst')
        r = self.tdn.ImportNetwork(target_path=dst.path, clear_first=True, tdn={
            'operators': [],
            'annotations': [{
                'name': 'note1', 'mode': 'annotate', 'size': [400, 300],
                'parameters': {
                    'Titlealign': 'center',
                    'opshortcut': 'TestHijack209',
                    'ext0object': "op('nothing')",
                    'ext0promote': True,
                    'parentshortcut': 'TestHijack209'}}]})
        self.assertTrue(r.get('success'), r.get('error'))
        note = dst.op('note1') or next(
            c for c in dst.findChildren(includeUtility=True, depth=1)
            if c.name == 'note1')
        fresh = self.embody.op('envoy_layout').module.new_annotation(
            dst, 'fresh1')
        self.assertEqual(note.par.Titlealign.eval(), 'center')
        for name in ('opshortcut', 'ext0object', 'ext0promote',
                     'parentshortcut'):
            self.assertEqual(note.par[name].eval(), fresh.par[name].eval(),
                             name)
        self.assertIsNone(getattr(op, 'TestHijack209', None))

    def test_a_parameter_added_to_an_annotation_is_reported_not_written(self):
        """An entry has no custom_pars to define it at import, so writing
        its value only looked like keeping it."""
        src = self.sandbox.create(baseCOMP, 'ann_added_src')
        note = self.embody.op('envoy_layout').module.new_annotation(
            src, 'note1')
        note.appendCustomPage('Mine').appendStr('Mytag')[0].val = 'x'
        logged = []
        tdn = self.tdn
        tdn._log = lambda message, level='INFO': logged.append(
            (level, message))
        try:
            doc = tdn.ExportNetwork(
                root_path=src.path, output_file=None, interactive=False)
        finally:
            del tdn._log
        self.assertTrue(doc.get('success'), doc.get('error'))
        entry = doc['tdn']['annotations'][0]
        self.assertNotIn('Mytag', entry.get('parameters', {}))
        self.assertTrue(any(level == 'WARNING' and 'Mytag' in message
                            for level, message in logged), logged)

    def test_a_failed_annotation_probe_warns_once_an_export(self):
        """It was retried, and logged, for every annotation in the file;
        then at every export. One retry, at the next export, is enough."""
        src = self.sandbox.create(baseCOMP, 'ann_probe_src')
        layout = self.embody.op('envoy_layout').module
        for i in range(3):
            layout.new_annotation(src, f'note{i}').nodeX = 600 * i
        tdn = self.tdn
        logged = []
        real = layout.new_annotation

        def broken(*args, **kwargs):
            raise RuntimeError('forced (test)')

        def failures():
            return len([m for m in logged if 'Annotation probe failed' in m])

        tdn._annotation_creation = None
        tdn._creation_probe_retried.discard(tdn._ANNOTATION_PROBE)
        tdn._log = lambda message, level='INFO': logged.append(message)
        layout.new_annotation = broken
        try:
            doc = tdn.ExportNetwork(
                root_path=src.path, output_file=None, interactive=False)
            self.assertEqual(failures(), 1)
            for _ in range(2):
                tdn.ExportNetwork(
                    root_path=src.path, output_file=None, interactive=False)
            self.assertEqual(failures(), 2)
        finally:
            layout.new_annotation = real
            del tdn._log
            tdn._annotation_creation = None
            tdn._creation_probe_failed.discard(tdn._ANNOTATION_PROBE)
            tdn._creation_probe_retried.discard(tdn._ANNOTATION_PROBE)
        self.assertTrue(doc.get('success'), doc.get('error'))
        self.assertEqual(len(doc['tdn']['annotations']), 3)

    def test_a_colour_asked_for_outside_an_export_leaves_no_workspace(self):
        """Untagging probes a type's creation colour. The probe workspace
        was only ever removed by an export, so it stayed inside Embody
        and went into the next save."""
        tdn = self.tdn
        comp = self.sandbox.create(baseCOMP, 'colour_probe')
        saved = tdn._creation_state_cache.pop('baseCOMP', None)
        try:
            comp.color = (0.1, 0.2, 0.3)
            self.embody.ext.Embody.resetOpColor(comp)
            self.assertIsNone(self.embody.op('_defaults_workspace'))
            self.assertIsNone(tdn._scan_workspace)
        finally:
            if saved is not None:
                tdn._creation_state_cache.setdefault('baseCOMP', saved)
            tdn._cleanupScanWorkspace()
        fresh = self.sandbox.create(baseCOMP, 'colour_fresh')
        self.assertEqual(tuple(comp.color), tuple(fresh.color))

    def test_a_companion_its_host_still_names_is_never_removed(self):
        """A file that says nothing about the callbacks parameter (every
        file from before the creation-state export) keeps the companion."""
        dst = self.sandbox.create(baseCOMP, 'older_file_dst')
        r = self.tdn.ImportNetwork(target_path=dst.path, clear_first=True, tdn={
            'operators': [{'name': 'timer1', 'type': 'timerCHOP'}]})
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(dst.op('timer1').par.callbacks.eval(),
                         dst.op('timer1_callbacks'))

    def test_a_companion_named_by_an_expression_or_a_bind_stays(self):
        """Removed means the host names it in no mode at all: a constant
        is not the only way to point at a callbacks DAT."""
        tdn = self.tdn
        box = self.sandbox.create(baseCOMP, 'companion_named')
        box.create(textDAT, 'shared_cb')
        hosts = {mode: box.create(timerCHOP, mode + '1')
                 for mode in ('expr', 'bind', 'gone', 'built', 'away',
                              'near', 'lost', 'bound', 'broken')}
        # TD's own name stays in the constant under an expression or a
        # bind, as an import leaves it: only 'gone' and 'lost' clear it
        hosts['gone'].par.callbacks = ''
        hosts['lost'].par.callbacks = ''
        hosts['expr'].par.callbacks.expr = "op('expr1_callbacks')"
        hosts['bind'].par.callbacks.bindExpr = (
            "op('bind1_callbacks').par.language")
        # the name is nowhere in the text: only its value says so
        hosts['built'].par.callbacks.expr = "me.name + '_call' + 'backs'"
        hosts['away'].par.callbacks.expr = "op('shared_cb')"
        # a longer name holding the companion's is not the companion
        hosts['near'].par.callbacks.expr = "op('near1_callbacks_old')"
        # a bind that points elsewhere, and an expression that cannot be
        # evaluated (taken to name it)
        hosts['bound'].par.callbacks.bindExpr = "op('shared_cb').par.language"
        hosts['broken'].par.callbacks.expr = "op('nosuch').par.file"
        self.assertEqual(
            {mode: (h.par.callbacks.mode.name, h.par.callbacks.val)
             for mode, h in hosts.items()},
            {'expr': ('EXPRESSION', 'expr1_callbacks'),
             'bind': ('BIND', 'bind1_callbacks'),
             'gone': ('CONSTANT', ''), 'lost': ('CONSTANT', ''),
             'built': ('EXPRESSION', 'built1_callbacks'),
             'away': ('EXPRESSION', 'away1_callbacks'),
             'near': ('EXPRESSION', 'near1_callbacks'),
             'bound': ('BIND', 'bound1_callbacks'),
             'broken': ('EXPRESSION', 'broken1_callbacks')})
        # 'lost': one of the parameters that named it is no longer there,
        # which proves nothing
        prev, tdn._spawned_docks = tdn._spawned_docks, [
            (host.path, host.path + '_callbacks',
             ['callbacks', 'nosuchpar'] if mode == 'lost' else ['callbacks'],
             False)
            for mode, host in hosts.items()]
        logged = []
        tdn._log = lambda message, level='INFO': logged.append(
            (level, message))
        try:
            tdn._dropRemovedCompanions(set(), False)
        finally:
            del tdn._log
            tdn._spawned_docks = prev
        self.assertEqual(
            sorted(c.name for c in box.children
                   if c.isDAT and c.name != 'shared_cb'),
            ['bind1_callbacks', 'broken1_callbacks', 'built1_callbacks',
             'expr1_callbacks', 'lost1_callbacks'])
        # kept by the rule, never by a check that raised
        self.assertEqual([m for lvl, m in logged if lvl == 'WARNING'], [])

    def test_an_older_file_that_points_its_host_elsewhere_grows_no_dat(self):
        """A rebuild sets the expression and leaves TD's creation name in
        the constant under it: read there, the companion looked named and
        every rebuild grew it back. A full path names it by value."""
        dst = self.sandbox.create(baseCOMP, 'points_away_dst')
        r = self.tdn.ImportNetwork(target_path=dst.path, clear_first=True, tdn={
            'operators': [
                {'name': 'shared_cb', 'type': 'textDAT'},
                {'name': 'timer1', 'type': 'timerCHOP',
                 'parameters': {'callbacks': "=op('shared_cb')"}},
                {'name': 'timer2', 'type': 'timerCHOP',
                 'parameters': {
                     'callbacks': dst.path + '/timer2_callbacks'}}]})
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(dst.op('timer1').par.callbacks.eval(),
                         dst.op('shared_cb'))
        self.assertIsNone(dst.op('timer1_callbacks'))
        self.assertIsNotNone(dst.op('timer2_callbacks'))

    def test_an_entry_that_builds_nothing_still_lists_its_companion(self):
        """An entry with no type (a hand edit) is skipped, and what it
        names read as absent from the file: the DAT TD docked was taken
        for one the author had removed."""
        dst = self.sandbox.create(baseCOMP, 'typeless_dst')
        r = self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=True, tdn={
                'generator': 'Embody/6.3.12', 'operators': [
                    {'name': 'timer1', 'type': 'timerCHOP',
                     'parameters': {'callbacks': 'timer1_callbacks'}},
                    {'name': 'timer1_callbacks'}]})
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertIsNotNone(dst.op('timer1_callbacks'))

    def test_only_a_dat_td_made_with_the_host_is_a_companion(self):
        """A merge leaves what was there alone: a DAT of the user's own
        that a new host docks is never noted, so never removed. A host
        whose companions no parameter names has nothing left to write, so
        its entry has said all it can (a Sync Out CHOP's info DAT)."""
        import types
        tdn = self.tdn
        own = types.SimpleNamespace(
            name='timer1_callbacks', path='/p/timer1_callbacks')
        info = types.SimpleNamespace(name='glsl1_info', path='/p/glsl1_info')
        host = types.SimpleNamespace(
            path='/p/host', docked=[own, info], pars=lambda: [])
        prev, tdn._spawned_docks = tdn._spawned_docks, []
        try:
            tdn._noteSpawnedDocks(host, (), {'timer1_callbacks'})
            noted = list(tdn._spawned_docks)
        finally:
            tdn._spawned_docks = prev
        self.assertEqual(noted, [('/p/host', '/p/glsl1_info', [], True)])

    def test_a_generator_that_is_not_a_plain_version_proves_nothing(self):
        lists = self.tdn._listsEveryChild
        self.assertEqual(
            [lists({'generator': g}) for g in (
                'Embody/6.3.12', 'Embody/6.4', 'Embody/7.0.0',
                'Embody/6.3.11', 'Embody/unknown', 'Embody/6.3.12-dev',
                'Other/9.9.9', '', None)],
            [True, True, True, False, False, False, False, False, False])
        self.assertFalse(lists('not a document'))

    def test_an_import_hands_back_the_dock_notes_it_found(self):
        """A child with its own file is imported inside its parent's
        import: the notes the parent took of TD's docked DATs are its own
        to act on afterwards."""
        tdn = self.tdn
        outer = [('/no/host', '/no/host_callbacks', ['callbacks'], False)]
        prev, tdn._spawned_docks = tdn._spawned_docks, outer
        try:
            dst = self.sandbox.create(baseCOMP, 'nested_dst')
            r = tdn.ImportNetwork(
                target_path=dst.path, clear_first=True, tdn={
                    'operators': [{'name': 'timer1', 'type': 'timerCHOP'}]})
            self.assertTrue(r.get('success'), r.get('error'))
            self.assertIs(tdn._spawned_docks, outer)
            self.assertEqual(
                outer, [('/no/host', '/no/host_callbacks', ['callbacks'], False)])
            # an import that fails after it took its own notes

            def stop(*args, **kwargs):
                raise RuntimeError('stopped mid-import')

            tdn._setParameters = stop
            tdn._log = lambda message, level='INFO': None
            try:
                r = tdn.ImportNetwork(
                    target_path=dst.path, clear_first=True, tdn={
                        'operators': [{'name': 'timer1', 'type': 'timerCHOP'}]})
            finally:
                del tdn._setParameters
                del tdn._log
            self.assertIn('stopped mid-import', r.get('error', ''))
            self.assertIs(tdn._spawned_docks, outer)
        finally:
            tdn._spawned_docks = prev

    def test_an_untagged_node_is_grey_when_its_colour_cannot_be_probed(self):
        """Uninstall and the other cleanup paths reset colours: a probe
        that raises must not stop them."""
        comp = self.sandbox.create(baseCOMP, 'colour_fallback')
        comp.color = (0.1, 0.2, 0.3)
        cls = type(self.tdn)
        real = cls.creationColor

        def broken(*args, **kwargs):
            raise RuntimeError('forced (test)')
        cls.creationColor = broken
        try:
            self.embody.ext.Embody.resetOpColor(comp)
        finally:
            cls.creationColor = real
        self.assertEqual([round(c, 2) for c in comp.color],
                         [0.55, 0.55, 0.55])

    def _logged(self, call):
        """(result, [(level, message)]) of call() with TDXN's log held."""
        tdn = self.tdn
        logged = []
        tdn._log = lambda message, level='INFO': logged.append(
            (level, message))
        try:
            return call(), logged
        finally:
            del tdn._log

    def test_a_type_td_has_no_class_for_is_compared_with_par_default(self):
        """Said once, and not as a failed probe: there is nothing to
        retry."""
        import types
        tdn = self.tdn
        fake = types.SimpleNamespace(opType='noSuchTypeTOP')
        failed = set(tdn._creation_probe_failed)
        try:
            state, logged = self._logged(lambda: tdn._creationState(fake))
            again, relogged = self._logged(lambda: tdn._creationState(fake))
        finally:
            tdn._creation_state_cache.pop('noSuchTypeTOP', None)
            tdn._cleanupScanWorkspace()
        self.assertEqual(
            (state['explicit'], state['values'], state['color'],
             state['size'], state['spawns']),
            (frozenset(), {}, None, None, None))
        self.assertIs(again, state)
        self.assertEqual(
            [level for level, m in logged if 'noSuchTypeTOP' in m],
            ['WARNING'])
        self.assertEqual(relogged, [])
        self.assertEqual(tdn._creation_probe_failed, failed)

    def test_a_default_probe_that_fails_is_said_and_marked_for_a_retry(self):
        tdn = self.tdn
        saved = tdn._runtime_creation_cache.pop('nullTOP', None)

        def broken():
            raise RuntimeError('forced (test)')
        tdn._scanWorkspace = broken
        try:
            vals, logged = self._logged(
                lambda: tdn._getCreationValueOnTheFly('nullTOP'))
            self.assertEqual(vals, {})
            self.assertIn('nullTOP', tdn._creation_probe_failed)
            self.assertTrue(any(
                level == 'WARNING' and 'nullTOP' in m and 'forced' in m
                for level, m in logged), logged)
        finally:
            del tdn._scanWorkspace
            tdn._creation_probe_failed.discard('nullTOP')
            tdn._runtime_creation_cache.pop('nullTOP', None)
            if saved is not None:
                tdn._runtime_creation_cache['nullTOP'] = saved

    def test_a_probe_makes_no_annotation_it_would_have_to_create(self):
        """With no master to copy, the only way left is create(), which
        takes the keyboard: a probe gets None instead."""
        layout = self.embody.op('envoy_layout').module
        box = self.sandbox.create(baseCOMP, 'no_master')
        real = layout.annotate_master
        layout.annotate_master = lambda: None
        try:
            made = layout.new_annotation(box, 'probe1', fallback=False)
        finally:
            layout.annotate_master = real
        self.assertIsNone(made)
        self.assertEqual(box.findChildren(includeUtility=True, depth=1), [])

    # --- issue #209 finding 5: clones with Enable Cloning off ---------------

    def test_clones_with_cloning_off_keep_their_own_contents(self):
        """Two same-type clones hoist `clone` and `enablecloning` into
        type_defaults, which sorts `clone` first: applied while cloning was
        still at its default ON, TD re-synced both from the master and the
        authored contents were gone. The master is TD's own palette lister
        (the field case): TD syncs at once only from a master that already
        exists, so one built inside the test does not reproduce it."""
        if op('/sys/TDTox/lister') is None:
            raise SkipTest('this TD build has no /sys/TDTox/lister')
        src = self.sandbox.create(baseCOMP, 'clone_src')
        for name in ('lister1', 'lister2'):
            c = src.create(listCOMP, name)
            c.par.enablecloning = False
            c.par.clone.expr = "op.TDTox.op('lister')"
            c.par.clone.mode = self.modes.EXPRESSION
            c.create(textDAT, 'authored')
            self.assertEqual(len(c.children), 1, 'test setup: no sync yet')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        hoisted = doc.get('type_defaults', {}).get(
            'listCOMP', {}).get('parameters', {})
        self.assertIn('clone', hoisted, 'test setup: the hoist is the trigger')
        dst = self._roundtrip(src)
        for name in ('lister1', 'lister2'):
            self.assertEqual(
                [c.name for c in dst.op(name).children], ['authored'],
                f'{name} was re-cloned from the palette master')
            self.assertFalse(dst.op(name).par.enablecloning.eval())
        self._assert_same_network(src, dst)

    # --- issue #209 finding 6: errors from before a dependency existed ------

    def _errors(self, root):
        return {root.relativePath(o): o.errors()
                for o in root.findChildren() if o.errors()}

    def test_no_operator_keeps_an_error_from_before_its_dependency_arrived(self):
        """An operator cooks once on creation, before the import wires it or
        fills the DAT its expression imports, and keeps that error until it
        recooks itself: cooking its parent or a downstream operator does not
        clear it. The data round-tripped; the network still read as broken."""
        src = self.sandbox.create(baseCOMP, 'stale_src')
        py = src.create(baseCOMP, 'py')
        py.create(textDAT, 'scene').text = (
            "def pick():\n\treturn op('../grid1')\n\n"
            "def gain():\n\treturn 3\n")
        src.create(gridPOP, 'grid1')
        merge = src.create(mergePOP, 'merge1')
        merge.par.input0pop.expr = "op('py/scene').module.pick()"
        merge.par.input0pop.mode = self.modes.EXPRESSION
        tail = src.create(nullPOP, 'null1')
        tail.inputConnectors[0].connect(merge)
        const = src.create(constantCHOP, 'const1')
        const.par.name0 = 'a'
        const.par.value0.expr = "op('py/scene').module.gain()"
        const.par.value0.mode = self.modes.EXPRESSION
        expr = src.create(expressionCHOP, 'expr1')
        expr.inputConnectors[0].connect(const)
        tail.cook(force=True)
        expr.cook(force=True)
        self.assertEqual(self._errors(src), {}, 'test setup: source is clean')
        dst = self._roundtrip(src)
        self.assertEqual(self._errors(dst), {})
        self._assert_same_network(src, dst)

    # --- issue #209 finding 1: storage values the dumper cannot represent --

    def _storage_roundtrip(self, values):
        src = self.sandbox.create(baseCOMP, 'store_src')
        holder = src.create(textDAT, 'holder')
        for k, v in values.items():
            holder.store(k, v)
        src.create(textDAT, 'bystander').store('kept', 1)
        dst = self._roundtrip(src, 'store_dst')
        self.assertEqual(dst.op('bystander').fetch('kept', None, search=False),
                         1, 'one bad value must not cost another operator')
        return dst.op('holder')

    def test_numpy_scalars_in_storage_do_not_abort_the_export(self):
        """np.float64 IS a float, so it passed the type check and reached the
        YAML dumper as a NumPy object: the whole COMP failed to export (a
        running Pathtracer keeps camera matrices this way)."""
        import numpy as np
        holder = self._storage_roundtrip({
            'matrix': [np.float64(0.5), np.float64(1.25)],
            'f32': np.float32(0.25),
            'i64': np.int64(7),
            'flag': np.bool_(True),
            'name': np.str_('cam'),
            'nested': {'k': (np.float64(2.5), np.int32(3))},
        })
        got = {k: holder.fetch(k, None, search=False)
               for k in ('matrix', 'f32', 'i64', 'flag', 'name', 'nested')}
        self.assertEqual(got, {
            'matrix': [0.5, 1.25], 'f32': 0.25, 'i64': 7, 'flag': True,
            'name': 'cam', 'nested': {'k': (2.5, 3)}})
        for v in (got['matrix'][0], got['f32'], got['i64'], got['flag'],
                  got['name']):
            self.assertIn(type(v), (float, int, bool, str),
                          'storage must come back as plain Python values')

    def test_subclassed_builtins_in_storage_do_not_abort_the_export(self):
        """The same hole for any subclass of a base type: an IntEnum or a
        str subclass passes isinstance and the dumper refuses it."""
        holder = self._storage_roundtrip({
            'colour': Colour.RED, 'label': Label('hero'),
            'by_key': {Label('k'): 1}})
        self.assertEqual(holder.fetch('colour', None, search=False), 3)
        self.assertEqual(holder.fetch('label', None, search=False), 'hero')
        self.assertEqual(holder.fetch('by_key', None, search=False), {'k': 1})

    def test_an_unrepresentable_storage_value_costs_only_its_own_key(self):
        """An ndarray or an object of no known type is skipped; its
        neighbours on the same operator and the rest of the COMP still
        export."""
        import numpy as np
        holder = self._storage_roundtrip({
            'array': np.array([1.0, 2.0]), 'an_obj': object(),
            'when': np.datetime64('2026-01-01T00:00:00.000000001'),
            'one_by_one': np.matrix([[5.0]]),
            'good': 'kept'})
        self.assertEqual(holder.fetch('good', None, search=False), 'kept')
        # .item() would hand back an int for the datetime and a float for the
        # matrix: a different type than was stored, so they are skipped too.
        for key in ('array', 'an_obj', 'when', 'one_by_one'):
            self.assertIsNone(holder.fetch(key, None, search=False), key)

    def test_a_storage_key_the_file_cannot_hold_costs_only_itself(self):
        """Keys reach the dumper too: a str subclass is written as its
        value, and a key that is not a string is skipped, not fatal."""
        src = self.sandbox.create(baseCOMP, 'key_src')
        holder = src.create(textDAT, 'holder')
        holder.storage[Label('sub')] = 1
        holder.storage[7] = 'not a string key'
        holder.store('good', 'kept')
        got = dict(self._roundtrip(src, 'key_dst').op('holder').storage)
        self.assertEqual(got, {'sub': 1, 'good': 'kept'})
        self.assertTrue(all(type(k) is str for k in got))

    # --- the kitchen sink ---------------------------------------------------

    def test_every_custom_style_in_every_mode_survives(self):
        """One parameter of each single-value style, in constant, expression
        and bind mode, compared by the oracle rather than by name."""
        src = self.sandbox.create(baseCOMP, 'sink_src')
        master = src.appendCustomPage('Master')
        master.appendFloat('Mf')
        master.appendStr('Ms')
        master.appendPulse('Mp')
        kid = src.create(baseCOMP, 'child')
        page = kid.appendCustomPage('Styles')
        makers = [
            ('Float', page.appendFloat, 0.25, 'parent().par.Mf'),
            ('Int', page.appendInt, 4, 'parent().par.Mf'),
            ('Toggle', page.appendToggle, True, 'parent().par.Mf'),
            ('Str', page.appendStr, 'hello', 'parent().par.Ms'),
            ('Pulse', page.appendPulse, None, 'parent().par.Mp'),
            ('Momentary', page.appendMomentary, None, 'parent().par.Mp'),
            ('File', page.appendFile, 'a/b.png', 'parent().par.Ms'),
            ('Folder', page.appendFolder, 'a/b', 'parent().par.Ms'),
            ('Python', page.appendPython, '1 + 1', 'parent().par.Ms'),
        ]
        for style, make, constant, ref in makers:
            c = make(style + 'const')[0]
            if constant is not None:
                c.val = constant
            e = make(style + 'expr')[0]
            e.expr = ref
            e.mode = self.modes.EXPRESSION
            if style == 'Python':
                continue  # TD allows a Python parameter expression mode only
            b = make(style + 'bind')[0]
            b.bindExpr = ref
            b.mode = self.modes.BIND
        dst = self._roundtrip(src)
        self._assert_same_network(src, dst)

    # --- issue #209 round 3: Function Store's comparison of 6.3.13 ----------

    def test_a_chop_keeps_its_export_flag_and_what_it_drives(self):
        """Finding A: `export` was in no flag table, so a CHOP came back with
        it off and every parameter it drove came back a constant."""
        src = self.sandbox.create(baseCOMP, 'export_src')
        src.create(geometryCOMP, 'geo1')
        ch = src.create(constantCHOP, 'drive')
        ch.par.exportmethod = 'autoname'
        ch.par.name0 = 'geo1:tx'
        ch.par.value0 = 2
        ch.export = True
        ch.cook(force=True)
        self.assertEqual(src.op('geo1').par.tx.mode, self.modes.EXPORT,
                         'test setup: the CHOP exports')
        dst = self._roundtrip(src)
        dst.op('drive').cook(force=True)
        self.assertTrue(dst.op('drive').export)
        self._assert_same_network(src, dst)

    def test_every_flag_python_can_set_is_one_the_exporter_writes(self):
        """The census: a flag TD adds, or one the table forgot, fails here
        and not in a user's project. textFormat is content: the DAT entry's
        dat_content_format carries it."""
        table = set(self.embody.op('TDXNExt').module.DEFAULT_FLAGS)
        unwritten = {}
        for t in (constantCHOP, noiseTOP, boxSOP, gridPOP, textDAT, tableDAT,
                  constantMAT, baseCOMP, geometryCOMP, containerCOMP):
            o = self.sandbox.create(t, 'census')
            extra = set(self._flags(o)) - table - {'textFormat'}
            if extra:
                unwritten[o.opType] = sorted(extra)
            o.destroy()
        self.assertEqual(unwritten, {})

    def test_the_flags_the_table_lacked_survive_in_both_states(self):
        src = self.sandbox.create(baseCOMP, 'flags_src')
        box = src.create(boxSOP, 'box1')
        box.template = True
        box.compare = True
        src.create(geometryCOMP, 'geo1').pickable = False
        src.create(baseCOMP, 'base1').pickable = True
        src.create(noiseTOP, 'tscript1').python = False
        src.create(tableDAT, 'table1').export = True
        dst = self._roundtrip(src)
        self._assert_same_network(src, dst)

    def test_a_read_only_builtin_keeps_its_value_and_its_lock(self):
        """A parameter its author locked is still authored. The palette
        lister locks rows, cols and lockfirstrow; a locked Parent Shortcut
        is how the palette names its components. All were left out."""
        src = self.sandbox.create(baseCOMP, 'locked_src')
        lst = src.create(listCOMP, 'list1')
        lst.par.lockfirstrow.expr = 'me.par.display'
        lst.par.lockfirstrow.mode = self.modes.EXPRESSION
        lst.par.lockfirstrow.readOnly = True
        lst.par.rows = 7
        lst.par.rows.readOnly = True
        base = src.create(baseCOMP, 'base1')
        base.par.parentshortcut = 'Thing'
        base.par.parentshortcut.readOnly = True
        dst = self._roundtrip(src)
        self.assertEqual(dst.op('base1').par.parentshortcut.eval(), 'Thing')
        self._assert_same_network(src, dst)

    def test_one_operators_lock_hides_nothing_on_its_siblings(self):
        """Which names are written was decided once per type, from the first
        operator of that type: one locked `rows` dropped every list's."""
        src = self.sandbox.create(baseCOMP, 'poison_src')
        src.create(listCOMP, 'a_locked').par.rows.readOnly = True
        src.create(listCOMP, 'b_plain').par.rows = 9
        dst = self._roundtrip(src)
        self.assertEqual(dst.op('b_plain').par.rows.eval(), 9)
        self._assert_same_network(src, dst)

    def test_embodys_own_lock_on_a_tracked_comp_is_not_written(self):
        """Embody locks `externaltox` on every COMP it tracks, TDXN ones
        included; that lock is Embody's bookkeeping, not authored state.
        A copy carries the lock before it has a row: both are covered."""
        tdn = self.tdn
        src = self.sandbox.create(baseCOMP, 'managed_src')
        child = src.create(baseCOMP, 'tracked')
        child.tags.add(tdn.tdxnTags()[0])
        child.par.externaltox.readOnly = True
        src.create(baseCOMP, 'authored').par.externaltox.readOnly = True

        def entries():
            doc = tdn.ExportNetwork(
                root_path=src.path, output_file=None, interactive=False)
            self.assertTrue(doc.get('success'), doc.get('error'))
            return {o['name']: o for o in doc['tdn']['operators']}

        found = entries()
        self.assertNotIn('read_only', found['tracked'])
        self.assertEqual(found['authored'].get('read_only'), ['externaltox'])
        tdn._ownFiles = lambda: {child.path: ('tdn_ref', 'x/tracked.tdxn')}
        try:
            found = entries()
        finally:
            del tdn._ownFiles
        self.assertEqual(found['tracked'].get('tdn_ref'), 'x/tracked.tdxn')
        self.assertNotIn('read_only', found['tracked'])

    def test_a_reinit_extensions_expression_survives(self):
        """The one built-in pulse still skipped outright."""
        src = self.sandbox.create(baseCOMP, 'reinit_src')
        c = src.create(baseCOMP, 'c1')
        c.par.reinitextensions.expr = "bool(me.fetch('go', 0))"
        c.par.reinitextensions.mode = self.modes.EXPRESSION
        dst = self._roundtrip(src)
        self._assert_same_network(src, dst)

    def test_a_custom_page_with_no_parameters_keeps_its_place(self):
        """An empty page is a placeholder its author made; pages keep
        their order around it."""
        src = self.sandbox.create(baseCOMP, 'pages_src')
        c = src.create(baseCOMP, 'c1')
        c.appendCustomPage('First')
        c.appendCustomPage('Filled').appendFloat('Amount')
        c.appendCustomPage('Last')
        src.appendCustomPage('Onroot')
        dst = self._roundtrip(src)
        self.assertEqual([p.name for p in dst.op('c1').customPages],
                         ['First', 'Filled', 'Last'])
        self.assertEqual([p.name for p in dst.customPages], ['Onroot'])
        self._assert_same_network(src, dst)

    def test_a_value_a_hair_from_the_default_is_still_written(self):
        """A Bloom TOP's threshold default is the float32 nearest 0.01; an
        author's 0.01 is a different number in the file's 10 decimals."""
        src = self.sandbox.create(baseCOMP, 'hair_src')
        bloom = src.create(bloomTOP, 'bloom1')
        self.assertNotEqual(bloom.par.bloomthreshold.val, 0.01,
                            'test setup: the default is a float32')
        bloom.par.bloomthreshold = 0.01
        dst = self._roundtrip(src)
        self.assertEqual(dst.op('bloom1').par.bloomthreshold.val, 0.01)
        self._assert_same_network(src, dst)

    def test_an_export_of_what_it_just_built_changes_nothing(self):
        """Export, import, export is a fixed point: the comparison that
        decides what to write and the file's precision agree."""
        src = self.sandbox.create(baseCOMP, 'fixed_src')
        src.create(bloomTOP, 'untouched')
        src.create(bloomTOP, 'set1').par.bloomthreshold = 0.01
        dst = self._roundtrip(src)

        def ops(root):
            return self.tdn.ExportNetwork(
                root_path=root.path, output_file=None,
                interactive=False)['tdn']['operators']
        self.assertEqual(ops(src), ops(dst))
        self.assertNotIn('parameters', ops(src)[
            [o['name'] for o in ops(src)].index('untouched')])

    def test_a_sequence_block_at_zero_after_a_file_load_stays_zero(self):
        """A block added to a GLSL TOP's vectors is created at 1 1 1 1, but
        once loaded from a file its par.default reads the first block's
        0.5 0 0 0: a zero was 'the default', left out, and rebuilt as 1."""
        import os
        import tempfile
        holder = self.sandbox.create(baseCOMP, 'seq_holder')
        g = holder.create(glslTOP, 'glsl1')
        g.seq.vec.numBlocks = 2
        g.par.vec1name = 'uB'
        for comp in 'xyzw':
            g.par['vec1value' + comp] = 0.5 if comp == 'x' else 0
        path = os.path.join(tempfile.gettempdir(), 'embody_seq_default.tox')
        holder.save(path)
        try:
            src = self.sandbox.loadTox(path)
        finally:
            os.remove(path)
        self.assertEqual(src.op('glsl1').par.vec1valuey.default, 0,
                         'test setup: a loaded block reads block 0 defaults')
        dst = self._roundtrip(src)
        self.assertEqual(
            [dst.op('glsl1').par['vec1value' + c].val for c in 'xyzw'],
            [0.5, 0, 0, 0])
        self._assert_same_network(src, dst)

    def test_a_block_par_another_sequence_adds_is_always_written(self):
        """A Line POP's colour attribute, an 'attr' block, adds colour pars
        to its 'pt' blocks. No fresh operator has them to compare with, and
        par.default is not what a rebuild leaves: the palette histogram's
        line, loaded white with a white default, was left out and came back
        black (2025.33550, 2026-12-19)."""
        src = self.sandbox.create(baseCOMP, 'attr_src')
        src.create(linePOP, 'line1').par.attr0name = 'color'
        exported = self.embody.ext.TDXN.ExportNetwork(
            root_path=src.path, output_file=None,
            interactive=False)['tdn']['operators'][0]
        self.assertEqual(sorted(exported['sequences']['pt'][0]),
                         ['colora', 'colorb', 'colorg', 'colorr'])
        self._assert_same_network(src, self._roundtrip(src))

    def test_a_companion_keeps_the_viewer_flag_its_author_set(self):
        """TD makes a GLSL TOP's docked DATs with their viewer on, a text
        DAT with it off: judged as a text DAT, 'off' was never written."""
        src = self.sandbox.create(baseCOMP, 'viewer_src')
        g = src.create(glslTOP, 'glsl1')
        pixel = g.par.pixeldat.eval()
        self.assertTrue(pixel.viewer, 'test setup: created with it on')
        pixel.viewer = False
        dst = self._roundtrip(src)
        self.assertFalse(dst.op(pixel.name).viewer)
        self._assert_same_network(src, dst)

    def test_a_parameter_the_operator_lacks_is_reported_not_dropped(self):
        """Finding C: a C++ TOP's parameters exist only once its plugin has
        loaded. Applied before that, they vanished without a word."""
        src = self.sandbox.create(baseCOMP, 'plugin_src')
        src.create(cplusplusTOP, 'dlss')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        entry = doc['operators'][0]
        entry['custom_pars'] = {'Custom': [
            {'name': 'Quality', 'style': 'Float', 'value': '=absTime.frame'},
            {'name': 'Preset', 'style': 'Str', 'value': 'high'}]}
        entry.setdefault('parameters', {})['nosuchbuiltin'] = 3
        dst = self.sandbox.create(baseCOMP, 'plugin_dst')
        r, logged = self._logged(lambda: self.tdn.ImportNetwork(
            target_path=dst.path, tdn=doc, clear_first=True))
        self.assertTrue(r.get('success'), r.get('error'))
        warned = [m for level, m in logged if level == 'WARNING'
                  and dst.op('dlss').path in m]
        self.assertEqual(len(warned), 1, logged)
        for name in ('Quality', 'Preset', 'nosuchbuiltin'):
            self.assertIn(name, warned[0])
        self.assertEqual(r.get('unapplied_parameters'),
                         {dst.op('dlss').path: [
                             'nosuchbuiltin', 'Quality', 'Preset']})

    def test_an_import_with_nothing_missing_reports_nothing(self):
        src = self.sandbox.create(baseCOMP, 'quiet_src')
        c = src.create(baseCOMP, 'c1')
        c.appendCustomPage('Custom').appendFloat('Amount')
        src.create(constantCHOP, 'const1').par.value0 = 2
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'quiet_dst')
        r, logged = self._logged(lambda: self.tdn.ImportNetwork(
            target_path=dst.path, tdn=doc, clear_first=True))
        self.assertNotIn('unapplied_parameters', r)
        self.assertEqual([m for level, m in logged if level == 'WARNING'], [])

    def _extension_host(self, name):
        """A COMP whose extension needs a storage key to initialise."""
        src = self.sandbox.create(baseCOMP, name)
        host = src.create(baseCOMP, 'host')
        host.store('rows', 3)
        host.create(textDAT, 'HostExt').text = (
            'class HostExt:\n'
            '\tdef __init__(self, ownerComp):\n'
            '\t\tself.ownerComp = ownerComp\n'
            "\t\tself.Rows = ownerComp.fetch('rows', search=False)\n")
        host.par.ext0object = "op('./HostExt').module.HostExt(me)"
        host.par.ext0promote = True
        host.par.reinitextensions.pulse()
        self.assertEqual(host.Rows, 3, 'test setup: the source initialises')
        return src

    def _import_touching_the_extension_early(self, doc, dst):
        """Import doc while something reads host's extension before its
        storage is back, as a bind or an expression inside it does."""
        cls = type(self.tdn)
        real = cls._restoreStorage

        def early(tdn, parent, op_defs):
            host = parent.op('host')
            if host is not None:
                host.extensions
            return real(tdn, parent, op_defs)
        cls._restoreStorage = early
        try:
            return self.tdn.ImportNetwork(
                target_path=dst.path, tdn=doc, clear_first=True)
        finally:
            cls._restoreStorage = real

    def test_an_extension_that_failed_half_built_is_initialised_again(self):
        """Finding B: an extension read while the import was still building
        its COMP fails, and TD never tries it again. The palette lister
        inside Function Store's sequencers stayed dead until Re-Init."""
        src = self._extension_host('ext_src')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'ext_dst')
        r = self._import_touching_the_extension_early(doc, dst)
        self.assertTrue(r.get('success'), r.get('error'))
        host = dst.op('host')
        self.assertEqual([type(e).__name__ for e in host.extensions],
                         ['HostExt'])
        self.assertEqual(host.Rows, 3)
        self.assertEqual(host.scriptErrors(), '',
                         'the failed first attempt is not left on the COMP')
        self.assertNotIn('extensions_failed', r)

    def test_an_extension_that_still_fails_is_named_in_the_result(self):
        src = self._extension_host('ext_bad_src')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_storage=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'ext_bad_dst')
        r = self._import_touching_the_extension_early(doc, dst)
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(r.get('extensions_failed'), [dst.op('host').path])

    def test_a_pasted_network_with_cooking_off_initialises_nothing(self):
        """An untrusted paste arrives with cooking off: its extensions are
        code, and the import does not run them."""
        src = self._extension_host('ext_off_src')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'ext_off_dst')
        dst.allowCooking = False
        ran = []
        cls = type(self.tdn)
        real = cls.reinitFailedExtensions
        cls.reinitFailedExtensions = lambda *a, **k: ran.append(a) or []
        try:
            r = self.tdn.ImportNetwork(
                target_path=dst.path, tdn=doc, clear_first=True)
        finally:
            cls.reinitFailedExtensions = real
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(ran, [])

    def _stored_host(self, name):
        """A COMP whose extension keeps two items the standard TD way."""
        src = self.sandbox.create(baseCOMP, name)
        host = src.create(baseCOMP, 'host')
        host.create(textDAT, 'KeepExt').text = (
            'from TDStoreTools import StorageManager\n'
            'class KeepExt:\n'
            '\tdef __init__(self, ownerComp):\n'
            '\t\tself.ownerComp = ownerComp\n'
            '\t\tself.stored = StorageManager(self, ownerComp, [\n'
            "\t\t\t{'name': 'Count', 'default': 0},\n"
            "\t\t\t{'name': 'Names', 'default': [], 'dependable': True}])\n")
        host.par.ext0object = "op('./KeepExt').module.KeepExt(me)"
        host.par.ext0promote = True
        host.par.reinitextensions.pulse()
        host.Count = 7
        host.Names.append('a')
        return src

    def _assert_kept(self, host):
        self.assertEqual(host.Count, 7)
        self.assertEqual(list(host.Names), ['a'])
        kept = host.storage['KeepExtStored']
        self.assertEqual(type(kept).__name__, 'DependDict')
        host.Count = 8
        self.assertEqual(kept['Count'], 8,
                         'the extension writes to the dict in storage')

    def test_what_a_storage_manager_keeps_survives(self):
        """A StorageManager keeps an extension's items in a TDStoreTools
        DependDict in the COMP's storage. No file could carry one, so every
        stored item came back at its default."""
        src = self._stored_host('keep_src')
        self._assert_kept(self._roundtrip(src).op('host'))

    def test_a_storage_manager_already_running_gets_its_values(self):
        """The extension holds the dict it found at init: one read before
        storage is back must be refilled, not replaced behind its back."""
        src = self._stored_host('keep_early_src')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'keep_early_dst')
        r = self._import_touching_the_extension_early(doc, dst)
        self.assertTrue(r.get('success'), r.get('error'))
        self._assert_kept(dst.op('host'))

    def test_a_value_no_file_can_carry_is_left_out_and_named(self):
        """An object of no type a file knows cannot be written. It was
        dropped at DEBUG; so was the junk key an older build leaves for
        the above."""
        c = self.sandbox.create(baseCOMP, 'unwritable')
        c.store('ref', object())
        c.store('$depend', {'left': 'by an older build'})
        c.store('plain', 1)
        seen = ('ref', 'object')
        self.tdn._storage_skip_warned.discard(seen)
        self.assertEqual(self.tdn._exportStorage(c), {'plain': 1})
        self.assertIn(seen, self.tdn._storage_skip_warned)

    def test_a_palette_clone_keeps_a_custom_value_its_master_lacks(self):
        """A black-boxed palette clone is refilled from its master. A custom
        value equal to its own default was left out, and the master's value
        (the lister ships Allow Undo on) took its place."""
        master = op('/sys/TDTox/lister')
        if master is None:
            raise SkipTest('this TD build has no /sys/TDTox/lister')
        src = self.sandbox.create(baseCOMP, 'palette_src')
        lst = src.copy(master, name='lister')
        self.assertTrue(lst.par.enablecloning.eval(), 'test setup')
        self.assertTrue(master.par.Allowundo.eval(), 'test setup')
        lst.par.Allowundo = False
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        entry = [o for o in doc['operators'] if o['name'] == 'lister'][0]
        if not entry.get('palette_clone'):
            raise SkipTest('palette handling is not blackbox here')
        dst = self._roundtrip(src)
        self.assertFalse(dst.op('lister').par.Allowundo.eval())

    def test_a_palette_clone_fills_under_its_own_shortcut(self):
        """The pop dialog's contents read parent.Dialog. The shell was
        refilled before it was named, so the import handed back a COMP whose
        readers were all in error until their next cook."""
        master = op('/sys/TDTox/popDialog')
        if master is None:
            raise SkipTest('this TD build has no /sys/TDTox/popDialog')
        src = self.sandbox.create(baseCOMP, 'shortcut_src')
        src.copy(master, name='popDialog')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        entry = [o for o in doc['operators'] if o['name'] == 'popDialog'][0]
        if not entry.get('palette_clone'):
            raise SkipTest('palette handling is not blackbox here')
        dst = self._roundtrip(src)
        self.assertEqual(dst.op('popDialog').par.parentshortcut.eval(),
                         'Dialog')
        self.assertEqual(dst.errors(recurse=True), '')

    def test_a_sized_table_keeps_the_expressions_that_size_it(self):
        """A Set Size table answers a write to its cells by dropping the
        expressions on Rows and Cols to constants: writing its contents
        back left the palette pop menu's grid fixed at the size it had."""
        src = self.sandbox.create(baseCOMP, 'sized_src')
        table = src.create(tableDAT, 'grid')
        table.par.fill = 'setsize'
        table[0, 0] = 'kept'
        table.par.rows.expr = '2 + 1'
        table.par.cols.expr = '1 + 1'
        dst = self._roundtrip(src)
        back = dst.op('grid')
        self.assertEqual(
            [(p.mode.name, p.expr) for p in (back.par.rows, back.par.cols)],
            [('EXPRESSION', '2 + 1'), ('EXPRESSION', '1 + 1')])
        self.assertEqual((back.numRows, back.numCols), (3, 2))
        self.assertEqual(back[0, 0].val, 'kept')

    def _tagged_copy_src(self, name, tag):
        """A COMP holding a child that carries an externalization tag and has
        no row: what a copy of a tracked COMP is until the next Update."""
        src = self.sandbox.create(baseCOMP, name)
        child = src.create(baseCOMP, 'copied')
        child.create(noiseTOP, 'inner').par.period = 3.25
        child.tags.add(tag)
        return src, child

    def test_a_tagged_copy_with_no_row_keeps_its_contents(self):
        """Written as a boundary with no file to point at, the copy was in
        no file at all and rebuilt empty (issue #209)."""
        for tag in (self.embody.par.Tdxntag.val, self.embody.par.Toxtag.val):
            src, _ = self._tagged_copy_src(f'copy_{tag}_src', tag)
            dst = self._roundtrip(src, f'copy_{tag}_dst')
            inner = dst.op('copied/inner')
            self.assertIsNotNone(inner, f'{tag}: the copy came back empty')
            self.assertEqual(inner.par.period.eval(), 3.25)
            self.assertIn(tag, dst.op('copied').tags)

    def test_a_tracked_child_is_still_a_reference(self):
        """With a row, the child's contents are its own file's alone."""
        tdn = self.tdn
        src, child = self._tagged_copy_src(
            'ref_src', self.embody.par.Tdxntag.val)
        tdn._ownFiles = lambda: {
            child.path: ('tdn_ref', 'somewhere/copied.tdxn')}
        try:
            doc = tdn.ExportNetwork(
                root_path=src.path, output_file=None, interactive=False)['tdn']
            paths = tdn._collectAllPaths(src)
        finally:
            del tdn._ownFiles
        entry = [o for o in doc['operators'] if o['name'] == 'copied'][0]
        self.assertEqual(entry.get('tdn_ref'), 'somewhere/copied.tdxn')
        self.assertNotIn('children', entry)
        self.assertEqual(paths, [child.path])

    def _async_copied_entry(self, src, started=None):
        """The `copied` entry of an async export of src; `started` runs
        between the path walk and the first batch."""
        import os
        import tempfile
        import time
        tdn = self.tdn
        fd, out = tempfile.mkstemp(suffix='.tdxn')
        os.close(fd)
        os.unlink(out)
        try:
            refused = tdn.ExportNetworkAsync(
                root_path=src.path, output_file=out, show_progress=False)
            self.assertIsNone(refused, refused)
            state = tdn._export_state
            if started:
                started()
            for _ in range(1000):
                if state['done']:
                    break
                tdn._onExportRefresh()
            self.assertIsNone(state['error'], state['error'])
            deadline = time.monotonic() + 5
            while not os.path.isfile(out) and time.monotonic() < deadline:
                time.sleep(0.05)
            with open(out, encoding='utf-8') as f:
                doc = self.embody.op('TDXNExt').module.tdxn_load(f.read())
        finally:
            if os.path.isfile(out):
                os.unlink(out)
        return [o for o in doc['operators'] if o['name'] == 'copied'][0]

    def test_an_async_export_keeps_a_tagged_copy_with_no_row(self):
        src, _ = self._tagged_copy_src(
            'async_copy_src', self.embody.par.Tdxntag.val)
        entry = self._async_copied_entry(src)
        self.assertEqual(
            [c['name'] for c in entry.get('children', [])], ['inner'])

    def test_an_async_export_holds_one_reading_of_the_table(self):
        """Its batches run frames after its path walk. A row that arrives
        or leaves in between must not split the two: a reference with the
        children still listed, or contents with none collected."""
        tdn = self.tdn
        tag = self.embody.par.Tdxntag.val

        def row(child):
            tdn._ownFiles = lambda: {
                child.path: ('tdn_ref', 'somewhere/copied.tdxn')}

        def no_row():
            tdn.__dict__.pop('_ownFiles', None)

        try:
            src, child = self._tagged_copy_src('async_gains_row', tag)
            entry = self._async_copied_entry(src, lambda: row(child))
            self.assertNotIn('tdn_ref', entry)
            self.assertEqual(
                [c['name'] for c in entry.get('children', [])], ['inner'])

            src, child = self._tagged_copy_src('async_loses_row', tag)
            row(child)
            entry = self._async_copied_entry(src, no_row)
            self.assertEqual(entry.get('tdn_ref'), 'somewhere/copied.tdxn')
            self.assertNotIn('children', entry)
        finally:
            no_row()

    def test_an_edit_inside_a_tagged_copy_with_no_row_dirties_its_parent(self):
        """The dirty check stops where the exporter stops: at a row, not at
        a tag. Stopping at the tag, an edit inside the copy never reached
        the file that holds it."""
        ext = self.embody.ext.Embody
        src, child = self._tagged_copy_src(
            'fp_copy_src', self.embody.par.Tdxntag.val)
        tags = ext._extBoundaryTags()

        def fingerprint():
            return ext._computeTDXNFingerprint(src, set(), None, tags)

        before = fingerprint()
        child.op('inner').par.period = 9
        self.assertNotEqual(fingerprint(), before)
        tags.tracked = tags.tracked | {child.path}
        before = fingerprint()
        child.op('inner').par.period = 5
        self.assertEqual(fingerprint(), before,
                         'a child with a row is its own file')

    def test_the_content_scans_look_inside_a_tagged_copy_with_no_row(self):
        """What the file holds, the save-time scans must see."""
        tdn = self.tdn
        src, child = self._tagged_copy_src(
            'scan_copy_src', self.embody.par.Tdxntag.val)
        inner = child.op('inner')
        self.assertFalse(tdn._isInsideNestedExternalization(inner, src))
        tdn._ownFiles = lambda: {
            child.path: ('tdn_ref', 'somewhere/copied.tdxn')}
        try:
            self.assertTrue(tdn._isInsideNestedExternalization(inner, src))
        finally:
            del tdn._ownFiles

    def test_an_empty_sized_table_keeps_its_size(self):
        """Emptying a Set Size table for its content zeroes Rows and Cols;
        with no rows to append, nothing brought the columns back."""
        src = self.sandbox.create(baseCOMP, 'sized_empty_src')
        t = src.create(tableDAT, 'sized')
        t.par.fill = 'setsize'
        t.par.rows = 0
        t.par.cols = 3
        u = self._roundtrip(src, 'sized_empty_dst').op('sized')
        self.assertEqual(
            (u.par.rows.eval(), u.par.cols.eval(), u.numRows, u.numCols),
            (0, 3, 0, 3))

    def test_a_copy_keeps_the_dats_that_sync_the_originals_files(self):
        """Function Store's flow (issue #209): the copy of a tracked COMP,
        rebuilt from an in-memory export, came back without the DATs that
        sync the original's files. They return linked, and the files are
        not written."""
        import hashlib
        tdn = self.tdn
        embody_ext = self.embody.ext.Embody
        rel_dir = embody_ext._buildTDXNRelPath(self.sandbox).with_suffix('')
        folder = embody_ext.buildAbsolutePath(rel_dir)
        folder.mkdir(parents=True, exist_ok=True)
        py = folder / 'IsoExt.py'
        py.write_bytes(b'class IsoExt: pass')
        rel = (rel_dir / 'IsoExt.py').as_posix()
        before = hashlib.sha1(py.read_bytes()).hexdigest()
        src = dst = None
        try:
            src, child = self._tagged_copy_src(
                'flow_src', self.embody.par.Tdxntag.val)
            dat = child.create(textDAT, 'IsoExt')
            dat.par.file = rel
            dat.par.syncfile = True
            dat.tags.add('py')
            doc = tdn.ExportNetwork(
                root_path=src.path, output_file=None, interactive=False)
            self.assertTrue(doc.get('success'), doc.get('error'))
            dst = self.sandbox.create(baseCOMP, 'flow_dst')
            r = tdn.ImportNetwork(
                target_path=dst.path, tdn=doc['tdn'], clear_first=True,
                restore_file_links=True, restore_tdxn_shells=True)
            self.assertTrue(r.get('success'), r.get('error'))
            back = dst.op('copied/IsoExt')
            self.assertIsNotNone(back, 'the file-linked DAT is gone')
            self.assertEqual(
                (back.par.file.eval(), back.par.syncfile.eval()), (rel, True))
            self.assertEqual(back.text, 'class IsoExt: pass')
            self.assertEqual(
                hashlib.sha1(py.read_bytes()).hexdigest(), before)
        finally:
            # the synced DATs go first: nothing may write the file back
            for comp in (src, dst):
                if comp is not None and comp.valid:
                    comp.destroy()
            if py.is_file():
                py.unlink()
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()

    # --- issue #209 round 4: a CHOP's exports bind only as its flag turns on

    def _exporter(self, parent, name, target, value):
        """A Constant CHOP exporting `value` to `target` ('path:parameter')."""
        ch = parent.create(constantCHOP, name)
        ch.par.exportmethod = 'autoname'
        ch.par.name0 = target
        ch.par.value0 = value
        ch.export = True
        return ch

    def _driven(self, par):
        return (par.mode, par.eval())

    def test_a_chop_that_exports_through_a_table_drives_again(self):
        """The flag was set before the table had its rows, so it came back
        on with nothing driven, and TD never looks again (Function Store's
        three feedback components)."""
        src = self.sandbox.create(baseCOMP, 'tbl_export_src')
        src.create(transformTOP, 'xf')
        src.create(tableDAT, 'map').text = (
            'name\tindex\tpath\tparameter\nchan1\t0\txf\trotate\n')
        ch = src.create(constantCHOP, 'drive')
        ch.par.name0 = 'chan1'
        ch.par.value0 = 30
        ch.par.exportmethod = 'datindex'
        ch.par.exporttable = 'map'
        ch.export = True
        self.assertEqual(self._driven(src.op('xf').par.rotate),
                         (self.modes.EXPORT, 30), 'test setup')
        dst = self._roundtrip(src, 'tbl_export_dst')
        self.assertEqual(self._driven(dst.op('xf').par.rotate),
                         (self.modes.EXPORT, 30))
        self._assert_same_network(src, dst)

    def test_an_export_from_outside_drives_a_rebuilt_comp_again(self):
        """Rebuilding a COMP destroys the operator a CHOP beside it drives;
        the CHOP is told to bind again."""
        host = self.sandbox.create(baseCOMP, 'outside_live')
        scene = host.create(baseCOMP, 'scene')
        scene.create(transformTOP, 'xf')
        self._exporter(host, 'drive', 'scene/xf:rotate', 12)
        self.assertEqual(self._driven(scene.op('xf').par.rotate),
                         (self.modes.EXPORT, 12), 'test setup')
        doc = self.tdn.ExportNetwork(
            root_path=scene.path, output_file=None, interactive=False)['tdn']
        r = self.tdn.ImportNetwork(
            target_path=scene.path, tdn=doc, clear_first=True)
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(self._driven(scene.op('xf').par.rotate),
                         (self.modes.EXPORT, 12))

    def test_an_export_from_outside_survives_the_strip_at_save(self):
        """The save strips first and rebuilds later; the open rebuilds a COMP
        the .toe holds empty. The CHOP's path waits on the COMP, as an
        outside wire does."""
        host = self.sandbox.create(baseCOMP, 'outside_strip')
        scene = host.create(baseCOMP, 'scene')
        scene.create(transformTOP, 'xf')
        ch = self._exporter(host, 'drive', 'scene/xf:rotate', 12)
        doc = self.tdn.ExportNetwork(
            root_path=scene.path, output_file=None, interactive=False)['tdn']
        self.embody.ext.Embody.stripCompChildren(scene)
        self.assertEqual(
            scene.fetch('_tdn_external_exports', [], search=False), [ch.path])
        r = self.tdn.ImportNetwork(
            target_path=scene.path, tdn=doc, clear_first=True,
            restore_file_links=True, restore_tdxn_shells=False)
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(self._driven(scene.op('xf').par.rotate),
                         (self.modes.EXPORT, 12))
        self.assertEqual(
            scene.fetch('_tdn_external_exports', [], search=False), [])

    def test_the_strip_takes_the_exporting_chops_read_once(self):
        """The save reads them once for all the COMPs it strips, not the
        whole project for each; one an earlier strip destroyed is passed
        over."""
        host = self.sandbox.create(baseCOMP, 'outside_once')
        scene = host.create(baseCOMP, 'scene')
        scene.create(transformTOP, 'xf')
        ch = self._exporter(host, 'drive', 'scene/xf:rotate', 12)
        gone = self._exporter(host, 'gone', 'scene/xf:sx', 2)
        exporting = self.tdn.exportingCHOPs()
        self.assertLessEqual(
            {ch.path, gone.path}, {c.path for c in exporting}, 'test setup')
        gone.destroy()
        self.embody.ext.Embody.stripCompChildren(scene, exporting)
        self.assertEqual(
            scene.fetch('_tdn_external_exports', [], search=False), [ch.path])

    def test_an_export_into_a_comp_built_later_is_bound_at_the_end(self):
        """COMP by COMP (the open, the save's restore): the CHOP is built
        while the COMP it drives is still empty. The import names it and
        the caller binds it once every COMP is back."""
        host = self.sandbox.create(baseCOMP, 'later_host')
        a = host.create(baseCOMP, 'a')
        b = host.create(baseCOMP, 'b')
        b.create(transformTOP, 'xf')
        ch = self._exporter(a, 'drive', 'b/xf:rotate', 7)
        ch.par.autoexportroot.expr = 'parent(2)'
        ch.export = False
        ch.export = True
        self.assertEqual(self._driven(b.op('xf').par.rotate),
                         (self.modes.EXPORT, 7), 'test setup')
        docs = {c: self.tdn.ExportNetwork(
            root_path=c.path, output_file=None, interactive=False)['tdn']
            for c in (a, b)}
        path = ch.path
        for c in (a, b):
            for child in list(c.children):
                child.destroy()
        exporters = []
        for c in (a, b):
            r = self.tdn.ImportNetwork(
                target_path=c.path, tdn=docs[c], clear_first=True,
                restore_tdxn_shells=False)
            self.assertTrue(r.get('success'), r.get('error'))
            exporters.extend(r.get('exporters', ()))
        self.assertEqual(exporters, [path])
        self.tdn.rearmExports(exporters)
        self.assertEqual(self._driven(b.op('xf').par.rotate),
                         (self.modes.EXPORT, 7))

    # --- issue #209 round 4: a promoted member named OPType -----------------

    def _shadowing_comp(self, parent, name):
        """A Base COMP whose promoted extension sets self.OPType, as T3D
        did before 1.14.1: comp.OPType then reads the member, not the
        type."""
        c = parent.create(baseCOMP, name)
        c.create(textDAT, 'ShadowExt').text = (
            "class ShadowExt:\n"
            "\tdef __init__(self, ownerComp):\n"
            "\t\tself.OPType = 'noiseT3D'\n")
        c.par.ext0object = "op('./ShadowExt').module.ShadowExt(me)"
        c.par.ext0promote = True
        c.initializeExtensions()
        self.assertEqual((c.OPType, c.opType), ('noiseT3D', 'baseCOMP'),
                         'test setup: the member shadows OPType')
        return c

    def test_a_promoted_member_named_optype_does_not_name_the_type(self):
        """Written as type noiseT3D, the COMP and the 177 operators inside
        it could not be created again."""
        src = self.sandbox.create(baseCOMP, 'shadow_src')
        self._shadowing_comp(src, 'noise4').create(noiseTOP, 'inner')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        self.assertEqual(
            [o['type'] for o in doc['operators'] if o['name'] == 'noise4'],
            ['baseCOMP'])
        dst = self._roundtrip(src, 'shadow_dst')
        self.assertIsNotNone(dst.op('noise4/inner'), 'the COMP is gone')
        self._assert_same_network(src, dst)
        # the MCP read tools named the invented type too
        self.assertEqual(self.embody.ext.Envoy._get_op(
            src.op('noise4').path).get('type'), 'baseCOMP')

    def test_a_shadowed_optype_does_not_name_the_root_of_an_export(self):
        src = self._shadowing_comp(self.sandbox, 'shadow_root')
        src.create(noiseTOP, 'inner')
        doc, logged = self._logged(lambda: self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn'])
        self.assertEqual(doc['type'], 'baseCOMP')
        r, relogged = self._logged(lambda: self.tdn.ImportNetwork(
            target_path=src.path, tdn=doc, clear_first=True))
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(
            [m for level, m in logged + relogged
             if level in ('WARNING', 'ERROR')], [])

    # --- issue #209 round 4: a COMP's own stale error -----------------------

    def _comp_with_a_stale_error(self, name):
        """A COMP whose parameter was read while the module it imports did
        not compile. The module is fine now; the error is the COMP's and
        stays until the COMP itself cooks (measured 2025.33230)."""
        host = self.sandbox.create(baseCOMP, name)
        py = host.create(baseCOMP, 'py')
        helper = py.create(textDAT, 'helper')
        helper.text = 'K = 4\n'
        scene = py.create(textDAT, 'scene')
        scene.text = 'import helper\nN = helper.LATER + 1\n'
        par = host.appendCustomPage('Render').appendInt('Samples')[0]
        par.expr = "me.op('py/scene').module.N"
        par.mode = self.modes.EXPRESSION
        host.cook(force=True)
        self.assertIn('Module compilation error', host.errors(), 'test setup')
        helper.text = 'K = 4\nLATER = 1\n'
        self.assertEqual(scene.module.N, 2, 'test setup: it compiles now')
        self.assertTrue(host.errors(), 'test setup: the error is stale')
        return host

    def test_a_comp_keeps_no_error_from_before_its_module_compiled(self):
        """Function Store's Pathtracer after a rebuild: 'Module compilation
        error' on Samples, with the module importing fine."""
        host = self._comp_with_a_stale_error('stale_comp')
        inner = host.create(noiseTOP, 'inner')
        cooks = inner.totalCooks
        left = self.tdn.recookStaleErrors([host.path])
        self.assertEqual((left, host.errors()), ([], ''))
        self.assertEqual(inner.totalCooks, cooks, 'its network was cooked')

    def test_a_rebuilt_comp_keeps_no_error_from_while_it_was_empty(self):
        """A tracked COMP is empty through a save and until frame 60 at
        open: a parameter of its own read then fails, and the error stayed
        on the COMP once its network was back."""
        host = self.sandbox.create(baseCOMP, 'stale_dest')
        host.create(baseCOMP, 'py').create(textDAT, 'scene').text = 'N = 2\n'
        par = host.appendCustomPage('Render').appendInt('Samples')[0]
        par.expr = "me.op('py/scene').module.N"
        par.mode = self.modes.EXPRESSION
        doc = self.tdn.ExportNetwork(
            root_path=host.path, output_file=None, interactive=False,
            include_dat_content=True)['tdn']
        self.embody.ext.Embody.stripCompChildren(host)
        host.cook(force=True)
        self.assertTrue(host.errors(), 'test setup: it errors while empty')
        r = self.tdn.ImportNetwork(
            target_path=host.path, tdn=doc, clear_first=True)
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual((host.errors(), par.eval()), ('', 2))

    # --- issue #209 round 4: an External .tox path Embody does not manage ---

    def test_an_external_tox_path_embody_does_not_manage_survives(self):
        """A COMP's own link to a .tox (Function Store's callbackManager,
        Enable External .tox off) came back an empty string. Setting the
        path loads nothing, with the toggle on or off."""
        src = self.sandbox.create(baseCOMP, 'exttox_src')
        for name, enabled in (('off', False), ('on', True)):
            c = src.create(baseCOMP, name)
            c.create(textDAT, 'kept')
            c.par.enableexternaltox = enabled
            c.par.externaltox = 'Release/none_such.tox'
        dst = self._roundtrip(src, 'exttox_dst')
        for name in ('off', 'on'):
            c = dst.op(name)
            self.assertEqual(c.par.externaltox.eval(), 'Release/none_such.tox')
            self.assertEqual([k.name for k in c.children], ['kept'])
        self._assert_same_network(src, dst)

    def test_the_external_tox_path_of_a_tracked_comp_is_embodys(self):
        """Tagged, the link is Embody's own: the table row is its record,
        and a copy must not claim the original's file."""
        src = self.sandbox.create(baseCOMP, 'exttox_tracked')
        c = src.create(baseCOMP, 'tracked')
        c.par.externaltox = 'somewhere/tracked.tox'
        c.tags.add(self.embody.par.Toxtag.val)
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        entry = [o for o in doc['operators'] if o['name'] == 'tracked'][0]
        self.assertNotIn('externaltox', entry.get('parameters', {}))

    def test_a_file_does_not_set_the_external_tox_path_of_a_tracked_comp(self):
        """A file made from a COMP Embody did not track, read into one it
        does: the link there is Embody's."""
        src = self.sandbox.create(baseCOMP, 'exttox_file_src')
        src.par.externaltox = 'other/place.tox'
        src.create(nullTOP, 'kept')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        self.assertEqual(doc.get('parameters', {}).get('externaltox'),
                         'other/place.tox', 'test setup')
        dst = self.sandbox.create(baseCOMP, 'exttox_file_dst')
        dst.par.externaltox = 'embody/tracked.tox'
        dst.tags.add(self.embody.par.Toxtag.val)
        r = self.tdn.ImportNetwork(
            target_path=dst.path, tdn=doc, clear_first=True)
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(dst.par.externaltox.eval(), 'embody/tracked.tox')

    # --- issue #209 round 4: a Script operator's custom page ----------------

    _SETUP_ADDS_NOTHING = (
        "def onSetupParameters(scriptOp):\n\treturn\n\n"
        "def onCook(scriptOp):\n\tscriptOp.clear()\n"
        "\tscriptOp.appendChan('chan1')[0] = 3\n")

    @staticmethod
    def _pages(o):
        return {page.name: [p.name for p in page.pars]
                for page in o.customPages}

    def test_a_script_operator_keeps_the_value_of_a_custom_parameter(self):
        """Its callbacks build the page on the first cook, after the file's
        value had nowhere to go: 0.7 came back 0."""
        src = self.sandbox.create(baseCOMP, 'script_src')
        s = src.create(scriptCHOP, 'valued')
        s.cook(force=True)
        s.par.Valuea = 0.7
        dst = self._roundtrip(src, 'script_dst')
        d = dst.op('valued')
        d.cook(force=True)
        self.assertEqual(self._pages(d), self._pages(s))
        self.assertAlmostEqual(d.par.Valuea.eval(), 0.7)
        self._assert_same_network(src, dst)

    def test_a_script_chop_that_exports_gets_no_page_from_the_template(self):
        """Function Store's five Script CHOPs came back with Valuea and
        Valueb: turning the export flag on cooked each one while its
        callbacks DAT still held TD's template."""
        src = self.sandbox.create(baseCOMP, 'script_exp_src')
        s = src.create(scriptCHOP, 'table')
        s.par.callbacks.eval().text = self._SETUP_ADDS_NOTHING
        s.export = True
        s.cook(force=True)
        self.assertEqual(self._pages(s), {}, 'test setup')
        dst = self._roundtrip(src, 'script_exp_dst')
        d = dst.op('table')
        d.cook(force=True)
        self.assertEqual((self._pages(d), d.export), ({}, True))

    def test_a_script_operator_keeps_what_its_own_setup_built(self):
        """Every Script family, with a setup that builds its own page: the
        file's page and value stand, and no setup runs over them."""
        setup = ("def onSetupParameters(scriptOp):\n"
                 "\tscriptOp.appendCustomPage('Tune').appendFloat('Gain')\n\n"
                 "def onCook(scriptOp):\n\treturn\n")
        src = self.sandbox.create(baseCOMP, 'script_own_src')
        names = []
        for kind in (scriptCHOP, scriptSOP, scriptDAT, scriptTOP, scriptPOP):
            s = src.create(kind)
            s.par.callbacks.eval().text = setup
            s.par.setuppars.pulse()
            s.par.Gain = 0.7
            names.append(s.name)
        src.op(names[0]).export = True
        dst = self._roundtrip(src, 'script_own_dst')
        for name in names:
            d = dst.op(name)
            d.cook(force=True)
            self.assertEqual(
                (name, self._pages(d), round(d.par.Gain.eval(), 3)),
                (name, {'Tune': ['Gain']}, 0.7))

    def test_a_script_chop_with_filed_callbacks_gets_no_template_page(self):
        """At open and after a save a tracked callbacks DAT has its text
        back from its file in Phase 8, later than Phase 6; the flag waits
        for that too."""
        embody_ext = self.embody.ext.Embody
        rel_dir = embody_ext._buildTDXNRelPath(self.sandbox).with_suffix('')
        folder = embody_ext.buildAbsolutePath(rel_dir)
        folder.mkdir(parents=True, exist_ok=True)
        py = folder / 'table_callbacks.py'
        py.write_bytes(self._SETUP_ADDS_NOTHING.encode())
        rel = (rel_dir / 'table_callbacks.py').as_posix()
        table = embody_ext.Externalizations
        host = self.sandbox.create(baseCOMP, 'script_filed')
        s = host.create(scriptCHOP, 'table')
        cb = s.par.callbacks.eval()
        cb_path = cb.path
        try:
            cb.par.file = rel
            cb.par.syncfile = True
            cb.tags.add('py')
            table.appendRow([cb_path, 'text', 'py', rel, '', '', '', ''])
            s.export = True
            doc = self.tdn.ExportNetwork(
                root_path=host.path, output_file=None,
                interactive=False)['tdn']
            entry = [o for o in doc['operators'] if o['name'] == cb.name][0]
            # the link from the table alone, as Phase 8 restores it
            for name in ('file', 'syncfile'):
                entry.get('parameters', {}).pop(name, None)
            self.assertNotIn('dat_content', entry, 'test setup')
            r = self.tdn.ImportNetwork(
                target_path=host.path, tdn=doc, clear_first=True,
                restore_file_links=True)
            self.assertTrue(r.get('success'), r.get('error'))
            d = host.op('table')
            self.assertEqual(d.par.callbacks.eval().text,
                             self._SETUP_ADDS_NOTHING,
                             'test setup: its file was read')
            d.cook(force=True)
            self.assertEqual((self._pages(d), d.export), ({}, True))
        finally:
            for i in range(table.numRows - 1, 0, -1):
                if table[i, 'path'].val == cb_path:
                    table.deleteRow(i)
            # the synced DAT goes first: nothing may write the file back
            if host.valid:
                host.destroy()
            if py.is_file():
                py.unlink()
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()

    def test_a_script_chop_reading_a_failed_extension_keeps_no_error(self):
        """Its flag turning on cooks it on its own callbacks: after the
        extensions the import left failed are initialised again, or that
        first error stays on the callbacks DAT."""
        src = self._extension_host('ext_script_src')
        s = src.op('host').create(scriptCHOP, 'table')
        s.par.callbacks.eval().text = (
            "def onSetupParameters(scriptOp):\n\treturn\n\n"
            "def onCook(scriptOp):\n\tscriptOp.clear()\n"
            "\tscriptOp.appendChan('chan1')[0] = parent().Rows\n")
        s.export = True
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_dat_content=True)['tdn']
        dst = self.sandbox.create(baseCOMP, 'ext_script_dst')
        r = self._import_touching_the_extension_early(doc, dst)
        self.assertTrue(r.get('success'), r.get('error'))
        d = dst.op('host/table')
        cb = d.par.callbacks.eval()
        self.assertEqual(
            (d.errors(), cb.errors(), cb.scriptErrors()), ('', '', ''))
        self.assertEqual(d['chan1'].eval(), 3)

    # --- issue #209 round 5: a page nobody can author -----------------------

    def test_a_pop_that_came_from_a_file_writes_no_custom_page(self):
        """TD calls a Line POP's Points page custom once the operator came
        from a .toe or .tox, and built in on one just created: the entry
        changed with how the operator was made, and an outside comparison
        read the page as lost. The points themselves are a sequence."""
        import os
        import tempfile
        made = self.sandbox.create(baseCOMP, 'pop_file_src')
        line = made.create(linePOP, 'line')
        line.cook(force=True)
        line.par.pt1posx = 2.5
        fd, path = tempfile.mkstemp(suffix='.tox')
        os.close(fd)
        try:
            made.save(path)
            src = self.sandbox.loadTox(path)
        finally:
            os.unlink(path)
        loaded = src.op('line')
        self.assertEqual([p.name for p in loaded.customPages], ['Points'],
                         'test setup: TD calls the page custom')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        entry = [o for o in doc['operators'] if o['name'] == 'line'][0]
        self.assertNotIn('custom_pars', entry)
        self.assertNotIn('points', doc.get('par_templates', {}))
        dst = self._roundtrip(src, 'pop_file_dst')
        self.assertAlmostEqual(dst.op('line').par.pt1posx.eval(), 2.5)
        self._assert_same_network(src, dst)

    # --- issue #209 round 4: an operator the import could not create --------

    def test_an_operator_that_cannot_be_created_is_named_in_the_result(self):
        """The import said success with one line in the log (a file written
        with an invented type before 6.3.15 has nothing else to go by)."""
        dst = self.sandbox.create(baseCOMP, 'uncreated_dst')
        r, logged = self._logged(lambda: self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=True, tdn=[
                {'name': 'kept', 'type': 'nullTOP'},
                {'name': 'noise4', 'type': 'noiseT3D'}]))
        self.assertEqual(
            [(e['path'], e['type']) for e in r.get('not_created', ())],
            [(dst.path + '/noise4', 'noiseT3D')])
        self.assertEqual([c.name for c in dst.children], ['kept'])

    # --- issue #209 round 5: what TD's own palette lost in a round trip ------

    def test_an_empty_custom_parameter_label_stays_empty(self):
        """append*(label='') labels the parameter with its name."""
        src = self.sandbox.create(baseCOMP, 'nolabel_src')
        k = src.create(baseCOMP, 'k')
        pg = k.appendCustomPage('P')
        pg.appendFloat('Rate')[0].label = ''
        for p in pg.appendXYZ('Pos'):
            p.label = ''
        dst = self._roundtrip(src, 'nolabel_dst')
        self.assertEqual(dst.op('k').par.Rate.label, '')
        self.assertEqual(
            [dst.op('k').par['Pos' + c].label for c in 'xyz'], [''] * 3)
        self._assert_same_network(src, dst)

    def test_a_float_in_storage_keeps_its_value_and_its_type(self):
        """Storage floats were rounded to ten places, and a whole one came
        back an int: a matrix a hair off identity turned into ints."""
        import numpy as np
        src = self.sandbox.create(baseCOMP, 'floats_src')
        k = src.create(baseCOMP, 'k')
        stored = {'f': 0.1817554545454546, 'one': 1.0, 'neg': -0.0,
                  'near': [[1.0000000000000002, 0.0], [-9.61481343191782e-17, 2.0]],
                  'mixed': (2.0, 3), 'whole': 7}
        for key, value in stored.items():
            k.store(key, value)
        k.store('np', np.float64(3.6773229163760863))
        dst = self._roundtrip(src, 'floats_dst')
        got = dst.op('k')
        for key, value in stored.items():
            self.assertEqual(repr(got.fetch(key)), repr(value), key)
        self.assertEqual(repr(got.fetch('np')), '3.6773229163760863')
        self._assert_same_network(src, dst)

    def test_a_dependency_and_a_matrix_in_storage_round_trip(self):
        """Neither had a form in the file: one line in the log, then gone."""
        src = self.sandbox.create(baseCOMP, 'dep_src')
        k = src.create(baseCOMP, 'k')
        k.store('Fit', tdu.Dependency([[0.0, 0.5], [1.0, 2.0]]))
        m = tdu.Matrix()
        m.translate(1, 2.5, 3)
        k.store('Cam', m)
        k.store('nested', {'m': tdu.Matrix()})
        dst = self._roundtrip(src, 'dep_dst')
        got = dst.op('k')
        fit = got.fetch('Fit')
        self.assertEqual(type(fit).__name__, 'Dependency')
        self.assertEqual(fit.peekVal, [[0.0, 0.5], [1.0, 2.0]])
        cam = got.fetch('Cam')
        self.assertEqual(type(cam).__name__, 'Matrix')
        self.assertEqual(list(cam.vals), list(m.vals))
        self.assertEqual(type(got.fetch('nested')['m']).__name__, 'Matrix')

    def test_td_vectors_and_colors_in_storage_round_trip(self):
        """A camera's pivot is a tdu.Vector: not in the file, then zero after
        a rebuild (cameraViewport, palette sweep 2026-12-06)."""
        src = self.sandbox.create(baseCOMP, 'vec_src')
        k = src.create(baseCOMP, 'k')
        stored = {'Pivot': tdu.Vector(-0.7733719, 0.4960715, -0.9089224),
                  'Pos': tdu.Position(1, 2.5, -3),
                  'Tint': tdu.Color(0.1, 0.2, 0.3, 0.5),
                  'Turn': tdu.Quaternion(0.1, 0.2, 0.3, 0.9)}
        for key, value in stored.items():
            k.store(key, value)
        k.store('nested', {'v': [tdu.Vector(1, 0, 0)]})
        dst = self._roundtrip(src, 'vec_dst')
        got = dst.op('k')

        def parts(v):
            names = ('x', 'y', 'z', 'w') if hasattr(v, 'w') else (
                ('r', 'g', 'b', 'a') if hasattr(v, 'r') else ('x', 'y', 'z'))
            return [getattr(v, n) for n in names]
        for key, value in stored.items():
            back = got.fetch(key)
            self.assertEqual(type(back).__name__, type(value).__name__, key)
            self.assertEqual(parts(back), parts(value), key)
        inner = got.fetch('nested')['v'][0]
        self.assertEqual(type(inner).__name__, 'Vector')
        self.assertEqual(parts(inner), [1.0, 0.0, 0.0])
        self._assert_same_network(src, dst)

    def test_an_operator_in_storage_round_trips_as_the_rebuilt_one(self):
        """stoner keeps its project COMP in a StorageManager item and
        bitwigSong a timer in a script's storage: neither was in the file,
        so both were gone after a rebuild (palette sweep 2026-12-06)."""
        import TDStoreTools
        src = self.sandbox.create(baseCOMP, 'opstore_src')
        k = src.create(baseCOMP, 'k')
        t = src.create(timerCHOP, 'timer1')
        inner = k.create(nullCHOP, 'inner')
        k.store('timer_op', t)
        k.store('nested', {'ops': [t, k, inner]})
        k.store('managed', TDStoreTools.DependDict({'comp': t}))
        dst = self._roundtrip(src, 'opstore_dst')
        got = dst.op('k')
        self.assertEqual(got.fetch('timer_op'), dst.op('timer1'))
        self.assertEqual(got.fetch('nested')['ops'],
                         [dst.op('timer1'), got, got.op('inner')])
        self.assertEqual(got.fetch('managed')['comp'], dst.op('timer1'))
        self._assert_same_network(src, dst)

    def test_an_annotation_keeps_an_empty_title_and_its_storage(self):
        """An empty title was not written and came back as TD's 'Annotate';
        an annotation's storage (whether it moves what it encloses) was not
        written at all."""
        src = self.sandbox.create(baseCOMP, 'ann_src')
        note = self.embody.op('envoy_layout').module.new_annotation(
            src, 'note')
        note.par.Titletext = ''
        note.par.Bodytext = ''
        note.storage['AnnotateExtStored']['EncloseOPs'] = False
        dst = self._roundtrip(src, 'ann_dst')
        got = [c for c in dst.findChildren(depth=1, includeUtility=True)
               if c.name == 'note'][0]
        self.assertEqual(got.par.Titletext.eval(), '')
        self.assertEqual(got.par.Bodytext.eval(), '')
        self.assertIs(got.storage['AnnotateExtStored']['EncloseOPs'], False)

    def test_an_annotation_keeps_its_locked_parameters(self):
        """vstHost's annotations lock Layer Zone; a rebuilt one had it
        unlocked (palette sweep 2026-12-06)."""
        src = self.sandbox.create(baseCOMP, 'ann_lock_src')
        note = self.embody.op('envoy_layout').module.new_annotation(
            src, 'note')
        self.assertFalse(note.par.layerzone.readOnly,
                         'test setup: a new annotation has it unlocked')
        note.par.layerzone.readOnly = True
        dst = self._roundtrip(src, 'ann_lock_dst')
        got = [c for c in dst.findChildren(depth=1, includeUtility=True)
               if c.name == 'note'][0]
        self.assertTrue(got.par.layerzone.readOnly)
        self.assertEqual(
            [p.name for p in got.pars() if p.readOnly and not p.isCustom],
            [p.name for p in note.pars() if p.readOnly and not p.isCustom])

    def test_a_companion_set_back_to_a_default_td_does_not_create_it_with(self):
        """TD makes a GLSL TOP's pixel DAT with its extension at 'frag'. Set
        to the parameter's default it is left out of the file, and the
        rebuilt DAT kept the value TD made it with."""
        src = self.sandbox.create(baseCOMP, 'dockdef_src')
        g = src.create(glslTOP, 'glsl1')
        px = src.op('glsl1_pixel')
        self.assertNotEqual(px.par.extension.val, px.par.extension.default,
                            'test setup: TD creates it off its default')
        px.par.extension = px.par.extension.default
        dst = self._roundtrip(src, 'dockdef_dst')
        self.assertEqual(dst.op('glsl1_pixel').par.extension.val,
                         px.par.extension.default)
        self._assert_same_network(src, dst)

    def test_a_hand_written_companion_entry_keeps_what_td_made(self):
        """An entry written by hand, into an exported file too, leaves the
        rest of the companion as TD made it: the info DAT still reads its
        host, and a host entry that writes none of the parameters naming
        its companions keeps them all."""
        entries = [
            {'name': 'glsl1', 'type': 'glslTOP'},
            {'name': 'glsl1_pixel', 'type': 'textDAT', 'dock': 'glsl1',
             'dat_content': 'out vec4 c;\nvoid main(){c = vec4(1.0);}\n',
             'dat_content_format': 'text'},
            {'name': 'glsl1_info', 'type': 'infoDAT', 'dock': 'glsl1'}]
        for doc in (entries, {
                'format': 'tdxn', 'version': '2.2', 'type': 'baseCOMP',
                'generator': 'Embody/6.3.15', 'operators': entries}):
            dst = self.sandbox.create(baseCOMP, 'dockhand_dst')
            r = self.tdn.ImportNetwork(
                target_path=dst.path, clear_first=True, tdn=doc)
            self.assertTrue(r.get('success'), r.get('error'))
            px = dst.op('glsl1_pixel')
            self.assertNotEqual(px.par.extension.val, px.par.extension.default)
            self.assertEqual(dst.op('glsl1_info').par.op.eval(),
                             dst.op('glsl1'))
            self.assertIsNotNone(dst.op('glsl1_compute'))
            dst.destroy()

    def test_a_bind_with_no_expression_stays_a_bind(self):
        """bindExpr reads None there, and '~' + None dropped the value."""
        src = self.sandbox.create(baseCOMP, 'bind_src')
        k = src.create(baseCOMP, 'k')
        p = k.appendCustomPage('P').appendFloat('Lvl')[0]
        p.mode = self.modes.BIND
        self.assertFalse(p.bindExpr, 'test setup: a bind with no expression')
        k.par.parentshortcut.mode = self.modes.BIND
        dst = self._roundtrip(src, 'bind_dst')
        self.assertEqual(dst.op('k').par.Lvl.mode, self.modes.BIND)
        self.assertEqual(dst.op('k').par.parentshortcut.mode, self.modes.BIND)
        self._assert_same_network(src, dst)

    def test_a_companion_replaced_by_another_type_comes_back_as_that_type(self):
        """A Ramp TOP's keys as a Script DAT (TD's own audioAnalysis): the
        rebuild reused the Table DAT TD spawned under that name."""
        src = self.sandbox.create(baseCOMP, 'retyped_src')
        ramp = src.create(rampTOP, 'ramp')
        keys = src.op('ramp_keys')
        keys.dock = None
        keys.destroy()
        script = src.create(scriptDAT, 'ramp_keys')
        script.dock = ramp
        ramp.par.dat = 'ramp_keys'
        # its template's pages, as a saved one has: the export's read of
        # its text is its first cook, after its pages were written
        script.cook(force=True)
        dst = self._roundtrip(src, 'retyped_dst')
        self.assertEqual(dst.op('ramp_keys').opType, 'scriptDAT')
        self.assertEqual(dst.op('ramp_keys').dock, dst.op('ramp'))
        self._assert_same_network(src, dst)

    def test_a_removed_info_dat_no_parameter_names_stays_removed(self):
        """A Sync Out CHOP's only companion is an info DAT, and no parameter
        of its names it: nothing in the entry could say it was gone. Built
        with cooking off: the operator opens a socket."""
        src = self.sandbox.create(baseCOMP, 'info_src')
        src.allowCooking = False
        src.create(syncoutCHOP, 'syncout1')
        info = src.op('syncout1_info')
        info.dock = None
        info.destroy()
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'info_dst')
        dst.allowCooking = False
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        self.assertEqual([c.name for c in dst.children], ['syncout1'])

    def _late_wire_import(self, name):
        """feed -> out, imported from a file that holds feed without the Out
        TOP that gives it its output: like an Engine COMP before its engine
        loads. Returns dst and the [(pending, tries)] the import scheduled."""
        src = self.sandbox.create(baseCOMP, name + '_src')
        feed = src.create(baseCOMP, 'feed')
        feed.create(outTOP, 'out1')
        out = src.create(nullTOP, 'out')
        out.nodeX = 400
        out.inputConnectors[0].connect(feed.outputConnectors[0])
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        [d for d in doc['operators'] if d['name'] == 'feed'][0].pop(
            'children', None)
        scheduled = []
        self.tdn._scheduleLateWires = (
            lambda pending, tries: scheduled.append((pending, tries)))
        try:
            dst = self.sandbox.create(baseCOMP, name + '_dst')
            self.tdn.ImportNetwork(
                target_path=dst.path, tdn=doc, clear_first=True)
        finally:
            del self.tdn._scheduleLateWires
        return dst, scheduled

    def test_a_wire_from_an_operator_with_no_output_yet_is_made_once_it_has_one(self):
        """An Engine COMP has no outputs until its engine loads (~10 s): the
        import wired once, found none, and TD's sickEngine lost its out1
        wire for good (palette sweep 2026-12-06)."""
        dst, scheduled = self._late_wire_import('late')
        self.assertEqual(dst.op('out').inputs, [])
        self.assertEqual(len(scheduled), 1)
        pending, tries = scheduled[0]
        self.assertGreater(tries, 0)
        dst.op('feed').create(outTOP, 'out1')
        self.tdn._retryLateWires(pending, tries)
        self.assertEqual(
            [c.owner.name for c in
             dst.op('out').inputConnectors[0].connections], ['feed'])

    def test_a_late_wire_leaves_an_input_wired_meanwhile_and_gives_up(self):
        """A retry never wires over what the user wired in the meantime, and
        the last one stops trying."""
        dst, scheduled = self._late_wire_import('late2')
        pending, tries = scheduled[0]
        mine = dst.create(nullTOP, 'mine')
        dst.op('out').inputConnectors[0].connect(mine)
        dst.op('feed').create(outTOP, 'out1')
        self.tdn._retryLateWires(pending, tries)
        self.assertEqual([o.name for o in dst.op('out').inputs], ['mine'])
        dst.op('out').inputConnectors[0].disconnect()
        dst.op('feed').op('out1').destroy()
        again = []
        self.tdn._scheduleLateWires = (
            lambda p, t: again.append((p, t)))
        try:
            self.tdn._retryLateWires(pending, 0)
        finally:
            del self.tdn._scheduleLateWires
        self.assertEqual(again, [])
        self.assertEqual(dst.op('out').inputs, [])

    def test_a_field_takes_its_text_without_running_its_callbacks(self):
        """A legacy Field COMP takes its text from its Text TOP on that
        TOP's first cook, which a .tox load skips. The rebuild's first cook
        ran the Panel Execute DAT watching it as if the text were typed:
        TD's kantanMapper rewrote a pivot (palette sweep 2026-12-06)."""
        src = self.sandbox.create(baseCOMP, 'fld_src')
        fld = src.create(fieldCOMP, 'fld')
        fld.op('string').clear()
        fld.op('string').appendRow(['-288'])
        fld.panel.field = '-288'
        fld.op('text').par.text = '-29'  # stale, as TD's own fields hold
        src.create(tableDAT, 'calls').clear()
        pe = src.create(panelexecuteDAT, 'pe')
        pe.par.panels = 'fld'
        pe.par.panelvalue = 'field'
        pe.par.valuechange = True
        pe.text = ("def onValueChange(panelValue, prev):\n"
                   "\top('calls').appendRow([panelValue.val])\n")
        # the source's own first cook, long past in a saved project
        fld.op('text').cook(force=True)
        src.op('calls').clear()
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_dat_content=True)['tdn']
        self.assertEqual(src.op('calls').numRows, 0, 'test setup')
        dst = self.sandbox.create(baseCOMP, 'fld_dst')
        dst.allowCooking = False
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        self.assertEqual(dst.op('fld').panel.field.val, '-288')
        dst.op('fld/text').cook(force=True)
        self.assertEqual(dst.op('fld').panel.field.val, '-288')
        self.assertEqual(dst.op('calls').numRows, 0, dst.op('calls').text)

    def test_an_export_cooks_nothing_without_a_sequence(self):
        """Enumerating o.seq cooks o: the export of a network that had never
        cooked ran its legacy fields' callbacks."""
        src = self.sandbox.create(baseCOMP, 'nocook_src')
        src.allowCooking = False
        tx = src.create(textTOP, 'tx')
        # a field's Text TOP: its first cook syncs the field (the callbacks);
        # reading the field and its table cooks only those two
        fld = src.create(fieldCOMP, 'fld')
        self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)
        self.assertEqual([tx.totalCooks, fld.op('text').totalCooks], [0, 0])

    def test_a_field_with_no_table_keeps_its_text(self):
        """A Field COMP with no string table holds its text only in its
        panel, which a .tox keeps: TD's contextPath widget came back with ''
        where it held 'fred' (palette sweep 2026-12-06)."""
        src = self.sandbox.create(baseCOMP, 'fldnt_src')
        fld = src.create(fieldCOMP, 'fld')
        for c in list(fld.children):
            c.destroy()
        fld.panel.field = 'fred'
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_dat_content=True)['tdn']
        self.assertEqual(doc['operators'][0].get('panel'), {'field': 'fred'})
        dst = self.sandbox.create(baseCOMP, 'fldnt_dst')
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        self.assertEqual(dst.op('fld').panel.field.val, 'fred')

    def test_a_float_field_keeps_its_text_disabled_and_quiet(self):
        """A float field's first cook rewrites '0.00' as '0.0', and TD refuses
        to set a disabled field: TD's tuikslider came back '0.0' (palette
        sweep 2026-12-06). Restoring the text runs no callback."""
        src = self.sandbox.create(baseCOMP, 'fldf_src')
        fld = src.create(fieldCOMP, 'fld')
        fld.par.fieldtype = 'float'
        fld.op('text').par.dat = ''
        fld.op('text').par.text = '0.00'
        fld.op('string').clear()
        fld.op('string').appendRow(['0.46'])
        fld.op('text').cook(force=True)
        fld.panel.field = '0.00'
        fld.par.enable.expr = "me.par.fieldtype == 'string'"
        src.create(tableDAT, 'calls').clear()
        pe = src.create(panelexecuteDAT, 'pe')
        pe.par.panels = 'fld'
        pe.par.panelvalue = 'field'
        pe.par.valuechange = True
        pe.text = ("def onValueChange(panelValue, prev):\n"
                   "\top('calls').appendRow([panelValue.val])\n")
        src.op('calls').clear()
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_dat_content=True)['tdn']
        dst = self.sandbox.create(baseCOMP, 'fldf_dst')  # cooking
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        out = dst.op('fld')
        out.cook(force=True)  # not its Text TOP: forced, it rewrites both
        self.assertEqual(out.panel.field.val, '0.00')
        self.assertEqual(out.op('string').text.strip(), '0.46')
        self.assertEqual(dst.op('calls').numRows, 0, dst.op('calls').text)
        # once it has cooked disabled, TD refuses a plain set
        with self.assertRaises(Exception):
            out.panel.field = '1.00'
        self.tdn._setFieldText(out, '1.00')
        self.assertEqual(out.panel.field.val, '1.00')
        self.assertEqual(out.par.enable.mode, self.modes.EXPRESSION)
        self.assertEqual(out.par.enable.expr, "me.par.fieldtype == 'string'")

    def test_a_field_that_matches_its_table_writes_no_text(self):
        """The table already carries a stock field's text: nothing more is
        written for it."""
        src = self.sandbox.create(baseCOMP, 'fldm_src')
        fld = src.create(fieldCOMP, 'fld')
        fld.op('string').clear()
        fld.op('string').appendRow(['abc'])
        fld.op('text').cook(force=True)
        self.assertEqual(fld.panel.field.val, 'abc', 'test setup')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_dat_content=True)['tdn']
        self.assertNotIn('panel', doc['operators'][0])

    def test_a_locked_viewer_leaves_the_panel_it_views_its_size(self):
        """A locked OP Viewer TOP was locked after it was pointed at its
        panel, so TD rendered the panel to capture it, and a Size from
        Window panel took the viewer's size: TD's kantanMapper came back
        320x180 instead of 1280x720 (palette sweep 2026-12-06)."""
        src = self.sandbox.create(baseCOMP, 'vw_src')
        src.allowCooking = False  # a viewer that has never rendered
        pnl = src.create(containerCOMP, 'pnl')
        pnl.par.w, pnl.par.h = 1280, 720
        pnl.par.sizefromwindow = True
        icon = src.create(opviewerTOP, 'icon')
        icon.lock = True
        icon.par.opviewer = 'pnl'
        icon.par.outputresolution = 'quarter'
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'vw_dst')
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        dst.op('icon').cook(force=True)
        self.assertTrue(dst.op('icon').lock)
        self.assertEqual(dst.op('icon').par.opviewer.eval(), dst.op('pnl'))
        self.assertEqual((dst.op('pnl').par.w.eval(),
                          dst.op('pnl').par.h.eval()), (1280, 720))

    def test_a_custom_sequence_keeps_the_names_of_its_tuplets(self):
        """A block's XYZ, WH or sized Int was written under its first
        component's name, and came back as Cameratxx, Points11 (TD's own
        quadReproject)."""
        src = self.sandbox.create(baseCOMP, 'seqtup_src')
        k = src.create(baseCOMP, 'k')
        pg = k.appendCustomPage('Screens')
        pg.appendSequence('Screens')
        pg.appendSOP('Sop')
        pg.appendInt('Points', size=4)
        pg.appendXYZ('Camerat')
        pg.appendWH('Resolution')
        pg.appendRGB('Tint')
        seq = [s for s in k.seq if s.name == 'Screens'][0]
        seq.blockSize = 5
        seq.numBlocks = 2
        k.par.Screens1resolutionh = 7
        k.par.Screens1cameratz = 1.5
        k.par.Screens0points3 = 4
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        self.assertEqual(
            [d['name'] for d in doc['operators'][0]['custom_pars']['Screens']],
            ['Screens', 'Sop', 'Points', 'Camerat', 'Resolution', 'Tint'])
        dst = self._roundtrip(src, 'seqtup_dst')
        self.assertEqual([p.name for p in dst.op('k').customPars],
                         [p.name for p in k.customPars])
        self.assertEqual(dst.op('k').par.Screens1resolutionh.eval(), 7)
        self._assert_same_network(src, dst)

    def test_a_file_with_a_sequence_tuplet_under_its_first_component(self):
        """What 6.3.14 and earlier wrote for one still builds the tuplet."""
        dst = self.sandbox.create(baseCOMP, 'seqold_dst')
        r = self.tdn.ImportNetwork(target_path=dst.path, clear_first=True, tdn={
            'format': 'tdxn', 'version': '2.2', 'generator': 'Embody/6.3.14',
            'type': 'baseCOMP', 'operators': [],
            'custom_pars': {'Screens': [
                {'name': 'Screens', 'style': 'Sequence'},
                {'name': 'Points1', 'style': 'Int', 'label': 'Points',
                 'size': 4, 'sequence': 'Screens'},
                {'name': 'Cameratx', 'style': 'XYZW', 'label': 'Camerat',
                 'size': 3, 'sequence': 'Screens'},
                {'name': 'Resolutionw', 'style': 'WH', 'label': 'Resolution',
                 'sequence': 'Screens'}]}})
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(
            [p.name for p in dst.customPars if not p.isSequence],
            ['Screens0points1', 'Screens0points2', 'Screens0points3',
             'Screens0points4', 'Screens0cameratx', 'Screens0cameraty',
             'Screens0cameratz', 'Screens0resolutionw', 'Screens0resolutionh'])

    def test_a_sequence_tuplet_is_read_as_its_writer_named_it(self):
        """A group whose own name ends in its first suffix letter (Box,
        Color) is told from an old first-component name only by the file's
        generator: 6.3.15 on writes the group's name."""
        want = ['Items0boxx', 'Items0boxy', 'Items0boxz',
                'Items0colorr', 'Items0colorg', 'Items0colorb']
        for generator, box, color in (
                ('Embody/6.3.15', 'Box', 'Color'),
                ('Embody/6.3.14', 'Boxx', 'Colorr'),
                (None, 'Box', 'Color')):
            dst = self.sandbox.create(baseCOMP, 'seqgen_dst')
            doc = {'format': 'tdxn', 'version': '2.2', 'type': 'baseCOMP',
                   'operators': [], 'custom_pars': {'Items': [
                       {'name': 'Items', 'style': 'Sequence'},
                       {'name': box, 'style': 'XYZW', 'size': 3,
                        'sequence': 'Items'},
                       {'name': color, 'style': 'RGBA', 'size': 3,
                        'sequence': 'Items'}]}}
            if generator:
                doc['generator'] = generator
            r = self.tdn.ImportNetwork(
                target_path=dst.path, clear_first=True, tdn=doc)
            self.assertTrue(r.get('success'), r.get('error'))
            self.assertEqual(
                [p.name for p in dst.customPars if not p.isSequence], want,
                generator)
            dst.destroy()

    def test_a_node_colour_a_hundredth_off_its_default_round_trips(self):
        """Colours within 0.01 of the type's were called the default: a
        Button COMP at 0.56 came back 0.55 (131 times in TD's palette)."""
        src = self.sandbox.create(baseCOMP, 'colour_src')
        b = src.create(buttonCOMP, 'b')
        b.color = (0.56, 0.56, 0.56)
        n = src.create(nullCHOP, 'n')
        n.color = (n.color[0] + 0.004, n.color[1], n.color[2])
        note = self.embody.op('envoy_layout').module.new_annotation(
            src, 'note')
        note.color = (note.color[0] + 0.004, note.color[1], note.color[2])
        dst = self._roundtrip(src, 'colour_dst')
        self._assert_same_network(src, dst)

    def test_a_menu_default_survives_the_python_flag_turned_off(self):
        """Turning an operator's Python flag off after its parameters exist
        flips a Menu's default mode to EXPRESSION (measured 2025.33230): the
        flag has to be set before they are made, on the target and inside."""
        src = self.sandbox.create(baseCOMP, 'tscript_src')
        src.python = False
        for comp in (src, src.create(baseCOMP, 'k')):
            comp.python = False
            m = comp.appendCustomPage('P').appendMenu('Pick')[0]
            m.menuNames = ['all', 'some']
            m.default = 'some'
        dst = self._roundtrip(src, 'tscript_dst')
        for comp in (dst, dst.op('k')):
            self.assertFalse(comp.python)
            self.assertEqual(comp.par.Pick.defaultMode, self.modes.CONSTANT)
        self._assert_same_network(src, dst)

    def test_a_menu_filled_from_a_child_keeps_its_value_with_cooking_off(self):
        """The target's own parameters are made before its children. A COMP
        that is not cooking never asks its menu source again, so the menu
        stayed empty and the value could not be set."""
        src = self.sandbox.create(baseCOMP, 'menusrc_src')
        src.create(noiseCHOP, 'noise1')
        m = src.appendCustomPage('P').appendMenu('Kind')[0]
        m.menuSource = "op('./noise1').par.type"
        m.default = 'sparse'
        m.val = 'random'
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'menusrc_dst')
        dst.allowCooking = False
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        self.assertEqual(dst.par.Kind.val, 'random')
        self.assertIn('random', dst.par.Kind.menuNames)

    def test_a_menu_filled_from_a_table_keeps_its_value_with_cooking_off(self):
        """A child's menu too: its source table gets its rows after the
        parameters get their values (a Preset menu, field 2026-12-06)."""
        src = self.sandbox.create(baseCOMP, 'menutab_src')
        k = src.create(baseCOMP, 'k')
        table = k.create(tableDAT, 'presets')
        table.clear()
        for row in ('name', 'seeded', 'blended'):
            table.appendRow([row])
        m = k.appendCustomPage('P').appendMenu('Preset')[0]
        m.menuSource = "tdu.TableMenu(op('./presets'))"
        m.val = 'blended'
        self.assertEqual(m.val, 'blended', 'test setup: the menu lists it')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        dst = self.sandbox.create(baseCOMP, 'menutab_dst')
        dst.allowCooking = False
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        self.assertEqual(dst.op('k').par.Preset.val, 'blended')

    def test_a_parameter_td_will_not_create_is_named_in_the_result(self):
        """A name from before TD's naming rule (PaneIndex, in TD's own
        palette) cannot be made again: one line in the log, and the import
        said success."""
        dst = self.sandbox.create(baseCOMP, 'badname_dst')
        r, logged = self._logged(lambda: self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=True, tdn=[
                {'name': 'k', 'type': 'baseCOMP', 'custom_pars': {'P': [
                    {'name': 'PaneIndex', 'style': 'Int'},
                    {'name': 'Fine', 'style': 'Int'}]}}]))
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(r.get('unapplied_parameters'),
                         {dst.path + '/k': ['PaneIndex']})
        self.assertIsNotNone(dst.op('k').par.Fine)

    # --- TD's own palette, sweep 4 (issue #209) ---------------------------

    def test_a_script_dat_read_while_it_is_built_gets_no_template_page(self):
        """Reading a Script operator's data cooks it, cooking off or not,
        and a table sized by its rows read it before its callbacks had
        their text: Valuea and Valueb from TD's template (TD's own splitter
        and metaQuest)."""
        src = self.sandbox.create(baseCOMP, 'script_read_src')
        s = src.create(scriptDAT, 'script1')
        s.par.callbacks.eval().text = self._SETUP_ADDS_NOTHING
        sized = src.create(tableDAT, 'a_sized')
        sized.par.fill = 'setsize'
        sized.par.cols = 1
        sized.par.rows.expr = "op('script1').numRows + 1"
        self.assertEqual(self._pages(s), {}, 'test setup')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False,
            include_dat_content=True)['tdn']
        dst = self.sandbox.create(baseCOMP, 'script_read_dst')
        dst.allowCooking = False
        self.tdn.ImportNetwork(target_path=dst.path, tdn=doc, clear_first=True)
        self.assertEqual(self._pages(dst.op('script1')), {})

    def test_a_sequence_tuplet_left_at_its_default_keeps_it(self):
        """A value at its default is not written, and block 0 of a rebuilt
        sequence stood at 0 whatever the default (TD's own quadReproject:
        Points 0 1 3 2 came back 0 0 0 0)."""
        src = self.sandbox.create(baseCOMP, 'seqdef_src')
        k = src.create(baseCOMP, 'k')
        pg = k.appendCustomPage('Screens')
        pg.appendSequence('Screens')
        pg.appendInt('Points', size=4)
        pg.appendFloat('Gain')
        seq = [s for s in k.seq if s.name == 'Screens'][0]
        seq.blockSize = 2
        for i, default in enumerate((0, 1, 3, 2)):
            p = k.par[f'Screens0points{i + 1}']
            p.default = default
            p.val = default
        k.par.Screens0gain.default = 0.5
        k.par.Screens0gain = 0.5
        seq.numBlocks = 2
        names = [f'Screens{b}points{i}' for b in (0, 1) for i in (1, 2, 3, 4)]
        names += ['Screens0gain', 'Screens1gain']
        dst = self._roundtrip(src, 'seqdef_dst')
        self.assertEqual([dst.op('k').par[n].eval() for n in names],
                         [k.par[n].eval() for n in names])
        self._assert_same_network(src, dst)

    def _overridden_exports(self, name):
        """geo1 with tx under an expression and ty under a constant, each
        over a CHOP's export, and tz left to its CHOP."""
        src = self.sandbox.create(baseCOMP, name)
        geo = src.create(geometryCOMP, 'geo1')
        for i, axis in enumerate('xyz'):
            self._exporter(src, f'drive{axis}', f'geo1:t{axis}', 3 + i)
        geo.par.tx.expr = '7'
        geo.par.tx.mode = self.modes.EXPRESSION
        geo.par.ty.mode = self.modes.CONSTANT
        return src

    def _export_modes(self, comp):
        return [(p.mode.name, p.eval()) for p in comp.op('geo1').pars('t[xyz]')]

    _OVER_AN_EXPORT = [('EXPRESSION', 7), ('CONSTANT', 0), ('EXPORT', 5)]

    def test_a_mode_set_over_an_export_stays(self):
        """An expression or a constant an author put on a parameter a CHOP
        exports to: binding the export at the end of the import took the
        parameter (every Widget menu in TD's palette then selected the row
        above)."""
        src = self._overridden_exports('overexp_src')
        self.assertEqual(self._export_modes(src), self._OVER_AN_EXPORT,
                         'test setup')
        dst = self._roundtrip(src, 'overexp_dst')
        self.assertEqual(self._export_modes(dst), self._OVER_AN_EXPORT)
        self._assert_same_network(src, dst)

    def test_binding_an_export_again_keeps_a_mode_set_over_it(self):
        """The pass after every COMP is rebuilt, on CHOPs already bound."""
        src = self._overridden_exports('rearm_src')
        self.tdn.rearmExports([c.path for c in src.findChildren(type=CHOP)])
        self.assertEqual(self._export_modes(src), self._OVER_AN_EXPORT)

    def test_a_wire_out_of_a_clone_is_kept(self):
        """A clone's entry lists no children, so its output is there only
        once TD has filled it from its master. One that reads its master's
        name off a table is filled after the wires were made (TD's own
        quadReproject lost five)."""
        src = self.sandbox.create(baseCOMP, 'clonewire_src')
        master = src.create(baseCOMP, 'master0')
        master.create(outTOP, 'out1')
        src.create(tableDAT, 'pick').text = 'master0'
        clone = src.copy(master, name='screen1')
        clone.par.clone.expr = "op('pick')[0, 0].val"
        clone.outputConnectors[0].connect(src.create(nullTOP, 'null1'))
        def wired(comp):
            return [c.owner.name for c in
                    comp.op('null1').inputConnectors[0].connections]
        self.assertEqual(wired(src), ['screen1'], 'test setup')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        for cooking in (True, False):
            dst = self.sandbox.create(baseCOMP, f'clonewire_dst{int(cooking)}')
            dst.allowCooking = cooking
            self.tdn.ImportNetwork(
                target_path=dst.path, tdn=doc, clear_first=True)
            self.assertEqual((cooking, wired(dst)), (cooking, ['screen1']))

    def test_a_sourced_menu_left_at_its_default_keeps_it(self):
        """Nothing is written for a value at its default, and the menu was
        made before the operator it lists from: it stood at TD's
        placeholder, name1 (TD's own vrHMD, Camera Fog)."""
        src = self.sandbox.create(baseCOMP, 'menudef_src')
        src.create(cameraCOMP, 'eye')
        m = src.appendCustomPage('P').appendMenu('Fog')[0]
        m.menuSource = "op('./eye').par.fog"
        m.default = 'linear'
        m.val = 'linear'
        self.assertEqual(m.val, 'linear', 'test setup: the menu lists it')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        for cooking in (True, False):
            dst = self.sandbox.create(baseCOMP, f'menudef_dst{int(cooking)}')
            dst.allowCooking = cooking
            self.tdn.ImportNetwork(
                target_path=dst.path, tdn=doc, clear_first=True)
            self.assertEqual((cooking, dst.par.Fog.val), (cooking, 'linear'))

    def test_a_menu_value_its_source_never_lists_is_named_in_the_result(self):
        """Left as it fell, it has to be said: the import reported success
        and nothing else (TD's own recorder, four menus)."""
        dst = self.sandbox.create(baseCOMP, 'menugone_dst')
        r = self.tdn.ImportNetwork(
            target_path=dst.path, clear_first=True, tdn=[
                {'name': 'k', 'type': 'baseCOMP', 'custom_pars': {'P': [
                    {'name': 'Codec', 'style': 'Menu', 'value': 'alac',
                     'menuSource': "op('./nowhere').par.fog"}]}}])
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(r.get('unapplied_parameters'),
                         {dst.path + '/k': ['Codec']})

    def test_a_menu_listed_through_a_bind_keeps_its_value(self):
        """TD's own recorder: a menu lists what the parameter bound to it
        lists, and knows of that parameter only once it was read. Nothing
        read it during an import, and the menu stood empty."""
        source = ("me.curPar.bindReferences[0] if me.curPar.bindReferences "
                  "else tdu.ParMenu([])")
        src = self.sandbox.create(baseCOMP, 'bindmenu_src')
        src.par.parentshortcut = 'Record'
        m = src.appendCustomPage('P').appendMenu('Fog')[0]
        m.menuSource = source
        cam = src.create(cameraCOMP, 'eye')
        cam.par.fog.bindExpr = 'parent.Record.par.Fog'
        cam.par.fog.mode = self.modes.BIND
        cam.par.fog.eval()  # the bind is what fills the menu
        m.val = 'linear'
        self.assertEqual((m.val, cam.par.fog.eval()), ('linear', 'linear'),
                         'test setup: the menu lists it')
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)['tdn']
        for cooking in (True, False):
            dst = self.sandbox.create(baseCOMP, f'bindmenu_dst{int(cooking)}')
            dst.allowCooking = cooking
            r = self.tdn.ImportNetwork(
                target_path=dst.path, tdn=doc, clear_first=True)
            self.assertEqual(
                (cooking, dst.par.Fog.val, r.get('unapplied_parameters'),
                 dst.errors(recurse=True)),
                (cooking, 'linear', None, ''))

    # --- an export table row that matches no channel (TD's teapotExample) --

    def _table_exporter(self, parent, target):
        """A CHOP whose export table takes tx and ty of `target` in rows that
        match no channel: TD puts both in export mode, and no channel lists
        them."""
        parent.create(tableDAT, 'map').text = (
            'name\tindex\tpath\tparameter\tenable\n'
            f'\t-1\t{target}\ttx\t1\n\t-1\t{target}\tty\t1\n')
        ch = parent.create(constantCHOP, 'drive')
        ch.par.exportmethod = 'datname'
        ch.par.exporttable = 'map'
        ch.export = True
        ch.cook(force=True)
        self.assertEqual([c.exports for c in ch.chans()], [[]],
                         'test setup: no channel lists what the table takes')
        return ch

    def test_a_mode_set_over_an_export_no_channel_lists_stays(self):
        """The root of TD's teapotExample reads its Active through an
        expression, over a table row that takes it: it came back exported,
        at 0."""
        def modes(comp):
            return [(p.mode.name, p.exportOP is not None)
                    for p in comp.op('geo1').pars('t[xy]')]
        src = self.sandbox.create(baseCOMP, 'tblover_src')
        geo = src.create(geometryCOMP, 'geo1')
        self._table_exporter(src, 'geo1')
        geo.par.tx.expr = '7'
        geo.par.tx.mode = self.modes.EXPRESSION
        want = [('EXPRESSION', True), ('EXPORT', True)]
        self.assertEqual(modes(src), want, 'test setup')
        dst = self._roundtrip(src, 'tblover_dst')
        self.assertEqual(modes(dst), want)
        self.tdn.rearmExports([dst.op('drive').path])
        self.assertEqual(modes(dst), want, 'bound again, once all is built')

    def test_an_export_no_channel_lists_drives_a_rebuilt_comp_again(self):
        host = self.sandbox.create(baseCOMP, 'tbl_outside')
        scene = host.create(baseCOMP, 'scene')
        scene.create(geometryCOMP, 'geo1')
        ch = self._table_exporter(host, 'scene/geo1')
        self.assertEqual(scene.op('geo1').par.tx.mode, self.modes.EXPORT,
                         'test setup')
        self.assertEqual(self.tdn.exportersInto(scene), [ch.path])
        doc = self.tdn.ExportNetwork(
            root_path=scene.path, output_file=None, interactive=False)['tdn']
        r = self.tdn.ImportNetwork(
            target_path=scene.path, tdn=doc, clear_first=True)
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(scene.op('geo1').par.tx.mode, self.modes.EXPORT)

    def test_a_parameter_the_first_operator_of_its_type_lacks_is_exported(self):
        """A plugin operator's parameters are its plugin's: the exporter
        learned a type's parameters from its first operator, and an Audio
        VST CHOP whose plugin had loaded lost its vstbypass expression
        (TD's audioAnalysis). Stand-in: the list made without tx."""
        geo = self.sandbox.create(geometryCOMP, 'plug1')
        geo.par.tx.expr = '1 + 1'
        geo.par.tx.mode = self.modes.EXPRESSION
        t = self.tdn
        t._beginExport()
        try:
            t._buildParCache(geo)
            del t._exportable_cache['geometryCOMP']['tx']
            del t._defaults_cache['geometryCOMP']['tx']
            t._seen_pars_cache['geometryCOMP'].discard('tx')
            self.assertEqual(t._exportBuiltinParams(geo).get('tx'), '=1 + 1')
        finally:
            t._cleanupScanWorkspace()

    def test_a_plugin_parameter_is_written_and_reported_when_missing(self):
        """TD shows a VST plugin's parameters as custom ones on an operator
        no page can be added to; the export skipped them, and audioAnalysis
        lost four expressions without a word. Without the plugin loaded the
        rebuild cannot take them, and says so."""
        import os
        tox = app.samplesFolder + '/Palette/Tools/vstHost.tox'
        if not os.path.isfile(tox):
            self.skipTest('no vstHost in this build\'s palette')
        holder = self.sandbox.create(baseCOMP, 'vst_src')
        holder.allowCooking = False
        comp = holder.loadTox(tox)
        vst = next((o for o in comp.findChildren(type=CHOP)
                    if o.opType == 'audiovstCHOP' and o.customPars), None)
        if vst is None:
            self.skipTest('no plugin parameters saved in vstHost')
        plug = vst.customPars[0]
        plug.expr = '1'
        plug.mode = self.modes.EXPRESSION
        doc = self.tdn.ExportNetwork(
            root_path=comp.path, output_file=None, interactive=False)['tdn']
        entry = doc
        for part in comp.relativePath(vst).lstrip('./').split('/'):
            entry = next(e for e in entry['operators' if 'operators' in entry
                                         else 'children'] if e['name'] == part)
        self.assertEqual(entry.get('parameters', {}).get(plug.name), '=1')
        dst = self.sandbox.create(baseCOMP, 'vst_dst')
        dst.allowCooking = False
        rebuilt = dst.create(comp.opType, 'rebuilt')
        r = self.tdn.ImportNetwork(
            target_path=rebuilt.path, tdn=doc, clear_first=True)
        if hasattr(rebuilt.op(comp.relativePath(vst)).par, plug.name):
            self.skipTest('the plugin loaded here: nothing is missing')
        self.assertIn(plug.name, (r.get('unapplied_parameters') or {}).get(
            rebuilt.path + '/' + comp.relativePath(vst).lstrip('./'), []))
