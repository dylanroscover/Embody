"""60 fps: which path a video takes from its frame rate and 5-frame cadence, the frame map the interpolator
(rife60.py) follows, and the client for a rife worker (rife_worker.py) on a machine with a bigger gpu. stdlib only,
no td: the converter plans and sends jobs with it, rife60.py imports it for the map."""
import functools
import glob
import hashlib
import json
import os
import shutil
import time
from fractions import Fraction
from typing import Optional

OUT_FPS = 60
PIX_FMTS = ('yuv420p10le', 'yuv444p10le')  # what rife60.py reads and writes
# a still held as a movie measures 0.0006 or less, anything that moves 1.6 or more (2026-11-05): its cadence reading is
# noise, and doubling it is exact
STILL_MOTION = 0.01
WIDE = 3840  # wider walls estimate their flow at half resolution, and with a rife share they interpolate there


def plan(probe: dict, analysis: dict, force: bool = False) -> dict:
    """how one video becomes 60 fps: {'path', 'kept', 'step', 'frames_out', 'error'}.

    path is x2 (a clean 30 fps file: every frame, an in-between after each), pulldown (24p held on a 30 fps timeline:
    each cadence segment's repeated frame dropped, then 24 -> 60), 24p (a 24 fps file: 24 -> 60), none (already 60),
    or '' with error saying why 60 fps is refused. kept lists the source frames the map uses and step how far through
    them one output frame moves. 24p cross-faded into 30, or a cadence that changes, is refused: its in-betweens are
    double exposures, and interpolating warps the ghosts. force runs it as x2 anyway. a still held as a movie doubles,
    whatever its cadence reading.
    """
    fps = Fraction(probe['fps_num'], probe['fps_den'])
    n = probe['frames']
    refused = {'path': '', 'kept': [], 'step': Fraction(0), 'frames_out': 0}
    if probe['pix_fmt'] not in PIX_FMTS:
        return {**refused, 'error': f"60 fps reads 10-bit 4:2:0 or 4:4:4, this source is {probe['pix_fmt']}"}

    def ok(path: str, kept: list[int], step: Fraction) -> dict:
        return {'path': path, 'kept': kept, 'step': step, 'frames_out': round(n / fps * OUT_FPS), 'error': ''}

    every = list(range(n))
    if fps == OUT_FPS:
        return ok('none', every, Fraction(1))
    if fps == 24:
        return ok('24p', every, Fraction(24, OUT_FPS))
    if fps != 30:
        return {**refused, 'error': f'60 fps needs a 24, 30 or 60 fps source, this one is {float(fps):g} fps'}
    motion = analysis.get('motion_mean')
    if motion is not None and motion < STILL_MOTION:
        return ok('x2', every, Fraction(1, 2))
    segments = (analysis.get('cadence') or {}).get('segments') or []
    if segments and all(s['repeats_every5'] for s in segments):
        # a segment's phase is the frame that repeats the one before it; frame 0 has none before it
        drop = {i for s in segments for i in range(max(s['start'], 1), s['end']) if i % 5 == s['phase']}
        return ok('pulldown', [i for i in every if i not in drop], Fraction(24, OUT_FPS))
    if not force and any(s['repeats_every5'] or s['blend_cycle'] for s in segments):
        what = ('24p cross-faded into 30' if any(s['blend_cycle'] for s in segments)
                else 'its 24p cadence is not the same throughout')
        return {**refused, 'error': f'{what}: interpolating it warps its in-betweens; Fps 60force interpolates anyway'}
    return ok('x2', every, Fraction(1, 2))


def frame_map(kept: list[int], step: Fraction, frames_out: int) -> list[tuple[int, int, float]]:
    """(a, b, t) per output frame: source frames a and b and how far from a to b the frame sits; t 0 passes a through.

    output frame k sits k * step into kept. past the last kept frame it heads back to the first, because every clip
    loops; rife60.py holds a scene cut instead of blending it, the loop seam included.
    """
    m = len(kept)
    out = []
    for k in range(frames_out):
        p = k * step
        j = p.numerator // p.denominator
        a = kept[j % m]
        out.append((a, a, 0.0) if p == j else (a, kept[(j + 1) % m], float(p - j)))
    return out


def job_spec(src: str, out: str, probe: dict, plan: dict, model: str, ffmpeg: str) -> dict:
    """the interpolation job for one video as rife60.py reads it; out is the 60 fps file beside the render. the
    converter builds it here both when it queues a wide wall ahead and when the wall's turn comes, so both name one
    job."""
    return {'src': src, 'out': out, 'model': model, 'ffmpeg': ffmpeg, 'pix_fmt': probe['pix_fmt'],
            'width': probe['width'], 'height': probe['height'], 'frames': probe['frames'], 'kept': plan['kept'],
            'step': [plan['step'].numerator, plan['step'].denominator], 'frames_out': plan['frames_out'],
            # rife's advice above 4k, and on an 11 GB card the full-scale flow of a 6400 wall overflows into
            # system memory (0.7 frames a second, against 60 frames in 46 s at half scale, 2026-11-04)
            'scale': 0.5 if probe['width'] > WIDE else 1.0}


def goes_remote(width: int, share: str) -> bool:
    """with a rife share, walls wider than WIDE interpolate there and the rest here: on the 2080 ti a 3840 wall runs
    4 in-betweens a second and a 6400 wall swaps and stalls (2026-11-05)."""
    return bool(share) and width > WIDE


class RemoteJob:
    """what Stop ends while a rife worker runs a job: terminate() leaves the cancel file the worker watches for."""

    def __init__(self, cancel_path: str) -> None:
        self.cancel_path, self.cancelled = cancel_path, False

    def terminate(self) -> None:
        self.cancelled = True
        with open(self.cancel_path, 'w', encoding='utf-8'):
            pass


AHEAD = 3  # jobs queued, running or answered ahead of the converter: the worker keeps busy, its disk 10-15 GB a job


def _paths(spec: dict) -> tuple[str, str, str, int]:
    """the job's id, its master's copy and its 60 fps file on the share (relative), and the master's size. the id
    follows the master's bytes and the plan, so the same job is the same id from any caller."""
    st = os.stat(spec['src'])
    key = [spec['src'], st.st_size, st.st_mtime, spec['kept'], spec['step'], spec['frames_out'], spec['scale']]
    jid = hashlib.sha1(json.dumps(key).encode()).hexdigest()[:16]
    return (jid, os.path.join('in', jid + os.path.splitext(spec['src'])[1]), os.path.join('out', jid + '.60fps.mp4'),
            st.st_size)


def submit_remote(share: str, spec: dict) -> str:
    """queue spec on the rife worker behind share unless it is queued, running or answered already; returns its id. a
    failed answer is cleared, so the job runs again. the checks follow a job's moves (jobs, then taken, then done, and
    the worker writes done before it clears taken), so no race queues it twice."""
    jid, src, out, size = _paths(spec)
    on = functools.partial(os.path.join, share)
    for sub in ('jobs', 'in', 'out', 'done'):
        os.makedirs(on(sub), exist_ok=True)
    done = on('done', jid + '.json')
    # a failed answer runs again, and so does one whose 60 fps file is gone: an earlier run collected it but could not
    # clear the answer. a fresh answer always has its file, which the worker writes first
    if os.path.exists(done) and (_read_json(done).get('error') or not os.path.exists(on(out))):
        discard([done], tries=10)
    if any(os.path.exists(p) for p in (on('jobs', jid + '.json'), on('taken', jid + '.json'), done)):
        return jid
    if not os.path.exists(on(src)) or os.path.getsize(on(src)) != size:
        _copy(spec['src'], on(src))
    if os.path.exists(on('jobs', jid + '.cancel')):
        os.remove(on('jobs', jid + '.cancel'))  # an earlier stop's: it would end this run at once
    job = {k: v for k, v in spec.items() if k not in ('src', 'out', 'model', 'ffmpeg')}
    _write_json(on('jobs', jid + '.json'), {**job, 'src': src, 'out': out})  # the worker supplies model and ffmpeg
    return jid


def backlog(share: str) -> int:
    """jobs the worker holds for the converter: queued, running, or answered and not collected yet."""
    answered = 0
    for p in glob.glob(os.path.join(share, 'done', '*.json')):
        try:
            r = _read_json(p)
        except (OSError, ValueError):
            continue  # being written: counted on the next look
        # an answer whose 60 fps file is gone was collected already: a leftover, not work the worker holds
        out = os.path.join(share, 'out', os.path.splitext(os.path.basename(p))[0] + '.60fps.mp4')
        answered += not r.get('error') and os.path.exists(out)
    taken = [p for p in glob.glob(os.path.join(share, 'taken', '*.json')) if not p.endswith('.spec.json')]
    return len(glob.glob(os.path.join(share, 'jobs', '*.json'))) + len(taken) + answered  # a spec is the job's own


def _heartbeat(share: str) -> Optional[str]:
    """what the worker last wrote to worker.alive: it rewrites it every second or two while it runs."""
    try:
        with open(os.path.join(share, 'worker.alive'), encoding='utf-8') as f:
            return f.read()
    except OSError:
        return None


def run_remote(share: str, spec: dict, holder: dict, poll: float = 2.0, stale: float = 90.0) -> dict:
    """interpolate spec on the rife worker (rife_worker.py) watching share, a folder shared by a machine with a bigger
    gpu: queue it unless it was queued ahead, wait for share/done/<id>.json and copy the 60 fps file back to
    spec['out']. returns rife60's json plus the step's total time, like a run on this machine; the share keeps only
    work in flight. a heartbeat that stops changing for stale seconds fails the wait, and the time limit counts from
    when the worker takes the job, not while it waits behind others. holder['proc'] lets Stop cancel it."""
    t0 = time.perf_counter()
    jid = submit_remote(share, spec)
    _, src, out, _ = _paths(spec)
    on = functools.partial(os.path.join, share)
    done, queued = on('done', jid + '.json'), on('jobs', jid + '.json')
    holder['proc'] = job_ref = RemoteJob(on('jobs', jid + '.cancel'))
    limit = 300 + 2 * spec['frames_out']  # the worker's own limit (a frame a second) plus the copy back
    beat, beat_at, taken_at = _heartbeat(share), time.perf_counter(), None  # after the copy: it can take minutes
    try:
        while not os.path.exists(done):
            now = time.perf_counter()
            if job_ref.cancelled:
                raise RuntimeError('stopped')
            b = _heartbeat(share)
            if b != beat:
                beat, beat_at = b, now
            elif now - beat_at > stale:
                raise RuntimeError(f'the rife worker behind {share} is not running: no heartbeat for {stale:.0f} s')
            if taken_at is None and not os.path.exists(queued):
                taken_at = now
            if taken_at is not None and now - taken_at > limit:
                job_ref.terminate()
                raise TimeoutError(f'the rife worker gave no answer {limit} s after taking the job')
            time.sleep(poll)
    finally:
        holder['proc'] = None
    r = _read_json(done)
    if r.get('error'):
        raise RuntimeError(f"rife worker: {r['error']}")
    _copy(on(out), spec['out'])
    # the queue-ahead thread opens the answers to count the backlog, and windows removes no open file: a removal that
    # meets its read is retried, and an answer still left over never fails the finished job (submit_remote and
    # backlog see through it)
    discard([on(src), on(out), done], tries=10)
    r['total_seconds'] = round(time.perf_counter() - t0, 2)
    return r


def discard(paths: list, tries: int = 1, wait: float = 0.5) -> list:
    """remove each of paths that exists; returns those still there because another handle has them open (windows
    removes no open file): td's movie reader on the render's source, the queue-ahead thread reading an answer, a
    virus scan. tries > 1 retries them wait seconds apart, so only from a worker thread. never raises."""
    left = [p for p in paths if os.path.exists(p)]
    for i in range(tries):
        held = []
        for p in left:
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
            except OSError:
                held.append(p)
        left = held
        if not left or i == tries - 1:
            return left
        time.sleep(wait)
    return left


def _copy(src: str, dst: str) -> None:
    """copy under a .part name, then rename: a reader never sees half a file."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst + '.part')
    os.replace(dst + '.part', dst)


def _write_json(path: str, data: dict) -> None:
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f)
    os.replace(path + '.tmp', path)


def _read_json(path: str) -> dict:
    with open(path, encoding='utf-8') as f:
        return json.load(f)
