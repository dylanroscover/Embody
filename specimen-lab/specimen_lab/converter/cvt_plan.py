"""decide one action per scan candidate. stdlib only, no td: runs in worker threads."""
import hashlib
import json
import os
from typing import Optional

# statuses whose output reached the destination; 'changed' is a delivery whose source changed or whose output
# went missing since
_DELIVERED = ('delivered', 'adopted', 'changed')


def settings_hash(resolved: dict) -> str:
    """sha1 of the resolved settings as canonical json, so key order never changes it"""
    return hashlib.sha1(json.dumps(resolved, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def destination(item: dict, dest_root: str, roots: dict, renames: Optional[dict] = None) -> tuple[str, str]:
    """(path, root) an item delivers to: <dest_root>\\<dest_rel>, or <root>\\<dest_rel without its top folder> when
    roots ({top-level source folder: destination root}) maps that folder, ignoring case. renames ({top-level source
    folder: [(old, new), ...]}) replaces each old with its new in the folder's file names, the first occurrence, pair by
    pair; the manifest key stays dest_rel."""
    top, _, rest = item['dest_rel'].partition(os.sep)
    root = {os.path.normcase(k): v for k, v in roots.items()}.get(os.path.normcase(top))
    path, root = (os.path.join(root, rest), root) if root else (os.path.join(dest_root, item['dest_rel']), dest_root)
    folder, name = os.path.split(path)
    for old, new in {os.path.normcase(k): v for k, v in (renames or {}).items()}.get(os.path.normcase(top), ()):
        name = name.replace(old, new, 1)
    return os.path.join(folder, name), root


def plan(candidates: list[dict], manifest: dict, dest_root: str, policy: dict,
         settings_hashes: dict, roots: Optional[dict] = None, renames: Optional[dict] = None) -> list[dict]:
    """one {action, item, reason} per candidate, in candidate order.

    action: render or adopt (the caller queues these), or wait, skip, changed, settings_changed, conflict or failed
    (gave up after max_attempts), which are only reported.
    policy: on_changed (flag/redeliver), on_foreign (adopt/conflict), max_attempts.
    settings_hashes: {(look, kind): hash}. each candidate carries 'stable' from cvt_scan.stable()
    (missing counts as not stable) and may carry a 'sha1' to compare with its record.
    roots: top-level source folders that deliver to a root of their own, renames their file-name prefix swaps (see
    destination()).
    """
    paths_by_dest = {}
    for item in candidates:
        if not item['skip_reason']:
            paths_by_dest.setdefault(os.path.normcase(item['dest_rel']), []).append(item['path'])
    # ntfs ignores case, so a look or file renamed only in case keeps its record
    records = {os.path.normcase(rel): record for rel, record in manifest['files'].items()}
    actions = []
    for item in candidates:
        if item['skip_reason']:
            action, reason = 'skip', item['skip_reason']
        else:
            key = os.path.normcase(item['dest_rel'])
            others = [p for p in paths_by_dest[key] if p != item['path']]
            path, root = destination(item, dest_root, roots or {}, renames)
            if others:
                action, reason = 'conflict', 'same destination as ' + '; '.join(others)
            elif root != dest_root and not os.path.isdir(root):
                # as with a missing Destination: nothing renders toward it, and no delivery reads as output missing
                action, reason = 'skip', f'destination root missing: {root}'
            else:
                try:
                    action, reason = _decide(item, records.get(key), path, policy, settings_hashes)
                except (KeyError, TypeError, ValueError, AttributeError, OSError) as e:
                    # a malformed record or an unreadable destination stops this file, not every file
                    action, reason = 'conflict', f'cannot plan this file: {type(e).__name__}: {e}'
        actions.append({'action': action, 'item': item, 'reason': reason})
    return actions


def _decide(item: dict, record: Optional[dict], out_path: str, policy: dict,
            settings_hashes: dict) -> tuple[str, str]:
    out_size = _size(out_path)
    if record is None:
        if out_size is None:
            return _gate(item, 'render', 'new')
        return _on_foreign(item, policy, 'destination file has no record')
    changed = _source_diff(item, record['source'])
    if record['status'] in _DELIVERED:
        if out_size is not None and out_size != record['output']['size']:
            return 'conflict', f"output is {out_size} bytes, the record says {record['output']['size']}"
        if changed:
            return _on_changed(item, policy, f'source changed: {changed}')
        if out_size is None:
            # an unsynced, renamed or unmounted destination looks the same as a deleted output
            return _on_changed(item, policy, 'output missing')
        if record['settings_hash'] != settings_hashes[(item['look'], item['kind'])]:
            return 'settings_changed', 'look settings differ from the delivery'
        return 'skip', 'up to date'
    # queued, rendering or failed. a redelivery leaves the previous output in place, so a file of the recorded
    # size is ours; a rejected adoption (failed after 0 attempts) has no output of its own
    own_size = (record.get('output') or {}).get('size') if record['attempts'] else None
    if out_size is not None and out_size != own_size:
        if record['status'] == 'failed':
            return 'conflict', 'destination file exists but the record is failed'
        # a delivery that finished but was never recorded: td died or the manifest save failed after os.replace
        return _on_foreign(item, policy, f"destination file exists but the record is {record['status']}")
    if changed:
        return _gate(item, 'render', f'source changed: {changed}')
    if record['attempts'] < policy['max_attempts']:
        attempt = f"attempt {record['attempts'] + 1} of {policy['max_attempts']}"
        return _gate(item, 'render', f"retry after {record['status']}, {attempt}")
    # not skip: that also means up to date, and a delivery that failed for good must stand out
    return 'failed', f"gave up after {record['attempts']} attempts: {record['error']}"


def _on_changed(item: dict, policy: dict, reason: str) -> tuple[str, str]:
    if policy['on_changed'] == 'redeliver':
        return _gate(item, 'render', reason)
    return 'changed', reason


def _on_foreign(item: dict, policy: dict, reason: str) -> tuple[str, str]:
    # the caller verifies an adopted file against its source before recording it
    if policy['on_foreign'] == 'adopt':
        return _gate(item, 'adopt', reason)
    return 'conflict', reason


def _gate(item: dict, action: str, reason: str) -> tuple[str, str]:
    # render and adopt read the source, so it must be local and settled first
    if item['cloud_only']:
        return 'wait', f'cloud-only, then {action}: {reason}'
    if not item.get('stable'):
        return 'wait', f'not stable, then {action}: {reason}'
    return action, reason


def _source_diff(item: dict, source: dict) -> str:
    fields = ('size', 'mtime', 'sha1') if item.get('sha1') and source.get('sha1') else ('size', 'mtime')
    return ', '.join(f for f in fields if item[f] != source[f])


def _size(path: str) -> Optional[int]:
    try:
        return os.stat(path).st_size
    except FileNotFoundError:
        return None
