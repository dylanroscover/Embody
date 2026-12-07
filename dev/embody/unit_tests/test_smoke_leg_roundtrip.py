"""
Test suite: the release smoke's `roundtrip` leg (smoke_legs/roundtrip.py and
its TD side smoke_legs/_roundtrip_td.py) and its committed baseline.

Pure Python, TD-import-free. Pins:
- a difference the baseline does not list turns the leg red, and names it;
- a baseline entry that stops reproducing turns it red only on the platform
  and TD build it was recorded on, and only for a reason that is not
  hardware or runtime state;
- an entry's item, path and what may be fnmatch patterns;
- an errored item, a run that never ended, a sweep of the wrong build or of
  nothing, and an item past the 200-difference cap all read red;
- refresh() keeps reasons, adds UNCLASSIFIED entries, drops stale ones, and
  adds or removes only its own platform on an entry another platform shares;
- run() never raises and refuses a budget too short;
- the committed baseline parses and every entry carries a known reason.
Inside TD every test skips.
"""

import copy
import importlib
import json
import os
import sys

runner_mod = op.unit_tests.op('TestRunnerExt').module
EmbodyTestCase = runner_mod.EmbodyTestCase

_IN_TD = 'td' in sys.modules

_DEV = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_RT = os.path.join(_DEV, 'release_testing')

if not _IN_TD:
    if _RT not in sys.path:
        sys.path.insert(0, _RT)
    legs = importlib.import_module('smoke_legs')
    rt = importlib.import_module('smoke_legs.roundtrip')

TEAPOT = 'palette/Techniques/teapotExample.tox'
VST = 'palette/Tools/vstHost.tox'
MANDALA = 'specimen/generative/mandala.tdxn'


def _diff(path, what, before='1', after='0'):
    return {'path': path, 'what': what, 'before': before, 'after': after}


def _lines(results, version='6.3.15', td_build='2025.33230', end=True,
           platform='win32'):
    out = [{'begin': len(results), 'version': version, 'td_build': td_build,
            'platform': platform, 'skipped': []}]
    for rec in results:
        out.append({'starting': rec['item']})
        out.append(dict({'operators': 10, 'total': len(
            rec.get('differences') or ()), 'seconds': 0.1}, **rec))
    if end:
        out.append({'end': len(results)})
    return '\n'.join(json.dumps(r) for r in out) + '\n'


CLEAN = [
    {'item': TEAPOT, 'differences': []},
    {'item': VST, 'differences': [_diff('./vstHost/vst1', 'pars Plugin')]},
    {'item': MANDALA, 'differences': []},
]
BASELINE = {
    'schema': 1,
    'recorded': {'win32': {'td_build': '2025.33230', 'version': '6.3.15'}},
    'entries': [{'item': VST, 'path': './vstHost/vst1', 'what': 'pars Plugin',
                 'reason': 'hardware', 'note': 'no VST installed'}],
}


class _Case(EmbodyTestCase):

    def setUp(self):
        super().setUp()
        if _IN_TD:
            self.skipTest('pure-Python suite -- runs under pytest/CI only')

    def failed(self, text, baseline=BASELINE, platform='win32',
               version='6.3.15'):
        steps = rt.judge(rt.parse(text), baseline, platform, version)
        return {s['step']: s['detail'] for s in steps if not s['ok']}


class TestJudge(_Case):

    def test_a_run_matching_the_baseline_passes(self):
        self.assertEqual(self.failed(_lines(CLEAN)), {})

    def test_a_new_difference_reads_red_and_is_named(self):
        res = copy.deepcopy(CLEAN)
        res[0]['differences'] = [_diff('./teapotExample/geo1', 'pars tx',
                                       '2.5', '0.0')]
        got = self.failed(_lines(res))
        detail = got['no difference the baseline does not list']
        self.assertIn(TEAPOT, detail)
        self.assertIn('pars tx', detail)
        self.assertIn('2.5 -> 0.0', detail)

    def _stale_step(self, text, baseline):
        steps = rt.judge(rt.parse(text), baseline, 'win32', '6.3.15')
        return [s for s in steps
                if s['step'] == 'no baseline entry has stopped reproducing'][0]

    def test_a_fixed_entry_must_be_deleted(self):
        res = copy.deepcopy(CLEAN)
        res[1]['differences'] = []
        for reason in ('bug', 'td_limit', 'legacy_name'):
            base = copy.deepcopy(BASELINE)
            base['entries'][0]['reason'] = reason
            with self.subTest(reason=reason):
                self.assertIn('no baseline entry has stopped reproducing',
                              self.failed(_lines(res), base))

    def test_a_stopped_hardware_or_runtime_entry_is_reported_not_gated(self):
        """What is plugged in or running decides those: a USB device id,
        a thread's id. Red there would be red at random."""
        res = copy.deepcopy(CLEAN)
        res[1]['differences'] = []
        for reason in ('hardware', 'runtime'):
            base = copy.deepcopy(BASELINE)
            base['entries'][0]['reason'] = reason
            with self.subTest(reason=reason):
                step = self._stale_step(_lines(res), base)
                self.assertTrue(step['ok'])
                self.assertIn('pars Plugin', step['detail'])

    def test_a_fixed_entry_on_another_td_build_is_reported_not_gated(self):
        res = copy.deepcopy(CLEAN)
        res[1]['differences'] = []
        base = copy.deepcopy(BASELINE)
        base['entries'][0]['reason'] = 'bug'
        step = self._stale_step(_lines(res, td_build='2025.40000'), base)
        self.assertTrue(step['ok'])
        self.assertIn('not gated', step['detail'])

    def test_a_pattern_entry_lists_every_difference_it_matches(self):
        res = copy.deepcopy(CLEAN)
        res[0]['differences'] = [_diff('./teapotExample/docsHelper',
                                       'pars Version')]
        res[2]['differences'] = [_diff('./mandala/sub/docsHelper',
                                       'pars Version')]
        base = copy.deepcopy(BASELINE)
        base['entries'].append({'item': '*', 'path': '*/docsHelper',
                                'what': 'pars Version', 'reason': 'runtime',
                                'note': 'a clone takes its master'})
        self.assertEqual(self.failed(_lines(res), base), {})

    def test_a_pattern_entry_that_matches_nothing_is_stale(self):
        base = copy.deepcopy(BASELINE)
        base['entries'].append({'item': 'palette/*', 'path': '*/docsHelper',
                                'what': 'pars Version', 'reason': 'td_limit',
                                'note': 'x'})
        self.assertIn('*/docsHelper',
                      self.failed(_lines(CLEAN), base)[
                          'no baseline entry has stopped reproducing'])

    def test_an_entry_for_an_item_not_swept_is_not_stale(self):
        res = [r for r in CLEAN if r['item'] != VST]
        self.assertEqual(self.failed(_lines(res)), {})

    def test_another_platforms_entry_does_not_apply(self):
        base = copy.deepcopy(BASELINE)
        base['entries'][0]['platforms'] = ['darwin']
        got = self.failed(_lines(CLEAN), base)
        self.assertIn('no difference the baseline does not list', got)

    def test_an_errored_item_reads_red(self):
        res = copy.deepcopy(CLEAN)
        res[0] = {'item': TEAPOT, 'error': 'raised KeyError: x'}
        got = self.failed(_lines(res))
        self.assertIn('KeyError', got['no item errored'])

    def test_a_truncated_item_reads_red(self):
        res = copy.deepcopy(CLEAN)
        text = _lines(res).replace('"total": 0', '"total": 250', 1)
        self.assertIn('no item has too many differences to compare',
                      self.failed(text))

    def test_a_run_that_never_ended_names_the_wedged_item(self):
        text = _lines(CLEAN, end=False) + json.dumps(
            {'starting': 'palette/Tools/geoPanel.tox'}) + '\n'
        detail = self.failed(text)['every item swept']
        self.assertIn('geoPanel', detail)

    def test_a_fatal_td_side_reads_red(self):
        text = json.dumps({'fatal': 'install failed'}) + '\n'
        got = self.failed(text)
        self.assertIn('install failed', got['the TD side ran'])
        self.assertIn('every item swept', got)

    def test_a_sweep_of_nothing_reads_red(self):
        self.assertIn('every item swept', self.failed(_lines([])))

    def test_a_sweep_of_the_wrong_build_reads_red(self):
        self.assertIn('the build under test',
                      self.failed(_lines(CLEAN, version='6.3.14')))

    def test_an_unclassified_entry_reads_red(self):
        base = copy.deepcopy(BASELINE)
        base['entries'][0]['reason'] = rt.UNCLASSIFIED
        self.assertIn('every baseline entry has a reason',
                      self.failed(_lines(CLEAN), base))

    def test_a_cut_last_line_is_ignored(self):
        text = _lines(CLEAN) + '{"starting": "palette/x.t'
        self.assertEqual(self.failed(text), {})


class TestRefresh(_Case):

    def test_keeps_reasons_adds_new_drops_stale(self):
        res = copy.deepcopy(CLEAN)
        res[0]['differences'] = [_diff('./teapotExample/geo1', 'pars tx')]
        res[1]['differences'] = []
        base = copy.deepcopy(BASELINE)
        base['entries'][0]['platforms'] = ['win32']
        base['entries'][0]['reason'] = 'td_limit'
        new = rt.refresh(rt.parse(_lines(res)), base, 'win32')
        got ={(e['item'], e['path'], e['what']): e for e in new['entries']}
        self.assertNotIn((VST, './vstHost/vst1', 'pars Plugin'), got)
        added = got[(TEAPOT, './teapotExample/geo1', 'pars tx')]
        self.assertEqual(added['reason'], rt.UNCLASSIFIED)
        self.assertEqual(added['platforms'], ['win32'])

    def test_a_shared_entry_loses_only_this_platform(self):
        res = copy.deepcopy(CLEAN)
        res[1]['differences'] = []
        base = copy.deepcopy(BASELINE)
        base['entries'][0]['reason'] = 'td_limit'
        new = rt.refresh(rt.parse(_lines(res)), base, 'win32')
        self.assertEqual(len(new['entries']), 1)
        self.assertEqual(new['entries'][0]['platforms'], ['darwin'])
        self.assertEqual(new['entries'][0]['reason'], 'td_limit')

    def test_a_hardware_or_runtime_entry_keeps_its_platforms(self):
        """The gate never fails these for not reproducing, and runtime ones
        come and go between sweeps: narrowing one after a quiet run makes
        its next appearance on that platform an unlisted difference."""
        res = copy.deepcopy(CLEAN)
        res[1]['differences'] = []
        for reason in ('hardware', 'runtime'):
            base = copy.deepcopy(BASELINE)
            base['entries'][0]['reason'] = reason
            new = rt.refresh(rt.parse(_lines(res)), base, 'win32')
            self.assertEqual(new['entries'], base['entries'])

    def test_an_entry_another_platform_has_gains_this_one(self):
        """The Mac's first refresh must not copy every shared entry into a
        darwin-only UNCLASSIFIED twin."""
        base = copy.deepcopy(BASELINE)
        base['entries'][0]['platforms'] = ['darwin']
        new = rt.refresh(rt.parse(_lines(CLEAN)), base, 'win32')
        self.assertEqual(len(new['entries']), 1)
        self.assertNotIn('platforms', new['entries'][0])
        self.assertEqual(new['entries'][0]['reason'], 'hardware')

    def test_a_pattern_entry_is_kept_and_covers_its_matches(self):
        res = copy.deepcopy(CLEAN)
        res[0]['differences'] = [_diff('./teapotExample/docsHelper',
                                       'pars Version')]
        base = copy.deepcopy(BASELINE)
        pattern = {'item': '*', 'path': '*/docsHelper',
                   'what': 'pars Version', 'reason': 'runtime', 'note': 'x'}
        base['entries'].append(pattern)
        new = rt.refresh(rt.parse(_lines(res)), base, 'win32')
        self.assertIn(pattern, new['entries'])
        self.assertEqual(len(new['entries']), 2)

    def test_a_kept_entry_keeps_its_reason(self):
        new = rt.refresh(rt.parse(_lines(CLEAN)), BASELINE, 'win32')
        self.assertEqual(new['entries'], BASELINE['entries'])

    def test_other_platforms_are_left_alone(self):
        base = copy.deepcopy(BASELINE)
        base['entries'][0]['platforms'] = ['darwin']
        base['recorded']['darwin'] = {'td_build': '2025.33230'}
        res = copy.deepcopy(CLEAN)
        res[1]['differences'] = []  # darwin's entry: not this run's to judge
        new = rt.refresh(rt.parse(_lines(res)), base, 'win32')
        self.assertIn(base['entries'][0], new['entries'])
        self.assertEqual(new['recorded']['darwin'], {'td_build': '2025.33230'})
        self.assertEqual(new['recorded']['win32']['td_build'], '2025.33230')


class _Ctx(dict):

    def __init__(self, reply=None, budget=3000.0, raises=None):
        super().__init__()
        self.calls = []

        def fresh_td(script, flag, timeout, done):
            self.calls.append((script, flag, timeout, done))
            if raises:
                raise raises
            return reply

        self.update({'budget': lambda: budget, 'fresh_td': fresh_td,
                     'log': lambda m: None, 'platform': 'win32',
                     'build': {'version': '6.3.15'}})


def _reply(text, teardown_ok=True):
    return {'dir': '/tmp/embody-smoke/win32-x', 'ok': True, 'text': text,
            'teardown': {'ok': teardown_ok, 'message': 'exited'}}


class TestRun(_Case):

    def setUp(self):
        super().setUp()
        self.saved = rt.load_baseline
        rt.load_baseline = lambda path=None: BASELINE

    def tearDown(self):
        rt.load_baseline = self.saved
        super().tearDown()

    def test_a_green_run_passes(self):
        ctx = _Ctx(_reply(_lines(CLEAN)))
        out = rt.run(ctx)
        self.assertTrue(out['ok'], out)
        script, flag, _, done = ctx.calls[0]
        self.assertEqual(os.path.basename(script), '_roundtrip_td.py')
        self.assertTrue(os.path.isfile(script))
        self.assertEqual(flag, 'roundtrip.jsonl')
        self.assertFalse(done('{"begin": 3}\n{"starting": "x"}\n'))
        self.assertTrue(done('{"end": 3}\n'))
        self.assertTrue(done('{"fatal": "x"}\n'))

    def test_a_td_left_running_fails(self):
        out = rt.run(_Ctx(_reply(_lines(CLEAN), teardown_ok=False)))
        self.assertFalse(out['ok'])

    def test_it_never_raises(self):
        out = rt.run(_Ctx(raises=OSError('no TD')))
        self.assertFalse(out['ok'])
        self.assertIn('no TD', out['error'])

    def test_too_little_budget_refuses_before_launching(self):
        ctx = _Ctx(_reply(_lines(CLEAN)), budget=60.0)
        self.assertFalse(rt.run(ctx)['ok'])
        self.assertEqual(ctx.calls, [])


class TestWiring(_Case):

    def test_it_runs_second_and_halts_nothing(self):
        self.assertEqual(legs.LEG_ORDER[:2], ('wizard', 'roundtrip'))
        self.assertNotIn('roundtrip', legs._HALTS_ON_FAILURE)

    def test_the_committed_baseline_parses_and_is_classified(self):
        base = rt.load_baseline()
        self.assertEqual(base.get('schema'), 1)
        for e in base['entries']:
            with self.subTest(entry=e):
                self.assertIn(e['reason'], rt.REASONS)
                self.assertTrue(e['note'].strip(), 'every entry says why')
                self.assertTrue(set(e.get('platforms') or ())
                                <= {'win32', 'darwin'})
