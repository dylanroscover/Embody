"""Install: the converter's tools in one folder on this machine: ffmpeg and ffprobe, a torch environment and RIFE 4.25
for the 60 fps interpolation, and the scripts and blue-noise tile the COMP carries in its DATs (an exported COMP has
no files of its own). stdlib only, no td: it runs in a worker thread, and in the tests.

each step checks first and does nothing when its result is already good. a download goes to <name>.partial (resumed
when one is there), is hashed against its pin, then renamed into place. nothing is ever removed recursively: a broken
torch environment is moved aside.
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from typing import Callable

DEFAULT_ROOT = r'%LOCALAPPDATA%\Tridant\Converter'
# the paths pars Install points at, relative to the install folder
PAR_PATHS = {'Ffmpeg': r'ffmpeg\ffmpeg.exe', 'Ffprobe': r'ffmpeg\ffprobe.exe', 'Rifepython': r'env\Scripts\python.exe',
             'Rifemodel': 'rife'}
SCRIPTS = ('rife60', 'cvt_retime', 'rife_worker')  # rife60 imports cvt_retime from its own folder
TILE = 'bluenoise128.png'
MIN_DRIVER = 570  # cuda 12.8 (the torch build) and ffmpeg 8.0.1's nvenc both need 570
# gyan.dev full builds (nvenc, nvdec, notchlc decode), newest first, with the oldest driver their nvenc runs on: 9.0.1
# asks for nvenc api 13.1 (driver 610) and fails on older drivers with "Nothing was written into output file"
FFMPEG_BUILDS = (
    ('9.0.1', 610, 'https://github.com/GyanD/codexffmpeg/releases/download/9.0.1/ffmpeg-9.0.1-full_build.zip',
     '2e8e28af97c2ae338ccef92e36da9b2a4cd21d0cad9dde093545606cb07f5b00'),
    ('8.0.1', 570, 'https://github.com/GyanD/codexffmpeg/releases/download/8.0.1/ffmpeg-8.0.1-full_build.zip',
     '467cde100a47ed4b03a897988aeb4a296890c1e2b2d2864204657d002bc5fb90'),
)
FFMPEG_FILES = ('bin/ffmpeg.exe', 'bin/ffprobe.exe', 'LICENSE', 'README.txt')  # what Install keeps of the zip
TORCH_INDEX = 'https://download.pytorch.org/whl/cu128'
TORCH_PINS = {'torch': '2.11.0+cu128', 'numpy': '2.2.6'}
# every package the environment gets, by version and wheel hash (python 3.11, plus 3.12/3.13 for newer td builds),
# installed with --require-hashes --only-binary :all: --no-deps: nothing floats and nothing builds from source
TORCH_LOCK = (
    ('torch==2.11.0+cu128', ('90ef0c2454e5296a9fb021ddd42252e4ce1abe2c0a4988a173ef90a6cded0bf5', '7c78215c3af4f62e63f2b2e360f1722fc719b0853c7ac22666483d9810613a4c', '6f367e62fd81b75cdf23ca4b75ced834d2db2cf98d1588ac935bde345de9de23',)),
    ('numpy==2.2.6', ('e8213002e427c69c45a52bbd94163084025f533a55a59d6f9c5b820774ef3303', 'c1f9540be57940698ed329904db803cf7a402f3fc200bfe599334c9bd84a40b2', 'b0544343a702fa80c95ad5d3d608ea3599dd54d4632df855e4c8d24eb6ecfa1c',)),
    ('filelock==4.5.1', ('45cc800b5371a30a688357e39462584ea36dfacc1409aa6e9fc384de395922aa',)),
    ('fsspec==2026.9.0', ('8dd6e646e99ea382bd85f97a45e6b526a442d79423a7dc673f1e2756d05fcb5f',)),
    ('jinja2==3.1.6', ('85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67',)),
    ('markupsafe==3.0.4', ('fdb4ca07ab75ffadab4a8b135ad59cdbb3156b99310f3d565370da74a15d6bd3', '11935df9bf455ed0c04eb87bcd720f02b1fe5e02128a9430f23aed6f93336fc7', '1f1f9477e174582b0a1b583d60b66e1f2cf5d3fe12cee985e4aedf44766600e5',)),
    ('mpmath==1.3.0', ('a0b2b9fe80bbcd81a6647ff13108738cfb482d481d826cc0e02f5b35e5c88d2c',)),
    ('networkx==3.6.1', ('d47fbf302e7d9cbbb9e2555a0d267983d2aa476bac30e90dfbe5669bd57f3762',)),
    ('sympy==1.14.0', ('e091cc3e99d2141a0ba2847328f5479b05d94a6635cb96148ccb3f34671bd8f5',)),
    ('setuptools==79.0.1', ('e147c0549f27767ba362f9da434eab9c5dc0045d5304feb602a0af001089fc51',)),  # torch needs it, and a 3.12+ venv comes without
    ('typing-extensions==4.16.0', ('481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8',)),
)
_VSRIFE = 'https://raw.githubusercontent.com/HolyWu/vs-rife/3488617283db7c428a83ba4a19382285da698b6a/'
RIFE_FILES = (  # path under rife\, url, sha256
    ('flownet_v4.25.pkl', 'https://github.com/HolyWu/vs-rife/releases/download/model/flownet_v4.25.pkl',
     '6615790efd627772917205db291f51cd392528a157ecbb2ecaeec3bff8eb6de2'),
    (r'rife425\IFNet_HDv3_v4_25.py', _VSRIFE + 'vsrife/IFNet_HDv3_v4_25.py',
     'faf8e6ef4579b1049011a8e4139fb4e790ec220bd6ecab75f5acb8d01d1456b2'),
    (r'rife425\warplayer.py', _VSRIFE + 'vsrife/warplayer.py',
     'f17b5aea73676c059b4c155852217c954d5b4eb19cc08eff40b43edd6055ab73'),
    ('LICENSE-vs-rife', _VSRIFE + 'LICENSE', 'aea942caf766b16e6ef0b26e033fa92c0dea3124f6f7ad4a18ca1fb43e010d40'),
)
_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
# what the env must import for rife60.py, as one json line
_PROBE = ('import json, numpy, torch; print(json.dumps({"torch": torch.__version__, "numpy": numpy.__version__, '
          '"cuda": torch.cuda.is_available()}))')


class InstallError(Exception):
    """a step that cannot be done, with its reason: '<step>: <reason>'."""

    def __init__(self, step: str, reason: str) -> None:
        super().__init__(f'{step}: {reason}')
        self.step = step


def root_folder(root: str = DEFAULT_ROOT) -> str:
    return os.path.expandvars(root)


def paths(root: str) -> dict:
    """the installed files under root."""
    return {'ffmpeg': os.path.join(root, PAR_PATHS['Ffmpeg']), 'ffprobe': os.path.join(root, PAR_PATHS['Ffprobe']),
            'env': os.path.join(root, 'env'), 'python': os.path.join(root, PAR_PATHS['Rifepython']),
            'model': os.path.join(root, PAR_PATHS['Rifemodel']), 'scripts': os.path.join(root, 'scripts'),
            'tile': os.path.join(root, TILE), 'downloads': os.path.join(root, 'downloads')}


def _run(args: list, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace',
                          timeout=timeout, creationflags=_NO_WINDOW)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def write_bytes(path: str, data: bytes) -> bool:
    """write data at path unless it is already there; True when it wrote."""
    try:
        with open(path, 'rb') as f:
            if f.read() == data:
                return False
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.partial', 'wb') as f:
        f.write(data)
    os.replace(path + '.partial', path)
    return True


def write_scripts(folder: str, texts: dict) -> str:
    """the dat-carried scripts as <name>.py in folder, rewritten when a dat changed; the rife60.py path."""
    for name, text in texts.items():
        write_bytes(os.path.join(folder, name + '.py'), text.encode('utf-8'))
    return os.path.join(folder, 'rife60.py')


def write_tile(root: str, b64: str) -> str:
    """the dither's blue-noise tile, decoded from its dat's base64; its path."""
    path = os.path.join(root, TILE)
    write_bytes(path, base64.b64decode(b64))
    return path


# ---- the gpu and the ffmpeg build it takes

def gpu() -> tuple[str, str]:
    """(name, driver version) of the first nvidia gpu, from nvidia-smi; raises InstallError when there is none."""
    if sys.platform != 'win32':
        raise InstallError('system', f'Windows only, this is {sys.platform}')
    try:
        p = _run(['nvidia-smi', '--query-gpu=name,driver_version', '--format=csv,noheader'], timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError('system', f'no NVIDIA GPU found: nvidia-smi did not run ({type(e).__name__})') from e
    line = (p.stdout.strip().splitlines() or [''])[0]
    if p.returncode or ',' not in line:
        raise InstallError('system', f'no NVIDIA GPU found: nvidia-smi says {(p.stderr or line).strip()[:200]!r}')
    name, driver = (x.strip() for x in line.rsplit(',', 1))
    return name, driver


def driver_major(driver: str) -> int:
    try:
        return int(driver.split('.')[0])
    except ValueError:
        return 0


def pick_ffmpeg(driver: str) -> tuple:
    """the newest pinned build whose nvenc this driver runs; raises InstallError below MIN_DRIVER."""
    major = driver_major(driver)
    for build in FFMPEG_BUILDS:
        if major >= build[1]:
            return build
    raise InstallError('system', f'NVIDIA driver {driver} is older than {MIN_DRIVER}: update the driver first')


def tool_version(exe: str) -> str:
    """'9.0.1' from 'ffmpeg version 9.0.1-full_build-www.gyan.dev', '' when exe is missing or does not run."""
    if not os.path.isfile(exe):
        return ''
    try:
        p = _run([exe, '-hide_banner', '-version'], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ''
    words = (p.stdout.splitlines() or [''])[0].split()
    return words[2].split('-')[0] if len(words) > 2 and words[1] == 'version' else ''


# ---- downloads

def download(url: str, dest: str, sha256: str, report: Callable[[str], None], state: dict, label: str) -> None:
    """dest from url, checked against sha256: into dest.partial (resumed when one is there), hashed, renamed. a good
    dest already there is kept."""
    if os.path.isfile(dest) and sha256_file(dest) == sha256:
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + '.partial'
    have = os.path.getsize(part) if os.path.isfile(part) else 0
    headers = {'User-Agent': 'converter-install', **({'Range': f'bytes={have}-'} if have else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
            if have and getattr(r, 'status', None) != 206:
                have = 0  # the server sent the whole file
            total = have + int(r.headers.get('Content-Length') or 0)
            done, shown = have, 0.0
            with open(part, 'ab' if have else 'wb') as f:
                for chunk in iter(lambda: r.read(1 << 20), b''):
                    if state.get('stop'):
                        raise RuntimeError('stopped')
                    f.write(chunk)
                    done += len(chunk)
                    if time.time() - shown > 0.5:
                        shown = time.time()
                        report(f'{label}: {done / 2 ** 20:.0f} of {total / 2 ** 20:.0f} MB')
    except urllib.error.HTTPError as e:
        if e.code != 416:  # 416: the partial file is already whole
            raise RuntimeError(f'download of {url} failed: HTTP {e.code} {e.reason}') from e
    except urllib.error.URLError as e:
        raise RuntimeError(f'download of {url} failed: {e.reason}') from e
    got = sha256_file(part)
    if got != sha256:
        os.remove(part)
        raise RuntimeError(f'{os.path.basename(dest)} does not match its pin (sha256 {got[:16]}..., expected '
                           f'{sha256[:16]}...): removed, Install again')
    os.replace(part, dest)


def extract_ffmpeg(zip_path: str, folder: str) -> None:
    """ffmpeg.exe, ffprobe.exe and the licence files from a gyan.dev zip into folder, then the zip removed."""
    with zipfile.ZipFile(zip_path) as z:
        for want in FFMPEG_FILES:
            member = next((n for n in z.namelist() if n.split('/', 1)[-1] == want), None)
            if member is None:
                raise RuntimeError(f'{os.path.basename(zip_path)} has no {want}')
            dest = os.path.join(folder, os.path.basename(want))
            os.makedirs(folder, exist_ok=True)
            with z.open(member) as src, open(dest + '.partial', 'wb') as f:
                for chunk in iter(lambda: src.read(1 << 20), b''):
                    f.write(chunk)
            os.replace(dest + '.partial', dest)
    os.remove(zip_path)


# ---- the steps: each a check, which changes nothing, and the work that makes the check pass

def _check_ffmpeg(job: dict) -> tuple[bool, str]:
    p = paths(job['root'])
    want = job['ffmpeg'][0]
    have = tool_version(p['ffmpeg'])
    if have != want or tool_version(p['ffprobe']) != want:
        return False, f"ffmpeg {want} for driver {job['driver']}" + (f' (found {have})' if have else '')
    d = _run([p['ffmpeg'], '-hide_banner', '-decoders'], timeout=30)
    if ' notchlc ' not in d.stdout:
        return False, f'ffmpeg {want} has no NotchLC decoder'
    return True, f'ffmpeg {want}'


def _do_ffmpeg(job: dict) -> None:
    p = paths(job['root'])
    version, _, url, sha = job['ffmpeg']
    zip_path = os.path.join(p['downloads'], url.rsplit('/', 1)[1])
    download(url, zip_path, sha, job['report'], job['state'], f'ffmpeg {version}')
    job['report'](f'ffmpeg {version}: extracting')
    extract_ffmpeg(zip_path, os.path.dirname(p['ffmpeg']))


def _env_probe(python: str) -> dict:
    """the env's torch, numpy and cuda, or {'error': why}."""
    if not os.path.isfile(python):
        return {'error': 'not made yet'}
    try:
        r = _run([python, '-I', '-c', _PROBE], timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        return {'error': f'its python did not run ({type(e).__name__}: {e})'}
    if r.returncode:
        return {'error': (r.stderr.strip().splitlines() or [f'exit code {r.returncode}'])[-1]}
    return json.loads(r.stdout.strip().splitlines()[-1])


def _check_env(job: dict) -> tuple[bool, str]:
    got = _env_probe(paths(job['root'])['python'])
    if 'error' in got:
        return False, f"torch environment: {got['error']}"
    wrong = [f'{k} {got[k]} (needs {v})' for k, v in TORCH_PINS.items() if got[k] != v]
    if wrong:
        return False, 'torch environment has ' + ', '.join(wrong)
    if not got['cuda']:
        return False, f"torch {got['torch']} sees no CUDA device"
    return True, f"torch {got['torch']} with CUDA"


def _do_env(job: dict) -> None:
    p = paths(job['root'])
    report, state = job['report'], job['state']
    try:
        broken = _run([p['python'], '-I', '-c', 'pass'], timeout=60).returncode if os.path.isfile(p['python']) else 1
    except (OSError, subprocess.SubprocessError):
        broken = 1
    if broken:
        if os.path.exists(p['env']):
            # a python that no longer runs (its base python moved, say): set aside, never removed
            aside = f"{p['env']}.old-{time.strftime('%Y%m%d-%H%M%S')}"
            os.replace(p['env'], aside)
            report(f'torch environment: the old one does not run, moved to {aside}')
        if not os.path.isfile(job['python']):
            raise RuntimeError(f"no python to make the environment with: {job['python']}")
        report('torch environment: making it')
        r = _run([job['python'], '-I', '-m', 'venv', p['env']], timeout=600)
        if r.returncode:
            raise RuntimeError(f"venv failed: {(r.stderr.strip().splitlines() or ['?'])[-1]}")
    lock = os.path.join(p['env'], 'requirements.lock')
    with open(lock, 'w', encoding='utf-8') as f:
        f.writelines(f"{req} {' '.join('--hash=sha256:' + x for x in hashes)}\n" for req, hashes in TORCH_LOCK)
    args = [p['python'], '-I', '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', '--no-cache-dir',
            '--progress-bar', 'off', '--index-url', TORCH_INDEX, '--extra-index-url', 'https://pypi.org/simple',
            '--require-hashes', '--only-binary', ':all:', '--no-deps', '-r', lock]
    proc = state['proc'] = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, encoding='utf-8', errors='replace',
                                            creationflags=_NO_WINDOW)
    tail = []
    try:
        for line in proc.stdout:
            line = line.strip()
            if line:
                tail = (tail + [line])[-5:]
                report(f'torch environment: {line[:160]}')
        proc.wait()
    finally:
        state['proc'] = None
    if state.get('stop'):
        raise RuntimeError('stopped')
    if proc.returncode:
        raise RuntimeError(f"pip failed: {tail[-1] if tail else proc.returncode}")


def _check_rife(job: dict) -> tuple[bool, str]:
    model = paths(job['root'])['model']
    bad = [rel for rel, _, sha in RIFE_FILES
           if not os.path.isfile(os.path.join(model, rel)) or sha256_file(os.path.join(model, rel)) != sha]
    if not os.path.isfile(os.path.join(model, 'rife425', '__init__.py')):
        bad.append(r'rife425\__init__.py')
    return (False, 'RIFE 4.25 needs ' + ', '.join(bad)) if bad else (True, 'RIFE 4.25')


def _do_rife(job: dict) -> None:
    model = paths(job['root'])['model']
    for rel, url, sha in RIFE_FILES:
        download(url, os.path.join(model, rel), sha, job['report'], job['state'], f'RIFE 4.25 {os.path.basename(rel)}')
    write_bytes(os.path.join(model, 'rife425', '__init__.py'), b'')


def _check_scripts(job: dict) -> tuple[bool, str]:
    p = paths(job['root'])
    want = {os.path.join(p['scripts'], n + '.py'): t.encode('utf-8') for n, t in job['texts'].items()}
    want[p['tile']] = base64.b64decode(job['tile'])
    stale = []
    for path, data in want.items():
        try:
            with open(path, 'rb') as f:
                same = f.read() == data
        except FileNotFoundError:
            same = False
        if not same:
            stale.append(os.path.basename(path))
    return (False, 'scripts need ' + ', '.join(stale)) if stale else (True, 'scripts and tile')


def _do_scripts(job: dict) -> None:
    p = paths(job['root'])
    write_scripts(p['scripts'], job['texts'])
    write_tile(job['root'], job['tile'])


def self_check(job: dict) -> tuple[bool, str]:
    """ffmpeg encodes a frame with nvenc as rife60.py does and decodes it back on the gpu, and the environment imports
    rife60.py and the model with cuda."""
    p = paths(job['root'])
    test = os.path.join(job['root'], 'selfcheck.mp4')
    try:
        r = _run([p['ffmpeg'], '-hide_banner', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=256x144:r=30',
                  '-frames:v', '1', '-pix_fmt', 'p010le', '-c:v', 'hevc_nvenc', '-tune', 'lossless', test], timeout=60)
        if r.returncode:
            return False, f"ffmpeg cannot encode with NVENC: {(r.stderr.strip().splitlines() or ['?'])[-1]}"
        r = _run([p['ffmpeg'], '-hide_banner', '-v', 'error', '-hwaccel', 'cuda', '-i', test, '-f', 'null', '-'],
                 timeout=60)
        if r.returncode or r.stderr.strip():
            return False, f"ffmpeg cannot decode HEVC on the GPU: {(r.stderr.strip().splitlines() or ['?'])[-1]}"
    except (OSError, subprocess.SubprocessError) as e:
        return False, f'ffmpeg did not run: {type(e).__name__}: {e}'
    finally:
        if os.path.isfile(test):
            os.remove(test)
    code = (f"import sys; sys.path[:0] = [{p['scripts']!r}, {p['model']!r}]; import rife60, torch; "
            'from rife425.IFNet_HDv3_v4_25 import IFNet; assert torch.cuda.is_available(), "no CUDA device"; '
            'print(torch.cuda.get_device_name(0))')
    try:
        r = _run([p['python'], '-I', '-c', code], timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f'the torch environment did not run: {type(e).__name__}: {e}'
    if r.returncode:
        return False, f"rife60.py does not import: {(r.stderr.strip().splitlines() or ['?'])[-1]}"
    return True, f'NVENC/NVDEC round trip and RIFE on {r.stdout.strip()}'


STEPS = (('ffmpeg', _check_ffmpeg, _do_ffmpeg), ('torch', _check_env, _do_env), ('rife', _check_rife, _do_rife),
         ('scripts', _check_scripts, _do_scripts))


def run(root: str, python: str, texts: dict, tile: str, state: dict, check_only: bool = False,
        steps: tuple = STEPS) -> list[dict]:
    """check, or install, every step into root; python makes the torch environment, texts are the SCRIPTS dats' text
    and tile the blue-noise tile's base64. progress goes to state['text']; state['stop'] ends a download or pip, and
    state['proc'] holds pip while it runs. returns one {'step', 'ok', 'detail'} per step, the self-check last; an
    install that cannot finish a step raises InstallError naming it."""
    def report(text: str) -> None:
        state['text'] = text

    job = {'root': root, 'python': python, 'texts': texts, 'tile': tile, 'state': state, 'report': report}
    try:
        job['gpu'], job['driver'] = gpu()
        job['ffmpeg'] = pick_ffmpeg(job['driver'])
    except InstallError as e:
        if check_only:
            return [{'step': e.step, 'ok': False, 'detail': str(e).split(': ', 1)[1]}]
        raise
    results = [{'step': 'system', 'ok': True, 'detail': f"{job['gpu']}, driver {job['driver']}"}]
    for name, check, do in steps:
        if state.get('stop'):
            raise InstallError(name, 'stopped')
        report(f'{name}: checking')
        ok, detail = check(job)
        if not ok and not check_only:
            try:
                do(job)
            except InstallError:
                raise
            except Exception as e:
                raise InstallError(name, str(e) if isinstance(e, RuntimeError) else f'{type(e).__name__}: {e}') from e
            ok, detail = check(job)
            if not ok:
                raise InstallError(name, detail)
        results.append({'step': name, 'ok': ok, 'detail': detail})
    if all(r['ok'] for r in results):
        report('self-check')
        ok, detail = self_check(job)
        if not ok and not check_only:
            raise InstallError('self-check', detail)
        results.append({'step': 'self-check', 'ok': ok, 'detail': detail})
    return results
