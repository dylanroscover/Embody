"""
Test suite: tdxn_verify (the round-trip differ) and VerifyRoundTrip.

A differ that cannot see a change reports a clean round trip. Each differ
test here builds the same network twice, changes ONE thing on the second
and asks the differ to name it; the rest covers the report and the
self-check built on it (issue #209, round 5).
"""

# Import EmbodyTestCase (injected by runner, or from DAT for backwards compat)
try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass  # EmbodyTestCase already injected by test runner


_QUIET_CALLBACKS = (
    "def onSetupParameters(scriptOp):\n\treturn\n\n"
    "def onCook(scriptOp):\n\treturn\n")


class TestTDXNVerify(EmbodyTestCase):

    @property
    def modes(self):
        """The ParMode enum, which TD does not expose as a module global."""
        return type(self.sandbox.par.clone.mode)

    @staticmethod
    def _drive(c):
        """c's Constant CHOP exports to geo1's tx."""
        chop = c.op('const')
        chop.par.exportmethod = 'autoname'
        chop.par.name0 = 'geo1:tx'
        chop.par.value0 = 3
        chop.export = True
        chop.cook(force=True)

    @property
    def verify(self):
        """Resolved every access: the module reloads on a source edit."""
        return self.embody.op('tdxn_verify').module

    # --- helpers -------------------------------------------------------------

    @staticmethod
    def _build(c):
        """One of everything the differ reads beyond parameters and flags."""
        k = c.create(baseCOMP, 'k')
        page = k.appendCustomPage('Tune')
        speed = page.appendFloat('Speed', label='Speed')[0]
        speed.help = 'How fast.'
        mode = page.appendMenu('Mode')[0]
        mode.menuNames = ['a', 'b']
        mode.menuLabels = ['A', 'B']
        c.create(geometryCOMP, 'geo1')
        c.create(geometryCOMP, 'geo2')
        c.create(constantCHOP, 'const')
        s = c.create(scriptCHOP, 'script')
        s.par.callbacks.eval().text = _QUIET_CALLBACKS
        n = c.create(nullDAT, 'frozen')
        n.lock = True
        n.text = 'kept'

    def _pair(self):
        pair = []
        for name in ('a', 'b'):
            c = self.sandbox.create(baseCOMP, name)
            self._build(c)
            pair.append(c)
        return pair

    def _whats(self, a, b, **kwargs):
        v = self.verify
        return [(d['path'], d['what']) for d in v.diff(
            v.snapshot(a, self.sandbox, **kwargs),
            v.snapshot(b, self.sandbox, **kwargs))]

    # --- the differ names each kind of change ------------------------------

    def test_the_same_network_built_twice_does_not_differ(self):
        a, b = self._pair()
        self.assertEqual(self._whats(a, b), [])

    def test_a_snapshot_does_not_change_what_it_reads(self):
        a, _b = self._pair()
        v = self.verify
        first = v.snapshot(a, self.sandbox, own=True, health=True)
        again = v.snapshot(a, self.sandbox, own=True, health=True)
        self.assertEqual(v.diff(first, again), [])
        self.assertEqual(
            [c.name for c in self.sandbox.children if 'probe' in c.name], [])

    def test_a_custom_parameter_definition_is_compared(self):
        """Each attribute an importer has to put back, one at a time."""
        changes = {
            'default': lambda p: setattr(p, 'default', 2.0),
            'label': lambda p: setattr(p, 'label', 'Velocity'),
            'help': lambda p: setattr(p, 'help', 'Other.'),
            'startSection': lambda p: setattr(p, 'startSection', True),
            'min': lambda p: setattr(p, 'min', -3.0),
            'clampMin': lambda p: setattr(p, 'clampMin', True),
            'normMax': lambda p: setattr(p, 'normMax', 9.0),
            'enableExpr': lambda p: setattr(p, 'enableExpr', 'me.par.Mode'),
        }
        a, b = self._pair()
        for name, change in changes.items():
            change(b.op('k').par.Speed)
            self.assertIn(('./k', f'defs Speed {name}'), self._whats(a, b))

    def test_a_menu_entry_is_compared(self):
        a, b = self._pair()
        b.op('k').par.Mode.menuNames = ['a', 'c']
        self.assertEqual(self._whats(a, b), [('./k', 'defs Mode menuNames')])

    def test_the_page_of_a_custom_parameter_is_compared(self):
        a, b = self._pair()
        b.op('k').appendCustomPage('More').appendInt('Count')
        whats = self._whats(a, b)
        self.assertIn(('./k', 'pages More'), whats)
        self.assertIn(('./k', 'defs Count'), whats)

    def test_a_page_on_a_script_operator_is_compared(self):
        """Not COMPs alone: a Script operator carries pages too, and a page
        TD built from the template was Function Store's stray Valuea."""
        a, b = self._pair()
        b.op('script').appendCustomPage('Custom').appendFloat('Valuea')
        whats = self._whats(a, b)
        self.assertIn(('./script', 'pages Custom'), whats)
        self.assertIn(('./script', 'defs Valuea'), whats)

    def test_a_page_nobody_can_author_is_not_compared(self):
        """TD calls a Line POP's Points page custom once the operator came
        from a file and built in on one just created; that is no change."""
        import os
        import tempfile
        made = self.sandbox.create(baseCOMP, 'made')
        made.create(linePOP, 'line').cook(force=True)
        fd, path = tempfile.mkstemp(suffix='.tox')
        os.close(fd)
        try:
            made.save(path)
            loaded = self.sandbox.loadTox(path)
        finally:
            os.unlink(path)
        self.assertEqual(
            [p.name for p in loaded.op('line').customPages], ['Points'],
            'test setup: TD calls the page custom')
        self.assertEqual(
            [w for w in self._whats(made, loaded) if w[0] != '.'], [])

    def test_a_sequence_block_count_is_compared(self):
        a, b = self._pair()
        seq = [s for s in b.op('const').seq if s.name == 'const'][0]
        seq.numBlocks = 3
        self.assertIn(('./const', 'sequences const'), self._whats(a, b))

    def test_a_snapshot_cooks_nothing_without_a_sequence(self):
        """Reading o.seq cooks o, and a first cook runs what it drives: a
        legacy field's callbacks rewrote TD's kantanMapper mid-check."""
        c = self.sandbox.create(baseCOMP, 'uncooked')
        c.allowCooking = False
        tx = c.create(textTOP, 'tx')
        self.verify.snapshot(c, self.sandbox)
        self.assertEqual(tx.totalCooks, 0)

    def test_a_panel_value_is_compared(self):
        """A .tox keeps a legacy field's text, which no parameter holds."""
        made = []
        for name in ('pa', 'pb'):
            c = self.sandbox.create(baseCOMP, name)
            c.create(fieldCOMP, 'fld')
            made.append(c)
        a, b = made
        b.op('fld').panel.field = 'typed'
        self.assertEqual(self._whats(a, b), [('./fld', 'panel field')])

    def test_a_comp_connector_is_compared(self):
        a, b = self._pair()
        b.op('geo2').inputCOMPConnectors[0].connect(b.op('geo1'))
        self.assertEqual(self._whats(a, b), [('./geo2', 'comp_inputs')])

    def test_the_text_of_a_locked_dat_is_compared(self):
        """Its type computes its text; locked, the text is the author's."""
        a, b = self._pair()
        b.op('frozen').text = 'changed'
        self.assertEqual(self._whats(a, b), [('./frozen', 'text')])

    def test_who_exports_to_a_parameter_is_compared(self):
        a, b = self._pair()
        self._drive(a)
        self._drive(b)
        self.assertEqual(a.op('geo1').par.tx.mode.name, 'EXPORT',
                         'test setup')
        self.assertEqual(self._whats(a, b), [])
        b.op('const').export = False
        whats = self._whats(a, b)
        self.assertIn(('./geo1', 'pars tx'), whats)
        self.assertIn(('./const', 'flags export'), whats)

    def test_an_error_is_compared_only_when_asked(self):
        a, b = self._pair()
        bad = b.op('geo1').par.tx
        bad.expr = "op('nowhere').par.tx"
        try:
            b.op('geo1').cook(force=True)
        except Exception:
            pass
        self.assertTrue(b.op('geo1').errors(), 'test setup')
        self.assertIn(('./geo1', 'health errors'),
                      self._whats(a, b, health=True))
        self.assertEqual(self._whats(a, b), [('./geo1', 'pars tx')])

    def test_the_root_is_compared_in_full_only_when_asked(self):
        """A copy stands somewhere else under another name; a rebuild in
        place does not."""
        a, b = self._pair()
        b.comment = 'moved'
        b.par.opshortcut = 'verifyprobe'
        self.assertEqual(self._whats(a, b), [('.', 'pars opshortcut')])
        self.assertIn(('.', 'comment'), self._whats(a, b, own=True))

    def test_an_operator_on_one_side_only_is_named_once(self):
        a, b = self._pair()
        b.op('geo2').destroy()
        v = self.verify
        diffs = v.diff(v.snapshot(a, self.sandbox), v.snapshot(b, self.sandbox))
        gone = [d for d in diffs if d['path'] == './geo2']
        self.assertEqual(
            [(d['what'], d['before'], d['after']) for d in gone],
            [('operator', 'geometryCOMP', None)])

    def _stored(self, before, after) -> list:
        return [d['what'] for d in self.verify.diff(
            {'k': {'storage': {'v': before}}},
            {'k': {'storage': {'v': after}}})]

    def test_a_value_of_another_type_is_a_difference(self):
        """Python calls each pair equal; a file that retypes a stored value
        has changed it (20.0 came back as 20 through v6.3.14)."""
        from TDStoreTools import DependDict, DependList
        pairs = [
            (1.0, 1), (True, 1), ('1', 1), ((1, 2), [1, 2]),
            ([1, (2,)], [1, [2]]), ([1.0], [1]),
            (tdu.Dependency(3), 3), (tdu.Dependency(3.0), tdu.Dependency(3)),
            (DependList([1]), [1]),
            (tdu.Matrix(), list(tdu.Matrix().vals)),
        ]
        for before, after in pairs:
            self.assertEqual(self._stored(before, after), ['storage v'],
                             repr((before, after)))
        self.assertEqual(self._stored({'n': 1.0}, {'n': 1}), ['storage v n'])
        self.assertEqual(
            self._stored(DependDict({'a': 1}), {'a': 1}), ['storage v'])

    def test_the_same_value_in_a_new_object_is_not_a_difference(self):
        from TDStoreTools import DependDict, DependList
        moved = tdu.Matrix()
        moved.translate(1, 2, 3)
        again = tdu.Matrix()
        again.translate(1, 2, 3)
        pairs = [
            (float('nan'), float('nan')), ((1, 'a'), (1, 'a')),
            (tdu.Dependency([1, 2]), tdu.Dependency([1, 2])),
            (DependDict({'a': [1]}), DependDict({'a': [1]})),
            (DependList([1.5]), DependList([1.5])),
            (moved, again),
        ]
        for before, after in pairs:
            self.assertEqual(self._stored(before, after), [],
                             repr((before, after)))
        self.assertEqual(self._stored(moved, tdu.Matrix()), ['storage v'])

    def test_an_operator_in_storage_is_compared_by_where_it_sits(self):
        """A rebuild in a throwaway points the same reference at its own
        copy: compared by absolute path it read as a difference
        (tdBitwigPackage's timer_op, palette sweep 2026-12-06)."""
        import TDStoreTools
        a, b = self._pair()
        for root in (a, b):
            k = root.op('k')
            t = root.create(timerCHOP, 'timer1')
            k.store('timer_op', t)
            k.store('nested', {'ops': [t, k]})
            k.store('outside', self.sandbox)
            k.store('managed', TDStoreTools.DependDict({'comp': t}))
            # nested, as multiMix's uniforms hold theirs
            k.store('dep', tdu.Dependency(tdu.Dependency([[0.0, 1.0]])))
        self.assertEqual(self._whats(a, b), [])
        b.op('k').store('timer_op', b.op('k'))
        self.assertEqual(self._whats(a, b), [('./k', 'storage timer_op')])
        b.op('k').store('timer_op', b.op('timer1'))
        b.op('k').store('outside', b)
        self.assertEqual(self._whats(a, b), [('./k', 'storage outside')])

    def test_a_number_is_compared_as_td_uses_it(self):
        """.val can sit under a clamp set after it; eval() and the file hold
        the clamped value, which is what a rebuild is given."""
        a, b = self._pair()
        pa, pb = a.op('k').par.Speed, b.op('k').par.Speed
        pa.val = 0
        for p in (pa, pb):
            p.min = 1
            p.clampMin = True
        pb.val = 1
        self.assertEqual((pa.val, pa.eval(), pb.val), (0.0, 1.0, 1.0),
                         'test setup: .val under the clamp')
        self.assertEqual(self._whats(a, b), [])
        pb.val = 2
        self.assertEqual(self._whats(a, b), [('./k', 'pars Speed')])

    def test_a_value_td_cannot_take_is_told_from_a_loss(self):
        geo = self.sandbox.create(geometryCOMP, 'tiny')
        geo.par.tx = 2.2e-08
        self.assertEqual(geo.par.tx.val, 0.0,
                         'TD takes a value under 0.00001 as 0 from Python')
        below = self.verify._belowTD
        self.assertTrue(below(('CONSTANT', 2.2e-08, False),
                              ('CONSTANT', 0.0, False)))
        for before, after in (
                (('CONSTANT', 2e-05, False), ('CONSTANT', 0.0, False)),
                (('CONSTANT', 2.2e-08, False), ('CONSTANT', 1.0, False)),
                (('CONSTANT', 2.2e-08, True), ('CONSTANT', 0.0, False)),
                (('EXPRESSION', 'x', False), ('CONSTANT', 0.0, False)),
                (('CONSTANT', 0.0, False), ('CONSTANT', 0.0, False)),
                (('CONSTANT', 2.2e-08, False), None)):
            self.assertFalse(below(before, after), repr((before, after)))

    def test_a_table_an_expression_fills_is_not_compared(self):
        """Its rows are a cook's; a rebuild that does not cook has none."""
        a, b = self._pair()
        for c, word in ((a, 'x'), (b, 'y')):
            filled = c.create(tableDAT, 'filled')
            filled.par.fill = 'fillbycol'
            sized = c.create(tableDAT, 'sized')
            sized.text = word
            sized.par.fill = 'setsize'
            sized.par.rows.expr = '2'
            sized.par.rows.mode = self.modes.EXPRESSION
        b.op('filled').par.cols = 3
        self.assertEqual(self._whats(a, b), [('./filled', 'pars cols')])
        b.op('filled').par.cols = a.op('filled').par.cols.eval()
        r = self.verify.report(a, b, self.sandbox)
        self.assertEqual(r['differences'], [])
        self.assertTrue(any('filled' in n and 'sized' in n
                            for n in r['not_compared']), r['not_compared'])
        for c in (a, b):
            c.op('sized').par.rows.mode = self.modes.CONSTANT
        self.assertEqual(self._whats(a, b), [('./sized', 'text')])

    def test_what_is_inside_a_clone_is_not_compared(self):
        """TD fills a clone from its master, whatever a file says is in
        it."""
        a, b = self._pair()
        for c in (a, b):
            c.op('k').create(textDAT, 'inner')
            follower = c.create(baseCOMP, 'follower')
            follower.par.clone = 'k'
            follower.par.enablecloning = True
            follower.cook(force=True)
        b.op('follower/inner').destroy()
        self.assertEqual(
            (a.op('follower/inner') is None, b.op('follower/inner') is None),
            (False, True), 'test setup: one clone is short an operator')
        self.assertIn(('./follower/inner', 'operator'), self._whats(a, b))
        r = self.verify.report(a, b, self.sandbox)
        self.assertEqual(
            [(d['path'], d['what']) for d in r['differences']
             if d['path'].startswith('./follower/')], [])
        self.assertTrue(any('follower' in n and 'clone' in n
                            for n in r['not_compared']), r['not_compared'])
        b.op('follower').par.enablecloning = False
        self.assertIn(
            ('./follower', 'pars enablecloning'),
            [(d['path'], d['what']) for d in
             self.verify.report(a, b, self.sandbox)['differences']])

    # --- the report --------------------------------------------------------

    def test_the_report_lists_an_exported_parameter_as_not_compared(self):
        """An export binds when its CHOP cooks, and the rebuild does not."""
        a, b = self._pair()
        self._drive(a)
        self.assertEqual(a.op('geo1').par.tx.mode.name, 'EXPORT',
                         'test setup')
        b.allowCooking = False
        r = self.verify.report(a, b, self.sandbox)
        self.assertEqual(
            [(d['path'], d['what']) for d in r['differences']
             if d['what'] == 'pars tx'], [])
        self.assertTrue(any('geo1:tx' in n for n in r['not_compared']),
                        r['not_compared'])

    def test_the_report_leaves_out_what_the_author_tagged_out(self):
        a, b = self._pair()
        a.create(baseCOMP, 'scratch').create(textDAT, 'inside')
        a.op('scratch').tags.add('tdxn_exclude')
        a.op('geo1').tags.add('tdxn_exclude:tx')
        b.op('geo1').tags.add('tdxn_exclude:tx')
        a.op('geo1').par.tx = 4
        r = self.verify.report(a, b, self.sandbox)
        self.assertEqual(r['differences'], [])
        self.assertTrue(any('scratch' in n for n in r['not_compared']),
                        r['not_compared'])

    def test_the_report_leaves_out_what_the_caller_owns(self):
        a, b = self._pair()
        a.op('k').store('_tdn_rel_path', 'x.tdxn')
        a.op('k').par.Speed.label = 'Other'
        r = self.verify.report(
            a, b, self.sandbox,
            ignore={('./k', 'storage _tdn_rel_path'), ('./k', 'defs Speed')})
        self.assertEqual(r['differences'], [])

    def test_the_report_says_when_storage_was_not_exported(self):
        a, b = self._pair()
        a.op('k').store('level', 3)
        r = self.verify.report(a, b, self.sandbox, storage=False)
        self.assertEqual(r['differences'], [])
        self.assertTrue(any('Embed Storage' in n for n in r['not_compared']))
        self.assertEqual(
            [d['what'] for d in
             self.verify.report(a, b, self.sandbox)['differences']],
            ['storage level'])

    def test_the_report_names_locked_data(self):
        a, b = self._pair()
        for c in (a, b):
            c.op('const').lock = True
        r = self.verify.report(a, b, self.sandbox)
        self.assertTrue(any('const' in n and 'locked' in n
                            for n in r['not_compared']), r['not_compared'])

    def test_the_report_is_bounded_and_serialises(self):
        import json
        v = self.verify
        a = self.sandbox.create(baseCOMP, 'a')
        b = self.sandbox.create(baseCOMP, 'b')
        count = v.MAX_DIFFERENCES + 5
        for i in range(count):
            a.create(textDAT, f't{i}').text = 'x' * 2000
            b.create(textDAT, f't{i}').text = 'y'
        r = v.report(a, b, self.sandbox)
        self.assertEqual((r['total'], len(r['differences'])),
                         (count, v.MAX_DIFFERENCES))
        self.assertTrue(all(len(d['before']) <= v.MAX_VALUE_CHARS + 3
                            for d in r['differences']))
        json.dumps(r)

    # --- VerifyRoundTrip ---------------------------------------------------

    def test_a_clean_comp_reports_no_difference_and_is_left_alone(self):
        src = self.sandbox.create(baseCOMP, 'src')
        self._build(src)
        v = self.verify
        before = v.snapshot(src, self.sandbox, own=True)
        r = self.embody.VerifyRoundTrip(src.path)
        self.assertEqual((r.get('error'), r['total'], r['differences']),
                         (None, 0, []))
        self.assertEqual(r['operators'], len(before))
        self.assertEqual(
            v.diff(before, v.snapshot(src, self.sandbox, own=True)), [])
        self.assertIsNone(self.embody.op('_verify_workspace'))

    def test_a_loss_is_reported_with_its_path(self):
        """A value no file can carry is the one loss this build still has
        on purpose; the check has to say so, not pass."""
        src = self.sandbox.create(baseCOMP, 'src')
        src.create(baseCOMP, 'k').store('handle', object())
        src.store('embed_storage_in_tdn', True)
        r = self.embody.VerifyRoundTrip(src.path)
        self.assertEqual(
            [(d['path'], d['what']) for d in r['differences']],
            [('./k', 'storage handle')])
        self.assertEqual(r['total'], 1)

    def test_embodys_own_stamps_and_links_are_not_differences(self):
        src = self.sandbox.create(baseCOMP, 'src')
        tracked = src.create(baseCOMP, 'tracked')
        about = tracked.appendCustomPage('About')
        about.appendInt('Build')
        about.appendStr('Date')
        about.appendStr('Touchbuild')
        tracked.tags.add(self.embody.par.Tdxntag.eval())
        tracked.par.externaltox.readOnly = True
        tracked.store('_tdn_rel_path', 'somewhere/tracked.tdxn')
        r = self.embody.VerifyRoundTrip(src.path)
        self.assertEqual((r.get('error'), r['differences']), (None, []))

    def test_storage_left_out_on_purpose_is_not_a_difference(self):
        src = self.sandbox.create(baseCOMP, 'src')
        src.store('embed_storage_in_tdn', False)
        src.create(baseCOMP, 'k').store('level', 3)
        r = self.embody.VerifyRoundTrip(src.path)
        self.assertEqual(r['differences'], [])
        self.assertTrue(any('Embed Storage' in n for n in r['not_compared']))

    def test_a_global_shortcut_stays_with_the_original(self):
        """The copy carries the same shortcuts for as long as it lives."""
        src = self.sandbox.create(baseCOMP, 'src')
        src.par.opshortcut = 'Verifyprobe'
        kid = src.create(baseCOMP, 'kid')
        kid.par.opshortcut = 'Verifykid'
        r = self.embody.VerifyRoundTrip(src.path)
        self.assertEqual((r.get('error'), r['total']), (None, 0))
        self.assertEqual((op.Verifyprobe, op.Verifykid), (src, kid))

    def test_a_clone_inside_is_not_reported_operator_by_operator(self):
        src = self.sandbox.create(baseCOMP, 'src')
        self._build(src)
        src.op('k').create(textDAT, 'inner')
        follower = src.create(baseCOMP, 'follower')
        follower.par.clone = 'k'
        follower.par.enablecloning = True
        follower.cook(force=True)
        self.assertIsNotNone(follower.op('inner'), 'test setup')
        r = self.embody.VerifyRoundTrip(src.path)
        self.assertEqual((r.get('error'), r['differences']), (None, []))
        self.assertTrue(any('follower' in n and 'clone' in n
                            for n in r['not_compared']), r['not_compared'])

    def test_it_refuses_embody_and_what_holds_it(self):
        for path in (self.embody.path, self.embody.parent().path, '/',
                     self.embody.op('toolbar').path):
            r = self.embody.VerifyRoundTrip(path)
            self.assertIn('Embody', r.get('error', ''), path)

    def test_it_refuses_what_is_not_a_comp(self):
        d = self.sandbox.create(textDAT, 'd')
        for path in (d.path, self.sandbox.path + '/missing'):
            r = self.embody.VerifyRoundTrip(path)
            self.assertIn('is not a COMP', r.get('error', ''), path)
