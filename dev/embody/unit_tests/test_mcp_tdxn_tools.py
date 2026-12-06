"""
Test suite: MCP TDXN network tools.

Covers:
  A. read_tdn returns a valid TDXN dict for a representative COMP
  B. read_tdn include_dat_content toggle
  C. read_tdn succeeds in all three Tdxnmode values (off / export / full)
  D. Token-budget regression: read_tdn payload is materially smaller than
     an equivalent get_op walk (locks in the central MCP-efficiency claim)
  E. export_network / import_network MCP handlers round-trip a network
"""

import json

try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass


class TestMCPTDXNTools(EmbodyTestCase):

    def setUp(self):
        super().setUp()
        self.envoy = self.embody.ext.Envoy
        # Build a small deterministic fixture: a baseCOMP with a few
        # distinct operator types inside. Sandbox gets cleaned in tearDown.
        self.fixture = self.sandbox.create(baseCOMP, 'tdn_tools_fixture')
        self.fixture.create(noiseTOP, 'noise')
        self.fixture.create(levelTOP, 'level')
        self.fixture.create(nullTOP, 'null')
        self.fixture.create(waveCHOP, 'wave')
        self.fixture.create(textDAT, 'notes')

    # ------------------------------------------------------------------
    # A. Basic shape
    # ------------------------------------------------------------------

    def test_read_tdxn_returns_tdxn_dict(self):
        result = self.envoy._read_tdxn(comp_path=self.fixture.path)
        self.assertTrue(result.get('success'),
            f'read_tdn failed: {result.get("error")}')
        tdn = result.get('tdn')
        self.assertIsNotNone(tdn, 'read_tdn must return a tdn payload')
        # A FRESH export stamps the current identity, so pin the literal --
        # not the accepted set, which also admits legacy 'tdn'.
        self.assertEqual(tdn.get('format'), 'tdxn')
        self.assertIn('operators', tdn)
        self.assertIn('version', tdn)

    def test_read_tdxn_lists_fixture_children(self):
        result = self.envoy._read_tdxn(comp_path=self.fixture.path)
        names = {o['name'] for o in result['tdn']['operators']}
        self.assertTrue({'noise', 'level', 'null', 'wave', 'notes'} <= names,
            f'Expected fixture children in tdn.operators, got: {names}')

    # ------------------------------------------------------------------
    # B. Options
    # ------------------------------------------------------------------

    def test_read_tdxn_include_dat_content_toggle(self):
        """The toggle suppresses content that a file on disk already holds.

        Reframed 2026-08-21: it used to assert the toggle drops an UNBACKED
        DAT too, which is the data-loss bug (a .tdn exporting 185 operators
        and zero lines of code). include_dat_content=False now means "skip
        what is saved elsewhere", so the toggle is exercised with a
        file-backed DAT -- its remaining job.
        """
        import os, tempfile
        backing = os.path.join(tempfile.gettempdir(), 'tdn_toggle_backed.txt')
        with open(backing, 'w', encoding='utf-8') as f:
            f.write('MARKER_CONTENT_42')

        dat = self.fixture.op('notes')
        dat.par.file = backing
        dat.text = 'MARKER_CONTENT_42'

        with_content = self.envoy._read_tdxn(
            comp_path=self.fixture.path, include_dat_content=True)
        serialized = json.dumps(with_content['tdn'])
        self.assertIn('MARKER_CONTENT_42', serialized,
            'DAT content missing when include_dat_content=True')

        without = self.envoy._read_tdxn(
            comp_path=self.fixture.path, include_dat_content=False)
        serialized = json.dumps(without['tdn'])
        self.assertNotIn('MARKER_CONTENT_42', serialized,
            'File-backed DAT content duplicated when '
            'include_dat_content=False')

    def test_read_tdxn_always_embeds_unbacked_dat(self):
        """An unbacked DAT's code survives include_dat_content=False.

        The .tdn is the ONLY place that content can live, so the toggle must
        never drop it -- otherwise a crash costs every shader and callback in
        the COMP.
        """
        dat = self.fixture.op('notes')
        dat.text = 'MARKER_UNBACKED_99'
        self.assertFalse(dat.par.file.eval(),
            'Fixture DAT must be unbacked for this test to mean anything')

        without = self.envoy._read_tdxn(
            comp_path=self.fixture.path, include_dat_content=False)
        serialized = json.dumps(without['tdn'])
        self.assertIn('MARKER_UNBACKED_99', serialized,
            'Unbacked DAT content DROPPED when include_dat_content=False -- '
            'this is the silent data-loss bug')

    # ------------------------------------------------------------------
    # C. Mode-agnostic read
    # ------------------------------------------------------------------

    def test_read_tdxn_works_in_all_modes(self):
        parexec = self.embody.op('parexec')
        was_active = parexec.par.active.eval()
        mode_was = self.embody.par.Tdxnmode.eval()
        parexec.par.active = False
        try:
            for mode in ('off', 'export', 'full'):
                self.embody.par.Tdxnmode.val = mode
                result = self.envoy._read_tdxn(comp_path=self.fixture.path)
                self.assertTrue(result.get('success'),
                    f'read_tdn failed in mode={mode}: {result.get("error")}')
                self.assertIn('operators', result['tdn'])
        finally:
            self.embody.par.Tdxnmode.val = mode_was
            self.embody_ext._applyTdxnModeGating()
            parexec.par.active = was_active

    # ------------------------------------------------------------------
    # D. Token-budget regression
    # ------------------------------------------------------------------

    def test_read_tdxn_is_materially_smaller_than_get_op_walk(self):
        """Lock in the claim: read_tdn uses materially fewer chars than
        walking the same subtree via get_op per operator.

        Floor: 5x reduction. Real-world networks hit 20-90x; keeping the
        floor conservative so this test doesn't flake on tiny fixtures.
        """
        tdxn_result = self.envoy._read_tdxn(comp_path=self.fixture.path)
        self.assertTrue(tdxn_result.get('success'))
        tdxn_chars = len(json.dumps(tdxn_result['tdn']))

        # Walk fixture children via _get_op and sum the payload sizes.
        # include_defaults=True: the 20-90x claim is about FULL operator
        # state; compact get_op (v6.0.90 non-default-only diet) is itself
        # ~5x leaner, which would undercut the ratio without changing what
        # read_tdn saves vs a full-state walk.
        get_op_chars = 0
        for child in self.fixture.children:
            op_result = self.envoy._get_op(op_path=child.path,
                                           include_defaults=True)
            get_op_chars += len(json.dumps(op_result))

        self.assertGreater(get_op_chars, 0,
            'get_op walk produced no payload -- test is broken')
        ratio = get_op_chars / max(1, tdxn_chars)
        self.assertGreater(ratio, 5,
            f'Expected read_tdn to be >5x smaller than get_op walk. '
            f'tdn={tdxn_chars} chars, get_op_sum={get_op_chars} chars, '
            f'ratio={ratio:.2f}x')

    # ------------------------------------------------------------------
    # E. export_network / import_network round-trip
    # ------------------------------------------------------------------

    def test_export_network_in_memory(self):
        """_export_network with output_file=None returns a TDXN dict (no disk)."""
        result = self.envoy._export_network(
            root_path=self.fixture.path, output_file=None)
        self.assertTrue(result.get('success'),
            f'export_network failed: {result.get("error")}')
        self.assertEqual(result['tdn'].get('format'), 'tdxn')

    def test_export_network_nonexistent(self):
        result = self.envoy._export_network(
            root_path='/nonexistent', output_file=None)
        self.assertDictHasKey(result, 'error')

    def test_export_network_non_comp_root(self):
        chop = self.sandbox.create(constantCHOP, 'export_chop')
        result = self.envoy._export_network(
            root_path=chop.path, output_file=None)
        self.assertIn('not a COMP', result.get('error', ''))

    def test_export_then_import_round_trips(self):
        """Round-trip through the MCP handlers: export the fixture, then
        import it into a fresh COMP and confirm every child reappears."""
        export = self.envoy._export_network(
            root_path=self.fixture.path, output_file=None)
        self.assertTrue(export.get('success'),
            f'export failed: {export.get("error")}')

        target = self.sandbox.create(baseCOMP, 'import_target')
        result = self.envoy._import_network(
            target_path=target.path, tdn=export['tdn'], clear_first=True)
        self.assertTrue(result.get('success'),
            f'import failed: {result.get("error")}')

        names = {c.name for c in target.children}
        self.assertTrue({'noise', 'level', 'null', 'wave', 'notes'} <= names,
            f'Imported children missing from target: {names}')

    def test_import_network_invalid_tdxn(self):
        target = self.sandbox.create(baseCOMP, 'import_bad')
        result = self.envoy._import_network(
            target_path=target.path, tdn={'not_operators': 1})
        self.assertDictHasKey(result, 'error')

    def test_import_network_nonexistent_target(self):
        result = self.envoy._import_network(
            target_path='/nonexistent', tdn={'operators': []})
        self.assertDictHasKey(result, 'error')

    # ------------------------------------------------------------------
    # F. verify_roundtrip
    # ------------------------------------------------------------------

    def test_verify_roundtrip_reports_a_clean_comp_and_leaves_it(self):
        before = sorted(c.name for c in self.fixture.children)
        result = self.envoy._verify_roundtrip(self.fixture.path)
        self.assertNotIn('error', result)
        self.assertEqual((result['total'], result['differences']), (0, []))
        self.assertGreaterEqual(result['operators'], 5)
        self.assertTrue(result['not_compared'])
        self.assertEqual(sorted(c.name for c in self.fixture.children), before)
        self.assertIsNone(self.embody.op('_verify_workspace'))

    def test_verify_roundtrip_refuses_what_is_not_a_comp(self):
        for path in (self.fixture.path + '/noise', '/nonexistent'):
            self.assertIn('Not a COMP',
                          self.envoy._verify_roundtrip(path).get('error', ''))

    def test_verify_roundtrip_refuses_a_comp_past_its_limit(self):
        ops_mod = self.embody.op('envoy_ops').module
        saved = ops_mod._VERIFY_MAX_OPS
        ops_mod._VERIFY_MAX_OPS = 3
        try:
            result = self.envoy._verify_roundtrip(self.fixture.path)
        finally:
            ops_mod._VERIFY_MAX_OPS = saved
        self.assertIn('at most 3', result.get('error', ''))
        self.assertIsNone(self.embody.op('_verify_workspace'))
