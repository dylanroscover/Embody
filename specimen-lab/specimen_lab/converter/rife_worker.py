"""rife worker: the converter's 60 fps interpolation on a machine with a bigger gpu. it runs beside a folder the
converter reaches over the network (the converter's RIFE Share), takes jobs/<id>.json one at a time, runs rife60.py
on in/<id>.* into out/<id>.60fps.mp4 and answers with rife60's result, or the error, in done/<id>.json. a
jobs/<id>.cancel file ends that job. rife60.py and cvt_retime.py sit beside this file, and the python running it is
the torch environment's.

    python rife_worker.py ROOT --model MODEL_DIR --ffmpeg FFMPEG_EXE
"""
import argparse
import glob
import itertools
import json
import os
import subprocess
import sys
import time
from typing import Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))


def run_job(root: str, job: str, model: str, ffmpeg: str, runner: str, beat: Callable[[], None] = lambda: None) -> dict:
    """run one queued job, answer it in done/ and return the answer; beat() marks the worker alive while it runs. a job
    that cannot run is answered with its error, so one bad file never stops the worker."""
    jid = os.path.splitext(os.path.basename(job))[0]
    work = os.path.join(root, 'taken', jid)
    os.replace(job, work + '.json')  # taken: a rescan never starts it twice
    try:
        return _run(root, jid, work, model, ffmpeg, runner, beat)
    except Exception as e:  # noqa: BLE001 - any failure becomes this job's answer
        return _answer(root, jid, work, {'error': f'job refused: {type(e).__name__}: {e}'})


def _run(root: str, jid: str, work: str, model: str, ffmpeg: str, runner: str, beat: Callable[[], None]) -> dict:
    with open(work + '.json', encoding='utf-8') as f:
        spec = json.load(f)
    # paths come from the job id, never from the file: anyone who can write to the share must not choose what this
    # machine reads or overwrites. the file only names the source's extension.
    ext = os.path.splitext(str(spec['src']))[1]
    if not ext[1:].isalnum():
        raise ValueError(f'bad source extension {ext!r}')
    spec.update(src=os.path.join(root, 'in', jid + ext), out=os.path.join(root, 'out', jid + '.60fps.mp4'),
                model=model, ffmpeg=ffmpeg)
    with open(work + '.spec.json', 'w', encoding='utf-8') as f:
        json.dump(spec, f)
    cancel = os.path.join(root, 'jobs', jid + '.cancel')
    limit = 300 + spec['frames_out']  # as on the converter's own machine: under a frame a second is a hang
    t0, why = time.time(), ''
    # both streams go to files, so a chatty run never stalls on a full pipe
    with open(work + '.out', 'w', encoding='utf-8') as out, open(work + '.err', 'w', encoding='utf-8') as err:
        p = subprocess.Popen([sys.executable, '-I', runner, work + '.spec.json'], stdin=subprocess.DEVNULL,
                             stdout=out, stderr=err)
        while p.poll() is None:
            beat()
            why = 'cancelled' if os.path.exists(cancel) else (
                f'rife60 ran over {limit} s' if time.time() - t0 > limit else '')
            if why:
                p.kill()
                p.wait()
                break
            time.sleep(1)
    lines = _lines(work + '.out')
    if not why and p.returncode == 0 and lines:
        answer = json.loads(lines[-1])
    else:
        answer = {'error': why or (_lines(work + '.err') or [f'rife60 exit code {p.returncode}'])[-1]}
    return _answer(root, jid, work, answer)


def _answer(root: str, jid: str, work: str, answer: dict) -> dict:
    """write the answer to done/ and clear this job's own files."""
    cancel = os.path.join(root, 'jobs', jid + '.cancel')
    done = os.path.join(root, 'done', jid + '.json')
    with open(done + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(answer, f)
    os.replace(done + '.tmp', done)
    for leftover in (cancel, work + '.json', work + '.spec.json', work + '.out', work + '.err'):
        if os.path.exists(leftover):
            os.remove(leftover)  # this job's own files; the answer carries the error line
    return answer


def _lines(path: str) -> list:
    with open(path, encoding='utf-8', errors='replace') as f:
        return f.read().strip().splitlines()


def _gpu() -> str:
    """the gpu torch sees, or why it sees none: printed at start, so a missing driver shows before the first job."""
    probe = 'import torch; print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else "no CUDA GPU")'
    r = subprocess.run([sys.executable, '-I', '-c', probe], capture_output=True, encoding='utf-8', errors='replace')
    return (r.stdout.strip() or (r.stderr.strip().splitlines() or ['no answer'])[-1])


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="the converter's 60 fps interpolation, served from a shared folder")
    ap.add_argument('root', help='the shared folder')
    ap.add_argument('--model', required=True, help='folder holding flownet_v4.25.pkl and the rife425 package')
    ap.add_argument('--ffmpeg', required=True, help='ffmpeg.exe with NVENC')
    ap.add_argument('--runner', default=os.path.join(HERE, 'rife60.py'), help='the interpolator (tests swap it)')
    ap.add_argument('--once', action='store_true', help='answer the jobs waiting now, then stop')
    a = ap.parse_args(argv)
    root = os.path.abspath(a.root)
    for sub in ('jobs', 'taken', 'in', 'out', 'done'):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    beats = itertools.count()

    def beat() -> None:
        # the converter fails its wait when this stops changing, so a stopped worker shows within a minute or two
        with open(os.path.join(root, 'worker.alive'), 'w', encoding='utf-8') as f:
            f.write(f"{next(beats)} {time.strftime('%H:%M:%S')}")

    if not a.once:
        print(f'rife worker: {root}; gpu: {_gpu()}; waiting for jobs (ctrl+c stops)', flush=True)
    while True:
        beat()
        jobs = sorted(glob.glob(os.path.join(root, 'jobs', '*.json')), key=os.path.getmtime)
        if not jobs:
            if a.once:
                return 0
            time.sleep(2)
            continue
        jid, t0 = os.path.splitext(os.path.basename(jobs[0]))[0], time.time()
        print(f"{time.strftime('%H:%M:%S')}  {jid}: interpolating", flush=True)
        r = run_job(root, jobs[0], a.model, a.ffmpeg, a.runner, beat)
        what = r['error'] if r.get('error') else f"{r['synthesized']} frames synthesized on {r.get('device', '?')}"
        print(f"{time.strftime('%H:%M:%S')}  {jid}: {what}, {time.time() - t0:.0f} s", flush=True)


if __name__ == '__main__':
    sys.exit(main())
