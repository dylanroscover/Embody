"""
Round-trip check for TDXN: what an author set on a live network, and what
differs between two readings of it.

snapshot() asks TouchDesigner alone, never the exporter: a list of names
kept here would be the exporter's own list, and what the exporter does not
know about is what this is for (issue #209). One differ for the product
(TDXNExt.VerifyRoundTrip, the verify_roundtrip tool) and for
test_tdxn_roundtrip_fidelity.
"""
from __future__ import annotations

# viewer and selection state, not authored
UI_FLAGS = {'current', 'selected', 'activeViewer'}
# which parameter page tab is showing
UI_PARS = {'pageindex'}
# DAT types whose text is authored (others compute theirs)
TEXT_TYPES = ('textDAT', 'tableDAT')
# a panel value a .tox keeps that no parameter holds: a legacy field's text
# (a slider's u and a button's state mirror the last click; the value is
# its Value parameters)
PANEL_VALUES = {'fieldCOMP': ('field',)}
# Embot, the mascot Envoy draws on the operator it works on
EMBOT_PREFIX = 'envoy_bot_'

_flag_names = {}


def _dropPendingError():
    """A TD getter can hand back a value with an error still set; the next
    C call then raises SystemError in its place. Take it here."""
    try:
        ''.startswith('')
    except SystemError:
        pass


def _attr(obj, name):
    try:
        value = getattr(obj, name)
    except Exception:
        value = None
    _dropPendingError()
    if isinstance(value, float):
        value = round(value, 9)  # the file keeps 10 decimals
    return value


def flagNames(o, scratch) -> list:
    """Names of the bool attributes Python can set on o's type, read off a
    throwaway of that type made in `scratch`."""
    names = _flag_names.get(o.opType)
    if names is None:
        names = []
        try:
            probe = scratch.create(o.opType, 'verify_flag_probe')
        except Exception:
            # a type this build no longer creates (fontSOP, webDAT)
            _flag_names[o.opType] = names
            return names
        try:
            for a in dir(probe):
                if a.startswith('_') or a in UI_FLAGS:
                    continue
                v = _attr(probe, a)
                if not isinstance(v, bool):
                    continue
                try:
                    setattr(probe, a, v)
                    names.append(a)
                except Exception:
                    pass
                _dropPendingError()
        finally:
            probe.destroy()
        _flag_names[o.opType] = names
    return names


_has_seq = {}


def _sequences(o, scratch) -> dict:
    """{name: numBlocks} of o's built-in sequences. Reading o.seq cooks o,
    and a first cook runs what it drives (a legacy field's callbacks, TD's
    kantanMapper): read only on a type a throwaway shows has one."""
    has = _has_seq.get(o.opType)
    if has is None:
        try:
            probe = scratch.create(o.opType, 'verify_seq_probe')
        except Exception:
            has = True  # a type this build no longer creates: read it
        else:
            try:
                has = bool(list(probe.seq))
            finally:
                probe.destroy()
        _has_seq[o.opType] = has
    return {s.name: s.numBlocks for s in o.seq} if has else {}


def _rel(root, x):
    if x is None:
        return None
    return '.' if x == root else root.relativePath(x)


def parState(p, root=None) -> tuple:
    """What an author set on one parameter: (mode, value, locked)."""
    mode = p.mode.name
    if mode == 'EXPRESSION':
        state = ('EXPRESSION', p.expr)
    elif mode == 'BIND':
        state = ('BIND', p.bindExpr)
    elif mode == 'EXPORT':
        # the value is the exporting CHOP's; who exports is the state
        source = _attr(p, 'exportOP')
        state = ('EXPORT', _rel(root, source) if root is not None else None)
    elif p.isPulse or p.isMomentary:
        state = ('CONSTANT', None)  # a constant pulse carries no state
    else:
        val = p.val
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            # what TD uses: .val can sit outside a clamp that eval()
            # applies, and the file holds what eval() gives
            val = p.eval()
        if isinstance(val, float):
            val = round(val, 9)
        state = ('CONSTANT', val)
    return state + (bool(p.readOnly),)


def customDefs(o) -> dict:
    """{name: definition} of o's custom parameters: what the importer has
    to recreate, as against their values (parState)."""
    defs = {}
    for p in o.customPars:
        d = {name: _attr(p, name) for name in (
            'style', 'label', 'startSection', 'help', 'enableExpr',
            'default', 'defaultExpr')}
        d['page'] = p.page.name
        d['defaultMode'] = getattr(_attr(p, 'defaultMode'), 'name', None)
        if not d['enableExpr']:
            d['enable'] = _attr(p, 'enable')
        if p.isNumber:
            for name in ('min', 'max', 'clampMin', 'clampMax',
                         'normMin', 'normMax'):
                d[name] = _attr(p, name)
        if p.isMenu:
            d['menuSource'] = _attr(p, 'menuSource')
            if not d['menuSource']:  # a sourced menu computes its entries
                d['menuNames'] = list(_attr(p, 'menuNames') or ())
                d['menuLabels'] = list(_attr(p, 'menuLabels') or ())
        defs[p.name] = d
    return defs


def _fillsItself(o) -> bool:
    """A Table DAT whose cells or size an expression computes: Fill By
    Column or Row, or a Set Size table sized by one. Its rows are a
    cook's, as another DAT type's are."""
    if o.opType != 'tableDAT' or o.lock:
        return False
    fill = o.par.fill.eval()
    if fill in ('fillbycol', 'fillbyrow'):
        return True
    return fill.startswith('setsize') and any(
        p.mode.name != 'CONSTANT' for p in (o.par.rows, o.par.cols))


def _opState(root, o, scratch) -> dict:
    """What an author sets on one operator besides its parameters."""
    # only where a page can be authored: TD calls a POP's point page
    # custom once the operator came from a .toe or .tox, and built in on
    # one just created (measured 2025.33230, linePOP)
    authored = hasattr(o, 'appendCustomPage')
    state = {
        'flags': {f: getattr(o, f) for f in flagNames(o, scratch)},
        'inputs': [[(_rel(root, c.owner), c.index) for c in conn.connections]
                   for conn in o.inputConnectors],
        'dock': _rel(root, o.dock),
        'tags': sorted(o.tags),
        'position': (o.nodeX, o.nodeY),
        'size': (o.nodeWidth, o.nodeHeight),
        'color': tuple(round(c, 3) for c in o.color),
        'comment': o.comment,
        'storage': _relocate(dict(o.storage), root),
        'pages': {page.name: [p.name for p in page.pars]
                  for page in o.customPages} if authored else {},
        'defs': customDefs(o) if authored else {},
        'sequences': _sequences(o, scratch),
        'panel': {n: _attr(getattr(o.panel, n), 'val')
                  for n in PANEL_VALUES.get(o.opType, ())},
    }
    if o.isCOMP:
        state['comp_inputs'] = [
            [_rel(root, c.owner) for c in conn.connections]
            for conn in o.inputCOMPConnectors]
    if (o.isDAT and (o.opType in TEXT_TYPES or o.lock)
            and not _fillsItself(o)):
        state['text'] = o.text
    return state


def _health(root, o) -> dict:
    """The three surfaces TD reports red or yellow on, with root's own
    path taken out so a copy elsewhere compares equal."""
    def text(value):
        return (value or '').replace(root.path, '.').strip()
    return {'errors': text(o.errors()), 'warnings': text(o.warnings()),
            'script_errors': text(o.scriptErrors())}


def snapshot(root, scratch, own: bool = False, health: bool = False) -> dict:
    """{relative path: state} for root and everything under it.

    root itself carries its type and parameters only, unless `own`: a copy
    is a different COMP in a different place, a rebuild in place is not.
    `health` adds errors and warnings, which mean something only while the
    network cooks. `scratch` is a COMP to make flag probes in.
    """
    state = {}
    for o in [root] + root.findChildren(includeUtility=True):
        path = _rel(root, o)
        if EMBOT_PREFIX in path:
            continue
        entry = {'type': o.opType, 'pars': {
            p.name: parState(p, root) for p in o.pars()
            if p.name not in UI_PARS}}
        if own or o != root:
            entry.update(_opState(root, o, scratch))
        if health:
            entry['health'] = _health(root, o)
        state[path] = entry
    return state


_CONTAINERS = ('DependDict', 'DependList', 'DependSet')
_SCALARS = (bool, int, float, str, bytes)  # bool first: it is an int
_VECTORS = {'Vector': 'xyz', 'Position': 'xyz', 'Quaternion': 'xyzw',
            'Color': 'rgba'}


class _Held:
    """A storage value _relocate has taken apart: its kind and contents."""
    __slots__ = ('kind', 'value')

    def __init__(self, kind, value):
        self.kind, self.value = kind, value

    def __eq__(self, other):
        return (isinstance(other, _Held) and self.kind == other.kind
                and _same(self.value, other.value))

    __hash__ = None

    def __repr__(self):
        return f'{self.kind} {self.value!r}'


def _relocate(value, root):
    """value with every operator in it as where it sits: relative to root
    inside it, its path outside. A copy or a rebuild holds the copy's own
    operator, which is the same one (palette sweep 2026-12-06)."""
    if type(value).__module__ == 'td' and hasattr(value, 'opType'):
        inside = value == root or value.path.startswith(root.path + '/')
        return _Held('OP', _rel(root, value) if inside else value.path)
    kind, plain = _plain(value)
    if kind in _CONTAINERS or kind == 'Dependency':
        return _Held(kind, _relocate(plain, root))
    if isinstance(value, dict):
        return {k: _relocate(v, root) for k, v in value.items()}
    if type(value) in (list, tuple):  # not a namedtuple: it would not rebuild
        return type(value)(_relocate(v, root) for v in value)
    return value


def _plain(value) -> tuple:
    """(kind, value) to compare by: a TDStoreTools container or a
    tdu.Dependency as what it holds, a tdu.Matrix or vector as its numbers,
    a numpy scalar as its Python value; kind '' for everything else."""
    if isinstance(value, _Held):
        return value.kind, value.value
    name = type(value).__name__
    try:
        if name in _CONTAINERS:
            return name, value.getRaw()
        if name == 'Dependency':
            return name, value.peekVal
        if name == 'Matrix':
            return name, list(value.vals)
        if name in _VECTORS and type(value).__module__ == 'tdu':
            return name, [getattr(value, c) for c in _VECTORS[name]]
        if type(value).__module__ == 'numpy' and value.shape == ():
            return '', value.item()
    except Exception:
        pass
    return '', value


def _same(a, b) -> bool:
    """Equal, and the same kind of thing: 1.0 is not 1, a tuple is not a
    list, a DependDict is not a dict. Python calls each pair equal, and a
    file that retypes a stored value has changed it (issue #209)."""
    (kind_a, a), (kind_b, b) = _plain(a), _plain(b)
    if kind_a != kind_b:
        return False
    try:
        for scalar in _SCALARS:
            if isinstance(a, scalar) or isinstance(b, scalar):
                if not (isinstance(a, scalar) and isinstance(b, scalar)):
                    return False
                # a NaN is not equal to itself
                return a == b or (scalar is float and a != a and b != b)
        if isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
            return (type(a) is type(b) and len(a) == len(b)
                    and all(_same(x, y) for x, y in zip(a, b)))
        if isinstance(a, dict) and isinstance(b, dict):
            return (a.keys() == b.keys()
                    and all(_same(a[k], b[k]) for k in a))
        return a == b
    except Exception:
        return False


def _walk(path, what, a, b, out) -> None:
    (kind_a, plain_a), (kind_b, plain_b) = _plain(a), _plain(b)
    if (kind_a == kind_b and isinstance(plain_a, dict)
            and isinstance(plain_b, dict)):
        for key in sorted(set(plain_a) | set(plain_b), key=str):
            _walk(path, f'{what} {key}'.strip(),
                  plain_a.get(key), plain_b.get(key), out)
    elif not _same(a, b):
        out.append({'path': path, 'what': what, 'before': a, 'after': b})


def diff(a: dict, b: dict) -> list:
    """What differs between two snapshots: [{path, what, before, after}],
    one entry per parameter, flag, storage key and so on."""
    out = []
    for path in sorted(set(a) | set(b)):
        if path not in a or path not in b:
            out.append({'path': path, 'what': 'operator',
                        'before': a.get(path, {}).get('type'),
                        'after': b.get(path, {}).get('type')})
            continue
        _walk(path, '', a[path], b[path], out)
    return out


def describe(entry: dict) -> str:
    return (f"{entry['path']} {entry['what']}: "
            f"{entry['before']!r} -> {entry['after']!r}")


# --- the report VerifyRoundTrip returns ------------------------------------

MAX_DIFFERENCES = 200
MAX_VALUE_CHARS = 300
# the author's own opt-outs: a bare tag drops the COMP, a suffixed one a
# parameter or (dat_content) a DAT's rows
EXCLUDE_TAGS = ('tdxn_exclude', 'tdn_exclude')


def _short(value) -> str:
    text = repr(value)
    if len(text) > MAX_VALUE_CHARS:
        text = text[:MAX_VALUE_CHARS] + '...'
    return text


def _named(paths: list, limit: int = 5) -> str:
    more = f', +{len(paths) - limit} more' if len(paths) > limit else ''
    return ', '.join(paths[:limit]) + more


def _clones(root) -> list:
    """Paths under root of the COMPs TD fills from a master (cloning
    on, a master that is another operator), outermost only."""
    found = []
    for c in root.findChildren():
        if not c.isCOMP:
            continue
        try:
            master = c.par.clone.eval()
            if master is None or master == c:
                continue
            if c.par.enablecloning.eval():
                found.append(_rel(root, c))
        except Exception:
            pass  # a clone expression that raises names no master
    return sorted(c for c in found
                  if not any(c.startswith(x + '/') for x in found))


def _belowTD(before, after) -> bool:
    """A constant under 0.00001 against 0: TD takes such a value as 0
    from Python, so no import can put it back (measured 2025.33230)."""
    return (isinstance(before, tuple) and isinstance(after, tuple)
            and before[0] == after[0] == 'CONSTANT'
            and before[2] == after[2]
            and isinstance(before[1], float) and after[1] == 0
            and 0 < abs(before[1]) < 1e-5)


def _optedOut(state: dict) -> tuple:
    """(paths of excluded COMPs, {path: names opted out}) read off the
    exclude tags the author put on the original."""
    comps, names = [], {}
    for path, entry in state.items():
        for tag in entry.get('tags', ()):
            head, _, name = tag.partition(':')
            if head not in EXCLUDE_TAGS:
                continue
            if name:
                names.setdefault(path, set()).add(
                    'text' if name == 'dat_content' else f'pars {name}')
            else:
                comps.append(path)
    return comps, names


def report(original, rebuilt, scratch, ignore=(),
           storage: bool = True) -> dict:
    """What a rebuild that has not cooked lost or changed against the live
    original, and what such a rebuild cannot show.

    `ignore` holds (path, what) the caller keeps outside the file itself;
    a `what` there also covers what is below it ('defs Build' covers
    'defs Build label'). `storage` False: the export carried no storage.
    """
    a, b = snapshot(original, scratch), snapshot(rebuilt, scratch)
    excluded, opted = _optedOut(a)
    clones = _clones(original)
    ignore = set(ignore)
    found, exported, tiny = [], [], []
    for d in diff(a, b):
        path, what = d['path'], d['what']
        if any(path == x or path.startswith(x + '/') for x in excluded):
            continue
        if any(path.startswith(x + '/') for x in clones):
            continue
        if what in opted.get(path, ()):
            continue
        words = what.split(' ')
        if any((path, ' '.join(words[:n])) in ignore
               for n in range(1, len(words) + 1)):
            continue
        if not storage and words[0] == 'storage':
            continue
        before = d['before']
        if (what.startswith('pars ') and isinstance(before, tuple)
                and before[0] == 'EXPORT'):
            exported.append(f'{path}:{what[5:]}')
            continue
        if what.startswith('pars ') and _belowTD(before, d['after']):
            tiny.append(f'{path}:{what[5:]}')
            continue
        found.append(d)
    locked = sorted(
        path for path, entry in a.items()
        if entry.get('flags', {}).get('lock')
        and not entry['type'].endswith('DAT'))
    not_compared = ['errors and warnings, and anything a cook builds: '
                    'the rebuild does not cook',
                    'the file link of a DAT: the rebuild is given the '
                    'text, never a second link to your file']
    if exported:
        not_compared.append(
            f'{len(exported)} parameter(s) a CHOP exports to; an export '
            f'binds when its CHOP cooks: {_named(exported)}')
    if locked:
        not_compared.append(
            f'the frozen data of {len(locked)} locked operator(s), which '
            f'no .tdxn holds: {_named(locked)}')
    filled = sorted(
        path for path, entry in a.items()
        if entry['type'] == 'tableDAT' and 'text' not in entry
        and 'flags' in entry)
    if filled:
        not_compared.append(
            f'the rows of {len(filled)} table(s) an expression fills or '
            f'sizes: {_named(filled)}')
    if clones:
        not_compared.append(
            f'what is inside {len(clones)} clone(s), which TD fills from '
            f'the master: {_named(clones)}')
    if tiny:
        not_compared.append(
            f'{len(tiny)} value(s) under 0.00001, which TD takes as 0 '
            f'from Python: {_named(tiny)}')
    if not storage:
        not_compared.append(
            'storage: Embed Storage is off for this COMP, so its file '
            'holds none')
    if excluded:
        not_compared.append(
            f'{len(excluded)} COMP(s) tagged out of the export: '
            f'{_named(sorted(excluded))}')
    return {
        'operators': len(a),
        'total': len(found),
        'differences': [
            {'path': d['path'], 'what': d['what'],
             'before': _short(d['before']), 'after': _short(d['after'])}
            for d in found[:MAX_DIFFERENCES]],
        'not_compared': not_compared,
    }
