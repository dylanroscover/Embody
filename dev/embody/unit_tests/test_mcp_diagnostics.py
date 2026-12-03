"""
Test suite: MCP diagnostics and introspection handlers in EnvoyExt.

Tests _get_td_info, _get_op_errors, _exec_op_method,
_get_td_classes, _get_td_class_details, _get_module_help, _get_logs.
"""

runner_mod = op.unit_tests.op('TestRunnerExt').module
EmbodyTestCase = runner_mod.EmbodyTestCase


class TestMCPDiagnostics(EmbodyTestCase):

    def setUp(self):
        super().setUp()
        self.envoy = self.embody.ext.Envoy

    # --- _get_td_info ---

    def test_get_td_info(self):
        result = self.envoy._get_td_info()
        self.assertDictHasKey(result, 'version')

    def test_get_td_info_has_os(self):
        result = self.envoy._get_td_info()
        self.assertDictHasKey(result, 'osName')

    # --- _get_op_errors ---

    def test_get_op_errors_clean_op(self):
        comp = self.sandbox.create(baseCOMP, 'clean_comp')
        result = self.envoy._get_op_errors(
            op_path=comp.path, recurse=False)
        self.assertDictHasKey(result, 'errorCount')
        self.assertEqual(result['errorCount'], 0)

    def test_get_op_errors_recursive(self):
        comp = self.sandbox.create(baseCOMP, 'parent_comp')
        comp.create(baseCOMP, 'child_comp')
        result = self.envoy._get_op_errors(
            op_path=comp.path, recurse=True)
        self.assertDictHasKey(result, 'errorCount')

    def test_get_op_errors_nonexistent(self):
        result = self.envoy._get_op_errors(
            op_path='/nonexistent', recurse=False)
        self.assertDictHasKey(result, 'error')

    # --- _get_op_errors: Python tracebacks (OP.scriptErrors) ---
    #
    # TD reports script errors on a DIFFERENT surface from cook errors. A
    # DAT whose onCook raises shows a red X in the network yet reads as a
    # clean op through errors()/warnings(). get_op_errors was blind to the
    # whole class until 2026-08-22, when it called a red-X'd Embody manager
    # list "0 errors" -- the same shape of hole shaderErrors once had.

    BOOM = 'boom_marker_xyz'

    def _broken_script_dat(self, name='script_boom'):
        s = self.sandbox.create(scriptDAT, name)
        cb = self.sandbox.op(name + '_callbacks')
        if cb is None:                      # TD did not auto-dock one
            cb = self.sandbox.create(textDAT, name + '_callbacks')
            s.par.callbacks = cb
        cb.text = ('def onCook(scriptOp):\n'
                   '    raise RuntimeError("%s")\n' % self.BOOM)
        s.cook(force=True)
        return s, cb

    def test_script_error_invisible_to_cook_errors(self):
        """Pins the PREMISE. If TD ever routes script errors through
        errors(), script_errors() can be reconsidered."""
        s, cb = self._broken_script_dat('script_premise')
        self.assertTrue(cb.scriptErrors(recurse=False),
            'callback did not raise -- test is not exercising anything')
        self.assertEqual(cb.errors(recurse=False), '',
            'TD now reports script errors via errors() -- revisit '
            'script_errors, it may be redundant')

    def test_script_error_is_reported(self):
        """The incident: a raising callback must not read as a clean op."""
        self._broken_script_dat('script_reported')
        result = self.envoy._get_op_errors(
            op_path=self.sandbox.path, recurse=True)
        scripts = [e for e in result['errors']
                   if e.get('kind') == 'script']
        self.assertTrue(scripts, 'script error missing from errors[]')
        self.assertTrue(any(self.BOOM in e['message'] for e in scripts),
            'traceback text not carried through')
        self.assertGreater(result['errorCount'], 0)
        self.assertTrue(result['hasErrors'])

    def test_script_error_entry_shape_feeds_the_differ(self):
        """Entries must match errors[] shape or the write-effect footer
        (_new_error_entries) silently drops them."""
        s, cb = self._broken_script_dat('script_shape')
        result = self.envoy._get_op_errors(
            op_path=self.sandbox.path, recurse=True)
        entry = [e for e in result['errors']
                 if e.get('kind') == 'script'][0]
        for key in ('nodePath', 'nodeName', 'opType', 'message'):
            self.assertIn(key, entry)
        self.assertTrue(entry['nodePath'].startswith('/'),
            'differ drops any entry whose nodePath is not an op path')
        self.assertEqual(entry['nodePath'], cb.path)

    def test_clean_op_reports_no_script_errors(self):
        """No false positives -- the other half of the shader contract."""
        comp = self.sandbox.create(baseCOMP, 'script_clean')
        result = self.envoy._get_op_errors(
            op_path=comp.path, recurse=True)
        self.assertEqual(result['errorCount'], 0)
        self.assertEqual([e for e in result['errors']
                          if e.get('kind') == 'script'], [])

    def test_script_error_parser_survives_parens_in_traceback(self):
        """A traceback's OWN last line can end in "(...)" -- e.g.
        "takes 2 positional arguments (3 given)". Only a leading slash
        terminates a block, or one error splits into two bogus entries."""
        read = self.embody.op('envoy_read').module
        boom = ('  Error: Traceback (most recent call last):\n'
                '  File "/x/cb", line 2, in onCook\n'
                'TypeError: f() takes 2 positional arguments (3 given)\n'
                ' (/x/cb)\n')

        class _Stub:
            path = '/x/cb'

            def scriptErrors(self, recurse=True):
                return boom

        entries = read.script_errors(None, _Stub(), True)
        self.assertEqual(len(entries), 1,
            'traceback split on its own parenthesised line')
        self.assertEqual(entries[0]['nodePath'], '/x/cb')
        self.assertIn('3 given', entries[0]['message'])

    # --- cook errors that span lines (a broken bind) ---

    _BIND = ("Error: Error occurred while evaluating bind parameter t: "
             "AttributeError: 'NoneType' object has no attribute 'par' \n"
             ", line 1, in <module>")

    def test_a_cook_error_that_spans_lines_is_one_entry(self):
        """TD ends every error with " (/op/path)" and a bind or expression
        error spans lines before it. Read line by line, its head landed on
        the operator asked about and its tail, ", line 1, in <module>", on
        the owner (field 2026-12-02). Text as TD 2025.33230 returns it."""
        read = self.embody.op('envoy_read').module
        tex = self.sandbox.create(textDAT, 'tex1')
        geo = self.sandbox.create(textDAT, 'bindy')
        raw = (f"{tex.path}:  Error: Not enough sources specified "
               f"({tex.path})\n"
               f"{geo.path}:  Error: AttributeError: 'NoneType' object has "
               f"no attribute 'par' \n, line 1, in <module>\n"
               f"Context:(Parameter: Translate) ({geo.path})\n"
               f"  {self._BIND} ({geo.path})")

        class _Stub:
            path = '/'

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertEqual([e['nodePath'] for e in entries],
                         [tex.path, geo.path, geo.path])
        self.assertIn('Context:(Parameter: Translate)', entries[1]['message'])
        self.assertIn('line 1, in <module>', entries[2]['message'])
        self.assertEqual(entries[0]['nodeName'], 'tex1')

    def test_an_error_held_by_another_operator_says_which(self):
        """TD stores a bind error on whichever operator was cooking, and it
        outlives the bind's owner. nodePath stays the operator the error
        is about (the write-effect differ keys on it); heldBy names the
        operator to recook."""
        read = self.embody.op('envoy_read').module
        holder = self.sandbox.create(textDAT, 'holder')
        # a new operator under the dead one's name: still held, not its own
        reused = self.sandbox.create(textDAT, 'reused')
        raw = '\n'.join((
            f"{holder.path}:  {self._BIND} (/gone/bind_broken)",
            f"{holder.path}:  {self._BIND} ({reused.path})"))

        class _Stub:
            path = '/'

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertEqual([e['nodePath'] for e in entries],
                         ['/gone/bind_broken', reused.path])
        self.assertEqual([e['heldBy'] for e in entries], [holder.path] * 2)
        self.assertTrue(entries[0]['message'].startswith(holder.path))

    def test_a_second_error_under_one_holder_is_its_own_entry(self):
        """Only an operator's first error opens with its path. Two it holds
        for operators since deleted are two entries, each with heldBy."""
        read = self.embody.op('envoy_read').module
        holder = self.sandbox.create(textDAT, 'holder')
        raw = '\n'.join((
            f"{holder.path}:  {self._BIND} (/gone/first)",
            f"  {self._BIND} (/gone/second)"))

        class _Stub:
            path = '/'

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertEqual([e['nodePath'] for e in entries],
                         ['/gone/first', '/gone/second'])
        self.assertEqual([e.get('heldBy') for e in entries],
                         [holder.path] * 2)

    def test_an_error_on_its_own_operator_has_no_holder(self):
        read = self.embody.op('envoy_read').module
        tex = self.sandbox.create(textDAT, 'tex1')
        raw = f"{tex.path}:  Error: Not enough sources specified ({tex.path})"

        class _Stub:
            path = '/'

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertNotIn('heldBy', entries[0])

    def test_only_an_operator_path_ends_an_error(self):
        """An error's own text can end in a parenthesised file path or
        "(/ 0)": neither is the operator, and neither may split the error
        or be reported as one."""
        read = self.embody.op('envoy_read').module
        movie = self.sandbox.create(textDAT, 'movie1')
        raw = '\n'.join((
            f"{movie.path}:  Error: Failed to open file",
            "Could not open (/Users/me/clips/a.mov)",
            "me.digits (/ 0)",
            f"Codec not supported ({movie.path})"))

        class _Stub:
            path = '/'

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertEqual([e['nodePath'] for e in entries], [movie.path])
        self.assertIn('a.mov', entries[0]['message'])
        self.assertIn('Codec not supported', entries[0]['message'])

    def test_a_folder_path_inside_an_error_does_not_end_it(self):
        """"(/tmp/clips)" reads like an operator path. With more of the
        error to come, only an operator that exists ends it."""
        read = self.embody.op('envoy_read').module
        movie = self.sandbox.create(textDAT, 'movie1')
        raw = '\n'.join((
            f"{movie.path}:  Error: Failed to open folder",
            "Could not read (/tmp/clips)",
            f"Check the path ({movie.path})"))

        class _Stub:
            path = '/'

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertEqual([e['nodePath'] for e in entries], [movie.path])
        self.assertIn('(/tmp/clips)', entries[0]['message'])

    def test_an_error_cut_short_goes_to_the_operator_that_opens_it(self):
        """Lines no " (/op/path)" closed went to the operator asked about
        even when they opened with another one's path."""
        read = self.embody.op('envoy_read').module
        a = self.sandbox.create(textDAT, 'a1')
        b = self.sandbox.create(textDAT, 'b1')
        raw = '\n'.join((
            f"{a.path}:  Error: half a message",
            f"{b.path}:  Error: cut short too"))

        class _Stub:
            path = self.sandbox.path

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertEqual([e['nodePath'] for e in entries], [a.path, b.path])
        self.assertNotIn('heldBy', entries[0])

    def test_text_before_an_error_opens_is_not_glued_to_it(self):
        read = self.embody.op('envoy_read').module
        a = self.sandbox.create(textDAT, 'a1')
        raw = '\n'.join((
            "a line that names no operator",
            f"{a.path}:  Warning: thing ({a.path})"))

        class _Stub:
            path = self.sandbox.path

            def warnings(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'warnings', True)
        self.assertEqual([e['nodePath'] for e in entries],
                         [self.sandbox.path, a.path])
        self.assertEqual(entries[1]['message'], f"{a.path}:  Warning: thing")

    def test_an_error_that_names_no_operator_goes_to_the_one_asked_about(self):
        read = self.embody.op('envoy_read').module
        raw = '\n'.join(("Error: half a message", "and the rest of it"))

        class _Stub:
            path = self.sandbox.path

            def errors(self, recurse=True):
                return raw

        entries = read.cook_errors(_Stub(), 'errors', True)
        self.assertEqual([e['nodePath'] for e in entries], [self.sandbox.path])
        self.assertEqual(entries[0]['message'], raw)

    def test_a_broken_bind_reads_as_whole_errors(self):
        """The same through the tool, on a real broken bind."""
        comp = self.sandbox.create(baseCOMP, 'bind_host')
        geo = comp.create(geometryCOMP, 'bindy')
        geo.par.tx.bindExpr = "op('missing_src').par.tx"
        geo.cook(force=True)  # files the error on the geo itself
        try:
            result = self.envoy._get_op_errors(op_path=comp.path, recurse=True)
        finally:
            left = self.clearHeldErrors(geo.par.tx)
        self.assertTrue(result['errors'], 'the broken bind must be reported')
        for entry in result['errors']:
            self.assertFalse(entry['message'].startswith(','),
                             f'a split error: {entry}')
        self.assertEqual(left, [], 'the test leaves no error behind')

    # --- _exec_op_method ---

    def test_exec_op_method_cook(self):
        comp = self.sandbox.create(baseCOMP, 'method_test')
        result = self.envoy._exec_op_method(
            op_path=comp.path, method='cook', args=[], kwargs={'force': True})
        self.assertNotIn('error', result)

    def test_exec_op_method_nonexistent_method(self):
        comp = self.sandbox.create(baseCOMP, 'bad_method')
        result = self.envoy._exec_op_method(
            op_path=comp.path, method='nonExistentMethod123')
        self.assertDictHasKey(result, 'error')

    # --- _get_td_classes ---

    def test_get_td_classes(self):
        result = self.envoy._get_td_classes()
        self.assertDictHasKey(result, 'classes')
        self.assertGreater(len(result['classes']), 0)

    # --- _get_td_class_details ---

    def test_get_td_class_details_op(self):
        result = self.envoy._get_td_class_details(class_name='OP')
        self.assertDictHasKey(result, 'methods')

    def test_get_td_class_details_nonexistent(self):
        result = self.envoy._get_td_class_details(
            class_name='NonExistentClass12345')
        self.assertDictHasKey(result, 'error')

    # --- _get_module_help ---

    def test_get_module_help_td_attr(self):
        # Use 'OP' to test the hasattr(td, name) path - fast unlike 'td' (7s)
        result = self.envoy._get_module_help(module_name='OP')
        self.assertDictHasKey(result, 'helpText')
        self.assertIn('OP', result['helpText'])

    def test_get_module_help_tdu(self):
        result = self.envoy._get_module_help(module_name='td.tdu')
        self.assertDictHasKey(result, 'helpText')

    # --- _get_logs ---

    def test_get_logs_returns_entries(self):
        op.Embody.Log('test_get_logs marker', 'INFO')
        result = self.envoy._get_logs()
        self.assertDictHasKey(result, 'entries')
        self.assertIsInstance(result['entries'], list)
        self.assertDictHasKey(result, 'latest_id')
        self.assertDictHasKey(result, 'total_in_buffer')

    def test_get_logs_count_capped(self):
        result = self.envoy._get_logs(count=5)
        self.assertLessEqual(len(result['entries']), 5)

    def test_get_logs_level_filter(self):
        op.Embody.Log('an error for the filter test', 'ERROR')
        result = self.envoy._get_logs(level='ERROR')
        for e in result['entries']:
            self.assertEqual(e['level'], 'ERROR')

    def test_get_logs_since_id_returns_only_newer(self):
        op.Embody.Log('before the cursor', 'INFO')
        cursor = self.envoy._get_logs()['latest_id']
        op.Embody.Log('after the cursor', 'INFO')
        result = self.envoy._get_logs(since_id=cursor)
        for e in result['entries']:
            self.assertGreater(e['id'], cursor)
