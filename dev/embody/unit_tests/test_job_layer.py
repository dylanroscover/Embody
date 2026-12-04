"""
Test suite: the background-job layer (get_job_status / save_project /
run_tests background=True backing).

Long operations outlive the 30s MCP timeout and a mid-operation server
restart severs a synchronous call even though the work completes. Jobs
return their handle immediately and park results in .embody/jobs/, which
survives restarts and reinits.

The job-record tests exercise the MODULE-level helpers (pure os/json);
the run-ownership tests further down drive the live extensions' starts
and polls on stand-in runners. The
jobs dir resolver is patched to a temp dir with save/restore in
try/finally -- the window is brief, and job WRITES cannot occur mid-suite
(the only writers are run_tests/save_project starts, and the test runner
refuses a concurrent run). The live background paths (run_tests
background=True, save_project) are verified over the wire at release time,
not in-suite -- a background test run inside a test run would be refused
by the runner's own concurrency guard. Note the _jobs_dir patch window
is visible to WORKER-side get_job_status reads from peers (a poll
landing inside it sees the fixture dir); that read is transient and
self-corrects on the peer's next poll.
"""

import json
import os
import shutil
import tempfile
import time
from types import SimpleNamespace

runner_mod = op.unit_tests.op('TestRunnerExt').module
EmbodyTestCase = runner_mod.EmbodyTestCase

_envoy_mod = op.Embody.op('EnvoyExt').module


class TestJobHelpers(EmbodyTestCase):

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix='embody_jobs_')
        self._real_jobs_dir = _envoy_mod._jobs_dir
        _envoy_mod._jobs_dir = lambda: self.tmp

    def tearDown(self):
        _envoy_mod._jobs_dir = self._real_jobs_dir
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def test_new_job_shape(self):
        job = _envoy_mod._new_job('run_tests', {'suite_name': 'x',
                                                'test_name': None})
        self.assertTrue(job['id'].startswith('job_'))
        self.assertEqual(job['status'], 'running')
        self.assertEqual(job['kind'], 'run_tests')
        self.assertEqual(job['params'], {'suite_name': 'x'},
                         'None params are dropped')

    def test_job_path_rejects_untrusted_ids(self):
        # The id doubles as the filename: anything but job_<8 hex> must
        # resolve to None, or a crafted id walks the filesystem. The gate
        # uses \Z, not $ -- '$' accepts a trailing newline (panel finding).
        self.assertIsNotNone(_envoy_mod._job_path('job_deadbeef'))
        for bad in ('job_x/../evil', '../../etc/passwd', 'job_DEADBEEF',
                    'job_deadbee', 'job_deadbeef\n', 'nope', '', None):
            self.assertIsNone(_envoy_mod._job_path(bad),
                              'must reject %r' % (bad,))

    def test_write_retries_through_transient_sharing_violation(self):
        # Windows: os.replace fails with PermissionError while a reader
        # holds the destination open -- and the colliding write is usually
        # the terminal 'done'. _write_job retries back-to-back.
        job = _envoy_mod._new_job('run_tests', {})
        real_replace = os.replace
        calls = {'n': 0}

        def flaky(src, dst):
            calls['n'] += 1
            if calls['n'] < 3:
                raise PermissionError('sharing violation')
            return real_replace(src, dst)

        os.replace = flaky
        try:
            _envoy_mod._write_job(job)
        finally:
            os.replace = real_replace
        self.assertEqual(calls['n'], 3)
        self.assertIsNotNone(_envoy_mod._read_job(job['id']),
                             'the record must land once the reader clears')

    def test_write_read_roundtrip(self):
        job = _envoy_mod._new_job('save_project', {})
        _envoy_mod._write_job(job)
        back = _envoy_mod._read_job(job['id'])
        self.assertEqual(back['id'], job['id'])
        self.assertEqual(back['status'], 'running')

    def test_read_garbage_returns_none(self):
        path = os.path.join(self.tmp, 'job_deadbeef.json')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('{not json')
        self.assertIsNone(_envoy_mod._read_job('job_deadbeef'))

    def test_public_flags_stale_running_only(self):
        now = time.time()
        old_running = {'id': 'job_00000001', 'status': 'running',
                       'started': now - 3600}
        pub = _envoy_mod._job_public(old_running, now)
        self.assertTrue(pub.get('stale'),
                        'an hour-old running record means the poll chain '
                        'died -- flag it')
        old_done = {'id': 'job_00000002', 'status': 'done',
                    'started': now - 3600, 'finished': now - 3500}
        self.assertNotIn('stale', _envoy_mod._job_public(old_done, now))
        fresh = {'id': 'job_00000003', 'status': 'running', 'started': now}
        self.assertNotIn('stale', _envoy_mod._job_public(fresh, now))

    def test_list_sorts_prunes_and_keeps_running(self):
        now = time.time()
        expired = {'id': 'job_00000010', 'kind': 'run_tests',
                   'status': 'done', 'started': now - 90000,
                   'finished': now - 90000}
        recent = {'id': 'job_00000011', 'kind': 'run_tests',
                  'status': 'done', 'started': now - 100,
                  'finished': now - 50}
        running = {'id': 'job_00000012', 'kind': 'save_project',
                   'status': 'running', 'started': now - 200000}
        for job in (expired, recent, running):
            _envoy_mod._write_job(job)
        listed = _envoy_mod._list_jobs(now)
        ids = [j['id'] for j in listed]
        self.assertNotIn('job_00000010', ids,
                         'finished records past retention are pruned')
        self.assertFalse(
            os.path.isfile(os.path.join(self.tmp, 'job_00000010.json')),
            'pruning removes the file, not just the listing')
        self.assertIn('job_00000012', ids,
                      'a running record is NEVER pruned, however old -- '
                      'it is flagged stale instead')
        self.assertEqual(ids[0], 'job_00000011', 'newest started first')

    def test_list_caps(self):
        now = time.time()
        for i in range(20):
            _envoy_mod._write_job({'id': 'job_%08x' % i, 'kind': 'k',
                                   'status': 'running',
                                   'started': now - i})
        listed = _envoy_mod._list_jobs(now)
        self.assertEqual(len(listed), _envoy_mod._JOB_LIST_CAP)

    def test_no_jobs_dir_degrades_quietly(self):
        _envoy_mod._jobs_dir = lambda: None
        self.assertIsNone(_envoy_mod._job_path('job_deadbeef'))
        self.assertEqual(_envoy_mod._list_jobs(time.time()), [])
        # write is a silent no-op, never a raise
        _envoy_mod._write_job(_envoy_mod._new_job('run_tests', {}))


class TestIdempotencyIndex(EmbodyTestCase):
    """The per-key idempotency index (16.5): a redelivered request
    reconciles to the job it already minted instead of running twice.
    One marker file per key, fail-closed on an unreadable marker."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix='embody_idem_')
        self._real_jobs_dir = _envoy_mod._jobs_dir
        _envoy_mod._jobs_dir = lambda: self.tmp

    def tearDown(self):
        _envoy_mod._jobs_dir = self._real_jobs_dir
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def _make_job(self, key=None):
        job = _envoy_mod._new_job('save_project', {}, idempotency_key=key)
        _envoy_mod._write_job(job)
        return job

    def test_new_job_records_the_key_only_when_given(self):
        self.assertNotIn('idempotency_key', _envoy_mod._new_job('run_tests', {}))
        keyed = _envoy_mod._new_job('run_tests', {}, idempotency_key='abc')
        self.assertEqual(keyed['idempotency_key'], 'abc')

    def test_marker_roundtrip_reconciles_to_the_original_job(self):
        job = self._make_job('deploy-42')
        _envoy_mod._record_job_key('deploy-42', job['id'])
        found = _envoy_mod._job_for_key('deploy-42')
        self.assertEqual(found['id'], job['id'])
        self.assertEqual(found['kind'], 'save_project')

    def test_key_bound_to_another_kind_is_a_conflict(self):
        """A key reused across operations must REFUSE, not silently
        reconcile a save to a test run's handle (its save never running)."""
        job = self._make_job('shared')     # a save_project job
        _envoy_mod._record_job_key('shared', job['id'])
        # asking for the same key as a run_tests reconcile is a conflict
        with self.assertRaises(_envoy_mod._IdemKeyConflict):
            _envoy_mod._job_for_key('shared', expected_kind='run_tests')
        # asking with the matching kind still reconciles
        self.assertEqual(
            _envoy_mod._job_for_key('shared',
                                    expected_kind='save_project')['id'],
            job['id'])

    def test_idem_marker_path_rejects_empty_and_nonstr_keys(self):
        for bad in (None, '', 0, [], {'k': 1}):
            self.assertIsNone(_envoy_mod._idem_marker_path(bad),
                              'no marker for %r' % (bad,))

    def test_a_key_never_seen_is_a_miss(self):
        self.assertIsNone(_envoy_mod._job_for_key('never-used'))

    def test_corrupt_marker_fails_closed(self):
        """PROVEN-CLASS BUG (host side): treating an unreadable marker as
        'no prior job' re-runs the work. A present-but-corrupt marker must
        RAISE, not read as a miss."""
        job = self._make_job('k')
        _envoy_mod._record_job_key('k', job['id'])
        path = _envoy_mod._idem_marker_path('k')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('{ half-written, not json')
        with self.assertRaises(_envoy_mod._IdemMarkerUnreadable):
            _envoy_mod._job_for_key('k')

    def test_marker_naming_a_gone_job_reads_as_a_miss(self):
        """A marker whose job record was pruned/cleaned heals: the caller
        re-mints rather than refusing forever."""
        job = self._make_job('k')
        _envoy_mod._record_job_key('k', job['id'])
        os.remove(_envoy_mod._job_path(job['id']))
        self.assertIsNone(_envoy_mod._job_for_key('k'))

    def test_empty_marker_reads_as_a_miss(self):
        # A crash between creating a marker and filling it leaves it empty.
        open(_envoy_mod._idem_marker_path('k'), 'w').close()
        self.assertIsNone(_envoy_mod._job_for_key('k'))

    def test_key_is_hashed_and_cannot_escape_the_jobs_dir(self):
        path = _envoy_mod._idem_marker_path('../../etc/passwd')
        self.assertEqual(os.path.dirname(path), self.tmp)
        name = os.path.basename(path)
        self.assertTrue(name.startswith('idem_') and name.endswith('.json'))
        self.assertNotIn('/', name)
        self.assertNotIn('\\', name)

    def test_markers_are_never_listed_as_jobs(self):
        job = self._make_job('k')
        _envoy_mod._record_job_key('k', job['id'])
        listed = _envoy_mod._list_jobs(time.time())
        ids = [j['id'] for j in listed]
        self.assertEqual(ids, [job['id']])
        # the marker exists on disk but is invisible to the listing
        markers = [f for f in os.listdir(self.tmp) if f.startswith('idem_')]
        self.assertEqual(len(markers), 1)

    def test_orphan_markers_are_pruned_live_ones_kept(self):
        """A marker lives exactly as long as its job record: one naming a
        gone job is pruned, one naming a live job is kept -- so the marker
        can never expire while its job is still reconcilable."""
        live = self._make_job('live')       # writes a real job record
        _envoy_mod._record_job_key('live', live['id'])
        orphan = _envoy_mod._idem_marker_path('orphan')
        with open(orphan, 'w', encoding='utf-8') as f:
            json.dump({'job_id': 'job_00000001',   # no such record
                       'created': time.time()}, f)
        _envoy_mod._list_jobs(time.time())  # pruning runs during a listing
        self.assertFalse(os.path.isfile(orphan), 'marker for a gone job pruned')
        self.assertTrue(os.path.isfile(_envoy_mod._idem_marker_path('live')),
                        'marker for a live job kept')

    def test_marker_helpers_degrade_without_a_jobs_dir(self):
        _envoy_mod._jobs_dir = lambda: None
        self.assertIsNone(_envoy_mod._idem_marker_path('k'))
        self.assertIsNone(_envoy_mod._job_for_key('k'))
        _envoy_mod._record_job_key('k', 'job_00000001')   # silent no-op


class TestIdempotencyReconcile(EmbodyTestCase):
    """The 16.5 headline: a keyed retry RECONCILES to the original job
    (lookup strictly before the guards) instead of starting or being
    refused. Exercises the real _startTestsJob/_save_project handlers on
    the live Envoy ext -- safe because every reconcile/refuse branch
    returns BEFORE any test run or save is started, and even a broken
    branch falls into the runner-active / test-active guard (which also
    starts no work), never a real run or save mid-suite."""

    def setUp(self):
        super().setUp()
        self.envoy = op.Embody.ext.Envoy
        self.tmp = tempfile.mkdtemp(prefix='embody_idem_rec_')
        self._real_jobs_dir = _envoy_mod._jobs_dir
        _envoy_mod._jobs_dir = lambda: self.tmp

    def tearDown(self):
        _envoy_mod._jobs_dir = self._real_jobs_dir
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def _seed(self, kind, key):
        job = _envoy_mod._new_job(kind, {}, idempotency_key=key)
        _envoy_mod._write_job(job)
        _envoy_mod._record_job_key(key, job['id'])
        return job

    def test_run_tests_reconciles_to_the_seeded_run(self):
        seeded = self._seed('run_tests', 'reuse-me')
        out = self.envoy._startTestsJob(idempotency_key='reuse-me')
        self.assertEqual(out.get('job_id'), seeded['id'])
        self.assertIn('Reconciled', out.get('hint', ''))
        # no second job was minted
        self.assertEqual(len([j for j in _envoy_mod._list_jobs(time.time())
                              if j['kind'] == 'run_tests']), 1)

    def test_a_live_run_is_polled_past_the_old_ceiling(self):
        """A full run takes over an hour. The poll gave up after ~10 min,
        closed the record as an error and stranded Status at 'Testing'."""
        job = _envoy_mod._new_job('run_tests', {})
        _envoy_mod._write_job(job)
        scheduled, status = self._poll(job, 5000, runner=SimpleNamespace(_running=True))
        record = _envoy_mod._read_job(job['id'])
        self.assertEqual(record['status'], 'running')
        self.assertIn('updated', record, 'a live run stamps its record')
        self.assertEqual(scheduled, [(job['id'], 0)])
        self.assertEqual(status, [], 'Status is left to the live run')

    def _poll(self, job, attempt, runner):
        """One _pollTestCompletionJob for `job` as the run's owner, with
        the runner, the reschedule and the Status restore stood in for:
        this suite runs inside a real run whose own poll, beat and Status
        it must not move. Returns (reschedules, Status restores)."""
        embody = op.Embody
        owner = embody.fetch('_test_run_owner', None, search=False)
        beat = getattr(self.envoy, '_test_job_beat', None)
        scheduled, restored = [], []
        self.envoy._schedulePollTestJob = (
            lambda job_id, attempt: scheduled.append((job_id, attempt)))
        self.envoy._restoreStatusAfterTests = lambda: restored.append(1)
        self.envoy._testRunner = lambda: runner
        self.envoy._test_job_beat = 0.0
        embody.store('_test_run_owner', job['id'])
        try:
            self.envoy._pollTestCompletionJob(job['id'], attempt)
        finally:
            del self.envoy._schedulePollTestJob
            del self.envoy._restoreStatusAfterTests
            del self.envoy._testRunner
            if beat is None:
                del self.envoy._test_job_beat
            else:
                self.envoy._test_job_beat = beat
            if owner is None:
                embody.unstore('_test_run_owner')
            else:
                embody.store('_test_run_owner', owner)
        return scheduled, restored

    def test_a_runner_that_is_not_back_yet_is_waited_for(self):
        job = _envoy_mod._new_job('run_tests', {})
        _envoy_mod._write_job(job)
        scheduled, status = self._poll(job, 5, runner=None)
        self.assertEqual(scheduled, [(job['id'], 6)])
        self.assertEqual(status, [])
        self.assertEqual(_envoy_mod._read_job(job['id'])['status'], 'running')

    def test_a_runner_that_never_comes_back_closes_the_record(self):
        job = _envoy_mod._new_job('run_tests', {})
        _envoy_mod._write_job(job)
        scheduled, status = self._poll(job, 1200, runner=None)
        self.assertEqual(scheduled, [])
        self.assertEqual(status, [1], 'Status is given back')
        record = _envoy_mod._read_job(job['id'])
        self.assertEqual(record['status'], 'error')
        self.assertIn('never came back', record['error'])

    def test_a_run_that_stopped_short_is_not_filed_as_done(self):
        """A run whose tick chain died reads as not running once its stamp
        expires. Its partial counts were filed 'done': 3 passed, 0 failed,
        with 40 tests never run."""
        job = _envoy_mod._new_job('run_tests', {})
        _envoy_mod._write_job(job)
        summary = {'total': 3, 'passed': 3, 'failed': 0, 'errors': 0,
                   'skipped': 0, 'results': [], 'unfinished': 40}
        abandoned = []
        self._poll(job, 0, runner=SimpleNamespace(
            _running=False, _getSummary=lambda: dict(summary),
            abandonRun=lambda: abandoned.append(1)))
        record = _envoy_mod._read_job(job['id'])
        self.assertEqual(record['status'], 'error')
        self.assertIn('40', record['error'])
        self.assertEqual(record['result']['passed'], 3)
        self.assertEqual(abandoned, [1], 'a run filed as dead is stopped')

    def test_a_sync_run_that_stopped_short_says_so(self):
        """The sync poll handed the same partial counts back with nothing
        to tell them from a short green run."""
        import sys
        from threading import Event
        summary = {'total': 3, 'passed': 3, 'failed': 0, 'errors': 0,
                   'skipped': 0, 'results': [], 'unfinished': 40}
        abandoned = []
        holder = self._syncPoll('sync', SimpleNamespace(
            _running=False, _getSummary=lambda: dict(summary),
            abandonRun=lambda: abandoned.append(1)))
        self.assertIn('40', holder['result'].get('error', ''))
        self.assertEqual(holder['result']['passed'], 3)
        self.assertEqual(abandoned, [1])

    def _syncPoll(self, owner, runner, waiting=None, token=None):
        """One _pollTestCompletion with `owner` holding the run and a
        caller waiting (`waiting`'s token, the poll run for `token`);
        returns what that caller was handed."""
        import sys
        from threading import Event
        embody = op.Embody
        live = embody.fetch('_test_run_owner', None, search=False)
        pending = getattr(sys, '_envoy_pending_test', None)
        holder = {}
        sys._envoy_pending_test = {'holder': holder, 'event': Event(),
                                   'token': waiting}
        self.envoy._testRunner = lambda: runner
        self.envoy._restoreStatusAfterTests = lambda: None
        self.envoy._schedulePollTestCompletion = lambda token=None: None
        # the real one moves the log cursor of the run this test is in
        self.envoy._attachNotableLogs = lambda result: None
        embody.store('_test_run_owner', owner)
        try:
            self.envoy._pollTestCompletion(token)
        finally:
            del self.envoy._testRunner
            del self.envoy._restoreStatusAfterTests
            del self.envoy._schedulePollTestCompletion
            del self.envoy._attachNotableLogs
            sys._envoy_pending_test = pending
            if live is None:
                embody.unstore('_test_run_owner')
            else:
                embody.store('_test_run_owner', live)
        return holder

    def test_a_sync_poll_stands_down_for_the_run_that_took_over(self):
        """A job started in the gap after a sync run ended: the sync
        poll polled on through it, handed the job's summary to its own
        caller and could end the job's run as stopped short."""
        touched = []
        holder = self._syncPoll('job-after', SimpleNamespace(
            _running=False,
            _getSummary=lambda: touched.append('summary') or {'unfinished': 9},
            abandonRun=lambda: touched.append('abandon')))
        self.assertEqual(holder, {}, 'a handle there is a newer caller')
        self.assertEqual(touched, [], 'the run is the newer one\'s to read')

    def test_a_sync_poll_answers_only_its_own_caller(self):
        """A poll chain that outlived its caller found the next caller's
        handle in the one slot and handed it the run it had been polling."""
        done = SimpleNamespace(
            _running=False,
            _getSummary=lambda: {'total': 1, 'passed': 1, 'results': []})
        self.assertEqual(
            self._syncPoll('sync', done, waiting='next', token='gone'), {})
        mine = self._syncPoll('sync', done, waiting='next', token='next')
        self.assertEqual(mine['result']['passed'], 1)

    def test_a_job_that_ended_in_its_poll_gap_is_filed_by_the_next_run(self):
        """A run started in the 30 frames before a finished job's poll
        took the stamp, and that poll closed its record as superseded: a
        green run filed as an error, its counts gone."""
        embody = op.Embody
        runner = op.unit_tests.ext.TestRunnerExt
        owner = embody.fetch('_test_run_owner', None, search=False)
        job = _envoy_mod._new_job('run_tests', {})
        _envoy_mod._write_job(job)
        counts = {'passed': 3}
        self.envoy._testRunner = lambda: SimpleNamespace(
            _running=False,
            _getSummary=lambda: {'total': 3, 'passed': counts['passed'],
                                 'failed': 0, 'results': []})
        runner.RunTestsDeferredPerTest = lambda **kwargs: None
        embody.store('_test_run_owner', job['id'])
        try:
            self.envoy._startTestRun('job-next', 'test_job_layer', None)
            filed = _envoy_mod._read_job(job['id'])
            # its own poll, late: the record is closed, not superseded
            self.envoy._pollTestCompletionJob(job['id'], 0)
            polled = _envoy_mod._read_job(job['id'])
            # a stamp left on a closed record files nothing twice
            counts['passed'] = 0
            embody.store('_test_run_owner', job['id'])
            self.envoy._startTestRun('job-third', 'test_job_layer', None)
            again = _envoy_mod._read_job(job['id'])
        finally:
            del runner.RunTestsDeferredPerTest
            del self.envoy._testRunner
            if owner is None:
                embody.unstore('_test_run_owner')
            else:
                embody.store('_test_run_owner', owner)
        self.assertEqual(filed['status'], 'done')
        self.assertEqual(filed['result']['passed'], 3)
        self.assertEqual(polled, filed)
        self.assertEqual(again, filed)

    def test_a_waiting_sync_caller_keeps_its_handle(self):
        """The handle is one slot: a second run_tests call took it, and
        the first caller waited out its 300 seconds with its run long
        done. A caller still waiting is told apart by its deadline."""
        import sys
        import time
        from threading import Event
        waiting = self.envoy._syncTestWaiting
        claim = _envoy_mod._claim_sync_test
        release = _envoy_mod._release_sync_test
        pending = getattr(sys, '_envoy_pending_test', None)

        def caller():
            return {'holder': {}, 'event': Event(),
                    'deadline': time.time() + 60}

        try:
            sys._envoy_pending_test = None
            self.assertFalse(waiting())
            first, second = caller(), caller()
            self.assertTrue(claim(first))
            self.assertTrue(waiting())
            self.assertFalse(claim(second), 'the first still waits')
            self.assertIs(sys._envoy_pending_test, first)
            first['deadline'] = time.time() - 1
            self.assertFalse(waiting(), 'a caller that gave up')
            first['deadline'] = time.time() + 60
            first['event'].set()
            self.assertFalse(waiting(), 'a caller already answered')
            # answered, not yet gone: the next caller takes the slot, and
            # the first one's exit leaves it there
            self.assertTrue(claim(second))
            release(first)
            self.assertIs(sys._envoy_pending_test, second)
            self.envoy._signalTestError(first, 'late')
            self.assertIs(sys._envoy_pending_test, second)
            release(second)
            self.assertIsNone(sys._envoy_pending_test)
            sys._envoy_pending_test = {'holder': {}, 'event': Event()}
            self.assertFalse(waiting(), 'no deadline: not a live caller')
        finally:
            sys._envoy_pending_test = pending

    def test_a_job_does_not_start_over_a_waiting_sync_caller(self):
        """In the gap after a sync run ends its summary is not yet
        collected: a job starting there cleared it."""
        def went_on():
            raise AssertionError('the start went on past the waiting caller')

        self.envoy._syncTestWaiting = lambda: True
        self.envoy._testRunner = lambda: SimpleNamespace(_running=False)
        self.envoy._activeSaveJob = went_on   # the step after the refusal
        try:
            out = self.envoy._startTestsJob('test_job_layer', None)
        finally:
            del self.envoy._syncTestWaiting
            del self.envoy._testRunner
            del self.envoy._activeSaveJob
        self.assertIn('already in progress', out.get('error', ''))
        self.assertNotIn('job_id', out)

    def _runnerApart(self):
        """A runner with a run of its own, and what it did to the stamp,
        Filecleanup and the sandboxes: the live run's are not its to
        move."""
        did = []

        class Apart(type(op.unit_tests.ext.TestRunnerExt)):
            _running = property(
                lambda me: me.__dict__.get('_on', True),
                lambda me, value: me.__dict__.__setitem__('_on', value))

            def _touchRunActive(me):
                did.append('touch')

            def _restoreFileCleanupDialog(me):
                did.append('restore')

            def _log(me, msg, level='INFO'):
                did.append(level)

        runner = Apart(op.unit_tests)
        runner.results_dat = SimpleNamespace(
            clear=lambda: None, appendRow=lambda row: None)
        runner.sandbox_comp = SimpleNamespace(children=[SimpleNamespace(
            destroy=lambda: did.append('sandbox'))])
        runner._my_run = {'results': [], 'left': 0}
        return runner, did

    def _tickAs(self, runner):
        """One tick of the chain of the run `runner` holds, that run
        standing as the one in flight."""
        mine = runner._run
        return self._asTheRun(
            mine, lambda: runner._runNextDeferredTest(mine))

    def _asTheRun(self, run, body):
        """body() with `run` standing as the one run in flight."""
        import sys
        live = sys.__dict__.get('_embody_test_run')
        sys._embody_test_run = run
        try:
            return body()
        finally:
            if live is None:
                del sys._embody_test_run
            else:
                sys._embody_test_run = live

    def test_the_runner_counts_the_tests_it_has_not_run(self):
        """Counted after the tick, not before: a run that died on its
        last test read as one short."""
        runner, did = self._runnerApart()
        entry = {'methods': ['a', 'b', 'c'], 'method_index': 1}
        runner._deferred_per_test_queue = [
            entry, {'methods': ['d'], 'method_index': 0}]
        runner._deferredTestTick = (
            lambda: entry.__setitem__('method_index', 2))
        self._tickAs(runner)
        self.assertEqual(runner._getSummary().get('unfinished'), 2)
        self.assertIn('touch', did, 'the whole tick keeps the stamp fresh')
        runner._deferred_per_test_queue = []
        runner._deferredTestTick = lambda: None
        self._tickAs(runner)
        self.assertNotIn('unfinished', runner._getSummary())

    def test_a_runner_with_no_queue_has_nothing_left(self):
        """A runner rebuilt mid-run, or one in a suite-at-a-time run."""
        runner = type(op.unit_tests.ext.TestRunnerExt)(op.unit_tests)
        self.assertEqual(runner._testsLeft(), 0)

    def test_a_rebuilt_runner_still_reads_the_run(self):
        """Saving any test file mid-run rebuilds the runner's extension
        while the old instance's tick chain runs on. The results and the
        count of tests left were on the instance: the job was then filed
        done with 0 tests."""
        run = {'results': [{'status': 'PASS'}], 'left': 2}
        rebuilt = type(op.unit_tests.ext.TestRunnerExt)(op.unit_tests)
        summary = self._asTheRun(run, rebuilt._getSummary)
        self.assertEqual((summary['total'], summary['unfinished']), (1, 2))

    def test_a_new_run_takes_the_run_from_the_one_before(self):
        """Both wrote one record: a tick chain that outlived its run put
        its results and its count into the next run's summary."""
        old, _ = self._runnerApart()
        new, _ = self._runnerApart()
        ran = []
        old._deferredTestTick = lambda: ran.append(1)

        def body():
            self.assertTrue(old._ownsRun())
            new._initResultsTable()
            self.assertTrue(new._ownsRun())
            self.assertFalse(old._ownsRun())
            old._runNextDeferredTest(old._run)
            old._addResult('s', 't', 'PASS', '')
            return new._getSummary()

        summary = self._asTheRun(old._run, body)
        self.assertEqual(ran, [], 'a replaced run runs no more tests')
        self.assertEqual(summary['total'], 0)

    def test_a_run_started_on_the_same_runner_takes_the_run_too(self):
        """The chain asked its runner which run it was, and a runner
        that had started the next run answered with that one: the old
        chain then ran the new run's queue beside the new chain."""
        runner, _ = self._runnerApart()
        ran = []
        runner._deferredTestTick = lambda: ran.append(1)
        first = runner._run

        def body():
            runner._initResultsTable()
            runner._runNextDeferredTest(first)
            self.assertEqual(ran, [], 'the chain of the run before')
            runner._runNextDeferredTest(runner._run)
            self.assertEqual(ran, [1], 'the chain of the run in flight')

        self._asTheRun(first, body)

    def test_a_new_run_ends_the_one_left_unfinished(self):
        """A run that stalled past its stamp and was started over kept
        its sandboxes, and nothing said its tests never ran."""
        runner, did = self._runnerApart()
        stalled = runner._run
        stalled['left'] = 3
        self._asTheRun(stalled, runner._initResultsTable)
        self.assertTrue(stalled.get('dead'))
        self.assertEqual(did, ['WARNING', 'sandbox'])
        self.assertEqual(stalled['left'], 3)

    def test_a_new_run_counts_none_of_the_tests_of_the_one_before(self):
        """The stalled run's queue stayed on the runner: a suite-at-a-
        time run started next read as that many tests short."""
        runner, _ = self._runnerApart()
        runner._deferred_per_test_queue = [
            {'methods': ['a', 'b'], 'method_index': 0}]
        self._asTheRun(runner._run, runner._initResultsTable)
        self.assertEqual(runner._testsLeft(), 0)

    def test_a_record_is_replaced_only_by_a_run_that_can_start(self):
        """The results table is cleared first: a start that raised there
        had already put an empty record in place of the last run's."""
        import sys
        runner, _ = self._runnerApart()

        def gone():
            raise RuntimeError('results DAT gone')

        runner.results_dat.clear = gone
        last = runner._run

        def body():
            with self.assertRaises(RuntimeError):
                runner._initResultsTable()
            return sys._embody_test_run

        self.assertIs(self._asTheRun(last, body), last)

    def test_a_new_run_leaves_a_finished_one_alone(self):
        runner, did = self._runnerApart()
        finished = runner._run
        self._asTheRun(finished, runner._initResultsTable)
        self.assertEqual(did, [])
        self.assertFalse(finished.get('dead'))

    def test_a_run_that_cannot_start_gives_filecleanup_back(self):
        """A start that raised after taking Filecleanup to 'delete' had
        no chain and no poll to give it back, in any of the five."""
        starts = {'RunTestsDeferredPerTest': {}, 'RunTestsDeferred': {},
                  'RunTestsSync': {}, 'RunAgentTests': {}}
        # its save gate comes first and reads the real file on disk
        if os.path.isfile(os.path.join(project.folder, project.name)):
            starts['RunDestructiveTests'] = {'confirm_saved': True}
        for start, kwargs in starts.items():
            for broken_step in ('_initResultsTable', '_discoverTestSuites'):
                runner, did = self._runnerApart()
                runner._running = False
                runner._runSuite = lambda *args, **kw: None   # never a real one
                runner._suppressFileCleanupDialog = (
                    lambda: did.append('suppress'))

                def broken(*args, **kw):
                    raise RuntimeError('gone')

                setattr(runner, broken_step, broken)
                with self.assertRaises(RuntimeError):
                    self._asTheRun(
                        runner._run, lambda: getattr(runner, start)(**kwargs))
                where = (start, broken_step)
                self.assertFalse(runner._running, where)
                self.assertEqual(did[-2:], ['suppress', 'restore'], where)

    def test_an_abandoned_run_stops_and_gives_filecleanup_back(self):
        """Whoever files a run as dead ends it: its chain, if it wakes,
        ran on under a closed record, and a chain that never woke left
        Filecleanup at 'delete'."""
        runner, did = self._runnerApart()
        ran = []
        runner._deferredTestTick = lambda: ran.append(1)

        def body():
            runner.abandonRun()
            runner._runNextDeferredTest(runner._run)
            return runner._ownsRun()

        self.assertFalse(self._asTheRun(runner._run, body))
        self.assertEqual(ran, [])
        self.assertFalse(runner._running)
        # sandboxes first: the receipt is cleared only once they are gone
        self.assertEqual(did, ['sandbox', 'restore'])

    def test_an_abandoned_run_survives_a_sandbox_that_will_not_go(self):
        """A destroy that raised left the job record 'running', the
        owner stamp in place and Filecleanup at 'delete'."""
        runner, did = self._runnerApart()

        def stuck():
            raise RuntimeError('locked')

        runner.sandbox_comp.children.insert(0, SimpleNamespace(destroy=stuck))
        runner._deferred_per_test_queue = [
            {'methods': ['a', 'b'], 'method_index': 1}]
        self._asTheRun(runner._run, runner.abandonRun)
        self.assertEqual(did, ['WARNING', 'sandbox', 'restore'])
        self.assertEqual(runner._deferred_per_test_queue, [],
                         'a later run counts none of its tests')

    def test_an_abandoned_run_survives_a_sandbox_comp_that_is_gone(self):
        """The runner's sandbox COMP itself, held from before a rebuild:
        reading its children raised ahead of the Filecleanup restore."""
        runner, did = self._runnerApart()

        class Gone:
            @property
            def children(me):
                raise RuntimeError('invalid operator')

        runner.sandbox_comp = Gone()
        self._asTheRun(runner._run, runner.abandonRun)
        self.assertEqual(did, ['WARNING', 'restore'])

    def test_a_tick_that_raises_ends_its_run(self):
        """Nothing schedules the next tick after one that raised."""
        runner, did = self._runnerApart()
        runner._deferred_per_test_queue = [
            {'methods': ['a', 'b'], 'method_index': 0}]

        def tick():
            raise RuntimeError('sandbox gone')

        runner._deferredTestTick = tick
        with self.assertRaises(RuntimeError):
            self._tickAs(runner)
        self.assertFalse(runner._running)
        self.assertEqual(did, ['touch', 'ERROR', 'sandbox', 'restore', 'touch'])
        self.assertEqual(runner._getSummary().get('unfinished'), 2)

    def test_an_agent_run_keeps_the_stamp_fresh(self):
        """An agent job runs for minutes with no test method starting:
        the stamp aged out and dialogs came back mid-run."""
        runner, did = self._runnerApart()
        runner._agent_run_id = 7
        runner._finalizeAgentRun = lambda: None
        runner._reapOrphanAgentJobs = lambda run_id=None: None
        runner._agentTick(8)
        self.assertEqual(did, [], 'a stale tick moves nothing')
        runner._agentTick(7)
        self.assertEqual(did, ['touch'])

    def test_a_stale_agent_tick_ends_the_run_a_rebuild_orphaned(self):
        """The run's ticks keep its stamp fresh to the last, so the reap
        after a rebuild read a run as live for good: Filecleanup stayed at
        'delete' and Autoexternalize off, with no chain left to restore
        them. A run started since owns the stamp, and is left alone."""
        runner, did = self._runnerApart()   # rebuilt: no agent run of its own
        runner._restoreAutoexternalize = lambda: did.append('autoext')
        orphan = {'results': [], 'left': 0, 'agent': 7}
        self._asTheRun(orphan, lambda: runner._agentTick(7))
        self.assertFalse(runner._running)
        self.assertTrue(orphan.get('dead'))
        self.assertEqual(did, ['restore', 'autoext', 'sandbox'])
        runner, did = self._runnerApart()
        runner._restoreAutoexternalize = lambda: did.append('autoext')
        self._asTheRun({'results': [], 'left': 0},
                       lambda: runner._agentTick(7))
        self.assertTrue(runner._running)
        self.assertEqual(did, [])

    def test_a_start_with_no_frame_count_takes_nothing(self):
        """The count went to run() as given: a bad one raised from the
        first tick's scheduling, after the run flag and Filecleanup were
        taken and with nothing left to give them back."""
        for start in ('RunTestsDeferredPerTest', 'RunTestsDeferred'):
            runner, did = self._runnerApart()
            runner._running = False
            runner._suppressFileCleanupDialog = lambda: did.append('suppress')
            with self.assertRaises(TypeError):
                self._asTheRun(runner._run, lambda: getattr(runner, start)(
                    delay_frames=None))
            self.assertFalse(runner._running, start)
            self.assertEqual(did, ['suppress', 'restore'], start)

    def test_a_test_longer_than_the_stamp_does_not_end_the_run(self):
        """The run's stamp was renewed only as a test began. One that
        outlived it handed the frame back with the run reading finished,
        for a job's poll to file and a second run to start on."""
        runner = op.unit_tests.ext.TestRunnerExt
        comp = op.unit_tests
        outlived = SimpleNamespace(
            test_long=lambda: comp.store(runner._RUN_ACTIVE_KEY, 0.0))
        results = runner._run['results']
        count, rows = len(results), runner.results_dat.numRows
        try:
            runner._runTest(outlived, 'test_job_layer', 'test_long')
            self.assertTrue(runner._running)
        finally:
            del results[count:]
            while runner.results_dat.numRows > rows:
                runner.results_dat.deleteRow(runner.results_dat.numRows - 1)
            runner._touchRunActive()

    def test_a_sync_run_takes_the_run_from_a_job_still_being_polled(self):
        """A job's poll files whatever run it finds finished. A sync run
        started in the gap before that poll never said it had taken over,
        so its summary went under the job."""
        import sys
        from threading import Event
        embody = op.Embody
        runner = op.unit_tests.ext.TestRunnerExt
        owner = embody.fetch('_test_run_owner', None, search=False)
        was_testing = embody.par.Status.eval() == 'Testing'
        pending = getattr(sys, '_envoy_pending_test', None)
        started = []
        sys._envoy_pending_test = {'holder': {}, 'event': Event()}
        self.envoy._testRunner = lambda: SimpleNamespace(_running=False)
        self.envoy._schedulePollTestCompletion = lambda token=None: None
        runner.RunTestsDeferredPerTest = lambda **kwargs: started.append(kwargs)
        try:
            self.assertIsNone(self.envoy._run_tests(suite_name='test_job_layer'))
            self.assertEqual(len(started), 1)
            stamp = embody.fetch('_test_run_owner', None, search=False)
        finally:
            del runner.RunTestsDeferredPerTest
            del self.envoy._schedulePollTestCompletion
            del self.envoy._testRunner
            sys._envoy_pending_test = pending
            if owner is None:
                embody.unstore('_test_run_owner')
            else:
                embody.store('_test_run_owner', owner)
            if not was_testing:   # run outside run_tests: Status was ours
                self.envoy._restoreStatusAfterTests()
        self.assertEqual(stamp, 'sync')

    def test_a_sync_run_that_cannot_start_gives_the_run_back(self):
        """It had already taken the owner stamp: a job that had just
        ended was then filed superseded by a run that never began."""
        import sys
        from threading import Event
        embody = op.Embody
        runner = op.unit_tests.ext.TestRunnerExt
        owner = embody.fetch('_test_run_owner', None, search=False)
        was_testing = embody.par.Status.eval() == 'Testing'
        pending = getattr(sys, '_envoy_pending_test', None)
        sys._envoy_pending_test = {'holder': {}, 'event': Event()}
        self.envoy._testRunner = lambda: SimpleNamespace(_running=False)
        self.envoy._restoreStatusAfterTests = lambda: None

        record = sys.__dict__.get('_embody_test_run')

        def broken(**kwargs):
            raise RuntimeError('no suites table')

        def broken_late(**kwargs):
            # as far as a new record, the last run's summary gone with it
            sys._embody_test_run = {'results': [], 'left': 0}
            raise RuntimeError('no suites table')

        runner.RunTestsDeferredPerTest = broken
        embody.store('_test_run_owner', 'job-before')
        try:
            self.assertIsNone(self.envoy._run_tests(suite_name='test_job_layer'))
            stamp = embody.fetch('_test_run_owner', None, search=False)
            runner.RunTestsDeferredPerTest = broken_late
            sys._envoy_pending_test = {'holder': {}, 'event': Event()}
            self.assertIsNone(self.envoy._run_tests(suite_name='test_job_layer'))
            late = embody.fetch('_test_run_owner', None, search=False)
        finally:
            sys._embody_test_run = record
            del runner.RunTestsDeferredPerTest
            del self.envoy._restoreStatusAfterTests
            del self.envoy._testRunner
            sys._envoy_pending_test = pending
            if owner is None:
                embody.unstore('_test_run_owner')
            else:
                embody.store('_test_run_owner', owner)
            if not was_testing:   # run outside run_tests: Status was ours
                self.envoy._restoreStatusAfterTests()
        self.assertEqual(stamp, 'job-before')
        self.assertEqual(late, 'sync', 'the job before reads superseded: '
                         'its summary is no longer there to file')

    def test_the_beat_stamps_a_live_record_once_a_minute(self):
        job = _envoy_mod._new_job('run_tests', {})
        _envoy_mod._write_job(job)
        beat = getattr(self.envoy, '_test_job_beat', None)
        try:
            self.envoy._test_job_beat = time.time()
            self.envoy._beatTestJob(job['id'])
            self.assertNotIn('updated', _envoy_mod._read_job(job['id']))
            self.envoy._test_job_beat = 0.0
            self.envoy._beatTestJob(job['id'])
            self.assertIn('updated', _envoy_mod._read_job(job['id']))
        finally:
            if beat is None:
                del self.envoy._test_job_beat
            else:
                self.envoy._test_job_beat = beat

    def test_save_project_reconciles_to_the_seeded_save(self):
        seeded = self._seed('save_project', 'reuse-me')
        out = self.envoy._save_project(idempotency_key='reuse-me')
        self.assertEqual(out.get('job_id'), seeded['id'])
        self.assertIn('Reconciled', out.get('hint', ''))

    def test_reconcile_refuses_a_corrupt_marker(self):
        self._seed('save_project', 'k')
        with open(_envoy_mod._idem_marker_path('k'), 'w',
                  encoding='utf-8') as f:
            f.write('{ corrupt')
        out = self.envoy._save_project(idempotency_key='k')
        self.assertIn('unreadable', out.get('error', ''))

    def test_reconcile_refuses_a_cross_kind_key(self):
        """A key that already minted a run_tests job must not silently
        reconcile a save to it (the save would never run)."""
        self._seed('run_tests', 'crossed')
        out = self.envoy._save_project(idempotency_key='crossed')
        self.assertIn('different operation', out.get('error', ''))

class TestUpdateEmbodyJob(EmbodyTestCase):
    """update_embody: the bounded self-update job (Convoy fleet path)."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix='embody_upd_')
        self._real_jobs_dir = _envoy_mod._jobs_dir
        _envoy_mod._jobs_dir = lambda: self.tmp
        # These tests RUN inside a test run, and _update_embody's
        # test-run guard would fire before the paths under test --
        # stub it False on the instance for the duration.
        self._embody_ext = op.Embody.ext.Embody
        self._real_runner_active = self._embody_ext._testRunnerActive
        self._embody_ext._testRunnerActive = lambda: False

    def tearDown(self):
        self._embody_ext._testRunnerActive = self._real_runner_active
        _envoy_mod._jobs_dir = self._real_jobs_dir
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    @property
    def envoy(self):
        return op.Embody.ext.Envoy

    def test_dev_checkout_refuses_with_no_job_minted(self):
        """On the dev checkout the updater's own guard refuses -- the
        refusal must come back as a clean {'error'} and mint NO job
        record (a running record here would block real updates)."""
        before = {j['id'] for j in _envoy_mod._list_jobs(__import__('time').time())}
        out = self.envoy._update_embody()
        self.assertIn('error', out)
        self.assertIn('dev checkout', out['error'])
        after = {j['id'] for j in _envoy_mod._list_jobs(__import__('time').time())}
        self.assertEqual(before, after, 'a refused update minted a job')

    def test_in_flight_update_returns_the_existing_handle(self):
        job = _envoy_mod._new_job('update_embody', {})
        _envoy_mod._write_job(job)
        try:
            out = self.envoy._update_embody()
            self.assertEqual(out.get('job_id'), job['id'])
            self.assertIn('already in flight', out.get('hint', ''))
        finally:
            job['status'] = 'error'
            job['finished'] = __import__('time').time()
            _envoy_mod._write_job(job)

    def test_poll_finalizes_done_when_version_moved(self):
        job = _envoy_mod._new_job('update_embody', {})
        job['version_before'] = '0.0.1'   # any version != the live one
        _envoy_mod._write_job(job)
        self.envoy._pollUpdateJob(job['id'])
        record = _envoy_mod._read_job(job['id'])
        self.assertEqual(record['status'], 'done')
        self.assertEqual(record['version_after'],
                         str(op.Embody.par.Version.eval()))

    def test_poll_keeps_running_on_the_auto_checks_resting_text(self):
        """'Disabled' is the auto-check's resting text, not a verdict:
        its timer rewrote the shared par mid-download and the job closed
        as failed seven seconds before the swap it never saw (TEC-B4A,
        2026-09-22). The job must stay running until the version moves."""
        job = _envoy_mod._new_job('update_embody', {})
        job['version_before'] = str(op.Embody.par.Version.eval())
        _envoy_mod._write_job(job)
        prior = op.Embody.par.Updatestatus.eval()
        updater = op.Embody.op('updater').ext.UpdaterExt
        try:
            updater._status('Disabled')
            self.envoy._pollUpdateJob(job['id'])
            record = _envoy_mod._read_job(job['id'])
            self.assertEqual(record['status'], 'running')
            self.assertNotIn('error', record)
        finally:
            updater._status(prior)
            record = _envoy_mod._read_job(job['id'])
            record['status'] = 'error'
            record['finished'] = __import__('time').time()
            _envoy_mod._write_job(record)

    def test_poll_finalizes_error_on_a_resting_refusal_text(self):
        job = _envoy_mod._new_job('update_embody', {})
        job['version_before'] = str(op.Embody.par.Version.eval())
        _envoy_mod._write_job(job)
        prior = op.Embody.par.Updatestatus.eval()
        updater = op.Embody.op('updater').ext.UpdaterExt
        try:
            updater._status('Update check failed (network error)')
            self.envoy._pollUpdateJob(job['id'])
        finally:
            updater._status(prior)
        record = _envoy_mod._read_job(job['id'])
        self.assertEqual(record['status'], 'error')
        self.assertIn('network error', record['error'])
