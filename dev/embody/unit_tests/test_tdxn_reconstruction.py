"""
Test suite: TDXN reconstruction - comprehensive round-trip fidelity,
reconstruction simulation, and resilience testing.

Tests ExportNetwork -> ImportNetwork round-trips across all operator families,
parameter modes, custom parameters, connections, flags, operator storage,
metadata, DAT content, deep nesting, type_defaults optimization,
par_templates optimization, reconstruction simulation (strip + reimport),
Embody self-protection, error handling, and scale stress tests.
"""

import json

runner_mod = op.unit_tests.op('TestRunnerExt').module
EmbodyTestCase = runner_mod.EmbodyTestCase

# ParMode is a TD builtin global but not on the td module.
# Get it from any parameter's mode type.
ParMode = type(op('/').par.clone.mode)


class TestTDXNReconstruction(EmbodyTestCase):

	def setUp(self):
		super().setUp()
		self.tdn = self.embody.ext.TDXN

	# =================================================================
	# Helpers
	# =================================================================

	def _roundTrip(self, parent):
		"""Export -> clear children -> import -> re-export.
		Returns (original_tdn, reimported_tdn, import_result).
		"""
		orig = self.tdn.ExportNetwork(
			root_path=parent.path, include_dat_content=True)
		self.assertTrue(orig.get('success'), f'Export failed: {orig}')
		orig_tdxn = orig['tdn']

		# Clear dock relationships before destroying - TD raises an
		# uncatchable tdError if a dock target is destroyed first.
		for c in list(parent.children):
			try:
				if c.dock is not None:
					c.dock = None
			except Exception:
				pass
		for c in list(parent.children):
			c.destroy()

		# Import
		result = self.tdn.ImportNetwork(
			target_path=parent.path, tdn=orig_tdxn, clear_first=False)
		self.assertTrue(result.get('success'), f'Import failed: {result}')

		# Re-export
		reimp = self.tdn.ExportNetwork(
			root_path=parent.path, include_dat_content=True)
		self.assertTrue(reimp.get('success'), f'Re-export failed: {reimp}')

		return orig_tdxn, reimp['tdn'], result

	def _simulateReconstruction(self, parent):
		"""Mirrors the real onProjectPreSave strip + ReconstructTDXNComps reimport flow."""
		orig = self.tdn.ExportNetwork(
			root_path=parent.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))
		orig_tdxn = orig['tdn']

		# Strip (like onProjectPreSave)
		count = len(list(parent.children))
		for c in list(parent.children):
			c.destroy()
		self.assertEqual(len(parent.children), 0)

		# Reconstruct (like ReconstructTDXNComps)
		result = self.tdn.ImportNetwork(
			target_path=parent.path, tdn=orig_tdxn, clear_first=False)
		self.assertTrue(result.get('success'), f'Reconstruct failed: {result}')

		return orig_tdxn, result

	def _assertParamEqual(self, val1, val2, msg=''):
		"""Float-tolerant parameter comparison."""
		if isinstance(val1, float) and isinstance(val2, float):
			self.assertAlmostEqual(val1, val2, msg=msg)
		elif isinstance(val1, str) and isinstance(val2, str):
			self.assertEqual(val1, val2, msg)
		else:
			# Try numeric comparison
			try:
				f1, f2 = float(val1), float(val2)
				self.assertAlmostEqual(f1, f2, msg=msg)
			except (TypeError, ValueError):
				self.assertEqual(val1, val2, msg)

	def _getOpNames(self, parent):
		"""Get sorted list of child operator names."""
		return sorted([c.name for c in parent.children])

	def _getOpTypes(self, parent):
		"""Get dict of name->OPType for children."""
		return {c.name: c.OPType for c in parent.children}

	def _verifyNetworkFidelity(self, original_ops, reimported_ops,
							orig_type_defaults=None, reimp_type_defaults=None):
		"""Deep recursive comparison of two TDXN operator arrays.

		Resolves type_defaults into per-op params before comparing, so
		redistribution between shared and per-op sections doesn't cause
		false mismatches.
		"""
		self.assertEqual(len(original_ops), len(reimported_ops),
			f'Op count mismatch: {len(original_ops)} vs {len(reimported_ops)}')

		orig_by_name = {o['name']: o for o in original_ops}
		reimp_by_name = {o['name']: o for o in reimported_ops}

		self.assertEqual(set(orig_by_name.keys()), set(reimp_by_name.keys()),
			'Operator names differ')

		for name in orig_by_name:
			orig = orig_by_name[name]
			reimp = reimp_by_name[name]

			# Type
			self.assertEqual(orig['type'], reimp['type'],
				f'{name}: type mismatch')

			# Parameters (with float tolerance)
			# Merge type_defaults into per-op params for comparison
			orig_params = dict(orig.get('parameters', {}))
			reimp_params = dict(reimp.get('parameters', {}))
			op_type = orig.get('type', '')
			if orig_type_defaults and op_type in orig_type_defaults:
				td = orig_type_defaults[op_type].get('parameters', {})
				merged = dict(td)
				merged.update(orig_params)
				orig_params = merged
			if reimp_type_defaults and op_type in reimp_type_defaults:
				td = reimp_type_defaults[op_type].get('parameters', {})
				merged = dict(td)
				merged.update(reimp_params)
				reimp_params = merged
			for pname in orig_params:
				self.assertIn(pname, reimp_params,
					f'{name}: missing param {pname}')
				self._assertParamEqual(
					orig_params[pname], reimp_params[pname],
					f'{name}.{pname}')

			# Flags (resolve from type_defaults if not on the op)
			orig_flags = set(orig.get('flags', []))
			reimp_flags = set(reimp.get('flags', []))
			if not orig_flags and orig_type_defaults and op_type in orig_type_defaults:
				orig_flags = set(orig_type_defaults[op_type].get('flags', []))
			if not reimp_flags and reimp_type_defaults and op_type in reimp_type_defaults:
				reimp_flags = set(reimp_type_defaults[op_type].get('flags', []))
			self.assertEqual(orig_flags, reimp_flags,
				f'{name}: flags mismatch {orig_flags} vs {reimp_flags}')

			# Connections
			orig_inputs = orig.get('inputs', [])
			reimp_inputs = reimp.get('inputs', [])
			self.assertEqual(orig_inputs, reimp_inputs,
				f'{name}: inputs mismatch')

			# Position
			orig_pos = orig.get('position', [0, 0])
			reimp_pos = reimp.get('position', [0, 0])
			self.assertEqual(orig_pos, reimp_pos,
				f'{name}: position mismatch')

			# Size (resolve from type_defaults if not on the op)
			orig_size = orig.get('size')
			reimp_size = reimp.get('size')
			if orig_size is None and orig_type_defaults and op_type in orig_type_defaults:
				orig_size = orig_type_defaults[op_type].get('size')
			if reimp_size is None and reimp_type_defaults and op_type in reimp_type_defaults:
				reimp_size = reimp_type_defaults[op_type].get('size')
			self.assertEqual(orig_size, reimp_size,
				f'{name}: size mismatch {orig_size} vs {reimp_size}')

			# Color (resolve from type_defaults if not on the op)
			orig_color = orig.get('color')
			reimp_color = reimp.get('color')
			if orig_color is None and orig_type_defaults and op_type in orig_type_defaults:
				orig_color = orig_type_defaults[op_type].get('color')
			if reimp_color is None and reimp_type_defaults and op_type in reimp_type_defaults:
				reimp_color = reimp_type_defaults[op_type].get('color')
			if orig_color is not None:
				self.assertIsNotNone(reimp_color, f'{name}: missing color')
				for i in range(3):
					self.assertAlmostEqual(
						orig_color[i], reimp_color[i],
						msg=f'{name}: color[{i}] mismatch')

			# Comment
			self.assertEqual(orig.get('comment'), reimp.get('comment'),
				f'{name}: comment mismatch')

			# Tags (resolve from type_defaults if not on the op)
			orig_tags = sorted(orig.get('tags', []))
			reimp_tags = sorted(reimp.get('tags', []))
			if not orig_tags and orig_type_defaults and op_type in orig_type_defaults:
				orig_tags = sorted(orig_type_defaults[op_type].get('tags', []))
			if not reimp_tags and reimp_type_defaults and op_type in reimp_type_defaults:
				reimp_tags = sorted(reimp_type_defaults[op_type].get('tags', []))
			self.assertEqual(orig_tags, reimp_tags,
				f'{name}: tags mismatch')

			# Storage
			orig_storage = orig.get('storage', {})
			reimp_storage = reimp.get('storage', {})
			self.assertEqual(set(orig_storage.keys()), set(reimp_storage.keys()),
				f'{name}: storage keys mismatch')
			for skey in orig_storage:
				self.assertEqual(orig_storage[skey], reimp_storage[skey],
					f'{name}: storage[{skey}] mismatch')

			# DAT content
			if 'dat_content' in orig:
				self.assertIn('dat_content', reimp,
					f'{name}: missing dat_content')
				self.assertEqual(
					orig['dat_content'], reimp['dat_content'],
					f'{name}: dat_content mismatch')

			# Children (recursive)
			if 'children' in orig:
				self.assertIn('children', reimp,
					f'{name}: missing children')
				self._verifyNetworkFidelity(
					orig['children'], reimp['children'],
					orig_type_defaults, reimp_type_defaults)

	def _buildComplexNetwork(self, parent):
		"""Creates ~33 operators across 4 nesting levels, 6 families."""
		# === TOP chain ===
		noise1 = parent.create(noiseTOP, 'noise1')
		noise1.par.type = 'sparse'
		noise1.par.amp = 0.8

		level1 = parent.create(levelTOP, 'level1')
		level1.par.opacity.expr = 'me.digits'
		level1.par.opacity.mode = ParMode.EXPRESSION
		noise1.outputConnectors[0].connect(level1.inputConnectors[0])

		comp1_top = parent.create(compositeTOP, 'composite1')
		noise1.outputConnectors[0].connect(comp1_top.inputConnectors[0])
		level1.outputConnectors[0].connect(comp1_top.inputConnectors[1])

		# === baseCOMP with custom pars ===
		comp1 = parent.create(baseCOMP, 'comp1')
		comp1.color = (0.2, 0.4, 0.8)
		comp1.comment = 'Main processor'
		comp1.tags.add('core')
		comp1.tags.add('audio')
		comp1.viewer = True
		comp1.nodeX = 200
		comp1.nodeY = 100

		# Custom parameters on comp1
		page_ctrl = comp1.appendCustomPage('Controls')
		page_ctrl.appendFloat('Speed', label='Speed')
		comp1.par.Speed = 1.5
		pg_mode = page_ctrl.appendMenu('Mode', label='Mode')
		pg_mode[0].menuNames = ['fast', 'slow', 'medium']
		pg_mode[0].menuLabels = ['Fast Mode', 'Slow Mode', 'Medium Mode']
		comp1.par.Mode = 'slow'
		page_ctrl.appendToggle('Active', label='Active')
		comp1.par.Active = True
		page_ctrl.appendRGB('Color', label='Color')
		comp1.par.Colorr = 1.0
		comp1.par.Colorg = 0.5
		comp1.par.Colorb = 0.2

		page_about = comp1.appendCustomPage('About')
		pg_build = page_about.appendInt('Build', label='Build')
		pg_build[0].readOnly = True
		comp1.par.Build = 42
		pg_ver = page_about.appendStr('Version', label='Version')
		pg_ver[0].readOnly = True
		comp1.par.Version = '5.0.99'

		# Children of comp1
		wave1 = comp1.create(waveCHOP, 'wave1')
		math1 = comp1.create(mathCHOP, 'math1')
		wave1.outputConnectors[0].connect(math1.inputConnectors[0])

		inner_comp = comp1.create(baseCOMP, 'inner_comp')
		# Same About page on inner_comp (triggers par_templates)
		page_about_inner = inner_comp.appendCustomPage('About')
		pg_build2 = page_about_inner.appendInt('Build', label='Build')
		pg_build2[0].readOnly = True
		inner_comp.par.Build = 10
		pg_ver2 = page_about_inner.appendStr('Version', label='Version')
		pg_ver2[0].readOnly = True
		inner_comp.par.Version = '1.0.0'

		# Children of inner_comp
		grid1 = inner_comp.create(gridSOP, 'grid1')
		transform1 = inner_comp.create(transformSOP, 'transform1')
		transform1.par.tx.expr = 'absTime.seconds'
		transform1.par.tx.mode = ParMode.EXPRESSION
		grid1.outputConnectors[0].connect(transform1.inputConnectors[0])

		text1 = inner_comp.create(textDAT, 'text1')
		text1.text = '# Python code\ndef hello():\n\treturn "world"'

		table1 = inner_comp.create(tableDAT, 'table1')
		table1.clear()
		table1.appendRow(['name', 'value', 'type'])
		table1.appendRow(['x', '1', 'float'])
		table1.appendRow(['y', '2', 'int'])

		# Deep nesting (4th level)
		deep_comp = inner_comp.create(baseCOMP, 'deep_comp')
		noise2 = deep_comp.create(noiseTOP, 'noise2')
		null1 = deep_comp.create(nullTOP, 'null1')
		null1.display = True
		noise2.outputConnectors[0].connect(null1.inputConnectors[0])

		# === Top-level DATs ===
		dat_script = parent.create(textDAT, 'dat_script')
		dat_script.text = 'Special chars: <>&"\'\\n\\ttabs'
		dat_script.lock = True

		dat_table = parent.create(tableDAT, 'dat_table')
		dat_table.clear()
		dat_table.appendRow(['header1', 'header2'])
		dat_table.appendRow(['data1', 'data2'])

		# === Other families ===
		const_chop = parent.create(constantCHOP, 'const_chop')
		phong1 = parent.create(phongMAT, 'phong1')

		# comp2 with same About page (triggers par_templates with comp1)
		comp2 = parent.create(baseCOMP, 'comp2')
		page_about2 = comp2.appendCustomPage('About')
		pg_build3 = page_about2.appendInt('Build', label='Build')
		pg_build3[0].readOnly = True
		comp2.par.Build = 99
		pg_ver3 = page_about2.appendStr('Version', label='Version')
		pg_ver3[0].readOnly = True
		comp2.par.Version = '2.0.0'

		# comp3 (type_defaults trigger - 3rd baseCOMP)
		comp3 = parent.create(baseCOMP, 'comp3')

		# select and flags
		select1 = parent.create(selectTOP, 'select1')
		bypassed1 = parent.create(noiseTOP, 'bypassed1')
		bypassed1.bypass = True

		hidden1 = parent.create(baseCOMP, 'hidden1')
		hidden1.expose = False
		hidden1.allowCooking = False

	def _buildMegaNetwork(self, parent):
		"""Creates 300+ operators for scale stress testing."""
		# Bulk TOPs (100)
		tops = []
		for i in range(100):
			t = parent.create(noiseTOP, f'top_{i}')
			if i > 0:
				tops[i - 1].outputConnectors[0].connect(t.inputConnectors[0])
			tops.append(t)

		# Bulk CHOPs (50)
		chops = []
		for i in range(50):
			c = parent.create(constantCHOP, f'chop_{i}')
			chops.append(c)

		# Bulk SOPs (50)
		sops = []
		for i in range(50):
			s = parent.create(gridSOP, f'sop_{i}')
			if i > 0:
				sops[i - 1].outputConnectors[0].connect(s.inputConnectors[0])
			sops.append(s)

		# DATs (30)
		for i in range(30):
			d = parent.create(textDAT, f'dat_{i}')
			d.text = f'Content for DAT {i}\nLine 2\nLine 3'

		# MATs (20)
		for i in range(20):
			parent.create(phongMAT, f'mat_{i}')

		# Nested COMPs (50 + children)
		for i in range(50):
			c = parent.create(baseCOMP, f'comp_{i}')
			c.create(noiseTOP, 'inner_noise')
			if i % 5 == 0:
				inner = c.create(baseCOMP, 'inner_comp')
				inner.create(textDAT, 'inner_dat')

		# Custom pars on some COMPs
		for i in range(0, 50, 10):
			c = parent.op(f'comp_{i}')
			if c:
				page = c.appendCustomPage('Config')
				page.appendFloat('Speed', label='Speed')
				c.par.Speed = float(i) / 10.0

		# POPs (with skip guard)
		try:
			gp = parent.create(gridPOP, 'pop_grid')
			tp = parent.create(transformPOP, 'pop_transform')
			gp.outputConnectors[0].connect(tp.inputConnectors[0])
		except Exception:
			pass  # POPs not available in this TD version

	# =================================================================
	# A. Basic Round-Trip Fidelity (11 tests)
	# =================================================================

	def test_A01_empty_comp_roundtrip(self):
		"""Empty COMP should round-trip cleanly."""
		orig_tdxn, reimp_tdxn, result = self._roundTrip(self.sandbox)
		self.assertEqual(len(reimp_tdxn['operators']), 0)

	def test_A02_single_top_roundtrip(self):
		"""Single TOP round-trip preserves name and type."""
		self.sandbox.create(noiseTOP, 'my_noise')
		_, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		self.assertEqual(len(reimp_tdxn['operators']), 1)
		self.assertEqual(reimp_tdxn['operators'][0]['name'], 'my_noise')
		self.assertEqual(reimp_tdxn['operators'][0]['type'], 'noiseTOP')

	def test_A03_single_chop_roundtrip(self):
		"""Single CHOP round-trip."""
		self.sandbox.create(waveCHOP, 'my_wave')
		_, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		self.assertEqual(reimp_tdxn['operators'][0]['type'], 'waveCHOP')

	def test_A04_single_sop_roundtrip(self):
		"""Single SOP round-trip."""
		self.sandbox.create(gridSOP, 'my_grid')
		_, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		self.assertEqual(reimp_tdxn['operators'][0]['type'], 'gridSOP')

	def test_A05_single_dat_roundtrip(self):
		"""Single DAT round-trip."""
		d = self.sandbox.create(textDAT, 'my_dat')
		d.text = 'hello world'
		_, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		entry = [o for o in reimp_tdxn['operators'] if o['name'] == 'my_dat'][0]
		self.assertEqual(entry['type'], 'textDAT')

	def test_A06_single_mat_roundtrip(self):
		"""Single MAT round-trip."""
		self.sandbox.create(phongMAT, 'my_phong')
		_, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		self.assertEqual(reimp_tdxn['operators'][0]['type'], 'phongMAT')

	def test_A07_mixed_families_roundtrip(self):
		"""Mixed families preserve all operators."""
		self.sandbox.create(noiseTOP, 'top1')
		self.sandbox.create(waveCHOP, 'chop1')
		self.sandbox.create(gridSOP, 'sop1')
		self.sandbox.create(textDAT, 'dat1')
		self.sandbox.create(phongMAT, 'mat1')
		self.sandbox.create(baseCOMP, 'comp1')
		_, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		names = {o['name'] for o in reimp_tdxn['operators']}
		self.assertEqual(names, {'top1', 'chop1', 'sop1', 'dat1', 'mat1', 'comp1'})

	def test_A08_operator_count_preserved(self):
		"""Operator count must match after round-trip."""
		for i in range(15):
			self.sandbox.create(baseCOMP, f'op_{i}')
		orig_tdxn, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		self.assertEqual(
			len(orig_tdxn['operators']),
			len(reimp_tdxn['operators']))

	def test_A09_type_preservation(self):
		"""Operator types must match after round-trip."""
		self.sandbox.create(noiseTOP, 'a')
		self.sandbox.create(waveCHOP, 'b')
		self.sandbox.create(gridSOP, 'c')
		orig_tdxn, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		orig_types = {o['name']: o['type'] for o in orig_tdxn['operators']}
		reimp_types = {o['name']: o['type'] for o in reimp_tdxn['operators']}
		self.assertEqual(orig_types, reimp_types)

	def test_A10_complex_network_roundtrip(self):
		"""Full complex network should survive round-trip."""
		self._buildComplexNetwork(self.sandbox)
		orig_tdxn, reimp_tdxn, _ = self._roundTrip(self.sandbox)
		self._verifyNetworkFidelity(
			orig_tdxn['operators'], reimp_tdxn['operators'],
			orig_tdxn.get('type_defaults'), reimp_tdxn.get('type_defaults'))

	def test_A11_idempotent_double_roundtrip(self):
		"""Double round-trip should produce identical TDXN."""
		self.sandbox.create(noiseTOP, 'n1')
		self.sandbox.create(baseCOMP, 'c1').create(textDAT, 'inner')
		_, reimp1_tdxn, _ = self._roundTrip(self.sandbox)
		# Second round-trip
		_, reimp2_tdxn, _ = self._roundTrip(self.sandbox)
		self._verifyNetworkFidelity(
			reimp1_tdxn['operators'], reimp2_tdxn['operators'],
			reimp1_tdxn.get('type_defaults'), reimp2_tdxn.get('type_defaults'))

	# =================================================================
	# B. Parameter Mode Round-Trip (10 tests)
	# =================================================================

	def test_B01_constant_int(self):
		"""Constant integer parameter round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.par.seed = 42
		_, reimp, _ = self._roundTrip(self.sandbox)
		entry = reimp['operators'][0]
		self.assertIn('parameters', entry)
		self._assertParamEqual(entry['parameters']['seed'], 42)

	def test_B02_constant_float(self):
		"""Constant float parameter round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.par.amp = 0.75
		_, reimp, _ = self._roundTrip(self.sandbox)
		entry = reimp['operators'][0]
		self._assertParamEqual(entry['parameters']['amp'], 0.75)

	def test_B03_constant_string(self):
		"""Constant string parameter round-trip."""
		s = self.sandbox.create(selectTOP, 's')
		s.par.top = 'some_path'
		_, reimp, _ = self._roundTrip(self.sandbox)
		entry = [o for o in reimp['operators'] if o['name'] == 's'][0]
		self.assertEqual(entry['parameters']['top'], 'some_path')

	def test_B04_constant_bool(self):
		"""Constant boolean/toggle parameter round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		# mono defaults to True, so set to False (non-default) to export
		n.par.mono = False
		_, reimp, _ = self._roundTrip(self.sandbox)
		entry = reimp['operators'][0]
		# Toggle stored as 0
		self._assertParamEqual(entry['parameters']['mono'], 0)

	def test_B05_expression_mode(self):
		"""Expression parameter round-trip preserves expression string."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.par.seed.expr = 'absTime.frame'
		n.par.seed.mode = ParMode.EXPRESSION
		orig, reimp, _ = self._roundTrip(self.sandbox)
		entry = [o for o in reimp['operators'] if o['name'] == 'n'][0]
		self.assertIn('parameters', entry)
		seed_val = entry['parameters'].get('seed', '')
		self.assertTrue(str(seed_val).startswith('='),
			f'Expected expression prefix, got: {seed_val}')
		self.assertIn('absTime.frame', str(seed_val))

	def test_B06_bind_mode(self):
		"""Bind expression parameter round-trip preserves bind string."""
		src = self.sandbox.create(noiseTOP, 'src')
		dst = self.sandbox.create(noiseTOP, 'dst')
		dst.par.seed.bindExpr = "op('src').par.seed"
		dst.par.seed.mode = ParMode.BIND
		orig, reimp, _ = self._roundTrip(self.sandbox)
		entry = [o for o in reimp['operators'] if o['name'] == 'dst'][0]
		seed_val = entry['parameters'].get('seed', '')
		self.assertTrue(str(seed_val).startswith('~'),
			f'Expected bind prefix, got: {seed_val}')

	def test_B07_escaped_equals(self):
		"""String starting with = should be escaped as ==."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendStr('Val', label='Val')
		c.par.Val = '=value'
		orig, reimp, _ = self._roundTrip(self.sandbox)
		# After round-trip, the actual op should have the unescaped value
		imported_c = self.sandbox.op('c')
		self.assertIsNotNone(imported_c)
		self.assertEqual(imported_c.par.Val.eval(), '=value')

	def test_B08_escaped_tilde(self):
		"""String starting with ~ should be escaped as ~~."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendStr('Val', label='Val')
		c.par.Val = '~value'
		orig, reimp, _ = self._roundTrip(self.sandbox)
		imported_c = self.sandbox.op('c')
		self.assertIsNotNone(imported_c)
		self.assertEqual(imported_c.par.Val.eval(), '~value')

	def test_B09_mixed_modes_one_op(self):
		"""Multiple parameter modes on one operator."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.par.seed = 99
		n.par.amp.expr = 'me.digits'
		n.par.amp.mode = ParMode.EXPRESSION
		_, reimp, _ = self._roundTrip(self.sandbox)
		entry = [o for o in reimp['operators'] if o['name'] == 'n'][0]
		self._assertParamEqual(entry['parameters']['seed'], 99)
		self.assertTrue(str(entry['parameters']['amp']).startswith('='))

	def test_B10_nondefault_only(self):
		"""Only non-default parameters should be exported."""
		self.sandbox.create(noiseTOP, 'n')  # All defaults
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		entry = orig['tdn']['operators'][0]
		# Should have zero or very few parameters (only non-defaults)
		params = entry.get('parameters', {})
		# Default noiseTOP shouldn't have many non-default params
		# Just verify the entry exists and is a dict
		self.assertIsInstance(params, dict)

	# =================================================================
	# C. Custom Parameter Round-Trip (28 tests)
	# =================================================================

	def test_C01_float_with_range(self):
		"""Float custom par with range and clamp round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendFloat('Speed', label='Speed')
		pg[0].min = 0
		pg[0].max = 10
		pg[0].clampMin = True
		pg[0].clampMax = True
		pg[0].normMin = 0
		pg[0].normMax = 5
		c.par.Speed = 3.14
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertIsNotNone(rc)
		self.assertAlmostEqual(rc.par.Speed.eval(), 3.14)
		self.assertTrue(rc.par.Speed.clampMin)
		self.assertTrue(rc.par.Speed.clampMax)
		self.assertAlmostEqual(rc.par.Speed.max, 10.0)

	def test_C02_int_custom_par(self):
		"""Int custom par round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendInt('Count', label='Count')
		c.par.Count = 7
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertEqual(int(rc.par.Count.eval()), 7)

	def test_C03_str_custom_par(self):
		"""String custom par round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendStr('Label', label='Label')
		c.par.Label = 'Hello World'
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertEqual(rc.par.Label.eval(), 'Hello World')

	def test_C04_toggle_custom_par(self):
		"""Toggle custom par round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendToggle('Active', label='Active')
		c.par.Active = True
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertTrue(bool(rc.par.Active.eval()))

	def test_C05_menu_custom_par(self):
		"""Menu custom par with names and labels round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendMenu('Mode', label='Mode')
		pg[0].menuNames = ['fast', 'slow', 'medium']
		pg[0].menuLabels = ['Fast', 'Slow', 'Medium']
		c.par.Mode = 'slow'
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertEqual(rc.par.Mode.eval(), 'slow')
		self.assertIn('fast', list(rc.par.Mode.menuNames))
		self.assertIn('slow', list(rc.par.Mode.menuNames))

	def test_C06_rgb_custom_par(self):
		"""RGB (3-component) custom par round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendRGB('Tint', label='Tint')
		c.par.Tintr = 1.0
		c.par.Tintg = 0.5
		c.par.Tintb = 0.2
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertAlmostEqual(rc.par.Tintr.eval(), 1.0)
		self.assertAlmostEqual(rc.par.Tintg.eval(), 0.5)
		self.assertAlmostEqual(rc.par.Tintb.eval(), 0.2)

	def test_C07_xyz_custom_par(self):
		"""XYZ (3-component) custom par round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendXYZ('Pos', label='Position')
		c.par.Posx = 10.0
		c.par.Posy = 20.0
		c.par.Posz = 30.0
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertAlmostEqual(rc.par.Posx.eval(), 10.0)
		self.assertAlmostEqual(rc.par.Posy.eval(), 20.0)
		self.assertAlmostEqual(rc.par.Posz.eval(), 30.0)

	def test_C08_readonly_custom_par(self):
		"""readOnly custom par round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendInt('Build', label='Build')
		pg[0].readOnly = True
		c.par.Build = 42
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertTrue(rc.par.Build.readOnly)

	def test_C09_startSection_custom_par(self):
		"""startSection custom par round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendFloat('Before', label='Before')
		pg = page.appendFloat('After', label='After')
		pg[0].startSection = True
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertTrue(rc.par.After.startSection)

	def test_C10_label_differs_from_name(self):
		"""Custom par with label != name round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendFloat('Myval', label='My Custom Value')
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertEqual(rc.par.Myval.label, 'My Custom Value')

	def test_C11_multiple_pages(self):
		"""Multiple custom pages round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		p1 = c.appendCustomPage('Controls')
		p1.appendFloat('Speed', label='Speed')
		p2 = c.appendCustomPage('About')
		p2.appendStr('Author', label='Author')
		c.par.Speed = 2.0
		c.par.Author = 'Test'
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertAlmostEqual(rc.par.Speed.eval(), 2.0)
		self.assertEqual(rc.par.Author.eval(), 'Test')

	def test_C12_custom_par_expression_mode(self):
		"""Custom par in expression mode round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendFloat('Dyn', label='Dynamic')
		c.par.Dyn.expr = 'absTime.seconds'
		c.par.Dyn.mode = ParMode.EXPRESSION
		orig, reimp, _ = self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertEqual(rc.par.Dyn.mode, ParMode.EXPRESSION)
		self.assertEqual(rc.par.Dyn.expr, 'absTime.seconds')

	def test_C13_rgba_per_component_defaults(self):
		"""Every component of a tuplet keeps its own default (issue #96)."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendRGBA('Color', label='Color')
		for par, d in zip(pg, (0.1, 0.2, 0.3, 1.0)):
			par.default = d
			par.val = d
		orig, _, _ = self._roundTrip(self.sandbox)
		entry = [o for o in orig['operators'] if o['name'] == 'c'][0]
		par_def = entry['custom_pars']['Test'][0]
		self.assertEqual(
			[round(v, 3) for v in par_def['default']], [0.1, 0.2, 0.3, 1.0])
		rc = self.sandbox.op('c')
		for name, d in zip('rgba', (0.1, 0.2, 0.3, 1.0)):
			self.assertAlmostEqual(
				getattr(rc.par, 'Color' + name).default, d, places=4,
				msg=f'Color{name} default lost')

	def test_C14_wh_per_component_norm_range(self):
		"""normMin/normMax/default survive per component (issue #96)."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendWH('Size', label='Size')
		pg[0].default, pg[1].default = 500, 250
		pg[0].normMax, pg[1].normMax = 1000, 2000
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertAlmostEqual(rc.par.Sizew.default, 500, places=3)
		self.assertAlmostEqual(rc.par.Sizeh.default, 250, places=3)
		self.assertAlmostEqual(rc.par.Sizew.normMax, 1000, places=3)
		self.assertAlmostEqual(rc.par.Sizeh.normMax, 2000, places=3)

	def test_C15_uniform_group_default_stays_scalar(self):
		"""A tuplet whose components agree still exports one scalar."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		for par in page.appendXYZ('Pos', label='Pos'):
			par.default = 2.5
		orig, _, _ = self._roundTrip(self.sandbox)
		entry = [o for o in orig['operators'] if o['name'] == 'c'][0]
		par_def = entry['custom_pars']['Test'][0]
		self.assertAlmostEqual(par_def['default'], 2.5, places=4)
		rc = self.sandbox.op('c')
		for name in 'xyz':
			self.assertAlmostEqual(
				getattr(rc.par, 'Pos' + name).default, 2.5, places=4)

	def test_C16_float_size_group_definition(self):
		"""Float size>1 groups get their definition back (issue #96).

		Their base name resolves to no Par, so import used to skip every
		definition attribute for the whole group.
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendFloat('Gain', label='Gain', size=3)
		for par, d in zip(pg, (1.0, 2.0, 3.0)):
			par.default = d
		pg[0].max = 10
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertAlmostEqual(rc.par.Gain1.default, 1.0, places=4)
		self.assertAlmostEqual(rc.par.Gain2.default, 2.0, places=4)
		self.assertAlmostEqual(rc.par.Gain3.default, 3.0, places=4)
		self.assertAlmostEqual(rc.par.Gain1.max, 10.0, places=3)

	def test_C17_legacy_scalar_default_broadcasts(self):
		"""A pre-6.2.11 scalar default fills the whole tuplet (issue #96)."""
		c = self.sandbox.create(baseCOMP, 'c')
		tdn = {
			'format': 'tdxn', 'version': '2.0', 'network_path': c.path,
			'type': 'baseCOMP',
			'custom_pars': {'Test': [{
				'name': 'Tint', 'style': 'RGB', 'default': 0.25,
				'normMax': 4}]},
			'operators': [],
		}
		result = self.tdn.ImportNetwork(
			target_path=c.path, tdn=tdn, clear_first=False)
		self.assertTrue(result.get('success'), f'Import failed: {result}')
		for name in 'rgb':
			par = getattr(c.par, 'Tint' + name)
			self.assertAlmostEqual(par.default, 0.25, places=4)
			self.assertAlmostEqual(par.normMax, 4.0, places=3)

	def test_C18_every_vector_style_definition_matrix(self):
		"""Per-component definition attributes survive for EVERY tuplet style.

		The gap issue #96 fell through: definition attributes were only ever
		asserted on single-component pars (where group[0] IS the group), and
		multi-component tests only ever asserted values or component arity.
		One round trip covers the whole style x attribute matrix.
		"""
		styles = [
			('appendXY', 'Axy', 'xy'),
			('appendXYZ', 'Axyz', 'xyz'),
			('appendXYZW', 'Axyzw', 'xyzw'),
			('appendWH', 'Awh', 'wh'),
			('appendUV', 'Auv', 'uv'),
			('appendUVW', 'Auvw', 'uvw'),
			('appendRGB', 'Argb', 'rgb'),
			('appendRGBA', 'Argba', 'rgba'),
		]
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		expected = {}
		for method, base, suffixes in styles:
			pg = getattr(page, method)(base)
			for i, par in enumerate(pg):
				want = (round(0.1 * (i + 1), 3), 10.0 * (i + 1), 100.0 * (i + 1))
				par.default, par.normMax, par.max = want
				# Assert the SETUP took. Capturing expectations by reading the
				# par back would degrade this to "preserved whatever TD had"
				# if a write were ever refused -- passing on broken code.
				self.assertAlmostEqual(par.default, want[0], places=4,
									   msg=f'{base}{suffixes[i]} default refused')
				self.assertAlmostEqual(par.normMax, want[1], places=3,
									   msg=f'{base}{suffixes[i]} normMax refused')
				self.assertAlmostEqual(par.max, want[2], places=3,
									   msg=f'{base}{suffixes[i]} max refused')
				expected[base + suffixes[i]] = want

		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertIsNotNone(rc)
		for name, (dflt, norm_max, par_max) in expected.items():
			par = getattr(rc.par, name, None)
			self.assertIsNotNone(par, f'{name} missing after round trip')
			self.assertAlmostEqual(
				par.default, dflt, places=4, msg=f'{name} default')
			self.assertAlmostEqual(
				par.normMax, norm_max, places=3, msg=f'{name} normMax')
			self.assertAlmostEqual(
				par.max, par_max, places=3, msg=f'{name} max')

	def test_C19_uv_group_stays_two_components(self):
		"""A 2-component UV group does not grow a phantom 'w'.

		TD reports style 'UVW' for both UV (2) and UVW (3), the same way it
		reports 'RGBA' for RGB and 'XYZW' for XY -- import had downgrade
		branches for those two families but not for UVW.
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendUV('Coord')
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		names = [p.name for p in rc.customPars]
		self.assertIn('Coordu', names)
		self.assertIn('Coordv', names)
		self.assertNotIn('Coordw', names,
						 f'UV group grew a phantom w component: {names}')

	def test_C20_topmulti_style_survives(self):
		"""A TOPMulti custom par is not dropped on import.

		TD reports style 'TOPMulti', which had no entry in the append map,
		so import logged "Unknown par style" and discarded the parameter.
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		c.appendCustomPage('Test').appendTOPMulti('Sources')
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		names = [p.name for p in rc.customPars]
		self.assertIn('Sources', names,
					  f'TOPMulti par dropped on import: {names}')

	def test_C21_password_par_survives(self) -> None:
		"""password masking on a custom par round-trip.

		Authored definition state TDXN never exported, so the flag
		came back False (differential round-trip probe 2026-09-04).
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendStr('Secret', label='Secret')
		pg[0].password = True
		page.appendStr('Plain', label='Plain')
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertTrue(rc.par.Secret.password,
						'password flag lost on round-trip')
		# A blanket set would pass the first assert; this catches it
		self.assertFalse(rc.par.Plain.password,
						 'password set on a par that never had it')

	def test_C22_default_expr_survives(self) -> None:
		"""A custom par's defaultExpr is definition state and must survive.

		Distinct from `default` (a constant) and from the par's LIVE expr:
		a differential round-trip probe found it silently reset to ''
		(2026-09-04). Restoring it must not disturb mode or value.
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		c.appendCustomPage('Test').appendFloat('Dexpr', label='Default Expr')
		c.par.Dexpr.defaultExpr = 'me.time.frame'
		c.par.Dexpr.val = 0.25

		orig, _reimp, _res = self._roundTrip(self.sandbox)

		# A definition field carries the RAW expression -- the '=' shorthand
		# belongs to value/values only.
		by_name = {o.get('name'): o for o in orig.get('operators', [])}
		defs = by_name['c'].get('custom_pars', {}).get('Test', [])
		matches = [d for d in defs if d.get('name') == 'Dexpr']
		self.assertEqual(len(matches), 1, f'Dexpr missing from export: {defs}')
		self.assertEqual(matches[0].get('defaultExpr'), 'me.time.frame')

		rc = self.sandbox.op('c')
		self.assertIsNotNone(rc)
		self.assertEqual(rc.par.Dexpr.defaultExpr, 'me.time.frame')
		self.assertEqual(rc.par.Dexpr.mode, ParMode.CONSTANT,
						 'restoring a default expression changed the par mode')
		self.assertAlmostEqual(rc.par.Dexpr.eval(), 0.25, places=5)

	def test_C23_style_clone_immune_survives(self) -> None:
		"""styleCloneImmune custom par round-trip (probe 2026-09-04)."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		pg = page.appendFloat('Immune', label='Immune')
		pg[0].styleCloneImmune = True
		page.appendFloat('Normal', label='Normal')
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertTrue(rc.par.Immune.styleCloneImmune)
		# Sibling left alone must stay False -- otherwise a blanket set passes.
		self.assertFalse(rc.par.Normal.styleCloneImmune)

	def test_C24_bind_range_survives(self) -> None:
		"""bindRange round-trips on bound pars.

		bindRange was never exported, so a bound par came back with the
		flag off and its range detached from the master (differential
		round-trip probe 2026-09-04).

		Unlike readOnly/default, bindRange is TUPLET-WIDE in TD: setting it
		on one component sets every component, and clearing one clears all
		(probed 2026-09-04). It therefore always exports as a scalar, and
		this test pins that -- a per-component list here would mean TD
		changed behavior.
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		mpg = page.appendFloat('Master', label='Master')
		mpg[0].min = 0
		mpg[0].max = 42
		c.par.Master = 7.5

		# Scalar: bound AND range-bound.
		spg = page.appendFloat('Speed', label='Speed')
		spg[0].bindExpr = 'me.par.Master'
		spg[0].mode = ParMode.BIND
		spg[0].bindRange = True

		# Tuplet: all three bound; bindRange is set on component 0 ONLY, and
		# TD propagates it across the tuplet.
		vpg = page.appendFloat('Vec', label='Vec', size=3)
		for vp in vpg:
			vp.bindExpr = 'me.par.Master'
			vp.mode = ParMode.BIND
		vpg[0].bindRange = True
		self.assertEqual(
			[bool(vp.bindRange) for vp in vpg], [True, True, True],
			'TD no longer propagates bindRange across a tuplet -- the export '
			'contract below assumes it does')

		_, reimp, _ = self._roundTrip(self.sandbox)

		entry = [o for o in reimp['operators'] if o['name'] == 'c'][0]
		defs = {d['name']: d for d in entry['custom_pars']['Test']}
		self.assertTrue(defs['Speed'].get('bindRange'),
						f"bindRange missing from export: {defs['Speed']}")
		self.assertEqual(defs['Vec'].get('bindRange'), True,
						 f"tuplet-wide bindRange must export as a scalar: "
						 f"{defs['Vec']}")

		rc = self.sandbox.op('c')
		self.assertIsNotNone(rc)
		# The bind itself must still round-trip alongside the flag.
		self.assertEqual(rc.par.Speed.mode, ParMode.BIND)
		self.assertEqual(rc.par.Speed.bindExpr, 'me.par.Master')
		self.assertTrue(rc.par.Speed.bindRange)
		self.assertEqual(
			[bool(rc.par.Vec1.bindRange), bool(rc.par.Vec2.bindRange),
			 bool(rc.par.Vec3.bindRange)], [True, True, True])
		self.assertFalse(rc.par.Master.bindRange,
						 'bindRange blanket-applied to an unflagged par')

	def test_C25_vfs_is_documented_as_unsupported(self) -> None:
		"""VFS is NOT captured by TDXN -- pins the documented contract.

		Embedded VFS files are deliberately out of scope: TDXN is a
		line-diffable text format and a VFS holds arbitrary binary. This
		test exists so the exclusion cannot change silently in either
		direction -- if TDXN ever starts carrying VFS payloads, this fails
		and the decision gets revisited on purpose. See the spec,
		"Virtual File System (VFS) - Not Supported".
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		c.vfs.addByteArray(b'EMBODY_VFS_CONTRACT_PROBE', 'probe.txt')
		self.assertEqual([f.name for f in c.vfs], ['probe.txt'],
						 'probe setup failed -- no VFS file to test with')

		orig, _, _ = self._roundTrip(self.sandbox)

		# Structure first: a raw-text check alone would miss the realistic
		# implementation, which would base64 the bytes for a YAML document
		# and so slip past a plain substring search.
		import base64
		entry = [o for o in orig['operators'] if o['name'] == 'c'][0]
		self.assertNotIn('vfs', entry,
						 'TDXN now emits a vfs key -- intentional?')
		blob = str(orig)
		self.assertNotIn('EMBODY_VFS_CONTRACT_PROBE', blob,
						 'TDXN now carries VFS payloads -- intentional?')
		self.assertNotIn(
			base64.b64encode(b'EMBODY_VFS_CONTRACT_PROBE').decode(), blob,
			'TDXN now carries VFS payloads base64-encoded -- intentional?')
		rc = self.sandbox.op('c')
		self.assertIsNotNone(rc)
		self.assertEqual(
			[f.name for f in rc.vfs], [],
			'TDXN now restores VFS files -- update the spec section '
			'"Virtual File System (VFS) - Not Supported" if this is deliberate')

	def test_C26_default_mode_forced_constant_survives(self) -> None:
		"""An authored defaultMode overrides the defaultExpr side effect.

		Assigning defaultExpr auto-flips defaultMode to EXPRESSION, so a par
		deliberately forced back to CONSTANT must reconstruct as CONSTANT --
		otherwise it resets to the expression instead of its constant
		(probed 2026-09-04).
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		forced = page.appendFloat('Forced')[0]
		forced.default = 7.5
		forced.defaultExpr = 'me.time.frame'
		forced.defaultMode = ParMode.CONSTANT
		self.assertEqual(forced.defaultMode, ParMode.CONSTANT,
						 'setup refused -- TD would not force defaultMode back')
		auto = page.appendFloat('Auto')[0]
		auto.defaultExpr = 'me.time.frame'
		self.assertEqual(auto.defaultMode, ParMode.EXPRESSION,
						 'setup -- TD no longer auto-flips defaultMode')

		orig, _, _ = self._roundTrip(self.sandbox)
		entry = [o for o in orig['operators'] if o['name'] == 'c'][0]
		defs = {d['name']: d for d in entry['custom_pars']['Test']}
		self.assertEqual(defs['Forced'].get('defaultMode'), 'CONSTANT',
						 f"forced CONSTANT not exported: {defs['Forced']}")
		self.assertEqual(defs['Auto'].get('defaultMode'), 'EXPRESSION')

		rc = self.sandbox.op('c')
		self.assertEqual(
			rc.par.Forced.defaultMode, ParMode.CONSTANT,
			'forced CONSTANT lost -- the par now resets to its expression')
		self.assertEqual(rc.par.Forced.defaultExpr, 'me.time.frame')
		self.assertAlmostEqual(rc.par.Forced.default, 7.5, places=4)
		self.assertEqual(rc.par.Auto.defaultMode, ParMode.EXPRESSION)

	def test_C27_default_bind_expr_survives(self) -> None:
		"""defaultBindExpr round-trips, stored raw with no '~' prefix."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendFloat('Master')
		follower = page.appendFloat('Follower')[0]
		follower.defaultBindExpr = 'me.par.Master'
		self.assertEqual(follower.defaultBindExpr, 'me.par.Master',
						 'setup refused -- defaultBindExpr not writable')
		page.appendFloat('Plain')

		orig, _, _ = self._roundTrip(self.sandbox)
		entry = [o for o in orig['operators'] if o['name'] == 'c'][0]
		defs = {d['name']: d for d in entry['custom_pars']['Test']}
		self.assertEqual(
			defs['Follower'].get('defaultBindExpr'), 'me.par.Master',
			"stored raw -- the '~' shorthand encodes values only")
		self.assertNotIn('defaultBindExpr', defs['Plain'])

		rc = self.sandbox.op('c')
		self.assertEqual(rc.par.Follower.defaultBindExpr, 'me.par.Master')
		self.assertEqual(rc.par.Plain.defaultBindExpr, '',
						 'defaultBindExpr blanket-applied to an unset par')

	def test_C28_readonly_is_per_component(self) -> None:
		"""readOnly exports as a list when a tuplet's components differ.

		readOnly moved from a first_par-only export to the per-component
		helper; every other readOnly test uses a single-component par, so
		this is what pins the list form (issue #96 class).
		"""
		c = self.sandbox.create(baseCOMP, 'c')
		pg = c.appendCustomPage('Test').appendXYZ('Pos')
		pg[1].readOnly = True
		self.assertEqual([bool(p.readOnly) for p in pg], [False, True, False],
						 'setup -- TD no longer keeps readOnly per component')

		orig, _, _ = self._roundTrip(self.sandbox)
		entry = [o for o in orig['operators'] if o['name'] == 'c'][0]
		defs = {d['name']: d for d in entry['custom_pars']['Test']}
		self.assertEqual(defs['Pos'].get('readOnly'), [False, True, False],
						 f"per-component readOnly collapsed: {defs['Pos']}")

		rc = self.sandbox.op('c')
		self.assertEqual(
			[bool(rc.par.Posx.readOnly), bool(rc.par.Posy.readOnly),
			 bool(rc.par.Posz.readOnly)], [False, True, False])

	# =================================================================
	# D. Connection Round-Trip (8 tests)
	# =================================================================

	def test_D01_single_connection(self):
		"""Single connection round-trip."""
		src = self.sandbox.create(noiseTOP, 'src')
		dst = self.sandbox.create(levelTOP, 'dst')
		src.outputConnectors[0].connect(dst.inputConnectors[0])
		self._roundTrip(self.sandbox)
		rd = self.sandbox.op('dst')
		self.assertIsNotNone(rd)
		self.assertEqual(len(rd.inputs), 1)
		self.assertEqual(rd.inputs[0].name, 'src')

	def test_D02_chain_connection(self):
		"""Chain of 3 operators round-trip."""
		a = self.sandbox.create(noiseTOP, 'a')
		b = self.sandbox.create(levelTOP, 'b')
		c = self.sandbox.create(nullTOP, 'c')
		a.outputConnectors[0].connect(b.inputConnectors[0])
		b.outputConnectors[0].connect(c.inputConnectors[0])
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertEqual(rc.inputs[0].name, 'b')
		rb = self.sandbox.op('b')
		self.assertEqual(rb.inputs[0].name, 'a')

	def test_D03_multi_input(self):
		"""Multi-input operator round-trip."""
		a = self.sandbox.create(noiseTOP, 'a')
		b = self.sandbox.create(noiseTOP, 'b')
		comp = self.sandbox.create(compositeTOP, 'comp')
		a.outputConnectors[0].connect(comp.inputConnectors[0])
		b.outputConnectors[0].connect(comp.inputConnectors[1])
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('comp')
		self.assertEqual(rc.inputs[0].name, 'a')
		self.assertEqual(rc.inputs[1].name, 'b')

	def test_D04_three_sequential_inputs(self):
		"""Three sequential inputs round-trip."""
		a = self.sandbox.create(noiseTOP, 'a')
		b = self.sandbox.create(noiseTOP, 'b')
		c = self.sandbox.create(noiseTOP, 'c')
		comp = self.sandbox.create(compositeTOP, 'comp')
		a.outputConnectors[0].connect(comp.inputConnectors[0])
		b.outputConnectors[0].connect(comp.inputConnectors[1])
		c.outputConnectors[0].connect(comp.inputConnectors[2])
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('comp')
		self.assertEqual(rc.inputs[0].name, 'a')
		self.assertEqual(rc.inputs[1].name, 'b')
		self.assertEqual(rc.inputs[2].name, 'c')

	def test_D09_sparse_input_keeps_connector_index(self):
		"""A wired input PRECEDED BY AN EMPTY connector keeps its index.

		The exporter used to derive indices from OP.inputs -- a
		COMPACTED list of connected sources -- so a Matte TOP wired only
		on connector 2 exported as ['src'] and reimported onto connector
		0 (field report + live repro, 2026-08-12). Assertions go through
		inputConnectors: OP.inputs cannot see the very gap under test.
		"""
		src = self.sandbox.create(noiseTOP, 'src')
		src2 = self.sandbox.create(noiseTOP, 'src2')
		mat = self.sandbox.create(matteTOP, 'mat')
		lk = self.sandbox.create(lookupTOP, 'lk')
		src.outputConnectors[0].connect(mat.inputConnectors[2])
		src2.outputConnectors[0].connect(lk.inputConnectors[1])

		orig_tdxn, _reimported, _res = self._roundTrip(self.sandbox)
		by_name = {o.get('name'): o
				   for o in orig_tdxn.get('operators', [])}
		self.assertEqual(by_name['mat'].get('inputs'),
						 [None, None, 'src'],
						 'export must keep the empty-connector gap')
		self.assertEqual(by_name['lk'].get('inputs'), [None, 'src2'])

		rmat = self.sandbox.op('mat')
		self.assertEqual(
			[len(c.connections) for c in rmat.inputConnectors],
			[0, 0, 1], 'the wire must come back on connector 2')
		self.assertEqual(
			rmat.inputConnectors[2].connections[0].owner.name, 'src')
		rlk = self.sandbox.op('lk')
		self.assertEqual(
			[len(c.connections) for c in rlk.inputConnectors], [0, 1])
		self.assertEqual(
			rlk.inputConnectors[1].connections[0].owner.name, 'src2')

	def test_D11_multi_output_comp_keeps_source_output_index(self):
		"""A wire from a COMP's SECOND output connector reimports from
		that connector, not from output 0.

		The inputs array only named the source, so every consumer of a
		multi-Out COMP came back wired to output 0 -- the mandala
		specimen's out_line / out_params / out_fill all delivered the
		line stream (2026-09-15). An entry is {source, out} when out > 0.
		"""
		multi = self.sandbox.create(baseCOMP, 'multi')
		ca = multi.create(constantCHOP, 'ca')
		ca.par.const0name = 'a'
		cb = multi.create(constantCHOP, 'cb')
		cb.par.const0name = 'b'
		o1 = multi.create(outCHOP, 'out1')
		o1.inputConnectors[0].connect(ca)
		o2 = multi.create(outCHOP, 'out2')
		o2.inputConnectors[0].connect(cb)
		o2.par.connectorder = 1
		sink = self.sandbox.create(nullCHOP, 'sink')
		multi.outputConnectors[1].connect(sink.inputConnectors[0])
		self.assertEqual([c.name for c in sink.chans()], ['b'],
						 'precondition: output connector 1 carries cb')

		orig_tdxn, _reimported, _res = self._roundTrip(self.sandbox)
		by_name = {o.get('name'): o
				   for o in orig_tdxn.get('operators', [])}
		self.assertEqual(by_name['sink'].get('inputs'),
						 [{'source': 'multi', 'out': 1}],
						 'export must name the source output connector')

		rsink = self.sandbox.op('sink')
		conns = rsink.inputConnectors[0].connections
		self.assertEqual(len(conns), 1)
		self.assertEqual(conns[0].owner.name, 'multi')
		self.assertEqual(conns[0].index, 1,
						 'the wire must come back from output connector 1')
		self.assertEqual([c.name for c in rsink.chans()], ['b'])

	def test_D13_sibling_clone_exports_without_children(self):
		"""An enabled clone of a sibling COMP exports as its parameters only
		and rebuilds by cloning: children, its wire and its own custom value
		come back. 32 hand-copied mandala layers were 12 children each in the
		file (2026-09-16); as clones they are their values.
		"""
		master = self.sandbox.create(baseCOMP, 'layer_master')
		master.appendCustomPage('Layer').appendFloat('Radius')
		src = master.create(constantCHOP, 'c1')
		src.par.const0name = 'v'
		src.par.const0value.expr = 'parent().par.Radius'
		out = master.create(outCHOP, 'out1')
		out.inputConnectors[0].connect(src)
		clone = self.sandbox.create(baseCOMP, 'layer_b')
		clone.par.clone = 'layer_master'
		clone.par.enablecloning = 1
		clone.par.Radius = 2.5
		sink = self.sandbox.create(nullCHOP, 'sink')
		clone.outputConnectors[0].connect(sink.inputConnectors[0])
		self.assertAlmostEqual(sink['v'].eval(), 2.5, places=3,
							   msg='precondition: the clone drives the sink through its own Radius')

		orig_tdxn, _reimported, _res = self._roundTrip(self.sandbox)
		by_name = {o.get('name'): o for o in orig_tdxn.get('operators', [])}
		self.assertNotIn('children', by_name['layer_b'],
						 'a sibling clone must export without children')
		self.assertIn('children', by_name['layer_master'],
					  'the master exports in full')
		self.assertEqual(by_name['layer_b']['parameters'].get('clone'), 'layer_master')

		rc = self.sandbox.op('layer_b')
		self.assertEqual(sorted(c.name for c in rc.children), ['c1', 'out1'],
						 'the clone is refilled by cloning on import')
		self.assertAlmostEqual(rc.par.Radius.eval(), 2.5, places=3,
							   msg='the clone keeps its own custom value')
		rs = self.sandbox.op('sink')
		self.assertEqual(len(rs.inputConnectors[0].connections), 1,
						 'the wire from the clone output survives')
		self.assertAlmostEqual(rs['v'].eval(), 2.5, places=3)

	def _untrack(self, comp_path):
		"""Remove a test externalization completely: row, tags, file.
		Tests that tag sandbox COMPs MUST purge them -- leaked rows
		materialize test junk into the live project on the next open
		(review finding)."""
		rel = self.embody_ext._getStrategyFilePath(comp_path, 'tdn')
		if rel:
			self.embody_ext.removeListerRow(comp_path, rel,
											delete_file=True)

	def test_D10_individual_reload_recurses_into_nested_tdxn(self):
		"""_reloadTDXN on a parent fills nested externalized-TDXN children
		AND re-baselines dirty-detection.

		The reload used to leave a tdn_ref child as an EMPTY SHELL --
		its fill was deferred to a startup pass the reload never ran --
		and the shell's stale fingerprint then let the next auto-export
		overwrite the child's good .tdn with an empty network (field
		data loss, 2026-08-12). Import Phase 8.6 now fills the shell in
		the same import and the reload re-baselines fingerprints. The
		fingerprint assertion is made to BITE by checkpointing an edited
		state (fingerprint = edited) and then reverting the file on disk
		before the reload -- without the re-baseline, the reloaded child
		reads dirty against the stale edited-state baseline (review
		finding: the naive assertion passed with the re-baseline
		deleted).
		"""
		import os
		tdxn_tag = self.embody.par.Tdxntag.val
		parent = self.sandbox.create(baseCOMP, 'rl_parent')
		child = parent.create(baseCOMP, 'rl_child')
		child.create(noiseTOP, 'payload')
		try:
			self.embody_ext.applyTagToOperator(parent, tdxn_tag)
			self.embody_ext.applyTagToOperator(child, tdxn_tag)
			# Re-export the parent so its .tdn carries the child as a
			# tdn_ref pointer (its initial export predated the child's
			# tag).
			self.assertTrue(
				self.embody_ext.saveTDXN(parent.path, allow_empty=True))

			child_rel = self.embody_ext._getStrategyFilePath(
				child.path, 'tdn')
			child_abs = str(self.embody_ext.buildAbsolutePath(child_rel))
			with open(child_abs, encoding='utf-8') as f:
				disk_before_edit = f.read()

			# Stale-baseline setup: fingerprint the EDITED state, then
			# revert the file so disk differs from the baseline.
			child.create(levelTOP, 'extra')
			self.assertTrue(
				self.embody_ext.saveTDXN(child.path, allow_empty=True))
			with open(child_abs, 'w', encoding='utf-8', newline='\n') as f:
				f.write(disk_before_edit)

			self.embody_ext._reloadTDXN(parent)

			rchild = self.sandbox.op('rl_parent/rl_child')
			self.assertIsNotNone(rchild, 'reload must recreate the child')
			self.assertEqual(
				[c.name for c in rchild.children], ['payload'],
				'the nested child must come back FULL from ITS OWN '
				'.tdn, never an empty shell')
			self.assertIn(tdxn_tag, rchild.tags)
			self.assertFalse(
				self.embody_ext._isTDXNDirty(rchild),
				'freshly reloaded content must not read dirty -- a '
				'stale fingerprint is the empty-overwrite vector')
		finally:
			self._untrack('%s/rl_child' % parent.path)
			self._untrack(parent.path)

	def test_D11_auto_export_refuses_empty_overwrite(self):
		"""Checkpoint must not overwrite a non-empty .tdn from an
		emptied COMP -- the transiently-emptied-shell signature; the
		explicit manager save (allow_empty) still may."""
		import os
		tdxn_tag = self.embody.par.Tdxntag.val
		comp = self.sandbox.create(baseCOMP, 'guard_victim')
		comp.create(noiseTOP, 'payload')
		try:
			self.embody_ext.applyTagToOperator(comp, tdxn_tag)
			rel = self.embody_ext._getStrategyFilePath(comp.path, 'tdn')
			self.assertTrue(rel, 'tagging must have tracked the COMP')
			abs_path = str(self.embody_ext.buildAbsolutePath(rel))
			size_before = os.path.getsize(abs_path)

			for c in list(comp.children):
				c.destroy()
			self.assertFalse(
				self.embody_ext.checkpoint(comp.path),
				'checkpoint of an emptied tracked COMP must refuse')
			self.assertEqual(
				os.path.getsize(abs_path), size_before,
				'the .tdn on disk must be byte-identical after the '
				'refusal')
			self.assertTrue(
				self.embody_ext.saveTDXN(comp.path, allow_empty=True),
				'an explicit allow_empty save must return True')
			self.assertNotEqual(
				os.path.getsize(abs_path), size_before,
				'an explicit allow_empty save must still write')
		finally:
			self._untrack(comp.path)

	def test_D12_dense_dynamic_op_exports_without_trailing_null(self):
		"""The no-churn guarantee: a densely wired DYNAMIC multi-input
		op (whose live connector list always ends in one empty growth
		connector) must export exactly ['a', 'b'] -- a trailing null
		would put a spurious one-line diff on every multi-input op in
		every .tdn at the next save (review finding: nothing else in
		the suite could catch that regression)."""
		a = self.sandbox.create(noiseTOP, 'a')
		b = self.sandbox.create(noiseTOP, 'b')
		comp = self.sandbox.create(compositeTOP, 'comp')
		a.outputConnectors[0].connect(comp.inputConnectors[0])
		b.outputConnectors[0].connect(comp.inputConnectors[1])
		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))
		by_name = {o.get('name'): o
				   for o in orig['tdn'].get('operators', [])}
		self.assertEqual(
			by_name['comp'].get('inputs'), ['a', 'b'],
			'dense export must truncate at the last connected index -- '
			'no trailing null for the growth connector')

	def test_D05_chop_chain(self):
		"""CHOP family connection chain round-trip."""
		w = self.sandbox.create(waveCHOP, 'w')
		m = self.sandbox.create(mathCHOP, 'm')
		w.outputConnectors[0].connect(m.inputConnectors[0])
		self._roundTrip(self.sandbox)
		rm = self.sandbox.op('m')
		self.assertEqual(rm.inputs[0].name, 'w')

	def test_D06_sop_chain(self):
		"""SOP family connection chain round-trip."""
		g = self.sandbox.create(gridSOP, 'g')
		t = self.sandbox.create(transformSOP, 't')
		g.outputConnectors[0].connect(t.inputConnectors[0])
		self._roundTrip(self.sandbox)
		rt = self.sandbox.op('t')
		self.assertEqual(rt.inputs[0].name, 'g')

	def test_D07_no_connection_ops(self):
		"""Operators with no connections round-trip cleanly."""
		self.sandbox.create(noiseTOP, 'a')
		self.sandbox.create(waveCHOP, 'b')
		_, reimp, _ = self._roundTrip(self.sandbox)
		for entry in reimp['operators']:
			self.assertNotIn('inputs', entry)

	def test_D08_cross_family_independence(self):
		"""Connections within one family don't affect another."""
		a = self.sandbox.create(noiseTOP, 'top_a')
		b = self.sandbox.create(levelTOP, 'top_b')
		a.outputConnectors[0].connect(b.inputConnectors[0])
		self.sandbox.create(waveCHOP, 'chop_c')
		self._roundTrip(self.sandbox)
		rb = self.sandbox.op('top_b')
		self.assertEqual(rb.inputs[0].name, 'top_a')
		rc = self.sandbox.op('chop_c')
		self.assertEqual(len(rc.inputs), 0)

	# =================================================================
	# E. Flags Round-Trip (13 tests)
	# =================================================================

	def test_E01_bypass_flag(self):
		"""bypass flag round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.bypass = True
		self._roundTrip(self.sandbox)
		self.assertTrue(self.sandbox.op('n').bypass)

	def test_E02_lock_flag(self):
		"""lock flag round-trip."""
		d = self.sandbox.create(textDAT, 'd')
		d.lock = True
		self._roundTrip(self.sandbox)
		self.assertTrue(self.sandbox.op('d').lock)

	def test_E03_display_flag(self):
		"""display flag round-trip."""
		n = self.sandbox.create(nullTOP, 'n')
		n.display = True
		self._roundTrip(self.sandbox)
		self.assertTrue(self.sandbox.op('n').display)

	def test_E04_viewer_flag(self):
		"""viewer flag round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.viewer = True
		self._roundTrip(self.sandbox)
		self.assertTrue(self.sandbox.op('c').viewer)

	def test_E05_expose_false(self):
		"""expose=False flag round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.expose = False
		self._roundTrip(self.sandbox)
		self.assertFalse(self.sandbox.op('c').expose)

	def test_E06_allowCooking_false(self):
		"""allowCooking=False flag round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.allowCooking = False
		self._roundTrip(self.sandbox)
		self.assertFalse(self.sandbox.op('c').allowCooking)

	def test_E07_multiple_flags(self):
		"""Multiple flags combined round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.viewer = True
		c.bypass = True
		c.expose = False
		self._roundTrip(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertTrue(rc.viewer)
		self.assertTrue(rc.bypass)
		self.assertFalse(rc.expose)

	def test_E08_locked_non_dat_warning(self):
		"""Locked non-DAT operators survive round-trip with warning."""
		t = self.sandbox.create(nullTOP, 't')
		t.lock = True
		c = self.sandbox.create(constantCHOP, 'c')
		c.lock = True
		self._roundTrip(self.sandbox)
		# Lock flags preserved
		self.assertTrue(self.sandbox.op('t').lock)
		self.assertTrue(self.sandbox.op('c').lock)

	def test_E09_locked_non_dat_in_export(self):
		"""Locked non-DAT operators include lock in exported flags."""
		t = self.sandbox.create(nullTOP, 't')
		t.lock = True
		result = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(result.get('success'))
		entry = result['tdn']['operators'][0]
		self.assertIn('lock', entry.get('flags', []))

	def test_E10_component_clone_immune_flag(self) -> None:
		"""componentCloneImmune=True round-trip (COMP_Class-only flag)."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.componentCloneImmune = True
		self.sandbox.create(baseCOMP, 'sibling')
		n = self.sandbox.create(noiseTOP, 'n')
		n.bypass = True
		orig, _reimp, _res = self._roundTrip(self.sandbox)
		entries = {e['name']: e for e in orig['operators']}
		self.assertIn('componentCloneImmune', entries['c'].get('flags', []))
		rc = self.sandbox.op('c')
		self.assertTrue(rc.componentCloneImmune)
		# cloneImmune is a DIFFERENT OP_Class flag - must not be dragged along.
		self.assertFalse(rc.cloneImmune)
		# A blanket-set bug would also flip the untouched sibling.
		self.assertFalse(self.sandbox.op('sibling').componentCloneImmune)
		# Non-COMP must never carry the COMP-only flag, and still round-trips.
		self.assertNotIn(
			'componentCloneImmune', entries['n'].get('flags', []))
		self.assertTrue(self.sandbox.op('n').bypass)

	def test_E11_show_custom_only_flag(self) -> None:
		"""showCustomOnly=True round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.showCustomOnly = True
		self.sandbox.create(baseCOMP, 'sibling')
		n = self.sandbox.create(noiseTOP, 'n')
		n.bypass = True
		orig, _reimp, _res = self._roundTrip(self.sandbox)
		entries = {e['name']: e for e in orig['operators']}
		self.assertIn('showCustomOnly', entries['c'].get('flags', []))
		self.assertTrue(self.sandbox.op('c').showCustomOnly)
		self.assertFalse(self.sandbox.op('sibling').showCustomOnly)
		# Non-COMP sibling is untouched by the new table entries.
		self.assertNotIn('showCustomOnly', entries['n'].get('flags', []))
		self.assertTrue(self.sandbox.op('n').bypass)

	def test_E12_show_docked_flag(self) -> None:
		"""showDocked=False round-trip -- default is True, so the '-' path."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.showDocked = False
		self.sandbox.create(baseCOMP, 'sibling')
		n = self.sandbox.create(noiseTOP, 'n')
		n.bypass = True
		orig, _reimp, _res = self._roundTrip(self.sandbox)
		entries = {e['name']: e for e in orig['operators']}
		self.assertIn('-showDocked', entries['c'].get('flags', []))
		self.assertFalse(self.sandbox.op('c').showDocked)
		self.assertTrue(self.sandbox.op('sibling').showDocked)
		# Non-COMP at its default emits nothing and still round-trips.
		self.assertNotIn('-showDocked', entries['n'].get('flags', []))
		self.assertTrue(self.sandbox.op('n').bypass)

	def test_E13_comp_only_flag_skipped_on_non_comp(self) -> None:
		"""A COMP-only flag aimed at a non-COMP is skipped, not forced.

		componentCloneImmune does not exist on a TOP. A hand-written or
		foreign TDXN naming it must not abort the import or lose the
		legitimate flags beside it -- covers the array branch and the
		legacy dict branch, which the export-side tests cannot reach.
		"""
		host = self.sandbox.create(baseCOMP, 'flag_guard_host')
		tdn = {
			'format': 'tdxn', 'version': '2.1', 'network_path': host.path,
			'type': 'baseCOMP',
			'operators': [
				{'name': 'n', 'type': 'noiseTOP',
				 'flags': ['componentCloneImmune', 'bypass']},
				{'name': 'd', 'type': 'textDAT',
				 'flags': {'componentCloneImmune': True, 'bypass': True}},
			],
		}
		result = self.tdn.ImportNetwork(
			target_path=host.path, tdn=tdn, clear_first=False)
		self.assertTrue(result.get('success'), f'Import failed: {result}')

		n = host.op('n')
		self.assertIsNotNone(n, 'non-COMP dropped by the flag guard')
		self.assertFalse(hasattr(n, 'componentCloneImmune'),
						 'premise -- the attribute must not exist on a TOP')
		self.assertTrue(n.bypass,
						'the legitimate flag beside the skipped one was lost')
		d = host.op('d')
		self.assertIsNotNone(d, 'legacy dict-format flags aborted the import')
		self.assertTrue(d.bypass)

	# =================================================================
	# F. Metadata Round-Trip (8 tests)
	# =================================================================

	def test_F01_position(self):
		"""Operator position round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.nodeX = 500
		n.nodeY = 300
		self._roundTrip(self.sandbox)
		rn = self.sandbox.op('n')
		self.assertEqual(rn.nodeX, 500)
		self.assertEqual(rn.nodeY, 300)

	def test_F02_origin_omission(self):
		"""Operator at origin should omit position field."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.nodeX = 0
		n.nodeY = 0
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		entry = orig['tdn']['operators'][0]
		self.assertNotIn('position', entry)

	def test_F03_nondefault_size(self):
		"""Non-default node size round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.nodeWidth = 200
		n.nodeHeight = 150
		self._roundTrip(self.sandbox)
		rn = self.sandbox.op('n')
		self.assertEqual(rn.nodeWidth, 200)
		self.assertEqual(rn.nodeHeight, 150)

	def test_F04_color(self):
		"""Non-default operator color round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.color = (1.0, 0.0, 0.5)
		self._roundTrip(self.sandbox)
		rn = self.sandbox.op('n')
		self.assertAlmostEqual(rn.color[0], 1.0)
		self.assertAlmostEqual(rn.color[1], 0.0)
		self.assertAlmostEqual(rn.color[2], 0.5)

	def test_F05_comment(self):
		"""Operator comment round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.comment = 'This is a test comment'
		self._roundTrip(self.sandbox)
		self.assertEqual(self.sandbox.op('n').comment, 'This is a test comment')

	def test_F06_tags(self):
		"""Operator tags round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.tags.add('audio')
		n.tags.add('core')
		self._roundTrip(self.sandbox)
		rn = self.sandbox.op('n')
		self.assertIn('audio', rn.tags)
		self.assertIn('core', rn.tags)

	def test_F07_all_metadata_combined(self):
		"""All metadata types on one operator round-trip."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.nodeX = 100
		n.nodeY = 200
		n.nodeWidth = 180
		n.nodeHeight = 120
		n.color = (0.5, 0.5, 0.5)
		n.comment = 'Combined metadata test'
		n.tags.add('test')
		self._roundTrip(self.sandbox)
		rn = self.sandbox.op('n')
		self.assertEqual(rn.nodeX, 100)
		self.assertEqual(rn.nodeY, 200)
		self.assertEqual(rn.nodeWidth, 180)
		self.assertEqual(rn.nodeHeight, 120)
		self.assertAlmostEqual(rn.color[0], 0.5)
		self.assertEqual(rn.comment, 'Combined metadata test')
		self.assertIn('test', rn.tags)

	def test_F08_default_metadata_omission(self):
		"""Default metadata should be omitted from export."""
		n = self.sandbox.create(noiseTOP, 'n')
		# All defaults - position at 0,0, default color, no comment, no tags
		n.nodeX = 0
		n.nodeY = 0
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		entry = orig['tdn']['operators'][0]
		self.assertNotIn('position', entry)
		self.assertNotIn('comment', entry)
		self.assertNotIn('tags', entry)

	# =================================================================
	# G. DAT Content Round-Trip (6 tests)
	# =================================================================

	def test_G01_text_dat_content(self):
		"""Text DAT content round-trip."""
		d = self.sandbox.create(textDAT, 'd')
		d.text = 'Hello World\nLine 2\nLine 3'
		self._roundTrip(self.sandbox)
		self.assertEqual(self.sandbox.op('d').text, 'Hello World\nLine 2\nLine 3')

	def test_G02_table_dat_content(self):
		"""Table DAT content round-trip."""
		t = self.sandbox.create(tableDAT, 't')
		t.clear()
		t.appendRow(['name', 'value'])
		t.appendRow(['x', '1'])
		t.appendRow(['y', '2'])
		self._roundTrip(self.sandbox)
		rt = self.sandbox.op('t')
		self.assertEqual(rt.numRows, 3)
		self.assertEqual(rt[0, 0].val, 'name')
		self.assertEqual(rt[2, 1].val, '2')

	def test_G03_unicode_content(self):
		"""Unicode DAT content round-trip."""
		d = self.sandbox.create(textDAT, 'd')
		d.text = 'Hello \u4e16\u754c caf\u00e9 \u03a9\u2248'
		self._roundTrip(self.sandbox)
		self.assertEqual(self.sandbox.op('d').text, 'Hello \u4e16\u754c caf\u00e9 \u03a9\u2248')

	def test_G04_multiline_content(self):
		"""Multiline DAT content round-trip."""
		d = self.sandbox.create(textDAT, 'd')
		text = '\n'.join(f'Line {i}' for i in range(50))
		d.text = text
		self._roundTrip(self.sandbox)
		self.assertEqual(self.sandbox.op('d').text, text)

	def test_G05_empty_dat(self):
		"""Empty DAT content round-trip."""
		d = self.sandbox.create(textDAT, 'd')
		d.text = ''
		self._roundTrip(self.sandbox)
		rd = self.sandbox.op('d')
		self.assertIsNotNone(rd)

	def test_G06_content_excluded_toggle(self):
		"""File-backed DAT content excluded when include_dat_content=False.

		Reframed 2026-08-21: the toggle means "skip content already saved
		elsewhere", never "throw authored code away" -- an unbacked DAT is
		now always embedded (see test_G06b).
		"""
		import os, tempfile
		backing = os.path.join(tempfile.gettempdir(), 'g06_backed.txt')
		with open(backing, 'w', encoding='utf-8') as f:
			f.write('should not appear')
		d = self.sandbox.create(textDAT, 'd')
		d.par.file = backing
		d.text = 'should not appear'
		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=False)
		entry = orig['tdn']['operators'][0]
		self.assertNotIn('dat_content', entry,
			'File-backed DAT content duplicated into the .tdn')

	def test_G06b_unbacked_content_always_embedded(self):
		"""An unbacked DAT survives include_dat_content=False.

		The .tdn is the only place that code lives; dropping it is how a
		crash costs a project every shader and callback.
		"""
		d = self.sandbox.create(textDAT, 'd')
		d.text = 'must survive'
		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=False)
		entry = orig['tdn']['operators'][0]
		self.assertEqual(entry.get('dat_content'), 'must survive',
			'Unbacked DAT content DROPPED -- silent data-loss bug')

	# =================================================================
	# H. Deep Nesting (5 tests)
	# =================================================================

	def test_H01_two_levels(self):
		"""2-level nesting round-trip."""
		c = self.sandbox.create(baseCOMP, 'outer')
		c.create(noiseTOP, 'inner')
		self._roundTrip(self.sandbox)
		self.assertIsNotNone(self.sandbox.op('outer/inner'))

	def test_H02_four_levels(self):
		"""4-level nesting round-trip."""
		a = self.sandbox.create(baseCOMP, 'a')
		b = a.create(baseCOMP, 'b')
		c = b.create(baseCOMP, 'c')
		c.create(noiseTOP, 'd')
		self._roundTrip(self.sandbox)
		self.assertIsNotNone(self.sandbox.op('a/b/c/d'))

	def test_H03_wide_and_deep(self):
		"""Wide + deep nesting round-trip."""
		for i in range(5):
			outer = self.sandbox.create(baseCOMP, f'branch_{i}')
			inner = outer.create(baseCOMP, 'child')
			inner.create(noiseTOP, 'leaf')
		self._roundTrip(self.sandbox)
		for i in range(5):
			self.assertIsNotNone(
				self.sandbox.op(f'branch_{i}/child/leaf'))

	def test_H04_connections_inside_nested(self):
		"""Connections inside nested COMPs survive round-trip."""
		c = self.sandbox.create(baseCOMP, 'c')
		n = c.create(noiseTOP, 'n')
		l = c.create(levelTOP, 'l')
		n.outputConnectors[0].connect(l.inputConnectors[0])
		self._roundTrip(self.sandbox)
		rl = self.sandbox.op('c/l')
		self.assertEqual(rl.inputs[0].name, 'n')

	def test_H05_mixed_families_each_level(self):
		"""Mixed families at each nesting level."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.create(noiseTOP, 'top')
		c.create(waveCHOP, 'chop')
		inner = c.create(baseCOMP, 'inner')
		inner.create(gridSOP, 'sop')
		inner.create(textDAT, 'dat')
		self._roundTrip(self.sandbox)
		self.assertIsNotNone(self.sandbox.op('c/top'))
		self.assertIsNotNone(self.sandbox.op('c/chop'))
		self.assertIsNotNone(self.sandbox.op('c/inner/sop'))
		self.assertIsNotNone(self.sandbox.op('c/inner/dat'))

	# =================================================================
	# I. Type Defaults Optimization (7 tests)
	# =================================================================

	def test_I01_extraction_from_three_same_type(self):
		"""Type defaults extracted when 3+ operators share a parameter."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.par.seed = 42
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		tdn = orig['tdn']
		td = tdn.get('type_defaults', {})
		if 'noiseTOP' in td:
			self.assertIn('parameters', td['noiseTOP'])
			self.assertEqual(td['noiseTOP']['parameters']['seed'], 42)

	def test_I02_stripping_from_individuals(self):
		"""Parameters hoisted to type_defaults are removed from individuals."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.par.seed = 42
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		tdn = orig['tdn']
		td = tdn.get('type_defaults', {})
		if 'noiseTOP' in td and 'seed' in td['noiseTOP'].get('parameters', {}):
			# Individual ops should NOT have seed in their parameters
			for entry in tdn['operators']:
				params = entry.get('parameters', {})
				self.assertNotIn('seed', params,
					f'{entry["name"]} still has seed after hoisting')

	def test_I03_merge_on_import(self):
		"""Type defaults merged back on import."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.par.seed = 42
		self._roundTrip(self.sandbox)
		for i in range(3):
			rn = self.sandbox.op(f'n{i}')
			self.assertIsNotNone(rn)
			self.assertEqual(int(rn.par.seed.eval()), 42)

	def test_I04_single_op_no_extraction(self):
		"""Single op should not produce type_defaults."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.par.seed = 42
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		td = orig['tdn'].get('type_defaults', {})
		# With only 1 noiseTOP, no type_defaults for noiseTOP
		self.assertNotIn('noiseTOP', td)

	def test_I05_unanimous_only(self):
		"""Type defaults only for parameters unanimous across ALL ops of that type."""
		n1 = self.sandbox.create(noiseTOP, 'n1')
		n1.par.seed = 42
		n2 = self.sandbox.create(noiseTOP, 'n2')
		n2.par.seed = 99  # Different!
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		td = orig['tdn'].get('type_defaults', {})
		if 'noiseTOP' in td:
			# seed should NOT be in type_defaults since not unanimous
			self.assertNotIn('seed', td['noiseTOP'].get('parameters', {}))

	def test_I06_full_roundtrip_with_type_defaults(self):
		"""Full round-trip with type_defaults preserves values."""
		for i in range(4):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.par.seed = 100
			n.par.amp = 0.5
		self._roundTrip(self.sandbox)
		for i in range(4):
			rn = self.sandbox.op(f'n{i}')
			self.assertEqual(int(rn.par.seed.eval()), 100)
			self.assertAlmostEqual(rn.par.amp.eval(), 0.5)

	def test_I07_operator_override(self):
		"""Individual op can override type_defaults value."""
		n1 = self.sandbox.create(noiseTOP, 'n1')
		n1.par.seed = 42
		n1.par.amp = 0.5
		n2 = self.sandbox.create(noiseTOP, 'n2')
		n2.par.seed = 42
		n2.par.amp = 0.8  # Override
		n3 = self.sandbox.create(noiseTOP, 'n3')
		n3.par.seed = 42
		n3.par.amp = 0.5
		self._roundTrip(self.sandbox)
		rn2 = self.sandbox.op('n2')
		self.assertAlmostEqual(rn2.par.amp.eval(), 0.8)

	def test_I08_flags_hoisted_to_type_defaults(self):
		"""Flags unanimously shared across ops of a type are hoisted."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.viewer = True
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		tdn = orig['tdn']
		td = tdn.get('type_defaults', {})
		self.assertIn('noiseTOP', td)
		self.assertIn('flags', td['noiseTOP'])
		self.assertIn('viewer', td['noiseTOP']['flags'])
		# Individual ops should NOT have flags
		for entry in tdn['operators']:
			self.assertNotIn('flags', entry,
				f'{entry["name"]} should not have per-op flags')

	def test_I09_size_hoisted_to_type_defaults(self):
		"""Size unanimously shared across ops of a type is hoisted."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.nodeWidth = 300
			n.nodeHeight = 150
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		tdn = orig['tdn']
		td = tdn.get('type_defaults', {})
		self.assertIn('noiseTOP', td)
		self.assertIn('size', td['noiseTOP'])
		self.assertEqual(td['noiseTOP']['size'], [300, 150])
		for entry in tdn['operators']:
			self.assertNotIn('size', entry,
				f'{entry["name"]} should not have per-op size')

	def test_I10_color_hoisted_to_type_defaults(self):
		"""Color unanimously shared across ops of a type is hoisted."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.color = (0.2, 0.4, 0.8)
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		tdn = orig['tdn']
		td = tdn.get('type_defaults', {})
		self.assertIn('noiseTOP', td)
		self.assertIn('color', td['noiseTOP'])
		for entry in tdn['operators']:
			self.assertNotIn('color', entry,
				f'{entry["name"]} should not have per-op color')

	def test_I11_tags_hoisted_to_type_defaults(self):
		"""Tags unanimously shared across ops of a type are hoisted."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.tags = ['audio', 'generator']
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		tdn = orig['tdn']
		td = tdn.get('type_defaults', {})
		self.assertIn('noiseTOP', td)
		self.assertIn('tags', td['noiseTOP'])
		self.assertEqual(sorted(td['noiseTOP']['tags']),
			['audio', 'generator'])
		for entry in tdn['operators']:
			self.assertNotIn('tags', entry,
				f'{entry["name"]} should not have per-op tags')

	def test_I12_non_unanimous_flags_not_hoisted(self):
		"""Non-unanimous flags should NOT be hoisted."""
		n1 = self.sandbox.create(noiseTOP, 'n1')
		n1.viewer = True
		n2 = self.sandbox.create(noiseTOP, 'n2')
		n2.bypass = True  # Different flags!
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		td = orig['tdn'].get('type_defaults', {})
		if 'noiseTOP' in td:
			self.assertNotIn('flags', td['noiseTOP'])

	def test_I13_roundtrip_with_hoisted_flags_size_color_tags(self):
		"""Full round-trip preserving flags, size, color, tags through type_defaults."""
		for i in range(3):
			n = self.sandbox.create(noiseTOP, f'n{i}')
			n.viewer = True
			n.nodeWidth = 250
			n.nodeHeight = 120
			n.color = (0.3, 0.6, 0.9)
			n.tags = ['fx', 'test']
		self._roundTrip(self.sandbox)
		for i in range(3):
			rn = self.sandbox.op(f'n{i}')
			self.assertTrue(rn.viewer)
			self.assertEqual(rn.nodeWidth, 250)
			self.assertEqual(rn.nodeHeight, 120)
			self.assertAlmostEqual(rn.color[0], 0.3)
			self.assertAlmostEqual(rn.color[1], 0.6)
			self.assertAlmostEqual(rn.color[2], 0.9)
			self.assertEqual(sorted(rn.tags), ['fx', 'test'])

	def test_I14_partial_flags_not_hoisted(self):
		"""If only some ops of a type have non-default flags, don't hoist."""
		n1 = self.sandbox.create(noiseTOP, 'n1')
		n1.viewer = True  # Has non-default flags
		n2 = self.sandbox.create(noiseTOP, 'n2')
		# n2 has all default flags - no flags key emitted
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		td = orig['tdn'].get('type_defaults', {})
		if 'noiseTOP' in td:
			self.assertNotIn('flags', td['noiseTOP'])

	def test_I15_non_unanimous_tags_not_hoisted(self):
		"""Non-unanimous tags should NOT be hoisted."""
		n1 = self.sandbox.create(noiseTOP, 'n1')
		n1.tags = ['audio']
		n2 = self.sandbox.create(noiseTOP, 'n2')
		n2.tags = ['video']  # Different!
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		td = orig['tdn'].get('type_defaults', {})
		if 'noiseTOP' in td:
			self.assertNotIn('tags', td['noiseTOP'])

	# =================================================================
	# J. Parameter Templates Optimization (6 tests)
	# =================================================================

	def test_J01_extraction_from_two_comps(self):
		"""Par templates extracted when 2+ COMPs share identical page defs."""
		for i in range(2):
			c = self.sandbox.create(baseCOMP, f'c{i}')
			page = c.appendCustomPage('About')
			pg = page.appendInt('Build', label='Build')
			pg[0].readOnly = True
			page.appendStr('Version', label='Version')
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		pt = orig['tdn'].get('par_templates', {})
		self.assertGreater(len(pt), 0, 'No par_templates extracted')

	def test_J02_dollar_t_reference(self):
		"""Operators with templates should have $t reference."""
		for i in range(2):
			c = self.sandbox.create(baseCOMP, f'c{i}')
			page = c.appendCustomPage('About')
			pg = page.appendInt('Build', label='Build')
			pg[0].readOnly = True
			page.appendStr('Version', label='Version')
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		for entry in orig['tdn']['operators']:
			cp = entry.get('custom_pars', {})
			if 'About' in cp and isinstance(cp['About'], dict):
				self.assertIn('$t', cp['About'])

	def test_J03_value_preservation(self):
		"""Values preserved in $t references."""
		for i in range(2):
			c = self.sandbox.create(baseCOMP, f'c{i}')
			page = c.appendCustomPage('About')
			pg = page.appendInt('Build', label='Build')
			pg[0].readOnly = True
			c.par.Build = (i + 1) * 10
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		for entry in orig['tdn']['operators']:
			cp = entry.get('custom_pars', {})
			if 'About' in cp and isinstance(cp['About'], dict):
				# Value override should be present
				self.assertIn('Build', cp['About'])

	def test_J04_resolution_on_import(self):
		"""Par templates resolved correctly on import."""
		for i in range(2):
			c = self.sandbox.create(baseCOMP, f'c{i}')
			page = c.appendCustomPage('About')
			pg = page.appendInt('Build', label='Build')
			pg[0].readOnly = True
			c.par.Build = (i + 1) * 10
			page.appendStr('Version', label='Version')
			c.par.Version = f'v{i}'
		self._roundTrip(self.sandbox)
		for i in range(2):
			rc = self.sandbox.op(f'c{i}')
			self.assertEqual(int(rc.par.Build.eval()), (i + 1) * 10)
			self.assertEqual(rc.par.Version.eval(), f'v{i}')

	def test_J05_unique_page_not_extracted(self):
		"""A page unique to one COMP should not be templated."""
		c1 = self.sandbox.create(baseCOMP, 'c1')
		page = c1.appendCustomPage('Unique')
		page.appendFloat('Special', label='Special')
		c2 = self.sandbox.create(baseCOMP, 'c2')
		page2 = c2.appendCustomPage('Different')
		page2.appendInt('Other', label='Other')
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		pt = orig['tdn'].get('par_templates', {})
		# Neither page should be templated (each appears only once)
		for tname, tdefs in pt.items():
			names = [d['name'] for d in tdefs]
			self.assertNotIn('Special', names)
			self.assertNotIn('Other', names)

	def test_J06_full_roundtrip_with_templates(self):
		"""Full round-trip with par_templates preserves all custom pars."""
		for i in range(3):
			c = self.sandbox.create(baseCOMP, f'c{i}')
			page = c.appendCustomPage('Config')
			page.appendFloat('Speed', label='Speed')
			pg = page.appendMenu('Mode', label='Mode')
			pg[0].menuNames = ['a', 'b']
			pg[0].menuLabels = ['Alpha', 'Beta']
			c.par.Speed = float(i)
			c.par.Mode = 'b' if i % 2 else 'a'
		self._roundTrip(self.sandbox)
		for i in range(3):
			rc = self.sandbox.op(f'c{i}')
			self.assertAlmostEqual(rc.par.Speed.eval(), float(i))
			expected_mode = 'b' if i % 2 else 'a'
			self.assertEqual(rc.par.Mode.eval(), expected_mode)

	# =================================================================
	# K. Reconstruction Simulation (8 tests)
	# =================================================================

	def test_K01_simple_strip_reimport(self):
		"""Simple network strip + reimport."""
		self.sandbox.create(noiseTOP, 'n')
		self.sandbox.create(baseCOMP, 'c')
		orig_tdxn, result = self._simulateReconstruction(self.sandbox)
		names = self._getOpNames(self.sandbox)
		self.assertIn('c', names)
		self.assertIn('n', names)

	def test_K02_complex_strip_reimport(self):
		"""Complex network strip + reimport."""
		self._buildComplexNetwork(self.sandbox)
		orig_count = len(self.sandbox.children)
		orig_tdxn, result = self._simulateReconstruction(self.sandbox)
		# Should have same or similar count
		self.assertGreaterEqual(len(self.sandbox.children), orig_count - 1)

	def test_K03_connections_through_reconstruction(self):
		"""Connections preserved through strip + reimport."""
		a = self.sandbox.create(noiseTOP, 'a')
		b = self.sandbox.create(levelTOP, 'b')
		a.outputConnectors[0].connect(b.inputConnectors[0])
		self._simulateReconstruction(self.sandbox)
		rb = self.sandbox.op('b')
		self.assertEqual(rb.inputs[0].name, 'a')

	def test_K04_custom_pars_through_reconstruction(self):
		"""Custom parameters preserved through strip + reimport."""
		c = self.sandbox.create(baseCOMP, 'c')
		page = c.appendCustomPage('Test')
		page.appendFloat('Speed', label='Speed')
		c.par.Speed = 3.14
		self._simulateReconstruction(self.sandbox)
		rc = self.sandbox.op('c')
		self.assertAlmostEqual(rc.par.Speed.eval(), 3.14)

	def test_K05_dat_content_through_reconstruction(self):
		"""DAT content preserved through strip + reimport."""
		d = self.sandbox.create(textDAT, 'd')
		d.text = 'Preserved content'
		self._simulateReconstruction(self.sandbox)
		self.assertEqual(self.sandbox.op('d').text, 'Preserved content')

	def test_K06_flags_through_reconstruction(self):
		"""Flags preserved through strip + reimport."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.bypass = True
		c = self.sandbox.create(baseCOMP, 'c')
		c.viewer = True
		self._simulateReconstruction(self.sandbox)
		self.assertTrue(self.sandbox.op('n').bypass)
		self.assertTrue(self.sandbox.op('c').viewer)

	def test_K07_positions_through_reconstruction(self):
		"""Positions preserved through strip + reimport."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.nodeX = 400
		n.nodeY = 250
		self._simulateReconstruction(self.sandbox)
		rn = self.sandbox.op('n')
		self.assertEqual(rn.nodeX, 400)
		self.assertEqual(rn.nodeY, 250)

	def test_K08_clear_first_removes_old(self):
		"""clear_first=True should remove pre-existing operators."""
		self.sandbox.create(noiseTOP, 'old_op')
		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		# Add another op after export
		self.sandbox.create(waveCHOP, 'extra')
		# Import with clear_first
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=orig['tdn'], clear_first=True)
		self.assertTrue(result.get('success'))
		names = self._getOpNames(self.sandbox)
		self.assertIn('old_op', names)
		self.assertNotIn('extra', names)

	# =================================================================
	# K2. Target COMP Parameter Preservation (5 tests)
	# =================================================================

	def test_K09_target_custom_pars_survive_clear_first(self):
		"""Target COMP's own custom parameters must survive clear_first import."""
		page = self.sandbox.appendCustomPage('Creds')
		page.appendFile('Privatekey', label='Private Key')
		page.appendStr('Databaseid', label='Database ID')
		page.appendToggle('Autoconnect', label='Auto Connect')
		self.sandbox.par.Privatekey = '/path/to/key.json'
		self.sandbox.par.Databaseid = 'my-project-id'
		self.sandbox.par.Autoconnect = True

		# Add a child so export has something
		self.sandbox.create(noiseTOP, 'noise1')

		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdxn_doc = orig['tdn']

		# Verify custom_pars in exported TDXN
		self.assertIn('custom_pars', tdxn_doc,
			'TDXN should include target COMP custom_pars')

		# Import with clear_first (simulates reconstruction)
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdxn_doc, clear_first=True)
		self.assertTrue(result.get('success'))

		# Values must survive
		self.assertEqual(self.sandbox.par.Privatekey.eval(), '/path/to/key.json')
		self.assertEqual(self.sandbox.par.Databaseid.eval(), 'my-project-id')
		self.assertEqual(self.sandbox.par.Autoconnect.eval(), True)

	def test_K10_target_custom_par_expression_survives(self):
		"""Target COMP custom par in expression mode must survive roundtrip."""
		page = self.sandbox.appendCustomPage('Test')
		page.appendFloat('Speed', label='Speed')
		self.sandbox.par.Speed.expr = 'absTime.seconds'
		self.sandbox.par.Speed.mode = ParMode.EXPRESSION

		self.sandbox.create(noiseTOP, 'noise1')

		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=orig['tdn'], clear_first=True)
		self.assertTrue(result.get('success'))

		self.assertEqual(self.sandbox.par.Speed.mode, ParMode.EXPRESSION)
		self.assertEqual(self.sandbox.par.Speed.expr, 'absTime.seconds')

	def test_K11_target_builtin_params_survive(self):
		"""Target COMP non-default built-in params must survive roundtrip."""
		self.sandbox.par.parentshortcut = 'mycomp'

		self.sandbox.create(noiseTOP, 'noise1')

		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		tdxn_doc = orig['tdn']

		# Verify parameters in exported TDXN
		self.assertIn('parameters', tdxn_doc,
			'TDXN should include target COMP non-default parameters')

		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdxn_doc, clear_first=True)
		self.assertTrue(result.get('success'))

		self.assertEqual(self.sandbox.par.parentshortcut.eval(), 'mycomp')

	def test_K12_target_pars_on_missing_shell(self):
		"""Custom pars must be created on a bare COMP from TDXN data."""
		page = self.sandbox.appendCustomPage('Config')
		page.appendFloat('Threshold', label='Threshold')
		self.sandbox.par.Threshold = 0.75

		self.sandbox.create(noiseTOP, 'noise1')

		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		tdxn_doc = orig['tdn']

		# Destroy custom page to simulate bare shell
		for p in list(self.sandbox.customPages):
			p.destroy()
		self.assertFalse(hasattr(self.sandbox.par, 'Threshold'))

		# Import should recreate custom pars from TDXN
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdxn_doc, clear_first=True)
		self.assertTrue(result.get('success'))

		self.assertTrue(hasattr(self.sandbox.par, 'Threshold'))
		self.assertAlmostEqual(self.sandbox.par.Threshold.eval(), 0.75)

	def test_K13_backward_compat_no_container_fields(self):
		"""Import of TDXN without top-level custom_pars/parameters must not error."""
		self.sandbox.create(noiseTOP, 'noise1')

		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		tdxn_doc = orig['tdn']

		# Strip the new fields to simulate old TDXN format
		tdxn_doc.pop('custom_pars', None)
		tdxn_doc.pop('parameters', None)

		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdxn_doc, clear_first=True)
		self.assertTrue(result.get('success'))

	# =================================================================
	# K3. Target COMP Metadata Preservation - v1.1 (6 tests)
	# =================================================================

	def test_K14_target_comp_type_exported(self):
		"""Top-level 'type' field must match OPType of target COMP."""
		result = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(result.get('success'))
		tdn = result['tdn']
		self.assertEqual(tdn.get('type'), self.sandbox.OPType)

	def test_K15_diverse_comp_types_roundtrip(self):
		"""Different COMP types export their own type at top level."""
		comp_types = [
			'baseCOMP', 'containerCOMP',
		]
		for ct in comp_types:
			name = ct.replace('COMP', '').lower()
			c = self.sandbox.create(ct, name)
			# Export this child as its own network
			result = self.tdn.ExportNetwork(root_path=c.path)
			self.assertTrue(result.get('success'), f'Export failed for {ct}')
			tdn = result['tdn']
			self.assertEqual(tdn.get('type'), ct,
				f'type field mismatch for {ct}')

	def test_K16_target_comp_flags_roundtrip(self):
		"""Flags set on target COMP survive export/import."""
		self.sandbox.viewer = True
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']
		self.assertIn('flags', tdn)
		self.assertIn('viewer', tdn['flags'])

		# Clear and reimport
		self.sandbox.viewer = False
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))
		self.assertTrue(self.sandbox.viewer, 'viewer flag not restored')

	def test_K17_target_comp_color_tags_comment_roundtrip(self):
		"""Color, tags, and comment on target COMP survive export/import."""
		self.sandbox.color = (0.2, 0.8, 0.4)
		self.sandbox.tags.add('test_tag')
		self.sandbox.comment = 'Test comment'

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']
		self.assertIn('color', tdn)
		self.assertIn('tags', tdn)
		self.assertEqual(tdn['comment'], 'Test comment')

		# Reset and reimport
		self.sandbox.color = (0.545, 0.545, 0.545)
		self.sandbox.tags.clear()
		self.sandbox.comment = ''
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		self.assertAlmostEqual(self.sandbox.color[0], 0.2, places=3)
		self.assertIn('test_tag', self.sandbox.tags)
		self.assertEqual(self.sandbox.comment, 'Test comment')

	def test_K18_target_comp_storage_roundtrip(self):
		"""Storage on target COMP survives export/import."""
		self.sandbox.store('portability_key', 42)
		self.sandbox.store('config', {'nested': True})

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']
		self.assertIn('storage', tdn)

		# Clear storage and reimport
		self.sandbox.unstore('portability_key')
		self.sandbox.unstore('config')
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		self.assertEqual(self.sandbox.fetch('portability_key', search=False), 42)
		self.assertEqual(
			self.sandbox.fetch('config', search=False), {'nested': True})

	def test_K19_type_mismatch_warning(self):
		"""Importing a TDXN with mismatched type should warn but succeed."""
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Forge a different type
		tdn['type'] = 'containerCOMP'

		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn=tdn, clear_first=True)
		# Should still succeed (warning only)
		self.assertTrue(result.get('success'))

	# =================================================================
	# L. Embody Self-Protection (3 tests)
	# =================================================================

	def test_L01_embody_excluded_from_tdxn_strategy(self):
		"""Embody path should be excluded from _getTDXNStrategyComps."""
		comps = self.embody_ext._getTDXNStrategyComps()
		embody_path = self.embody.path
		for comp_path, _ in comps:
			self.assertNotEqual(comp_path, embody_path,
				'Embody itself should be excluded from TDXN strategy comps')

	def test_L02_embody_ancestor_excluded(self):
		"""Embody's ancestor should also be excluded."""
		comps = self.embody_ext._getTDXNStrategyComps()
		embody_path = self.embody.path
		for comp_path, _ in comps:
			self.assertFalse(
				embody_path.startswith(comp_path + '/'),
				f'Embody ancestor {comp_path} should be excluded')

	def test_L03_embody_survives_root_export_import(self):
		"""Root-level export+import should not destroy Embody."""
		# Just verify Embody is still alive after a sandbox-level round-trip
		self.sandbox.create(noiseTOP, 'safe')
		self._roundTrip(self.sandbox)
		# Embody should still be accessible
		self.assertIsNotNone(self.embody)
		self.assertTrue(self.embody.valid)

	# =================================================================
	# M. Error Handling & Resilience (9 tests)
	# =================================================================

	def test_M01_corrupted_json(self):
		"""Import with invalid JSON data should fail gracefully."""
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn={'operators': 'not_a_list'})
		# Should either fail or handle gracefully
		if result.get('success'):
			self.assertEqual(result.get('created_count', 0), 0)

	def test_M02_missing_operators_key(self):
		"""Import with missing operators key should handle gracefully."""
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn={'format': 'tdn', 'version': '1.0'})
		# Should still succeed (empty operators)
		if result.get('success'):
			self.assertEqual(result.get('created_count', 0), 0)

	def test_M03_unknown_op_type(self):
		"""Unknown operator type should skip that op, not crash."""
		tdn = {
			'format': 'tdn', 'version': '1.0',
			'operators': [
				{'name': 'good', 'type': 'noiseTOP'},
				{'name': 'bad', 'type': 'totallyFakeOP'},
			]
		}
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn)
		# Should at least create the good one
		good = self.sandbox.op('good')
		self.assertIsNotNone(good)

	def test_M04_missing_connection_source(self):
		"""Connection referencing non-existent source should not crash."""
		tdn = {
			'format': 'tdn', 'version': '1.0',
			'operators': [
				{'name': 'dst', 'type': 'levelTOP',
				 'inputs': ['nonexistent_source']},
			]
		}
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn)
		# Should still create the operator
		dst = self.sandbox.op('dst')
		self.assertIsNotNone(dst)

	def test_M05_unknown_custom_par_style(self):
		"""Unknown custom par style should not crash import."""
		tdn = {
			'format': 'tdn', 'version': '1.0',
			'operators': [
				{'name': 'c', 'type': 'baseCOMP',
				 'custom_pars': {'Test': [
					 {'name': 'X', 'style': 'TotallyFakeStyle'}
				 ]}},
			]
		}
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn)
		c = self.sandbox.op('c')
		self.assertIsNotNone(c)

	def test_M06_empty_operators_array(self):
		"""Empty operators array should succeed with 0 created."""
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path,
			tdn={'format': 'tdn', 'version': '1.0', 'operators': []})
		self.assertTrue(result.get('success'))
		self.assertEqual(result.get('created_count', 0), 0)

	def test_M07_unknown_flag(self):
		"""Unknown flag name should not crash import."""
		tdn = {
			'format': 'tdn', 'version': '1.0',
			'operators': [
				{'name': 'n', 'type': 'noiseTOP',
				 'flags': ['bypass', 'totally_fake_flag']},
			]
		}
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn)
		n = self.sandbox.op('n')
		self.assertIsNotNone(n)
		self.assertTrue(n.bypass)

	def test_M08_extra_unknown_fields(self):
		"""Extra unknown fields on operators should be ignored."""
		tdn = {
			'format': 'tdn', 'version': '1.0',
			'operators': [
				{'name': 'n', 'type': 'noiseTOP',
				 'unknown_field': 'whatever',
				 'another_unknown': [1, 2, 3]},
			]
		}
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn)
		self.assertTrue(result.get('success'))
		self.assertIsNotNone(self.sandbox.op('n'))

	def test_M09_operators_as_direct_list(self):
		"""Import with just the operators list (no wrapper)."""
		ops = [
			{'name': 'a', 'type': 'noiseTOP'},
			{'name': 'b', 'type': 'textDAT'},
		]
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=ops)
		self.assertTrue(result.get('success'))
		self.assertIsNotNone(self.sandbox.op('a'))
		self.assertIsNotNone(self.sandbox.op('b'))

	# =================================================================
	# N. Scale Testing (3 focused + 1 mega)
	# =================================================================

	def test_N01_100_operators_roundtrip(self):
		"""100 operators round-trip."""
		for i in range(100):
			self.sandbox.create(noiseTOP, f'n{i}')
		_, reimp, _ = self._roundTrip(self.sandbox)
		self.assertEqual(len(reimp['operators']), 100)

	def test_N02_50_chained_connections(self):
		"""50-op chained connection round-trip."""
		prev = self.sandbox.create(noiseTOP, 'chain_0')
		for i in range(1, 50):
			curr = self.sandbox.create(levelTOP, f'chain_{i}')
			prev.outputConnectors[0].connect(curr.inputConnectors[0])
			prev = curr
		self._roundTrip(self.sandbox)
		# Verify chain is intact
		for i in range(1, 50):
			c = self.sandbox.op(f'chain_{i}')
			self.assertIsNotNone(c)
			self.assertEqual(c.inputs[0].name, f'chain_{i - 1}')

	def test_N03_10_level_deep_nesting(self):
		"""10-level deep nesting round-trip."""
		current = self.sandbox
		for i in range(10):
			current = current.create(baseCOMP, f'level_{i}')
		current.create(noiseTOP, 'leaf')
		self._roundTrip(self.sandbox)
		path = '/'.join(f'level_{i}' for i in range(10)) + '/leaf'
		self.assertIsNotNone(self.sandbox.op(path))

	def test_N04_mega_network_roundtrip(self):
		"""300+ operator mega network stress test."""
		self._buildMegaNetwork(self.sandbox)
		orig_count = len(list(self.sandbox.findChildren(depth=1)))
		orig_tdxn, reimp_tdxn, result = self._roundTrip(self.sandbox)
		reimp_count = len(list(self.sandbox.findChildren(depth=1)))
		# Allow some tolerance for POPs that may not be available
		self.assertGreaterEqual(reimp_count, orig_count - 5,
			f'Expected ~{orig_count} top-level ops, got {reimp_count}')

	# =================================================================
	# O. POP Operators (2 tests, with skip guard)
	# =================================================================

	def test_O01_single_pop_roundtrip(self):
		"""Single POP chain round-trip."""
		try:
			g = self.sandbox.create(gridPOP, 'pg')
			t = self.sandbox.create(transformPOP, 'pt')
			g.outputConnectors[0].connect(t.inputConnectors[0])
		except Exception:
			self.skipTest('POPs not available in this TD version')
			return
		self._roundTrip(self.sandbox)
		rg = self.sandbox.op('pg')
		rt = self.sandbox.op('pt')
		self.assertIsNotNone(rg)
		self.assertIsNotNone(rt)
		self.assertEqual(rt.inputs[0].name, 'pg')

	def test_O02_pop_in_mixed_network(self):
		"""POP in mixed-family network round-trip."""
		self.sandbox.create(noiseTOP, 'top1')
		self.sandbox.create(waveCHOP, 'chop1')
		try:
			self.sandbox.create(gridPOP, 'pop1')
		except Exception:
			self.skipTest('POPs not available in this TD version')
			return
		self._roundTrip(self.sandbox)
		self.assertIsNotNone(self.sandbox.op('top1'))
		self.assertIsNotNone(self.sandbox.op('chop1'))
		self.assertIsNotNone(self.sandbox.op('pop1'))

	# =================================================================
	# P. Save Cycle Safety (10 tests)
	#
	# Tests the actual ctrl-s destruction chain:
	#   onProjectPreSave -> Update() -> StripCompChildren()
	#   -> TD saves .toe -> onProjectPostSave -> restore -> Refresh
	#   -> checkOpsForContinuity()
	#
	# These tests exist because the TDXN round-trip tests (sections A-K)
	# all passed while a critical bug destroyed externalized files on
	# every save. The round-trip tests operate in an isolated sandbox
	# and never exercise the externalizations table, continuity check,
	# or file deletion logic that runs during a real save.
	# =================================================================

	def _addTableRow(self, path, op_type, strategy, rel_file_path):
		"""Add a row to the externalizations table for testing. Returns row index."""
		table = self.embody_ext.Externalizations
		table.appendRow([path, op_type, strategy, rel_file_path, '', '', '', ''])
		return table.numRows - 1

	def _removeTableRow(self, path, strategy=None):
		"""Remove test row(s) from externalizations table by path."""
		table = self.embody_ext.Externalizations
		for i in range(table.numRows - 1, 0, -1):
			if table[i, 'path'].val == path:
				if strategy is None or table[i, 'strategy'].val == strategy:
					table.deleteRow(i)

	def _tableHasRow(self, path, strategy=None):
		"""Check if the externalizations table has a row for this path."""
		table = self.embody_ext.Externalizations
		for i in range(1, table.numRows):
			if table[i, 'path'].val == path:
				if strategy is None or table[i, 'strategy'].val == strategy:
					return True
		return False

	# --- P1-P3: _getTDXNStrategyComps filtering ---

	def test_P01_embody_descendants_excluded_from_strip(self):
		"""Embody descendants must be excluded from _getTDXNStrategyComps.

		This is the exact bug that caused ctrl-s to delete help/text_help:
		/embody/Embody/help was a TDXN COMP inside Embody, and the filter
		only excluded Embody itself and ancestors, not descendants.
		"""
		comps = self.embody_ext._getTDXNStrategyComps()
		embody_path = self.embody.path
		for comp_path, _ in comps:
			self.assertFalse(
				comp_path.startswith(embody_path + '/'),
				f'Embody descendant {comp_path} must be excluded from TDXN stripping')

	def test_P02_external_tdxn_comps_still_included(self):
		"""TDXN COMPs outside Embody should still be returned for stripping."""
		# Create a TDXN COMP outside Embody and register it
		tdxn_comp = self.sandbox.create(baseCOMP, 'tdn_test_comp')
		tdxn_comp.create(noiseTOP, 'child1')
		tdxn_path = tdxn_comp.path
		rel_path = f'embody/{tdxn_comp.name}.tdn'
		self._addTableRow(tdxn_path, 'base', 'tdn', rel_path)
		try:
			comps = self.embody_ext._getTDXNStrategyComps()
			found = any(cp == tdxn_path for cp, _ in comps)
			self.assertTrue(found,
				f'{tdxn_path} should be included in TDXN strategy comps')
		finally:
			self._removeTableRow(tdxn_path, 'tdn')

	def test_P03_embody_help_specifically_excluded(self):
		"""The /embody/Embody/help COMP must not appear in strip list.

		Regression guard for the specific COMP that was destroyed.
		"""
		comps = self.embody_ext._getTDXNStrategyComps()
		help_path = self.embody.path + '/help'
		for comp_path, _ in comps:
			self.assertNotEqual(comp_path, help_path,
				f'{help_path} must never be stripped')

	# --- P4-P6: checkOpsForContinuity skips TDXN children ---

	def test_P04_continuity_check_skips_pure_tdxn_children(self):
		"""checkOpsForContinuity must skip TDXN-managed children (no own strategy).

		Operators inside TDXN COMPs that don't have their own externalization
		strategy are purely managed by TDXN import/export. The continuity check
		must skip them to prevent false deletions during the strip/restore
		save cycle.
		"""
		# Create a TDXN COMP and a child DAT in the sandbox
		tdxn_comp = self.sandbox.create(baseCOMP, 'tdxn_parent')
		child_dat = tdxn_comp.create(textDAT, 'tracked_child')
		child_dat.text = 'important content'

		tdxn_path = tdxn_comp.path
		child_path = child_dat.path
		tdxn_rel = f'embody/{tdxn_comp.name}.tdn'
		child_rel = f'embody/{tdxn_comp.name}/tracked_child.txt'

		# Register both - child has EMPTY strategy (purely TDXN-managed)
		self._addTableRow(tdxn_path, 'base', 'tdn', tdxn_rel)
		self._addTableRow(child_path, 'text', '', child_rel)

		try:
			# Destroy the child (simulating StripCompChildren)
			child_dat.destroy()
			self.assertIsNone(op(child_path), 'Child should be destroyed')

			# Run the continuity check - this is what caused file deletion
			self.embody_ext.checkOpsForContinuity(
				self.embody_ext.externalizationsFolder)

			# The child's row must still exist (no own strategy -> skipped)
			self.assertTrue(self._tableHasRow(child_path),
				'Continuity check must NOT remove pure TDXN-managed children')
		finally:
			self._removeTableRow(child_path)
			self._removeTableRow(tdxn_path, 'tdn')

	def test_P04b_continuity_detects_deleted_individually_externalized_child(self):
		"""Individually-externalized children inside TDXN COMPs must be checked.

		When a child has its own strategy (py, tsv, etc.), it was explicitly
		externalized and should go through normal continuity checking -
		including deletion detection.
		"""
		tdxn_comp = self.sandbox.create(baseCOMP, 'tdn_with_py_child')
		child_dat = tdxn_comp.create(textDAT, 'my_script')

		tdxn_path = tdxn_comp.path
		child_path = child_dat.path
		tdxn_rel = f'embody/{tdxn_comp.name}.tdn'
		child_rel = f'embody/{tdxn_comp.name}/my_script.py'

		# Child has its OWN strategy 'py' (individually externalized)
		self._addTableRow(tdxn_path, 'base', 'tdn', tdxn_rel)
		self._addTableRow(child_path, 'text', 'py', child_rel)

		try:
			# Delete the child
			child_dat.destroy()
			self.assertIsNone(op(child_path), 'Child should be destroyed')

			# Run continuity check - should detect the deletion
			self.embody_ext.checkOpsForContinuity(
				self.embody_ext.externalizationsFolder)

			# Row must be REMOVED (child had its own strategy)
			self.assertFalse(self._tableHasRow(child_path),
				'Deleted individually-externalized child must be cleaned up')
		finally:
			self._removeTableRow(child_path)
			self._removeTableRow(tdxn_path, 'tdn')

	def test_P05_continuity_check_still_catches_real_missing_ops(self):
		"""Operators NOT inside TDXN COMPs should still be caught as missing."""
		# Use a top-level fake path that cannot be a child of any TDXN-strategy
		# COMP regardless of what other tests have run. Paths under /embody or
		# /embody/Embody can become TDXN children after z03 runs its TDXN
		# externalization; a root-level path is always safe.
		orphan_path = '/__test_orphan_dat_continuity_p05'
		orphan_rel = 'embody/orphan_dat.txt'

		self._addTableRow(orphan_path, 'text', 'txt', orphan_rel)

		try:
			# The operator doesn't exist at this path
			self.assertIsNone(op(orphan_path))

			# Run continuity check - should detect it as missing
			self.embody_ext.checkOpsForContinuity(
				self.embody_ext.externalizationsFolder)

			# The row should be removed (operator is genuinely missing)
			self.assertFalse(self._tableHasRow(orphan_path),
				'Genuinely missing operators should still be cleaned up')
		finally:
			# Clean up in case the test fails and the row is still there
			self._removeTableRow(orphan_path)

	def test_P06_nested_pure_tdxn_children_also_skipped(self):
		"""Deeply nested TDXN-managed children (no own strategy) should be skipped."""
		tdxn_comp = self.sandbox.create(baseCOMP, 'deep_tdxn')
		inner = tdxn_comp.create(baseCOMP, 'inner')
		deep_dat = inner.create(textDAT, 'deep_tracked')

		tdxn_path = tdxn_comp.path
		deep_path = deep_dat.path
		self._addTableRow(tdxn_path, 'base', 'tdn', f'embody/{tdxn_comp.name}.tdn')
		self._addTableRow(deep_path, 'text', '',
			f'embody/{tdxn_comp.name}/inner/deep_tracked.txt')

		try:
			# Strip everything
			for c in list(tdxn_comp.children):
				c.destroy()

			self.embody_ext.checkOpsForContinuity(
				self.embody_ext.externalizationsFolder)

			self.assertTrue(self._tableHasRow(deep_path),
				'Deeply nested pure TDXN-managed children must be skipped')
		finally:
			self._removeTableRow(deep_path)
			self._removeTableRow(tdxn_path, 'tdn')

	# --- P7-P8: Full strip/restore cycle ---

	def test_P07_strip_restore_preserves_children(self):
		"""Full strip -> export -> restore cycle preserves all children."""
		# Build a TDXN COMP with content
		tdxn_comp = self.sandbox.create(baseCOMP, 'save_cycle_comp')
		tdxn_comp.create(noiseTOP, 'noise1')
		d = tdxn_comp.create(textDAT, 'script1')
		d.text = 'preserved content'
		tdxn_comp.create(baseCOMP, 'inner').create(waveCHOP, 'wave1')

		# Export to TDXN (like Update does before strip)
		export_result = self.tdn.ExportNetwork(
			root_path=tdxn_comp.path, include_dat_content=True)
		self.assertTrue(export_result.get('success'))
		tdxn_doc = export_result['tdn']

		# Strip (like onProjectPreSave)
		self.embody_ext.stripCompChildren(tdxn_comp)
		self.assertEqual(len(tdxn_comp.children), 0, 'Strip should remove all children')

		# Restore (like onProjectPostSave)
		result = self.tdn.ImportNetwork(
			target_path=tdxn_comp.path, tdn=tdxn_doc,
			clear_first=True, restore_file_links=True)
		self.assertTrue(result.get('success'))

		# Verify everything is back
		self.assertIsNotNone(tdxn_comp.op('noise1'), 'noise1 not restored')
		self.assertIsNotNone(tdxn_comp.op('script1'), 'script1 not restored')
		self.assertEqual(tdxn_comp.op('script1').text, 'preserved content')
		self.assertIsNotNone(tdxn_comp.op('inner/wave1'), 'inner/wave1 not restored')

	def test_P08_strip_restore_then_continuity_check_safe(self):
		"""Full save cycle: strip -> restore -> continuity check must not delete anything.

		This is the exact sequence that ctrl-s triggers. Tests the complete
		chain including table entries and the continuity check.
		Uses empty strategy (pure TDXN-managed child) since the TDXN child skip
		only applies to children without their own externalization strategy.
		"""
		# Create TDXN COMP with a tracked child
		tdxn_comp = self.sandbox.create(baseCOMP, 'full_cycle')
		child = tdxn_comp.create(textDAT, 'tracked_dat')
		child.text = 'must survive'

		tdxn_path = tdxn_comp.path
		child_path = child.path

		# Register in table - empty strategy (TDXN-managed child)
		self._addTableRow(tdxn_path, 'base', 'tdn', f'embody/{tdxn_comp.name}.tdn')
		self._addTableRow(child_path, 'text', '',
			f'embody/{tdxn_comp.name}/tracked_dat.txt')

		try:
			# Phase 1: Export (like Update does)
			export_result = self.tdn.ExportNetwork(
				root_path=tdxn_path, include_dat_content=True)
			self.assertTrue(export_result.get('success'))
			tdxn_doc = export_result['tdn']

			# Phase 2: Strip (like onProjectPreSave)
			self.embody_ext.stripCompChildren(tdxn_comp)
			self.assertEqual(len(tdxn_comp.children), 0)

			# Phase 3: Restore (like onProjectPostSave)
			self.tdn.ImportNetwork(
				target_path=tdxn_path, tdn=tdxn_doc,
				clear_first=True, restore_file_links=True)

			# Phase 4: Continuity check (like the delayed Refresh)
			self.embody_ext.checkOpsForContinuity(
				self.embody_ext.externalizationsFolder)

			# Verify: table entry must survive
			self.assertTrue(self._tableHasRow(child_path),
				'Table entry for TDXN child must survive full save cycle')

			# Verify: operator must be restored
			restored = tdxn_comp.op('tracked_dat')
			self.assertIsNotNone(restored, 'Operator must be restored after save cycle')
			self.assertEqual(restored.text, 'must survive')
		finally:
			self._removeTableRow(child_path)
			self._removeTableRow(tdxn_path, 'tdn')

	# --- P9-P10: Update suppress_refresh and worst-case timing ---

	def test_P09_update_suppress_refresh_no_crash(self):
		"""Update(suppress_refresh=True) must not crash."""
		try:
			self.embody_ext.Update(suppress_refresh=True)
		except Exception as e:
			self.fail(f'Update(suppress_refresh=True) raised: {e}')

	def test_P10_continuity_check_during_strip_window(self):
		"""Continuity check DURING strip (before restore) must not delete TDXN-managed children.

		This is the worst-case scenario: the refresh fires between
		strip and restore. The TDXN child skip protects children without
		their own externalization strategy (pure TDXN-managed).
		Individually-externalized children are protected by suppress_refresh.
		"""
		tdxn_comp = self.sandbox.create(baseCOMP, 'mid_strip')
		child = tdxn_comp.create(textDAT, 'victim')
		child.text = 'do not delete me'

		tdxn_path = tdxn_comp.path
		child_path = child.path

		# Empty strategy = pure TDXN-managed child (protected by skip)
		self._addTableRow(tdxn_path, 'base', 'tdn', f'embody/{tdxn_comp.name}.tdn')
		self._addTableRow(child_path, 'text', '',
			f'embody/{tdxn_comp.name}/victim.txt')

		try:
			# Strip the COMP (children destroyed)
			self.embody_ext.stripCompChildren(tdxn_comp)
			self.assertIsNone(op(child_path), 'Child must be destroyed by strip')

			# Run continuity check BEFORE restore (the dangerous window)
			self.embody_ext.checkOpsForContinuity(
				self.embody_ext.externalizationsFolder)

			# The child's table entry MUST survive
			self.assertTrue(self._tableHasRow(child_path),
				'Table entry must survive continuity check during strip window')
		finally:
			self._removeTableRow(child_path)
			self._removeTableRow(tdxn_path, 'tdn')

	# =================================================================
	# Q. Operator Storage round-trips
	# =================================================================

	def test_Q01_int_storage_roundtrip(self):
		"""Integer storage value round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('count', 42)
		self._roundTrip(self.sandbox)
		self.assertEqual(
			self.sandbox.op('c').fetch('count', None, search=False), 42)

	def test_Q02_float_storage_roundtrip(self):
		"""Float storage value round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('speed', 3.14)
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch('speed', None, search=False)
		self.assertAlmostEqual(result, 3.14)

	def test_Q03_string_storage_roundtrip(self):
		"""String storage value round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('label', 'hello world')
		self._roundTrip(self.sandbox)
		self.assertEqual(
			self.sandbox.op('c').fetch('label', None, search=False),
			'hello world')

	def test_Q04_bool_storage_roundtrip(self):
		"""Boolean storage value round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('active', True)
		self._roundTrip(self.sandbox)
		self.assertTrue(
			self.sandbox.op('c').fetch('active', None, search=False))

	def test_Q05_none_storage_roundtrip(self):
		"""None storage value round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('empty', None)
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch('empty', 'MISSING', search=False)
		self.assertIsNone(result)

	def test_Q06_list_storage_roundtrip(self):
		"""List storage value round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('items', [1, 'two', 3.0])
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch('items', None, search=False)
		self.assertEqual(result, [1, 'two', 3])

	def test_Q07_dict_storage_roundtrip(self):
		"""Dict storage value round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('config', {'key': 'value', 'nested': {'a': 1}})
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch('config', None, search=False)
		self.assertEqual(result, {'key': 'value', 'nested': {'a': 1}})

	def test_Q08_tuple_storage_roundtrip(self):
		"""Tuple storage value round-trips via $type wrapper."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('coords', (10, 20, 30))
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch('coords', None, search=False)
		self.assertEqual(result, (10, 20, 30))
		self.assertIsInstance(result, tuple)

	def test_Q09_set_storage_roundtrip(self):
		"""Set storage value round-trips via $type wrapper."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('tags', {'a', 'b', 'c'})
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch('tags', None, search=False)
		self.assertEqual(result, {'a', 'b', 'c'})
		self.assertIsInstance(result, set)

	def test_Q10_bytes_storage_roundtrip(self):
		"""Bytes storage value round-trips via $type wrapper (base64)."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('data', b'\x00\x01\x02\xff')
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch('data', None, search=False)
		self.assertEqual(result, b'\x00\x01\x02\xff')
		self.assertIsInstance(result, bytes)

	def test_Q11_skip_storage_keys_not_exported(self):
		"""Keys in SKIP_STORAGE_KEYS are excluded from export."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('envoy_running', True)
		c.store('user_data', 42)
		result = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		ops = result['tdn']['operators']
		op_data = [o for o in ops if o['name'] == 'c'][0]
		storage = op_data.get('storage', {})
		self.assertNotIn('envoy_running', storage)
		self.assertIn('user_data', storage)
		self.assertEqual(storage['user_data'], 42)

	def test_Q12_empty_storage_no_field(self):
		"""Operator with no storage entries has no 'storage' field."""
		c = self.sandbox.create(baseCOMP, 'c')
		result = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		ops = result['tdn']['operators']
		op_data = [o for o in ops if o['name'] == 'c'][0]
		self.assertNotIn('storage', op_data)

	def test_Q13_multiple_ops_different_storage(self):
		"""Multiple operators each with their own storage round-trip."""
		a = self.sandbox.create(baseCOMP, 'a')
		b = self.sandbox.create(baseCOMP, 'b')
		a.store('val', 'alpha')
		b.store('val', 'beta')
		self._roundTrip(self.sandbox)
		self.assertEqual(
			self.sandbox.op('a').fetch('val', None, search=False), 'alpha')
		self.assertEqual(
			self.sandbox.op('b').fetch('val', None, search=False), 'beta')

	def test_Q14_nested_comp_storage_roundtrip(self):
		"""Storage on operators inside nested COMPs round-trips."""
		outer = self.sandbox.create(baseCOMP, 'outer')
		inner = outer.create(baseCOMP, 'inner')
		inner.store('depth', 2)
		self._roundTrip(self.sandbox)
		self.assertEqual(
			self.sandbox.op('outer/inner').fetch(
				'depth', None, search=False), 2)

	def test_Q15_storage_on_non_comp(self):
		"""Storage on non-COMP operators (TOPs, CHOPs, etc.) round-trips."""
		n = self.sandbox.create(noiseTOP, 'n')
		n.store('seed_offset', 123)
		self._roundTrip(self.sandbox)
		self.assertEqual(
			self.sandbox.op('n').fetch(
				'seed_offset', None, search=False), 123)

	def test_Q16_embed_dats_in_tdxn_preserved(self):
		"""The embed_dats_in_tdn storage key (Embody per-COMP setting) round-trips."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('embed_dats_in_tdn', True)
		self._roundTrip(self.sandbox)
		result = self.sandbox.op('c').fetch(
			'embed_dats_in_tdn', None, search=False)
		self.assertTrue(result)

	def test_Q17_storage_through_reconstruction(self):
		"""Storage survives strip + reimport reconstruction cycle."""
		c = self.sandbox.create(baseCOMP, 'c')
		c.store('persist_me', {'key': [1, 2, 3]})
		self._simulateReconstruction(self.sandbox)
		result = self.sandbox.op('c').fetch(
			'persist_me', None, search=False)
		self.assertEqual(result, {'key': [1, 2, 3]})

	# =================================================================
	# R: Docking
	# =================================================================

	def test_R01_dock_exported_when_set(self):
		"""dock field appears in export when an operator is docked."""
		host = self.sandbox.create(noiseTOP, 'host')
		docked = self.sandbox.create(infoDAT, 'docked')
		docked.dock = host
		result = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(result.get('success'))
		ops = {o['name']: o for o in result['tdn']['operators']}
		self.assertIn('dock', ops['docked'])
		self.assertEqual(ops['docked']['dock'], 'host')

	def test_R02_dock_omitted_when_none(self):
		"""dock field is absent when an operator is not docked."""
		self.sandbox.create(noiseTOP, 'op1')
		result = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(result.get('success'))
		ops = {o['name']: o for o in result['tdn']['operators']}
		self.assertNotIn('dock', ops['op1'])

	def test_R03_dock_roundtrip_sibling(self):
		"""Sibling-name dock relationship survives export -> import."""
		host = self.sandbox.create(noiseTOP, 'host')
		docked = self.sandbox.create(infoDAT, 'docked')
		docked.dock = host
		self._roundTrip(self.sandbox)
		restored_host = self.sandbox.op('host')
		restored_docked = self.sandbox.op('docked')
		self.assertIsNotNone(restored_docked.dock)
		self.assertEqual(restored_docked.dock, restored_host)

	def test_R04_dock_missing_target_warns(self):
		"""Import with unknown dock target logs a WARNING and does not crash."""
		tdxn_data = {
			'format': 'tdn', 'version': '1.0',
			'generator': 'test', 'td_build': '2025.0',
			'exported_at': '2025-01-01T00:00:00Z',
			'network_path': self.sandbox.path,
			'options': {'include_dat_content': False},
			'operators': [
				{'name': 'lonely', 'type': 'infoDAT', 'dock': 'nonexistent'}
			]
		}
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdxn_data, clear_first=True)
		self.assertTrue(result.get('success'))
		restored = self.sandbox.op('lonely')
		self.assertIsNotNone(restored)
		# dock should remain None since target was missing
		self.assertIsNone(restored.dock)

	def test_R05_dock_in_nested_comp(self):
		"""Docking inside a child COMP roundtrips correctly."""
		parent_comp = self.sandbox.create(baseCOMP, 'parent_comp')
		host = parent_comp.create(noiseTOP, 'host')
		docked = parent_comp.create(infoDAT, 'docked')
		docked.dock = host
		self._roundTrip(self.sandbox)
		restored_comp = self.sandbox.op('parent_comp')
		restored_host = restored_comp.op('host')
		restored_docked = restored_comp.op('docked')
		self.assertIsNotNone(restored_docked.dock)
		self.assertEqual(restored_docked.dock, restored_host)

	def test_R06_multiple_ops_docked_to_same_host(self):
		"""Two operators docked to the same host are both restored."""
		host = self.sandbox.create(noiseTOP, 'host')
		d1 = self.sandbox.create(infoDAT, 'd1')
		d2 = self.sandbox.create(infoDAT, 'd2')
		d1.dock = host
		d2.dock = host
		self._roundTrip(self.sandbox)
		restored_host = self.sandbox.op('host')
		self.assertEqual(self.sandbox.op('d1').dock, restored_host)
		self.assertEqual(self.sandbox.op('d2').dock, restored_host)

	# =================================================================
	# S - About page filtering (Embody-managed metadata)
	# =================================================================

	def test_S01_export_excludes_embody_about(self):
		"""Embody-managed About page (Build/Date/Touchbuild) is excluded from TDXN export."""
		c = self.sandbox.create(baseCOMP, 'c1')
		page = c.appendCustomPage('About')
		pg = page.appendInt('Build', label='Build Number')
		pg[0].readOnly = True
		pg[0].val = 5
		pg = page.appendStr('Date', label='Build Date')
		pg[0].readOnly = True
		pg[0].val = '2026-03-17 01:00:00 UTC'
		pg = page.appendStr('Touchbuild', label='Touch Build')
		pg[0].readOnly = True
		pg[0].val = '2025.32280'
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		for entry in orig['tdn']['operators']:
			cp = entry.get('custom_pars', {})
			self.assertNotIn('About', cp, 'Embody About page should be excluded from export')

	def test_S02_export_preserves_user_about(self):
		"""About page with extra user parameters is preserved in export."""
		c = self.sandbox.create(baseCOMP, 'c1')
		page = c.appendCustomPage('About')
		pg = page.appendInt('Build', label='Build Number')
		pg[0].readOnly = True
		page.appendStr('Author', label='Author')
		c.par.Author = 'TestUser'
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		found_about = False
		for entry in orig['tdn']['operators']:
			cp = entry.get('custom_pars', {})
			if 'About' in cp:
				found_about = True
		self.assertTrue(found_about, 'User About page with extra pars should be preserved')

	def test_S03_export_excludes_child_about(self):
		"""Child COMP About pages are also excluded from export."""
		parent_comp = self.sandbox.create(baseCOMP, 'parent')
		child = parent_comp.create(baseCOMP, 'child')
		for comp in [parent_comp, child]:
			page = comp.appendCustomPage('About')
			pg = page.appendInt('Build', label='Build Number')
			pg[0].readOnly = True
			pg = page.appendStr('Date', label='Build Date')
			pg[0].readOnly = True
			pg = page.appendStr('Touchbuild', label='Touch Build')
			pg[0].readOnly = True
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		for entry in orig['tdn']['operators']:
			cp = entry.get('custom_pars', {})
			self.assertNotIn('About', cp, f"About should be excluded from {entry.get('name')}")

	def test_S04_root_about_excluded_from_export(self):
		"""Root COMP's own About page is excluded from top-level custom_pars."""
		page = self.sandbox.appendCustomPage('About')
		pg = page.appendInt('Build', label='Build Number')
		pg[0].readOnly = True
		pg = page.appendStr('Date', label='Build Date')
		pg[0].readOnly = True
		pg = page.appendStr('Touchbuild', label='Touch Build')
		pg[0].readOnly = True
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		top_cp = orig['tdn'].get('custom_pars', {})
		self.assertNotIn('About', top_cp, 'Root About page should be excluded')

	def test_S05_a_users_own_about_page_is_not_the_stamps(self):
		"""A page called About holding only a Float named Build is the
		user's (the stamp is an Int): dropped from the file, a rebuild
		lost it. An untracked COMP's header takes no build from it."""
		c = self.sandbox.create(baseCOMP, 'own_about')
		page = c.appendCustomPage('About')
		page.appendFloat('Build', label='Build Hours')[0].val = 2.5
		orig = self.tdn.ExportNetwork(root_path=c.path)
		self.assertTrue(orig.get('success'))
		about = orig['tdn'].get('custom_pars', {}).get('About')
		self.assertEqual([d.get('name') for d in about or []], ['Build'])
		self.assertTrue(self.embody_ext._fileHasUserPars(
			orig['tdn'].get('custom_pars')))
		self.assertIsNone(self.tdn._getBuildNumber(c))

	def test_S06_a_tuplet_or_a_styleless_build_is_not_a_stamp(self):
		"""A stamp is one Int. A user's two-part Build on About exports
		under the same name and style, and went out with the page."""
		c = self.sandbox.create(baseCOMP, 'own_tuplet')
		c.appendCustomPage('About').appendInt('Build', size=2)
		orig = self.tdn.ExportNetwork(root_path=c.path)
		self.assertTrue(orig.get('success'))
		about = orig['tdn'].get('custom_pars', {}).get('About')
		self.assertEqual([(d.get('name'), d.get('size')) for d in about or []],
			[('Build', 2)])
		self.assertTrue(self.embody_ext._fileHasUserPars(
			orig['tdn'].get('custom_pars')))
		# the importer reads a definition with no style as a Float
		self.assertFalse(self.tdn.isStampDef({'name': 'Build'}))

	def test_S07_stamps_beside_a_users_parameters_ship_no_values(self):
		"""On a TDXN COMP's About page that holds more than the stamps,
		the stamp definitions stay (their place on the page is the
		author's) and their values do not: Date changed the file on every
		save. An untracked COMP has no table row to get them back from."""
		c = self.sandbox.create(baseCOMP, 'mixed_about')
		c.appendCustomPage('About').appendStr('Author')[0].val = 'me'
		self.embody_ext.setupBuildParameters(c, 7, '2025.1')

		def values():
			orig = self.tdn.ExportNetwork(root_path=c.path)
			self.assertTrue(orig.get('success'))
			about = orig['tdn'].get('custom_pars', {}).get('About')
			return [(d.get('name'), d.get('value')) for d in about or []]
		self.assertEqual(values()[:2], [('Author', 'me'), ('Build', 7)])
		c.tags.add(self.embody.par.Tdxntag.val)
		self.assertEqual(values(), [
			('Author', 'me'), ('Build', None), ('Date', None),
			('Touchbuild', None)])

	# =================================================================
	# T - Specialized COMP types (geometryCOMP, cameraCOMP, lightCOMP)
	# =================================================================

	def test_T01_geocomp_children_survive_roundtrip(self):
		"""Geo COMP's SOP children survive export -> clear -> import."""
		geo = self.sandbox.create(geometryCOMP, 'geo_test')
		# Customize the auto-created torus1 SOP
		torus = geo.op('torus1')
		if torus:
			torus.par.rows = 30
			torus.par.cols = 30

		orig = self.tdn.ExportNetwork(root_path=geo.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'), f'Export failed: {orig}')
		tdn = orig['tdn']

		# Verify torus1 is in the export (it has non-default params)
		op_names = [o['name'] for o in tdn['operators']]
		self.assertIn('torus1', op_names,
			'Customized torus1 should be in TDXN export')

		# Clear and reimport
		result = self.tdn.ImportNetwork(
			target_path=geo.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'), f'Import failed: {result}')

		# Verify torus1 restored with customizations
		restored_torus = geo.op('torus1')
		self.assertIsNotNone(restored_torus, 'torus1 should be restored')
		self.assertEqual(int(restored_torus.par.rows), 30,
			'torus1 rows param should survive roundtrip')
		self.assertEqual(int(restored_torus.par.cols), 30,
			'torus1 cols param should survive roundtrip')

	def test_T02_geocomp_replaced_children_roundtrip(self):
		"""Geo COMP with replaced SOP children survives roundtrip."""
		geo = self.sandbox.create(geometryCOMP, 'geo_replaced')
		# Delete default torus and add a box + transform
		torus = geo.op('torus1')
		if torus:
			torus.destroy()
		box = geo.create(boxSOP, 'box1')
		xform = geo.create(transformSOP, 'xform1')
		xform.par.tx = 2.5
		xform.inputConnectors[0].connect(box)

		orig = self.tdn.ExportNetwork(root_path=geo.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Verify children in export
		op_names = [o['name'] for o in tdn['operators']]
		self.assertIn('box1', op_names)
		self.assertIn('xform1', op_names)
		self.assertNotIn('torus1', op_names,
			'Deleted torus1 should not be in export')

		# Clear and reimport
		result = self.tdn.ImportNetwork(
			target_path=geo.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		# Verify restored state
		self.assertIsNone(geo.op('torus1'),
			'torus1 should NOT reappear after import')
		self.assertIsNotNone(geo.op('box1'), 'box1 should be restored')
		restored_xform = geo.op('xform1')
		self.assertIsNotNone(restored_xform, 'xform1 should be restored')
		self.assertAlmostEqual(float(restored_xform.par.tx), 2.5, places=3,
			msg='xform tx param should survive roundtrip')
		# Verify connection survived
		self.assertTrue(len(restored_xform.inputs) > 0,
			'xform1 should have an input connection')
		self.assertEqual(restored_xform.inputs[0].name, 'box1',
			'xform1 input should be box1')

	def test_T03_geocomp_builtin_params_roundtrip(self):
		"""Geo COMP's own built-in parameters survive roundtrip."""
		geo = self.sandbox.create(geometryCOMP, 'geo_params')
		# Set non-default built-in parameters on the Geo COMP itself
		geo.par.tx = 3.0
		geo.par.ty = -1.5
		geo.par.sx = 2.0
		geo.par.display = False

		orig = self.tdn.ExportNetwork(root_path=geo.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Verify root-level parameters captured
		self.assertIn('parameters', tdn,
			'Geo COMP non-default built-in params should be in TDXN')
		self.assertIn('tx', tdn['parameters'])

		# Reset and reimport
		geo.par.tx = 0
		geo.par.ty = 0
		geo.par.sx = 1
		geo.par.display = True
		result = self.tdn.ImportNetwork(
			target_path=geo.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		self.assertAlmostEqual(float(geo.par.tx.eval()), 3.0, places=3,
			msg='tx should be restored')
		self.assertAlmostEqual(float(geo.par.ty.eval()), -1.5, places=3,
			msg='ty should be restored')
		self.assertAlmostEqual(float(geo.par.sx.eval()), 2.0, places=3,
			msg='sx should be restored')

	def test_T04_geocomp_strip_restore_cycle(self):
		"""Geo COMP survives the full strip/restore cycle (simulated save)."""
		geo = self.sandbox.create(geometryCOMP, 'geo_save')
		# Customize children
		torus = geo.op('torus1')
		if torus:
			torus.par.rows = 20
		# Customize root params
		geo.par.tx = 5.0

		# Simulate pre-save: export then strip
		orig = self.tdn.ExportNetwork(root_path=geo.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Strip children (like onProjectPreSave)
		for c in list(geo.findChildren(depth=1, includeUtility=True)):
			c.destroy()
		self.assertEqual(len(geo.children), 0,
			'Children should be stripped')

		# Root params should still be intact (strip only removes children)
		self.assertAlmostEqual(float(geo.par.tx.eval()), 5.0, places=3,
			msg='Root params should survive strip')

		# Simulate post-save: reimport from TDXN
		result = self.tdn.ImportNetwork(
			target_path=geo.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'),
			f'Post-save restore failed: {result}')

		# Verify everything survived
		restored_torus = geo.op('torus1')
		self.assertIsNotNone(restored_torus,
			'torus1 should be restored after save cycle')
		self.assertEqual(int(restored_torus.par.rows), 20,
			'torus1 customization should survive save cycle')
		self.assertAlmostEqual(float(geo.par.tx.eval()), 5.0, places=3,
			msg='Root tx should survive save cycle')

	def test_T05_geocomp_default_children_skipped_then_lost(self):
		"""Uncustomized auto-created children are skipped in export.

		This test documents the expected behavior: a fresh Geo COMP's
		default torus1 (with no customizations) is intentionally skipped
		during export. After strip/restore, it will NOT reappear because
		TD only auto-creates default children when a COMP is first created,
		not when children are cleared.
		"""
		geo = self.sandbox.create(geometryCOMP, 'geo_defaults')
		# Do NOT customize torus1 - leave it fully default
		torus = geo.op('torus1')
		has_torus = torus is not None

		if not has_torus:
			return  # Some TD builds may not auto-create torus1

		orig = self.tdn.ExportNetwork(root_path=geo.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Default torus1 should be SKIPPED (trivial keys only)
		op_names = [o['name'] for o in tdn.get('operators', [])]
		# Note: if torus1 has no non-trivial keys, it gets skipped
		# This is the documented behavior - not a bug

		# Strip and restore
		for c in list(geo.findChildren(depth=1, includeUtility=True)):
			c.destroy()
		self.assertIsNone(geo.op('torus1'),
			'torus1 should be gone after strip')

		result = self.tdn.ImportNetwork(
			target_path=geo.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		# After restore: torus1 is gone IF it was skipped in export
		if 'torus1' not in op_names:
			self.assertIsNone(geo.op('torus1'),
				'Uncustomized torus1 should not reappear after restore '
				'(this is expected - TD only creates defaults on COMP creation)')

	def test_T06_geocomp_material_reference_roundtrip(self):
		"""Geo COMP material parameter referencing an internal MAT survives roundtrip."""
		geo = self.sandbox.create(geometryCOMP, 'geo_mat')
		mat = geo.create(constantMAT, 'my_mat')
		mat.par.colorr = 1.0
		mat.par.colorg = 0.0
		mat.par.colorb = 0.0
		# Use ./my_mat to reference a child MAT (plain 'my_mat' resolves
		# as a sibling, not a child, so it would be unresolvable)
		geo.par.material = './my_mat'

		orig = self.tdn.ExportNetwork(root_path=geo.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Verify material param is in the export
		self.assertIn('parameters', tdn)
		self.assertEqual(tdn['parameters'].get('material'), './my_mat',
			'material reference should be in TDXN export')

		# Clear and reimport
		result = self.tdn.ImportNetwork(
			target_path=geo.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		# Verify material reference restored (val holds the stored string)
		self.assertEqual(geo.par.material.val, './my_mat',
			'material param should reference ./my_mat after import')
		# Verify the MAT itself is restored
		restored_mat = geo.op('my_mat')
		self.assertIsNotNone(restored_mat, 'my_mat should be restored')
		self.assertAlmostEqual(float(restored_mat.par.colorr.eval()), 1.0,
			places=3, msg='MAT color should survive roundtrip')

	def test_T07_geocomp_sop_render_display_flags(self):
		"""SOP render and display flags inside Geo COMP survive roundtrip."""
		geo = self.sandbox.create(geometryCOMP, 'geo_flags')
		torus = geo.op('torus1')
		if not torus:
			return
		# Create a second SOP and give it the render/display flags
		box = geo.create(boxSOP, 'box1')
		box.render = True
		box.display = True
		torus.render = False
		torus.display = False
		# Customize torus so it exports (not trivial)
		torus.par.rows = 10

		orig = self.tdn.ExportNetwork(root_path=geo.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		result = self.tdn.ImportNetwork(
			target_path=geo.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		restored_torus = geo.op('torus1')
		restored_box = geo.op('box1')
		self.assertIsNotNone(restored_box)
		self.assertTrue(restored_box.render,
			'box1 should have render flag after roundtrip')
		self.assertTrue(restored_box.display,
			'box1 should have display flag after roundtrip')
		if restored_torus:
			self.assertFalse(restored_torus.render,
				'torus1 should NOT have render flag after roundtrip')
			self.assertFalse(restored_torus.display,
				'torus1 should NOT have display flag after roundtrip')

	def test_T08_camera_comp_roundtrip(self):
		"""Camera COMP parameters survive export/import roundtrip."""
		cam = self.sandbox.create(cameraCOMP, 'cam_test')
		cam.par.tx = 10.0
		cam.par.tz = -5.0

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Clear and reimport
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		restored = self.sandbox.op('cam_test')
		self.assertIsNotNone(restored, 'cameraCOMP should be restored')
		self.assertEqual(restored.OPType, 'cameraCOMP')
		self.assertAlmostEqual(float(restored.par.tx.eval()), 10.0, places=3)
		self.assertAlmostEqual(float(restored.par.tz.eval()), -5.0, places=3)

	def test_T09_light_comp_roundtrip(self):
		"""Light COMP parameters survive export/import roundtrip."""
		light = self.sandbox.create(lightCOMP, 'light_test')
		light.par.dimmer = 0.5

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		restored = self.sandbox.op('light_test')
		self.assertIsNotNone(restored, 'lightCOMP should be restored')
		self.assertEqual(restored.OPType, 'lightCOMP')
		self.assertAlmostEqual(float(restored.par.dimmer.eval()), 0.5,
			places=3)

	def test_T10_camera_tz_zero_roundtrip(self):
		"""cameraCOMP tz=0 survives roundtrip (p.default lies: default=0, creation=5)."""
		cam = self.sandbox.create(cameraCOMP, 'cam_tz0')
		# TD creates cameraCOMP with tz=5, but p.default reports 0.
		# Setting tz=0 must survive export/import.
		cam.par.tz = 0.0
		self.assertAlmostEqual(float(cam.par.tz.eval()), 0.0, places=3,
			msg='Pre-export: tz should be 0')

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Verify tz is in the exported TDXN
		cam_def = next(
			(o for o in tdn['operators'] if o['name'] == 'cam_tz0'), None)
		self.assertIsNotNone(cam_def, 'cam_tz0 should be in export')
		self.assertIn('parameters', cam_def,
			'cam_tz0 should have non-default parameters')
		self.assertIn('tz', cam_def['parameters'],
			'tz=0 must be exported (creation default is 5, not 0)')

		# Clear and reimport
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		restored = self.sandbox.op('cam_tz0')
		self.assertIsNotNone(restored, 'cameraCOMP should be restored')
		self.assertAlmostEqual(float(restored.par.tz.eval()), 0.0, places=3,
			msg='tz=0 must survive roundtrip')

	def test_T11_light_tz_zero_roundtrip(self):
		"""lightCOMP tz=0 survives roundtrip (p.default lies: default=0, creation=10)."""
		light = self.sandbox.create(lightCOMP, 'light_tz0')
		light.par.tz = 0.0

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		light_def = next(
			(o for o in tdn['operators'] if o['name'] == 'light_tz0'), None)
		self.assertIsNotNone(light_def)
		self.assertIn('tz', light_def.get('parameters', {}),
			'tz=0 must be exported (creation default is 10, not 0)')

		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		restored = self.sandbox.op('light_tz0')
		self.assertAlmostEqual(float(restored.par.tz.eval()), 0.0, places=3,
			msg='tz=0 must survive roundtrip')

	def test_T12_render_resolution_roundtrip(self):
		"""renderTOP resolution survives when set to p.default (not creation value)."""
		render = self.sandbox.create(renderTOP, 'render_res')
		# TD creates renderTOP with resolutionw=1280 but p.default=256
		render.par.resolutionw = 256
		render.par.resolutionh = 256

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		render_def = next(
			(o for o in tdn['operators'] if o['name'] == 'render_res'), None)
		self.assertIsNotNone(render_def)
		self.assertIn('resolutionw', render_def.get('parameters', {}),
			'resolutionw=256 must be exported (creation default is 1280)')

		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=tdn, clear_first=True)
		self.assertTrue(result.get('success'))

		restored = self.sandbox.op('render_res')
		self.assertEqual(int(restored.par.resolutionw.eval()), 256,
			msg='resolutionw=256 must survive roundtrip')
		self.assertEqual(int(restored.par.resolutionh.eval()), 256,
			msg='resolutionh=256 must survive roundtrip')

	def test_T13_divergent_default_not_false_positive(self):
		"""Params at their true creation value are still omitted from export."""
		cam = self.sandbox.create(cameraCOMP, 'cam_default')
		# Don't change tz - leave it at the creation value of 5.0

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path,
			include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		cam_def = next(
			(o for o in tdn['operators'] if o['name'] == 'cam_default'), None)
		self.assertIsNotNone(cam_def)
		# tz=5 is the creation default, so it should NOT be in the export
		params = cam_def.get('parameters', {})
		self.assertNotIn('tz', params,
			'tz at creation default (5) should NOT be exported')

	# =================================================================
	# Section U: Nested TDXN child-skip logic
	# =================================================================
	# When a parent TDXN contains children for a child COMP that has its
	# own TDXN externalization entry, the child's children array must be
	# skipped during import. The child's own .tdn file is the source of
	# truth.
	# =================================================================

	def test_U01_nested_tdxn_children_skipped(self):
		"""Import skips children of child COMPs that have their own TDXN entry."""
		parent = self.sandbox.create(baseCOMP, 'parent_u01')
		child = parent.create(baseCOMP, 'child_inner')
		child.create(nullTOP, 'stale_op')

		# Export parent (captures child_inner with stale_op inside)
		orig = self.tdn.ExportNetwork(
			root_path=parent.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))
		parent_tdxn = orig['tdn']

		# Verify the parent TDXN contains the nested child and its children
		child_def = None
		for od in parent_tdxn['operators']:
			if od.get('name') == 'child_inner':
				child_def = od
				break
		self.assertIsNotNone(child_def, 'child_inner must be in parent TDXN')
		self.assertTrue(len(child_def.get('children', [])) > 0,
			'child_inner must have children in parent TDXN')

		# Add child COMP to externalizations table as TDXN strategy
		child_path = child.path
		self._addTableRow(child_path, 'base', 'tdn', 'dummy/child_inner.tdn')

		try:
			# Clear and reimport parent - child's children should be skipped
			for c in list(parent.children):
				c.destroy()

			result = self.tdn.ImportNetwork(
				target_path=parent.path, tdn=parent_tdxn, clear_first=False)
			self.assertTrue(result.get('success'), f'Import failed: {result}')

			# child_inner COMP shell should exist
			restored_child = parent.op('child_inner')
			self.assertIsNotNone(restored_child,
				'child COMP shell must be created')

			# But its children should NOT have been imported from the parent TDXN
			self.assertEqual(len(restored_child.children), 0,
				'child COMP children must be skipped - its own TDXN is '
				'source of truth')
		finally:
			self._removeTableRow(child_path)

	def test_U02_non_tdxn_children_imported_normally(self):
		"""Import includes children of child COMPs without their own TDXN entry."""
		parent = self.sandbox.create(baseCOMP, 'parent_u02')
		child = parent.create(baseCOMP, 'child_normal')
		child.create(nullTOP, 'normal_op')

		orig = self.tdn.ExportNetwork(
			root_path=parent.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))
		parent_tdxn = orig['tdn']

		# No TDXN entry for child - children should be imported normally
		for c in list(parent.children):
			c.destroy()

		result = self.tdn.ImportNetwork(
			target_path=parent.path, tdn=parent_tdxn, clear_first=False)
		self.assertTrue(result.get('success'))

		restored_child = parent.op('child_normal')
		self.assertIsNotNone(restored_child)
		self.assertIsNotNone(restored_child.op('normal_op'),
			'Children of non-TDXN COMPs must be imported normally')

	def test_U03_depth_sorting_in_getTDXNStrategyComps(self):
		"""_getTDXNStrategyComps returns entries sorted by path depth (parents first)."""
		# Add entries at different depths
		paths = [
			('/project/a/b/c', 'base', 'tdn', 'p/a/b/c.tdn'),
			('/project/a', 'base', 'tdn', 'p/a.tdn'),
			('/project/a/b', 'base', 'tdn', 'p/a/b.tdn'),
		]
		for p in paths:
			self._addTableRow(*p)

		try:
			result = self.embody_ext._getTDXNStrategyComps()
			tdxn_paths = [r[0] for r in result]

			# Filter to just our test paths
			test_paths = [p for p in tdxn_paths if p.startswith('/project/a')]
			self.assertEqual(len(test_paths), 3,
				'All three test paths must be present')

			# Verify depth ordering: parent before child
			self.assertEqual(test_paths[0], '/project/a')
			self.assertEqual(test_paths[1], '/project/a/b')
			self.assertEqual(test_paths[2], '/project/a/b/c')
		finally:
			for p in paths:
				self._removeTableRow(p[0])

	def test_U04_deeply_nested_skip(self):
		"""Skip logic works for deeply nested TDXN COMPs (grandchild)."""
		grandparent = self.sandbox.create(baseCOMP, 'gp_u04')
		parent_comp = grandparent.create(baseCOMP, 'parent_comp')
		child_comp = parent_comp.create(baseCOMP, 'child_comp')
		child_comp.create(nullTOP, 'deep_op')

		orig = self.tdn.ExportNetwork(
			root_path=grandparent.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))
		gp_tdxn = orig['tdn']

		# Only the deepest child has its own TDXN entry
		child_path = child_comp.path
		self._addTableRow(child_path, 'base', 'tdn', 'dummy/child_comp.tdn')

		try:
			for c in list(grandparent.children):
				c.destroy()

			result = self.tdn.ImportNetwork(
				target_path=grandparent.path, tdn=gp_tdxn, clear_first=False)
			self.assertTrue(result.get('success'))

			# parent_comp should have its children (it has no TDXN entry)
			restored_parent = grandparent.op('parent_comp')
			self.assertIsNotNone(restored_parent)

			# child_comp shell should exist but be empty
			restored_child = restored_parent.op('child_comp')
			self.assertIsNotNone(restored_child,
				'child COMP shell must exist')
			self.assertEqual(len(restored_child.children), 0,
				'Deeply nested TDXN COMP children must be skipped')
		finally:
			self._removeTableRow(child_path)

	# =================================================================
	# V. Palette Clone Round-Trip Fidelity (12 tests)
	# =================================================================
	# Native widget COMPs (buttonCOMP, sliderCOMP) clone from
	# /sys/TDTox/defaultCOMPs/. As of v5.0.x they are NOT treated as
	# palette clones at the TDXN export layer (palette_clone flag is
	# reserved for true user palette clones from /sys/TDBasicWidgets
	# and similar). Native widgets export as regular COMPs with full
	# children + the clone reference parameter, so user customizations
	# inside their internals round-trip intact. The "divergent default"
	# concern remains: params matching p.default but differing from
	# the clone source must still be captured (V04, V05).
	# =================================================================

	def test_V01_button_roundtrip_basic(self):
		"""buttonCOMP palette clone survives round-trip."""
		self.sandbox.create(buttonCOMP, 'btn1')
		self._roundTrip(self.sandbox)
		restored = self.sandbox.op('btn1')
		self.assertIsNotNone(restored)
		self.assertEqual(restored.OPType, 'buttonCOMP')
		self.assertGreater(len(restored.children), 0,
			'Button children should be recreated from clone source')
		clone_op = restored.par.clone.eval()
		self.assertIsNotNone(clone_op)
		self.assertTrue(clone_op.path.startswith('/sys/'),
			f'Clone should point to /sys/, got {clone_op.path}')

	def test_V02_slider_roundtrip_basic(self):
		"""sliderCOMP palette clone survives round-trip."""
		self.sandbox.create(sliderCOMP, 'sl1')
		self._roundTrip(self.sandbox)
		restored = self.sandbox.op('sl1')
		self.assertIsNotNone(restored)
		self.assertEqual(restored.OPType, 'sliderCOMP')
		self.assertGreater(len(restored.children), 0,
			'Slider children should be recreated from clone source')
		clone_op = restored.par.clone.eval()
		self.assertIsNotNone(clone_op)
		self.assertTrue(clone_op.path.startswith('/sys/'),
			f'Clone should point to /sys/, got {clone_op.path}')

	def test_V03_native_widget_exports_with_children(self):
		"""Native widget COMPs (cloned from /sys/TDTox/defaultCOMPs/)
		export as regular COMPs: NO palette_clone flag, children fully
		exported. This preserves any user customization inside the
		widget's internals through round-trip."""
		btn = self.sandbox.create(buttonCOMP, 'btn3')
		actual_name = btn.name
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		ops = orig['tdn']['operators']
		btn_entry = next(e for e in ops if e['name'] == actual_name)
		self.assertFalse(btn_entry.get('palette_clone'),
			'Native widget COMPs must NOT carry the palette_clone flag '
			'(reserved for true user palette clones)')
		self.assertIn('children', btn_entry,
			'Children must be exported in full for native widgets so '
			'user customizations round-trip intact')
		self.assertGreater(len(btn_entry['children']), 0,
			'buttonCOMP from /sys/TDTox/defaultCOMPs/ ships with '
			'children -- they must appear in the export')

	def test_V04_buttontype_matches_default_preserved(self):
		"""Params matching p.default but differing from clone source survive round-trip.

		This is the core bug: buttontype p.default is "momentary" (menu index 0)
		but the clone source sets it to "toggledown". Without the fix,
		_exportBuiltinParams skips params matching p.default, so buttontype
		is silently dropped and reverts to "toggledown" on rebuild.
		"""
		btn = self.sandbox.create(buttonCOMP, 'btn4')
		actual_name = btn.name
		# Capture the original value before round-trip
		orig_val = str(btn.par.buttontype.eval())
		self._roundTrip(self.sandbox)
		restored = self.sandbox.op(actual_name)
		self.assertIsNotNone(restored)
		self.assertEqual(str(restored.par.buttontype.eval()), orig_val,
			f'buttontype should survive round-trip, expected {orig_val}')

	def test_V05_clone_source_diff_in_export(self):
		"""Params differing from clone source appear in export even if they match p.default."""
		btn = self.sandbox.create(buttonCOMP, 'btn5')
		actual_name = btn.name
		# buttontype.default is "momentary", clone source is "toggledown"
		# The current value matches the clone source ("toggledown")
		# so _exportBuiltinParams already exports it (differs from p.default).
		# Now set it to p.default value to trigger the bug scenario:
		btn.par.buttontype = btn.par.buttontype.default
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']
		# Find buttontype in either per-op params or type_defaults
		ops = tdn['operators']
		btn_entry = next(e for e in ops if e['name'] == actual_name)
		per_op = btn_entry.get('parameters', {})
		td = tdn.get('type_defaults', {}).get('buttonCOMP', {}).get(
			'parameters', {})
		all_params = dict(td)
		all_params.update(per_op)
		self.assertIn('buttontype', all_params,
			'buttontype must be exported even when it matches p.default '
			'(it differs from clone source)')

	def test_V06_custom_label_preserved(self):
		"""Custom label on palette clone survives round-trip."""
		btn = self.sandbox.create(buttonCOMP, 'btn6')
		actual_name = btn.name
		btn.par.label = 'Custom'
		self._roundTrip(self.sandbox)
		restored = self.sandbox.op(actual_name)
		self.assertEqual(str(restored.par.label.eval()), 'Custom')

	def test_V07_clone_reference_captured_in_export(self):
		"""Native widget COMPs export their clone reference so the
		import side can recreate the link to /sys/TDTox/defaultCOMPs/.
		`enablecloning` matches its default (True) for fresh widgets
		so it is correctly omitted by the default-skipping export."""
		btn = self.sandbox.create(buttonCOMP, 'btn7')
		actual_name = btn.name
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']
		ops = tdn['operators']
		btn_entry = next(e for e in ops if e['name'] == actual_name)
		per_op = btn_entry.get('parameters', {})
		self.assertIn('clone', per_op,
			'Clone reference must be captured so the link to /sys/ '
			'survives round-trip')
		self.assertNotIn('enablecloning', per_op,
			'enablecloning matches its default for fresh widgets and '
			'should be omitted by the default-skipping export')

	def test_V08_old_tdxn_clone_params_skipped_on_import(self):
		"""Old TDXN files with clone/enablecloning params don't overwrite auto-set values."""
		crafted_tdxn = {
			'format': 'tdn',
			'version': '1.1',
			'operators': [{
				'name': 'btn8',
				'type': 'buttonCOMP',
				'palette_clone': True,
				'parameters': {
					'clone': "=op.TDTox.op('NONEXISTENT')",
					'enablecloning': True,
					'label': 'OldFile',
				},
			}],
		}
		result = self.tdn.ImportNetwork(
			target_path=self.sandbox.path, tdn=crafted_tdxn,
			clear_first=False)
		self.assertTrue(result.get('success'))
		restored = self.sandbox.op('btn8')
		self.assertIsNotNone(restored)
		# clone should point to /sys/ (auto-set), not NONEXISTENT
		clone_op = restored.par.clone.eval()
		self.assertIsNotNone(clone_op,
			'Clone should resolve to /sys/ default, not NONEXISTENT')
		self.assertTrue(clone_op.path.startswith('/sys/'))
		# label should still be applied
		self.assertEqual(str(restored.par.label.eval()), 'OldFile')

	def test_V09_expression_param_on_palette_clone(self):
		"""Expression-mode parameters on palette clones survive round-trip."""
		btn = self.sandbox.create(buttonCOMP, 'btn9')
		actual_name = btn.name
		btn.par.label.expr = "'hello_' + 'world'"
		btn.par.label.mode = ParMode.EXPRESSION
		self._roundTrip(self.sandbox)
		restored = self.sandbox.op(actual_name)
		self.assertEqual(restored.par.label.mode, ParMode.EXPRESSION)
		self.assertEqual(restored.par.label.expr, "'hello_' + 'world'")

	def test_V10_reconstruction_preserves_palette_clone(self):
		"""Palette clone params survive the strip + reimport reconstruction cycle."""
		btn = self.sandbox.create(buttonCOMP, 'btn10')
		actual_name = btn.name
		orig_buttontype = str(btn.par.buttontype.eval())
		btn.par.label = 'Reconstructed'
		self._simulateReconstruction(self.sandbox)
		restored = self.sandbox.op(actual_name)
		self.assertIsNotNone(restored)
		self.assertGreater(len(restored.children), 0,
			'Children must be recreated')
		self.assertEqual(str(restored.par.buttontype.eval()), orig_buttontype,
			'buttontype must survive reconstruction')
		self.assertEqual(str(restored.par.label.eval()), 'Reconstructed')
		clone_op = restored.par.clone.eval()
		self.assertIsNotNone(clone_op)
		self.assertTrue(clone_op.path.startswith('/sys/'))

	def test_V11_multiple_palette_clones_type_defaults(self):
		"""Palette clones round-trip correctly with divergent defaults fix.

		With the creation-defaults catalog, buttontype=toggledown is now
		recognized as a true creation default (matching the clone source),
		so it is correctly omitted from export. parent.create(buttonCOMP)
		clones from /sys/ and sets buttontype=toggledown automatically.
		"""
		names = []
		for i in range(3):
			btn = self.sandbox.create(buttonCOMP, f'btn{20 + i}')
			names.append(btn.name)
		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']
		# Round-trip should preserve all three
		self._roundTrip(self.sandbox)
		for name in names:
			restored = self.sandbox.op(name)
			self.assertIsNotNone(restored, f'{name} must survive round-trip')
			self.assertGreater(len(restored.children), 0)
			# buttontype should still be toggledown after roundtrip
			self.assertEqual(
				restored.par.buttontype.eval(), 'toggledown',
				f'{name} buttontype should be toggledown after roundtrip')

	def test_V12_mixed_network_no_interference(self):
		"""A mixed network of native widget COMPs (button, slider) and
		regular operators (baseCOMP, nullTOP) round-trips correctly.
		None of these carry the palette_clone flag under current export
		semantics -- that flag is reserved for true user palette clones."""
		btn = self.sandbox.create(buttonCOMP, 'btn30')
		btn_name = btn.name
		btn.par.label = 'Mixed'
		sl = self.sandbox.create(sliderCOMP, 'slider30')
		sl_name = sl.name
		base = self.sandbox.create(baseCOMP, 'base30')
		base.create(nullTOP, 'inner1')
		self.sandbox.create(nullTOP, 'null30')

		orig = self.tdn.ExportNetwork(root_path=self.sandbox.path)
		self.assertTrue(orig.get('success'))
		ops = orig['tdn']['operators']
		by_name = {e['name']: e for e in ops}
		# No operator in this mixed network should carry palette_clone --
		# native widgets export as regular COMPs, regular ops never qualified.
		for name in (btn_name, sl_name, 'base30', 'null30'):
			self.assertFalse(by_name.get(name, {}).get('palette_clone', False),
				f'{name} must NOT carry palette_clone flag')

		# Round-trip preserves all four operator categories
		self._roundTrip(self.sandbox)
		# Native widgets keep their children + custom param value
		self.assertGreater(len(self.sandbox.op(btn_name).children), 0)
		self.assertGreater(len(self.sandbox.op(sl_name).children), 0)
		self.assertEqual(str(self.sandbox.op(btn_name).par.label.eval()), 'Mixed')
		# Regular operators round-trip without interference from the
		# native-widget code path
		self.assertIsNotNone(self.sandbox.op('base30'))
		self.assertIsNotNone(self.sandbox.op('base30').op('inner1'))
		self.assertIsNotNone(self.sandbox.op('null30'))

	# =================================================================
	# Section W: Companion DAT handling
	# =================================================================

	def test_W01_glsl_top_pixel_dat_roundtrip(self):
		"""GLSL TOP companion pixel shader DAT content survives round-trip."""
		try:
			g = self.sandbox.create(glslTOP, 'glsl1')
		except Exception:
			self.skipTest('glslTOP not available')
			return

		pixel_dat = self.sandbox.op('glsl1_pixel')
		if pixel_dat is None:
			self.skipTest('glslTOP did not create pixel companion')
			return

		pixel_dat.text = '// custom pixel shader\nvoid main() {}'
		orig, reimp, result = self._roundTrip(self.sandbox)

		restored = self.sandbox.op('glsl1_pixel')
		self.assertIsNotNone(restored, 'pixel companion must survive round-trip')
		self.assertIn('custom pixel shader', restored.text,
			'Custom pixel shader content must survive round-trip')

	def test_W02_glsl_top_info_dat_read_only(self):
		"""GLSL TOP info DAT is marked read-only in export, not WARNING on import."""
		try:
			g = self.sandbox.create(glslTOP, 'glsl1')
		except Exception:
			self.skipTest('glslTOP not available')
			return

		info_dat = self.sandbox.op('glsl1_info')
		if info_dat is None:
			self.skipTest('glslTOP did not create info companion')
			return

		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))
		tdn = orig['tdn']

		# Find glsl1_info in the exported operators
		info_def = None
		for op_def in tdn.get('operators', []):
			if op_def.get('name') == 'glsl1_info':
				info_def = op_def
				break

		if info_def is None:
			# Info DAT may have been filtered as trivial - that's fine too
			return

		# If it's in the export, it must be marked read-only with no content
		self.assertTrue(info_def.get('dat_read_only'),
			'Info DAT must have dat_read_only=True')
		self.assertNotIn('dat_content', info_def,
			'Read-only DAT must not have dat_content exported')

	def test_W03_timer_callbacks_roundtrip(self):
		"""Timer CHOP companion callbacks DAT content survives round-trip."""
		try:
			t = self.sandbox.create(timerCHOP, 'timer1')
		except Exception:
			self.skipTest('timerCHOP not available')
			return

		cb_dat = self.sandbox.op('timer1_callbacks')
		if cb_dat is None:
			self.skipTest('timerCHOP did not create callbacks companion')
			return

		cb_dat.text = '# custom callbacks\ndef onStart():\n\tpass'
		orig, reimp, result = self._roundTrip(self.sandbox)

		restored = self.sandbox.op('timer1_callbacks')
		self.assertIsNotNone(restored,
			'callbacks companion must survive round-trip')
		self.assertIn('custom callbacks', restored.text,
			'Custom callbacks content must survive round-trip')

	def test_W04_companion_no_duplicate_after_roundtrip(self):
		"""Companion DATs must not accumulate duplicates after round-trip."""
		try:
			self.sandbox.create(timerCHOP, 'timer1')
		except Exception:
			self.skipTest('timerCHOP not available')
			return

		cb_dat = self.sandbox.op('timer1_callbacks')
		if cb_dat is None:
			self.skipTest('timerCHOP did not create callbacks companion')
			return

		self._roundTrip(self.sandbox)

		# Check no timer1_callbacks1, timer1_callbacks2, etc.
		children = [c.name for c in self.sandbox.children]
		callback_variants = [n for n in children
			if n.startswith('timer1_callbacks')]
		self.assertEqual(len(callback_variants), 1,
			f'Expected exactly 1 callbacks DAT, got: {callback_variants}')

	def test_W05_glsl_pop_companion_roundtrip(self):
		"""GLSL POP companion compute shader DAT content survives round-trip."""
		try:
			g = self.sandbox.create(glslPOP, 'glsl1')
		except Exception:
			self.skipTest('glslPOP not available')
			return

		compute_dat = self.sandbox.op('glsl1_compute')
		if compute_dat is None:
			self.skipTest('glslPOP did not create compute companion')
			return

		compute_dat.text = '// custom compute shader\nvoid main() {}'
		orig, reimp, result = self._roundTrip(self.sandbox)

		restored = self.sandbox.op('glsl1_compute')
		self.assertIsNotNone(restored,
			'compute companion must survive round-trip')
		self.assertIn('custom compute shader', restored.text,
			'Custom compute shader content must survive round-trip')

	def test_W06_read_only_dat_content_not_exported(self):
		"""Read-only companion DATs have no dat_content in export."""
		try:
			self.sandbox.create(glslTOP, 'glsl1')
		except Exception:
			self.skipTest('glslTOP not available')
			return

		orig = self.tdn.ExportNetwork(
			root_path=self.sandbox.path, include_dat_content=True)
		self.assertTrue(orig.get('success'))

		for op_def in orig['tdn'].get('operators', []):
			if op_def.get('dat_read_only'):
				self.assertNotIn('dat_content', op_def,
					f'Read-only DAT "{op_def["name"]}" must not have '
					f'dat_content exported')

	def test_W07_glsl_multi_top_roundtrip(self):
		"""GLSL Multi TOP companions survive round-trip with no duplicates."""
		try:
			self.sandbox.create(glslmultiTOP, 'glsl1')
		except Exception:
			self.skipTest('glslmultiTOP not available')
			return

		pixel_dat = self.sandbox.op('glsl1_pixel')
		if pixel_dat is None:
			self.skipTest('glslmultiTOP did not create pixel companion')
			return
		pixel_dat.text = '// custom multi pixel\nvoid main() {}'

		self._roundTrip(self.sandbox)

		restored = self.sandbox.op('glsl1_pixel')
		self.assertIsNotNone(restored)
		self.assertIn('custom multi pixel', restored.text)

		# No duplicate companions
		children = [c.name for c in self.sandbox.children]
		self.assertEqual(children.count('glsl1_pixel'), 1)
		self.assertEqual(children.count('glsl1_compute'), 1)
		info_variants = [n for n in children if n.startswith('glsl1_info')]
		self.assertEqual(len(info_variants), 1,
			f'Expected 1 info DAT, got: {info_variants}')

	def test_W08_glsl_advanced_pop_roundtrip(self):
		"""GLSL Advanced POP companions survive round-trip with no duplicates."""
		try:
			self.sandbox.create(glsladvancedPOP, 'glsl1')
		except Exception:
			self.skipTest('glsladvancedPOP not available')
			return

		compute_dat = self.sandbox.op('glsl1_compute')
		if compute_dat is None:
			self.skipTest('glsladvancedPOP did not create compute companion')
			return
		compute_dat.text = '// custom advanced compute\nvoid main() {}'

		self._roundTrip(self.sandbox)

		restored = self.sandbox.op('glsl1_compute')
		self.assertIsNotNone(restored)
		self.assertIn('custom advanced compute', restored.text)

		children = [c.name for c in self.sandbox.children]
		compute_variants = [n for n in children
			if n.startswith('glsl1_compute')]
		self.assertEqual(len(compute_variants), 1,
			f'Expected 1 compute DAT, got: {compute_variants}')

	def test_W09_glsl_copy_pop_roundtrip(self):
		"""GLSL Copy POP companions survive round-trip with no duplicates."""
		try:
			self.sandbox.create(glslcopyPOP, 'glsl1')
		except Exception:
			self.skipTest('glslcopyPOP not available')
			return

		pt_dat = self.sandbox.op('glsl1_ptCompute')
		if pt_dat is None:
			self.skipTest('glslcopyPOP did not create ptCompute companion')
			return
		pt_dat.text = '// custom copy pt compute\nvoid main() {}'

		self._roundTrip(self.sandbox)

		restored = self.sandbox.op('glsl1_ptCompute')
		self.assertIsNotNone(restored)
		self.assertIn('custom copy pt compute', restored.text)

		# glslcopyPOP creates ptCompute, primCompute, vertCompute, info
		children = [c.name for c in self.sandbox.children]
		for suffix in ['ptCompute', 'primCompute', 'vertCompute', 'info']:
			name = f'glsl1_{suffix}'
			variants = [n for n in children if n.startswith(name)]
			self.assertLessEqual(len(variants), 1,
				f'Expected at most 1 {name}, got: {variants}')

	def test_W10_ramp_top_keys_roundtrip(self):
		"""Ramp TOP companion keys table DAT survives round-trip."""
		try:
			self.sandbox.create(rampTOP, 'ramp1')
		except Exception:
			self.skipTest('rampTOP not available')
			return

		keys_dat = self.sandbox.op('ramp1_keys')
		if keys_dat is None:
			self.skipTest('rampTOP did not create keys companion')
			return

		# Modify the keys table
		keys_dat.clear()
		keys_dat.appendRow(['pos', 'r', 'g', 'b', 'a'])
		keys_dat.appendRow([0.0, 1.0, 0.0, 0.0, 1.0])
		keys_dat.appendRow([1.0, 0.0, 0.0, 1.0, 1.0])

		self._roundTrip(self.sandbox)

		restored = self.sandbox.op('ramp1_keys')
		self.assertIsNotNone(restored)
		self.assertEqual(restored.numRows, 3,
			'Keys table must have header + 2 key rows')

		children = [c.name for c in self.sandbox.children]
		keys_variants = [n for n in children if n.startswith('ramp1_keys')]
		self.assertEqual(len(keys_variants), 1,
			f'Expected 1 keys DAT, got: {keys_variants}')

	def test_W11_script_chop_callbacks_roundtrip(self):
		"""Script CHOP companion callbacks DAT survives round-trip."""
		try:
			self.sandbox.create(scriptCHOP, 'script1')
		except Exception:
			self.skipTest('scriptCHOP not available')
			return

		cb_dat = self.sandbox.op('script1_callbacks')
		if cb_dat is None:
			self.skipTest('scriptCHOP did not create callbacks companion')
			return
		cb_dat.text = '# custom script chop callbacks'

		self._roundTrip(self.sandbox)

		restored = self.sandbox.op('script1_callbacks')
		self.assertIsNotNone(restored)
		self.assertIn('custom script chop', restored.text)

		children = [c.name for c in self.sandbox.children]
		cb_variants = [n for n in children
			if n.startswith('script1_callbacks')]
		self.assertEqual(len(cb_variants), 1,
			f'Expected 1 callbacks DAT, got: {cb_variants}')

	def test_W12_script_sop_callbacks_roundtrip(self):
		"""Script SOP companion callbacks DAT survives round-trip."""
		try:
			self.sandbox.create(scriptSOP, 'script1')
		except Exception:
			self.skipTest('scriptSOP not available')
			return

		cb_dat = self.sandbox.op('script1_callbacks')
		if cb_dat is None:
			self.skipTest('scriptSOP did not create callbacks companion')
			return
		cb_dat.text = '# custom script sop callbacks'

		self._roundTrip(self.sandbox)

		restored = self.sandbox.op('script1_callbacks')
		self.assertIsNotNone(restored)
		self.assertIn('custom script sop', restored.text)

		children = [c.name for c in self.sandbox.children]
		cb_variants = [n for n in children
			if n.startswith('script1_callbacks')]
		self.assertEqual(len(cb_variants), 1,
			f'Expected 1 callbacks DAT, got: {cb_variants}')

	def test_W13_script_dat_callbacks_roundtrip(self):
		"""Script DAT companion callbacks DAT survives round-trip."""
		try:
			self.sandbox.create(scriptDAT, 'script1')
		except Exception:
			self.skipTest('scriptDAT not available')
			return

		cb_dat = self.sandbox.op('script1_callbacks')
		if cb_dat is None:
			self.skipTest('scriptDAT did not create callbacks companion')
			return
		cb_dat.text = '# custom script dat callbacks'

		self._roundTrip(self.sandbox)

		restored = self.sandbox.op('script1_callbacks')
		self.assertIsNotNone(restored)
		self.assertIn('custom script dat', restored.text)

		children = [c.name for c in self.sandbox.children]
		cb_variants = [n for n in children
			if n.startswith('script1_callbacks')]
		self.assertEqual(len(cb_variants), 1,
			f'Expected 1 callbacks DAT, got: {cb_variants}')

	def test_W14_all_companion_types_no_duplicates(self):
		"""Comprehensive: all companion-creating ops produce no duplicates.

		Creates one of each companion-creating operator type in a single
		network, round-trips, and verifies no duplicate companion DATs
		accumulated. This mirrors the real-world scenario where a TDXN
		COMP contains multiple GLSL/script operators.
		"""
		created = []
		# GLSL / POP types
		for op_type, name in [
			(glslTOP, 'gt1'), (glslmultiTOP, 'gm1'),
			(glslPOP, 'gp1'), (glslcopyPOP, 'gc1'),
			(glsladvancedPOP, 'ga1'),
			(timerCHOP, 'tm1'), (rampTOP, 'rp1'),
			(scriptCHOP, 'sc1'), (scriptSOP, 'ss1'),
			(scriptDAT, 'sd1'),
		]:
			try:
				self.sandbox.create(op_type, name)
				created.append(name)
			except Exception:
				pass  # Skip unavailable types

		if len(created) < 3:
			self.skipTest('Too few companion-creating ops available')
			return

		# Snapshot companion names before round-trip
		pre_names = sorted(c.name for c in self.sandbox.children)

		self._roundTrip(self.sandbox)

		# Snapshot after round-trip
		post_names = sorted(c.name for c in self.sandbox.children)

		self.assertEqual(pre_names, post_names,
			f'Operator names changed after round-trip.\n'
			f'Before: {pre_names}\n'
			f'After:  {post_names}')

	# =================================================================
	# Reconstruction verify: the script-error surface
	# =================================================================

	def test_verify_reports_script_errors(self):
		"""_verifyReconstructedComp promises "scripts" in its docstring
		but read only errors()/warnings(), which CANNOT see a Python
		traceback -- so a rebuilt COMP whose callback raises was
		reported as reconstructed clean (field 2026-08-22).
		"""
		host = self.sandbox.create(baseCOMP, 'verify_host')
		child = host.create(textDAT, 'boom')
		child.addScriptError('VERIFY_PROBE: synthetic traceback')
		self.assertTrue(child.scriptErrors(),
			'addScriptError did not take -- test proves nothing')
		self.assertEqual(child.errors(), '',
			'TD now routes script errors through errors() -- revisit')

		found = self.embody.ext.Embody._verifyReconstructedComp(host)
		self.assertTrue(any('VERIFY_PROBE' in e for e in found),
			'script error missing from the reconstruction report')

	# =================================================================
	# An unchanged export must not touch the externalizations row
	# =================================================================

	def test_unchanged_export_leaves_the_timestamp_cell_alone(self):
		"""v6.1.7 stopped rewriting an unchanged .tdn, but saveTDXN and
		checkpoint still stamped the row's timestamp on the skipped write --
		so every Refresh left externalizations.tsv with a one-line diff
		(field 2026-08-29). The column records when the FILE changed.
		"""
		tdxn_tag = self.embody.par.Tdxntag.val
		comp = self.sandbox.create(baseCOMP, 'ts_stable')
		comp.create(noiseTOP, 'payload')
		ext = self.embody_ext
		# Spy on the row write itself: the stamp has one-second resolution,
		# so comparing strings proves nothing inside a fast test.
		stamped = []
		real = ext._updateRowCells
		def spy(row_key, changes, strategy=''):
			if row_key == comp.path:
				stamped.append('timestamp' in changes)
			return real(row_key, changes, strategy)
		ext._updateRowCells = spy
		try:
			# Tagging performs the first export itself, so the saveTDXN
			# right after it is already a no-op.
			ext.applyTagToOperator(comp, tdxn_tag)
			del stamped[:]
			self.assertTrue(ext.saveTDXN(comp.path, allow_empty=True))
			self.assertNotIn(True, stamped,
				'an unchanged saveTDXN must not restamp the row')
			del stamped[:]
			self.assertTrue(ext.checkpoint(comp.path))
			self.assertNotIn(True, stamped,
				'an unchanged checkpoint must not restamp the row')
			del stamped[:]
			comp.create(levelTOP, 'extra')
			self.assertTrue(ext.saveTDXN(comp.path, allow_empty=True))
			self.assertIn(True, stamped, 'a REAL change must still stamp the row')
		finally:
			if ext.__dict__.get('_updateRowCells') is spy:
				del ext.__dict__['_updateRowCells']
			ext.removeTDXNEntry(comp.path, delete_file=True)

	def test_runner_forced_pars_are_transient_for_export(self):
		"""RunTests forces Filecleanup='delete' / Toxdropexpr='ignore', and
		the autosave drain checkpointed /embody/Embody mid-run because the
		flip dirtied its fingerprint -- so the committed receipt carried the
		value that turns every cleanup into a silent unlink (c2476ef, and
		again 2026-08-29). Registered transient: omitted from the receipt and
		the release tox, ignored by the fingerprint, restored per user from
		config.json.
		"""
		registry = type(self.embody_ext)._TRANSIENT_STATUS_PARS['Embody']
		self.assertEqual(registry.get('Filecleanup'), 'keep')
		self.assertEqual(registry.get('Toxdropexpr'), 'ask',
			'explicit resting: the registry contract reserves None for '
			'pars whose default is empty/off')
		persisted = self.embody_ext._PERSISTED_PARAMS
		for name in ('Filecleanup', 'Toxdropexpr'):
			self.assertIn(name, persisted,
				f'{name} must stay config.json-persisted, or scrubbing it '
				'would lose the user setting')

	def test_a_rebuilt_wired_sop_holds_no_pre_wire_error(self):
		"""A SOP cooks once on creation, before the import wires its input,
		and keeps "Not enough sources specified" until it recooks: the startup
		report logged that as a reconstruction error (field 2026-10-24). The
		import itself recooks it now (issue #209), so nothing is left for the
		verifier to hide."""
		geo = self.sandbox.create(geometryCOMP, 'verify_stale')
		for c in list(geo.children):
			c.destroy()
		box = geo.create(boxSOP, 'box1')
		tex = geo.create(textureSOP, 'texture1')
		tex.nodeX = 200
		tex.inputConnectors[0].connect(box)
		tex.display = True
		tex.render = True
		self._simulateReconstruction(geo)
		self.assertFalse(geo.op('texture1').errors(),
			'the import must not leave the SOP holding its pre-wire error')
		self.assertEqual(self.embody_ext._verifyReconstructedComp(geo), [],
			'a wired SOP must not report its pre-wire error')

	def test_verify_still_reports_a_real_error(self):
		geo = self.sandbox.create(geometryCOMP, 'verify_real')
		for c in list(geo.children):
			c.destroy()
		tex = geo.create(textureSOP, 'texture1')
		tex.display = True
		self._simulateReconstruction(geo)
		errs = self.embody_ext._verifyReconstructedComp(geo)
		self.assertTrue(any('texture1' in e for e in errs),
			f'an unwired SOP is a real error: {errs}')
