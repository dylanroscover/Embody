"""30 -> 60 fps for the converter, run outside td in a torch environment (the Rifepython parameter): decode a source
with ffmpeg, synthesize the in-between frames with RIFE 4.25 on the gpu, and write a lossless 10-bit hevc that the td
render reads like any source. source frames that land on the 60 fps grid pass through byte for byte, and are checked
again by decoding the result.

usage: python -I rife60.py SPEC.json. the spec, written by ConverterExt: src, out, model (the folder with
flownet_v4.25.pkl and the rife425 package), ffmpeg, pix_fmt, width, height, frames, kept, step [num, den], frames_out.
prints one json line, the result; an error goes to stderr with exit code 1.

part of Video Converter by Tridant (tridant.io), CC BY 4.0. the model loading, padding, flow-grid and scene-change
lines are adapted from vs-rife (https://github.com/HolyWu/vs-rife), and the model is hzwer's Practical-RIFE
(https://github.com/hzwer/Practical-RIFE, MIT, Copyright (c) 2021 hzwer). vs-rife's license:

MIT License

Copyright (c) 2021 HolyWu

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
import hashlib
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
from fractions import Fraction
from typing import Optional

import numpy as np
import torch
import torch.nn.functional as F

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I leaves the script's own folder off sys.path
import cvt_retime  # noqa: E402

SC_THRESHOLD = 0.15  # vs-rife's default: a mean luma change over 15% of full scale is a cut, not motion
MODULO = 64  # rife 4.25 runs on sizes padded to a multiple of 64
GPU_BYTES_PER_PX = 700  # peak gpu memory per frame pixel: 660-670 measured at 1920x1080 and 3200x1600 (2026-11-04)
TAGS = ['-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv']
NVENC_PIX = {'yuv420p10le': 'p010le', 'yuv444p10le': 'yuv444p16le'}  # nvenc's 10-bit inputs for each source format
# the byte check decodes the first 2 s back: a lossless encoder's faults hit every frame, and decoding a whole 6400 wall
# took 19 min on a workstation cpu (2026-11-05); every frame's packet is counted without decoding
CHECK_FRAMES = 120
_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
# a title or logo laid over moving footage never moves, but rife drags it with the footage: in every in-between its
# strokes broke up, and at 60 fps the title flickered (2026-11-08). where the picture holds still outlines, the
# in-between is the plain mix of its two source frames instead, which is exact for anything that does not move
STILL_SAMPLES = 48  # source frames spread over the clip, read at half size, that find what never moves
STILL_CODES = 12  # luma range (codes10) between the 10th and 90th percentile sample of a pixel that never moves
EDGE_CODES = 48  # luma step (codes10) from a still pixel to a neighbour's median that makes it an outline
REACH = 6  # px around a still outline that take the mix in full (rife's warp drags strokes about this far)
FEATHER = 4  # px over which the mix hands back to rife beyond REACH


def load(model_dir: str, scale: float) -> torch.nn.Module:
    """rife 4.25 in fp16 on the gpu: vs-rife's IFNet (the rife425 package) with flownet_v4.25.pkl, read as plain
    tensors (weights_only, so the file cannot run code). scale is the flow's resolution (0.5 estimates it at half)."""
    sys.path.insert(0, model_dir)
    from rife425.IFNet_HDv3_v4_25 import IFNet
    state = torch.load(os.path.join(model_dir, 'flownet_v4.25.pkl'), map_location='cpu', weights_only=True)
    state = {k.replace('module.', ''): v for k, v in state.items() if 'module.' in k}
    net = IFNet(scale, False)
    missing = net.load_state_dict(state, strict=False).missing_keys
    if missing:
        raise RuntimeError(f'flownet_v4.25.pkl lacks {len(missing)} of the network weights, {missing[0]} first')
    return net.eval().cuda().half()


def to_rgb(raw: bytes, sub: bool, w: int, h: int) -> tuple[torch.Tensor, torch.Tensor]:
    """a 10-bit bt.709 limited-range frame (yuv420p10le when sub, else yuv444p10le) as 1x3xHxW rgb 0-1 on the gpu, and
    its luma at quarter size in codes10 for the cut test."""
    t = torch.from_numpy(np.frombuffer(raw, np.uint16).astype(np.int16)).cuda().float()
    n = w * h
    y = t[:n].view(1, 1, h, w)
    if sub:
        uv = F.interpolate(t[n:].view(1, 2, h // 2, w // 2), size=(h, w), mode='bilinear', align_corners=False)
    else:
        uv = t[n:].view(1, 2, h, w)
    yy, cb, cr = (y - 64.0) / 876.0, (uv[:, :1] - 512.0) / 896.0, (uv[:, 1:] - 512.0) / 896.0
    rgb = torch.cat((yy + 1.5748 * cr, yy - 0.187324 * cb - 0.468124 * cr, yy + 1.8556 * cb), 1)
    return rgb.clamp(0.0, 1.0), F.avg_pool2d(y, 4)


def to_yuv(rgb: torch.Tensor, sub: bool) -> bytes:
    """1x3xHxW rgb 0-1 back to the source's 10-bit bt.709 limited-range planes."""
    r, g, b = (rgb[:, i:i + 1].float() for i in range(3))
    yy = 0.2126 * r + 0.7152 * g + 0.0722 * b
    cb, cr = (b - yy) / 1.8556, (r - yy) / 1.5748
    if sub:
        cb, cr = F.avg_pool2d(cb, 2), F.avg_pool2d(cr, 2)
    planes = (yy * 876.0 + 64.0, cb * 896.0 + 512.0, cr * 896.0 + 512.0)
    return torch.cat([p.round().clamp(0, 1023).flatten() for p in planes]).to(torch.int16).cpu().numpy().tobytes()


def still_mask(spec: dict, size: int, w: int, h: int) -> Optional[torch.Tensor]:
    """1x1xHxW on the gpu: 1 on and around the outlines that never move (titles, logos), 0 where rife runs; None when
    the picture has none. the outlines come from STILL_SAMPLES source frames spread over the whole clip, so a
    title that fades in with the picture still counts (the percentiles leave its first and last tenth out)."""
    every = max(1, spec['frames'] // STILL_SAMPLES)
    dec = subprocess.Popen([spec['ffmpeg'], '-v', 'error', '-hwaccel', 'cuda', '-i', spec['src'], '-vf',
                            f'select=not(mod(n\\,{every}))', '-fps_mode', 'passthrough', '-f', 'rawvideo', '-pix_fmt',
                            spec['pix_fmt'], '-'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, bufsize=size * 2, creationflags=_NO_WINDOW)
    hh, ww = h // 2 * 2, w // 2 * 2
    samples = []
    while len(raw := dec.stdout.read(size)) == size:
        y = np.frombuffer(raw, np.uint16, count=w * h).reshape(h, w)[:hh, :ww]
        samples.append(y.reshape(hh // 2, 2, ww // 2, 2).mean(axis=(1, 3)).astype(np.uint16))
    if dec.wait():
        raise RuntimeError(f'ffmpeg decode for the still mask failed: {dec.stderr.read().decode(errors="replace")}')
    n = len(samples)
    if n < 8:
        return None
    lo, mid, hi = n // 10, n // 2, n - 1 - n // 10
    q = np.partition(np.stack(samples), [lo, mid, hi], axis=0)
    del samples
    still = (q[hi].astype(np.int32) - q[lo]) <= STILL_CODES
    med = F.pad(torch.from_numpy(q[mid].astype(np.float32)).cuda().view(1, 1, hh // 2, ww // 2), (1, 1, 1, 1),
                mode='replicate')
    del q
    c = med[..., 1:-1, 1:-1]
    step = torch.stack([(c - n).abs() for n in (med[..., :-2, 1:-1], med[..., 2:, 1:-1], med[..., 1:-1, :-2],
                                                med[..., 1:-1, 2:])]).amax(0)  # the largest step to a 4-neighbour
    outline = (torch.from_numpy(still).cuda().view(1, 1, hh // 2, ww // 2) & (step > EDGE_CODES)).float()
    if not outline.any():
        return None
    m = F.pad(F.interpolate(outline, size=(hh, ww), mode='nearest'), (0, w - ww, 0, h - hh), mode='replicate')
    r, f = REACH + FEATHER, 2 * FEATHER + 1
    m = F.max_pool2d(F.max_pool2d(m, (1, 2 * r + 1), 1, (0, r)), (2 * r + 1, 1), 1, (r, 0))
    m = F.avg_pool2d(F.avg_pool2d(m, (1, f), 1, (0, FEATHER), count_include_pad=False), (f, 1), 1, (FEATHER, 0),
                     count_include_pad=False)
    return m.half()


def run(spec: dict) -> dict:
    w, h, pix = spec['width'], spec['height'], spec['pix_fmt']
    sub = pix == 'yuv420p10le'
    size = w * h * 3 if sub else w * h * 6  # bytes of one 10-bit frame
    mapping = cvt_retime.frame_map(spec['kept'], Fraction(*spec['step']), spec['frames_out'])
    free = torch.cuda.mem_get_info()[0]
    if free < w * h * GPU_BYTES_PER_PX:
        raise RuntimeError(f'not enough GPU memory for RIFE at {w}x{h}: about {w * h * GPU_BYTES_PER_PX >> 20} MB '
                           f'needed, {free >> 20} MB free')
    still = still_mask(spec, size, w, h)
    # one frame size per run: tune once. untuned, the 6400x1600 run overflowed the 11 GB card and stalled (2026-11-04)
    torch.backends.cudnn.benchmark = True
    scale = spec.get('scale', 1.0)
    net = load(spec['model'], scale)
    pad = max(MODULO, int(MODULO / scale))  # vs-rife: the flow's coarsest level must still divide the size
    pw, ph = math.ceil(w / pad) * pad, math.ceil(h / pad) * pad
    flow_div = torch.tensor([(pw - 1.0) / 2.0, (ph - 1.0) / 2.0], dtype=torch.float, device='cuda')
    grid = torch.cat([torch.linspace(-1.0, 1.0, pw, device='cuda').view(1, 1, 1, pw).expand(-1, -1, ph, -1),
                      torch.linspace(-1.0, 1.0, ph, device='cuda').view(1, 1, ph, 1).expand(-1, -1, -1, pw)], 1)
    dec = subprocess.Popen([spec['ffmpeg'], '-v', 'error', '-hwaccel', 'cuda', '-i', spec['src'], '-f', 'rawvideo',
                            '-pix_fmt', pix, '-'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, bufsize=size * 2, creationflags=_NO_WINDOW)
    # tag the raw input too: an untagged input makes ffmpeg's scaler convert to the output's tags
    enc = subprocess.Popen([spec['ffmpeg'], '-v', 'error', '-y', *TAGS, '-f', 'rawvideo', '-pix_fmt', pix,
                            '-s', f'{w}x{h}', '-r', '60', '-i', '-', '-c:v', 'hevc_nvenc', '-preset', 'p4', '-tune',
                            'lossless', '-pix_fmt', NVENC_PIX[pix], *TAGS, spec['out']],
                           stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           bufsize=size * 2, creationflags=_NO_WINDOW)
    try:
        return _pipe(spec, net, sub, size, w, h, pw, ph, mapping, flow_div, grid, dec, enc, still)
    finally:
        for p in (dec, enc):
            if p.poll() is None:
                p.kill()


def _pipe(spec: dict, net: torch.nn.Module, sub: bool, size: int, w: int, h: int, pw: int, ph: int, mapping: list,
          flow_div: torch.Tensor, grid: torch.Tensor, dec: subprocess.Popen, enc: subprocess.Popen,
          still: Optional[torch.Tensor]) -> dict:
    """the frame loop: source frames in from dec, the 60 fps frames out to enc, then the check."""
    qin: queue.Queue = queue.Queue(maxsize=4)
    qout: queue.Queue = queue.Queue(maxsize=4)
    failed: list = []

    def reader() -> None:  # pipe i/o in threads, so it overlaps the gpu work
        while len(raw := dec.stdout.read(size)) == size:
            qin.put(raw)
        qin.put(None)

    def writer() -> None:
        # a dead encoder must not stop the loop putting frames: keep taking them, and report it after
        while (raw := qout.get()) is not None:
            if not failed:
                try:
                    enc.stdin.write(raw)
                except OSError as e:
                    failed.append(e)
        try:
            enc.stdin.close()
        except OSError:
            pass

    steps: dict = {}
    threads = [threading.Thread(target=reader, daemon=True), threading.Thread(target=writer, daemon=True)]
    for th in threads:
        th.start()
    cache: dict = {}  # source frame -> [raw, rgb, features, quarter luma]; frame 0 stays for the loop's wrap
    read = 0
    copies: dict = {}  # output frame -> md5 of the source bytes it copies, for the frames the check decodes
    synthesized = held = copied = 0
    t0 = time.perf_counter()

    def frame(i: int, tensors: bool = False) -> list:
        nonlocal read
        while i not in cache:
            raw = qin.get()
            if raw is None:
                raise RuntimeError(f'the source ended after {read} frames; the map needs frame {i}')
            cache[read] = [raw, None, None, None]
            read += 1
        e = cache[i]
        if tensors and e[1] is None:
            rgb, e[3] = to_rgb(e[0], sub, w, h)
            e[1] = F.pad(rgb.half(), (0, pw - w, 0, ph - h))
            e[2] = net.encode(e[1])
        return e

    for k, (a, b, t) in enumerate(mapping):
        for i in [i for i in cache if i < a and i != 0]:
            del cache[i]
        if t == 0:
            raw = frame(a)[0]
        else:
            ea, eb = frame(a, True), frame(b, True)
            if (ea[3] - eb[3]).abs().mean().item() / 1023.0 > SC_THRESHOLD:
                raw = ea[0]  # a cut: hold the frame before it rather than blend two scenes
                held += 1
            else:
                if t not in steps:
                    steps[t] = torch.full((1, 1, ph, pw), t, dtype=torch.half, device='cuda')
                rgb = net(ea[1], eb[1], steps[t], flow_div, grid, ea[2], eb[2])[:, :, :h, :w]
                if still is not None:
                    rgb = torch.lerp(rgb, torch.lerp(ea[1], eb[1], t)[:, :, :h, :w], still)
                qout.put(to_yuv(rgb, sub))
                synthesized += 1
                continue
        copied += 1
        if k < CHECK_FRAMES:
            copies[k] = hashlib.md5(raw).hexdigest()
        qout.put(raw)
    qout.put(None)
    threads[1].join()
    while qin.get() is not None:  # the source frames past the last one the map used
        read += 1
    for p, name in ((enc, 'encode'), (dec, 'decode')):
        if p.wait() or (failed and p is enc):
            raise RuntimeError(f'ffmpeg {name} failed: {p.stderr.read().decode(errors="replace").strip()[-2000:]}')
    if read != spec['frames']:
        raise RuntimeError(f"the source decoded to {read} frames, the probe said {spec['frames']}")
    seconds = time.perf_counter() - t0

    # the check: decode the first CHECK_FRAMES back, compare the copied frames among them with the source bytes they
    # came from, and count every frame's packet
    ver = subprocess.Popen([spec['ffmpeg'], '-v', 'error', '-hwaccel', 'cuda', '-i', spec['out'], '-frames:v',
                            str(CHECK_FRAMES), '-f', 'rawvideo', '-pix_fmt', spec['pix_fmt'], '-'],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           bufsize=size * 2, creationflags=_NO_WINDOW)
    bad, k = [], 0
    while len(raw := ver.stdout.read(size)) == size:
        if k in copies and hashlib.md5(raw).hexdigest() != copies[k]:
            bad.append(k)
        k += 1
    ver.wait()
    if k != min(CHECK_FRAMES, spec['frames_out']):
        raise RuntimeError(f"the 60 fps file decodes {k} frames of the {min(CHECK_FRAMES, spec['frames_out'])} checked")
    ffprobe = os.path.join(os.path.dirname(spec['ffmpeg']), 'ffprobe' + os.path.splitext(spec['ffmpeg'])[1])
    counted = subprocess.run([ffprobe, '-v', 'error', '-select_streams', 'v:0', '-count_packets', '-show_entries',
                              'stream=nb_read_packets', '-of', 'csv=p=0', spec['out']], capture_output=True, text=True,
                             creationflags=_NO_WINDOW).stdout.strip()
    if counted != str(spec['frames_out']):
        raise RuntimeError(f"the 60 fps file holds {counted or 'no'} frames, not {spec['frames_out']}")
    return {'frames_in': read, 'frames_out': spec['frames_out'], 'synthesized': synthesized, 'held_cuts': held,
            'copies': copied, 'copies_checked': len(copies), 'copies_bad': bad[:10], 'copies_bad_count': len(bad),
            'still_px': 0 if still is None else int((still > 0.5).sum().item()),
            'seconds': round(seconds, 2),
            'check_seconds': round(time.perf_counter() - t0 - seconds, 2),
            'gpu_peak_mb': torch.cuda.max_memory_allocated() >> 20, 'device': torch.cuda.get_device_name(0)}


def main(argv: Optional[list] = None) -> int:
    try:
        with open((argv or sys.argv)[1], encoding='utf-8') as f:
            spec = json.load(f)
        with torch.inference_mode():
            print(json.dumps(run(spec)), flush=True)
        return 0
    except Exception as e:  # one line for the converter's error field: ffmpeg's cause sits above its last line
        print(f"{type(e).__name__}: {' | '.join(str(e).splitlines())}", file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
