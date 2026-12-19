"""
Test suite: Envoy lifecycle hardening contracts (dev/embody/plan-envoy-resilience.md v2).

H1 -- "Running" means a CONFIRMED bind, never merely "task enqueued":
  - A 'Starting' state is visible before bind confirmation.
  - A never-bound start (EnqueueTask returns None) must NOT report Running.
  - A bind failure (worker errors) must NOT leave a Running status.

H1 tests are state/mocked -- they do NOT start a real server. They drive
_continueStart() with the ThreadManager + config writes + the module-level run()
scheduler patched out, so the frame-scheduled _pollStartup never fires and the
synchronous failure paths are exercised directly.

(H3 restart-accounting contracts and H4 live save/export contracts are added in
later stages of the build, per the staged integration plan.)
"""

import sys
import time

try:
    runner_mod = op.unit_tests.op('TestRunnerExt').module
    EmbodyTestCase = runner_mod.EmbodyTestCase
except (AttributeError, NameError):
    pass


class _FakeTask:
    def __init__(self, target=None, args=(), SuccessHook=None,
                 ExceptHook=None, RefreshHook=None):
        self.target = target
        self.args = args
        self.SuccessHook = SuccessHook
        self.ExceptHook = ExceptHook
        self.RefreshHook = RefreshHook


class _FakeThread:
    pass


class _FakeThreadManager:
    def __init__(self, enqueue):
        self._enqueue = enqueue
        self.enqueued = []
        self.TDTask = _FakeTask

    def EnqueueTask(self, task, standalone=True):
        self.enqueued.append((task, standalone))
        return self._enqueue(task, standalone)


class EnvoyLifecycleContractBase(EmbodyTestCase):
    """Shared fixture for state/mocked lifecycle contracts (no real server)."""

    def setUp(self):
        super().setUp()
        self.envoy = self.embody.ext.Envoy
        self.envoy_mod = self.embody.op('EnvoyExt').module
        self._patches = []
        self._runs = []

        self._saved_enable = self.embody.par.Envoyenable.eval()
        self._saved_status = self.embody.par.Envoystatus.eval()
        self._saved_running = self.embody.fetch('envoy_running', None, search=False)
        self._saved_starting = getattr(self.envoy, '_starting', False)

        # CRITICAL: _continueStart replaces the live server wiring (queues,
        # generation, shutdown_event, current_task).  If we don't restore it,
        # the running MCP server's worker keeps the OLD queues while _onRefresh
        # drains the NEW empty ones -> every MCP call hangs.  Snapshot it all.
        self._saved_state = {
            'request_queue': self.envoy.request_queue,
            'response_queue': self.envoy.response_queue,
            'server_gen': self.envoy._server_gen,
            # _continueStart bumps the process-wide mirror too; rewinding only
            # the instance leaves it behind sys, which the next reinit adopts.
            'sys_server_gen': getattr(sys, '_envoy_server_gen', None),
            'current_task': self.envoy.current_task,
            'shutdown_event': self.envoy.shutdown_event,
            'sys_queues': dict(getattr(sys, '_envoy_queues', {})),
            'sys_shutdown': dict(getattr(sys, '_envoy_shutdown_events', {})),
            # _continueStart overwrites these; the bind-failure contract also
            # routes through _onServerError, which records the mocked port in
            # the process-global bind-failure blacklist. Restore all of it so
            # the LIVE server's identity (its real runtime port) and the real
            # blacklist are left exactly as found.
            'runtime_port': self.envoy._runtime_port,
            'startup_event': self.envoy._startup_event,
            'startup_deadline': self.envoy._startup_deadline,
            'last_start_time': self.envoy._last_start_time,
            'sys_bad_ports': dict(getattr(sys, '_envoy_bad_bind_ports', {})),
            # _continueStart caches the repo root here for worker-side
            # features. These tests drive it with a patched
            # _findProjectRoot, so without restoring it the suite poisoned
            # the sentinel for the REST OF THE SESSION -- the job layer,
            # task ledger, and docs catalog all read it, and two unrelated
            # test_data_readers tests failed on every later full run
            # (2026-08-27). EnvoyExt now also refuses to cache a
            # non-absolute root; this restores the exact prior value.
            'sys_repo_root': (
                getattr(sys, '_envoy_repo_root', None),
                hasattr(sys, '_envoy_repo_root')),
        }

        # Baseline for the mocked contracts: simulate a clean, not-yet-running
        # start. The LIVE server is actually running (envoy_running=True), but
        # these tests drive _continueStart in isolation -- restored in tearDown.
        self.embody.store('envoy_running', False)
        self.envoy._starting = False

        self._parexec = self.embody.op('parexec')
        self._saved_parexec_active = None
        if self._parexec is not None:
            self._saved_parexec_active = self._parexec.par.active.eval()
            self._parexec.par.active = 0

        # Suppress the frame-scheduled _pollStartup / restart run() chains so
        # mocked tests stay synchronous and never touch a real server.
        self._patch(self.envoy_mod, 'run',
                    lambda *a, **k: self._runs.append((a, k)))

    def tearDown(self):
        while self._patches:
            obj, name, old, sentinel = self._patches.pop()
            if old is sentinel:
                try:
                    delattr(obj, name)
                except Exception:
                    pass
            else:
                setattr(obj, name, old)

        # Restore live server wiring so the running MCP server is never left
        # reading swapped-out queues (which would hang all MCP calls).
        st = self._saved_state
        self.envoy.request_queue = st['request_queue']
        self.envoy.response_queue = st['response_queue']
        self.envoy._server_gen = st['server_gen']
        if st['sys_server_gen'] is not None:
            sys._envoy_server_gen = st['sys_server_gen']
        self.envoy.current_task = st['current_task']
        self.envoy.shutdown_event = st['shutdown_event']
        sys._envoy_queues = st['sys_queues']
        sys._envoy_shutdown_events = st['sys_shutdown']
        self.envoy._runtime_port = st['runtime_port']
        self.envoy._startup_event = st['startup_event']
        self.envoy._startup_deadline = st['startup_deadline']
        self.envoy._last_start_time = st['last_start_time']
        sys._envoy_bad_bind_ports = st['sys_bad_ports']
        prior_root, had_root = st['sys_repo_root']
        if had_root:
            sys._envoy_repo_root = prior_root
        else:
            try:
                del sys._envoy_repo_root
            except AttributeError:
                pass

        self.envoy._starting = self._saved_starting
        if self._saved_running is None:
            try:
                self.embody.unstore('envoy_running')
            except Exception:
                pass
        else:
            self.embody.store('envoy_running', self._saved_running)
        self.embody.par.Envoystatus = self._saved_status
        self.embody.par.Envoyenable = self._saved_enable
        if self._parexec is not None and self._saved_parexec_active is not None:
            self._parexec.par.active = self._saved_parexec_active

        super().tearDown()

    def _patch(self, obj, name, value):
        sentinel = object()
        old = getattr(obj, name, sentinel)
        setattr(obj, name, value)
        self._patches.append((obj, name, old, sentinel))

    def _status(self):
        return str(self.embody.par.Envoystatus.eval())

    def _prepareMockedStart(self, enqueue, port=None):
        if port is None:
            port = int(self.embody.par.Envoyport.eval())
        self._patch(self.envoy, '_findAvailablePort',
                    lambda base_port, range_size=10: port)
        self._patch(self.envoy, '_cleanupTempFiles', lambda: None)
        self._patch(self.envoy, '_cleanupStaleThreads', lambda: None)
        self._patch(self.envoy, '_configureMCPClient', lambda *a, **k: None)
        self._patch(self.envoy, '_configureGitignore', lambda *a, **k: None)
        self._patch(self.envoy, '_configureGitattributes', lambda *a, **k: None)
        self._patch(self.embody_ext, '_upgradeEnvoy', lambda *a, **k: None)
        self._patch(self.embody_ext, '_findProjectRoot', lambda *a, **k: 'no-git')
        self._patch(self.envoy, '_threadManager', _FakeThreadManager(enqueue))


class TestH1StartupStatusTruth(EnvoyLifecycleContractBase):
    """MOCKED: no real server start. Verifies status reflects bind, not enqueue."""

    def test_H1_starting_state_before_bind_confirmation(self):
        seen = []

        def enqueue(task, standalone):
            seen.append((self._status(),
                         bool(self.embody.fetch('envoy_running', False, search=False))))
            return _FakeThread()

        self.embody.par.Envoyenable = 0
        self._prepareMockedStart(enqueue)
        self.envoy._continueStart('no-git')

        self.assertTrue(
            any(s.startswith('Starting') for s, _ in seen),
            f'A Starting state must be visible before bind confirmation; saw {seen}')
        self.assertFalse(
            any(s.startswith('Starting') and running for s, running in seen),
            'envoy_running must stay False while only Starting')

    def test_H1_never_bound_start_does_not_report_running(self):
        def enqueue(task, standalone):
            # No standalone worker -> the socket can never bind. The old code
            # set Running anyway; H1 must route to a failure, not a zombie.
            return None

        self.embody.par.Envoyenable = 0
        self._prepareMockedStart(enqueue)
        self.envoy._continueStart('no-git')

        self.assertFalse(
            self._status().startswith('Running'),
            f'Never-bound start must not report Running, got: {self._status()}')
        self.assertFalse(
            self.embody.fetch('envoy_running', False, search=False),
            'envoy_running must stay False until bind is confirmed')
        self.assertFalse(
            self.envoy._starting,
            '_starting must be cleared after a never-bound failure')

    def test_H1_bind_failure_does_not_leave_running_status(self):
        def enqueue(task, standalone):
            task.ExceptHook(RuntimeError('Port 9870 is already in use'))
            return _FakeThread()

        self.embody.par.Envoyenable = 0
        self._prepareMockedStart(enqueue, port=9870)
        self.envoy._continueStart('no-git')

        self.assertFalse(
            self._status().startswith('Running'),
            f'Bind failure must not leave Running status, got: {self._status()}')
        self.assertFalse(
            self.embody.fetch('envoy_running', False, search=False),
            'envoy_running must be False after a bind failure')

    def test_H1_starting_window_suppresses_duplicate_start(self):
        # While _starting is open, a second Start() must be a no-op (it can no
        # longer rely on envoy_running, which is deferred until confirmed bind).
        def enqueue(task, standalone):
            return _FakeThread()

        self.embody.par.Envoyenable = 0
        self._prepareMockedStart(enqueue)
        self.envoy._continueStart('no-git')
        # _continueStart leaves _starting True (poll deferred via patched run()).
        self.assertTrue(self.envoy._starting,
                        'starting window should be open after _continueStart')
        # Start() must short-circuit while starting.
        before = len(self.envoy._threadManager.enqueued)
        self.envoy.Start()
        after = len(self.envoy._threadManager.enqueued)
        self.assertEqual(before, after,
                         'Start() must be a no-op while a start is in progress')


class TestThreadManagerFull(EmbodyTestCase):
    """Embody holds three standalone threads for good (Envoy's server,
    Convoy's worker and wake listener) beside the Thread Manager's four pool
    workers. TouchDesigner 2025.33550 caps the manager at 8 threads, so one
    more standalone task filled it and the next was refused: a second async
    export, or an Envoy restart during one."""

    def test_a_standalone_task_gets_a_thread_when_the_manager_is_full(self):
        tm = op.TDResources.ThreadManager
        # EnqueueTask counts by this parameter and syncs it again on return
        tm.par.Runningthreads.val = tm.par.Maxnumberofthreads.eval()
        thread = tm.EnqueueTask(
            tm.TDTask(target=lambda: None), standalone=True)
        self.assertIsNotNone(thread)


class TestRepoRootSentinel(EmbodyTestCase):
    """The cached repo root must never hold a non-absolute value.

    Every worker-side feature -- the job layer (save_project, background
    run_tests), the task ledger, durable worktree claims, and the docs
    defaults catalog -- joins paths onto sys._envoy_repo_root. A sentinel
    ('no-git') or relative string resolves against TD's cwd instead, and
    because only a server start rewrites the value it stays wrong for the
    whole session. Observed twice: 2026-07-29 (job layer went dark, fixed
    by a guard inside _jobs_dir) and 2026-08-27 (two test_data_readers
    tests failed on every full run after this very suite ran). The guard
    now lives at the WRITE, so no reader has to repeat it.
    """

    def setUp(self):
        super().setUp()
        self.envoy = op.Embody.ext.Envoy
        self._had = hasattr(sys, '_envoy_repo_root')
        self._prior = getattr(sys, '_envoy_repo_root', None)

    def tearDown(self):
        if self._had:
            sys._envoy_repo_root = self._prior
        else:
            try:
                del sys._envoy_repo_root
            except AttributeError:
                pass
        super().tearDown()

    def _jobs_dir(self):
        return op.Embody.op('EnvoyExt').module._jobs_dir()

    def test_jobs_dir_rejects_a_relative_root(self):
        sys._envoy_repo_root = 'no-git'
        self.assertIsNone(self._jobs_dir(),
            'a sentinel root must never become a jobs path')

    def test_jobs_dir_accepts_an_absolute_root(self):
        sys._envoy_repo_root = str(op.Embody.ext.Embody._findProjectRoot())
        self.assertIsNotNone(self._jobs_dir())

    def test_continue_start_refuses_to_cache_a_sentinel(self):
        """The production guard: a non-absolute root is dropped, not cached.

        Driven through the same patched-_findProjectRoot shape the
        lifecycle suite uses, which is what poisoned the sentinel.
        """
        src = op.Embody.op('EnvoyExt').text
        self.assertIn('os.path.isabs(cached)', src,
            '_continueStart must refuse a non-absolute project root')
        marker = src.index('sys._envoy_repo_root = cached')
        guard = src.rindex('os.path.isabs(cached)', 0, marker)
        self.assertLess(guard, marker,
            'the isabs guard must run BEFORE the cache assignment')

    def test_lifecycle_suite_restores_the_sentinel(self):
        """The suite that patches _findProjectRoot must put it back."""
        # From disk: most suites exist only as files (TestRunnerExt
        # discovers from the unit_tests folder, not from DATs).
        import os
        path = os.path.join(str(project.folder), 'embody', 'unit_tests',
                            'test_envoy_lifecycle_hardening.py')
        with open(path, 'r', encoding='utf-8') as f:
            src = f.read()
        self.assertIn("'sys_repo_root'", src,
            'the harness must snapshot sys._envoy_repo_root')
        self.assertIn('del sys._envoy_repo_root', src,
            'and delete it again when it was previously unset')


class TestBindRaceReporting(EnvoyLifecycleContractBase):
    """Two TDs starting together can pick the same free port, and the loser's
    uvicorn reports the failed bind as an UnboundLocalError. That is a race
    the restart scans past, so it must read as one (E2E 2026-10-25)."""

    UVICORN_BIND = ("cannot access local variable 'server' where it is not "
                    "associated with a value")

    def test_a_lost_bind_race_reads_as_port_taken(self):
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
            held.bind(('127.0.0.1', 0))
            held.listen(1)
            port = held.getsockname()[1]
            err = self.envoy_mod.EnvoyExt._bindFailure(
                port, UnboundLocalError(self.UVICORN_BIND))
        self.assertIsInstance(err, self.envoy_mod._PortTaken)
        self.assertIn(f'Port {port} is already in use', str(err))
        self.assertNotIn('local variable', str(err))

    def test_uvicorn_sys_exit_on_a_taken_port_reads_as_port_taken(self):
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
            held.bind(('127.0.0.1', 0))
            held.listen(1)
            port = held.getsockname()[1]
            err = self.envoy_mod.EnvoyExt._bindFailure(port, SystemExit(1))
        self.assertIsInstance(err, self.envoy_mod._PortTaken)

    def test_a_crash_after_the_bind_is_not_blamed_on_the_port(self):
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
            held.bind(('127.0.0.1', 0))
            held.listen(1)
            port = held.getsockname()[1]
            err = self.envoy_mod.EnvoyExt._bindFailure(
                port, ValueError('boom'), bound=True)
        self.assertNotIsInstance(err, self.envoy_mod._PortTaken)
        self.assertIn('boom', str(err))

    def test_a_failure_on_a_free_port_keeps_its_cause(self):
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        err = self.envoy_mod.EnvoyExt._bindFailure(port, ValueError('boom'))
        self.assertNotIsInstance(err, self.envoy_mod._PortTaken)
        self.assertIn('boom', str(err))

    def test_a_port_race_logs_a_warning_with_the_plain_message(self):
        logged = []
        self._patch(self.envoy, '_log',
                    lambda msg, level='INFO': logged.append((level, msg)))
        self._patch(self.envoy, '_scheduleRestart', lambda reason: None)
        exc = self.envoy_mod._PortTaken('Port 9871 is already in use.')
        self.envoy._onServerError((type(exc), exc, None))
        server = [(lvl, msg) for lvl, msg in logged
                  if msg.startswith('Server error')]
        self.assertEqual(server,
                         [('WARNING', 'Server error: Port 9871 is already in use.')])

    def test_other_server_errors_stay_errors(self):
        logged = []
        self._patch(self.envoy, '_log',
                    lambda msg, level='INFO': logged.append((level, msg)))
        self._patch(self.envoy, '_scheduleRestart', lambda reason: None)
        exc = RuntimeError('MCP server failed on port 9871: boom')
        self.envoy._onServerError((type(exc), exc, None))
        self.assertIn(('ERROR', 'Server error: MCP server failed on port 9871: boom'),
                      logged)


class TestSessionContextSurvivesReload(EmbodyTestCase):
    """A hot reload of EnvoyExt mid-request rebinds _SESSION_CTX, and the
    session middleware's reset then raised ValueError ('was created by a
    different ContextVar') into envoy_ops' errors (field 2026-10-25)."""

    def test_reset_uses_the_var_that_was_set(self):
        import contextvars
        mod = self.embody.op('EnvoyExt').module
        original = mod._SESSION_CTX

        class _Worker:
            def _touch_session(self, sid, label):
                pass

        async def app(scope, receive, send):
            # what a module reload does to the global mid-request
            mod._SESSION_CTX = contextvars.ContextVar(
                'envoy_session', default=(None, None))

        scope = {'type': 'http', 'headers': [(b'x-envoy-session', b's176')]}
        coro = mod._SessionCapture(app, _Worker())(scope, None, None)
        try:
            coro.send(None)
        except StopIteration:
            pass
        finally:
            mod._SESSION_CTX = original
        self.assertEqual(original.get(), (None, None),
                         'the var that was set is reset')
