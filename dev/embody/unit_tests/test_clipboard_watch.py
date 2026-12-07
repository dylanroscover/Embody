"""Tests for the TDXN clipboard auto-paste watcher (TDXNExt._clipboardWatchPoll).

The watcher polls ui.clipboard; when a NEW _embody_tdn envelope appears it offers
(via the Embody message box) to "embody it" into the current network as a new
COMP. No keyboard shortcut -- TD's native Cmd/Ctrl+V paste can't be suppressed.

These drive the poll directly with a monkeypatched message box (no real modal)
and a controlled clipboard, restoring both. Each test body is a single atomic
main-thread call, and the live watcher param is disabled in setUp, so the
background loop can never race the clipboard. Extensions referenced inline.
"""

runner_mod = op.unit_tests.op('TestRunnerExt').module
EmbodyTestCase = runner_mod.EmbodyTestCase


class TestClipboardWatch(EmbodyTestCase):

    def setUp(self):
        super().setUp()
        self._orig_clip = ui.clipboard
        self._orig_param = int(op.Embody.par.Clipboardautopaste.eval())
        op.Embody.par.Clipboardautopaste = 0          # quiet the live loop
        # Setting the par to 0 is NOT enough to quiet the watcher: the tests
        # below set it back to 1, which re-opens the gate for the LIVE
        # self-rescheduling tick (_clipboardWatchTick, every 1500ms) as well
        # as for the test's own explicit polls. A live tick landing between
        # two of a test's polls consumes the clipboard signature at whichever
        # gate rejects it, and the test's own poll then debounces and never
        # prompts -- surfacing as an intermittent
        # "0 != 1 : back in TD -> prompts the current clipboard" that only
        # ever reproduced in full runs (observed 2026-07-26 and again
        # 2026-07-27). Orphan the live loop for the duration of the suite by
        # bumping the generation it is guarded on; tearDown starts a fresh
        # one. Now the ONLY polls are the ones each test makes explicitly.
        self._saved_gen = op.Embody.fetch('_clip_watch_gen', 0)
        op.Embody.store('_clip_watch_gen', self._saved_gen + 1)
        # The watcher only prompts while TD is the active window; headless tests have
        # no rollover, so force the gate open. The gate test overrides this.
        op.Embody.ext.TDXN._tdWindowActive = lambda: True

    def tearDown(self):
        ui.clipboard = self._orig_clip
        op.Embody.par.Clipboardautopaste = self._orig_param
        op.Embody.ext.TDXN._clip_last_sig = (len(self._orig_clip or ''),
                                            hash(self._orig_clip or ''))
        try:
            del op.Embody.ext.Embody._messageBox
        except Exception:
            pass
        try:
            del op.Embody.ext.TDXN._tdWindowActive
        except Exception:
            pass
        if self.sandbox.op('cw_probe'):
            self.sandbox.op('cw_probe').destroy()
        # Restart the live watcher the suite orphaned in setUp, mirroring the
        # product's own kick in TDXNExt.onInitTD. Without this the clipboard
        # auto-paste feature would stay dead in the running session until the
        # next extension reinit.
        try:
            gen = op.Embody.fetch('_clip_watch_gen', 0) + 1
            op.Embody.store('_clip_watch_gen', gen)
            run("o = op(%r)\nif o and o.valid: o.ext.TDXN._clipboardWatchTick(%d)"
                % (op.Embody.path, gen),
                fromOP=op.Embody, delayMilliSeconds=1500)
        except Exception:
            pass
        super().tearDown()

    def _put_envelope(self):
        """Copy a probe COMP's TDXN to the clipboard, VERIFYING it stuck.

        copyNetworkToClipboard writes the real OS clipboard, which every
        process on the machine shares -- another app, clipboard history, or
        a developer's own tooling can clobber it between this write and the
        `ui.clipboard` read inside _clipboardWatchPoll. That race made this
        suite fail intermittently in full runs while passing in isolation
        (observed 2026-07-26 as a bare "0 != 1 : back in TD -> prompts the
        current clipboard", which looks like a watcher bug and says nothing
        about the real cause).

        Retry briefly, then fail with the ACTUAL reason. A narrow race
        remains between returning here and the read under test; if that ever
        fires, trust this message over the assertion that follows.

        The check is a RAW marker substring, deliberately not
        clipboardHasNetwork() -- that is the function under test in
        test_detects_envelope, and verifying with it would report a genuine
        parser bug as an "environment problem".
        """
        probe = self.sandbox.op('cw_probe')
        if not probe:
            probe = self.sandbox.create(baseCOMP, 'cw_probe')
            probe.create(constantCHOP, 'c1')
        marker = op.Embody.op('TDXNExt').module.EMBODY_TDXN_MARKER
        op.Embody.ext.TDXN.copyNetworkToClipboard(probe)
        self.requireClipboardHolds(
            lambda raw: marker in raw,
            what='a TDXN envelope',
            reseed=lambda: op.Embody.ext.TDXN.copyNetworkToClipboard(probe))

    def _set_clipboard(self, text):
        """Write the system clipboard and VERIFY the write stuck.

        Same contended-OS-resource problem as _put_envelope above; the
        shared helper retries with backoff and skips (never fails) when
        another process is holding the clipboard.
        """
        self.seedClipboard(text)

    def _pollUntilPrompted(self, calls):
        """Poll as the live watcher's ticks would. A read that loses the
        clipboard to another process comes back empty and records nothing,
        so the next tick tries again (2026-12-06, every full run). It masks
        no gate: once a real read is recorded, further polls debounce."""
        import time
        for _ in range(self.CLIPBOARD_ATTEMPTS):
            op.Embody.ext.TDXN._clipboardWatchPoll()
            if calls:
                return
            time.sleep(self.CLIPBOARD_BACKOFF_S)

    def test_param_exists(self):
        # The Clipboardautopaste toggle must be a real (persisted) custom par.
        self.assertTrue(hasattr(op.Embody.par, 'Clipboardautopaste'))

    def test_autopaste_can_never_ship_disabled(self):
        """A USER PREFERENCE IS NOT PRODUCT, and this one shipped.

        v6.0.251 was published with Clipboardautopaste Off against a True
        default (verified 2026-08-18 by toeexpand of the released .tox)
        because the dev machine had the watcher quieted at bake time --
        the Showbuiltinpars leak class (v6.0.246), caught from the other
        direction. Every fresh install got the collection "Embody it"
        copy flow dead: envelope on the clipboard, watcher never prompts.

        Two-part contract: (1) registered as a transient status par with
        resting None, so the release export and tracked .tdn always see
        the authored default (On) whatever the developer is doing;
        (2) in the _PERSISTED_PARAMS whitelist, so a user's deliberate
        Off is restored from config.json and the scrub costs them
        nothing.
        """
        self.assertTrue(op.Embody.par.Clipboardautopaste.default,
                        'the authored default is On -- the watcher is the '
                        'advertised path from the collection copy button')
        cls = type(op.Embody.ext.Embody)
        registered = cls._TRANSIENT_STATUS_PARS.get('Embody', {})
        self.assertIn(
            'Clipboardautopaste', registered,
            'an unregistered user preference ships whatever the developer '
            'last clicked')
        self.assertIsNone(
            registered['Clipboardautopaste'],
            'resting None means "reset to the parameter default" (On)')
        self.assertIn(
            'Clipboardautopaste', cls._PERSISTED_PARAMS,
            'without persistence the scrub would also discard the USER\'s '
            'own Off across sessions')

    def test_detects_envelope(self):
        self._put_envelope()
        self.assertTrue(op.Embody.ext.TDXN.clipboardHasNetwork())

    def test_offswitch_no_prompt(self):
        self._put_envelope()
        calls = []
        op.Embody.ext.Embody._messageBox = lambda *a, **k: (calls.append(1), 1)[1]
        op.Embody.par.Clipboardautopaste = 0
        op.Embody.ext.TDXN._clip_last_sig = None
        op.Embody.ext.TDXN._clipboardWatchPoll()
        self.assertEqual(len(calls), 0, 'param off -> no prompt')

    def test_prompts_then_debounces(self):
        self._put_envelope()
        calls = []
        op.Embody.ext.Embody._messageBox = lambda *a, **k: (calls.append(a[0]), 1)[1]
        op.Embody.par.Clipboardautopaste = 1
        op.Embody.ext.TDXN._clip_last_sig = None
        self._pollUntilPrompted(calls)
        self.assertEqual(len(calls), 1, 'new envelope -> one prompt')
        self.assertIn('TDXN', calls[0])
        op.Embody.ext.TDXN._clipboardWatchPoll()          # same clipboard
        self.assertEqual(len(calls), 1, 'dismiss debounce -> no re-prompt')

    def test_non_envelope_no_prompt(self):
        self._set_clipboard('just some random text, not a TDXN at all')
        calls = []
        op.Embody.ext.Embody._messageBox = lambda *a, **k: (calls.append(1), 1)[1]
        op.Embody.par.Clipboardautopaste = 1
        op.Embody.ext.TDXN._clip_last_sig = None
        op.Embody.ext.TDXN._clipboardWatchPoll()
        self.assertEqual(len(calls), 0, 'non-envelope clipboard -> no prompt')

    def test_inactive_window_suppresses_then_prompts_on_return(self):
        # While TD is not the active window the prompt is withheld AND the clipboard
        # signature is left unrecorded, so when the user returns to TD the CURRENT
        # clipboard prompts (if they copied a different specimen, the newer one wins).
        self._put_envelope()
        calls = []
        op.Embody.ext.Embody._messageBox = lambda *a, **k: (calls.append(1), 1)[1]
        op.Embody.par.Clipboardautopaste = 1
        op.Embody.ext.TDXN._clip_last_sig = None
        op.Embody.ext.TDXN._tdWindowActive = lambda: False      # TD in the background
        op.Embody.ext.TDXN._clipboardWatchPoll()
        self.assertEqual(len(calls), 0, 'inactive window -> no prompt')
        self.assertIsNone(op.Embody.ext.TDXN._clip_last_sig, 'inactive -> sig left unrecorded')
        op.Embody.ext.TDXN._tdWindowActive = lambda: True       # user returns to TD
        self._pollUntilPrompted(calls)
        # Report every gate _clipboardWatchPoll checks. A bare "0 != 1" here
        # says nothing about WHICH gate closed, and cost two wrong hypotheses
        # (a clipboard-seed race, then the pane gate) before the real cause --
        # the live watcher tick eating the signature -- was found.
        marker = op.Embody.op('TDXNExt').module.EMBODY_TDXN_MARKER
        pane = ui.panes.current
        owner = pane.owner if pane else None
        self.assertEqual(
            len(calls), 1,
            'back in TD -> prompts the current clipboard; gates at failure: '
            'autopaste=%s performmode=%s clip_has_marker=%s clip_len=%d '
            'last_sig=%r window_active=%s pane_owner=%r owner_isCOMP=%s'
            % (op.Embody.par.Clipboardautopaste.eval(),
               op.Embody.par.Performmode.eval(),
               marker in (ui.clipboard or ''), len(ui.clipboard or ''),
               op.Embody.ext.TDXN._clip_last_sig,
               op.Embody.ext.TDXN._tdWindowActive(),
               owner.path if owner else None,
               bool(owner and owner.isCOMP)))

    def test_outbound_copy_does_not_prompt(self):
        # Ctrl+Shift+C copies a COMP's TDXN to the clipboard (OUTBOUND -- to share or
        # paste elsewhere). The watcher must NOT turn around and offer to paste our
        # own export back in: copyNetworkToClipboard seeds _clip_last_sig with what it
        # just wrote, so the next poll sees no NEW (inbound) content. This is the
        # outbound-vs-inbound fix -- note the sig is left exactly as the copy set it.
        op.Embody.ext.TDXN._clip_last_sig = None
        self._put_envelope()                                   # outbound copy
        self.assertIsNotNone(op.Embody.ext.TDXN._clip_last_sig,
                             'outbound copy must seed the watcher signature')
        calls = []
        op.Embody.ext.Embody._messageBox = lambda *a, **k: (calls.append(1), 1)[1]
        op.Embody.par.Clipboardautopaste = 1
        op.Embody.ext.TDXN._clipboardWatchPoll()                # sig NOT cleared
        self.assertEqual(len(calls), 0,
                         'outbound copy -> watcher must not prompt to re-import')

    def test_an_empty_read_keeps_the_outbound_signature(self):
        """A read that comes back empty (another process holding the
        clipboard) must not wipe the signature: the next poll would then
        offer our own outbound copy back as if it were inbound."""
        self._put_envelope()                                   # outbound copy
        sig = op.Embody.ext.TDXN._clip_last_sig
        envelope = ui.clipboard
        calls = []
        op.Embody.ext.Embody._messageBox = lambda *a, **k: (calls.append(1), 1)[1]
        op.Embody.par.Clipboardautopaste = 1
        self._set_clipboard('')
        op.Embody.ext.TDXN._clipboardWatchPoll()                # the empty read
        self.assertEqual(op.Embody.ext.TDXN._clip_last_sig, sig)
        self._set_clipboard(envelope)
        op.Embody.ext.TDXN._clipboardWatchPoll()
        self.assertEqual(len(calls), 0,
                         'our own outbound copy is never offered back')

    def test_inbound_after_outbound_still_prompts(self):
        # Suppression is content-specific, not a blanket mute: after an outbound copy
        # (sig = our export), a DIFFERENT TDXN landing on the clipboard (the web
        # "embody it" button, a foreign envelope) is genuinely inbound -- a different
        # string -> a different sig -> it still prompts.
        self._put_envelope()                                   # outbound copy of cw_probe
        m = op.Embody.op('TDXNExt').module
        foreign = m.wrap_tdxn(
            {'format': 'tdn', 'version': '2.0', 'network_path': '/x/foreign',
             'operators': [{'name': 'n', 'type': 'noiseTOP'}]},
            source='embody', slug='foreign')
        self._set_clipboard(m.to_clipboard_str(foreign))       # inbound -- NOT via CopyNetwork
        calls = []
        op.Embody.ext.Embody._messageBox = lambda *a, **k: (calls.append(a[0]), 1)[1]
        op.Embody.par.Clipboardautopaste = 1
        self._pollUntilPrompted(calls)
        pane = ui.panes.current
        owner = pane.owner if pane else None
        raw = ui.clipboard or ''
        self.assertEqual(
            len(calls), 1,
            'a different (inbound) TDXN after an outbound copy still prompts; '
            'gates: performmode=%s clip_len=%d unwraps=%s last_sig=%r '
            'pane_owner=%r owner_isCOMP=%s'
            % (op.Embody.par.Performmode.eval(), len(raw),
               m.unwrap_clipboard(raw) is not None,
               op.Embody.ext.TDXN._clip_last_sig,
               owner.path if owner else None, bool(owner and owner.isCOMP)))
