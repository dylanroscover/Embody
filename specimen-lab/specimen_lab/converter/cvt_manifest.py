"""the delivery manifest, {version: 1, files: {dest_rel: record}}. stdlib only, no td: runs in worker threads."""
import hashlib
import json
import os
import threading
import time
from datetime import datetime

_VERSION = 1
# one load or save at a time in this module: a load's open handle makes a save's os.replace fail (and the replace
# a load's open)
_lock = threading.Lock()
# windows refuses os.replace while anything holds the manifest open (dropbox, a virus scanner, an editor), even
# with delete sharing, so a refused replace is retried for about 1.6 s
_REPLACE_WAITS = (0.02, 0.05, 0.1, 0.2, 0.4, 0.8)


def load(path: str) -> dict:
    """the manifest at path, or an empty one when the file is missing.

    a corrupt file, or one in another shape or version, is renamed to <path>.corrupt-<ts>, never deleted.
    """
    with _lock:
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError:
            return {'version': _VERSION, 'files': {}}
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get('version') == _VERSION and isinstance(data.get('files'), dict):
            return data
        # rename, not replace: an older corrupt copy is never overwritten
        os.rename(path, f'{path}.corrupt-{datetime.now():%Y%m%d-%H%M%S-%f}')
        return {'version': _VERSION, 'files': {}}


def save(path: str, data: dict) -> None:
    """write atomically: a temp file in the same folder, then os.replace, retried while something holds the file"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # a temp name per process and thread: two copies of this module (td recompiles a changed dat) have two locks, so
    # they must never share one. a failed save leaves a file that the same thread's next save overwrites
    tmp = f'{path}.{os.getpid()}-{threading.get_ident()}.tmp'
    with _lock:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        for wait in _REPLACE_WAITS:
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(wait)
        os.replace(tmp, path)


def sha1_file(path: str) -> str:
    """hex sha1 of the file, streamed in 4 MB chunks; '' when it cannot be read"""
    digest = hashlib.sha1()
    try:
        with open(path, 'rb') as f:
            while chunk := f.read(4 << 20):
                digest.update(chunk)
    except OSError:
        return ''
    return digest.hexdigest()
