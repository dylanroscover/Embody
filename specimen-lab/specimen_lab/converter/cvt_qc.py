"""output checks for the converter: frame alignment, stills, colour round trips and level counts.

stdlib plus ffmpeg, no td objects, safe in worker threads; import it on the main thread first, since it imports cvt_media.
"""
import itertools
import math
import operator
import re
import statistics
import time
from array import array
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction

import cvt_media

THUMB_W, THUMB_H = 256, 64  # area-scaled, so sharpening and dither average out but small moving objects still show
# rgb-derived gray: swscale converts each file to rgb by its own tags, then to bt709 gray. raw y planes do not
# compare across codecs (td's notchlc luma is not the source's bt709 y'), and full range on both sides lets a
# limited-range source meet a full-range notchlc decode
THUMB = f'scale={THUMB_W}:{THUMB_H}:flags=area:out_color_matrix=bt709:out_range=full'
# alignment reads 3x3 high-passed thumbnails, (x - its 3x3 mean) / 2 around 32768: the render's broad errors (gain,
# matrix, sharpen halos, notchlc blocks) drop out while moving edges stay. the outer 2 px are cropped, where the
# window and the chain's edge handling are incomplete. the same decode stacks the plain thumbnail, cropped alike,
# above it for the gross-error floor
ALIGN_W, ALIGN_H = THUMB_W - 4, THUMB_H - 4
HP_ZERO = 32768  # a high-passed sample's zero (ALIGN's bias)
PLAIN_N, ALIGN_N = ALIGN_W * THUMB_H, ALIGN_W * ALIGN_H
ALIGN = (f"{THUMB},format=gray16le,split[a][b];[a]crop={ALIGN_W}:{THUMB_H}[p];"
         f"[b]convolution=0m='-1 -1 -1 -1 8 -1 -1 -1 -1':0rdiv=1/18:0bias=32768,crop={ALIGN_W}:{ALIGN_H}[h];"
         "[p][h]vstack")
# a frame whose plain thumbnail is this far from its source frame is not that frame: black, half-black, corrupt and
# other looks' frames score 19 db or less against every show wall, correct renders 38 db or more (testsrc2 graphics)
FLOOR_DB = 28.0
STEP_GATE = (0.1 * cvt_media.CODES10) ** 2  # a high-passed source step under 0.1 code10 rms carries no evidence
# an output step 17 db weaker than the source step it spans is a repeated frame (a repeat scores 0). the debands remove
# the master's frame-to-frame codec noise and creeping 8-bit bands, which can be most of a source step: a near-static
# wall's correct render dips to 0.104, and a banded test movie's near-black intro to 0.047 with the wide deband
DUP_RATIO = 0.02
# identity: each output frame against every source frame, on every 16th high-passed sample (945 of 15120). its margin
# is its psnr to its own source frame minus its psnr to the nearest source frame that counts as evidence
ID_STRIDE = 16
MIN_MARGIN_DB = -3.0  # another source frame twice as near (mse) as its own: the output shows that frame
# a source frame or step is evidence about an output frame only when it is clear of the render's own error: the
# frame's distance to its best match (its own source frame, or the one it shows). on a near-static wall the chain's
# error lines up with the master's frame-to-frame codec noise: frames sit up to 3.5 db nearer a source frame 1.0 error away
# than their own, and lean up to 14 steps toward neighbours under 0.2 errors away, while no step of 0.2 errors or more
# shifts any other render by over 0.25. both limits are twice those distances
ID_TAU = 2.0
STEP_TAU = 0.4
# a repeat is judged only on a source step clear of the render's frame-to-frame error (an output step's median miss of
# its source step): a test master's fade into black has a last step of 0.94 of it, which the chain removed, while the
# repeats in the local-motion fixtures stand still on steps of 13 and 15.5 of it
NOISE_TAU = 2.0


def _psnr(mse: float) -> float:
    """psnr in db of a mean square difference of 16-bit samples, capped at 100."""
    return 100.0 if mse == 0 else min(100.0, 10 * math.log10(65535 ** 2 / mse))


def _dot(a: Sequence[int], b: Sequence[int]) -> int:
    """dot product of two equal-length sample sequences."""
    return sum(map(operator.mul, a, b))


def _unscaled(a: Sequence[float], b: Sequence[float]) -> float:
    """how far a lies from the nearest multiple of b: what still tells a from b once a uniform contrast change between
    them is taken out. a fade scales a picture's structure frame by frame, and the sharpen raises it."""
    ab, bb = _dot(a, b), _dot(b, b)
    return math.sqrt(max(0.0, _dot(a, a) - (ab * ab / bb if bb else 0.0)))


def _thumbs(path: str, vf: str, samples: int) -> list[memoryview]:
    """one 16-bit thumbnail of `samples` values per frame, decoded through vf, without copying."""
    return [memoryview(f).cast('H') for f in cvt_media.raw_frames(path, vf, samples * 2)]


def _probe_pair(src: str, out: str) -> tuple[dict, dict, str]:
    """probe both files at once; the error names whichever failed."""
    with ThreadPoolExecutor(2) as pool:
        ps, po = pool.map(cvt_media.probe, (src, out))
    error = '; '.join(f'{name}: {p["error"]}' for name, p in (('source', ps), ('output', po)) if not p['ok'])
    return ps, po, error


def verify_video(src: str, out: str, expect_fps: float | None = None, expect_codec: str = 'notchlc',
                 expect_color: dict | None = None, expect_profile: str = '') -> dict:
    """check a rendered movie against its source: codec, size, no audio, frame count, exact fps, per-frame identity
    and alignment, and no repeated frames.

    colour tags are compared only when expect_color is given, and then only its keys: td's notchlc is bt601 full
    range at every size whatever its container tags say. a frame is wrong when its plain thumbnail misses its source
    frame by more than FLOOR_DB, when a source frame clear of the render's error is nearer to it than its own
    (MIN_MARGIN_DB), or when it sits in a run shifted toward one neighbouring source frame. a frame with no source frame
    clear of the render's error is undecidable: a wrong frame there is nearer the right one than twice that error."""
    t0 = time.perf_counter()
    r = {'ok': False, 'error': '', 'checks': {}, 'worst_frames': [], 'timings': {}}
    try:
        ps, po, r['error'] = _probe_pair(src, out)
        r['timings']['probe'] = round(time.perf_counter() - t0, 2)
        if r['error']:
            return r
        src_fps = Fraction(ps['fps_num'], ps['fps_den'])
        want_fps = Fraction(expect_fps).limit_denominator(1001) if expect_fps else src_fps
        step = want_fps / src_fps
        want_frames = ps['frames'] * step
        checks = r['checks']
        checks['codec'] = {'ok': po['codec'] == expect_codec, 'value': po['codec'], 'expect': expect_codec}
        if expect_profile:
            checks['profile'] = {'ok': po['profile'] == expect_profile, 'value': po['profile'],
                                 'expect': expect_profile}
        checks['size'] = {'ok': (po['width'], po['height']) == (ps['width'], ps['height']),
                          'value': f'{po["width"]}x{po["height"]}', 'expect': f'{ps["width"]}x{ps["height"]}'}
        if expect_color:
            checks['color'] = {'ok': all(po['color'].get(k) == v for k, v in expect_color.items()),
                               'value': po['color'], 'expect': expect_color}
        checks['audio'] = {'ok': not po['has_audio'], 'value': po['has_audio'], 'expect': False}
        checks['frames'] = {'ok': po['frames'] == want_frames, 'value': po['frames'],
                            'expect': int(want_frames) if want_frames.denominator == 1 else float(want_frames)}
        checks['fps'] = {'ok': Fraction(po['fps_num'], po['fps_den']) == want_fps,
                         'value': f'{po["fps_num"]}/{po["fps_den"]}', 'expect': f'{want_fps.numerator}/{want_fps.denominator}'}
        if step.denominator != 1:
            checks['alignment'] = {'ok': False, 'value': f'output/source fps ratio {step} is not a whole number'}
            return r
        f = int(step)
        n, n_id = ALIGN_N, len(range(0, ALIGN_N, ID_STRIDE))
        t1 = time.perf_counter()
        with ThreadPoolExecutor(2) as pool:
            s, o = pool.map(lambda path: _thumbs(path, ALIGN, PLAIN_N + n), (src, out))
        t2 = time.perf_counter()
        r['timings']['decode'] = round(t2 - t1, 2)
        sp, s = [x[:PLAIN_N] for x in s], [x[PLAIN_N:] for x in s]
        op, o = [x[:PLAIN_N] for x in o], [x[PLAIN_N:] for x in o]
        steps = [list(map(operator.sub, s[k + 1], s[k])) for k in range(len(s) - 1)]
        energy = [_dot(d, d) for d in steps]
        judged = [e > n * STEP_GATE for e in energy]
        ids = [tuple(map(float, x[::ID_STRIDE])) for x in s]
        structure = [tuple(v - HP_ZERO for v in x) for x in ids]  # the identity samples around their zero
        m = min(len(s), len(o) // f)
        oids = [tuple(map(float, o[k * f][::ID_STRIDE])) for k in range(m)]
        # the render's error on this clip: an output frame's median distance to its own source frame. a frame's best
        # match sits nearer than that where the chain flattened what told it from its neighbours (a fade's last faint
        # steps, which the debands land on a black tail), so evidence must clear the larger of the two
        err = statistics.median(map(math.dist, oids, ids)) if m else 0.0
        rows, undecidable = [], 0  # (output frame, plain psnr, shift toward the nearer neighbour, identity margin)
        nearest = []  # per output frame: is its own source frame its best match
        for k in range(m):
            dist = list(map(math.dist, itertools.repeat(oids[k]), ids))
            own, best = dist[k], min(dist)
            nearest.append(own <= best)
            clear = max(best, err)
            # the nearest source frame clear of the render's error, after a contrast change (a neighbour in a fade is
            # this frame's picture scaled); none means no frame can be told from this one
            j = next((j for j in sorted(range(len(dist)), key=dist.__getitem__)
                      if _unscaled(structure[j], structure[k]) > ID_TAU * clear), None)
            undecidable += j is None
            margin = 100.0 if j is None else _psnr(own * own / n_id) - _psnr(dist[j] ** 2 / n_id)
            e = list(map(operator.sub, o[k * f], s[k]))
            u = [v - HP_ZERO for v in s[k]]
            uu, eu = _dot(u, u), _dot(e, u)
            # the error's projection on the step to each neighbour: 1 means the output is that neighbour, and above
            # 0.5 it is nearer the neighbour than its own source frame. only the step's part beside the frame's own
            # structure counts: in a fade the step is that structure scaled, and the sharpen's contrast gain alone
            # would read as a lean toward the brighter neighbour (stage fades from and to black, 2026-11-04)
            leans = []
            for i, sign in ((k, 1), (k - 1, -1)):
                if 0 <= i < len(steps) and judged[i]:
                    su = _dot(steps[i], u)
                    side = energy[i] - (su * su / uu if uu else 0.0)
                    if side > n * STEP_GATE and side / n > (STEP_TAU * clear) ** 2 / n_id:
                        leans.append(sign * (_dot(e, steps[i]) - (su * eu / uu if uu else 0.0)) / side)
            # a frame shown out of place leans toward one neighbour and away from the other. a render that lost
            # something the master changes every frame (8-bit bands creeping through a fade, which the wide deband
            # rebuilds) leans toward both alike, so only the lean beyond the other side's counts
            shift = max(leans, default=0.0) - (max(0.0, min(leans)) if len(leans) == 2 else 0.0)
            psnr = _psnr(cvt_media.mean_square_diff(op[k * f][::ID_STRIDE], sp[k][::ID_STRIDE]))
            rows.append((k * f, psnr, shift, margin))
        hit = [shift > 0.5 for _, _, shift, _ in rows]
        # a misaligned run spans at least two frames; a lone hit is noise or one repeated frame, which the
        # duplicates check judges
        bad = [m for k, (m, psnr, _, margin) in enumerate(rows)
               if psnr < FLOOR_DB or margin < MIN_MARGIN_DB
               or (hit[k] and ((k and hit[k - 1]) or (k + 1 < len(hit) and hit[k + 1])))]
        checks['alignment'] = {'ok': bool(rows) and not bad, 'bad_frames': bad[:50], 'bad_count': len(bad),
                               'undecidable': undecidable,
                               'min_psnr': round(min(row[1] for row in rows), 2) if rows else 0.0,
                               'min_margin': round(min(row[3] for row in rows), 2) if rows else 0.0,
                               'max_shift': round(max(row[2] for row in rows), 3) if rows else 0.0}
        # the render's frame-to-frame error: how far an output step misses its source step, on the full high-passed
        # thumbnails like the steps it is weighed against (a small moving object is all but absent from the identity
        # samples), median over at most 200 steps whose two frames each match their own source frame best, so a shifted
        # run or a repeat cannot raise it
        clean = [k for k in range(min(m - 1, len(steps))) if nearest[k] and nearest[k + 1]]
        misses = []
        for k in clean[::max(1, len(clean) // 200)]:
            d = list(map(operator.sub, map(operator.sub, o[(k + 1) * f], o[k * f]), steps[k]))
            misses.append(_dot(d, d))
        noise = statistics.median(misses) if misses else 0.0  # an energy, like energy[a]
        # how much of each source frame's high-passed structure the render keeps (an energy ratio, at most 1): near
        # black the debands smooth away most of the master's faint grain, so the render moves that much less where only
        # the grain changes (a white-on-black master's fades: 3% kept at frames 10-12)
        kept = []
        for k in range(m):
            us, uo = [v - HP_ZERO for v in s[k]], [v - HP_ZERO for v in o[k * f]]
            have = _dot(us, us)
            kept.append(min(1.0, _dot(uo, uo) / have) if have else 1.0)
        dups = []
        for j in range(len(o) - 1):
            a = j // f  # the source step this output pair spans
            if a >= len(steps):
                break
            share = min(kept[a], kept[a + 1]) if a + 1 < m else 1.0
            if judged[a] and energy[a] * share > NOISE_TAU ** 2 * noise:
                d = list(map(operator.sub, o[j + 1], o[j]))
                # the output should move by 1/f of the source step; a repeated frame barely moves
                if _dot(d, d) < DUP_RATIO * energy[a] / f ** 2:
                    dups.append(j + 1)
        checks['duplicates'] = {'ok': not dups, 'frames': dups[:50], 'count': len(dups)}
        r['worst_frames'] = [{'frame': m, 'psnr': round(p, 2), 'shift': round(t, 3), 'margin': round(g, 2)}
                             for m, p, t, g in sorted(rows, key=lambda row: (-row[2], row[1]))[:10]]
        r['timings']['compare'] = round(time.perf_counter() - t2, 2)
        r['ok'] = all(c['ok'] for c in checks.values())
    except Exception as e:  # a bad file must never raise into the worker thread
        r['error'] = f'{type(e).__name__}: {e}'
    finally:
        r['timings']['total'] = round(time.perf_counter() - t0, 2)
    return r


def _opaque(path: str, probe: dict) -> bool:
    """true when every alpha sample of a still is at full scale."""
    [plane] = cvt_media.raw_frames(path, 'alphaextract,format=gray16le', probe['width'] * probe['height'] * 2)
    # full scale is 0xffff at 16 bits, and an 8-bit 255 widens to it too
    return not plane.strip(b'\xff')


def verify_still(src: str, out: str, expect_bits: int = 16, min_psnr: float = 35.0) -> dict:
    """check a rendered still: same size, the expected bit depth, alpha present when the source has it, and a low-res
    rgb psnr against the source. td writes every png as rgba, so an rgb source's output may carry an opaque alpha."""
    r = {'ok': False, 'error': '', 'checks': {}}
    try:
        ps, po, r['error'] = _probe_pair(src, out)
        if r['error']:
            return r
        src_alpha = cvt_media.pix_fmt_info(ps['pix_fmt'])[1]
        bits, alpha = cvt_media.pix_fmt_info(po['pix_fmt'])
        with ThreadPoolExecutor(2) as pool:
            (s,), (o,) = pool.map(lambda p: _thumbs(p, f'{THUMB},format=rgb48le', THUMB_W * THUMB_H * 3), (src, out))
        psnr = _psnr(cvt_media.mean_square_diff(s, o))
        r['checks'] = {
            'size': {'ok': (po['width'], po['height']) == (ps['width'], ps['height']),
                     'value': f'{po["width"]}x{po["height"]}', 'expect': f'{ps["width"]}x{ps["height"]}'},
            'pix_fmt': {'ok': bits == expect_bits and (alpha == src_alpha or (alpha and _opaque(out, po))),
                        'value': po['pix_fmt'],
                        'expect': f'{expect_bits}-bit ' + ('with alpha' if src_alpha else 'without alpha, or opaque')},
            'psnr': {'ok': psnr >= min_psnr, 'value': round(psnr, 2), 'min': min_psnr}}
        r['ok'] = all(c['ok'] for c in r['checks'].values())
    except Exception as e:  # a bad file must never raise into the worker thread
        r['error'] = f'{type(e).__name__}: {e}'
    return r


def null_check(src: str, out: str, frames: int = 1) -> dict:
    """full-resolution 16-bit rgb comparison of the first frames, a yuv source decoded as bt709 limited -> full:
    per-channel mean and max abs difference in 10-bit codes, and psnr. ok means the comparison ran."""
    t0 = time.perf_counter()
    r = {'ok': False, 'error': '', 'frames': 0, 'mean_abs10': {}, 'max_abs10': {}, 'psnr': {}, 'seconds': 0.0}
    try:
        ps, po, r['error'] = _probe_pair(src, out)
        if r['error']:
            return r
        forced = 'scale=in_color_matrix=bt709:in_range=tv,' if ps['pix_fmt'].startswith('yuv') else ''
        # psnr and blend pair frames by timestamp; restamp both by index so containers' rounding cannot shift a pair
        fc = (f"[0:v]{forced}format=gbrp16le,trim=end_frame={frames},settb=1,setpts=N,split[a1][a2];"
              f"[1:v]format=gbrp16le,trim=end_frame={frames},settb=1,setpts=N,split[b1][b2];"
              "[a1][b1]psnr,metadata=mode=print,nullsink;"
              # signalstats only reads yuv: carry the g, b and r difference planes as y, u and v
              "[a2][b2]blend=all_mode=difference,"
              "mergeplanes=format=yuv444p16le:map0s=0:map0p=0:map1s=0:map1p=1:map2s=0:map2p=2,"
              "signalstats,metadata=mode=print[s]")
        p = cvt_media.run_tool([cvt_media.FFMPEG, '-hide_banner', '-nostdin', '-nostats', '-v', 'info', '-i', src,
                                '-i', out, '-filter_complex', fc, '-map', '[s]', '-f', 'null', '-'])
        log = p.stderr.decode('utf-8', 'replace')

        def series(key: str) -> list[float]:
            """every per-frame value printed for one metadata key."""
            return [float(v) for v in re.findall(rf'{re.escape(key)}=([\d.]+)', log)]

        planes = {'r': 'V', 'g': 'Y', 'b': 'U'}
        mse = {c: series(f'lavfi.psnr.mse.{c}') for c in 'rgb'}
        if p.returncode or not mse['g']:
            r['error'] = cvt_media.tool_error(p) if p.returncode else 'no statistics in the ffmpeg log'
            return r
        mean_mse = {c: statistics.fmean(v) for c, v in mse.items()}
        mean_mse['all'] = statistics.fmean(mean_mse.values())
        r.update(ok=True, frames=len(mse['g']),
                 mean_abs10={c: round(statistics.fmean(series(f'lavfi.signalstats.{y}AVG')) / cvt_media.CODES10, 3)
                             for c, y in planes.items()},
                 max_abs10={c: round(max(series(f'lavfi.signalstats.{y}MAX')) / cvt_media.CODES10, 3)
                            for c, y in planes.items()},
                 psnr={c: 100.0 if m == 0 else round(min(100.0, 10 * math.log10(65535 ** 2 / m)), 2)
                       for c, m in mean_mse.items()})
    except Exception as e:  # a bad file must never raise into the worker thread
        r['error'] = f'{type(e).__name__}: {e}'
    finally:
        r['seconds'] = round(time.perf_counter() - t0, 2)
    return r


def level_count(path: str, row: int | None = None, frame: int = 0) -> dict:
    """distinct luma levels of one frame, along one row (or over the whole frame when row is None), to prove that
    10-bit or deeper precision survived."""
    r = {'ok': False, 'error': '', 'levels': 0, 'min10': 0, 'max10': 0, 'bit_depth': 0}
    try:
        pr = cvt_media.probe(path)
        if not pr['ok']:
            r['error'] = pr['error']
            return r
        crop = '' if row is None else f',crop=iw:1:0:{row}'
        vf = f"select='eq(n,{frame})',{cvt_media.luma_chain(pr['pix_fmt'])}format=gray16le{crop}"
        frames = cvt_media.raw_frames(path, vf, pr['width'] * (1 if row is not None else pr['height']) * 2)
        if not frames:
            r['error'] = f'frame {frame} not decoded'
            return r
        v = array('H', frames[0])
        # >> 6 gives the 10-bit code whether ffmpeg widened by shifting or by bit replication
        r.update(ok=True, levels=len(set(v)), min10=min(v) >> 6, max10=max(v) >> 6, bit_depth=pr['bit_depth'])
    except Exception as e:  # a bad file must never raise into the worker thread
        r['error'] = f'{type(e).__name__}: {e}'
    return r
