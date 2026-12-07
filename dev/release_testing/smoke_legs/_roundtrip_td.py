"""
TD side of the `roundtrip` smoke leg: staged as smoke_bootstrap.py in a run
dir of its own, so the template's execute DAT runs THIS instead of the smoke.

Installs the build under test headless (no Envoy, no git, no Convoy), waits
for its catalogs, then runs op.Embody.VerifyRoundTrip on every TD palette
component and every committed specimen, one per step with frames between.
Writes roundtrip.jsonl beside the .toe for smoke_legs/roundtrip.py to judge:

    {"begin": N, "version", "td_build", "platform", "skipped": [...]}
    {"starting": item}            before each item, so a wedge names it
    {"item": item, "operators", "total", "differences", ...}
    {"end": N}                    or {"fatal": msg}

A palette item is a .tox loaded into a COMP that does not cook; a specimen
is its .tdxn imported into one. Deletes nothing outside its own operators.
"""
import json
import os
import sys
import time

FLAG = 'roundtrip.jsonl'
SEED = {'Embody': 0, 'Embody - AI Coding Assistant Integration': 1,
        'Envoy -- Git Repository Recommended': 3, '__smoke_sentinel__': 0}
# frames, not seconds: init and the catalog load are frame-scheduled
INIT_POLLS = 600        # x10 frames
STEP_FRAMES = 5
S = {'queue': [], 'done': 0}


def _write(record):
    with open(os.path.join(project.folder, FLAG), 'a', encoding='utf-8') as f:
        f.write(json.dumps(record, default=repr) + '\n')
        f.flush()


def _fatal(msg):
    import traceback
    _write({'fatal': '%s\n%s' % (msg, traceback.format_exc())})


def _emb():
    return op(me.fetch('emb'))


def onStart():
    open(os.path.join(project.folder, FLAG), 'w').close()
    run("args[0]()", _install, delayFrames=1)


def _install():
    try:
        with open(os.path.join(project.folder, 'smoke_run.json'),
                  encoding='utf-8') as f:
            cfg = json.load(f)
        me.store('repo', cfg['repo_root'])
        if op('/Embody'):
            op('/Embody').destroy()
        emb = op('/').loadTox(cfg['tox_path'])
        emb.store('_smoke_test_responses', dict(SEED))
        me.store('emb', emb.path)
        run("args[0](args[1])", _settle, 0, delayFrames=10)
    except Exception:
        _fatal('install failed')


def _settle(n):
    """Init done, setup applied once, catalogs loaded: the state a user's
    export runs in."""
    try:
        emb = _emb()
        if not emb.fetch('_init_complete', False):
            pass
        elif not me.fetch('setup', False):
            me.store('setup', True)
            win = emb.op('window_wizard')
            if win is not None:
                win.par.winclose.pulse()
            emb.ext.Embody._applyWizardSetup(
                mode='auto', assistant='none', git='gitskip',
                externalize='skip', convoy='disable')
        else:
            tdxn = emb.ext.TDXN
            if tdxn._divergent_loaded and tdxn._palette_catalog:
                win = emb.op('window_wizard')
                if win is not None and win.isOpen:
                    win.par.winclose.pulse()
                run("args[0]()", _begin, delayFrames=30)
                return
        if n > INIT_POLLS:
            _write({'fatal': 'Embody never settled: init %s, catalogs %s' % (
                emb.fetch('_init_complete', False),
                bool(emb.ext.TDXN._palette_catalog))})
            return
        run("args[0](args[1])", _settle, n + 1, delayFrames=10)
    except Exception:
        _fatal('settle failed')


def _items(emb, repo):
    """(palette .tox and specimen .tdxn items, palette .tox skipped).
    The palette list skips what the product's own catalog scan skips:
    components that open a modal, force the frame rate or wedge TD."""
    cat = emb.op('CatalogManagerExt').module
    blocked = cat._PALETTE_SCAN_BLOCKLIST
    prefixes = cat._PALETTE_SCAN_BLOCKLIST_PREFIXES
    items, skipped = [], []
    pal = app.paletteFolder
    for d, _, files in os.walk(pal):
        for name in files:
            if not name.endswith('.tox'):
                continue
            full = os.path.join(d, name)
            rel = os.path.relpath(full, pal).replace('\\', '/')
            stem = os.path.splitext(name)[0].lower()
            if stem in blocked or stem.startswith(prefixes):
                skipped.append('palette/' + rel)
            else:
                items.append(('palette/' + rel, full))
    spec = os.path.join(repo, 'specimens')
    for d, _, files in os.walk(spec):
        for name in files:
            if name.endswith('.tdxn'):
                full = os.path.join(d, name)
                rel = os.path.relpath(full, spec).replace('\\', '/')
                items.append(('specimen/' + rel, full))
    return sorted(items), sorted(skipped)


def _begin():
    try:
        emb = _emb()
        # nested palette clones export in full, as a user who picks Full
        # Export gets; Ask would open a dialog per component
        emb.par.Tdxnpalettehandling = 'fullexport'
        items, skipped = _items(emb, me.fetch('repo'))
        S['queue'] = items
        _write({'begin': len(items), 'version': emb.par.Version.eval(),
                'td_build': app.build, 'platform': sys.platform,
                'palette': app.paletteFolder, 'skipped': skipped})
        holder = op('/').create(baseCOMP, 'roundtrip_sweep')
        holder.nodeX, holder.nodeY = 0, -600
        holder.allowCooking = False
        me.store('holder', holder.path)
        run("args[0]()", _step, delayFrames=STEP_FRAMES)
    except Exception:
        _fatal('begin failed')


def _palette(emb, holder, path):
    wrapper = holder.create(baseCOMP, 'w')
    cat = emb.ext.CatalogManager
    cat._snapshotTimeState()
    try:
        wrapper.allowCooking = False
        wrapper.loadTox(path)
        kids = wrapper.children
        comp = kids[0] if len(kids) == 1 and kids[0].isCOMP else wrapper
        return emb.VerifyRoundTrip(comp.path)
    finally:
        cat._restoreTimeState()
        if wrapper.valid:
            wrapper.destroy()


def _specimen(emb, holder, path):
    mod = emb.op('TDXNExt').module
    with open(path, encoding='utf-8') as f:
        doc = mod.tdxn_load(f.read())
    wrapper = holder.create(baseCOMP, 'w')
    try:
        wrapper.allowCooking = False
        name = doc.get('network_path', '/specimen').rstrip('/').split('/')[-1]
        comp = wrapper.create(doc.get('type') or 'baseCOMP', name)
        comp.allowCooking = False
        r = emb.ext.TDXN.ImportNetwork(target_path=comp.path, tdn=doc,
                                       clear_first=True)
        if not r.get('success'):
            return {'error': 'import failed: %s' % r.get('error')}
        return emb.VerifyRoundTrip(comp.path)
    finally:
        if wrapper.valid:
            wrapper.destroy()


def _step():
    try:
        if not S['queue']:
            _write({'end': S['done']})
            return
        item, path = S['queue'].pop(0)
        _write({'starting': item})
        emb, holder = _emb(), op(me.fetch('holder'))
        t = time.perf_counter()
        try:
            if item.startswith('palette/'):
                result = _palette(emb, holder, path)
            else:
                result = _specimen(emb, holder, path)
        except Exception as e:
            result = {'error': 'raised %s: %s' % (type(e).__name__, e)}
        result.pop('not_compared', None)
        result['item'] = item
        result['seconds'] = round(time.perf_counter() - t, 2)
        _write(result)
        S['done'] += 1
        run("args[0]()", _step, delayFrames=STEP_FRAMES)
    except Exception:
        _fatal('step failed')


def onCreate():
    return


def onExit():
    return


def onFrameStart(frame):
    return


def onFrameEnd(frame):
    return


def onPlayStateChange(state):
    return


def onDeviceChange():
    return


def onProjectPreSave():
    return


def onProjectPostSave():
    return
