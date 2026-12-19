"""Runtime thread-safety guards from the 2026-08-17 Derivative advisory.

Four guards, all TD-import-free by construction and therefore testable on
the same windows+macos matrix as the other pure suites:

- ConvoyExt._submitSiblingApi refuses off-main callers. The sibling API
  funnel arms td.run() polls, and worker-side run() silently corrupts TD
  state (it does not raise), so the documented main-thread contract is
  enforced at the funnel: a wrong-thread call gets an error dict instead
  of a latent corruption.
- EnvoyExt's worker-log buffer (_queueWorkerLog / _WORKER_LOG_LINES):
  worker threads buffer diagnostics instead of print()ing into TD's
  Textport-backed stdout; the buffer is bounded and drained main-thread.
- EnvoyExt's liveness watchdog never connects on the thread that ticks it.
  The tick runs on TD's main thread every 4s and its socket probe stalled
  a frame there (reported 2026-12-18), so a worker probes and a later tick
  reads the verdict.
- envoy_setup.cleanup_temp_files never lists the whole temp folder on
  Windows. It runs on TD's main thread at every Envoy start, and listing
  a temp folder of 87k entries froze one frame for ~2s (measured
  2026-12-18).

The guard does `import td` explicitly (the bare name is not reliably
bound in an extension namespace); under pytest that import fails, and the
failure IS the passthrough case (no td module = not inside TD = nothing
to corrupt). The refusal branch is exercised by planting a fake `td`
module in sys.modules, which is exactly what the guard's import resolves
inside TD.
"""

from __future__ import annotations

import importlib.util
import os
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

_EMBODY = Path(__file__).resolve().parents[1] / "Embody"


def _load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, _EMBODY / relpath)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


_CONVOY = _load("thread_guard_convoy", "convoy/ConvoyExt.py")
_ENVOY = _load("thread_guard_envoy", "EnvoyExt.py")
_SETUP = _load("thread_guard_envoy_setup", "envoy_setup.py")
_TDXN = _load("thread_guard_tdxn", "TDXNExt.py")

_SENTINEL = object()


class _Stub:
    """The minimum of ConvoyExt the guard path can touch."""

    _apiError = staticmethod(_CONVOY.ConvoyExt._apiError)

    def _apiNewRequest(self, kind, callback):
        return None, _SENTINEL


def _submit():
    return _CONVOY.ConvoyExt._submitSiblingApi(_Stub(), 'ping', {})


def _plant_td(is_main):
    sys.modules['td'] = SimpleNamespace(isMainThread=lambda: is_main)


def _clear_td():
    sys.modules.pop('td', None)


# --- ConvoyExt._submitSiblingApi main-thread gate ------------------------

def test_off_main_caller_is_refused_with_a_handle_shaped_result():
    """The refusal mirrors the request_capacity handle (state 'failed',
    error under 'result', request_id present-but-None) so every documented
    consumer access pattern survives without a KeyError."""
    _plant_td(is_main=False)
    try:
        result = _submit()
    finally:
        _clear_td()
    assert isinstance(result, dict)
    assert result['state'] == 'failed'
    assert result['request_id'] is None
    assert result['kind'] == 'ping'
    assert result['result']['ok'] is False
    assert result['result']['reason'] == 'wrong_thread'


def test_main_thread_caller_passes_the_guard():
    _plant_td(is_main=True)
    try:
        result = _submit()
    finally:
        _clear_td()
    assert result is _SENTINEL


def test_missing_td_module_assumes_main_thread():
    """Import failure = not inside TouchDesigner = nothing to corrupt."""
    _clear_td()
    assert _submit() is _SENTINEL


def test_broken_td_module_fails_open():
    """A td that imports but misbehaves must never break the API surface;
    the guard fails open rather than raising out of _submitSiblingApi."""
    sys.modules['td'] = SimpleNamespace()  # no isMainThread attribute
    try:
        assert _submit() is _SENTINEL
    finally:
        _clear_td()


# --- EnvoyExt worker-log buffer ------------------------------------------

def test_queue_worker_log_appends_level_and_message():
    _ENVOY._WORKER_LOG_LINES.clear()
    _ENVOY._queueWorkerLog('socket refused')
    _ENVOY._queueWorkerLog('shutting down', level='INFO')
    assert list(_ENVOY._WORKER_LOG_LINES) == [
        ('WARNING', 'socket refused'),
        ('INFO', 'shutting down'),
    ]
    _ENVOY._WORKER_LOG_LINES.clear()


def test_queue_worker_log_coerces_non_string_messages():
    _ENVOY._WORKER_LOG_LINES.clear()
    _ENVOY._queueWorkerLog(ValueError('boom'))
    level, message = _ENVOY._WORKER_LOG_LINES.popleft()
    assert level == 'WARNING'
    assert message == 'boom'
    _ENVOY._WORKER_LOG_LINES.clear()


def test_worker_log_buffer_is_bounded():
    _ENVOY._WORKER_LOG_LINES.clear()
    for i in range(500):
        _ENVOY._queueWorkerLog(f'line {i}')
    assert len(_ENVOY._WORKER_LOG_LINES) == _ENVOY._WORKER_LOG_LINES.maxlen
    # Oldest lines fall off the front; the newest survive.
    assert _ENVOY._WORKER_LOG_LINES[-1] == ('WARNING', 'line 499')
    _ENVOY._WORKER_LOG_LINES.clear()


# --- EnvoyExt watchdog socket probe ----------------------------------------

def _port(listening):
    """(listener, port) on loopback; the listener is closed when not wanted."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    if not listening:
        listener.close()
    return listener, port


def _record_connects(monkeypatch):
    """Thread ident of every socket.connect from here on."""
    connects = []

    class Recording(socket.socket):
        def connect(self, address):
            connects.append(threading.get_ident())
            return super().connect(address)

    monkeypatch.setattr(socket, 'socket', Recording)
    return connects


def _watchdog(port, monkeypatch):
    """EnvoyExt's watchdog on a fake self: enabled, settled on a 'Running'
    status, armed with generation 0. tick() is one _watchdogTick."""
    envoy = _ENVOY.EnvoyExt
    fake = SimpleNamespace(
        _server_gen=1, _runtime_port=port, _probe=None,
        _deadTicks=0, _startingTicks=0, revives=[], _PROBE_DELAY_S=0,
        _checkConvoyLoop=lambda: None,
        _healStrandedTestStatus=lambda: None,
        _performModeActive=lambda: False,
        _log=lambda message, level='INFO': None)
    fake._reviveDeadServer = fake.revives.append
    fake._probeAlive = lambda port=None: envoy._probeAlive(fake, port)
    fake._probeVerdict = lambda: envoy._probeVerdict(fake)
    fake.tick = lambda: envoy._watchdogTick(fake)
    fake.ownerComp = SimpleNamespace(
        path='/embody/Embody',
        ext=SimpleNamespace(Envoy=fake),
        par=SimpleNamespace(
            Envoyenable=SimpleNamespace(eval=lambda: True),
            Envoystatus=SimpleNamespace(
                eval=lambda: f'Running on port {port}')),
        fetch=lambda key, default=None: (
            True if key == 'envoy_running' else default))
    monkeypatch.setattr(_ENVOY, 'run', lambda *a, **k: None, raising=False)
    return fake


def _land(fake):
    """Wait for the probe the last tick started to publish its verdict."""
    deadline = time.monotonic() + 10
    while fake._probe['alive'] is None:
        assert time.monotonic() < deadline, 'the probe never published'
        threading.Event().wait(0.01)


def test_watchdog_tick_never_connects_on_its_own_thread(monkeypatch):
    listener, port = _port(listening=True)
    connects = _record_connects(monkeypatch)
    fake = _watchdog(port, monkeypatch)
    try:
        fake.tick()
        assert threading.get_ident() not in connects
        _land(fake)
        fake.tick()
        _land(fake)
    finally:
        listener.close()
    assert len(connects) == 2
    assert threading.get_ident() not in connects
    assert fake._deadTicks == 0 and fake.revives == []


def test_watchdog_probe_waits_out_the_tick_before_it_connects(monkeypatch):
    """The verdict a tick reads must be fresh, not a tick old: the worker
    sleeps until just before the next tick, then probes."""
    listener, port = _port(listening=True)
    fake = _watchdog(port, monkeypatch)
    fake._PROBE_DELAY_S = _ENVOY.EnvoyExt._PROBE_DELAY_S
    order = []
    probe = fake._probeAlive
    fake._probeAlive = lambda port=None: (
        order.append('probe'), probe(port))[1]
    # an earlier test's worker may still be on its zero-length sleep
    monkeypatch.setattr(_ENVOY.time, 'sleep',
                        lambda seconds: seconds and order.append(seconds))
    try:
        fake.tick()
        _land(fake)
    finally:
        listener.close()
    assert order == [_ENVOY.EnvoyExt._PROBE_DELAY_S, 'probe']
    # one tick is 4s and a probe gives up after 0.25s
    assert 3.0 <= _ENVOY.EnvoyExt._PROBE_DELAY_S <= 3.7


def test_watchdog_revives_on_the_second_dead_verdict(monkeypatch):
    _listener, port = _port(listening=False)
    fake = _watchdog(port, monkeypatch)
    fake.tick()
    assert fake._deadTicks == 0, 'no verdict yet is not a dead tick'
    _land(fake)
    fake.tick()
    assert fake._deadTicks == 1 and fake.revives == []
    _land(fake)
    fake.tick()
    assert fake.revives == [True]
    assert fake._deadTicks == 0


def test_ticks_faster_than_the_probe_still_revive(monkeypatch):
    """An update in place left the old COMP's watchdog loop ticking, so a
    tick could land while a probe was in flight. It must wait for that
    probe: replacing it starved the verdict and a dead server was never
    revived (4 loops after the release smoke's upgrade leg, 2026-12-19)."""
    _listener, port = _port(listening=False)
    fake = _watchdog(port, monkeypatch)
    fake._PROBE_DELAY_S = 0.3
    deadline = time.monotonic() + 10
    while not fake.revives and time.monotonic() < deadline:
        fake.tick()
        threading.Event().wait(0.05)
    assert fake.revives == [True]


# (module, class, arming method, tick method, storage key) of each run()
# loop an extension arms from __init__ under a generation stored on the COMP.
_LOOPS = (
    (_ENVOY, 'EnvoyExt', '_armWatchdog', '_watchdogTick', '_watchdog_gen'),
    (_TDXN, 'TDXNExt', '_armClipboardWatch', '_clipboardWatchTick',
     '_clip_watch_gen'),
)


def _arm(loop, clock, monkeypatch, storage=None):
    """Arm one loop on a COMP at clock reading `clock`. Returns the fake
    extension, the COMP's storage and the run() strings it scheduled."""
    module, cls, arm, _tick, _key = loop
    storage = {} if storage is None else storage
    runs = []
    fake = SimpleNamespace(ownerComp=SimpleNamespace(
        path='/embody/Embody', store=storage.__setitem__,
        fetch=lambda key, default=None: storage.get(key, default)))
    monkeypatch.setattr(module, 'run',
                        lambda *a, **k: runs.append(a[0]), raising=False)
    monkeypatch.setattr(time, 'time_ns', lambda: clock)
    getattr(getattr(module, cls), arm)(fake)
    return fake, storage, runs


def test_a_replaced_comps_loop_is_stale_on_the_new_comp(monkeypatch):
    """An update in place swaps the COMP, and the old one's pending tick
    fires on the new one. Both counted their generation from 1, so that
    tick passed the guard and ran beside the new loop: 4 watchdog and 4
    clipboard loops after the release smoke's upgrade leg (2026-12-19)."""
    for loop in _LOOPS:
        module, cls, _arm_name, tick, key = loop
        _old, replaced, _ = _arm(loop, 1_000, monkeypatch)
        new, current, runs = _arm(loop, 2_000, monkeypatch)
        assert runs[-1].endswith('(%d)' % current[key]), key
        assert current[key] != replaced[key], key
        del runs[:]
        getattr(getattr(module, cls), tick)(new, replaced[key])
        assert runs == [], key


def test_a_reinit_inside_one_clock_reading_still_moves_the_generation(
        monkeypatch):
    """A save reinitialises the extension several times within one reading
    of the clock (~15ms steps on Windows); two of them sharing a
    generation would be two live loops."""
    for loop in _LOOPS:
        key = loop[-1]
        _fake, storage, _ = _arm(loop, 1_000, monkeypatch)
        first = storage[key]
        _arm(loop, 1_000, monkeypatch, storage)
        assert storage[key] > first, key


def test_convoys_generation_is_the_clock_too(monkeypatch):
    """Convoy's tick counted on from the number its tox stored, as the
    COMP it replaced had: 3 loops on one generation after the release
    smoke's upgrade leg (2026-12-19). A kick takes the next one the same
    way."""
    stored = {'_convoy_gen': 923}
    fake = SimpleNamespace(ownerComp=SimpleNamespace(
        fetch=lambda key, default=None: stored.get(key, default)))
    monkeypatch.setattr(time, 'time_ns', lambda: 2_000)
    assert _CONVOY.ConvoyExt._nextGen(fake) == 2_000
    stored['_convoy_gen'] = 2_000
    assert _CONVOY.ConvoyExt._nextGen(fake) == 2_001


def test_every_scan_step_is_one_a_new_instance_stops():
    """CatalogManagerExt._stopReplacedScans cancels by run() string, so a
    scan step missing from _SCAN_RUNS outlives the instance that queued
    it."""
    import re
    src = (_EMBODY / 'CatalogManagerExt.py').read_text(encoding='utf-8')
    block = re.search(r'_SCAN_RUNS = frozenset\(\((.*?)\)\)', src, re.S)
    assert block, 'CatalogManagerExt._SCAN_RUNS is gone'
    listed = set(re.findall(r"'([^']+)'", block.group(1)))
    queued = set(re.findall(r"\brun\('(args\[0\]\.[^']+)', self", src))
    assert queued and queued <= listed, sorted(queued - listed)


def test_a_verdict_on_a_replaced_server_is_dropped(monkeypatch):
    """A restart that completes between two ticks must not inherit the dead
    verdict probed against the server it replaced."""
    _listener, port = _port(listening=False)
    fake = _watchdog(port, monkeypatch)
    fake.tick()
    _land(fake)
    fake._server_gen += 1
    fake.tick()
    assert fake._deadTicks == 0


# --- envoy_setup temp-file cleanup -----------------------------------------

def _stale_temp(tmp_path, monkeypatch):
    """A temp folder holding stale and fresh files, and a fake ext that
    records its log lines."""
    day = 86400
    now = time.time()
    ages = {
        'envoy_capture_stale.png': 2 * day,
        'envoy_query_network_stale.json': 2 * day,
        'envoy_capture_fresh.png': 60,
        'envoy_bridge_stale.log': 2 * day,      # not an offload label
        'unrelated_stale.txt': 2 * day,
    }
    for name, age in ages.items():
        path = tmp_path / name
        path.write_text('x', encoding='utf-8')
        os.utime(path, (now - age, now - age))
    monkeypatch.setattr(_SETUP.tempfile, 'gettempdir', lambda: str(tmp_path))
    logged = []
    fake = SimpleNamespace(
        _log=lambda message, level='INFO': logged.append((level, message)))
    return fake, logged


def test_temp_cleanup_removes_only_stale_envoy_files(tmp_path, monkeypatch):
    fake, logged = _stale_temp(tmp_path, monkeypatch)
    _SETUP.cleanup_temp_files(fake)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        'envoy_bridge_stale.log', 'envoy_capture_fresh.png',
        'unrelated_stale.txt']
    assert logged == [('DEBUG', 'Cleaned up 2 stale Envoy temp file(s)')]


def test_temp_cleanup_never_lists_the_whole_folder_on_windows(
        tmp_path, monkeypatch):
    if sys.platform != 'win32':
        return      # the prefix query is the Windows path
    fake, _logged = _stale_temp(tmp_path, monkeypatch)

    def listed(*_args, **_kwargs):
        raise AssertionError('listed the whole temp folder')

    monkeypatch.setattr(os, 'scandir', listed)
    monkeypatch.setattr(os, 'listdir', listed)
    _SETUP.cleanup_temp_files(fake)
    assert not (tmp_path / 'envoy_capture_stale.png').exists()
    assert (tmp_path / 'envoy_capture_fresh.png').exists()


def test_temp_names_returns_only_the_prefix(tmp_path):
    for name in ('envoy_a', 'envoy_b.json', 'other_envoy_c', 'x'):
        (tmp_path / name).write_text('x', encoding='utf-8')
    assert sorted(_SETUP._temp_names(str(tmp_path), 'envoy_')) == [
        'envoy_a', 'envoy_b.json']
    assert _SETUP._temp_names(str(tmp_path / 'missing'), 'envoy_') == []
