"""
Smoke leg `roundtrip`: every TD palette component and every committed
specimen through op.Embody.VerifyRoundTrip, on the build under test, judged
against a committed baseline of the differences we accept.

The TD side (_roundtrip_td.py, staged as smoke_bootstrap.py) runs in a
virgin TD of its own, so it never touches the smoke TD and the smoke TD's
upgrade leg cannot leave it on an older build. A difference is keyed by
(item, operator path, what) -- never its value. A baseline entry's three
fields may be fnmatch patterns ('*/docsHelper'), one entry for a class of
differences. The leg fails on:
  - a difference the baseline does not list (a round-trip regression)
  - a td_limit, legacy_name or bug entry that no longer reproduces on the
    platform and TD build it was recorded on (delete it: the baseline only
    shrinks); a hardware or runtime one is reported, since what is plugged
    in or running decides it
  - an item that errored, a run that never ended, or a sweep of nothing

A specimen exists here only as its .tdxn, so its check is import, export,
import: weaker than a palette item's, which starts from a real .tox.

Refresh the baseline from a run (keeps each kept entry's reason, marks new
ones UNCLASSIFIED for a human to fill in, drops stale ones):

    python dev/release_testing/smoke_legs/roundtrip.py <run_dir>/roundtrip.jsonl
"""

from __future__ import annotations

import fnmatch
import json
import os
import sys

FLAG = 'roundtrip.jsonl'
_TD_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          '_roundtrip_td.py')
BASELINE = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'roundtrip_baseline.json')
# boot + catalogs + ~260 items: 12 min on the Windows dev box, room for a
# slower Mac; only a wedge ever reaches it
TIMEOUT_S = 2400.0
# why a difference may stand; anything else is a bug to fix, not to list
REASONS = {
    'td_limit': 'TD cannot recreate it from Python',
    'legacy_name': 'a custom parameter named before TD naming rules',
    'hardware': 'needs a device, driver or service this machine lacks',
    'runtime': 'state a network only has once it cooks or runs',
    'bug': 'a real Embody bug, tracked by the issue in note',
}
UNCLASSIFIED = 'UNCLASSIFIED'
# reasons a run decides by itself: one that stops reproducing was fixed
RATCHETED = ('td_limit', 'legacy_name', 'bug')
PLATFORMS = ('win32', 'darwin')


def parse(text):
    """roundtrip.jsonl -> {'begin', 'results' {item: record}, 'end',
    'fatal', 'last_started'}."""
    out = {'begin': None, 'results': {}, 'end': None, 'fatal': None,
           'last_started': None}
    for line in (text or '').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue  # a line cut by the deadline
        if 'begin' in rec:
            out['begin'] = rec
        elif 'starting' in rec:
            out['last_started'] = rec['starting']
        elif 'item' in rec:
            out['results'][rec['item']] = rec
        elif 'end' in rec:
            out['end'] = rec['end']
        elif 'fatal' in rec:
            out['fatal'] = rec['fatal']
    return out


def keys(record):
    """{(item, path, what)} of one item's differences."""
    return {(record['item'], d['path'], d['what'])
            for d in record.get('differences') or ()}


def load_baseline(path=BASELINE):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _applies(entry, platform):
    return not entry.get('platforms') or platform in entry['platforms']


def _key(entry):
    return (entry['item'], entry['path'], entry['what'])


def _matches(entry, key):
    return all(fnmatch.fnmatchcase(k, p) for k, p in zip(key, _key(entry)))


def _found(run):
    """{(item, path, what)} of every item that did not error."""
    out = set()
    for rec in run['results'].values():
        if not rec.get('error'):
            out |= keys(rec)
    return out


def _reproduces(entry, found, swept):
    """None when the run swept no item the entry names, else whether it
    found a difference the entry matches."""
    if not any(fnmatch.fnmatchcase(i, entry['item']) for i in swept):
        return None
    return any(_matches(entry, k) for k in found)


def compare(run, baseline, platform):
    """{'new': [...], 'stale': [(item, path, what, reason)], 'errors',
    'truncated', 'unclassified', 'strict': bool} for one parsed run."""
    begin = run['begin'] or {}
    recorded = (baseline.get('recorded') or {}).get(platform) or {}
    # a stale entry fails only where it was recorded: another TD build may
    # differ for reasons of its own, and those are reported, not gated
    strict = (bool(recorded)
              and recorded.get('td_build') == str(begin.get('td_build')))
    listed = [e for e in baseline.get('entries') or ()
              if _applies(e, platform)]
    errors, truncated = [], []
    for item, rec in sorted(run['results'].items()):
        if rec.get('error'):
            errors.append(f"{item}: {rec['error']}")
        elif rec.get('total', 0) > len(rec.get('differences') or ()):
            truncated.append(f"{item}: {rec['total']} differences, "
                             f"{len(rec['differences'])} shown")
    found, swept = _found(run), set(run['results'])
    new = sorted(k for k in found
                 if not any(_matches(e, k) for e in listed))
    stale = sorted(_key(e) + (e.get('reason'),) for e in listed
                   if _reproduces(e, found, swept) is False)
    unclassified = sorted(_key(e) for e in listed
                          if e.get('reason') not in REASONS)
    return {'new': new, 'stale': stale, 'errors': errors,
            'truncated': truncated, 'unclassified': unclassified,
            'strict': strict}


def _detail(rows, record_of=None, limit=12):
    lines = []
    for k in rows[:limit]:
        if isinstance(k, tuple):
            item, path, what = k[:3]
            d = next((d for d in (record_of(item) or {}).get('differences')
                      or () if (d['path'], d['what']) == (path, what)),
                     None) if record_of else None
            lines.append(f'{item} {path} {what}'
                         + (f": {d['before']} -> {d['after']}" if d else ''))
        else:
            lines.append(str(k))
    if len(rows) > limit:
        lines.append(f'+{len(rows) - limit} more')
    return '; '.join(lines)


def judge(run, baseline, platform, version):
    """[{'step', 'ok', 'detail'}] for one parsed run."""
    steps = []

    def step(name, ok, detail=''):
        steps.append({'step': name, 'ok': bool(ok), 'detail': detail})

    begin = run['begin'] or {}
    step('the TD side ran', not run['fatal'] and run['begin'] is not None,
         run['fatal'] or ('' if run['begin'] else 'no begin line'))
    step('the build under test', begin.get('version') == version,
         f"swept {begin.get('version')}, expected {version}")
    count = len(run['results'])
    step('every item swept',
         count > 0 and run['end'] == count == begin.get('begin'),
         f"{count} of {begin.get('begin')} items"
         + ('' if run['end'] is not None else
            f", wedged after starting {run['last_started']}"))
    if not run['results']:
        return steps
    c = compare(run, baseline, platform)

    def record_of(item):
        return run['results'].get(item)

    step('no item errored', not c['errors'], _detail(c['errors']))
    step('no item has too many differences to compare',
         not c['truncated'], _detail(c['truncated']))
    step('no difference the baseline does not list', not c['new'],
         _detail(c['new'], record_of))
    step('every baseline entry has a reason', not c['unclassified'],
         _detail(c['unclassified']))
    gated = [k for k in c['stale'] if c['strict'] and k[3] in RATCHETED]
    reported = [k for k in c['stale'] if k not in gated]
    detail = _detail(gated)
    if reported:
        detail += ('; ' if detail else '') + (
            'not gated (' + ('hardware or runtime state'
                             if c['strict'] else
                             'recorded on another TD build')
            + '): ' + _detail(reported))
    step('no baseline entry has stopped reproducing', not gated, detail)
    return steps


def run(ctx):
    try:
        if ctx['budget']() < TIMEOUT_S:
            return {'ok': False, 'steps': [],
                    'error': f"{ctx['budget']():.0f}s left in the run, "
                             f"needs {TIMEOUT_S:.0f}s"}
        baseline = load_baseline()
        out = ctx['fresh_td'](
            _TD_SCRIPT, FLAG, TIMEOUT_S,
            lambda t: '"end"' in t or '"fatal"' in t)
        ctx['log'](f"roundtrip: run dir {out['dir']}")
        parsed = parse(out['text'])
        steps = judge(parsed, baseline, ctx['platform'],
                      ctx['build'].get('version'))
        steps.append({'step': 'its TD quit',
                      'ok': bool((out['teardown'] or {}).get('ok')),
                      'detail': (out['teardown'] or {}).get('message', '')})
        return {'ok': all(s['ok'] for s in steps), 'steps': steps,
                'error': '', 'run_dir': out['dir'],
                'items': len(parsed['results']),
                'teardown': out['teardown']}
    except Exception as e:  # a leg never raises
        return {'ok': False, 'steps': [],
                'error': f'{type(e).__name__}: {e}'}


def _withPlatforms(entry, platforms):
    """entry for `platforms`; None for none, no key for all."""
    platforms = sorted(set(platforms))
    if not platforms:
        return None
    out = {k: v for k, v in entry.items() if k != 'platforms'}
    if set(platforms) != set(PLATFORMS):
        out['platforms'] = platforms
    return out


def refresh(run, baseline, platform):
    """The baseline after one run on `platform`. An entry this run still
    matches keeps its reason; a ratcheted one it swept and no longer
    matches loses this platform (dropped when no other has it); an entry another
    platform has that this run matches gains this one; a difference no
    entry matches arrives UNCLASSIFIED. Items not swept are left alone."""
    begin = run['begin'] or {}
    found, swept = _found(run), set(run['results'])
    entries = []
    for e in baseline.get('entries') or ():
        on = list(e.get('platforms') or PLATFORMS)
        seen = _reproduces(e, found, swept)
        if seen is True and platform not in on:
            e = _withPlatforms(e, on + [platform])
        # only a ratcheted entry narrows: hardware and runtime ones come and
        # go between runs, and the gate never fails them for it
        elif (seen is False and platform in on
              and e.get('reason') in RATCHETED):
            e = _withPlatforms(e, [p for p in on if p != platform])
        if e is not None:
            entries.append(e)
    for k in sorted(found):
        if not any(_matches(e, k) and _applies(e, platform)
                   for e in entries):
            entries.append({'item': k[0], 'path': k[1], 'what': k[2],
                            'reason': UNCLASSIFIED, 'note': '',
                            'platforms': [platform]})
    recorded = dict(baseline.get('recorded') or {})
    recorded[platform] = {'td_build': str(begin.get('td_build')),
                          'version': begin.get('version')}
    return {'schema': 1, 'recorded': recorded,
            'entries': sorted(entries, key=lambda e: (
                e['item'], e['path'], e['what']))}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__)
        return 2
    with open(argv[0], encoding='utf-8') as f:
        parsed = parse(f.read())
    if parsed['fatal'] or parsed['end'] is None:
        print('refusing: the run did not finish', file=sys.stderr)
        return 1
    platform = (parsed['begin'] or {}).get('platform') or sys.platform
    try:
        baseline = load_baseline()
    except FileNotFoundError:
        baseline = {}
    new = refresh(parsed, baseline, platform)
    with open(BASELINE, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(new, f, indent=1)
        f.write('\n')
    todo = sum(1 for e in new['entries'] if e['reason'] not in REASONS)
    print(f"{len(new['entries'])} entries, {todo} to classify -> {BASELINE}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
