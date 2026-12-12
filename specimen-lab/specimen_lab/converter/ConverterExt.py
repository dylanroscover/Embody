"""ConverterExt: the converter's job system on top of its render path.

Video Converter by Tridant (tridant.io). CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/): use, change and
share it, crediting Tridant.


tier 1, promoted: Scan(), ProcessNew(), Stop(), RedeliverLook(look), RedeliverFile(path), Install(), CheckInstall().
Install sets up the tools (cvt_install) on a worker, and refuses while a run is going, as a run does while it
installs. a scan cycle scans the
source trees, waits for files to settle and plans against the manifest; the actions it queues run one at a time:
analyze, render (main thread, frame-stepped), qc, then deliver and record. worker tasks run one at a time, each on its
own thread: they touch no td object, and onFrame, called by frame_exec on the main thread, hands their results to the
callbacks here.

tier 2: the render path (renderVideo, renderStill, applyUniforms, cancel and the pollable job), onFrame, ensurePars
and postInit. a render returns at once and goes on in run() steps across real td frames; on_done(result) runs on the
main thread when it ends, with result['error'] None on success.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
import traceback
from collections import Counter, deque
from datetime import datetime
from typing import Callable, Optional

import cvt_install
import cvt_log
import cvt_manifest
import cvt_media
import cvt_plan
import cvt_qc
import cvt_retime
import cvt_scan
import cvt_settings

_PREROLL = 5      # cooked frames a file switch settles across before the first capture
_WAIT_S = 10.0    # longest wait for the file to open or for one frame
_STABLE_S = 0.5   # output size unchanged this long = the writer has drained
_DRAIN_S = 120.0  # longest wait for the writer after the last frame; a 24640 px png takes about 24 s
_PER_FRAME = 2    # captures per td frame: the frame loop stays vsync-paced near 60 hz even with realTime off
_COOKRATE = 60.0
# glsl_final's format per output depth, and the pixel format the writer must then see: a png's depth follows its
# input top, and hevc main10 decodes to 16 bit only through nvdec (cpu decode is 8 bit)
_FORMATS = {16: ('rgba16fixed', '16-bit fixed (RGBA)'), 8: ('rgba8fixed', '8-bit fixed (RGBA)')}
# vectors-page order per glsl op: a uniform's block is its index here
_VECTORS = {
    **{name: ('uStep',) for name in cvt_settings.BANDS_OPS},
    'glsl_deband': ('uEnable', 'uThreshold', 'uRadius', 'uIterations'),
    'glsl_tensor': ('uRho',),
    'glsl_final': ('uEdgeAmt', 'uTexAmt', 'uDejag', 'uFlat', 'uDarkOver', 'uShadowFade', 'uNoiseSigma', 'uCoh',
                   'uEdgeGate', 'uTexGate', 'uRatioGate', 'uCoring', 'uDitherMode', 'uDitherAmp', 'uDitherAnimate',
                   'uFrame', 'uDitherOffset'),
}
_UFRAME = f'vec{_VECTORS["glsl_final"].index("uFrame")}valuex'

_INSTALLED = {name: cvt_install.DEFAULT_ROOT + '\\' + rel for name, rel in cvt_install.PAR_PATHS.items()}
_ASKED_KEY = 'tridant_converter_install_asked'
# what an "Embody it" paste shows, its scripts off: Status keeps its default there, and postInit replaces it when live
# a paste from embody.tools always arrives inert; only a file import runs the extension
_SCRIPTS_OFF = ("scripts are off (a paste is inert): save embody.tools/api/specimens/converter/tdn as converter.tdxn, "
                "then inside an empty Base COMP use Embody's Import TDXN (Current Network) to run it and install its "
                "tools")
_COLUMNS = ('dest_rel', 'look', 'kind', 'action', 'status', 'progress', 'error')
_ROUTINE = ('desktop.ini', 'dotfile', 'partial', 'lock file', 'not a video file', 'not a still file')  # no jobs row
_DELIVERED = ('delivered', 'adopted', 'changed')
_LABELS = {'videosource': 'Video Source', 'stillsource': 'Still Source', 'destination': 'Destination',
           'scratch': 'Scratch', 'manifest': 'Manifest', 'ffmpeg': 'ffmpeg', 'ffprobe': 'ffprobe'}
_GPU_MARGIN_MB = 1024.0  # left free after the chain: running out of gpu memory is a vulkan device loss, td goes down
_NVSMI = shutil.which('nvidia-smi') or 'nvidia-smi'  # td's own counter covers only td, not what other apps hold
_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_CUSTOM_ONLY = "me.par.Sharpenpreset.eval() == 'custom'"
_INHERIT = (' Per look: follows the Converter value until you set your own here; resetting the parameter to its '
            'default follows it again.')


def _menu(*names: str) -> dict:
    """menu attributes, labels the same as the tokens."""
    return {'menuNames': list(names), 'menuLabels': list(names)}


# (page, name, style, label, default, help, attributes); the per-look pars take their defaults from
# cvt_settings.PER_LOOK and appear on every look comp as well
_PARS = (
    ('Paths', 'Videosource', 'Folder', 'Video Source', '',
     'Root of the video look folders (10-bit HEVC .mp4/.mov). Every folder under it that holds files is a look, at any '
     'depth; files directly at the root are skipped. Empty: nothing runs until it is set.', {}),
    ('Paths', 'Stillsource', 'Folder', 'Still Source', '',
     'Root of the PNG stills, in look folders like the videos (the same root as Video Source is fine). Empty: nothing '
     'runs until it is set, or turn Include Stills off.', {}),
    ('Paths', 'Destination', 'Folder', 'Destination', '',
     'Delivery root. Outputs mirror the source tree as <Destination>\\<look>\\<name>. A top-level source folder '
     'listed in the destinations table delivers to its own root instead, without that folder in the path. '
     'The converter never creates this folder. While it is empty every command refuses; while it is missing, Process '
     'New, Watch and the redeliveries refuse to start, and Scan only reports.', {}),
    ('Paths', 'Scratch', 'Folder', 'Scratch', cvt_install.DEFAULT_ROOT + r'\scratch',
     'Working folder for renders before QC and delivery. On the same volume as Destination, delivery is a rename.', {}),
    ('Paths', 'Ffmpeg', 'File', 'ffmpeg', _INSTALLED['Ffmpeg'],
     "ffmpeg.exe for analysis, QC and the ProRes encode: a gyan.dev full build, which Install puts here. A bare "
     "'ffmpeg' runs TouchDesigner's bundled build, which cannot decode NotchLC.", {}),
    ('Paths', 'Ffprobe', 'File', 'ffprobe', _INSTALLED['Ffprobe'],
     'ffprobe.exe from the same build as ffmpeg.', {}),
    ('Paths', 'Manifest', 'File', 'Manifest', '',
     'The delivery manifest (JSON): one record per delivered file with its source, settings hash, QC and analysis. '
     'Default: converter_state\\<this COMP\'s name>\\manifest.json, so two converters never share one. Relative paths '
     'resolve against the project folder.', {'defaultExpr': "'converter_state/' + me.name + '/manifest.json'"}),
    ('Paths', 'Logfolder', 'Folder', 'Log Folder', '',
     'Folder for the run logs: one text file per run, with a timestamped line per step, every failure with its reason '
     'and a summary. Empty: a logs folder beside the Manifest. Relative paths resolve against the project folder.',
     {}),
    ('Paths', 'Rifepython', 'File', 'RIFE Python', _INSTALLED['Rifepython'],
     'Python of the torch environment (PyTorch with CUDA, numpy) that runs rife60.py for 60 fps deliveries; Install '
     'makes it. It runs as its own process, never inside TouchDesigner.', {'startSection': True}),
    ('Paths', 'Rifemodel', 'Folder', 'RIFE Model', _INSTALLED['Rifemodel'],
     "Folder holding RIFE 4.25 from vs-rife (MIT): flownet_v4.25.pkl and the rife425 package (vs-rife's "
     'IFNet_HDv3_v4_25.py and warplayer.py). Install puts it here.', {}),
    ('Paths', 'Rifeshare', 'Folder', 'RIFE Share', '',
     'Network folder of a rife worker (rife_worker.py) on a machine with a bigger GPU, such as \\\\gpu-box\\rife: '
     'the 60 fps interpolation of walls wider than 3840 px runs there and the 60 fps file comes back here for the LED '
     'chain. Empty: it runs on this machine with RIFE Python and RIFE Model. Use a folder only you and the worker '
     'machine can write: the worker runs the jobs it finds there and its 60 fps files are delivered.', {}),
    ('Run', 'Watch', 'Toggle', 'Watch', False,
     'On: rescan every Watch Interval and process new files once they are stable; while the Destination folder is '
     'missing, each rescan is refused. Stop turns it off.', {}),
    ('Run', 'Watchinterval', 'Float', 'Watch Interval (s)', 30.0, 'Seconds between Watch rescans.',
     {'min': 1, 'clampMin': True, 'normMin': 1, 'normMax': 300}),
    ('Run', 'Stablesecs', 'Float', 'Stable Seconds', 10.0,
     'A file is processed only after two scans at least this many seconds apart saw the same size and modification '
     'time. While a file is not yet stable, Process New waits this long and rescans.',
     {'min': 0, 'clampMin': True, 'normMax': 60}),
    ('Run', 'Scan', 'Pulse', 'Scan', None,
     'List every candidate and its planned action in the jobs table, without rendering.', {'startSection': True}),
    ('Run', 'Processnew', 'Pulse', 'Process New', None,
     'Scan (and, while a file is not yet stable, wait Stable Seconds and rescan), then render, check and deliver '
     'everything new or retryable, one file at a time. Delivered files are skipped. Refused while the Destination '
     'folder is missing.', {}),
    ('Run', 'Stop', 'Pulse', 'Stop', None,
     'Stop the file in flight at whatever step it is in, clear the queue and turn Watch off. realTime, cookRate and '
     'recording are restored; the stopped file is retried on the next run and the stop does not count as an attempt.',
     {}),
    ('Run', 'Onchanged', 'Menu', 'On Changed', 'flag',
     'A delivered file whose source changed or whose output went missing: flag (report it; RedeliverFile or '
     'RedeliverLook renders it again) or redeliver (render it again automatically).',
     {**_menu('flag', 'redeliver'), 'startSection': True}),
    ('Run', 'Onforeign', 'Menu', 'On Foreign', 'adopt',
     'A file at the destination that the manifest does not know: adopt (verify it against its source, then record '
     'it) or conflict (report it and never touch it).', _menu('adopt', 'conflict')),
    ('Run', 'Includevideos', 'Toggle', 'Include Videos', True, 'Process the videos under Video Source.', {}),
    ('Run', 'Includestills', 'Toggle', 'Include Stills', True, 'Process the stills under Still Source.', {}),
    ('Run', 'Panorama', 'Menu', 'Panorama', 'process',
     '*_P.png panoramas (very wide stills, 24640x1600 say): process (the LED chain, like any still), copy (deliver '
     'the source PNG byte for byte) or skip.', _menu('process', 'copy', 'skip')),
    ('Run', 'Maxattempts', 'Int', 'Max Attempts', 2,
     'Failed attempts after which a file is given up and reported as failed. A changed source starts over; '
     'RedeliverFile and RedeliverLook try once more.', {'min': 1, 'clampMin': True, 'normMin': 1, 'normMax': 5}),
    ('Run', 'Status', 'Str', 'Status', _SCRIPTS_OFF, 'Read-only: what the converter is doing.',
     {'readOnly': True, 'startSection': True}),
    ('Install', 'Install', 'Pulse', 'Install', None,
     'Download and set up what the converter runs, in %LOCALAPPDATA%\\Tridant\\Converter: ffmpeg and ffprobe (the '
     'gyan.dev build for this NVIDIA driver), a PyTorch environment and RIFE 4.25 for 60 fps, and the scripts and '
     'blue-noise tile this COMP carries; then point the Paths at them. Several GB the first time; each step skips '
     'what is already there. Windows and an NVIDIA driver 570 or later only.', {}),
    ('Install', 'Check', 'Pulse', 'Check', None,
     'Report what is installed and what Install would still do, without downloading or changing anything.', {}),
    ('Install', 'Installstatus', 'Str', 'Install Status', '', 'Read-only: progress and result of Install or Check.',
     {'readOnly': True}),
    ('Video', 'Notchquality', 'Float', 'NotchLC Quality', None,
     'NotchLC quality (qualityscale) 0-1. 1.0 keeps 10-bit gradients and the LSB10 dither; 0.9 or more is enough for '
     '8-bit dither only; 0.862 halves gradient levels.', {'min': 0, 'max': 1, 'clampMin': True, 'clampMax': True}),
    ('Video', 'Codec', 'Menu', 'Codec', None,
     "notchlc, prores422 or prores422hq: Apple ProRes 422 (apcn) or 422 HQ (apch), 10-bit 4:2:2 with the BT.709 "
     "matrix, limited range. TD renders the LED chain into a ProRes 4444 XQ file in Scratch and ffmpeg re-encodes it, "
     "because TD's own ProRes encoder writes the BT.2020 matrix whatever its output colour space. 422 flattens the "
     'chain\'s 10-bit dither in dark gradients and bands; HQ keeps it. NotchLC Quality does not apply to either.',
     _menu('notchlc', 'prores422', 'prores422hq')),
    ('Video', 'Fps', 'Menu', 'Frame Rate', None,
     'Every video is delivered at 60 fps as <name>_60fps.mov, interpolated with RIFE 4.25 before the LED chain: a '
     'clean 30 fps master gets an in-between after every frame, 24p held on 30 has its repeated frames dropped and runs '
     '24 -> 60, a 24 fps master runs 24 -> 60, a still held as a movie doubles. A master whose in-betweens are '
     'cross-faded, or whose cadence changes, is refused and not delivered: interpolating warps its ghosts, so it needs '
     'a re-export. 60force interpolates it anyway. A media server playing a 60 fps file must output at 60 Hz. '
     '30 renders the master as it is into <name>_30fps.mov, the 30 fps set that stays beside the 60 fps one: set a '
     'look to 30 to re-render it, then back. It needs a 30 fps master.',
     _menu('60', '60force', '30')),
    ('Still', 'Stillformat', 'Menu', 'Still Format', None,
     'PNG output: png16 (16-bit, exact) or png8dither (8-bit with the blue-noise dither).',
     _menu('png16', 'png8dither')),
    ('Deband', 'Debandenable', 'Toggle', 'Deband', None, 'Deband stage on or off.', {}),
    ('Deband', 'Debandthreshold', 'Float', 'Threshold (codes10)', None,
     'Largest step the deband smooths, in 10-bit codes.', {'min': 0, 'clampMin': True, 'normMax': 16}),
    ('Deband', 'Debandradius', 'Float', 'Radius (px)', None, 'Deband sampling radius in pixels.',
     {'min': 1, 'clampMin': True, 'normMin': 1, 'normMax': 64}),
    ('Deband', 'Debanditerations', 'Int', 'Iterations', None, 'Deband passes, 1 to 3.',
     {'min': 1, 'max': 3, 'clampMin': True, 'clampMax': True, 'normMin': 1, 'normMax': 3}),
    ('Deband', 'Debandstep', 'Float', 'Band Step (codes10)', None,
     'Wide deband, before the deband above: rebuilds wide flat bands up to this step into the ramps they were rounded '
     'from, moving no pixel by more than half of it (10-bit codes). 6 suits an 8-bit master through HEVC (one 8-bit '
     'level is 4); 0 turns it off. Deband off turns it off too.',
     {'min': 0, 'clampMin': True, 'normMax': 12, 'startSection': True}),
    ('Sharpen', 'Sharpenpreset', 'Menu', 'Preset', None,
     'LED sharpen: off, subtle, standard, strong, or custom (the amounts below).',
     _menu('off', 'subtle', 'standard', 'strong', 'custom')),
    ('Sharpen', 'Edgeamount', 'Float', 'Edge Amount', None, 'custom only: edge sharpening (standard 0.2).',
     {'enableExpr': _CUSTOM_ONLY, 'startSection': True}),
    ('Sharpen', 'Textureamount', 'Float', 'Texture Amount', None, 'custom only: texture sharpening (standard 0.4).',
     {'enableExpr': _CUSTOM_ONLY}),
    ('Sharpen', 'Dejag', 'Float', 'Dejag', None,
     'custom only: anti-jaggies. 0 in every preset: it misses shallow angles and costs oblique detail.',
     {'enableExpr': _CUSTOM_ONLY}),
    ('Sharpen', 'Flatcleanup', 'Float', 'Flat Cleanup', None,
     'custom only, videos: noise-gated cleanup of flat areas (standard 0.25). Stills never get it.',
     {'enableExpr': _CUSTOM_ONLY}),
    ('Sharpen', 'Darkovershoot', 'Float', 'Dark Overshoot', None,
     'custom only: overshoot allowed in dark areas, as a share of the local luma range (standard 0.02).',
     {'enableExpr': _CUSTOM_ONLY, 'normMax': 0.1}),
    ('Sharpen', 'Shadowfade', 'Float', 'Shadow Fade', None,
     'custom only: luma below which sharpening fades out (standard 0.08).',
     {'enableExpr': _CUSTOM_ONLY, 'normMax': 0.2}),
    ('Sharpen', 'Noisesigma', 'Float', 'Noise Sigma', None,
     'Source noise in 10-bit codes for the sharpen gates; 0 = auto, measured per file.',
     {'min': 0, 'clampMin': True, 'normMax': 4, 'startSection': True}),
    ('Dither', 'Dithermode', 'Menu', 'Mode', None,
     'Output dither: off, 10bit (for a 10-bit LED link) or 8bit. A png8dither still is always dithered at 8 bits.',
     _menu('off', '10bit', '8bit')),
    ('Dither', 'Ditheramount', 'Float', 'Amount (LSB)', None, 'Dither amplitude in LSB of the dither depth.',
     {'min': 0, 'clampMin': True, 'normMax': 2}),
    ('Dither', 'Ditheranimate', 'Menu', 'Animate', None,
     'auto (static at 30 fps, a new pattern every frame from 50 fps), static or animated.',
     _menu('auto', 'static', 'animated')),
)
_LOOKFOLDER = ('Look', 'Lookfolder', 'Str', 'Look Folder', '',
               "The look's folder relative to its source root, such as 01 Intro or Wall A\\Loops. Set by Scan.",
               {'readOnly': True})


def _stat(path: str) -> Optional[tuple[int, int]]:
    """(size, mtime_ns) of a file, or None when it does not exist."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns


def _norm(path: str) -> str:
    """a path as windows compares it."""
    return os.path.normcase(os.path.normpath(path))


def _now() -> str:
    return datetime.now().isoformat(timespec='seconds')


def _source(item: dict, sha1: str = '') -> dict:
    """a manifest record's source fields, from a scan item."""
    return {'path': item['path'], 'size': item['size'], 'mtime': item['mtime'], 'sha1': sha1}


def _ensurePar(comp: COMP, page: str, name: str, style: str, label: str, default: object, tip: str, attrs: dict,
               expr: str = '') -> None:
    """get or create one custom par and (re)apply its schema; only a new par gets its default as its value."""
    par = comp.par[name]
    created = par is None
    if created:
        pg = next((p for p in comp.customPages if p.name == page), None) or comp.appendCustomPage(page)
        par = getattr(pg, 'append' + style)(name, label=label)[0]
        # on a page restored from tdxn the new par lands at order 0, above the existing ones
        par.order = max((p.order for p in pg.pars if p is not par), default=-1) + 1
    elif par.style != style:
        raise ValueError(f'{comp.path}: {name} is a {par.style} par, the schema says {style}; refusing to replace it')
    par.label, par.help = label, tip
    for key, value in attrs.items():
        setattr(par, key, value)
    if style == 'Pulse':
        return
    par.default = bool(default) if style == 'Toggle' else default
    if expr:
        par.defaultExpr = expr
    if created:
        # reset() restores a default expression but not the constant a user lands on when switching to constant mode
        par.val = par.default
        par.reset()


def _row(action: dict) -> dict:
    """a jobs table row for a planned action: problems go to error, other reasons to status."""
    it = action['item']
    problem = action['action'] in ('conflict', 'failed')
    return {'dest_rel': it['dest_rel'] or os.path.join(it['look'], it['name']), 'look': it['look'], 'kind': it['kind'],
            'action': action['action'], 'status': '' if problem else action['reason'], 'progress': '',
            'error': action['reason'] if problem else ''}


def _forced(action: dict) -> dict:
    """a redelivery renders what plan would skip or only report, but still waits for a stable local source and never
    overwrites a conflict."""
    it = action['item']
    if it['skip_reason'] or action['action'] in ('render', 'adopt', 'wait', 'conflict'):
        return action
    if it['cloud_only'] or not it.get('stable'):
        return {**action, 'action': 'wait',
                'reason': f"{'cloud-only' if it['cloud_only'] else 'not stable'}, then render: redeliver"}
    return {**action, 'action': 'render', 'reason': f"redeliver ({action['reason']})"}


def _qcProblem(qc: dict) -> str:
    """the failed checks of a qc result, for an error field."""
    return qc['error'] or ', '.join(name for name, check in qc['checks'].items() if not check['ok'])


def _gpuNeedMB(w: int, h: int, kind: str, bits: int, preread: int) -> float:
    """the chain's gpu memory for one size, in MiB: the wide deband's full-res level, deband, luma and final at 16
    bits (final at 8 for a png8 still), the wide deband's float 1/4 and 1/16 levels, ratio at rg16, the half-res rgba32
    tensor, and the reader's 16-bit frames, preread + 2 for a video (wave 2a measured about 760 MB at 6400x1600 with
    preread 3, before the wide deband)."""
    frames = 1 if kind == 'still' else preread + 2
    return w * h * (8 + 8 + 8 + (8 if bits == 16 else 4) + 1.6 + 4 + 4 + 8 * frames) / 2 ** 20


# worker side: plain data in and out, no td object, not even a read

def _runTask(fn: Callable, args: tuple, results: queue.SimpleQueue) -> None:
    """a worker thread's body: the result or the error goes back through the queue."""
    try:
        results.put((fn(*args), None))
    except Exception as e:  # reported on the main thread, never raised in the worker
        results.put((None, f'{type(e).__name__}: {e}'))


def _gpuFreeMB() -> Optional[float]:
    """free memory of the first gpu across all processes, in MiB, from nvidia-smi; None when it cannot be read."""
    try:
        p = subprocess.run([_NVSMI, '--query-gpu=memory.free', '--format=csv,noheader,nounits'],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=15, creationflags=_NO_WINDOW)
        return float(p.stdout.split()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def _analyze(src: str, out: str) -> dict:
    """probe and analyze the source, hash it while it is cached, read the free gpu memory, make the scratch folder."""
    t0 = time.perf_counter()
    probe = cvt_media.probe(src)
    analysis = cvt_media.analyze(src, probe) if probe['ok'] else {}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return {'probe': probe, 'analysis': analysis, 'sha1': cvt_manifest.sha1_file(src), 'gpu_free_mb': _gpuFreeMB(),
            'seconds': round(time.perf_counter() - t0, 2)}


def _check(kind: str, src: str, out: str, bits: int, codec: str, fps: Optional[int] = None) -> dict:
    """qc of a render, or of a foreign file, against its source; a video must be the look's Codec, at fps when given
    (else at its source's rate)."""
    t0 = time.perf_counter()
    spec = cvt_settings.CODECS[codec]
    qc = (cvt_qc.verify_video(src, out, expect_fps=fps, expect_codec=spec['codec'], expect_color=spec['color'],
                              expect_profile=spec['profile']) if kind == 'video'
          else cvt_qc.verify_still(src, out, expect_bits=bits))
    qc['seconds'] = round(time.perf_counter() - t0, 2)
    return qc


def _adoptCheck(kind: str, src: str, dest: str, bits: int, codec: str, fps: Optional[int] = None) -> dict:
    """qc of a foreign destination file against the master, with its stat for the record. a 60 fps delivery is
    checked at 60 (the master's frames on every other frame); its 60 fps intermediate is gone by now."""
    qc = _check(kind, src, dest, bits, codec, fps)
    st = os.stat(dest)
    return {'qc': qc, 'output': {'path': dest, 'size': st.st_size, 'mtime': st.st_mtime}}


def _encode(xq: str, out: str, profile: str) -> dict:
    """the prores 422 file at profile from td's 4444 xq render, then the 4444 xq file removed: 10-20 GB a wall."""
    t0 = time.perf_counter()
    cvt_media.encode_prores422(xq, out, profile)
    seconds = round(time.perf_counter() - t0, 2)
    try:
        os.remove(xq)
        kept = ''
    except OSError as e:
        kept = f'{type(e).__name__}: {e}'
    return {'seconds': seconds, 'kept': kept}


def _copyFile(src: str, out: str) -> dict:
    """a panorama delivered as it is: a byte copy into scratch, checked by sha1."""
    t0 = time.perf_counter()
    os.makedirs(os.path.dirname(out), exist_ok=True)
    shutil.copyfile(src, out)
    a, b = cvt_manifest.sha1_file(src), cvt_manifest.sha1_file(out)
    ok = bool(a) and a == b
    return {'ok': ok, 'error': '' if ok else 'the copy differs from its source', 'sha1': a,
            'checks': {'sha1': {'ok': ok, 'value': b, 'expect': a}}, 'seconds': round(time.perf_counter() - t0, 2)}


def _move(out: str, dest: str, root: str, own_size: Optional[int]) -> dict:
    """deliver a checked file: never creates the destination root, never replaces a file that is not ours."""
    t0 = time.perf_counter()
    if not os.path.isdir(root):
        raise FileNotFoundError(f'destination root missing: {root}')
    size = (_stat(dest) or (None,))[0]
    if size is not None and size != own_size:
        raise FileExistsError(f'another file ({size} bytes) appeared at {dest}')
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.splitdrive(out)[0].lower() == os.path.splitdrive(dest)[0].lower():
        os.replace(out, dest)
    else:
        # across volumes: copy beside the target under a name scan skips, then rename it into place
        partial = os.path.join(os.path.dirname(dest), f'.{os.path.basename(dest)}.partial')
        shutil.copyfile(out, partial)
        os.replace(partial, dest)
    st = os.stat(dest)
    return {'path': dest, 'size': st.st_size, 'mtime': st.st_mtime, 'seconds': round(time.perf_counter() - t0, 2)}


def _retime(python: str, texts: dict, spec: dict, holder: dict) -> dict:
    """interpolate spec['src'] to 60 fps into spec['out'] with rife60.py, its own process in the torch environment;
    texts are the rife60 dats' text, written beside it first. holder['proc'] lets Stop end it. the result is rife60's
    json line plus the step's total time."""
    t0 = time.perf_counter()
    runner = cvt_install.write_scripts(cvt_install.paths(cvt_install.root_folder())['scripts'], texts)
    path = os.path.splitext(spec['out'])[0] + '.json'
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(spec, f)
    p = holder['proc'] = subprocess.Popen([python, '-I', runner, path], stdin=subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8',
                                          errors='replace', creationflags=_NO_WINDOW)
    limit = 300 + spec['frames_out']  # under one output frame a second is a hang, not a slow gpu
    try:
        out, err = p.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise TimeoutError(f'rife60 ran over {limit} s')
    finally:
        holder['proc'] = None
    if p.returncode:
        raise RuntimeError((err.strip().splitlines() or [f'rife60 exit code {p.returncode}'])[-1])
    r = json.loads(out.strip().splitlines()[-1])
    r['total_seconds'] = round(time.perf_counter() - t0, 2)
    return r


def _submitAhead(share: str, todo: list, state: dict) -> None:
    """queue the wide walls' 60 fps interpolations on the rife worker behind share, in queue order and at most
    cvt_retime.AHEAD at a time, so it interpolates while this machine renders the narrow ones. todo holds (master,
    analysis on record or None, force); a master without one is analyzed here first. its own thread: files and
    subprocesses only, no td. a wall it cannot queue is queued in its own turn, which reports what fails."""
    for src, analysis, force in todo:
        while not state['stop'] and cvt_retime.backlog(share) >= cvt_retime.AHEAD:
            time.sleep(5)
        if state['stop']:
            return
        if os.path.normcase(src) in state['started']:
            # the converter reached it first and queues it in its own turn; once collected its files leave the share,
            # so queued from here after that, the worker would interpolate it twice and no one would collect it
            continue
        try:
            if analysis is None:
                probe = cvt_media.probe(src)
                analysis = {**cvt_media.analyze(src, probe), 'probe': probe} if probe['ok'] else None
            if not analysis or not analysis.get('probe'):
                continue
            probe = analysis['probe']
            plan = cvt_retime.plan(probe, analysis, force=force)
            if plan['path'] in ('', 'none') or not cvt_retime.goes_remote(probe['width'], share):
                continue
            state['jobs'].append(cvt_retime.submit_remote(share, cvt_retime.job_spec(src, '', probe, plan, '', '')))
        except Exception as e:  # noqa: BLE001  read by the main thread when it reports the run
            state['errors'].append(f'{os.path.basename(src)}: {e}')


_STEPS = (_analyze, _retime, cvt_retime.run_remote, _encode, _check, _adoptCheck, _copyFile, _move)  # worker steps


class ConverterExt:
    """the converter: its job system, its parameters and its render path."""

    def __init__(self, ownerComp: COMP) -> None:
        self.ownerComp = ownerComp
        self.job: Optional[dict] = None
        # set when td rebuilds the extension: a render or worker result arriving afterwards belongs to no one
        self._dead = False
        self._results: queue.SimpleQueue = queue.SimpleQueue()
        self._tasks: deque = deque()
        self._task: Optional[Callable] = None
        # mutated on this thread only; workers load it and save snapshots of it
        self._manifest: Optional[dict] = None
        self._manifestPath = ''
        self._version = 0  # counts saved changes, so a plan made from an older snapshot is made again
        self._seen: dict = {}
        self._cycle: Optional[dict] = None
        self._queue: deque = deque()
        self._item: Optional[dict] = None
        self._rows: dict = {}
        self._run: Counter = Counter()
        self._log: Optional[cvt_log.RunLog] = None  # open from a run's first scan cycle until its queue empties
        self._proc: dict = {}  # 'proc': the running rife60 process, which a worker sets and Stop ends
        # the queue-ahead thread's; started: the masters the converter has reached, which that thread leaves alone
        self._ahead: dict = {'stop': True, 'share': '', 'jobs': [], 'errors': [], 'started': set()}
        # an Install or Check in flight: its worker writes 'text' and 'proc', Stop sets 'stop'
        self._install: Optional[dict] = None
        # 60 fps intermediates delivered while the chain's movie reader still had them open: removed once it lets go
        self._held: list = []
        self._nextWatch = 0.0

    def onInitTD(self) -> None:
        """converter is a tdxn comp: its children are rebuilt after this runs, so the setup waits a few frames."""
        run('args[0].postInit()', self, delayFrames=5)

    def onDestroyTD(self) -> None:
        """a source save rebuilds the extension: stop the render in flight so its exit path still restores td."""
        self._dead = True
        self.cancel()
        self._endRetime()
        self._ahead['stop'] = True  # its queued jobs stay: the next run's walls find their answers
        self._stopInstall()

    def postInit(self) -> None:
        """idempotent setup: the parameters of the converter and of every look, and the jobs table."""
        if self._dead:
            return
        self.ensurePars()
        looks = self.ownerComp.op('looks')
        for comp in looks.children if looks else ():
            self._ensureLookPars(comp)
        self._writeJobs()
        self._ensureTile()
        installed = os.path.isfile(self._settings()['ffmpeg'])
        self._status('idle' if installed else 'not installed: pulse Install on the Install page')
        if not installed:
            run('args[0].offerInstall()', self, delayFrames=30)

    def offerInstall(self) -> None:
        """the first time this comp loads live without its tools, ask once whether to install them; a choice is kept in
        the project root's storage (not the comp's, so an exported copy asks again in a new project)."""
        root = op('/')
        asked = root.fetch(_ASKED_KEY, [], search=False)
        if self._dead or ui.performMode or self.ownerComp.path in asked or os.path.isfile(self._settings()['ffmpeg']):
            return  # never a modal on a show machine running in perform mode
        root.store(_ASKED_KEY, asked + [self.ownerComp.path])
        choice = ui.messageBox(
            'Converter by Tridant',
            'This converter needs tools that are not on this machine yet:\n\n'
            '  - ffmpeg 9 (or 8 on drivers 570-609), about 0.4 GB\n'
            '  - a PyTorch CUDA environment, about 4.4 GB\n'
            '  - the RIFE 4.25 model for 60 fps, 24 MB\n\n'
            'Install downloads them into ' + cvt_install.root_folder() + ' and points the Paths page at them. '
            'It needs Windows and an NVIDIA GPU (driver 570 or newer) and takes a few minutes; TouchDesigner keeps '
            'running meanwhile. You can also do it later with Install on the Install page.\n\n'
            'Each tool comes under its own license: ffmpeg (gyan.dev full build) GPL v3, PyTorch and numpy BSD, '
            'RIFE (Practical-RIFE, vs-rife) MIT. The converter itself is CC BY 4.0, by Tridant (tridant.io).',
            buttons=['Later', 'Install'])
        if choice == 1:
            self.Install()

    def _ensureTile(self) -> None:
        """the dither's blue-noise tile, decoded from bluenoise_b64 into the install folder (an exported COMP carries no
        files), and moviefilein_bluenoise on it."""
        path = cvt_install.write_tile(cvt_install.root_folder(), self.ownerComp.op('bluenoise_b64').text)
        mfi = self.ownerComp.op('moviefilein_bluenoise')
        if mfi.par.file.eval() != path:
            mfi.par.file = path

    def ensurePars(self) -> None:
        """get or create the converter's parameters; the values a user set are never touched."""
        for page, name, style, label, default, tip, attrs in _PARS:
            default = cvt_settings.PER_LOOK[name][0] if name in cvt_settings.PER_LOOK else default
            _ensurePar(self.ownerComp, page, name, style, label, default, tip, attrs)

    # ---- tier 1

    def Scan(self) -> bool:
        """list every candidate and its planned action in the jobs table; renders nothing. False when busy."""
        return self._startCycle('scan', title='Scan')

    def ProcessNew(self) -> bool:
        """scan (while a file is not yet stable, wait Stablesecs and rescan), plan, then render, check and deliver
        what is new or retryable."""
        return self._startCycle('process', title='Process New')

    def RedeliverLook(self, look: str) -> bool:
        """render every file of one look again, whatever its state: look is its folder relative to the source root,
        such as '01 Intro' or 'Wall A\\Loops'."""
        key = _norm(look)
        return self._startCycle('process', lambda it: _norm(it['look']) == key, f'Redeliver look {look}')

    def RedeliverFile(self, path: str) -> bool:
        """render one file again, whatever its state: path is its source path or its destination-relative path."""
        key = _norm(path)
        return self._startCycle('process', lambda it: key in (_norm(it['path']), _norm(it['dest_rel'] or '')),
                                f'Redeliver file {path}')

    def Install(self) -> bool:
        """download and set up ffmpeg, the torch environment, RIFE 4.25 and the dat-carried scripts in the install
        folder, then point the Paths pars at them; each step skips what is already good. False when busy."""
        return self._startInstall(False)

    def CheckInstall(self) -> bool:
        """report each install step in Installstatus without downloading or changing anything. False when busy."""
        return self._startInstall(True)

    def Stop(self) -> None:
        """cancel the action in flight, clear the queue and turn Watch off; a render's exit restores realTime, cookRate
        and recording. the stopped file is retried on the next run, and the stop does not count as an attempt."""
        self.ownerComp.par.Watch = False
        self._stopInstall()
        self._cycle = None
        self._queue.clear()
        # queued saves stay; the scan's tasks go, and so does a queued step of the action in flight
        dropped = [fn for fn, _, _ in self._tasks if fn is not cvt_manifest.save]
        self._tasks = deque(t for t in self._tasks if t[0] is cvt_manifest.save)
        for row in self._rows.values():
            if row['status'] == 'queued':
                row['status'] = 'stopped'
        self._writeJobs()
        self._cancelAhead()
        a = self._item
        self._logLine(f"Stop: {a['item']['dest_rel']} ends at its current step" if a else 'Stop: nothing in flight')
        if not a:
            self._run.clear()
            self._status('stopped')
            self._closeLog('stopped')
            return
        a['stopped'] = True
        self._run['stopped'] = 1
        self._status('stopping')
        self.cancel()
        self._endRetime()
        if any(fn in _STEPS for fn in dropped):
            # its next step will never call back, so it ends here; an adoption never verified leaves its record alone
            if a['action'] == 'adopt':
                self._endItem(a, 'stopped')
            else:
                self._fail(a, 'stopped')

    # ---- tier 2: per frame, and the parameter handlers parexec finds by name

    def onFrame(self) -> None:
        """once per frame, from frame_exec: worker results to their callbacks, a due rescan or watch scan, progress."""
        while not self._results.empty():
            value, error = self._results.get()
            done, self._task = self._task, None
            try:
                done(value, error)
            except Exception as e:
                self._fault(e)
            self._pump()
        try:
            now = time.time()
            c = self._cycle
            if c and c['rescan_at'] and now >= c['rescan_at']:
                c['rescan_at'] = None
                self._scan(c)
            if self._install and self._install['text'] != self._install['shown']:
                self._install['shown'] = text = self._install['text']
                self._installStatus(text)
            if not (self._cycle or self._install) and now >= self._nextWatch and self.ownerComp.par.Watch.eval():
                self._nextWatch = now + float(self.ownerComp.par.Watchinterval.eval())
                self._startCycle('watch', title='Watch')
            if self.job and self._item:
                self._progress(f"{self.job['i']}/{self.job['n']}")
        except Exception as e:
            self._fault(e)

    def _onScanPulse(self, par: Par) -> None:
        self.Scan()

    def _onProcessnewPulse(self, par: Par) -> None:
        self.ProcessNew()

    def _onStopPulse(self, par: Par) -> None:
        self.Stop()

    def _onWatchValueChange(self, par: Par, prev: object) -> None:
        if par.eval():
            self._nextWatch = 0.0

    def _onInstallPulse(self, par: Par) -> None:
        self.Install()

    def _onCheckPulse(self, par: Par) -> None:
        self.CheckInstall()

    # ---- install

    def _startInstall(self, check_only: bool) -> bool:
        """Install or Check on a worker; _onInstalled reports it and points the Paths pars at what it installed."""
        title = 'Check' if check_only else 'Install'
        if self._install or self._cycle or self._item or self._queue or self.job:
            self._installStatus(f'{title} refused: busy, Stop or let the run finish first')
            return False
        o = self.ownerComp.op
        state = self._install = {'text': f'{title}: starting', 'shown': '', 'stop': False, 'proc': None}
        args = (cvt_install.root_folder(), os.path.join(app.binFolder, 'python.exe'),
                {name: o(name).text for name in cvt_install.SCRIPTS}, o('bluenoise_b64').text, state, check_only)
        self._work(cvt_install.run, args, lambda r, e: self._onInstalled(title, r, e))
        return True

    def _onInstalled(self, title: str, results: Optional[list], error: Optional[str]) -> None:
        self._install = None
        if error:
            # an InstallError already names its step
            return self._installStatus(f"{title} failed at {error.removeprefix('InstallError: ')}")
        done = all(r['ok'] for r in results) and results[-1]['step'] == 'self-check'
        if title == 'Install':
            for name, path in _INSTALLED.items():
                if self.ownerComp.par[name].eval() != path:
                    self.ownerComp.par[name] = path
            self._ensureTile()
        text = '; '.join(r['detail'] if r['ok'] else f"{r['step']}: {r['detail']}" for r in results)
        self._installStatus(f"{'installed' if done else 'not installed'}: {text}")

    def _stopInstall(self) -> None:
        """end an Install's download or pip at once."""
        if self._install:
            self._install['stop'] = True
            p = self._install.get('proc')
            if p:
                p.terminate()

    def _installStatus(self, text: str) -> None:
        """install progress and results show in Installstatus and Status alike."""
        if self.ownerComp.par.Installstatus.eval() != text:
            self.ownerComp.par.Installstatus = text
        self._status(text)

    # ---- worker tasks

    def _work(self, fn: Callable, args: tuple, done: Callable[[object, Optional[str]], None]) -> None:
        """queue fn(*args) for a worker; done(value, error) runs on the main thread once it returns."""
        self._tasks.append((fn, args, done))
        self._pump()

    def _pump(self) -> None:
        """start the next worker task when none is running: one at a time keeps them in order and off a render."""
        if self._task is None and self._tasks:
            fn, args, self._task = self._tasks.popleft()
            threading.Thread(target=_runTask, args=(fn, args, self._results), name='converter worker',
                             daemon=True).start()

    def _fault(self, e: Exception) -> None:
        """an unexpected error in a callback: report it and drop the action in flight unless a render still owns it."""
        debug(traceback.format_exc())
        if self._item and not self.job:
            self._item = None
        self._status(f'internal error: {e!r}')
        self._logLine(f'internal error: {e!r} (traceback in the textport)')
        self._next()

    # ---- scan cycles

    def _settings(self) -> dict:
        """the global parameters a job reads, as plain data for the workers; relative paths resolve against the
        project folder, and an empty Log Folder is a logs folder beside the manifest."""
        p = self.ownerComp.par
        paths = {}
        for name in ('Videosource', 'Stillsource', 'Destination', 'Scratch', 'Ffmpeg', 'Ffprobe', 'Manifest',
                     'Logfolder', 'Rifepython', 'Rifemodel', 'Rifeshare'):
            value = os.path.expandvars(str(p[name].eval()))
            paths[name.lower()] = os.path.normpath(os.path.join(project.folder, value)) if value else ''
        if not paths['logfolder'] and paths['manifest']:
            paths['logfolder'] = os.path.join(os.path.dirname(paths['manifest']), 'logs')
        # top-level source folders that deliver to a root of their own, such as another team's share
        table = self.ownerComp.op('destinations')
        rows = table.rows()[1:] if table else ()
        roots = {row[0].val: os.path.normpath(os.path.join(project.folder, row[1].val))
                 for row in rows if len(row) > 1 and row[0].val and row[1].val}
        # and file-name swaps per folder, one row each, such as a project prefix replaced for one recipient
        renames = {}
        for row in rows:
            if len(row) > 3 and row[0].val and row[2].val:
                renames.setdefault(row[0].val, []).append((row[2].val, row[3].val))
        return {**paths, 'roots': roots, 'renames': renames, 'stablesecs': float(p.Stablesecs.eval()), 'panorama': str(p.Panorama.eval()),
                'includevideos': bool(p.Includevideos.eval()), 'includestills': bool(p.Includestills.eval()),
                'policy': {'on_changed': str(p.Onchanged.eval()), 'on_foreign': str(p.Onforeign.eval()),
                           'max_attempts': int(p.Maxattempts.eval())}}

    def _startCycle(self, mode: str, pick: Optional[Callable[[dict], bool]] = None, title: str = '') -> bool:
        """scan, plan and (unless mode is scan) queue; process waits Stablesecs and rescans before it plans. only a
        scan runs while the destination root is missing. title names the command in the run log."""
        title = title or mode
        if self._cycle:
            return self._refuse(title, f"busy: a {self._cycle['mode']} scan is running")
        if self._install:
            return self._refuse(title, 'busy: Install is running')
        s = self._settings()
        need = {'videosource': s['includevideos'], 'stillsource': s['includestills'], 'destination': True,
                'scratch': True, 'manifest': True, 'ffmpeg': True, 'ffprobe': True}
        missing = [_LABELS[name] for name, needed in need.items() if needed and not s[name]]
        if missing:
            return self._refuse(title, f"set {', '.join(missing)} first (Paths page)", s)
        if os.path.normcase(os.path.abspath(s['scratch'])) == os.path.normcase(os.path.abspath(s['destination'])):
            # renders land in scratch under the delivered name: here a redelivery would overwrite a good delivery
            return self._refuse(title, 'Scratch is the Destination folder: pick another (Paths page)', s)
        tools = [s[name] for name in ('ffmpeg', 'ffprobe') if not os.path.isfile(s[name])]
        if mode != 'scan' and tools:
            return self._refuse(title, f"not found: {', '.join(tools)}: pulse Install on the Install page", s)
        if mode != 'scan' and not os.path.isdir(s['destination']):
            # planned against a missing root, every delivered file reads as output missing (under redeliver, a
            # re-render of everything), and no delivery could succeed
            return self._refuse(title, f"destination root missing, nothing queued: {s['destination']}", s)
        if self._manifestPath and s['manifest'] != self._manifestPath and (self._item or self._queue):
            return self._refuse(title, 'Manifest changed while files are queued: Stop, or let the queue finish, first')
        cvt_media.FFMPEG, cvt_media.FFPROBE = s['ffmpeg'], s['ffprobe']
        self._cycle = c = {'mode': mode, 'pick': pick, 's': s, 'title': title, 'waited': mode != 'process',
                           'rescan_at': None}
        self._openLog(s, title)
        if mode != 'watch':
            self._log.keep()
            if self._item or self._queue:  # a run in progress: this command's files join its queue and its log
                self._log.line(f'{title}: scanning for more files')
        if self._manifest is None or s['manifest'] != self._manifestPath:
            self._manifest, self._manifestPath = None, s['manifest']
            self._work(cvt_manifest.load, (s['manifest'],), lambda m, e: self._onLoaded(c, m, e))
        self._scan(c)
        return True

    def _onLoaded(self, c: dict, manifest: Optional[dict], error: Optional[str]) -> None:
        if error:
            if c is self._cycle:
                self._cycle = None
                return self._cycleFailed(c, f'manifest failed to load: {error}')
            self._status(f'manifest failed to load: {error}')
            return
        self._manifest = manifest

    def _scan(self, c: dict) -> None:
        s = c['s']
        self._cycleStatus(f"scanning ({c['mode']})")
        # a look at Frame Rate 30 names its videos <name>_30fps.mov: the scan, in its thread, reads no parameters.
        # a look without a comp yet follows the converter's own Frame Rate
        thirty = {comp.par.Lookfolder.eval(): '_30fps' if comp.par.Fps.eval() == '30' else cvt_scan.VIDEO_SUFFIX
                  for comp in self.ownerComp.op('looks').children if comp.par['Fps'] is not None}
        args = (s['videosource'] if s['includevideos'] else '', s['stillsource'] if s['includestills'] else '',
                {'panorama': s['panorama'],
                 'exclude': [project.folder, s['destination'], s['scratch'], *s['roots'].values()],
                 'suffixes': thirty,
                 'suffix': '_30fps' if self.ownerComp.par.Fps.eval() == '30' else cvt_scan.VIDEO_SUFFIX})
        self._work(cvt_scan.scan, args, lambda items, e: self._onScanned(c, items, e))

    def _onScanned(self, c: dict, items: Optional[list], error: Optional[str]) -> None:
        if c is not self._cycle:
            return
        if error or self._manifest is None:
            self._cycle = None
            return self._cycleFailed(c, f'scan failed: {error}' if error else 'scan stopped: the manifest is not loaded')
        s = c['s']
        for it in items:  # stability counts from the first sighting of a file's current size and mtime
            prev = self._seen.get(it['path'])
            if prev is None or (prev['size'], prev['mtime']) != (it['size'], it['mtime']):
                self._seen[it['path']] = prev = it
            it['stable'] = cvt_scan.stable(it, prev, s['stablesecs'])
        candidates = [it for it in items if not it['skip_reason']]
        if not c['waited'] and not all(it['stable'] for it in candidates if not c['pick'] or c['pick'](it)):
            c['waited'] = True
            c['rescan_at'] = (items[0]['scanned'] if items else time.time()) + s['stablesecs']
            self._cycleStatus(f"waiting {s['stablesecs']:g} s for files to settle")
            return
        c['items'] = items
        c['hashes'] = {(look, kind): cvt_plan.settings_hash(self._resolved(look, kind))
                       for look, kind in {(it['look'], it['kind']) for it in candidates}}
        self._plan(c)

    def _plan(self, c: dict) -> None:
        """plan the cycle's scan against a snapshot of the manifest."""
        s = c['s']
        c['version'] = self._version
        self._cycleStatus('planning')
        self._work(cvt_plan.plan, (c['items'], json.loads(json.dumps(self._manifest)), s['destination'], s['policy'],
                                   c['hashes'], s['roots'], s['renames']),
                   lambda actions, e: self._onPlanned(c, actions, e))

    def _onPlanned(self, c: dict, actions: Optional[list], error: Optional[str]) -> None:
        if c is not self._cycle:
            return
        if not error and c['version'] != self._version:
            # a record changed while plan ran: it may have seen a new delivery at the destination but not its record
            return self._plan(c)
        self._cycle = None
        if error:
            return self._cycleFailed(c, f'plan failed: {error}')
        actions = [a for a in actions if a['item']['skip_reason'] not in _ROUTINE]
        if c['pick']:
            actions = [_forced(a) for a in actions if c['pick'](a['item'])]
            if not actions:
                return self._cycleFailed(c, 'no such look or file in the sources')
        busy = {_norm(a['item']['dest_rel']) for a in self._queue}
        if self._item:
            busy.add(_norm(self._item['item']['dest_rel']))
        rows = dict(self._rows) if c['pick'] else {k: row for k, row in self._rows.items() if k in busy}
        queued = 0
        for a in actions:
            row = _row(a)
            key = _norm(row['dest_rel'])
            if key in busy:  # never queued twice: plan cannot see the queue
                continue
            if c['mode'] != 'scan' and a['action'] in ('render', 'adopt'):
                self._queue.append(a)
                row['status'] = 'queued'
                queued += 1
            rows[key] = row
        self._rows = rows
        self._run['total'] += queued
        self._writeJobs()
        counts = Counter(a['action'] for a in actions)
        planned = ', '.join(f'{n} {k}' for k, n in sorted(counts.items())) or 'no files'
        self._cycleStatus(f"{c['mode']}: {planned}" + (f'; {queued} queued' if queued else ''))
        if c['mode'] != 'watch' or queued:
            # the run's log closes if its last file finishes while this cycle scans: then a new one opens
            self._openLog(c['s'], c['title'])
            self._log.keep()
            self._log.line(f"{c['title']}: {planned}; {queued} queued" + ''.join(
                f"\n  {a['action']}: {_row(a)['dest_rel']}: {a['reason']}" for a in actions
                if a['action'] not in ('render', 'adopt') and a['reason'] != 'up to date'))
        if queued and c['mode'] != 'scan' and c['s']['rifeshare']:
            self._startAhead(c['s']['rifeshare'], [a for a in actions if a['action'] == 'render'])
        self._next()
        if not (self._item or self._queue):
            self._closeLog('scan only: nothing rendered' if c['mode'] == 'scan' else 'nothing queued')

    # ---- looks

    def _lookComp(self, look: str) -> COMP:
        """the look's settings comp, made on first sight: its op name comes from the folder, Lookfolder holds it."""
        looks = self.ownerComp.op('looks')
        key = _norm(look)
        for comp in looks.children:
            if comp.par['Lookfolder'] is not None and _norm(comp.par.Lookfolder.eval()) == key:
                return comp
        base = name = tdu.validName(look)
        n = 1
        while looks.op(name):
            n += 1
            name = f'{base}_{n}'
        comp = looks.create(baseCOMP, name)
        self._ensureLookPars(comp)
        comp.par.Lookfolder = look
        self._layoutLooks()
        return comp

    def _ensureLookPars(self, comp: COMP) -> None:
        """a look's parameters: each per-look par defaults to an expression on the converter's par of the same name."""
        _ensurePar(comp, *_LOOKFOLDER)
        for page, name, style, label, default, tip, attrs in _PARS:
            if name in cvt_settings.PER_LOOK:
                _ensurePar(comp, page, name, style, label, cvt_settings.PER_LOOK[name][0], tip + _INHERIT, attrs,
                           expr=f'parent.Converter.par.{name}')

    def _layoutLooks(self) -> None:
        """look comps in folder order, columns of 12, inside the looks annotation."""
        looks = self.ownerComp.op('looks')
        comps = sorted(looks.children, key=lambda comp: _norm(comp.par.Lookfolder.eval()))
        for i, comp in enumerate(comps):
            comp.nodeX, comp.nodeY = i // 12 * 400, -(i % 12 + 1) * 200
        notes = looks.findChildren(type=annotateCOMP, includeUtility=True, maxDepth=1)
        if notes and comps:
            x0, y0 = min(c.nodeX for c in comps), min(c.nodeY for c in comps)
            x1, y1 = max(c.nodeX + c.nodeWidth for c in comps), max(c.nodeY + c.nodeHeight for c in comps)
            notes[0].nodeX, notes[0].nodeY = x0 - 70, y0 - 70
            notes[0].nodeWidth, notes[0].nodeHeight = x1 - x0 + 140, y1 - y0 + 240

    def _resolved(self, look: str, kind: str) -> dict:
        """the settings that change one kind's output in one look, from the look's effective parameters."""
        comp = self._lookComp(look)
        values = {name: comp.par[name].eval() for name in cvt_settings.PER_LOOK}
        values['Panorama'] = self.ownerComp.par.Panorama.eval()
        return cvt_settings.resolved(values, kind)

    # ---- one action at a time

    def _next(self) -> None:
        """start the next queued action once nothing is in flight; report the run and release the chain when the queue
        is empty."""
        if self._item or self._dead:
            return
        self._held = cvt_retime.discard(self._held)  # the reader has moved on from all but the last delivery's
        if not self._queue:
            if self._run['total']:
                r = self._run
                self._status(f"{'stopped' if r['stopped'] else 'done'}: {r['delivered']} delivered, "
                             f"{r['adopted']} adopted, {r['failed']} failed")
                if self._log:
                    self._closeLog(self._log.summary(bool(r['stopped']), r['delivered'], r['adopted'], r['failed'],
                                                     r['footage']))
                self._run = Counter()
                self._release()
            return
        a = self._item = self._queue.popleft()
        self._run['k'] += 1
        it = a['item']
        self._ahead['started'].add(os.path.normcase(it['path']))  # from here the queue-ahead thread leaves it alone
        self._logLine(f"[{self._run['k']}/{self._run['total']}] {it['dest_rel']} ({it['kind']}, {a['action']}: "
                      f"{a['reason']})")
        s = a['s'] = self._settings()
        cvt_media.FFMPEG, cvt_media.FFPROBE = s['ffmpeg'], s['ffprobe']
        a['dest'], a['root'] = cvt_plan.destination(it, s['destination'], s['roots'], s['renames'])
        a['out'] = os.path.join(s['scratch'], it['dest_rel'])
        a['resolved'] = self._resolved(it['look'], it['kind'])
        a['hash'] = cvt_plan.settings_hash(a['resolved'])
        a['codec'] = a['resolved'].get('Codec', 'notchlc')  # resolved() leaves notchlc out, and a still has none
        a['bits'] = cvt_settings.STILL_BITS[a['resolved']['Stillformat']] if it['kind'] == 'still' else 16
        a['times'] = {}
        if a['action'] == 'adopt':
            self._stage(a, 'verifying')
            fps = 60 if it['kind'] == 'video' and a['resolved'].get('Fps', '30') != '30' else None
            self._work(_adoptCheck, (it['kind'], it['path'], a['dest'], a['bits'], a['codec'], fps),
                       lambda r, e: self._onAdopted(a, r, e))
            return
        if os.path.normcase(os.path.abspath(a['out'])) == os.path.normcase(os.path.abspath(a['dest'])):
            # a destinations-table root that is the Scratch folder: the render would overwrite the delivered file
            return self._fail(a, 'Scratch is this file\'s destination folder: pick another Scratch (Paths page)')
        rec = self._record(a)
        old = rec['source'] or {}
        same = (old.get('size'), old.get('mtime')) == (it['size'], it['mtime'])
        # retries of one delivery count up; a changed source or a new delivery of a delivered file starts over
        attempts = rec['attempts'] + 1 if same and rec['status'] not in _DELIVERED else 1
        rec.update(kind=it['kind'], look=it['look'], status='rendering', attempts=attempts, error='',
                   source=_source(it, old.get('sha1', '') if same else ''), settings_hash=a['hash'], updated=_now())
        self._save()
        if it['kind'] == 'still' and s['panorama'] == 'copy' and cvt_scan.is_panorama(it['name']):
            self._stage(a, 'copying')
            self._work(_copyFile, (it['path'], a['out']), lambda r, e: self._onChecked(a, r, e))
        else:
            self._stage(a, 'analyzing')
            self._work(_analyze, (it['path'], a['out']), lambda r, e: self._onAnalyzed(a, r, e))

    def _onAnalyzed(self, a: dict, r: Optional[dict], error: Optional[str]) -> None:
        if a.get('stopped'):
            return self._fail(a, 'stopped')
        if error:
            return self._fail(a, f'analysis failed: {error}')
        it, probe, analysis = a['item'], r['probe'], r['analysis']
        a['sha1'], a['times']['analyze'] = r['sha1'], r['seconds']
        a['analysis'] = {**analysis, 'probe': {k: probe[k] for k in ('width', 'height', 'frames', 'fps_num', 'fps_den',
                                                                      'codec', 'pix_fmt')}}
        problem = (probe['error'] if not probe['ok']
                   else f"ffprobe reads a {probe['kind']}, not a {it['kind']}" if probe['kind'] != it['kind']
                   # before the width check: an 8-bit source fails at any width, and only a 10-bit master fixes it
                   else f"source is {probe['bit_depth']}-bit {probe['codec']} ({probe['pix_fmt']}): the converter "
                        'needs a 10-bit master (HEVC Main10)' if it['kind'] == 'video' and probe['bit_depth'] < 10
                   else 'H.264 wider than 4096 px cannot be decoded on this GPU: re-encode it as HEVC'
                   if probe['codec'] == 'h264' and probe['width'] > 4096
                   else f"analysis failed: {analysis['error']}" if not analysis['ok'] else '')
        if problem:
            return self._fail(a, problem)
        if r['gpu_free_mb'] is None:
            return self._fail(a, 'cannot read the free GPU memory (nvidia-smi)')
        need = _gpuNeedMB(probe['width'], probe['height'], it['kind'], a['bits'],
                          int(self.ownerComp.op('moviefilein_src').par.prereadframes.eval()))
        # within a run the last file's textures are still allocated when nvidia-smi reads, and the switch to this
        # file is not known to free them before it allocates: they count as used
        if need + _GPU_MARGIN_MB > r['gpu_free_mb']:
            return self._fail(a, f'not enough GPU memory: the chain needs about {need:.0f} MB and leaves '
                                 f"{_GPU_MARGIN_MB:.0f} MB spare, {r['gpu_free_mb']:.0f} MB are free")
        self._logLine(f"  analyzed in {cvt_log.duration(r['seconds'])}: "
                      f"{cvt_log.source_text(probe, analysis, it['kind'])}")
        a['qc_src'] = it['path']  # what qc compares the render with: the source, or the 60 fps file made from it
        if it['kind'] == 'still':
            return self._render(a, it['path'], 0.0, 1)
        fps = a['resolved'].get('Fps', '30')  # resolved() leaves a 30 out, so it hashes as the 30 fps set did
        if it['dest_rel'].endswith('_30fps.mov') != (fps == '30'):
            # the name comes from the scan: a look changed since would deliver one rate under the other's name
            return self._fail(a, f'Frame Rate is {fps} but the scan named this file for the other rate: rescan')
        if fps == '30':
            if probe['fps_num'] != 30 * probe['fps_den']:
                return self._fail(a, f"Frame Rate 30 delivers the master as it is, and it runs at "
                                     f"{probe['fps_num'] / probe['fps_den']:g} fps")
            return self._render(a, it['path'], 30.0, probe['frames'])
        if fps not in ('60', '60force'):  # any other value would deliver another rate under a _60fps name
            return self._fail(a, f'Frame Rate is {fps!r}: a video goes out at 60 fps (60 or 60force) or 30')
        plan = cvt_retime.plan(probe, analysis, force=fps == '60force')
        if plan['error']:
            return self._fail(a, f"60 fps refused: {plan['error']}")
        if plan['path'] != 'none':
            return self._retimeStart(a, probe, plan)
        self._render(a, it['path'], probe['fps_num'] / probe['fps_den'], probe['frames'])

    def _startAhead(self, share: str, actions: list) -> None:
        """hand the queued videos' masters, with any analysis on record for the same bytes, to the queue-ahead thread;
        the look's Frame Rate is read here, on the main thread."""
        on_record = {(os.path.normcase(r['source']['path']), r['source'].get('size'), r['source'].get('mtime')):
                     r['analysis'] for r in self._manifest['files'].values()
                     if (r.get('source') or {}).get('path') and (r.get('analysis') or {}).get('probe')}
        todo = []
        for a in actions:
            it = a['item']
            if it['kind'] != 'video':
                continue
            fps = self._resolved(it['look'], 'video').get('Fps', '30')  # resolved() leaves a 30 out
            if fps == '30':
                continue  # delivered as it is: nothing to interpolate
            todo.append((it['path'], on_record.get((os.path.normcase(it['path']), it['size'], it['mtime'])),
                         fps == '60force'))
        if not todo:
            return
        prev = self._ahead
        if self._item and prev['share'] == share:
            # a later scan cycle mid-run (Watch, Process New): the old thread stops, but its jobs stay queued (one may
            # be the wall in flight), and the new thread shares its job list and started set, so nothing is cancelled
            # or sent twice
            prev['stop'] = True
            jobs, started = prev['jobs'], prev['started']
        else:
            self._cancelAhead()
            jobs, started = [], set()
        self._ahead = state = {'stop': False, 'share': share, 'jobs': jobs, 'errors': [], 'started': started}
        threading.Thread(target=_submitAhead, args=(share, todo, state), name='converter rife ahead', daemon=True).start()
        self._logLine(f'  the rife worker at {share} gets the wide walls of {len(todo)} videos ahead, '
                      f'{cvt_retime.AHEAD} at a time')

    def _cancelAhead(self) -> None:
        """stop queuing ahead, and cancel the jobs queued ahead that have no answer yet."""
        state = self._ahead
        state['stop'] = True
        for jid in state['jobs']:
            if not os.path.exists(os.path.join(state['share'], 'done', jid + '.json')):
                try:
                    cvt_retime.RemoteJob(os.path.join(state['share'], 'jobs', jid + '.cancel')).terminate()
                except OSError as e:
                    self._logLine(f'  could not cancel rife job {jid}: {e}')
        state['jobs'] = []

    def _retimeStart(self, a: dict, probe: dict, plan: dict) -> None:
        """queue the 60 fps interpolation into scratch; _onRetimed renders its result."""
        s = a['s']
        spec = cvt_retime.job_spec(a['item']['path'], os.path.splitext(a['out'])[0] + '.60fps.mp4', probe, plan,
                                   s['rifemodel'], s['ffmpeg'])
        a['retime'] = {'path': plan['path'], 'frames_in': probe['frames'], 'kept': len(plan['kept']),
                       'frames_out': plan['frames_out'], 'file': spec['out'], 'scale': spec['scale']}
        self._stage(a, 'interpolating')
        if cvt_retime.goes_remote(probe['width'], s['rifeshare']):
            self._work(cvt_retime.run_remote, (s['rifeshare'], spec, self._proc), lambda r, e: self._onRetimed(a, r, e))
            return
        if not os.path.isfile(s['rifepython']):
            return self._fail(a, f"RIFE Python not found: {s['rifepython']}: pulse Install on the Install page")
        texts = {name: self.ownerComp.op(name).text for name in cvt_install.SCRIPTS}
        self._work(_retime, (s['rifepython'], texts, spec, self._proc), lambda r, e: self._onRetimed(a, r, e))

    def _onRetimed(self, a: dict, r: Optional[dict], error: Optional[str]) -> None:
        if a.get('stopped'):
            return self._fail(a, 'stopped')
        if error:
            return self._fail(a, f'60 fps interpolation failed: {error}')
        a['times']['retime'] = r['total_seconds']
        a['retime'].update({k: r[k] for k in ('synthesized', 'held_cuts', 'copies', 'copies_bad_count', 'gpu_peak_mb',
                                              'seconds', 'check_seconds')})
        if r['copies_bad_count']:
            return self._fail(a, f"60 fps file: {r['copies_bad_count']} copied source frames changed in its encode")
        self._logLine(f"  interpolated in {cvt_log.duration(r['total_seconds'])} on {r.get('device', '?')}: "
                      f"{cvt_log.retime_text(a['retime'])}")
        a['qc_src'] = a['retime']['file']
        self._render(a, a['qc_src'], float(cvt_retime.OUT_FPS), r['frames_out'])

    def _render(self, a: dict, src: str, fps: float, frames: int) -> None:
        """start the item's render: its look's uniforms, then renderVideo or renderStill; _onRendered goes on."""
        it = a['item']
        u = cvt_settings.uniforms(a['resolved'], it['kind'], a['analysis']['noise_sigma10'], fps)
        flat = {name: value for block in u.values() for name, value in block.items()}
        self._stage(a, 'rendering')
        a['t_render'] = time.perf_counter()

        def done(result: dict) -> None:
            try:
                self._onRendered(a, result)
            except Exception as e:
                self._fault(e)

        try:
            if it['kind'] == 'video' and cvt_settings.CODECS[a['codec']]['codec'] == 'prores':
                # td's prores carries the bt2020 matrix: render 4444 xq beside out, _onRendered encodes out from it
                a['xq'] = os.path.splitext(a['out'])[0] + '.xq.mov'
                self.renderVideo(src, a['xq'], flat, fps, frames, done, codec='prores4444xq')
            elif it['kind'] == 'video':
                self.renderVideo(src, a['out'], flat, fps, frames, done, quality=float(a['resolved']['Notchquality']))
            else:
                self.renderStill(src, a['out'], flat, a['bits'], done)
        except Exception as e:
            self._fail(a, f'render did not start: {e!r}')

    def _endRetime(self) -> None:
        """end a running rife60: it would hold the gpu for minutes after a stop."""
        p = self._proc.get('proc')
        if p:
            try:
                p.terminate()
            except OSError as e:  # a remote job's cancel file on a share that went offline: the stop still goes on
                if self._log:
                    self._log.line(f'60 fps job not cancelled: {e}')

    def _onRendered(self, a: dict, result: dict) -> None:
        if self._dead:
            return
        a['times']['render'] = round(time.perf_counter() - a['t_render'], 2)
        a['render'] = {k: result.get(k) for k in ('frames', 'expected', 'waits', 'fps', 'loop_s', 'total_s', 'size')}
        if a.get('stopped'):
            return self._fail(a, 'stopped')
        if result['error']:
            return self._fail(a, f"render failed: {result['error']}")
        speed = f" at {result['fps']:g} fps" if a['item']['kind'] == 'video' and result.get('fps') else ''
        self._logLine(f"  rendered in {cvt_log.duration(a['times']['render'])}{speed}: "
                      f"{cvt_log.settings_text(a['resolved'], a['item']['kind'])}")
        if a.get('xq'):
            self._stage(a, 'encoding')
            self._work(_encode, (a['xq'], a['out'], cvt_settings.CODECS[a['codec']]['profile']),
                       lambda r, e: self._onEncoded(a, r, e))
            return
        self._startCheck(a)

    def _onEncoded(self, a: dict, r: Optional[dict], error: Optional[str]) -> None:
        if a.get('stopped'):
            return self._fail(a, 'stopped')
        if error:
            return self._fail(a, f'ProRes 422 encode failed: {error}')
        a['times']['encode'] = r['seconds']
        self._logLine(f"  encoded ProRes 422 {cvt_settings.CODECS[a['codec']]['profile']} (BT.709) in "
                      f"{cvt_log.duration(r['seconds'])}"
                      + (f"; the 4444 XQ render stays in Scratch: {r['kept']}" if r['kept'] else ''))
        self._startCheck(a)

    def _startCheck(self, a: dict) -> None:
        self._stage(a, 'checking')
        self._work(_check, (a['item']['kind'], a['qc_src'], a['out'], a['bits'], a['codec']),
                   lambda r, e: self._onChecked(a, r, e))

    def _onChecked(self, a: dict, qc: Optional[dict], error: Optional[str]) -> None:
        if error:
            return self._fail(a, f'qc did not run: {error}')
        a['qc'], a['times']['qc'] = qc, qc['seconds']
        if not qc['ok']:
            return self._fail(a, f'qc failed: {_qcProblem(qc)}')
        if a.get('stopped'):
            return self._fail(a, 'stopped')
        self._logLine(f"  QC ok in {cvt_log.duration(qc['seconds'])}: {cvt_log.qc_text(qc, a['item']['kind'])}")
        self._stage(a, 'delivering')
        own = (self._record(a)['output'] or {}).get('size')
        self._work(_move, (a['out'], a['dest'], a['root'], own), lambda r, e: self._onDelivered(a, r, e))

    def _onDelivered(self, a: dict, output: Optional[dict], error: Optional[str]) -> None:
        if error:
            return self._fail(a, f'not delivered: {error}')
        a['times']['deliver'] = output.pop('seconds')
        rec = self._record(a)
        rec.update(status='delivered', output=output, qc=a['qc'], analysis=a.get('analysis', {}), error='',
                   timings=a['times'], render=a.get('render', {}), retime=a.get('retime', {}), updated=_now())
        rec['source']['sha1'] = a.get('sha1') or a['qc'].get('sha1', '')
        self._save()
        self._logLine(f"  delivered in {cvt_log.duration(a['times']['deliver'])}: {output['path']} "
                      f"({cvt_log.size(output['size'])})")
        if a['item']['kind'] == 'video':
            p = a['analysis']['probe']
            self._run['footage'] += p['frames'] * p['fps_den'] / p['fps_num']
        f = a.get('retime', {}).get('file')
        if f:
            # the 60 fps intermediate, 10-20 GB a wall. moviefilein_src keeps it open until the next file loads, so one
            # it cannot remove yet waits in _held for the next item, or for _release at the end of the run
            self._held = cvt_retime.discard(self._held + [f])
        self._endItem(a, 'delivered')

    def _onAdopted(self, a: dict, r: Optional[dict], error: Optional[str]) -> None:
        it = a['item']
        rec = self._record(a)
        rec.update(kind=it['kind'], look=it['look'], source=_source(it), updated=_now())
        if not error and r['qc']['ok']:
            rec.update(status='adopted', output=r['output'], settings_hash=a['hash'], qc=r['qc'], error='')
            self._save()
            self._logLine('  adopted: the file already at the destination matches its source (checked in '
                          f"{cvt_log.duration(r['qc']['seconds'])})")
            return self._endItem(a, 'adopted')
        # a rejected file never becomes the record's output: plan reports it as a conflict while it stays
        rec.update(status='failed', attempts=0, error='foreign file failed verification', qc=r['qc'] if r else {})
        self._save()
        self._endItem(a, 'failed', f"foreign file failed verification: {error or _qcProblem(r['qc'])}")

    def _fail(self, a: dict, error: str) -> None:
        """record a failed attempt, with the qc and analysis it got to, and move on. a stop is not an attempt."""
        rec = self._record(a)
        if error == 'stopped':
            # plan reads 0 attempts as a rejected adoption, so a record that owns an output keeps 1
            rec['attempts'] = max(rec['attempts'] - 1, 1 if rec['output'] else 0)
        rec.update(status='failed', error=error, updated=_now(), timings=a.get('times', {}),
                   **{k: a[k] for k in ('qc', 'analysis', 'render', 'retime') if k in a})
        self._save()
        self._endItem(a, 'failed', error)

    def _endItem(self, a: dict, status: str, error: str = '') -> None:
        """close the action in flight: its row, the run's counts and its log line, then the next action. a stopped file
        counts as stopped, not failed."""
        self._setRow(a, status=status, progress='', error=error)
        stopped = 'stopped' in (status, error)
        self._run['stopped' if stopped else status] += 1
        if stopped:
            self._logLine('  stopped: it is retried on the next run')
        elif status == 'failed':
            self._logFailure(a, error)
        self._item = None
        self._next()

    # ---- manifest, jobs table, status

    def _record(self, a: dict) -> dict:
        """the item's manifest record, under the existing key that matches its dest_rel ignoring case."""
        files = self._manifest['files']
        it = a['item']
        key = next((k for k in files if _norm(k) == _norm(it['dest_rel'])), it['dest_rel'])
        return files.setdefault(key, {'kind': it['kind'], 'look': it['look'], 'source': None, 'settings_hash': '',
                                      'output': None, 'status': 'queued', 'analysis': {}, 'qc': {}, 'error': '',
                                      'attempts': 0, 'updated': ''})

    def _save(self) -> None:
        """save a snapshot of the manifest from a worker; one that fails is saved again with the next change."""
        self._version += 1
        self._work(cvt_manifest.save, (self._manifestPath, json.loads(json.dumps(self._manifest))), self._onSaved)

    def _onSaved(self, value: None, error: Optional[str]) -> None:
        if error:
            text = f'manifest save failed, kept in memory and saved with the next change: {error}'
            self._status(text)
            self._logLine(text)

    def _writeJobs(self) -> None:
        jobs = self.ownerComp.op('jobs')
        if jobs is not None:
            jobs.clear()
            jobs.appendRows([list(_COLUMNS)] + [[row[c] for c in _COLUMNS] for row in self._rows.values()])

    def _setRow(self, a: dict, **fields: str) -> None:
        self._rows.setdefault(_norm(a['item']['dest_rel']), _row(a)).update(fields)
        self._writeJobs()

    def _stage(self, a: dict, stage: str) -> None:
        self._setRow(a, status=stage)
        self._status(f"{stage} {self._run['k']}/{self._run['total']} {a['item']['dest_rel']}")

    def _progress(self, text: str) -> None:
        """the render's frame count, in the status line and the item's row."""
        a = self._item
        if a.get('progress') != text:
            a['progress'] = text
            row = self._rows[_norm(a['item']['dest_rel'])]
            row['progress'] = text
            self.ownerComp.op('jobs')[row['dest_rel'], 'progress'] = text
            self._status(f"rendering {self._run['k']}/{self._run['total']} {a['item']['dest_rel']} {text}")

    def _status(self, text: str) -> None:
        if self.ownerComp.par.Status.eval() != text:
            self.ownerComp.par.Status = text

    def _cycleStatus(self, text: str) -> None:
        """a scan cycle's status, which never hides the action in flight."""
        if not self._item:
            self._status(text)

    # ---- the run log

    def _openLog(self, s: dict, title: str) -> None:
        """the run's log: a run's first scan cycle makes it, the run's later cycles write into it."""
        if self._log:
            return
        self._log = log = cvt_log.RunLog(s['logfolder'], ''.join(title.lower().split()[:2]))
        log.line(f'{title}: converter run, {log.started:%Y-%m-%d}\n'
                 f"video source  {s['videosource'] if s['includevideos'] else '(Include Videos is off)'}\n"
                 f"still source  {s['stillsource'] if s['includestills'] else '(Include Stills is off)'}\n"
                 f"destination   {s['destination']}" +
                 ''.join(f"\n  {k} -> {v}" + ''.join(f' ({old} -> {new})' for old, new in s['renames'].get(k, ()))
                         for k, v in s['roots'].items()) +
                 f"\nscratch       {s['scratch']}\nmanifest      {s['manifest']}")

    def _logLine(self, text: str) -> None:
        if self._log:
            self._log.line(text)

    def _logFailure(self, a: dict, error: str) -> None:
        """a failed file in the run log: why, which attempt, and what scratch keeps of it."""
        if not self._log:
            return
        if a['action'] == 'adopt':
            self._log.line(f'  FAILED: {error}')
        else:
            kept = f"; scratch keeps {a['out']}" if _stat(a['out']) else ''
            self._log.line(f"  FAILED: {error} (attempt {self._record(a)['attempts']} of "
                           f"{a['s']['policy']['max_attempts']}){kept}")
        self._log.failures.append((a['item']['dest_rel'], error))

    def _closeLog(self, text: str = '') -> None:
        """end the run log with text; a log never kept (an idle watch rescan) leaves no file, and one that could not be
        written says so in Status."""
        log, self._log = self._log, None
        if not log or not log.kept:
            return
        if text:
            log.line(text)
        else:
            log.keep()  # writes what a failed write left pending
        if log.error:
            self._status(f'run log not written ({log.error}): {log.path}')

    def _refuse(self, title: str, text: str, s: Optional[dict] = None) -> bool:
        """a command that cannot start: why, in Status and the run log. a refused watch rescan logs nothing."""
        self._status(text)
        if title != 'Watch' and (self._log or (s and s['logfolder'])):
            self._openLog(s, title)
            self._log.keep()
            self._log.line(f'{title} refused: {text}')
            if not (self._cycle or self._item or self._queue):
                self._closeLog()
        return False

    def _cycleFailed(self, c: dict, text: str) -> None:
        """a scan cycle that ended in an error: why, in Status and (unless an idle watch rescan) the run log."""
        self._status(text)
        if c['mode'] != 'watch' or (self._log and self._log.kept):
            self._openLog(c['s'], c['title'])
            self._log.keep()
            self._log.line(f"{c['title']}: {text}")
        if not (self._item or self._queue):
            self._closeLog()

    # ---- the render path

    def cancel(self) -> None:
        """stop the render in flight at its next step; on_done still runs, with a 'cancelled' error."""
        if self.job:
            self.job['cancel'] = True

    def applyUniforms(self, u: dict) -> None:
        """set chain uniforms by name, each a number or, for a vec2 uniform, a pair; an unknown name raises."""
        unknown = set(u).difference(*_VECTORS.values())
        if unknown:
            raise KeyError(f'unknown uniforms: {sorted(unknown)}')
        for glsl, names in _VECTORS.items():
            g = self.ownerComp.op(glsl)
            g.seq.vec.numBlocks = len(names)
            for block, name in enumerate(names):
                if name in u:
                    g.par[f'vec{block}name'].val = name
                    value = u[name]
                    for axis, x in zip('xy', value if isinstance(value, (tuple, list)) else (value,)):
                        g.par[f'vec{block}value{axis}'].val = x

    def renderVideo(self, src: str, out: str, uniforms: dict, fps: float, frames: int,
                    on_done: Callable[[dict], None], quality: float = 1.0, codec: str = 'notchlc') -> None:
        """render frames 0..frames-1 of src into out, a stop-frame movie at exactly fps; frames and fps come from
        cvt_media.probe of src. codec is notchlc, with quality its qualityscale (Notchquality), or prores4444xq, 12-bit
        4:4:4 under td's bt2020 matrix, for cvt_media.encode_prores422."""
        job = self._begin('video', src, out, on_done, frames, 16, 'moviefileout_video')
        try:
            mfo = job['mfo']
            mfo.par.file = out
            mfo.par.fps = fps
            # the codec first: the pixel format menu follows it
            if codec == 'notchlc':
                mfo.par.videocodec = 'notchlc'
                mfo.par.videopixelformat = 'rgb'
                mfo.par.qualityscale = quality
                mfo.par.secondarycompression = 1  # off writes notchlc that ffmpeg decodes as garbage
            elif codec == 'prores4444xq':
                mfo.par.videocodec = 'prores'
                mfo.par.videocodectype = 'prores4444xq'
                mfo.par.videopixelformat = 'yuva444412bit'  # its yuv44410bit reads back off by either matrix
            else:
                raise ValueError(f'unknown codec {codec!r}')
            job['prior'] = (project.realTime, project.cookRate)
            project.realTime = False  # realtime skips slow frames and the writer repeats the last image
            project.cookRate = _COOKRATE
            self._load(job, uniforms)
        except Exception as e:
            self._finish(job, e)

    def renderStill(self, src: str, out: str, uniforms: dict, bits: int, on_done: Callable[[dict], None]) -> None:
        """render the png src into out at bits 16 (png16) or 8 (png8dither, whose dither comes from uniforms)."""
        job = self._begin('still', src, out, on_done, 1, bits, 'moviefileout_still')
        try:
            job['mfo'].par.file = out
            self._load(job, uniforms)
        except Exception as e:
            self._finish(job, e)

    def _begin(self, kind: str, src: str, out: str, on_done: Callable[[dict], None], frames: int, bits: int,
               writer: str) -> dict:
        """the job dict of a new render; one render at a time."""
        if self.job:
            raise RuntimeError(f'a render is already running: {self.job["out"]}')
        o = self.ownerComp.op
        self.job = {'kind': kind, 'src': src, 'out': out, 'on_done': on_done, 'n': int(frames), 'bits': bits,
                    'mfi': o('moviefilein_src'), 'mfo': o(writer), 'top': o('null_out'), 'cancel': False,
                    'i': 0, 'waits': 0, 'settled': 0, 't_wait': time.perf_counter()}
        return self.job

    def _load(self, job: dict, uniforms: dict) -> None:
        """set the chain up for the job, point the reader at src and start settling."""
        if job['n'] < 1:
            raise ValueError(f'nothing to render: {job["n"]} frames')
        # every colour result of the spikes assumes a pass-through working colour space
        if project.workingColorSpace.name != 'PASS_THROUGH':
            raise RuntimeError(f'working colour space is {project.workingColorSpace.name}, not PASS_THROUGH')
        self.ownerComp.op('glsl_final').par.format = _FORMATS[job['bits']][0]
        self.applyUniforms(uniforms)
        mfi = job['mfi']
        mfi.par.index = 0
        mfi.par.file = job['src']
        mfi.par.reloadpulse.pulse()
        run(self._preroll, job, delayFrames=1)

    def _preroll(self, job: dict) -> None:
        """settle the file switch across cooked frames until frame 0 is on the gpu, check depths, arm the writer."""
        try:
            if job['cancel']:
                raise RuntimeError('cancelled')
            mfi = job['mfi']
            mfi.cook(force=True)  # an undemanded reader never loads: cook it on every settling frame
            job['settled'] += 1
            if not (job['settled'] >= _PREROLL and mfi.isOpen and not mfi.isOpening and mfi.numImages == job['n']
                    and mfi.lastIndexUploaded == 0):
                if mfi.isInvalid:
                    raise RuntimeError(f'source failed to load: {job["src"]}')
                self._again(job, self._preroll, f'open={mfi.isOpen} images={mfi.numImages} expected={job["n"]}')
                return
            if job['kind'] == 'video' and mfi.pixelFormat != _FORMATS[16][1]:
                raise RuntimeError(f'decode is {mfi.pixelFormat}, not 16-bit fixed: hardware decode fell back')
            job['top'].cook(force=True)
            if job['top'].pixelFormat != _FORMATS[job['bits']][1]:
                raise RuntimeError(f'writer input is {job["top"].pixelFormat}, not {job["bits"]}-bit fixed')
            job['before'] = _stat(job['out'])  # a file already at out is not this job's output
            if job['kind'] == 'video':
                job['mfo'].par.record = 1
            job.update(t0=time.perf_counter(), t_wait=time.perf_counter())
            run(self._step, job, delayFrames=1)
        except Exception as e:
            self._finish(job, e)

    def _step(self, job: dict) -> None:
        """capture up to _PER_FRAME frames, then hand the rest of the td frame back."""
        try:
            if job['cancel']:
                raise RuntimeError('cancelled')
            mfi, mfo = job['mfi'], job['mfo']
            uframe = self.ownerComp.op('glsl_final').par[_UFRAME]
            for _ in range(_PER_FRAME):
                i = job['i']
                # the read blocks until frame i is on the gpu: it is the gate, not a status read
                if mfi.lastIndexUploaded != i:
                    self._again(job, self._step, f'frame {i} never reached the gpu (reader holds {mfi.lastIndexUploaded})')
                    return
                uframe.val = i
                mfo.par.addframe.pulse()
                mfo.cook(force=True)
                job['i'] = i + 1
                job['t_wait'] = time.perf_counter()
                if job['i'] == job['n']:
                    job['t_last'] = time.perf_counter()
                    run(self._close, job, delayFrames=1)
                    return
                mfi.par.index = job['i']  # decode the next frame while td finishes this one
            run(self._step, job, delayFrames=1)
        except Exception as e:
            self._finish(job, e)

    def _again(self, job: dict, step: Callable[[dict], None], why: str) -> None:
        """retry step on the next td frame, or fail the job once it has waited _WAIT_S."""
        job['waits'] += 1
        if time.perf_counter() - job['t_wait'] > _WAIT_S:
            raise TimeoutError(why)
        run(step, job, delayFrames=1)

    def _close(self, job: dict) -> None:
        """stop recording; the writer finishes the file on its own thread."""
        try:
            job['mfo'].par.record = 0
            job.update(t_off=time.perf_counter(), size=-1, t_size=time.perf_counter())
            run(self._drain, job, delayFrames=1)
        except Exception as e:
            self._finish(job, e)

    def _drain(self, job: dict) -> None:
        """done when the file at out, changed since the writer was armed, has held its size for _STABLE_S."""
        err = None
        try:
            now = time.perf_counter()
            st = _stat(job['out'])
            size = st[0] if st and st != job['before'] else -1
            if size != job['size']:
                job['size'], job['t_size'] = size, now
            if size <= 0 or now - job['t_size'] < _STABLE_S:
                if now - job['t_off'] > _DRAIN_S:
                    raise TimeoutError(f'output unfinished {_DRAIN_S:.0f} s after the last frame: {job["out"]}')
                run(self._drain, job, delayFrames=1)
                return
        except Exception as e:
            err = e
        self._finish(job, err)

    def _finish(self, job: dict, err: Optional[Exception]) -> None:
        """every exit lands here: restore realTime and cookRate, stop recording, then report."""
        result = {'kind': job['kind'], 'src': job['src'], 'out': job['out'], 'frames': job['i'],
                  'expected': job['n'], 'waits': job['waits'], 'error': repr(err) if err else None}
        if 'prior' in job:
            try:
                project.realTime, project.cookRate = job['prior']
            except Exception as e:
                result['restore_error'] = repr(e)
        try:
            job['mfo'].par.record = 0
        except Exception as e:
            result['record_error'] = repr(e)
        if 't_last' in job:
            end = job.get('t_size', time.perf_counter())
            result.update(size=job.get('size'), loop_s=round(job['t_last'] - job['t0'], 3),
                          total_s=round(end - job['t0'], 3), fps=round(job['i'] / max(1e-9, end - job['t0']), 2))
        if self.job is job:
            self.job = None
        job['on_done'](result)

    def _release(self) -> None:
        """between runs the reader holds the blue-noise tile instead of the last file, so the chain gives back that
        file's textures until the next render."""
        o = self.ownerComp.op
        mfi = o('moviefilein_src')
        mfi.par.index = 0
        mfi.par.file = o('moviefilein_bluenoise').par.file.eval()
        run(self._shrink, time.perf_counter(), delayFrames=1)

    def _shrink(self, t0: float) -> None:
        """cook the chain until it runs at the tile's size: nothing demands it between runs, so by itself it would keep
        the last file's textures."""
        if self._dead or self.job:  # a new render owns the chain
            return
        o = self.ownerComp.op
        o('moviefilein_src').cook(force=True)
        top = o('null_out')
        top.cook(force=True)
        if top.width != o('moviefilein_bluenoise').width and time.perf_counter() - t0 < _WAIT_S:
            run(self._shrink, t0, delayFrames=1)
        else:
            self._dropHeld(10)

    def _dropHeld(self, tries: int) -> None:
        """remove the intermediates the reader held, now it reads the tile: once a second while it still lets go."""
        self._held = cvt_retime.discard(self._held)
        if self._held and tries > 1 and not self._dead and not self.job:
            run(self._dropHeld, tries - 1, delayFrames=60)
