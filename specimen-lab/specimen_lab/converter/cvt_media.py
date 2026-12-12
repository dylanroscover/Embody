"""probe and analyze for the converter: stdlib plus ffmpeg, no td objects, safe in worker threads."""
import functools
import json
import math
import operator
import re
import shutil
import statistics
import subprocess
import time
from array import array
from collections import Counter
from collections.abc import Sequence

# a bare name would run touchdesigner's bundled ffmpeg 3.2: windows searches the exe's own folder before PATH.
# the extension overrides both from the Ffmpeg and Ffprobe pars.
FFMPEG = shutil.which('ffmpeg') or 'ffmpeg'
FFPROBE = shutil.which('ffprobe') or 'ffprobe'
TIMEOUT_S = 900.0
PROBE_TIMEOUT_S = 120.0
ENCODE_TIMEOUT_S = 3600.0  # a 120 s 4480x1600 wall
CODES10 = 64  # gray16 units per 10-bit code: ffmpeg's scaled path widens 10-bit by a 6-bit shift

THUMB_W, THUMB_H = 320, 80  # area-averaged, so grain and codec noise do not swamp frame-to-frame change
SAMPLE_W, SAMPLE_H = 320, 320  # nearest-neighbour, so the level histogram sees exact codes
NOISE_FRAMES = 10
EDGE_SOBEL10 = 32  # sobel magnitude in codes10 above which a pixel is structure; noise up to sigma ~2.5 passes
REPEAT_MAX = 0.3  # a phase whose median difference is below this share of the local median is a repeat
BLEND_MIN = 0.1  # period-5 contrast needed for a blend cycle, and twice the period-4 and period-6 contrast
CADENCE_WINDOW, CADENCE_HOP = 60, 30  # frames; windows only locate phase breaks, each segment is then judged whole
BREAK_MARGIN = 0.7  # correlation gain a phase shift between profiles needs to count as a break
MIN_SEGMENT = 15  # fewest frames the 5-frame test can judge


def run_tool(args: list[str], timeout: float = TIMEOUT_S) -> subprocess.CompletedProcess:
    """run an ffmpeg-family command with no stdin and no console window."""
    # CREATE_NO_WINDOW: under td (a gui process) every ffmpeg call would otherwise flash a console
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def tool_error(p: subprocess.CompletedProcess) -> str:
    """the last stderr line of a failed tool run, for error fields."""
    lines = p.stderr.decode('utf-8', 'replace').strip().splitlines()
    return lines[-1] if lines else f'exit code {p.returncode}'


@functools.cache
def _pix_fmt_table(ffprobe: str) -> dict[str, tuple[int, bool]]:
    """pix_fmt -> (deepest component in bits, has alpha), from ffprobe's own table."""
    p = run_tool([ffprobe, '-v', 'error', '-show_pixel_formats', '-of', 'json'], PROBE_TIMEOUT_S)
    return {f['name']: (max((c['bit_depth'] for c in f.get('components', [])), default=0),
                        bool(f.get('flags', {}).get('alpha')))
            for f in json.loads(p.stdout)['pixel_formats']}


def pix_fmt_info(pix_fmt: str) -> tuple[int, bool]:
    """(bit depth, has alpha) of a pix_fmt name; (0, False) when unknown."""
    return _pix_fmt_table(FFPROBE).get(pix_fmt, (0, False))


def probe(path: str) -> dict:
    """ffprobe facts for one file; ok False with an error instead of raising."""
    r = {'ok': False, 'error': '', 'kind': '', 'width': 0, 'height': 0, 'frames': 0, 'fps_num': 0, 'fps_den': 1,
         'codec': '', 'profile': '', 'pix_fmt': '', 'bit_depth': 0,
         'color': {'primaries': '', 'transfer': '', 'matrix': '', 'range': ''}, 'has_audio': False, 'duration': 0.0}
    try:
        p = run_tool([FFPROBE, '-v', 'error', '-count_packets', '-show_streams', '-show_format', '-of', 'json', path],
                     PROBE_TIMEOUT_S)
        info = json.loads(p.stdout or b'{}')
        streams = info.get('streams', [])
        video = next((s for s in streams if s.get('codec_type') == 'video'), None)
        if p.returncode or video is None:
            r['error'] = tool_error(p) if p.returncode else 'no video stream'
            return r
        fmt = info.get('format', {})
        still = fmt.get('format_name', '').endswith('_pipe') or fmt.get('format_name') == 'image2'
        num, den = (int(x) for x in video.get('r_frame_rate', '0/1').split('/'))
        frames = 1 if still else int(video.get('nb_read_packets', 0))
        duration = 0.0 if still else float(video.get('duration') or fmt.get('duration') or 0.0)
        r.update(ok=True, kind='still' if still else 'video', width=int(video['width']), height=int(video['height']),
                 frames=frames, fps_num=0 if still else num, fps_den=1 if still else den,
                 codec=video.get('codec_name', ''), profile=video.get('profile', ''), pix_fmt=video.get('pix_fmt', ''),
                 bit_depth=pix_fmt_info(video.get('pix_fmt', ''))[0],
                 color={'primaries': video.get('color_primaries', ''), 'transfer': video.get('color_transfer', ''),
                        'matrix': video.get('color_space', ''), 'range': video.get('color_range', '')},
                 has_audio=any(s.get('codec_type') == 'audio' for s in streams), duration=duration)
        expected = round(duration * num / den) if den else 0
        # packets the duration does not cover are hidden by an edit list, or the file was cut short after its header
        if not still and duration and num and abs(frames - expected) > 1:
            r.update(ok=False, error=f'frame count mismatch: {frames} packets, but {duration:g} s at {num}/{den} fps '
                                     f'is {expected} frames (edit list or truncated file)')
    except Exception as e:  # a bad file must never raise into the worker thread
        r['error'] = f'{type(e).__name__}: {e}'
    return r


def luma_chain(pix_fmt: str) -> str:
    """filters that reduce any input to its luma plane: native codes for yuv, bt709 limited-range luma for rgb."""
    # scaling yuv straight to gray would stretch limited range to full; extracting the plane keeps the codes
    rgb = '' if pix_fmt.startswith('yuv') else 'scale=out_color_matrix=bt709:out_range=tv,format=yuv444p16le,'
    return f'{rgb}extractplanes=y,'


def raw_frames(path: str, vf: str, frame_bytes: int) -> list[bytes]:
    """decode the first video stream through vf into raw frames of frame_bytes each; raises on failure."""
    p = run_tool([FFMPEG, '-hide_banner', '-nostdin', '-nostats', '-v', 'error', '-i', path, '-map', '0:v:0',
                  '-vf', vf, '-fps_mode', 'passthrough', '-f', 'rawvideo', 'pipe:1'])
    if p.returncode:
        raise RuntimeError(tool_error(p))
    data = p.stdout
    return [data[i:i + frame_bytes] for i in range(0, len(data) - frame_bytes + 1, frame_bytes)]


def encode_prores422(src: str, out: str, profile: str = 'Standard') -> None:
    """re-encode src, td's prores 4444 xq render, as apple prores 422 10-bit with the bt709 matrix, limited range:
    rgb by src's own tags, then bt709. profile is ffprobe's name, Standard (apcn) or HQ (apch). raises with ffmpeg's
    last line on failure."""
    # the tags go on the frames: ffmpeg 9 writes a frame's unspecified primaries and transfer over -color_primaries.
    # prores_aw, not prores_ks: on 300 4480x1600 frames 61 fps against 13, 55.1 db from the 4444 xq against 54.8
    vf = ('scale=flags=accurate_rnd+full_chroma_int,format=gbrp16le,'
          'scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv422p10le,'
          'setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv')
    p = run_tool([FFMPEG, '-hide_banner', '-nostdin', '-nostats', '-v', 'error', '-y', '-i', src, '-map', '0:v:0',
                  '-an', '-vf', vf, '-c:v', 'prores_aw', '-profile:v', {'Standard': '2', 'HQ': '3'}[profile],
                  '-vendor', 'apl0', out], ENCODE_TIMEOUT_S)
    if p.returncode:
        raise RuntimeError(tool_error(p))


def mean_square_diff(a: Sequence[int], b: Sequence[int]) -> float:
    """mean squared difference of two equal-length sample sequences."""
    d = list(map(operator.sub, a, b))
    return sum(map(operator.mul, d, d)) / len(d)


def _analysis_graph(pix_fmt: str, picks: list[int]) -> str:
    """[o]: per-frame area thumbnail stacked on exact-code luma samples; the picked frames' immerkaer sums go to the log."""
    sel = '+'.join(f'eq(n,{k})' for k in picks)
    return (f"[0:v]{luma_chain(pix_fmt)}split=3[a][b][c];"
            f"[a]scale={THUMB_W}:{THUMB_H}:flags=area,format=gray16le[t];"
            f"[b]scale={SAMPLE_W}:{SAMPLE_H}:flags=neighbor,format=gray16le[h];[t][h]vstack[o];"
            f"[c]select='{sel}',format=gray16le,split[c1][c2];"
            # convolution clips negatives, so bias the immerkaer response to mid-scale and fold it back
            "[c1]convolution=0m='1 -2 1 -2 4 -2 1 -2 1':0rdiv=0.0625:0bias=32768,lut=c0='abs(val-32768)',split[r1][r2];"
            f"[c2]sobel,lut=c0='if(lt(val,{EDGE_SOBEL10 * CODES10:.0f}),65535,0)',split[m1][m2];"
            "[r1][m1]blend=all_mode=multiply[x];"
            # signalstats only reads yuv: carry masked response, mask and plain response as y, u and v
            "[x][m2][r2]mergeplanes=format=yuv444p16le:map0s=0:map0p=0:map1s=1:map1p=0:map2s=2:map2p=0,"
            "signalstats,metadata=mode=print,nullsink")


def _ratios(energy: list[float]) -> list[float]:
    """each frame's difference energy over its 15-frame rolling median."""
    out = []
    for k, e in enumerate(energy):
        med = statistics.median(energy[max(0, k - 7):k + 8])
        out.append(e / med if med > 0 else 1.0)
    return out


def _profile(ratios: list[float], start: int, end: int, period: int) -> list[float]:
    """median ratio per frame phase over ratios[start:end]; ratios[k] belongs to frame k + 1."""
    phases = [[] for _ in range(period)]
    for k in range(start, end):
        phases[(k + 1) % period].append(ratios[k])
    return [statistics.median(p) for p in phases]


def _contrast(profile: list[float]) -> float:
    """(max - min) / mean of a phase profile."""
    mean = statistics.fmean(profile)
    return (max(profile) - min(profile)) / mean if mean > 0 else 0.0


def _classify(ratios: list[float], start: int, end: int) -> dict:
    """the 5-frame test over ratios[start:end]; phase is the repeated frame (repeats) or the clean frame (blend)."""
    profile = _profile(ratios, start, end, 5)
    low = min(range(5), key=profile.__getitem__)
    strength = _contrast(profile)
    chance = max(_contrast(_profile(ratios, start, end, 4)), _contrast(_profile(ratios, start, end, 6)))
    repeats = profile[low] < REPEAT_MAX
    blend = not repeats and strength >= BLEND_MIN and strength >= 2 * chance
    # a 24->30 linear blend dips most between its 0.6 and 0.4 frames, two frames after the clean one
    return {'period5_strength': round(strength, 4), 'repeats_every5': repeats, 'blend_cycle': blend,
            'phase': low if repeats else (low + 2) % 5 if blend else 0}


def _shift(a: list[float], b: list[float]) -> tuple[int, float]:
    """(r, gain): the phase shift that best maps profile a onto profile b by circular normalised correlation, and its
    gain over no shift. whole shapes, not minima: real masters often have a broad or double dip."""
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    ca, cb = [x - ma for x in a], [x - mb for x in b]
    norm = math.sqrt(sum(x * x for x in ca) * sum(x * x for x in cb)) or 1.0
    ncc = [sum(ca[p] * cb[(p + r) % 5] for p in range(5)) / norm for r in range(5)]
    r = max(range(5), key=ncc.__getitem__)
    return r, ncc[r] - ncc[0]


def _cut(ratios: list[float], lo: int, hi: int, before: list[float], after: list[float]) -> int:
    """the index in [lo, hi] that best splits ratios into profile `before`, then `after` (least absolute deviation,
    so a scene-cut spike cannot drag it)."""
    cost = best = sum(abs(ratios[k] - after[(k + 1) % 5]) for k in range(lo, hi))
    at = lo
    for k in range(lo, hi):
        cost += abs(ratios[k] - before[(k + 1) % 5]) - abs(ratios[k] - after[(k + 1) % 5])
        if cost < best:
            best, at = cost, k + 1
    return at


def _cadence(energy: list[float]) -> dict:
    """5-frame cycle per segment between phase breaks, each judged over its full length; segments carry start and
    end frames (end exclusive), and the clip-level keys describe the longest one."""
    n = len(energy)
    if n < MIN_SEGMENT:
        return {'period5_strength': 0.0, 'repeats_every5': False, 'blend_cycle': False, 'phase': 0, 'segments': []}
    r = _ratios(energy)
    windows = []  # (start, end, profile) of each window that shows a cycle by itself
    for s in sorted({*range(0, n - CADENCE_WINDOW + 1, CADENCE_HOP), max(0, n - CADENCE_WINDOW)}):
        end = min(n, s + CADENCE_WINDOW)
        w = _classify(r, s, end)
        if w['repeats_every5'] or w['blend_cycle']:
            windows.append((s, end, _profile(r, s, end, 5)))
    cuts = [0]
    # compare with the profile that opened the segment: a window straddling a break resembles both phases
    ref = windows[0][2] if windows else []
    for (prev, _, _), (_, end, profile) in zip(windows, windows[1:]):
        shift, gain = _shift(ref, profile)
        lo, hi = max(prev, cuts[-1] + MIN_SEGMENT), min(n - MIN_SEGMENT, end)
        if shift and gain >= BREAK_MARGIN and lo < hi:
            cuts.append(_cut(r, lo, hi, ref, profile))
            ref = profile
    cuts.append(n)
    # a break stands only if the whole segments on both sides show cycles a clear shift apart
    i = 1
    while i < len(cuts) - 1:
        a, b, c = cuts[i - 1:i + 2]
        sides = (_classify(r, a, b), _classify(r, b, c))
        shift, gain = _shift(_profile(r, a, b, 5), _profile(r, b, c, 5))
        if all(s['repeats_every5'] or s['blend_cycle'] for s in sides) and shift and gain >= BREAK_MARGIN:
            i += 1
        else:
            cuts.pop(i)
    segments = [{'start': a + 1 if a else 0, 'end': b + 1, **_classify(r, a, b)} for a, b in zip(cuts, cuts[1:])]
    main = max(segments, key=lambda seg: seg['end'] - seg['start'])
    return {**{k: main[k] for k in ('period5_strength', 'repeats_every5', 'blend_cycle', 'phase')}, 'segments': segments}


def _peak_spacing(levels: Counter) -> int:
    """comb spacing of the 10-bit level histogram: the smallest power-of-two lag (2-16) where the high-passed histogram
    autocorrelates to a local peak over 0.1, if its structure is at least twice the counting noise; 0 if none."""
    total, seen, lo, hi = sum(levels.values()), 0, None, None
    for code in sorted(levels):
        seen += levels[code]
        if lo is None and seen >= 0.01 * total:
            lo = code
        if seen >= 0.99 * total:
            hi = code
            break
    if lo is None or hi is None or hi - lo < 64:
        return 0
    h = [levels.get(v, 0) for v in range(lo, hi + 1)]
    hp = [h[i] - sum(h[i - 4:i + 5]) / 9 for i in range(4, len(h) - 4)]
    r0 = sum(x * x for x in hp)
    if r0 < 2 * sum(h[4:-4]):  # poisson counts alone give about 0.9 of the count total
        return 0
    ac = [sum(hp[i] * hp[i + lag] for i in range(len(hp) - lag)) / r0 for lag in range(18)]
    # bit-depth reduction leaves power-of-two combs; other lags come from sampling a noise-free gradient on a grid
    return next((lag for lag in (2, 4, 8, 16) if ac[lag] >= 0.1 and ac[lag] >= ac[lag - 1] and ac[lag] >= ac[lag + 1]), 0)


def analyze(path: str, probe_result: dict) -> dict:
    """one sampled decode: noise sigma, 5-frame cadence, loop seam, motion and posterization of a clip or still."""
    t0 = time.perf_counter()
    r = {'ok': False, 'error': '', 'noise_sigma10': 0.0, 'noise_sigma10_all': 0.0, 'noise_flat_frac': 0.0,
         'cadence': _cadence([]), 'loop_seam_ratio': 0.0, 'motion_mean': 0.0, 'posterized': False,
         'levels_hist_peak_spacing': 0, 'frames_read': 0, 'seconds': 0.0}
    try:
        frames = max(1, int(probe_result.get('frames', 0)))
        picks = sorted({int((i + 0.5) * frames / NOISE_FRAMES) for i in range(NOISE_FRAMES)})
        p = run_tool([FFMPEG, '-hide_banner', '-nostdin', '-nostats', '-v', 'info', '-i', path,
                      '-filter_complex', _analysis_graph(probe_result.get('pix_fmt', ''), picks),
                      '-map', '[o]', '-fps_mode', 'passthrough', '-f', 'rawvideo', 'pipe:1'])
        log = p.stderr.decode('utf-8', 'replace')
        stats = {k: [float(v) for v in re.findall(rf'lavfi\.signalstats\.{k}=([\d.]+)', log)]
                 for k in ('YAVG', 'UAVG', 'VAVG')}
        if p.returncode or not stats['YAVG']:
            r['error'] = tool_error(p) if p.returncode else 'no noise statistics in the ffmpeg log'
            return r
        tn = THUMB_W * THUMB_H
        fb = (tn + SAMPLE_W * SAMPLE_H) * 2
        thumbs, samples = [], Counter()
        for i in range(len(p.stdout) // fb):
            frame = array('H', p.stdout[i * fb:(i + 1) * fb])
            thumbs.append(frame[:tn])
            if i in picks:
                samples.update(frame[tn:])
        levels = Counter()
        for v, n in samples.items():
            levels[v >> 6] += n
        energy = [mean_square_diff(thumbs[k + 1], thumbs[k]) / CODES10 ** 2 for k in range(len(thumbs) - 1)]
        # immerkaer: sigma = sqrt(pi/2) * mean|N*I| / 6; the response is stored at CODES10/16 units per code10
        to_sigma = math.sqrt(math.pi / 2) / 6 * 16 / CODES10
        flat = statistics.fmean(stats['UAVG']) / 65535
        spacing = _peak_spacing(levels)
        r.update(ok=True, frames_read=len(thumbs),
                 noise_sigma10=round(to_sigma * statistics.fmean(stats['YAVG']) / flat, 4) if flat > 0 else 0.0,
                 noise_sigma10_all=round(to_sigma * statistics.fmean(stats['VAVG']), 4),
                 noise_flat_frac=round(flat, 4), cadence=_cadence(energy),
                 loop_seam_ratio=round(mean_square_diff(thumbs[-1], thumbs[0]) / CODES10 ** 2
                                       / max(statistics.median(energy), 1e-9), 4) if energy else 0.0,
                 motion_mean=round(statistics.fmean(energy), 4) if energy else 0.0,
                 posterized=spacing >= 2, levels_hist_peak_spacing=spacing)
    except Exception as e:  # a bad file must never raise into the worker thread
        r['error'] = f'{type(e).__name__}: {e}'
    finally:
        r['seconds'] = round(time.perf_counter() - t0, 2)
    return r
