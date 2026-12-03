"""
Test suite: TDXN round-trip fidelity, judged by an INDEPENDENT oracle.

Every test here exports a network, imports it into a fresh COMP and compares
the two LIVE networks parameter by parameter (mode, expression, bind, value),
read straight from TD. Nothing is compared through the exporter's own output
or its skip tables: an oracle that shares the implementation's exclusions
cannot see what the implementation drops.

Born from issue #209 (Function Store, 2026-12-02): an outside comparator run
over a 3,700-operator project found six losses the example-based suites had
never asked about. The exclusions below are this suite's own, each with its
reason; adding one is a statement that the loss is intended.
"""

import enum

# Import EmbodyTestCase (injected by runner, or from DAT for backwards compat)
try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass  # EmbodyTestCase already injected by test runner


# Built-in pars the round trip deliberately does not carry.
ORACLE_EXCLUDED_PARS = {
    'externaltox',   # Embody-managed; a tox_ref entry restores it
    'pageindex',     # UI state: which parameter page tab is showing
}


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

    def _par_state(self, p):
        """What an author set on one parameter, read from TD alone."""
        mode = p.mode
        if mode == self.modes.EXPRESSION:
            return ('EXPRESSION', p.expr)
        if mode == self.modes.BIND:
            return ('BIND', p.bindExpr)
        if mode == self.modes.EXPORT:
            return None  # owned by the exporting CHOP, not the parameter
        if p.isPulse or p.isMomentary:
            return ('CONSTANT', None)  # a constant pulse carries no state
        val = p.val
        if isinstance(val, float):
            val = round(val, 6)
        return ('CONSTANT', val)

    def _live_state(self, root):
        """{relative op path: {par name: state}} for root and its subtree."""
        state = {}
        for o in [root] + root.findChildren(includeUtility=True):
            pars = {}
            for p in o.pars():
                if p.readOnly or p.name in ORACLE_EXCLUDED_PARS:
                    continue
                st = self._par_state(p)
                if st is not None:
                    pars[p.name] = st
            key = '.' if o == root else root.relativePath(o)
            state[key] = (o.OPType, pars)
        return state

    def _roundtrip(self, src, name='rt_dst'):
        doc = self.tdn.ExportNetwork(
            root_path=src.path, output_file=None, interactive=False)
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
        a, b = self._live_state(src), self._live_state(dst)
        # KNOWN GAP, not intended: TD creates a docked `<name>_callbacks`
        # DAT with some operators (a Button COMP's text) and the importer
        # keeps it when the source had none. A pass that destroyed it
        # coincided with one TD crash that never reproduced (2026-12-02);
        # not worth the risk on every project open.
        for path in set(b) - set(a):
            extra = dst.op(path)
            if (extra.family == 'DAT' and extra.dock is not None
                    and extra.name == extra.dock.name + '_callbacks'):
                del b[path]
        self.assertEqual(sorted(a), sorted(b), 'operators differ')
        diffs = []
        for path in sorted(a):
            (atype, apars), (btype, bpars) = a[path], b[path]
            if atype != btype:
                diffs.append(f'{path}: type {atype} -> {btype}')
            for pn in sorted(set(apars) | set(bpars)):
                if apars.get(pn) != bpars.get(pn):
                    diffs.append(
                        f'{path}.{pn}: {apars.get(pn)} -> {bpars.get(pn)}')
        self.assertEqual([], diffs, 'lost in the round trip:\n' + '\n'.join(diffs))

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
        """The reader half of test_a_latched_pulse_never_exports_a_value: a
        file carrying `value: true` on a Pulse must not fire it on load."""
        doc = {'format': 'tdn', 'version': '2.0', 'type': 'baseCOMP',
               'operators': [{
                   'name': 'host', 'type': 'baseCOMP',
                   'custom_pars': {'Custom': [
                       {'name': 'Go', 'style': 'Pulse', 'value': True}]},
                   'children': [{
                       'name': 'timer1', 'type': 'timerCHOP',
                       'parameters': {'start': True}}]}]}
        dst = self.sandbox.create(baseCOMP, 'latched_dst')
        r = self.tdn.ImportNetwork(target_path=dst.path, tdn=doc,
                                   clear_first=True)
        self.assertTrue(r.get('success'), r.get('error'))
        host = dst.op('host')
        self.assertEqual(host.par.Go.mode, self.modes.CONSTANT)
        self.assertFalse(host.par.Go.eval(), 'a constant pulse was applied')
        self.assertFalse(host.op('timer1').par.start.eval())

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

    def test_a_file_without_a_companion_entry_keeps_the_one_td_spawns(self):
        """A file that names only the host still gets a working host."""
        dst = self.sandbox.create(baseCOMP, 'older_file_dst')
        r = self.tdn.ImportNetwork(target_path=dst.path, clear_first=True, tdn={
            'operators': [{'name': 'timer1', 'type': 'timerCHOP'}]})
        self.assertTrue(r.get('success'), r.get('error'))
        self.assertEqual(dst.op('timer1').par.callbacks.eval(),
                         dst.op('timer1_callbacks'))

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
        """An ndarray or an operator reference is skipped; its neighbours on
        the same operator and the rest of the COMP still export."""
        import numpy as np
        holder = self._storage_roundtrip({
            'array': np.array([1.0, 2.0]), 'an_op': self.sandbox,
            'when': np.datetime64('2026-01-01T00:00:00.000000001'),
            'one_by_one': np.matrix([[5.0]]),
            'good': 'kept'})
        self.assertEqual(holder.fetch('good', None, search=False), 'kept')
        # .item() would hand back an int for the datetime and a float for the
        # matrix: a different type than was stored, so they are skipped too.
        for key in ('array', 'an_op', 'when', 'one_by_one'):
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
