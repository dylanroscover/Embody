"""find delivery candidates under the video and still roots. stdlib only, no td: runs in worker threads."""
import ctypes
import os
import re
import stat
import time
from collections import defaultdict
from typing import Optional

VIDEO_EXTS = ('.mp4', '.mov')
# a video's name says its rate: every video is delivered at 60 fps (2026-11-05); a look at Frame Rate 30 names its
# videos _30fps instead, the 30 fps set that stays beside the 60 fps one (2026-11-06)
VIDEO_SUFFIX = '_60fps'
STILL_EXTS = ('.png',)
# offline, recall on open, recall on data access: the bytes are not on this machine
_CLOUD_BITS = 0x1000 | 0x40000 | 0x400000
# dropbox's names for both sides of a sync conflict, on files and folders: "(PC's conflicted copy 2026-11-02)",
# "(Selective Sync Conflict)", "(Case Conflict)"
_CONFLICTED = re.compile(r'\([^()]*conflict[^()]*\)', re.IGNORECASE)

_kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
_kernel32.GetFileAttributesW.argtypes = (ctypes.c_wchar_p,)
_kernel32.GetFileAttributesW.restype = ctypes.c_uint32


def scan(video_root: str, still_root: str, settings: dict) -> list[dict]:
    """one dict per file under the roots, skipped files included with their skip_reason.

    look is the file's folder under its root, such as '01 Intro' or 'Wall A\\Loops', and dest_rel is
    look\\name, a video's as <name>_60fps.mov, so the destination mirrors the tree. kind comes from the
    root, so a png beside the videos is not a still. a root of '' is not scanned. settings: 'panorama'
    (process/copy/skip), an optional 'exclude' list of folders to leave out, such as the project, destination
    and scratch folders, optional 'suffixes', {look: '_30fps'} for the looks whose videos go out at 30 fps, and an
    optional 'suffix' for the looks not listed (a look scanned for the first time has no settings of its own yet).
    """
    now = time.time()
    exclude = {os.path.normcase(os.path.abspath(p)) for p in settings.get('exclude', ()) if p}
    suffixes = defaultdict(lambda: settings.get('suffix', VIDEO_SUFFIX),
                           {os.path.normcase(look): s for look, s in settings.get('suffixes', {}).items()})
    items = []
    for kind, root in (('video', video_root), ('still', still_root)):
        if root:
            _walk(os.path.abspath(root), '', kind, settings['panorama'], exclude, now, items, suffixes)
    return items


def stable(item: dict, prev_item: Optional[dict], stable_secs: float) -> bool:
    """true when size and mtime match an observation made at least stable_secs earlier"""
    return (prev_item is not None
            and (item['size'], item['mtime']) == (prev_item['size'], prev_item['mtime'])
            and item['scanned'] - prev_item['scanned'] >= stable_secs)


def is_panorama(name: str) -> bool:
    """true for a *_P.png panorama still"""
    return name.lower().endswith('_p.png')


def _walk(folder: str, look: str, kind: str, panorama: str, exclude: set, now: float, items: list,
          suffixes: dict) -> None:
    with os.scandir(folder) as it:
        entries = sorted(it, key=lambda e: e.name.casefold())
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            items.append(_file(entry.path, kind, look, panorama, now,
                               suffixes[os.path.normcase(look)]))
        elif not entry.name.startswith('.') and os.path.normcase(entry.path) not in exclude:
            sub = os.path.join(look, entry.name)
            try:
                reason = _folder_skip_reason(entry)
                if not reason:
                    _walk(entry.path, sub, kind, panorama, exclude, now, items, suffixes)
            except OSError as e:
                reason = f'unreadable folder: {e}'
            if reason:
                items.append(_item(entry.path, kind, sub, now, reason))


def _folder_skip_reason(entry: os.DirEntry) -> Optional[str]:
    # win32 drops a trailing dot (the folder reads as its twin) and a trailing space (it cannot be created at the
    # destination)
    if entry.name.endswith(('.', ' ')):
        return 'name ends with a dot or space'
    # a junction can point anywhere, up the tree included
    if entry.stat(follow_symlinks=False).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT:
        return 'junction'
    return None


def _file(path: str, kind: str, look: str, panorama: str, now: float, suffix: str) -> dict:
    reason = _skip_reason(os.path.basename(path), kind, look, panorama)
    size, mtime, cloud_only = 0, 0.0, False
    try:
        # os.stat, not the cached directory entry: ntfs updates the entry's size lazily while a file is written
        st = os.stat(path)
        size, mtime = st.st_size, st.st_mtime
        cloud_only = reason is None and bool(_attributes(path) & _CLOUD_BITS)
    except OSError as e:
        reason = f'unreadable: {e}'
    return _item(path, kind, look, now, reason, size, mtime, cloud_only, suffix)


def _item(path: str, kind: str, look: str, now: float, reason: Optional[str],
          size: int = 0, mtime: float = 0.0, cloud_only: bool = False, suffix: str = VIDEO_SUFFIX) -> dict:
    name = os.path.basename(path)
    out_name = (os.path.splitext(name)[0] + suffix + '.mov') if kind == 'video' else name
    return {'path': path, 'kind': kind, 'look': look, 'name': name,
            'dest_rel': None if reason else os.path.join(look, out_name),
            'size': size, 'mtime': mtime, 'cloud_only': cloud_only, 'skip_reason': reason, 'scanned': now}


def _skip_reason(name: str, kind: str, look: str, panorama: str) -> Optional[str]:
    low = name.lower()
    if low == 'desktop.ini':
        return 'desktop.ini'
    if name.startswith('.'):
        return 'dotfile'
    if low.endswith('.partial'):
        return 'partial'
    if name.startswith('~$'):
        return 'lock file'
    if os.path.splitext(low)[1] not in (VIDEO_EXTS if kind == 'video' else STILL_EXTS):
        return f'not a {kind} file'
    if not look:
        return 'no look folder'
    # an unpaired surrogate: ntfs allows it, utf-8 (the manifest, dropbox) does not
    if any('\ud800' <= c <= '\udfff' for c in look + name):
        return 'name is not valid unicode'
    if _CONFLICTED.search(os.path.join(look, name)):
        return 'dropbox conflicted copy'
    if panorama == 'skip' and is_panorama(name):
        return 'panorama'
    return None


def _attributes(path: str) -> int:
    attrs = _kernel32.GetFileAttributesW(path)
    if attrs == 0xFFFFFFFF:
        raise ctypes.WinError(ctypes.get_last_error())
    return attrs
