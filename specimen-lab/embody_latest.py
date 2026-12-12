"""Keeps Specimens.toe on the repo's newest Embody build.

On start, reads ../release/embody-release.json (written by every dev save of
Embody) and, when its version is newer than the Embody in this project, swaps
the release .tox in after a sha256 check: the same in-place reload Embody's
updater does, which keeps Embody's settings. Waits for the startup rebuild of
the TDXN COMPs first, since a reload cancels the old instance's queued work.
"""
import hashlib
import json
import os

START_DELAY = 600  # frames: past Embody's frame-60 TDXN rebuild and its settle


def onStart():
    run('args[0]()', ensureLatest, delayFrames=START_DELAY)


def release():
    """(tox path, version, sha256) of the newest dev build."""
    folder = os.path.normpath(os.path.join(project.folder, '..', 'release'))
    with open(os.path.join(folder, 'embody-release.json'), encoding='utf-8') as f:
        m = json.load(f)
    return os.path.join(folder, m['asset']).replace('\\', '/'), str(m['version']), m['sha256']


def versionKey(v):
    return tuple(int(x) for x in str(v).split('.') if x.isdigit())


def ensureLatest():
    path, version, sha = release()
    emb = op('/Embody')
    # never downgrade: an older checkout's release/ must not replace a newer build
    if emb is not None and versionKey(emb.par.Version.eval()) >= versionKey(version):
        return
    with open(path, 'rb') as f:
        if hashlib.sha256(f.read()).hexdigest() != sha:
            debug('embody_latest: %s does not match its manifest sha256; not loaded' % path)
            return
    if emb is None:
        op('/').loadTox(path)
        debug('embody_latest: loaded Embody %s' % version)
        return
    if emb.par.Envoyenable.eval():
        emb.ext.Envoy.Stop()  # frees the port and the registry entry before the reload
    debug('embody_latest: Embody %s -> %s' % (emb.par.Version.eval(), version))
    p = emb.par.externaltox
    was = p.readOnly
    p.readOnly = False
    p.val = path
    p.readOnly = was
    emb.par.reloadcustom = False
    emb.par.reloadbuiltin = False
    emb.par.enableexternaltox = True
    emb.par.enableexternaltoxpulse.pulse()
