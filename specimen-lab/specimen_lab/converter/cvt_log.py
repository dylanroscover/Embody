"""the run log: one human-readable text file per converter run, a timestamped line per step, every failure with its
reason and a summary at the end. stdlib only, no td: the extension writes it on the main thread."""
import os
from datetime import datetime
from typing import Optional


class RunLog:
    """one run's log file, <folder>\\<yyyy-mm-dd>_<hhmmss>_<mode>.log.

    lines wait in memory until keep(): a command keeps its run at once, a watch rescan only once it queues work, so an
    idle rescan leaves no file. a line that cannot be written (a dropbox lock, a full disk) stays pending and goes out
    with the next one; error says why until then.
    """

    def __init__(self, folder: str, mode: str, started: Optional[datetime] = None) -> None:
        self.started = started or datetime.now()
        self.path = os.path.join(folder, f'{self.started:%Y-%m-%d_%H%M%S}_{mode}.log')
        self.kept = False
        self.error = ''
        self.failures: list[tuple[str, str]] = []  # (dest_rel, error), listed under the summary
        self._pending: list[str] = []

    def line(self, text: str, when: Optional[datetime] = None) -> None:
        """one timestamped event; the lines of a multi-line text are indented under its first."""
        stamp = f'{when or datetime.now():%H:%M:%S}  '
        self._pending.append(stamp + text.replace('\n', '\n' + ' ' * len(stamp)))
        if self.kept:
            self._flush()

    def keep(self) -> None:
        """the run gets its file: what is pending goes out now, every later line as it comes."""
        self.kept = True
        self._flush()

    def summary(self, stopped: bool, delivered: int, adopted: int, failed: int, footage: float,
                now: Optional[datetime] = None) -> str:
        """the run's last line, its failures listed under it; footage is the delivered videos' length in seconds."""
        seconds = ((now or datetime.now()) - self.started).total_seconds()
        text = (f"{'stopped' if stopped else 'done'} in {duration(seconds)}: {delivered} delivered, {adopted} adopted, "
                f'{failed} failed')
        if footage:
            text += f'; {duration(footage)} of video, {footage / max(seconds, 1e-6):.2f}x real time'
        return text + ''.join(f'\nfailed: {name}: {error}' for name, error in self.failures)

    def _flush(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write(''.join(t + '\n' for t in self._pending))
        except OSError as e:
            self.error = f'{type(e).__name__}: {e}'
            return
        self._pending.clear()
        self.error = ''


def duration(seconds: float) -> str:
    """'4.2 s', '9 min 28 s', '2 h 05 min'."""
    if seconds < 59.95:
        return f'{seconds:.1f} s'
    m, s = divmod(round(seconds), 60)
    if m < 60:
        return f'{m} min {s:02d} s'
    h, m = divmod(m, 60)
    return f'{h} h {m:02d} min'


def size(n: float) -> str:
    """a file size as explorer shows it, in 1024-based units."""
    if n < 1024:
        return f'{n:.0f} bytes'
    for unit in ('KB', 'MB', 'GB'):
        n /= 1024
        if n < 1024:
            return f'{n:.1f} {unit}'
    return f'{n / 1024:.1f} TB'


def source_text(probe: dict, analysis: dict, kind: str) -> str:
    """what probe and analyze found: size, rate and length, codec, noise, cadence, 8-bit steps."""
    parts = [f"{probe['width']}x{probe['height']}"]
    if kind == 'video':
        parts.append(f"{probe['fps_num'] / probe['fps_den']:g} fps, {probe['frames']} frames")
    parts.append(f"{probe['codec']} {probe['pix_fmt']}")
    text = ', '.join(parts) + f"; noise {analysis.get('noise_sigma10', 0.0):.2f} codes10"
    if kind == 'video':
        text += f"; cadence {cadence_text(analysis.get('cadence') or {})}"
    return text + ('; 8-bit steps found' if analysis.get('posterized') else '')


def cadence_text(cadence: dict) -> str:
    """analyze()'s 5-frame cadence in words."""
    text = ('a repeat every 5th frame (24p in 30)' if cadence.get('repeats_every5')
            else '24p cross-faded into 30' if cadence.get('blend_cycle') else 'no 24p pattern')
    n = len(cadence.get('segments') or [])
    return text + (f', {n} segments' if n > 1 else '')


def settings_text(resolved: dict, kind: str) -> str:
    """the look's settings that shaped a render, from cvt_settings.resolved()."""
    deband = (f"deband on (threshold {resolved['Debandthreshold']:g}, radius {resolved['Debandradius']:g}, "
              f"{resolved['Debanditerations']} passes, band step {resolved['Debandstep']:g})"
              if resolved['Debandenable'] else 'deband off')
    tail = (resolved['Stillformat'] if kind == 'still'
            else {'prores422': 'ProRes 422', 'prores422hq': 'ProRes 422 HQ'}.get(resolved.get('Codec', ''))
            or f"NotchLC quality {resolved['Notchquality']:g}")
    if kind == 'video':  # resolved() leaves a 30 out: it hashes as the 30 fps set did
        tail += {'60': ', 60 fps', '60force': ', 60 fps (forced)'}.get(resolved.get('Fps'), ', 30 fps')
    # a png8dither still has no Dithermode: it is always dithered at 8 bits
    return f"sharpen {resolved['Sharpenpreset']}, {deband}, dither {resolved.get('Dithermode', '8bit')}, {tail}"


def retime_text(r: dict) -> str:
    """what the 60 fps interpolation did, from the record's retime fields."""
    how = {'x2': 'an in-between after every frame', '24p': '24 -> 60',
           'pulldown': f"{r['frames_in'] - r['kept']} repeated frames dropped, then 24 -> 60"}[r['path']]
    return (f"{how}: {r['frames_in']} frames -> {r['frames_out']}, {r['synthesized']} synthesized, "
            f"{r['held_cuts']} held at cuts, {r['copies']} source frames copied unchanged")


def qc_text(qc: dict, kind: str) -> str:
    """the numbers that say how close a passed output came to its source."""
    checks = qc.get('checks') or {}
    if 'sha1' in checks:
        return 'a byte copy, SHA-1 matches the source'
    if kind == 'still':
        return f"PSNR {checks['psnr']['value']:g} dB (at least {checks['psnr']['min']:g})"
    al = checks.get('alignment') or {}
    text = (f"{checks['frames']['value']} frames; lowest PSNR {al.get('min_psnr', 0.0):g} dB, "
            f"largest shift {al.get('max_shift', 0.0):g}")
    return text + (f", {al['undecidable']} frames undecidable" if al.get('undecidable') else '')
