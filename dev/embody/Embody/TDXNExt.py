"""
TDXN -- TouchDesigner eXternal Network open format (.tdxn)

Exports and imports TouchDesigner networks as human-readable YAML files
(a strict JSON superset, so legacy JSON .tdn still load). Only non-default
properties are stored, keeping the output minimal.

This extension lives on the Embody COMP and is callable via:
  - MCP tools (export_network / import_network) through Envoy
  - TD UI (the Shortcuts-page export bindings, default ctrl+shift+e /
    ctrl+alt+e -- cmd on macOS -- plus pulse parameters)
  - Direct Python: op.Embody.ext.TDXN.ExportNetwork(...)
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import time
import os
import posixpath
import re
import shutil
import sys
import tempfile
import yaml  # PyYAML (pre-installed in TD and shell python)
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import Any, Callable, Iterator, Optional, Union

# CSafe is ~10x faster AND -- critically -- CSafeLoader reads legacy
# tab-indented JSON .tdn that the pure-python SafeLoader REJECTS. Fall back
# to pure-python Safe* only if libyaml is truly absent.
try:
	_TDXN_BaseDumper = yaml.CSafeDumper
	_TDXN_BaseLoader = yaml.CSafeLoader
except AttributeError:
	_TDXN_BaseDumper = yaml.SafeDumper
	_TDXN_BaseLoader = yaml.SafeLoader


class _TDXNYamlDumper(_TDXN_BaseDumper):
	"""Private subclass so TDXN representers never leak into the global SafeDumper."""
	pass


def _tdxn_str_representer(dumper, data):
	# Multi-line strings -> literal block scalar (|) for readability.
	# Single-line -> default; SafeDumper auto-quotes ambiguous scalars so
	# they round-trip as str. Tab-bearing multi-line falls back to
	# double-quoted (lossless, not pretty); boilerplate-omission removes
	# the only such strings in practice.
	style = '|' if '\n' in data else None
	return dumper.represent_scalar('tag:yaml.org,2002:str', data, style=style)


def _tdxn_list_representer(dumper, data):
	# Short pure-numeric vectors (position/size/color, <=4) stay inline [a, b];
	# everything else block style. bool is excluded (isinstance(True,int)).
	flow = (len(data) <= 4
			and all(isinstance(x, (int, float)) and not isinstance(x, bool)
					for x in data))
	return dumper.represent_sequence('tag:yaml.org,2002:seq', data,
									 flow_style=flow)


_TDXNYamlDumper.add_representer(str, _tdxn_str_representer)
_TDXNYamlDumper.add_representer(list, _tdxn_list_representer)


def tdxn_dump(data) -> str:
	"""Serialize a TDXN document to deterministic, readable YAML v2.0.

	Always ends with a single trailing newline (yaml.dump emits one; the
	defensive guard locks the contract test_export_file_not_truncated relies on).
	"""
	out = yaml.dump(data, Dumper=_TDXNYamlDumper, sort_keys=False,
					width=4096, allow_unicode=True)
	return out if out.endswith('\n') else out + '\n'


def tdxn_load(text):
	"""Parse a .tdn document. Reads YAML v2.0 AND legacy JSON v1.x.

	CRITICAL back-compat: existing .tdn are TAB-indented JSON (json.dumps
	indent='\\t'), which YAML FORBIDS as indentation. CSafeLoader is lenient
	and reads them, but pure-python SafeLoader raises ScannerError on the tab.
	So: json-first when the doc starts with { or [, else YAML. json.loads is
	fed the BOM/whitespace-STRIPPED text (a leading UTF-8 BOM makes json.loads
	raise 'Unexpected UTF-8 BOM'); the inner except is narrowed to
	JSONDecodeError so a genuinely-corrupt brace-doc does NOT silently degrade
	to a lenient YAML re-parse on non-decode errors.
	"""
	stripped = text.lstrip('﻿').lstrip()
	if stripped[:1] in ('{', '['):
		try:
			return json.loads(stripped)   # FIX (Review 1 HIGH): stripped, not text
		except json.JSONDecodeError:      # FIX (Review 1 LOW): narrowed except
			pass
	return yaml.load(text, Loader=_TDXN_BaseLoader)


TDXN_VERSION = '2.2'  # was '2.1'; 2.1 was '2.0'; 2.0 was '1.5'
# 2.1 widened readOnly/help/enable/enableExpr/default/min/max/clamp*/norm*
# from scalar to scalar-or-per-component-list. New KEYS need no bump (readers
# ignore unknown fields), but a widened TYPE does: a pre-2.1 reader treats a
# truthy list as True and forces the whole tuplet (2026-09-04). The bump makes
# those builds log 'newer than this build' instead of failing silently.
# 2.2: tdn_ref/tox_ref entries carry no custom_pars (6.2.71), so a pre-6.2.71
# reader builds a nested COMP's children before its custom pars exist and an
# extension reading them in __init__ fails; the bump makes it say so.

# --- Format identity (v6.1.0: TDXN -> TDXN) -------------------------------
# The format is "TDXN" (TouchDesigner eXternal Network). Only a FIRST
# externalization mints .tdxn; an operator whose tracked file is already
# .tdn keeps writing .tdn forever. Resolution is table-driven
# (EmbodyExt._getStrategyFilePath), so nothing re-derives a suffix on read
# and legacy files need no compat path. Readers accept BOTH suffixes and
# BOTH format tokens, permanently.
#
# NOT derived from these -- frozen 'tdn' identity/wire values, forever:
#   externalizations `strategy` token, par.Tdxntag default, the diff=tdxn
#   .gitattributes value (inert since the driver was retired), the
#   `tdn_ref` key, the _embody_tdn envelope marker, the MCP tool names,
#   and all 25 Tdn*/*tdn* parameter NAMES.
#   Every one is PERSISTED somewhere Embody does not own and cannot
#   rewrite: rows in a committed .tsv, tags/pars baked into saved .toe
#   files, a value in the user's .gitattributes, a key INSIDE
#   committed .tdxn files, a clipboard payload crossing machines and
#   versions. Changing any of them orphans that data.
#   NOT on this list (v6.1.6): the backup directory. It was frozen here by
#   mistake -- regenerable scratch persisted nowhere, named by one literal,
#   and safe to delete by our own docs. It is now _BACKUP_DIR
#   ('.embody_backup'), format-neutral because it holds .tdn.bak and
#   .tdxn.bak simultaneously and always will.
#   See docs/tdxn/specification.md.
TDXN_FILE_SUFFIX = '.tdxn'
TDXN_FILE_SUFFIXES = ('.tdxn', '.tdn')
TDXN_FORMAT = 'tdxn'
TDXN_ACCEPTED_FORMATS = frozenset({'tdxn', 'tdn'})

# The externalizations `strategy` CELL value. User-facing (the column is
# documented and the manager shows it), so it reads 'tdxn'. The internal
# wire value passed between ~60 call sites stays 'tdn' -- read rows
# through EmbodyExt._rowStrategy, which normalizes both.
TDXN_STRATEGY_CELL = 'tdxn'


def normalized_strategy(value) -> str:
    """A stored `strategy` cell mapped onto the internal wire value.

    The cell is user-facing and reads 'tdxn'; the code passes 'tdn'.
    Compare through this, never against the raw cell, or a row written by
    the current build stops matching and its COMP drops out of the
    lifecycle silently.
    """
    v = str(value or '').strip().lower()
    return 'tdn' if v == TDXN_STRATEGY_CELL else v


def is_tdxn_network_file(path) -> bool:
	"""True when `path` names a TDXN network file -- either suffix."""
	return Path(path).suffix.lower() in TDXN_FILE_SUFFIXES


# Parameters to always skip (Embody-managed or internal). Enable External
# .tox, Reload Custom Parameters and Save Backup are NOT here: they are
# authored toggles, and skipping them rebuilt every one at ON (issue #209).
# Nor is External .tox: on a COMP Embody does not track it is the author's
# own link (_exportBuiltinParams leaves out the one Embody manages).
SKIP_PARAMS = {
	'reloadtox',
	'savecustom',
	'pageindex',  # UI state (visible parameter page tab), not config
}

# Built-in pars the defaults catalog never records (CatalogManagerExt
# _SKIP_PARAMS), so _creationState probes their creation value: a Button COMP
# is created with Enable External .tox OFF while the par default reads True.
_PROBED_CREATION_PARS = ('enableexternaltox', 'reloadcustom', 'savebackup')

# Embody's About-page metadata stamp -- excluded from export, rebuilt from
# externalizations.tsv at import. The Embody COMP's own larger About page
# stays; only its churning values are omitted (_TDXN_VALUE_OMIT_PARS, A-50).
_EMBODY_ABOUT_PARS = {'Build': 'Int', 'Date': 'Str', 'Touchbuild': 'Str'}

# Action styles hold no constant state, but an expression or bind on one is
# authored wiring (a Timer CHOP started by an expression) and round-trips.
ACTION_STYLES = frozenset({'Pulse', 'Momentary'})

# Built-in parameter styles with nothing to export at all
SKIP_BUILTIN_STYLES = {'Header'}

# Parameters to skip on palette clones -- TD plumbing that interferes
# with parameter round-tripping. The clone expression causes TD to
# override user-set values (like buttontype) on rebuild.
_PALETTE_CLONE_SKIP_PARAMS = {'clone', 'enablecloning'}

# Suffix patterns for multi-component parameter groups
STYLE_SUFFIXES = {
	'XY': ['x', 'y'],
	'XYZ': ['x', 'y', 'z'],
	'XYZW': ['x', 'y', 'z', 'w'],
	'WH': ['w', 'h'],
	'UV': ['u', 'v'],
	'UVW': ['u', 'v', 'w'],
	'RGB': ['r', 'g', 'b'],
	'RGBA': ['r', 'g', 'b', 'a'],
}

# Map parameter style to Page.append* method name
STYLE_APPEND_MAP = {
	'Float': 'appendFloat',
	'Int': 'appendInt',
	'Str': 'appendStr',
	'Menu': 'appendMenu',
	'StrMenu': 'appendStrMenu',
	'Toggle': 'appendToggle',
	'Pulse': 'appendPulse',
	'Momentary': 'appendMomentary',
	'Header': 'appendHeader',
	'OP': 'appendOP',
	'COMP': 'appendCOMP',
	'TOP': 'appendTOP',
	'TOPMulti': 'appendTOPMulti',
	'CHOP': 'appendCHOP',
	'SOP': 'appendSOP',
	'DAT': 'appendDAT',
	'MAT': 'appendMAT',
	'POP': 'appendPOP',
	'Object': 'appendObject',
	'PanelCOMP': 'appendPanelCOMP',
	'XY': 'appendXY',
	'XYZ': 'appendXYZ',
	'XYZW': 'appendXYZW',
	'WH': 'appendWH',
	'UV': 'appendUV',
	'UVW': 'appendUVW',
	'RGB': 'appendRGB',
	'RGBA': 'appendRGBA',
	'File': 'appendFile',
	'FileSave': 'appendFileSave',
	'Folder': 'appendFolder',
	'Python': 'appendPython',
	'Sequence': 'appendSequence',
}

# Default flag values -- only export flags that differ
DEFAULT_FLAGS = {
	'bypass': False,
	'lock': False,
	'display': False,
	'render': False,
	'viewer': False,
	'expose': True,
	'allowCooking': True,
	# Authored, not runtime: a clone-immune COMP survives a clone re-sync.
	'cloneImmune': False,
	# Authored display/clone flags, absent from this table until 2026-09-04:
	# each round-tripped as its default and was silently lost (found by
	# differential round-trip probe 2026-09-04).
	'componentCloneImmune': False,
	'showCustomOnly': False,
	'showDocked': True,
	# Absent until issue #209 round 3: a CHOP's or DAT's export flag (every
	# parameter it drove came back a constant), a SOP's or POP's template
	# and compare, an object's pickable, and the expression language.
	# test_tdxn_roundtrip_fidelity holds the census.
	'export': False,
	'template': False,
	'compare': False,
	'pickable': False,
	'python': True,
}

# DEFAULT_FLAGS entries TD does not let every operator carry. allowCooking
# reads True on any OP but only a COMP may disable it (OP_Class);
# componentCloneImmune is COMP_Class-only. Every other entry is gated by a
# plain hasattr, so a new flag needs no case here.
COMP_ONLY_FLAGS = frozenset({'allowCooking', 'componentCloneImmune'})


def _flagApplies(target: 'OP', flag_name: str) -> bool:
	"""Whether a DEFAULT_FLAGS entry is readable/settable on this operator."""
	if flag_name in COMP_ONLY_FLAGS and not target.isCOMP:
		return False
	try:
		return hasattr(target, flag_name)
	except Exception as e:
		# Fails closed: the flag is skipped on BOTH export and import, so say
		# so rather than letting an operator's flags vanish silently.
		debug(f'TDXN: flag probe for {flag_name} raised on '
			  f'{getattr(target, "path", target)}: {e}')
		return False

DEFAULT_NODE_SIZE = (200, 100)

# Issue #86: Embot's live parts (annotateCOMPs with this prefix) must never
# reach a .tdn. Both walks skip annotate ops, so every annotation goes
# through _exportAnnotations -- where this filter lives, covering every
# export path incl. the project-wide snapshot. Carve-out: the SHIPPED
# embot_template is a real asset in Embody.tdn -- filtering it would force a
# ~1s rebuild per fresh open. Cost: a user annotation named envoy_bot_*
# outside the template is omitted.
# Mirrored literals from envoy_viz (_VIZ_BOT_PREFIX/_VIZ_TEMPLATE_COMP) on
# purpose: TDXNExt must not import the viz DAT (Envoy is optional). Drift is
# silent; test_viz_bot_constants_match_the_tdn_exporter fails loudly.
VIZ_BOT_ANNOTATION_PREFIX = 'envoy_bot_'
VIZ_BOT_TEMPLATE_COMP = 'embot_template'

# System/internal paths to exclude from export
SYSTEM_PATHS = ('/local', '/sys', '/perform', '/ui')

# Storage keys to skip during TDXN export (runtime/transient state)
# TDStoreTools containers (a StorageManager's DependDict) ride in ONE reserved
# storage key, each wrapped {$type: DependDict, $value: {...}}. Never as their
# own entries: a reader that predates this turns an unknown $type into a plain
# dict under the StorageManager's key, and the extension adopts it. Inside
# `storage` so the Collection scanner and safe import already cover it.
_DEPEND_KEY = '$depend'
_DEPEND_TYPES = ('DependDict', 'DependList', 'DependSet')
# tdu value types a storage value may be, by the components each is rebuilt
# from (its constructor's argument order); unrelated classes, no common base
_TDU_VECTOR_KINDS = (('Vector', 'xyz'), ('Position', 'xyz'),
					 ('Quaternion', 'xyzw'), ('Color', 'rgba'))


def _pathFrom(owner, target) -> str:
	"""target's path as owner.op() resolves it: '.', './child', '../sib'.
	Not OP.relativePath, which answers a sibling from owner's parent and
	a child from owner itself."""
	a = [p for p in owner.path.split('/') if p]
	b = [p for p in target.path.split('/') if p]
	n = 0
	while n < min(len(a), len(b)) and a[n] == b[n]:
		n += 1
	ups = len(a) - n
	return '/'.join((['..'] * ups if ups else ['.']) + b[n:])

SKIP_STORAGE_KEYS = {
	'_tdn_stripped_paths', '_tdn_restore_extras', '_tdn_pane_restore',
	'_git_root',
	# Live server flags -- 'claudius_running' is the exact counterpart of
	# 'envoy_running' and was simply missed; both describe a server running
	# in THIS session and are meaningless (actively misleading) on disk.
	'envoy_running', 'envoy_shutdown_event', 'claudius_running',
	'expanded_paths', 'expand_order', 'git_status', 'manage_file_path',
	'visible_count', 'hover',
	# TDXN dirty-detection baselines -- runtime-only, storage-backed so they
	# survive extension reinit; must never serialize into a .tdn.
	'_tdn_fingerprints',
	# Runtime dirty flags (2026-08-20) -- same contract as the
	# fingerprints: storage-backed for reinit survival, never on disk.
	'_dirty_states',
	# Recovery/restore markers live on the COMP shell, never in the .tdn:
	# a serialized _tdn_rel_path makes every pasted copy claim the
	# original's file; a serialized _pending_tdn_restore is a destructive
	# one-way import ratchet (review blocker, 2026-08-12).
	'_tdn_rel_path', '_pending_tox_restore', '_pending_tdn_restore',
	# Save-window dialog guard. project.save() stores this True for the
	# duration of the save, and the TDXN strip/export runs INSIDE that window
	# -- so without this exclusion every save bakes _suppress_dialogs: true
	# into Embody.tdn, and a TDXN restore would then suppress dialogs for the
	# whole session (observed on the v6.0.140 save, caught pre-commit).
	'_suppress_dialogs',
	# Per-session lifecycle flags. init() clears these on open so a release
	# .tox never ships mid-lifecycle state; serializing them defeats that
	# and, because the IMPORT side restores every key unconditionally, a
	# single leaked value then ratchets back on every export forever.
	'_init_complete', '_start_in_progress', '_release_hook_active',
	'_tdn_restore_failures',
	# Test-runner bookkeeping. A TDXN export landing mid-run captured these
	# (the runner stores them for the duration of a run and restores after),
	# so they reached committed .tdn files.
	'_test_saved_filecleanup', '_test_saved_toxdropexpr',
	'_test_saved_status',
	# Seeded auto-answers for headless dialogs. The WORST of this family to
	# serialize: restoring it in a user's project would silently auto-answer
	# real modals (including the Uninstall confirm) on load. Caught in a
	# mid-run export on 2026-07-27, alongside _test_saved_status.
	'_smoke_test_responses',
	'test_results', 'cp_summary',
	# Run-active stamp for the test runner (op.unit_tests). Storage-backed so
	# the dialog-suppression guard survives a mid-run extension reinit; it is
	# wall-clock state that must never reach disk.
	'_test_run_active',
	# Which background job (or sync caller) owns the current test run --
	# lets an orphaned completion poll detect it was superseded instead of
	# filing the wrong run's summary. Session-transient by definition.
	'_test_run_owner',
	# Loop generation counters (bumped per reinit so a prior instance's
	# pending run() tick retires itself) -- meaningless on disk, and they
	# rewrote committed .tdn lines on every export (pure diff churn).
	'_watchdog_gen', '_clip_watch_gen', '_shortcut_rec_gen', '_convoy_gen',
	# Transient UI/interaction state -- classified as runtime by
	# EmbodyExt._STORAGE_SKIP_KEYS but previously absent here, so it
	# serialized anyway (a held button could bake `pressed: true` and the
	# next reconstruct would restore a permanently-depressed control).
	'pressed', '_tip_trace',
}
_SYSTEM_PATH_PREFIXES = tuple(p + '/' for p in SYSTEM_PATHS)

# --- Locked non-DAT content (issue #108) ------------------------------------
# A lock freezes cooked data the .tdxn cannot store (DATs round-trip via
# dat_content). POP probed 2025.33230: a locked nullPOP kept 400 points
# while its grid grew to 625, and a .tox round-trip kept them.
_LOCKED_DATA_FAMILIES = ('TOP', 'CHOP', 'SOP', 'POP')
# 'recooks' = unlocking THIS op alone yields output after a rebuild. No
# label promises the frozen snapshot back (docs.derivative.ca/Lock_Flag).
# Ordered most-at-risk first.
_LOCKED_STATE_ORDER = {'none': 0, 'unknown': 1, 'recooks': 2}
_LOCKED_SOURCE_LABELS = {
	'recooks': ('re-cooks if unlocked (the frozen snapshot is replaced, '
				'not restored)'),
	'none': 'NO SOURCE (unlocking leaves it empty)',
	'unknown': 'source not traced (treat as no source)',
}
_LOCKED_LOSS_TEXT = {
	'export': ('The .toe keeps the frozen data; it is lost only when {what} '
			   'is rebuilt from its .tdxn (Roundtrip mode, import_network '
			   'clear_first, crash recovery, a checkout without the .toe).'),
	'roundtrip': ('Roundtrip mode rebuilds {what} from its .tdxn on the next '
				  'save, so the frozen data is lost then.'),
	'reopen': ('Roundtrip reconstruction rebuilds {what} from its .tdxn on '
			   'the next open, so the frozen data is lost then.'),
}
_LOCKED_LOSS_SHORT = {
	'export': ('the .toe keeps the frozen data until this COMP is rebuilt '
			   'from its .tdxn'),
	'roundtrip': ('Roundtrip mode rebuilds this COMP from its .tdxn on the '
				  'next save and loses the frozen data'),
	'reopen': ('Roundtrip reconstruction rebuilds this COMP from its .tdxn '
			   'on the next open and loses the frozen data'),
}
# Every CHOP's Auto Export Root points at its parent by default (probed
# 2025.33230): context, not a data source.
_LOCKED_REF_PAR_SKIP = frozenset({'autoexportroot'})
_LOCKED_CLASSIFY_BUDGET_S = 0.030  # per scan; findings left read 'unknown'
# ui.messageBox cannot scroll: taller than ~35 lines at 70 chars pushes its
# buttons off-screen (the _MAX_TOXDROP_LISTED failure class).
_LOCKED_DIALOG_MAX_LINES = 35
_LOCKED_DIALOG_ROWS = 10
_LOCKED_COMBINED_ROWS = 12
_LOCKED_TARGETS_SHOWN = 4
_LOCKED_SWITCH_BUTTON = 2  # 0 OK and 1 "Don't show again" stay fixed
_LOCKED_SWITCH_DELAY_FRAMES = 5
_LOCKED_SWITCH_REARM_FRAMES = 30
_LOCKED_SWITCH_MAX_ATTEMPTS = 10


# =============================================================================
# C1 clipboard envelope (_embody_tdn) -- byte-parity with
# platform/packages/contracts/envelope.ts. Module-level so it stays headless
# unit-testable (import TDXNExt; TDXNExt.tdn_sha256(...)) and so the class methods
# below can call it directly. Trusted own-network Copy/Paste is the only thing
# that needs it; the untrusted community layer lives in CollectionExt.
# =============================================================================
# Parsed-document cache for _read_existing_tdxn, keyed by path; validated
# by (mtime_ns, size) on every hit. Bounded so a long session cannot grow it.
_EXISTING_TDXN_CACHE = {}
_EXISTING_TDXN_CACHE_MAX = 512

EMBODY_TDXN_MARKER = "_embody_tdn"
EMBODY_TDXN_VERSION = 1
ENVELOPE_SOURCES = ("embody", "embody.tools")


def is_embody_tdxn_envelope(value) -> bool:
	if not isinstance(value, dict):
		return False
	marker = value.get(EMBODY_TDXN_MARKER)
	return (type(marker) is type(EMBODY_TDXN_VERSION)
			and marker == EMBODY_TDXN_VERSION
			and value.get("source") in ENVELOPE_SOURCES
			and isinstance(value.get("sha256"), str)
			and isinstance(value.get("tdn"), dict))


def _js_number(value) -> str:
	"""Format a number the way JavaScript's JSON.stringify does.

	The clipboard payload crosses the wire as JSON text and the web side
	hashes the PARSED value, which cannot tell 1.0 from 1 -- so Python's
	repr rules (`1.0`, `-0.0`, `1e+16`) could never agree with it (TDXN
	review 2026-08-30: six value classes hashed differently). Both sides now
	use Number::toString semantics: integral values print as integers below
	1e21, fixed notation for 1e-7 <= |x| < 1e21, exponent `d.ddde+N`
	otherwise, with the shortest round-trip digits. NaN/Infinity are
	refused on both sides.
	"""
	if isinstance(value, bool):
		return 'true' if value else 'false'
	if isinstance(value, int):
		return str(value)
	x = float(value)
	if math.isnan(x) or math.isinf(x):
		raise ValueError('TDXN payload cannot contain non-finite numbers')
	if x == 0:
		return '0'
	if x == int(x) and abs(x) < 1e21:
		return str(int(x))
	from decimal import Decimal
	d = Decimal(repr(abs(x)))
	sign = '-' if x < 0 else ''
	digits, exp = d.as_tuple().digits, d.as_tuple().exponent
	s = ''.join(str(i) for i in digits).rstrip('0') or '0'
	exp += len(digits) - len(s)
	k = len(s)
	n = k + exp
	if k <= n <= 21:
		return sign + s + '0' * (n - k)
	if 0 < n <= 21:
		return sign + s[:n] + '.' + s[n:]
	if -6 < n <= 0:
		return sign + '0.' + '0' * (-n) + s
	e = n - 1
	mant = s[0] + ('.' + s[1:] if k > 1 else '')
	return sign + mant + 'e' + ('+' if e > 0 else '-') + str(abs(e))


def _canonical_json(value) -> str:
	"""Compact JSON with keys in code-point order and JS number text."""
	if value is None:
		return 'null'
	if isinstance(value, (bool, int, float)):
		return _js_number(value)
	if isinstance(value, str):
		return json.dumps(value, ensure_ascii=False)
	if isinstance(value, (list, tuple)):
		return '[' + ','.join(_canonical_json(v) for v in value) + ']'
	if isinstance(value, dict):
		# Python compares str by code point; the TS side sorts by code
		# point too (not UTF-16 units), so astral keys order the same.
		parts = []
		for k, v in sorted(value.items(), key=lambda kv: str(kv[0])):
			parts.append(json.dumps(str(k), ensure_ascii=False) + ':' + _canonical_json(v))
		return '{' + ','.join(parts) + '}'
	raise TypeError(f'TDXN payload cannot contain {type(value).__name__}')


def canonical_tdn_bytes(tdn: dict) -> bytes:
	"""Canonical JSON bytes used for TDXN hashing (must match the TS side).

	Rules (contract C1): keys sorted by Unicode code point, separators
	`,`/`:`, non-ASCII emitted raw, numbers per JavaScript Number::toString
	(see _js_number), NaN/Infinity refused. platform/packages/contracts/
	fixtures/canonical_cases.json pins both implementations to the same
	strings.
	"""
	return _canonical_json(tdn).encode("utf-8")


def tdn_sha256(tdn: dict) -> str:
	return hashlib.sha256(canonical_tdn_bytes(tdn)).hexdigest()


def wrap_tdxn(tdn: dict, source: str, slug=None, version=None) -> dict:
	if source not in ENVELOPE_SOURCES:
		raise ValueError("Invalid envelope source: %s" % source)
	# copy_id: a fresh per-copy nonce (NOT part of the sha256, ignored by every
	# validator) so each Copy is a distinct clipboard payload -- this is what lets
	# the clipboard watcher re-prompt on a re-copy. Mirrors the web side.
	env = {EMBODY_TDXN_MARKER: EMBODY_TDXN_VERSION, "source": source,
		   "copy_id": os.urandom(8).hex(),
		   "sha256": tdn_sha256(tdn), "tdn": tdn}
	if slug is not None:
		env["slug"] = slug
	if version is not None:
		env["version"] = version
	return env


def to_clipboard_str(envelope: dict) -> str:
	# Pretty-printed so a pasted envelope is human-readable. Indentation does
	# NOT affect integrity: the sha256 is computed over canonical_tdn_bytes(tdn)
	# (sorted keys, no spaces), and unwrap_clipboard parses with json.loads
	# (whitespace-insensitive), so round-trips and web byte-parity are preserved.
	return json.dumps(envelope, ensure_ascii=False, indent=2)


def unwrap_clipboard(text: str):
	try:
		value = json.loads(text)
	except Exception:
		return None
	return value if is_embody_tdxn_envelope(value) else None


def verify_envelope_integrity(envelope: dict) -> bool:
	try:
		return tdn_sha256(envelope["tdn"]) == envelope["sha256"]
	except Exception:
		return False


def resolve_tdxn_name(tdn, slug=None):
	"""Best name for a network being pasted from a TDXN: the `network_path`
	basename (a required field, so always present except for a whole-project
	"/" export) -> envelope `slug` -> None. The caller sanitizes the result
	with tdu.validName and supplies its own final fallback. Pure (no TD state)
	so it stays headless unit-testable.
	"""
	if isinstance(tdn, dict):
		path = (tdn.get("network_path") or "").rstrip("/")
		if path:
			base = path.split("/")[-1]
			if base:
				return base
	if slug:
		return str(slug)
	return None


class TDXNExt:
	"""Extension for exporting/importing TouchDesigner networks as .tdxn (YAML v2.0)."""

	# The tag strings TDXN shipped under before the TDXN rename. Every
	# READER accepts these forever (see tdxnTags / tdxnExcludeTags): the
	# literal string lives on operators inside networks we do not own, so
	# dropping it would make a user's tagged COMPs read as untagged --
	# silently out of the lifecycle, no error anywhere. Writers only ever
	# use the configured parameter value.
	_LEGACY_TDXN_TAG = 'tdn'
	_LEGACY_TDXN_EXCLUDE_TAG = 'tdn_exclude'
	_TDXN_TAG = 'tdxn'
	_TDXN_EXCLUDE_TAG = 'tdxn_exclude'

	def __init__(self, ownerComp: 'COMP') -> None:
		self.ownerComp: 'COMP' = ownerComp
		self._export_state: Optional[dict[str, Any]] = None
		# Per-OPType caches for export performance.
		# Built-in parameter defaults and exportable names are stable per type,
		# so we cache them to avoid repeated Python-to-C++ bridge calls.
		self._defaults_cache: dict[str, dict[str, Any]] = {}
		# {op_type: {par_name: is_action}} -- see ACTION_STYLES.
		self._exportable_cache: dict[str, dict[str, bool]] = {}
		# every name classified for a type, exportable or not
		self._seen_pars_cache: dict[str, set] = {}
		self._seq_default_blocks_cache: dict[tuple[str, str], int] = {}
		# (op_type, seq_name, n) -> block par values of a new operator with
		# that sequence at n blocks; op_type -> its built-in sequence names
		# (_freshBlockValues). Creation constants, kept for the session.
		self._seq_fresh_cache: dict[tuple[str, str, int], Optional[dict]] = {}
		self._seq_builtin_names: dict[str, frozenset] = {}
		# {op path: [(par name, value)]} an import could not apply because
		# the operator has no such parameter; None outside an import
		self._unapplied: Optional[dict] = None
		# paths of the CHOPs an import has to bind again (rearmExports);
		# None outside an import
		self._exporters: Optional[list] = None
		# {(op id, parameter): mode} of what an import's file set, so a
		# mode set over an export is put back (rearmExports)
		self._file_modes: Optional[dict] = None
		# wires an import could not make yet (_wireLate)
		self._late_wires: Optional[list] = None
		# {path, type, error} of each operator an import could not create
		self._notCreated: Optional[list] = None
		# (storage key, type name) already warned as unwritable this session
		self._storage_skip_warned: set = set()
		# tagged COMPs with no row already named as written inline
		self._untracked_warned: set = set()
		# the table's own-file rows, while _frozenOwnFiles holds them
		self._own_files: Optional[dict] = None
		# (op_path, par_name) pairs already warned about bad tdn_omit
		# tags; cleared per export so a standing typo warns once per run.
		self._omit_warned: set = set()
		# Absolute-OP-reference repair scope (see _relativeOPValue): the
		# export root, and (source network_path, dest COMP) for an import.
		self._export_root_path: Optional[str] = None
		self._import_rebase: Optional[tuple] = None
		# Palette clones whose unanswered prompt (outside a save) already
		# WARNed; repeats log at DEBUG. Cleared per save (issue #109).
		self._palette_unanswered_warned: set = set()
		# Clones left unanswered inside a save window; the save logs them as
		# ONE WARNING (flushPaletteUnanswered, issue #109 review).
		self._palette_unanswered_pending: list = []
		# (path, level) of dropped duplicate companions already logged: the
		# drop runs on every export, read_tdxn and checkpoint (issue #109).
		self._companion_drop_logged: set = set()
		# Divergent defaults: params where TD's p.default lies (differs
		# from the actual creation value). Loaded lazily from the
		# divergent_defaults tableDAT inside the Embody COMP.
		self._divergent_defaults: dict[str, dict[str, Any]] = {}
		self._divergent_loaded: bool = False
		# On-the-fly fallback cache for unknown TD builds.
		self._runtime_creation_cache: dict[str, dict[str, Any]] = {}
		# Per-OPType creation state (_creationState). Deliberately NOT
		# cleared per export: creation state is stable for a TD session.
		self._creation_state_cache: dict[str, dict[str, Any]] = {}
		# OPTypes whose probe raised: retried at the next export
		self._creation_probe_failed: set = set()
		self._creation_probe_retried: set = set()
		# (host path, dock path, host par names, spoken) for each DAT TD
		# docked to an operator this import created (_noteSpawnedDocks)
		self._spawned_docks: list = []
		# the Embody version that wrote the file being imported, () for a
		# hand-written one (_writtenBy)
		self._import_writer: tuple = ()
		self._scan_workspace: Optional['COMP'] = None
		# a new annotation's state (_annotationCreation): None until
		# probed, {} when the probe failed (retried at the next export)
		self._annotation_creation: Optional[dict] = None
		# master path -> relative paths of its children, for one export
		self._clone_children_cache: dict = {}
		# Palette component catalog: {name: {'type': op_type, 'min_children': N}}.
		# Populated by CatalogManagerExt after palette scan completes.
		# Used by _isPaletteClone() as the primary detection method.
		self._palette_catalog: dict[str, dict] = {}
		# {host type: default text of its docked compute DAT}, read lazily
		# for boilerplate omission (see _defaultComputeShaderText).
		self._default_compute_text: dict = {}
		# Locked-content warning batching: None = inactive (each export
		# shows its own dialog); a list = a batch sweep is collecting
		# findings for ONE combined dialog (see beginLockedWarnBatch /
		# flushLockedWarnBatch). Prevents one-modal-per-COMP popup storms
		# during full-project externalization.
		self._locked_warn_batch: Optional[list] = None
		# Session-scoped "Don't show again" fallback for .toes saved
		# before the Tdxnlockedwarn parameter existed. Reset on reinit.
		self._locked_warn_quiet: bool = False
		# >0 inside suppressLockedDialogs (MCP exports, auto-externalize,
		# Switch to TOX, a Perform Mode bail): the locked-content dialog
		# then logs only (issue #108).
		self._locked_dialog_suppress: int = 0
		# Clipboard auto-paste watcher: prompt ONCE when a new _embody_tdn
		# envelope appears on the OS clipboard. No keyboard shortcut -- TD's
		# native Cmd/Ctrl+V paste cannot be suppressed, so a paste key always
		# double-fires TD's own operator-clipboard paste. Generation-guarded
		# run()-loop, re-armed on every reinit (stale loops self-terminate).
		self._clip_last_sig = None
		try:
			self._armClipboardWatch()
		except Exception:
			pass

	# =========================================================================
	# TDXN SERIALIZATION (YAML v2.0) -- exposed for cross-extension access via
	# parent.Embody.ext.TDXN.tdxn_dump / parent.Embody.ext.TDXN.tdxn_load.
	# Internal callers use the module-level funcs directly.
	# =========================================================================

	tdxn_dump = staticmethod(tdxn_dump)
	tdxn_load = staticmethod(tdxn_load)
	is_tdxn_network_file = staticmethod(is_tdxn_network_file)

	# Format identity, mirrored so EmbodyExt can read it as
	# self.my.ext.TDXN._FILE_SUFFIX. Distinct attribute names, not the
	# `X = X` class-body idiom, which reads like a typo.
	_FILE_SUFFIX = TDXN_FILE_SUFFIX
	_FILE_SUFFIXES = TDXN_FILE_SUFFIXES

	# =========================================================================
	# CRASH SAFETY -- atomic writes, backup rotation, validation
	# =========================================================================

	# Backup dir name, renamed from '.tdn_backup' (v6.1.6). Two constraints
	# fixed this shape:
	#   - No format token: the dir holds .tdn.bak AND .tdxn.bak forever (a
	#     COMP externalized before v6.1.0 keeps writing .tdn), so 'tdn'/
	#     'tdxn' in the name is a lie about half the contents.
	#   - NOT nested inside .embody/: Uninstall deletes that dir wholesale
	#     (embody_admin.compute_uninstall_plan) and its ignore entry has an
	#     interior slash, so git anchors it to the git root -- a .toe in a
	#     repo subfolder would leave backups untracked AND inside a plain
	#     `git clean -fd`'s reach (issue #85 class, verified with
	#     git check-ignore). A slash-free name at project.folder matches at
	#     any depth and stays outside the uninstall blast radius.
	# Root is project.folder, never _findProjectRoot(): that resolver is
	# steerable by the Aiprojectroot par and self-heals to a DIFFERENT dir
	# on a missing custom drive -- a recovery store whose location a
	# preference can move is not a recovery store.
	_BACKUP_DIR = '.embody_backup'
	_LEGACY_BACKUP_DIR = '.tdn_backup'

	@staticmethod
	def _get_backup_path(tdxn_path: str, backup_root: str,
						 suffix: str = '.bak', legacy: bool = False) -> Path:
		"""Compute backup path for a network file (.tdxn or .tdn).

		Mirrors the relative directory structure under
		{backup_root}/.embody_backup/. `backup_root` MUST be the same root
		the mirror is measured from -- basing the dir on one root and the
		relative path on another drops the intervening segment and lets two
		sibling projects in one repo overwrite each other's copies.

		legacy=True returns the pre-v6.1.6 .tdn_backup/ location. Writes
		never use it; _find_existing_backup reads it so a project that
		upgraded mid-life keeps its recovery net.

		Example:
			tdxn_path:    /proj/embody/Foo/bar.tdxn
			backup_root: /proj
			result:      /proj/.embody_backup/embody/Foo/bar.tdxn.bak
		"""
		tdn = Path(tdxn_path)
		proj = Path(backup_root)
		try:
			rel = tdn.relative_to(proj)
		except ValueError:
			# tdxn_path not under backup_root -- fall back to flat name
			rel = Path(tdn.name)
		backup_dir = proj / (TDXNExt._LEGACY_BACKUP_DIR if legacy
							 else TDXNExt._BACKUP_DIR)
		return backup_dir / (str(rel) + suffix)

	@staticmethod
	def _backup_candidates(tdxn_path: str, backup_root: str,
						   legacy_only: bool = False) -> list:
		"""Every path a backup of this network file could occupy.

		THREE axes vary, because each one has silently orphaned copies:
		  - directory: current .embody_backup/ and legacy .tdn_backup/
		  - generation: .bak and .bak2
		  - network suffix: MigrateToTDXN renames foo.tdn -> foo.tdxn on
		    disk WITHOUT touching backups, so a migrated COMP's only copies
		    are still named foo.tdn.bak. Confirmed in the wild: one backup
		    dir holding Embody.tdn.bak beside guard_victim.tdxn.bak.
		"""
		src = Path(tdxn_path)
		names = [str(src)]
		for suffix in TDXN_FILE_SUFFIXES:
			alt = str(src.with_suffix(suffix))
			if alt not in names:
				names.append(alt)
		dirs = (True,) if legacy_only else (False, True)
		return [TDXNExt._get_backup_path(name, backup_root, gen, legacy)
				for name in names
				for legacy in dirs
				for gen in ('.bak', '.bak2')]

	@staticmethod
	def _find_existing_backup(tdxn_path: str,
							  backup_root: str) -> Optional[Path]:
		"""Newest VALID backup of a network file, or None.

		Switch-forward + dual-read: rotation only ever writes
		.embody_backup/, and a legacy .tdn_backup/ is read for any file
		whose copies were not superseded there yet (see _rotate_backups).

		Selected by MTIME, never by probe order. shutil.copy2 preserves the
		source mtime, so a backup's mtime IS the generation timestamp of
		the content inside it -- and a fixed order is wrong the moment a
		pre-v6.1.6 Embody (a downgrade, a mixed-version fleet, two machines
		on one synced project folder) keeps rotating into the legacy dir
		while the current one sits frozen. Handing back the stale copy is
		not a near-miss: both consumers feed it to
		ImportNetwork(clear_first=True).

		VALIDITY is checked, not just existence. Rotation copies with
		shutil.copy2, which is NOT atomic, so a crash or a full disk leaves
		a truncated .bak -- and existence-only selection would return it
		and stop, making .bak2 unreachable in exactly the case it exists
		for. Only runs on failure paths (a failed validation or a failed
		reconstruct), so parsing a handful of candidates costs nothing on
		the save path.
		"""
		best = None
		best_mtime = None
		for p in TDXNExt._backup_candidates(tdxn_path, backup_root):
			try:
				if not p.is_file():
					continue
				if not TDXNExt._validate_tdxn_file(str(p)).get('valid'):
					continue
				mtime = p.stat().st_mtime
			except OSError:
				continue
			if best_mtime is None or mtime > best_mtime:
				best, best_mtime = p, mtime
		return best

	@staticmethod
	def _ensure_backup_dir_ignored(backup_root: str) -> None:
		"""Make the backup dir self-ignoring to git.

		TDXNExt writes backups unconditionally, but the managed .gitignore
		entry only lands when Envoy configures an AI client -- so an
		Envoy-off, Convoy-only, or declined-prompt install would accumulate
		untracked .bak files inside a plain `git clean -fd`'s reach (issue
		#85's shape, re-armed by the rename since those repos may already
		carry a hand-written .tdn_backup/ line). A one-line '*' beside the
		copies needs no git-root discovery, is idempotent, and covers the
		window before Envoy ever runs.
		"""
		marker = Path(backup_root) / TDXNExt._BACKUP_DIR / '.gitignore'
		try:
			if not marker.exists():
				marker.parent.mkdir(parents=True, exist_ok=True)
				marker.write_text('*\n', encoding='utf-8')
		except OSError:
			pass

	@staticmethod
	def _rotate_backups(tdxn_path: str, backup_root: str) -> None:
		"""Rotate backup copies before overwriting a network file.

		Keeps 2 generations: .bak (previous) and .bak2 (one before that).
		Uses shutil.copy2 (not rename) so the original stays in place
		until the atomic write replaces it.

		No-op if tdxn_path does not yet exist on disk (first export).
		"""
		src = Path(tdxn_path)
		if not src.is_file():
			return

		bak = TDXNExt._get_backup_path(tdxn_path, backup_root, '.bak')
		bak2 = TDXNExt._get_backup_path(tdxn_path, backup_root, '.bak2')

		# Rotate: .bak -> .bak2
		if bak.is_file():
			bak2.parent.mkdir(parents=True, exist_ok=True)
			shutil.copy2(str(bak), str(bak2))

		# Copy current -> .bak
		bak.parent.mkdir(parents=True, exist_ok=True)
		TDXNExt._ensure_backup_dir_ignored(backup_root)
		shutil.copy2(str(src), str(bak))

		# Retire THIS file's legacy copies, once its current-dir .bak is
		# actually in place. Per-file and post-success, so a valid backup
		# always exists -- none of the bulk-migration race this deliberately
		# avoids. Without it a downgrade to <= v6.1.5 reads a .tdn_backup
		# copy frozen at upgrade time and silently restores a stale network
		# over live work; with the copies gone that old code reports "no
		# backup available" and leaves the COMP alone, which is the safe
		# outcome. Current-dir copies under a pre-migration suffix are NOT
		# retired -- mtime selection can only pick one when it genuinely is
		# the newest.
		if not bak.is_file():
			return
		for stale in TDXNExt._backup_candidates(
				tdxn_path, backup_root, legacy_only=True):
			try:
				if stale.is_file():
					stale.unlink()
			except OSError:
				pass  # best effort -- a surviving legacy copy is not fatal

	@staticmethod
	def _atomic_write(filepath: str, content: str) -> None:
		"""Write content to filepath atomically using temp-file-then-rename.

		Guarantees that `filepath` always contains either the complete old
		content or the complete new content -- never a partial write.

		The temp file is created in the same directory as filepath to
		ensure os.replace() is atomic (same filesystem).
		"""
		target = Path(filepath)
		target.parent.mkdir(parents=True, exist_ok=True)
		tmp_fd = None
		tmp_path = None
		try:
			tmp_fd, tmp_path = tempfile.mkstemp(
				dir=str(target.parent), suffix='.tdn.tmp')
			# newline: os.fdopen defaults to newline=None, which translates
			# every line feed to os.linesep -- CRLF on Windows. .gitattributes
			# declares *.tdn eol=lf, so without this every re-export flipped a
			# committed .tdn to CRLF. Reads use universal newlines, so existing
			# CRLF files still parse -- no migration needed.
			with os.fdopen(tmp_fd, 'w', encoding='utf-8', newline='\n') as f:
				tmp_fd = None  # os.fdopen takes ownership of the fd
				f.write(content)
				f.flush()
				os.fsync(f.fileno())
			os.replace(tmp_path, filepath)
			tmp_path = None  # Rename succeeded -- no cleanup needed
		finally:
			if tmp_fd is not None:
				os.close(tmp_fd)
			if tmp_path is not None:
				try:
					os.unlink(tmp_path)
				except OSError:
					pass

	@staticmethod
	def _validate_tdxn_file(filepath: str) -> dict:
		"""Read back a .tdn file and verify it's valid.

		Returns {'valid': True} or {'valid': False, 'error': '...'}.
		"""
		try:
			text = Path(filepath).read_text(encoding='utf-8')
		except Exception as e:
			return {'valid': False, 'error': f'Read failed: {e}'}
		if not text:
			return {'valid': False, 'error': 'File is empty'}
		try:
			doc = tdxn_load(text)
		except Exception as e:
			return {'valid': False, 'error': f'Invalid TDXN: {e}'}
		if not isinstance(doc, dict):
			return {'valid': False, 'error': 'Root is not a JSON object'}
		# Allow-list, never a removed check: 'tdxn' (v6.1.0+) and legacy
		# 'tdn' both pass, anything else still fails. This is a POST-WRITE
		# self-check whose failure restores from .bak -- so it must move in
		# lockstep with the two writers below, or every save silently rolls
		# back.
		if doc.get('format') not in TDXN_ACCEPTED_FORMATS:
			return {'valid': False,
					'error': f'Missing or wrong format key: {doc.get("format")}'}
		if 'operators' not in doc:
			return {'valid': False, 'error': 'Missing operators key'}
		return {'valid': True}

	@staticmethod
	def _safe_write_tdxn(tdxn_path: str, content: str,
						backup_root: str) -> dict:
		"""Write a .tdn file with full crash safety.

		0. Skip the write entirely when the file already holds this network
		1. Rotate backups (.bak, .bak2), unless only format/version changed
		2. Atomic write (temp file + rename + fsync)
		3. Post-write validation (read back + TDXN parse)
		4. If validation fails, restore from the newest surviving backup (or,
		   when nothing rotated, put the previous file back)

		Returns {'success': True} or {'error': '...'}; a skipped no-op adds
		'skipped': True.
		"""
		# Step 0: no-op guard. EVERY .tdn write funnels through here, so one
		# check covers every caller. Without it an explicit save rewrites an
		# identical network with fresh header values, and the file reads
		# modified in `git status` over nothing. Equality ignores the volatile
		# header (_TDXN_VOLATILE_KEYS) but NOT format or version, so the
		# one-time tdn->tdxn convergence still writes. onProjectPreSave has
		# always done this; here it covers all paths.
		previous = None
		try:
			existing = TDXNExt._read_existing_tdxn(tdxn_path)
			if existing is not None:
				incoming = tdxn_load(content)
				if isinstance(incoming, dict) and TDXNExt._tdxn_content_equal(
						incoming, existing):
					return {'success': True, 'skipped': True}
				# same network under a new format/version (the one-time 2.2
				# sweep): rotating would push a real generation out of .bak2
				if isinstance(incoming, dict) and TDXNExt._tdxn_content_equal(
						incoming, existing, ignore=frozenset({'format', 'version'})):
					previous = Path(tdxn_path).read_text(encoding='utf-8')
		except Exception:
			# Never let the optimization block a real write.
			pass

		# Step 1: Backup rotation (only if file already exists)
		backup_error = None
		try:
			if previous is None:
				TDXNExt._rotate_backups(tdxn_path, backup_root)
		except Exception as e:
			# Rotation failure must not BLOCK the write (that write is still
			# atomic), but it must not be silent either -- this write ran
			# with no recovery net, which is the one thing this subsystem
			# exists to prevent. Rides back on the result instead of being
			# logged here: _safe_write_tdxn is reached from a WORKER thread
			# (ExportNetworkAsync), where debug()/self._log are forbidden.
			backup_error = str(e)

		# Step 2: Atomic write
		try:
			TDXNExt._atomic_write(tdxn_path, content)
		except Exception as e:
			return {'error': f'Atomic write failed: {e}',
					'backup_error': backup_error}

		# Step 3: Post-write validation
		validation = TDXNExt._validate_tdxn_file(tdxn_path)
		if validation.get('valid'):
			result = {'success': True}
			if backup_error:
				result['backup_error'] = backup_error
			return result

		# Step 4: Validation failed -- attempt restore from backup
		error_msg = validation.get('error', 'unknown')
		if previous is not None:
			# nothing rotated, so .bak is an older network: put the file back
			try:
				TDXNExt._atomic_write(tdxn_path, previous)
			except Exception as e:
				return {'error': f'Validation failed ({error_msg}) and putting '
								 f'the previous file back failed: {e}'}
			return {'error': f'Validation failed ({error_msg}), previous file '
							 f'put back'}
		bak = TDXNExt._find_existing_backup(tdxn_path, backup_root)
		if bak is not None:
			try:
				shutil.copy2(str(bak), tdxn_path)
				# Re-validate what actually landed. The candidate parsed
				# before the copy, but the copy itself can truncate (full
				# disk, killed mid-write) -- and reporting "restored from"
				# over a still-corrupt file is the worst outcome available:
				# it tells the caller recovery succeeded.
				recheck = TDXNExt._validate_tdxn_file(tdxn_path)
				if not recheck.get('valid'):
					return {'error': f'Validation failed ({error_msg}) and '
									 f'the restore from {bak} did not '
									 f'validate either '
									 f'({recheck.get("error", "unknown")})',
							'backup_error': backup_error}
				# Name the file restored FROM: the newest valid copy can be
				# an older generation, a pre-migration suffix, or the legacy
				# dir, and a silent revert to a stale network is its own
				# data loss.
				return {'error': f'Validation failed ({error_msg}), '
								 f'restored from {bak}',
						'restored_from': str(bak),
						'backup_error': backup_error}
			except Exception as restore_e:
				return {'error': f'Validation failed ({error_msg}) '
								 f'and backup restore failed: {restore_e}',
						'backup_error': backup_error}
		return {'error': f'Validation failed ({error_msg}), no backup available',
				'backup_error': backup_error}

	def _get_backup_path_instance(self, tdxn_path: str,
								  suffix: str = '.bak') -> Path:
		"""Instance wrapper for _get_backup_path, rooted at project.folder.

		MAIN THREAD ONLY -- reads the TD `project` global.

		Computes where the CURRENT .bak would go; does not check it exists.
		No shipped caller uses it (both rollback sites moved to the finder);
		kept because it is the natural probe when you want the write
		location rather than the newest recoverable copy.
		"""
		return TDXNExt._get_backup_path(tdxn_path, str(project.folder), suffix)

	def _find_existing_backup_instance(self, tdxn_path: str) -> Optional[Path]:
		"""Instance wrapper for _find_existing_backup (project.folder root).

		MAIN THREAD ONLY -- reads the TD `project` global.
		"""
		return TDXNExt._find_existing_backup(tdxn_path, str(project.folder))

	# =========================================================================
	# CONTENT COMPARISON
	# =========================================================================

	_TDXN_VOLATILE_KEYS = frozenset({
		'build', 'generator', 'td_build', 'exported_at',
		# source_file / exported_at are written only by untracked exports now
		# (_applyHeaderProvenance) and linger in older files; volatile so
		# neither side's presence counts as content. diff_tdn reuses this set
		# (_normalize_tdxn_for_compare).
		'source_file',
	})

	@staticmethod
	def _applyHeaderProvenance(tdn: dict) -> None:
		"""Pick the provenance fields a header carries, in place.

		Any export of a COMP with a build number keeps `build` and drops
		`source_file` and `exported_at` -- they changed on every write and
		were most of every .tdxn diff (issue #106). The export time still
		lives in the tsv `timestamp` and git; the source .toe name is simply
		no longer recorded. Exports of COMPs without a build (untracked or
		portable networks) keep both and omit `build` (never a noisy
		`build: null`). All three stay in _TDXN_VOLATILE_KEYS, so this never
		forces a rewrite: a file sheds the dropped keys on its next real
		change.
		"""
		if tdn.get('build') is None:
			tdn.pop('build', None)
		else:
			tdn.pop('source_file', None)
			tdn.pop('exported_at', None)

	@staticmethod
	def _tdxn_content_equal(new_tdxn: dict, existing_tdxn: dict,
							ignore: frozenset = frozenset()) -> bool:
		"""Compare two TDXN dicts ignoring volatile header metadata.

		Returns True if all non-volatile keys (operators, parameters,
		connections, annotations, custom_pars, options, etc.) are identical.
		`ignore` names further top-level keys to skip.
		"""
		skip = TDXNExt._TDXN_VOLATILE_KEYS | ignore
		for key in new_tdxn:
			if key in skip:
				continue
			if new_tdxn[key] != existing_tdxn.get(key):
				return False
		for key in existing_tdxn:
			if key in skip:
				continue
			if key not in new_tdxn:
				return False
		return True

	@staticmethod
	def _read_existing_tdxn(file_path: str) -> Optional[dict]:
		"""Read and parse an existing .tdn file from disk.

		Returns the parsed dict, or None if the file is missing, corrupt,
		or unreadable. Cached by (path, mtime_ns, size): parsing the
		existing file was 87% of a checkpoint's cost -- a no-op write
		parsed the document three times, ~220 ms at 500 ops against a
		~3 ms disk write (TDXN review 2026-08-30). A write changes mtime
		and size, so the cache misses exactly when it must. Callers get a
		deep copy: the cached document is never handed out for mutation.
		"""
		try:
			p = Path(file_path)
			if not p.is_file():
				return None
			st = p.stat()
			key = str(p)
			hit = _EXISTING_TDXN_CACHE.get(key)
			if hit is not None and hit[0] == (st.st_mtime_ns, st.st_size):
				return copy.deepcopy(hit[1])
			result = tdxn_load(p.read_text(encoding='utf-8'))
			# A valid .tdn is a mapping. YAML happily parses garbage like
			# 'not valid json {{{' into a scalar string (legacy JSON would have
			# raised), so reject any non-dict as corrupt/unreadable.
			if not isinstance(result, dict):
				return None
			if len(_EXISTING_TDXN_CACHE) >= _EXISTING_TDXN_CACHE_MAX:
				_EXISTING_TDXN_CACHE.clear()
			_EXISTING_TDXN_CACHE[key] = ((st.st_mtime_ns, st.st_size), copy.deepcopy(result))
			return result
		except Exception:
			return None

	# =====================================================================
	# SEMANTIC DIFF (live network vs on-disk .tdn) -- powers Envoy's diff_tdn
	# =====================================================================
	# Single source of truth for "what counts as a change": reuses
	# _TDXN_VOLATILE_KEYS and the import-side expanders (_resolve_par_templates,
	# _merge_type_defaults) so the diff can never drift from import/pre-save.

	_DIFF_SCHEMA_VERSION = '1.0'
	# Root-document keys that are the externalized COMP's OWN content (the rest
	# of the top level is metadata, container, or diffed separately).
	_DIFF_ROOT_CONTENT_KEYS = (
		'type', 'parameters', 'read_only', 'custom_pars', 'sequences',
		'flags', 'color', 'tags', 'comment', 'storage',
	)
	# Operator keys NOT compared as own-fields (identity / diffed separately so
	# a deep child edit never marks an ancestor modified).
	_DIFF_OP_SKIP_KEYS = frozenset({'name', 'children', 'annotations'})

	@staticmethod
	def _normalize_dat_content(node):
		"""Convert legacy v1.5 array-of-lines dat_content to the v2.0 joined
		string in place, so an unchanged DAT does not diff across the v1.5->v2.0
		format bump."""
		if isinstance(node, dict):
			if (node.get('dat_content_format') == 'text'
					and isinstance(node.get('dat_content'), list)):
				node['dat_content'] = '\n'.join(node['dat_content'])
			for value in node.values():
				TDXNExt._normalize_dat_content(value)
		elif isinstance(node, list):
			for item in node:
				TDXNExt._normalize_dat_content(item)

	@staticmethod
	def _normalize_tdxn_for_compare(tdn):
		"""Return a NEW normalized copy of a TDXN dict (input untouched).

		Drops volatile header keys (_TDXN_VOLATILE_KEYS), expands par_templates
		and type_defaults into the operators via the same import-side expanders,
		then drops the now-redundant compression blocks. After this two
		semantically-equal exports compare equal regardless of compression.
		"""
		import copy
		if not isinstance(tdn, dict):
			return {}
		out = copy.deepcopy(tdn)
		for key in TDXNExt._TDXN_VOLATILE_KEYS:
			out.pop(key, None)
		# Reconcile a legacy v1.5 (array-of-lines) on-disk dat_content with the
		# v2.0 (joined string) live form so an unchanged DAT does not false-diff.
		TDXNExt._normalize_dat_content(out)
		ops = out.get('operators', [])
		if isinstance(ops, list):
			TDXNExt._resolve_par_templates(ops, out.get('par_templates', {}) or {})
			TDXNExt._merge_type_defaults(ops, out.get('type_defaults', {}) or {})
		out.pop('par_templates', None)
		out.pop('type_defaults', None)
		return out

	@staticmethod
	def _diff_index_by_name(items, warnings, parent_path, side):
		"""Index op/annotation dicts by name; warn on duplicate siblings."""
		idx = {}
		for item in items or []:
			if not isinstance(item, dict):
				continue
			name = item.get('name')
			if name in idx:
				warnings.append(
					'Duplicate sibling name %r under %r (%s); diff may be '
					'ambiguous' % (name, parent_path or '/', side))
			idx[name] = item
		return idx

	@staticmethod
	def _diff_field_change(key, old, new):
		"""Structured change for one differing field.

		parameters -> list of {name, old, new}; everything else -> {old, new}.
		"""
		if key == 'parameters' and (isinstance(old, dict) or isinstance(new, dict)):
			old = old or {}
			new = new or {}
			items = []
			for pname in sorted(set(old) | set(new)):
				ov = old.get(pname)
				nv = new.get(pname)
				if ov != nv:
					items.append({'name': pname, 'old': ov, 'new': nv})
			return items
		return {'old': old, 'new': new}

	@staticmethod
	def _diff_own_fields(live_op, disk_op, keys=None):
		"""Return {key: change} for differing own-fields, or {} if identical."""
		if keys is None:
			keys = (set(live_op) | set(disk_op)) - TDXNExt._DIFF_OP_SKIP_KEYS
		changes = {}
		for key in keys:
			# old = disk (saved baseline), new = live (unsaved current)
			ov = disk_op.get(key)
			nv = live_op.get(key)
			# tags/flags are set-like; compare order-insensitively
			if key in ('tags', 'flags') and isinstance(ov, list) and isinstance(nv, list):
				if sorted(ov) == sorted(nv):
					continue
				ov, nv = sorted(ov), sorted(nv)
			if ov != nv:
				changes[key] = TDXNExt._diff_field_change(key, ov, nv)
		return changes

	@staticmethod
	def _diff_join(parent_path, name):
		if not parent_path:
			return str(name)
		return parent_path.rstrip('/') + '/' + str(name)

	@staticmethod
	def _diff_annotations(live_anns, disk_anns, parent_path, added, removed,
						  modified, warnings):
		live_idx = TDXNExt._diff_index_by_name(
			live_anns, warnings, parent_path, 'live-annotation')
		disk_idx = TDXNExt._diff_index_by_name(
			disk_anns, warnings, parent_path, 'disk-annotation')
		for name in live_idx:
			if name not in disk_idx:
				a = live_idx[name]
				added.append({'path': parent_path, 'name': name,
							  'type': a.get('mode'), 'kind': 'annotation'})
		for name in disk_idx:
			if name not in live_idx:
				a = disk_idx[name]
				removed.append({'path': parent_path, 'name': name,
								'type': a.get('mode'), 'kind': 'annotation'})
		for name in live_idx:
			if name not in disk_idx:
				continue
			keys = (set(live_idx[name]) | set(disk_idx[name])) - {'name'}
			changes = TDXNExt._diff_own_fields(
				live_idx[name], disk_idx[name], keys=keys)
			if changes:
				modified.append({
					'path': parent_path, 'name': name,
					'type': live_idx[name].get('mode'), 'kind': 'annotation',
					'changed_keys': sorted(changes.keys()), 'changes': changes})

	@staticmethod
	def _diff_level(live_ops, disk_ops, parent_path, added, removed, modified,
					warnings):
		live_idx = TDXNExt._diff_index_by_name(
			live_ops, warnings, parent_path, 'live')
		disk_idx = TDXNExt._diff_index_by_name(
			disk_ops, warnings, parent_path, 'disk')

		def _entry(path, op_def, kind):
			return {'path': path, 'name': op_def.get('name'),
					'type': op_def.get('type'), 'kind': kind}

		for name in live_idx:
			if name not in disk_idx:
				added.append(_entry(TDXNExt._diff_join(parent_path, name),
									live_idx[name], 'op'))
		for name in disk_idx:
			if name not in live_idx:
				removed.append(_entry(TDXNExt._diff_join(parent_path, name),
									  disk_idx[name], 'op'))
		for name in live_idx:
			if name not in disk_idx:
				continue
			lo = live_idx[name]
			do = disk_idx[name]
			path = TDXNExt._diff_join(parent_path, name)
			changes = TDXNExt._diff_own_fields(lo, do)
			if changes:
				entry = _entry(path, lo, 'op')
				entry['changed_keys'] = sorted(changes.keys())
				entry['changes'] = changes
				modified.append(entry)
			TDXNExt._diff_level(lo.get('children', []) or [],
							   do.get('children', []) or [],
							   path, added, removed, modified, warnings)
			TDXNExt._diff_annotations(lo.get('annotations', []) or [],
									 do.get('annotations', []) or [],
									 path, added, removed, modified, warnings)

	@staticmethod
	def _diff_header_warnings(live_raw, disk_raw):
		warnings = []
		lb = live_raw.get('td_build')
		db = disk_raw.get('td_build')
		if lb and db and lb != db:
			warnings.append(
				'TD build differs (disk %s vs live %s); round-trip may shift '
				'parameter defaults' % (db, lb))
		lv = live_raw.get('version')
		dv = disk_raw.get('version')
		if lv and dv and lv != dv:
			warnings.append('TDXN format version differs (disk %s vs live %s)'
							% (dv, lv))
		return warnings

	@staticmethod
	def _diff_normalized(live_raw, disk_raw, comp_path='', file=None,
						 file_exists=True, baseline='disk',
						 max_changed_ops=200, max_bytes=60000):
		"""Semantic diff of two raw TDXN documents.

		The first argument is the NEW side, the second is the OLD side, so
		per-field changes report old=<2nd>, new=<1st>. `baseline` labels what
		the OLD side is ('disk' = on-disk .tdn for live-vs-disk; 'head' = git
		HEAD for committed-vs-working). Normalizes both internally, compares the
		root COMP (as a pseudo-op), every operator (matched by name per level),
		and annotations. Returns the diff envelope. Pure -- no TD access;
		unit-testable with dicts.
		"""
		warnings = TDXNExt._diff_header_warnings(
			live_raw if isinstance(live_raw, dict) else {},
			disk_raw if isinstance(disk_raw, dict) else {})
		live = TDXNExt._normalize_tdxn_for_compare(live_raw)
		disk = TDXNExt._normalize_tdxn_for_compare(disk_raw)

		added, removed, modified = [], [], []

		root_changes = TDXNExt._diff_own_fields(
			live, disk, keys=TDXNExt._DIFF_ROOT_CONTENT_KEYS)
		if root_changes:
			modified.append({
				'path': comp_path,
				'name': (comp_path.rstrip('/').rsplit('/', 1)[-1]
						 if comp_path else live.get('network_path', '')),
				'type': live.get('type') or disk.get('type'),
				'kind': 'root',
				'changed_keys': sorted(root_changes.keys()),
				'changes': root_changes})

		TDXNExt._diff_annotations(live.get('annotations', []) or [],
								 disk.get('annotations', []) or [],
								 comp_path, added, removed, modified, warnings)
		TDXNExt._diff_level(live.get('operators', []) or [],
						   disk.get('operators', []) or [],
						   comp_path, added, removed, modified, warnings)

		counts = {'added': len(added), 'removed': len(removed),
				  'modified': len(modified)}
		changed = bool(added or removed or modified)

		dropped = 0
		if max_changed_ops is not None:
			total = len(added) + len(removed) + len(modified)
			if total > max_changed_ops:
				budget = max_changed_ops
				modified = modified[:budget]
				budget -= len(modified)
				added = added[:budget]
				budget -= len(added)
				removed = removed[:budget]
				dropped = total - (len(added) + len(removed) + len(modified))

		envelope = {
			'schema_version': TDXNExt._DIFF_SCHEMA_VERSION,
			'baseline': baseline,
			'comp_path': comp_path,
			'file': file,
			'file_exists': file_exists,
			'changed': changed,
			'counts': counts,
			'added': added,
			'removed': removed,
			'modified': modified,
			'truncated': {'ops': dropped > 0, 'dropped': dropped,
						  'bytes': 0, 'max_bytes': max_bytes},
			'warnings': warnings}

		body_stripped = False
		try:
			size = len(json.dumps(envelope, ensure_ascii=False))
		except (TypeError, ValueError):
			size = 0
		if max_bytes and size > max_bytes:
			for entry in envelope['modified']:
				if 'changes' in entry:
					del entry['changes']
					body_stripped = True
			try:
				size = len(json.dumps(envelope, ensure_ascii=False))
			except (TypeError, ValueError):
				pass
			if body_stripped:
				envelope['warnings'].append(
					'Output exceeded max_bytes; per-field change bodies omitted '
					'(changed_keys retained). Raise max_bytes or scope '
					'comp_path for full detail.')
		envelope['truncated']['ops'] = envelope['truncated']['ops'] or body_stripped
		envelope['truncated']['bytes'] = size
		return envelope

	def DiffLiveVsDisk(self, comp_path='/', max_changed_ops=200, max_bytes=60000):
		"""Diff a single TDXN-externalized COMP: its live network vs the on-disk
		.tdn -- i.e. what is UNSAVED.

		This is the view git cannot provide: git only sees files on disk, never
		TouchDesigner's live in-memory network. A save rewrites the .tdn, so the
		result is empty right after saving. For committed/history diffs use git;
		for every TDXN COMP at once, use DiffAllLiveVsDisk.

		Read-only and non-interactive: the live export suppresses
		palette-handling prompts and never mutates TD state. Returns the diff
		envelope, or {'error': ...}.
		"""
		import os
		target = op(comp_path)
		if not target:
			return {'error': 'Operator not found: %s' % comp_path}
		try:
			rel = self.ownerComp.ext.Embody._getStrategyFilePath(comp_path, 'tdn')
		except Exception as e:
			return {'error': 'Failed to resolve .tdn path: %s' % e}
		if not rel:
			return {'error': '%s is not TDXN-externalized (no .tdn file is '
							 'tracked for it)' % comp_path}
		try:
			abs_path = str(self.ownerComp.ext.Embody.buildAbsolutePath(
				self.ownerComp.ext.Embody.normalizePath(rel)))
		except Exception:
			abs_path = rel

		# Live export, non-interactive (no palette prompt, no par mutation),
		# vs the on-disk .tdn.
		prev = getattr(self, '_tdxn_suppress_palette_prompt', False)
		self._tdxn_suppress_palette_prompt = True
		try:
			live_res = self.ExportNetwork(root_path=comp_path, output_file=None)
		except Exception as e:
			self._tdxn_suppress_palette_prompt = prev
			return {'error': 'Live export failed: %s' % e}
		self._tdxn_suppress_palette_prompt = prev
		if not isinstance(live_res, dict) or 'tdn' not in live_res:
			return {'error': 'Live export failed: %s' % live_res}
		live_tdxn = live_res['tdn']

		if not os.path.isfile(abs_path):
			return {'error': 'On-disk .tdn not found: %s' % abs_path,
					'comp_path': comp_path, 'file': abs_path,
					'file_exists': False}
		disk_tdxn = self._read_existing_tdxn(abs_path)
		if disk_tdxn is None:
			return {'error': 'On-disk .tdn is missing or corrupt: %s' % abs_path,
					'comp_path': comp_path, 'file': abs_path,
					'file_exists': True}

		return TDXNExt._diff_normalized(
			live_tdxn, disk_tdxn, comp_path=comp_path, file=abs_path,
			file_exists=True, baseline='disk',
			max_changed_ops=max_changed_ops, max_bytes=max_bytes)

	def DiffAllLiveVsDisk(self, max_comps=200, max_changed_ops=50,
						  max_bytes=60000):
		"""Project-wide unsaved diff: every live TDXN-externalized COMP vs its
		on-disk .tdn. Answers "what has changed across the whole project that
		isn't saved yet."

		Returns a summary listing the CHANGED COMPs (each with its per-COMP diff
		envelope, capped by max_changed_ops/max_bytes), plus counts of clean and
		skipped COMPs. Rows whose COMP no longer exists live (e.g. stale table
		entries) are skipped without an export. For full detail on one COMP,
		call DiffLiveVsDisk(comp_path).

		Read-only and non-interactive. Returns {'error': ...} only on a
		top-level failure; per-COMP errors are collected under 'skipped'.
		"""
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			if not table:
				return {'error': 'Externalizations table not found'}
			headers = [table[0, c].val for c in range(table.numCols)]
			has_strategy = 'strategy' in headers
			tdxn_paths = []
			for row in range(1, table.numRows):
				strat = (table[row, 'strategy'].val if has_strategy
						 else table[row, 'type'].val) or 'tox'
				# Cell reads 'tdxn'; a raw compare collected nothing, so the
				# project-wide diff summary came back empty.
				if normalized_strategy(strat) == 'tdn':
					tdxn_paths.append(table[row, 'path'].val)
		except Exception as e:
			return {'error': 'Failed to read externalizations: %s' % e}

		changed, skipped = [], []
		clean_count = 0
		examined = 0
		truncated = False
		for comp_path in tdxn_paths:
			# Skip rows whose COMP is not live -- can't diff (no live network).
			if op(comp_path) is None:
				skipped.append({'comp_path': comp_path, 'reason': 'not live'})
				continue
			if examined >= max_comps:
				truncated = True
				break
			examined += 1
			env = self.DiffLiveVsDisk(
				comp_path, max_changed_ops=max_changed_ops, max_bytes=max_bytes)
			if isinstance(env, dict) and env.get('error'):
				skipped.append({'comp_path': comp_path, 'reason': env['error']})
			elif env.get('changed'):
				changed.append(env)
			else:
				clean_count += 1

		return {
			'schema_version': TDXNExt._DIFF_SCHEMA_VERSION,
			'baseline': 'disk',
			'scope': 'project',
			'changed_count': len(changed),
			'clean_count': clean_count,
			'skipped_count': len(skipped),
			'examined': examined,
			'changed': changed,
			'skipped': skipped,
			'truncated': {'comps': truncated, 'max_comps': max_comps},
		}

	# =========================================================================
	# PROMOTED METHODS (uppercase -- callable directly on op.Embody)
	# =========================================================================

	# Per-frame budget for the chunked async export's main-thread hook.
	_EXPORT_FRAME_BUDGET_S = 0.008

	def ExportNetwork(self, root_path: str = '/', include_dat_content: Optional[bool] = None,
					  output_file: Optional[str] = None, max_depth: Optional[int] = None,
					  embed_all: bool = False,
					  include_storage: Optional[bool] = None,
					  skip_cleanup: bool = False,
					  interactive: bool = True) -> dict[str, Any]:
		"""
		Export a TouchDesigner network to .tdn JSON format.

		Args:
			root_path: COMP path to export from (default '/')
			include_dat_content: Include text/table content of DATs
			output_file: File path to write JSON to. 'auto' generates a name.
						 None returns the dict without writing to disk.
			max_depth: Maximum recursion depth (None = unlimited)
			skip_cleanup: Skip the save-time warnings (locked content, a
				large file). Autosave checkpoints pass it; an ad-hoc export
				gets it implicitly.
			interactive: False for programmatic callers (MCP export_network):
				the locked-content warning is logged instead of raised as a
				modal that would pin the main thread waiting for a click.
			embed_all: If True, recurse into TDXN-tagged COMPs instead of
				skipping their children. Produces a self-contained export.

		Returns:
			dict with 'success' and 'tdn' keys, or 'error' key on failure
		"""
		root_op = op(root_path)
		if not root_op:
			return {'error': f'Operator not found: {root_path}'}
		if not root_op.isCOMP:
			return {'error': f'{root_path} is not a COMP'}

		# Resolve from per-COMP storage, falling back to global toggle
		if include_dat_content is None:
			per_comp = root_op.fetch('embed_dats_in_tdn', None, search=False)
			if per_comp is not None:
				include_dat_content = per_comp
			else:
				include_dat_content = self.ownerComp.par.Embeddatsintdxns.eval()

		if include_storage is None:
			per_comp = root_op.fetch('embed_storage_in_tdn', None, search=False)
			if per_comp is not None:
				include_storage = per_comp
			else:
				include_storage = self.ownerComp.par.Embedstorageintdxns.eval()

		options = {
			'include_dat_content': include_dat_content,
			'include_storage': include_storage,
			'max_depth': max_depth,
			'embed_all': embed_all,
			'root_path': root_op.path,
		}

		# Saved/restored: a checkpoint export can land between two frames
		# of an async one. _exportSingleOp re-asserts it per operator.
		prev_export_root = self._export_root_path
		self._export_root_path = root_op.path

		try:
			self._beginExport()
			with self._frozenOwnFiles():
				operators = self._exportChildren(root_op, options, depth=0)

			# Post-processing optimizations
			type_defaults = TDXNExt._compute_type_defaults(operators)
			if type_defaults:
				TDXNExt._strip_type_defaults(operators, type_defaults)
			par_templates, operators = TDXNExt._extract_par_templates(operators)

			build_num = self._getBuildNumber(root_op)
			tdn = {
				'format': TDXN_FORMAT,
				'version': TDXN_VERSION,
				'build': build_num,
				'generator': f'Embody/{self._getEmbodyVersion()}',
				'td_build': f'{app.version}.{app.build}',
				'source_file': project.name,
				'exported_at': datetime.now(timezone.utc).strftime(
					'%Y-%m-%dT%H:%M:%SZ'),
				'network_path': root_op.path,
				'options': {
					'include_dat_content': include_dat_content,
					'include_storage': include_storage,
				},
			}
			TDXNExt._applyHeaderProvenance(tdn)
			if type_defaults:
				tdn['type_defaults'] = type_defaults
			if par_templates:
				tdn['par_templates'] = par_templates
			# Target COMP's own type (v1.1+)
			tdn['type'] = root_op.opType

			# Target COMP's own parameters (custom + non-default built-in).
			# The child walk above can yield to a palette-handling modal,
			# during which an async batch may have swapped the scope.
			self._export_root_path = root_op.path
			root_custom_pars = self._exportCustomPars(root_op)
			if root_custom_pars:
				tdn['custom_pars'] = root_custom_pars
			root_builtin_params = self._exportBuiltinParams(root_op)
			if root_builtin_params:
				tdn['parameters'] = root_builtin_params
			root_read_only = self._exportReadOnly(root_op)
			if root_read_only:
				tdn['read_only'] = root_read_only
			# Target COMP's own built-in/custom sequences (v1.3+)
			root_sequences = self._exportBuiltinSequences(root_op)
			if root_sequences:
				tdn['sequences'] = root_sequences

			# Target COMP's own metadata (v1.1+)
			root_flags = self._exportFlags(root_op)
			if root_flags:
				tdn['flags'] = root_flags
			root_color = self._exportedColor(root_op)
			if root_color:
				tdn['color'] = root_color
			# sorted: see the tags note in _exportSingleOp
			root_tags = sorted(root_op.tags)
			if root_tags:
				tdn['tags'] = root_tags
			if root_op.comment:
				tdn['comment'] = root_op.comment
			if options.get('include_storage', True):
				root_storage = self._exportStorage(root_op)
				if root_storage:
					tdn['storage'] = root_storage
			else:
				# Preserve Embody control keys even when storage is excluded
				root_storage = self._exportStorage(root_op)
				control_keys = {k: v for k, v in root_storage.items()
								if k in ('embed_dats_in_tdn', 'embed_storage_in_tdn')}
				if control_keys:
					tdn['storage'] = control_keys

			tdn['operators'] = operators

			# Root-level annotations
			annotations = self._exportAnnotations(
				root_op, options.get('include_storage', True))
			if annotations:
				tdn['annotations'] = annotations

			result = {'success': True, 'tdn': tdn}

			# Write to file if requested
			if output_file:
				backup_root = str(project.folder)
				filepath = self._resolveOutputPath(output_file, root_op)
				content = TDXNExt._compact_json_dumps(tdn)

				# An AD-HOC export (output_file is not this COMP's tracked
				# file) never moves the row -- _trackTDXNExport repointing it
				# at the snapshot once cost a COMP its canonical file (TDXN
				# review 2026-08-30) -- and skips the save-time warnings.
				tracked_abs = self._trackedTDXNFileFor(root_path)
				adhoc = bool(tracked_abs) and not TDXNExt._samePath(
					tracked_abs, filepath)
				if adhoc:
					skip_cleanup = True

				write_result = TDXNExt._safe_write_tdxn(
					filepath, content, backup_root)
				if not write_result.get('success'):
					return {'error':
						f'Safe write failed: {write_result.get("error")}'}
				# Rotation failed but the write went through -- that file
				# was written with no recovery net. Main thread here, so
				# this is where the worker-safe result dict gets voiced.
				if write_result.get('backup_error'):
					self._log(
						f'Backup rotation FAILED for {filepath} '
						f'({write_result["backup_error"]}) -- the write '
						f'succeeded but had no recovery copy', 'WARNING')

				result['file'] = filepath
				# Surface the no-op so callers can undo work they did in
				# anticipation of a write (SaveTDXN rolls its build bump back).
				skipped = bool(write_result.get('skipped'))
				if skipped:
					result['skipped'] = True
				self._trackTDXNExport(root_path, filepath,
					build_num=build_num,
					touch_build=f'{app.version}.{app.build}',
					skipped=skipped, adhoc=adhoc)
				self._log(
					f'Network unchanged, kept {filepath}' if skipped
					else f'Exported network to {filepath}', 'SUCCESS')

				# These warnings recursively scan descendants and can pop a modal
				# ui.messageBox -- never do that on a frequent autosave checkpoint
				# (skip_cleanup). Reserved for explicit user/save exports.
				if not skip_cleanup:
					# Locked non-DAT operators whose frozen content won't
					# survive a TDXN round-trip. Always the EXPORT text; never
					# fails a written export, whose caller would roll the tag
					# back (issue #108).
					try:
						self._warnLockedNonDATs(
							root_op, context='export', interactive=interactive)
					except Exception as e:
						self._log(f'Locked-content scan failed for {root_path}: '
								  f'{e}', 'WARNING')
					# One-time warning for large monolithic TDXN files.
					if not options.get('embed_all'):
						self._warnLargeTDXN(filepath, root_path)

			return result

		except Exception as e:
			self._log(f'Export failed: {e}', 'ERROR')
			return {'error': f'Export failed: {e}'}
		finally:
			self._export_root_path = prev_export_root
			self._cleanupScanWorkspace()

	# Ops-count threshold above which the progress dialog auto-opens
	# (show_progress=None). Below it, exports finish in a blink and a
	# dialog would just flash.
	_EXPORT_PROGRESS_THRESHOLD = 500

	def ExportNetworkAsync(self, root_path: str = '/', include_dat_content: Optional[bool] = None,
						   output_file: Optional[str] = None, max_depth: Optional[int] = None,
						   embed_all: bool = False,
						   include_storage: Optional[bool] = None,
						   batch_size: int = 200,
						   show_progress: Optional[bool] = None) -> None:
		"""
		Non-blocking export using Thread Manager. Processes operators in
		batches across frames so TouchDesigner stays responsive.

		Use this for keyboard shortcuts and UI buttons. For MCP (where the
		caller is already waiting), use ExportNetwork() instead.

		Args:
			root_path: COMP path to export from (default '/')
			include_dat_content: Include text/table content of DATs
			output_file: File path to write JSON to. 'auto' generates a name.
			max_depth: Maximum recursion depth (None = unlimited)
			embed_all: If True, recurse into TDXN-tagged COMPs instead of
				skipping their children. Produces a self-contained export.
			batch_size: Operators serialized per frame (min 10). Lower
				values spread the work thinner for smoother UI at the cost
				of wall-clock time.
			show_progress: Open the progress dialog. None = auto (opens
				when the export covers >= _EXPORT_PROGRESS_THRESHOLD ops).
		"""
		# Reject if export already running
		if (self._export_state is not None
				and not self._export_state.get('done')):
			self._log('Export already in progress', 'WARNING')
			return

		root_op = op(root_path)
		if not root_op:
			self._log(f'Operator not found: {root_path}', 'ERROR')
			return
		if not root_op.isCOMP:
			self._log(f'{root_path} is not a COMP', 'ERROR')
			return

		self._beginExport()

		# Phase 1: Collect all operator paths (fast tree walk, single frame)
		inline = set()
		own_files = self._ownFiles()
		with self._frozenOwnFiles(own_files):
			op_paths = self._collectAllPaths(
				root_op, max_depth, embed_all=embed_all, inline=inline)

		# Resolve output path now (needs TD access)
		resolved_path = None
		if output_file:
			resolved_path = self._resolveOutputPath(output_file, root_op)

		# Collect metadata now (needs TD access)
		metadata = {
			'generator': f'Embody/{self._getEmbodyVersion()}',
			'td_build': f'{app.version}.{app.build}',
			'source_file': project.name,
			'build': self._getBuildNumber(root_op),
			'project_name': project.name.removesuffix('.toe'),
			# The rotation root, resolved here on the main thread and
			# carried as a plain string -- the worker must never touch
			# project/par/storage to get it.
			'backup_root': str(project.folder),
			'ext_folder': self.ownerComp.ext.Embody.externalizationsFolder,
		}

		# Resolve from per-COMP storage, falling back to global toggle
		if include_dat_content is None:
			per_comp = root_op.fetch('embed_dats_in_tdn', None, search=False)
			if per_comp is not None:
				include_dat_content = per_comp
			else:
				include_dat_content = self.ownerComp.par.Embeddatsintdxns.eval()

		if include_storage is None:
			per_comp = root_op.fetch('embed_storage_in_tdn', None, search=False)
			if per_comp is not None:
				include_storage = per_comp
			else:
				include_storage = self.ownerComp.par.Embedstorageintdxns.eval()

		done_event = Event()

		adhoc = bool(resolved_path) and bool(
			self._trackedTDXNFileFor(root_path)) and not TDXNExt._samePath(
			self._trackedTDXNFileFor(root_path), resolved_path)

		self._export_state = {
			'paths': op_paths,
			'own_files': own_files,
			'adhoc': adhoc,
			'index': 0,
			'batch_size': max(10, int(batch_size)),
			'cancel': False,
			'results': {},
			'annotation_results': {},
			'options': {
				'include_dat_content': include_dat_content,
				'include_storage': include_storage,
				'max_depth': max_depth,
				'embed_all': embed_all,
				'root_path': root_op.path,
				'inline_comps': inline,
			},
			'root_path': root_op.path,
			'output_file': resolved_path,
			'metadata': metadata,
			'done_event': done_event,
			'done': False,
			'error': None,
			'result': None,
		}

		# Capture state ref for worker closure
		state = self._export_state

		def worker():
			"""Worker thread: wait for batches, then assemble and write file."""
			done_event.wait(timeout=300)  # 5 minute safety timeout

			if not done_event.is_set():
				state['error'] = 'Export timed out (5 minutes)'
				raise RuntimeError(state['error'])

			if state['error']:
				raise RuntimeError(state['error'])

			# Assemble hierarchy from flat results (pure Python, no TD)
			operators = TDXNExt._assembleHierarchy(
				state['results'], state['root_path'])

			# Attach annotations to assembled hierarchy (pure Python dicts)
			ann_results = state['annotation_results']
			TDXNExt._attachAnnotations(
				operators, state['root_path'], ann_results)

			# Post-processing optimizations
			type_defaults = TDXNExt._compute_type_defaults(operators)
			if type_defaults:
				TDXNExt._strip_type_defaults(operators, type_defaults)
			par_templates, operators = TDXNExt._extract_par_templates(operators)

			tdn = {
				'format': TDXN_FORMAT,
				'version': TDXN_VERSION,
				'build': state['metadata'].get('build'),
				'generator': state['metadata']['generator'],
				'td_build': state['metadata']['td_build'],
				'source_file': state['metadata'].get('source_file', ''),
				'exported_at': datetime.now(timezone.utc).strftime(
					'%Y-%m-%dT%H:%M:%SZ'),
				'network_path': state['root_path'],
				'options': {
					'include_dat_content':
						state['options']['include_dat_content'],
					'include_storage':
						state['options'].get('include_storage', True),
				},
			}
			TDXNExt._applyHeaderProvenance(tdn)
			if type_defaults:
				tdn['type_defaults'] = type_defaults
			if par_templates:
				tdn['par_templates'] = par_templates

			# Target COMP's own metadata (captured on main thread)
			root_meta = state.get('root_meta', {})
			if root_meta.get('type'):
				tdn['type'] = root_meta['type']
			if root_meta.get('custom_pars'):
				tdn['custom_pars'] = root_meta['custom_pars']
			if root_meta.get('parameters'):
				tdn['parameters'] = root_meta['parameters']
			if root_meta.get('read_only'):
				tdn['read_only'] = root_meta['read_only']
			if root_meta.get('sequences'):
				tdn['sequences'] = root_meta['sequences']
			if root_meta.get('flags'):
				tdn['flags'] = root_meta['flags']
			if root_meta.get('color'):
				tdn['color'] = root_meta['color']
			if root_meta.get('tags'):
				tdn['tags'] = root_meta['tags']
			if root_meta.get('comment'):
				tdn['comment'] = root_meta['comment']
			if root_meta.get('storage'):
				tdn['storage'] = root_meta['storage']

			tdn['operators'] = operators

			# Root-level annotations
			root_anns = ann_results.get(state['root_path'])
			if root_anns:
				tdn['annotations'] = root_anns

			# Count total operators
			def count_ops(ops):
				n = len(ops)
				for o in ops:
					n += count_ops(o.get('children', []))
				return n

			op_count = count_ops(operators)

			# Write to file (file I/O is fine in worker thread)
			if state['output_file']:
				backup_root = state['metadata']['backup_root']

				content = TDXNExt._compact_json_dumps(tdn)
				write_result = TDXNExt._safe_write_tdxn(
					state['output_file'], content, backup_root)
				if not write_result.get('success'):
					state['result'] = {
						'error': f'Safe write failed: '
								 f'{write_result.get("error")}'}
					return

				state['result'] = {
					'success': True,
					'op_count': op_count,
					'file': state['output_file'],
					# Voiced by _onExportSuccess on the main thread.
					'backup_error': write_result.get('backup_error'),
				}
			else:
				state['result'] = {
					'success': True,
					'op_count': op_count,
					'file': None,
				}

		# Create and enqueue TDTask
		thread_manager = op.TDResources.ThreadManager
		task = thread_manager.TDTask(
			target=worker,
			SuccessHook=lambda: self._onExportSuccess(state),
			ExceptHook=lambda e: self._onExportError(e, state),
			RefreshHook=self._onExportRefresh,
		)
		thread = thread_manager.EnqueueTask(task, standalone=True)
		if thread is None:
			# No task means no RefreshHook, so nothing would ever advance
			# the index or set done -- the state latched and every later
			# async export was refused as "already in progress" (TDXN
			# review 2026-08-30). Release it and fail loud instead.
			self._export_state = None
			self._export_root_path = None
			done_event.set()
			msg = ('Thread Manager at capacity -- async export NOT started. '
				   'Retry, or restart Envoy to free stale threads.')
			self._log(msg, 'ERROR')
			return {'error': msg}

		self._log(
			f'Exporting {len(op_paths)} operators from {root_path}...',
			'INFO')

		if show_progress or (show_progress is None
				and len(op_paths) >= TDXNExt._EXPORT_PROGRESS_THRESHOLD):
			self._openExportProgress(state)

	# ------------------------------------------------------------------
	# Export progress dialog (chunked-export feedback)
	# ------------------------------------------------------------------

	def _exportProgressComp(self):
		"""The progress dialog COMP, or None when not built yet."""
		return self.ownerComp.op('tdxn_export_progress')

	def _openExportProgress(self, state) -> None:
		"""Open the progress dialog for a running chunked export.

		Guarded: a missing/broken dialog must never break the export.
		"""
		try:
			dlg = self._exportProgressComp()
			if not dlg:
				return
			self._updateExportProgress(state)
			win = dlg.op('win')
			if win and not win.isOpen:
				win.par.winopen.pulse()
		except Exception as e:
			self._log(f'Progress dialog open failed: {e}', 'WARNING')

	def _updateExportProgress(self, state) -> None:
		"""Push current progress into the dialog. Cheap; called per batch."""
		try:
			dlg = self._exportProgressComp()
			if not dlg:
				return
			total = max(1, len(state['paths']))
			done = min(state['index'], total)
			frac = done / total
			comp_name = state['root_path'].rsplit('/', 1)[-1] or '/'
			status = dlg.op('dialog/status')
			if status:
				status.par.text = (
					f'{comp_name} -- {done:,} / {total:,} operators '
					f'({frac:.0%})')
			fill = dlg.op('dialog/bar_bg/bar_fill')
			if fill:
				bar_w = dlg.op('dialog/bar_bg').par.w.eval()
				fill.par.w = max(0, int(bar_w * frac))
		except Exception as e:
			self._log(f'Progress dialog update failed: {e}', 'WARNING')

	def _closeExportProgress(self) -> None:
		"""Close the progress dialog and RESET its transient state.

		The status text and bar width are ordinary parameters on COMPs
		inside Embody, so whatever the last export left there is captured
		by Embody's own .tdn export and committed. A test-run label
		('sandbox_test_tdxn_export_progress -- 400 / 1,000 operators (40%)')
		reached the repository this way and survived several releases.
		Resetting to the parameter defaults means the dialog contributes
		NOTHING to the exported document (TDXN omits default values).
		"""
		try:
			dlg = self._exportProgressComp()
			if not dlg:
				return
			win = dlg.op('win')
			if win and win.isOpen:
				win.par.winclose.pulse()
			status = dlg.op('dialog/status')
			if status:
				status.par.text = status.par.text.default
			fill = dlg.op('dialog/bar_bg/bar_fill')
			if fill:
				fill.par.w = fill.par.w.default
		except Exception as e:
			self._log(f'Progress dialog close failed: {e}', 'WARNING')

	def cancelExport(self) -> None:
		"""Request cancellation of a running chunked export.

		Consumed by _onExportRefresh on the next batch boundary: no file
		is written, the worker unwinds via its error path, and the dialog
		closes. Safe to call when nothing is running.
		"""
		state = self._export_state
		if state and not state.get('done'):
			state['cancel'] = True

	def exportProjectTDXNInteractive(self):
		"""Export project TDXN with a dialog if TDXN-tagged COMPs exist.

		Shows a ui.messageBox letting the user choose between a full
		(self-contained) export or a modular export that skips children
		of TDXN-managed COMPs. If no TDXN-tagged COMPs exist, exports
		everything directly without prompting.
		"""
		# findChildren(tags=[...]) is OR across the list, so both the
		# configured and legacy tags are swept in one pass.
		tdxn_comps = root.findChildren(tags=self.tdxnTags())
		# Exclude Embody + descendants, non-COMPs, and system paths
		embody_path = self.ownerComp.path + '/'
		tdxn_comps = [c for c in tdxn_comps
					 if c.isCOMP
					 and not c.path.startswith(embody_path)
					 and c != self.ownerComp
					 and c.path not in SYSTEM_PATHS
					 and not c.path.startswith(_SYSTEM_PATH_PREFIXES)]

		if not tdxn_comps:
			self.ExportNetworkAsync(output_file='auto', embed_all=True)
			return

		choice = self.ownerComp.ext.Embody._messageBox(
			'Embody \u2014 Export Project TDXN',
			f'This project has {len(tdxn_comps)} COMP(s) with their own '
			f'.tdn files.\n\n'
			'  Full: Self-contained file with all COMPs embedded.\n'
			'  Modular: Skip children of TDXN-managed COMPs.\n',
			buttons=['Cancel', 'Full', 'Modular'])

		if choice not in (1, 2):
			return
		self.ExportNetworkAsync(
			output_file='auto', embed_all=(choice == 1))

	def _onExportRefresh(self):
		"""RefreshHook: Process a batch of operators per frame (main thread)."""
		state = self._export_state
		if state is None or state['done']:
			return

		# Re-asserted per batch (and per op in _exportSingleOp): a sync
		# export between two of our frames restores ITS predecessor.
		self._export_root_path = state['root_path']

		# Cancellation lands on a batch boundary: no file is written (the
		# worker sees the error and raises into _onExportError, which
		# cleans up), and processing stops immediately.
		if state.get('cancel'):
			state['error'] = 'Export cancelled by user'
			state['done'] = True
			self._closeExportProgress()
			state['done_event'].set()
			return

		try:
			paths = state['paths']
			idx = state['index']
			batch_end = min(idx + state['batch_size'], len(paths))

			# batch_size caps the COUNT; the frame budget caps the TIME.
			# 200 nullCHOPs cost 11 ms but 200 real COMPs cost 100-500 ms
			# (TDXN review 2026-08-30) -- the defect _queueDirtyTDXNRoots
			# was rewritten to fix. Stop early and resume next frame.
			deadline = time.perf_counter() + TDXNExt._EXPORT_FRAME_BUDGET_S
			for i in range(idx, batch_end):
				if i > idx and time.perf_counter() > deadline:
					batch_end = i
					break
				try:
					target_op = op(paths[i])
					if target_op:
						with self._frozenOwnFiles(state['own_files']):
							op_data = self._exportSingleOp(
								target_op, state['options'], depth=0,
								recurse=False)
						if op_data:
							state['results'][paths[i]] = op_data
							# only where the file holds the COMP's contents: a
							# shell with its own .tdxn or .tox keeps them there
							if paths[i] in state['options']['inline_comps']:
								anns = self._exportAnnotations(
									target_op, state['options'].get(
										'include_storage', True))
								if anns:
									state['annotation_results'][paths[i]] = anns
				except Exception as e:
					# an operator left out of the file is destroyed by the
					# next rebuild: fail whole, as the sync walk does
					raise RuntimeError(
						f'could not export {paths[i]}: {e}') from e

			state['index'] = batch_end
			self._updateExportProgress(state)

			if batch_end >= len(paths):
				root_op = op(state['root_path'])
				if root_op:
					root_anns = self._exportAnnotations(
						root_op, state['options'].get('include_storage', True))
					if root_anns:
						state['annotation_results'][
							state['root_path']] = root_anns
					# Capture target COMP's own metadata (main thread only)
					root_meta = {'type': root_op.opType}
					root_custom_pars = self._exportCustomPars(root_op)
					if root_custom_pars:
						root_meta['custom_pars'] = root_custom_pars
					root_builtin = self._exportBuiltinParams(root_op)
					if root_builtin:
						root_meta['parameters'] = root_builtin
					root_read_only = self._exportReadOnly(root_op)
					if root_read_only:
						root_meta['read_only'] = root_read_only
					root_sequences = self._exportBuiltinSequences(root_op)
					if root_sequences:
						root_meta['sequences'] = root_sequences
					root_flags = self._exportFlags(root_op)
					if root_flags:
						root_meta['flags'] = root_flags
					root_color = self._exportedColor(root_op)
					if root_color:
						root_meta['color'] = root_color
					# sorted: see the tags note in _exportSingleOp
					root_tags = sorted(root_op.tags)
					if root_tags:
						root_meta['tags'] = root_tags
					if root_op.comment:
						root_meta['comment'] = root_op.comment
					if state['options'].get('include_storage', True):
						root_storage = self._exportStorage(root_op)
						if root_storage:
							root_meta['storage'] = root_storage
					else:
						root_storage = self._exportStorage(root_op)
						control_keys = {
							k: v for k, v in root_storage.items()
							if k in ('embed_dats_in_tdn',
									 'embed_storage_in_tdn')}
						if control_keys:
							root_meta['storage'] = control_keys
					state['root_meta'] = root_meta
				state['done'] = True
				state['done_event'].set()
		except Exception as e:
			self._log(f'Export batch failed: {e}', 'ERROR')
			state['error'] = str(e)
			state['done'] = True
			state['done_event'].set()

	def _onExportSuccess(self, state: dict) -> None:
		"""SuccessHook: log completion and track the file (main thread).
		`state` is this export's own. A new export may start once this one
		has handed its batches to the worker, so the hook can run late:
		it then leaves everything the new one shares alone."""
		current = self._export_state is state
		if current:
			self._cleanupScanWorkspace()
			self._closeExportProgress()
			self._export_root_path = None
		if state.get('result'):
			result = state['result']
			msg = f"Exported {result.get('op_count', 0)} operators"
			if result.get('files'):
				msg += f" to {len(result['files'])} .tdn files"
			elif result.get('file'):
				msg += f" to {result['file']}"
			if result.get('file'):
				self._trackTDXNExport(state['root_path'], result['file'],
					build_num=state['metadata'].get('build'),
					touch_build=state['metadata'].get('td_build'),
					adhoc=state.get('adhoc', False))
			self._log(msg, 'SUCCESS')
			if result.get('backup_error'):
				self._log(
					f"Backup rotation FAILED for {result.get('file')} "
					f"({result['backup_error']}) -- the write succeeded but "
					f"had no recovery copy", 'WARNING')

		if not current:
			return
		self._export_state = None
		# Defer the manager-list rebuild off the completion frame. The
		# SuccessHook already carries window teardown (_closeExportProgress)
		# + export tracking; force-cooking the lister on the SAME frame
		# stacked into a visible post-completion frame-drop burst on large
		# exports (observed 2026-07-24). A couple idle frames let the window
		# close settle first, then the list refresh lands on its own frame.
		run("args[0]._refreshList()", self, delayFrames=2)

		# Chain next re-export if queue active
		if getattr(self, '_reexport_queue', None):
			run("args[0]._processNextReexport()", self, delayFrames=1)

	def _onExportError(self, e, state: dict) -> None:
		"""ExceptHook: Log error (main thread). `state` as in
		_onExportSuccess."""
		self._log(f'Export failed: {e}', 'ERROR')
		if self._export_state is not state:
			return
		self._cleanupScanWorkspace()
		self._closeExportProgress()
		self._export_state = None
		self._export_root_path = None
		self._reexport_queue = None
		run("args[0]._refreshList()", self, delayFrames=2)

	def _refreshList(self):
		"""Recook the list data source and reset the list COMP."""
		inject = self.ownerComp.op('list/inject_parents')
		lister = self.ownerComp.op('list/list1')
		if inject:
			inject.cook(force=True)
		if lister:
			lister.reset()

	def reexportAllTDXNs(self) -> None:
		"""Re-export all tracked TDXN files with current toggle setting."""
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			if not table:
				self._log('No TDXN exports to update', 'INFO')
				return

			tdxn_entries = []
			headers = [table[0, c].val for c in range(table.numCols)]
			has_strategy = 'strategy' in headers
			for i in range(1, table.numRows):
				is_tdxn = False
				if has_strategy:
					is_tdxn = normalized_strategy(table[i, 'strategy'].val) == 'tdn'
				else:
					is_tdxn = table[i, 'type'].val == 'tdn'
				if is_tdxn:
					root_path = table[i, 'path'].val
					if op(root_path):
						tdxn_entries.append(root_path)

			if not tdxn_entries:
				self._log('No TDXN exports to update', 'INFO')
				return

			self._reexport_queue = list(tdxn_entries)
			self._log(
				f'Re-exporting {len(tdxn_entries)} TDXN file(s)...', 'INFO')
			self._processNextReexport()
		except Exception as e:
			self._log(f'Failed to re-export TDXNs: {e}', 'ERROR')

	def _processNextReexport(self):
		"""Pop next TDXN from queue and start async export."""
		if not getattr(self, '_reexport_queue', None):
			self._reexport_queue = None
			return

		root_path = self._reexport_queue.pop(0)
		self.ExportNetworkAsync(root_path=root_path, output_file='auto')

	@staticmethod
	def _validateOpDefs(op_defs, path='operators'):
		"""Structural validation of an operators list, pre-import.

		Returns an error string describing the first malformed entry, or
		None when the structure is sound. Checks only SHAPE (every entry a
		mapping, every children value a list, recursively) -- per-field
		tolerance stays with the phases, which skip/warn per item. This
		runs before clear_first so a malformed document can never destroy
		children and then fail. Pure; unit-testable without TD.
		"""
		if not isinstance(op_defs, list):
			return f'{path} must be a list, got {type(op_defs).__name__}'
		for i, op_def in enumerate(op_defs):
			if not isinstance(op_def, dict):
				return (f'{path}[{i}] must be a mapping, got '
						f'{type(op_def).__name__}')
			children = op_def.get('children')
			if children is not None:
				err = TDXNExt._validateOpDefs(
					children, f'{path}[{i}].children')
				if err:
					return err
		return None

	def ImportNetwork(self, target_path: str, tdn: Union[dict[str, Any], list[dict[str, Any]]],
					  clear_first: bool = False, restore_file_links: bool = False,
					  restore_tdxn_shells: bool = True,
					  _tdxn_seen: Optional[set] = None) -> dict[str, Any]:
		"""
		Import a .tdn network into a COMP, recreating all operators.

		Args:
			target_path: Destination COMP path to import into
			tdn: The .tdn dict (full document or just the 'operators' list)
			clear_first: Delete all existing children before importing
			restore_file_links: Re-establish file/syncfile parameters on DATs
				that are tracked in the externalizations table (used during
				TDXN reconstruction on project open)
			restore_tdxn_shells: Fill nested tdn_ref shells from their own
				.tdn files immediately after import (Phase 8.6), recursing.
				Default True: an individual reload, an MCP import, or any
				other one-shot import must never leave a nested
				externalized COMP as an empty shell -- that shell reads
				fingerprint-dirty and the next auto-export overwrites the
				child's good .tdn with an empty network (field data loss,
				2026-08-12). Pass False ONLY from a caller whose own loop
				already imports every tracked TDXN COMP (startup
				reconstruction, the post-save restore) so nested comps are
				not imported twice per pass.
			_tdxn_seen: internal cycle guard -- normalized .tdn file paths
				already imported in this recursion.

		Returns:
			dict with 'success', 'created_count', 'created_paths' or 'error'
		"""
		dest = op(target_path)
		if not dest:
			msg = f'Destination not found: {target_path}'
			ui.status = f'TDXN Import: {msg}'
			return {'error': msg}
		if not hasattr(dest, 'create'):
			msg = f'{target_path} is not a COMP'
			ui.status = f'TDXN Import: {msg}'
			return {'error': msg}

		# Self-destruction guard: clearing the Embody COMP, an ancestor of it,
		# or the root would delete the running TDXNExt importer (a child of the
		# Embody COMP) mid-import, stranding the operation with a half-gutted
		# network and no code left to finish or roll back. None of these are
		# ever legitimate reconstruction targets (see _getTDXNStrategyComps,
		# which excludes the whole Embody subtree). Descendants are allowed --
		# they do not contain the importer. Only clear_first is destructive.
		if clear_first:
			embody_path = self.ownerComp.path
			dest_prefix = dest.path.rstrip('/') + '/'
			if embody_path == dest.path or embody_path.startswith(dest_prefix):
				msg = (f'Refusing clear_first import into {target_path}: it '
					   f'contains the Embody COMP and its TDXN importer -- '
					   f'clearing it would destroy the running importer. '
					   f'Import into a specific child COMP instead.')
				ui.status = f'TDXN Import: {msg}'
				return {'error': msg}

		# Accept full .tdn document or just the operators array
		if isinstance(tdn, dict) and 'operators' in tdn:
			# Version compatibility checks
			tdxn_version = tdn.get('version', '1.0')
			try:
				_file_newer = (tuple(int(x) for x in str(tdxn_version).split('.'))
							   > tuple(int(x) for x in TDXN_VERSION.split('.')))
			except Exception:
				_file_newer = (str(tdxn_version) != TDXN_VERSION)
			if _file_newer:
				self._log(
					f'TDXN file is v{tdxn_version}, newer than this build '
					f'(v{TDXN_VERSION}); some content may not import', 'WARNING')

			source_td = tdn.get('td_build', '')
			current_td = f'{app.version}.{app.build}'
			if source_td and source_td != current_td:
				self._log(
					f'TDXN exported from TD {source_td} '
					f'(current: {current_td})', 'INFO')

			build_num = tdn.get('build')
			if build_num is not None:
				self._log(f'Importing TDXN build {build_num} into {target_path}', 'DEBUG')

			op_defs = tdn['operators']
		elif isinstance(tdn, list):
			op_defs = tdn
		else:
			ui.status = 'TDXN Import: Invalid .tdn format'
			return {'error': 'Invalid .tdn format'}

		if not isinstance(op_defs, list):
			msg = f'operators must be a list, got {type(op_defs).__name__}'
			ui.status = f'TDXN Import: {msg}'
			return {'error': msg}

		# Structural validation BEFORE anything destructive. Hand-edited
		# .tdn files (an explicitly supported workflow) can carry stray
		# scalars or malformed nesting; the dict-walking pre-phases below
		# would raise on those, and with the old ordering that raise
		# landed AFTER clear_first had already destroyed the children --
		# leaving the COMP empty with no error result. Reject cheaply
		# here, while the network is still untouched.
		structure_error = TDXNExt._validateOpDefs(op_defs)
		if structure_error:
			msg = f'Malformed TDXN document: {structure_error}'
			ui.status = f'TDXN Import: {msg}'
			self._log(msg, 'ERROR')
			return {'error': msg}

		# ------------------------------------------------------------------
		# PURE PRE-PHASES -- dict-only transforms that need no live network
		# state. All of these run BEFORE clear_first so any surprise in the
		# document can still abort the import with the children intact.
		# ------------------------------------------------------------------

		# Pre-phase: Resolve templates and merge type defaults
		if isinstance(tdn, dict):
			par_templates = tdn.get('par_templates', {})
			type_defaults = tdn.get('type_defaults', {})
			if par_templates and not isinstance(par_templates, dict):
				self._log(
					f'Ignoring malformed par_templates '
					f'({type(par_templates).__name__})', 'WARNING')
				par_templates = {}
			if type_defaults and not isinstance(type_defaults, dict):
				self._log(
					f'Ignoring malformed type_defaults '
					f'({type(type_defaults).__name__})', 'WARNING')
				type_defaults = {}
			# Unconditional: a `$t` page with NO templates block is exactly
			# the unknown-reference case the resolver now warns about.
			TDXNExt._resolve_par_templates(op_defs, par_templates or {}, log=self._log)
			if type_defaults:
				TDXNExt._merge_type_defaults(op_defs, type_defaults)

		# Pre-phase: Never overwrite a preserved excluded child. Excluded
		# COMPs survive the clear_first pass below; if a stale .tdn still
		# lists an op with the same name, drop that entry so the later
		# create/merge phases don't reuse and mutate the app-owned COMP.
		# Computed from live children BEFORE the clear -- the destroy pass
		# preserves exactly the excluded set, so the names are identical.
		excluded_names = {c.name for c in dest.children
						  if self._hasExcludeTag(c)}
		if excluded_names:
			before = len(op_defs)
			op_defs = [d for d in op_defs
					   if d.get('name') not in excluded_names]
			if len(op_defs) != before:
				self._log(
					f'Skipping {before - len(op_defs)} stale import '
					f'entry(ies) matching preserved excluded COMP(s) in '
					f'{target_path}', 'INFO')

		# Pre-phase: Skip children of nested TDXN-externalized COMPs.
		# If a child COMP has its own .tdn entry in the externalizations table,
		# its own file is the source of truth -- not the parent's snapshot.
		tdxn_paths = self._getTDXNExternalizedPaths()
		if tdxn_paths:
			tdxn_paths.discard(target_path)  # We ARE importing this one
			if tdxn_paths:
				skipped = self._stripNestedTDXNChildren(
					op_defs, target_path, tdxn_paths)
				for sp in skipped:
					self._log(
						f'Skipping children of {sp} -- has its own TDXN '
						f'externalization (source of truth)', 'INFO')

		# Pre-phase: Skip children of nested TOX-externalized COMPs.
		# Same principle as TDXN: the .tox file owns the child's internals.
		# Pre-fix .tdn files may still have these children embedded; strip
		# them so we don't write stale snapshots into the live network.
		tox_paths = self._getTOXExternalizedPaths()
		if tox_paths:
			tox_paths.discard(target_path)  # We ARE importing this one
		if tox_paths:
			skipped = self._stripNestedTOXChildren(
				op_defs, target_path, tox_paths)
			for sp in skipped:
				self._log(
					f'Skipping children of {sp} -- has its own TOX '
					f'externalization (source of truth)', 'INFO')

		# Cross-validate tdn_ref pointers against table and disk
		ref_warnings = self._validateTDXNRefs(op_defs, target_path)
		for w in ref_warnings:
			self._log(w, 'WARNING')

		# Cross-validate tox_ref pointers against table and disk
		tox_ref_warnings = self._validateTOXRefs(op_defs, target_path)
		for w in tox_ref_warnings:
			self._log(w, 'WARNING')

		# ------------------------------------------------------------------
		# MUTATING SECTION -- from here on the live network is touched.
		# Everything below runs inside the error boundary so any failure
		# returns {'error': ...} (which reconstruction/post-save callers
		# use to trigger backup rollback) instead of escaping.
		# ------------------------------------------------------------------
		captured_externals = []
		# Repair scope for a pre-fix file's absolute OP references (see
		# _relativeOPValue). Saved/restored: Phase 8.6 recurses into
		# ImportNetwork, and Phases 8.7/9 set parameters after it returns.
		# A bare operators list names no source root, so nothing remaps.
		prev_import_rebase = self._import_rebase
		self._import_rebase = (
			(tdn.get('network_path') if isinstance(tdn, dict) else None), dest)
		prev_spawned_docks = self._spawned_docks
		self._spawned_docks = []
		prev_import_writer = self._import_writer
		self._import_writer = self._writtenBy(tdn)
		# one report for the whole import: a nested tdn_ref import adds to it
		prev_unapplied = self._unapplied
		prev_exporters = self._exporters
		prev_not_created = self._notCreated
		prev_file_modes = self._file_modes
		prev_late_wires = self._late_wires
		if _tdxn_seen is None:
			self._late_wires = []
			self._unapplied = {}
			self._exporters = []
			self._file_modes = {}
			self._notCreated = []
		try:
			# Capture external wires on dest's own connectors before clear
			# so they can be re-wired after the rebuild. When dest has no
			# live wires (cold open, or already-stripped comp during
			# post-save), fall back to wires stashed on dest via
			# comp.store() by StripCompChildren.
			if clear_first:
				try:
					captured_externals = self._captureExternalConnections(dest)
				except Exception as e:
					self._log(
						f'External capture failed on {target_path}: {e}', 'DEBUG')
				if not captured_externals:
					try:
						stashed = dest.fetch(
							'_tdn_external_wires', [], search=False)
						if stashed:
							captured_externals = list(stashed)
					except Exception:
						pass
				# The CHOPs outside dest that drive it, live or stashed by
				# the strip: the rebuild destroys what they drive.
				try:
					if dest.children:
						self._exporters.extend(self.exportersInto(dest))
					self._exporters.extend(dest.fetch(
						'_tdn_external_exports', [], search=False))
				except Exception as e:
					self._log(
						f'Export capture failed on {target_path}: {e}', 'DEBUG')

			if clear_first:
				# Excluded COMPs are invisible to TDXN -- the owning app owns
				# their lifecycle. Never destroy them during clear_first: they
				# are absent from the .tdn, so reconstruction would not recreate
				# them, making destruction permanent data loss.
				excluded_children = {
					c.path for c in dest.children if self._hasExcludeTag(c)}
				if excluded_children:
					self._log(
						f'Preserving {len(excluded_children)} excluded COMP(s) '
						f'during clear of {dest.path}', 'DEBUG')
				self._undockChildren(dest, keep=excluded_children)
				for child in list(dest.children):
					if child.path in excluded_children:
						continue
					try:
						child.destroy()
					except Exception as e:
						self._log(f'Failed to destroy {child.path}: {e}', 'WARNING')
				# Sweep annotations explicitly. NOT because .children skips them
				# -- it does not, which is exactly why both export walks have to
				# filter them out by hand -- but because the loop above skips
				# anything in excluded_children, and a utility op that landed
				# outside that set still has to go.
				try:
					for u_op in dest.findChildren(depth=1, includeUtility=True):
						if u_op.type == 'annotate':
							try:
								u_op.destroy()
							except Exception as e:
								self._log(f'Failed to destroy annotation {u_op.path}: {e}', 'WARNING')
				except Exception:
					pass

			created = []

			# Snapshot pre-existing children so Phase 1 can distinguish
			# them from auto-created companions during merge imports.
			pre_existing = (
				set() if clear_first
				else {c.name for c in dest.children})

			# Phase 0: the target's own custom pars it does not have yet,
			# before its children, so an extension or expression inside finds
			# them mid-build: all of them on a tdn_ref shell (its parent file
			# carries none), new ones on a reload. Pars the target kept (a
			# stripped COMP restored after save) are left to Phase 9.
			target_custom = (
				self._flattenCustomPars(tdn.get('custom_pars') or {})
				if isinstance(tdn, dict) else [])
			if isinstance(tdn, dict):
				self._pythonOffFirst(dest, tdn.get('flags'))
				self._ensureCustomPages(dest, tdn.get('custom_pars'))
			created_early = self._missingCustomParDefs(dest, target_custom)
			if created_early:
				self._createCustomParsOnOp(dest, created_early)
			if target_custom:
				self._setCustomParValues(dest, target_custom)

			# Phase 1: Create all operators (depth-first)
			self._createOps(dest, op_defs, created, pre_existing)

			# Phase 2: Create custom parameters
			self._createCustomPars(dest, op_defs)

			# Phase 2.5: Expand built-in parameter sequences (v1.3+)
			self._expandSequences(dest, op_defs)

			# Phase 3: Set parameter values
			self._setParameters(dest, op_defs)

			# Phase 3.5: companions TD spawned that the author had removed
			self._dropRemovedCompanions(
				set(created) | self._listedPaths(dest.path, op_defs),
				self._listsEveryChild(tdn))

			# Phase 4: Set flags
			self._setFlags(dest, op_defs)

			# Phase 5: Wire connections
			self._wireConnections(dest, op_defs)

			# Phase 5.5: All-empty sequence blocks -- pure numBlocks
			# instructions -- apply after wiring; see _expandSequences.
			self._expandSequences(dest, op_defs, empty_only=True)

			# Phase 6: Set DAT content
			self._setDATContent(dest, op_defs)

			# Phase 6a: Restore storage
			self._restoreStorage(dest, op_defs)

			# Phase 6b: built-in parameter locks, once every value and
			# sequence block is in
			self._setReadOnly(dest, op_defs)

			# Phase 6c: legacy Field COMPs take their text, with no callback
			self._syncFieldsQuietly(dest, op_defs, created)

			# Phase 7: Set positions (last)
			self._setPositions(dest, op_defs)

			# Phase 7b: Set docking relationships
			self._setDocking(
				dest, op_defs, self._writtenBy(tdn) >= (5, 0, 203))

			# Phase 7a: Create annotations
			ann_created = []
			if isinstance(tdn, dict):
				top_anns = tdn.get('annotations', [])
				if top_anns:
					self._createAnnotationsFromList(
						dest, top_anns, ann_created)
			self._importNestedAnnotations(dest, op_defs, ann_created)
			created.extend(ann_created)

			# Phase 8: Restore file links on externalized DATs
			restored_count = 0
			if restore_file_links:
				restored_count = self._restoreFileLinks(dest)

			# Phase 8.5: Restore TOX content for tox_ref shells.
			# _createOps deliberately leaves these empty so the .tox
			# file is the source of truth (not the parent .tdn snapshot).
			# Set externaltox from the ref string and call _reloadTox so
			# the child's internals are present immediately after import,
			# without waiting for the next project open.
			self._restoreTOXShells(dest)

			# Phase 8.6: Restore TDXN content for tdn_ref shells -- the
			# missing TDXN counterpart of Phase 8.5. Without it, every
			# import path EXCEPT startup reconstruction left nested
			# externalized-TDXN children as empty shells (their fill was
			# deferred to a ReconstructTDXNComps pass that only runs at
			# project open), and the emptied shell's stale fingerprint
			# then let auto-export destroy the child's .tdn on disk.
			restored_shells = self._restoreTDXNShells(
				dest, restore=restore_tdxn_shells, seen=_tdxn_seen,
				restore_file_links=restore_file_links)

			# Phase 8.7: re-sync black-boxed sibling clones (entries with an
			# enabled clone and no children). TD refilled them in Phase 3 and
			# follows every later master change; the pulse is the backstop.
			self._resyncSiblingClones(dest, op_defs)

			# Cleanup temporary operator references from Phase 1
			def _cleanupRefs(defs):
				for d in defs:
					d.pop('_created_op', None)
					children = d.get('children', [])
					if children:
						_cleanupRefs(children)
			_cleanupRefs(op_defs)

			# Phase 9: Apply target COMP's own properties from TDXN.
			# Runs AFTER child creation so extension reinit (triggered by
			# recreating extension source DATs) has already happened --
			# this overwrites any defaults the extension set.
			if isinstance(tdn, dict):
				# Type validation (v1.1+) -- warn if destination type differs
				tdxn_type = tdn.get('type')
				if tdxn_type and dest.opType != tdxn_type:
					self._log(
						f'Type mismatch: TDXN expects {tdxn_type} but '
						f'destination is {dest.opType}', 'WARNING')

				# Custom parameters: the ones the target already had are
				# re-created (replace=True keeps their page position); the
				# ones Phase 0 made are not, so Par objects an extension
				# cached from them while the children built stay valid.
				# Values win either way.
				if target_custom:
					early = {id(d) for d in created_early}
					self._createCustomParsOnOp(dest, [
						d for d in target_custom if id(d) not in early])
					self._setCustomParValues(dest, target_custom)

				# Built-in parameters
				tdxn_params = tdn.get('parameters', {})
				for par_name, value in self._cloningFirst(tdxn_params):
					self._setParValue(dest, par_name, value)

				# Built-in parameter sequences (v1.3+)
				tdxn_sequences = tdn.get('sequences', {})
				for seq_name, blocks in tdxn_sequences.items():
					seq = self._getSequenceByName(dest, seq_name)
					if seq is None:
						self._log(f'Sequence "{seq_name}" not found on '
						          f'{dest.path}', 'WARNING')
						continue
					if not blocks:
						# See _expandSequences: never clamp an empty list
						# up to the minimum, it would destroy live blocks.
						self._log(
							f'Sequence "{seq_name}" on {dest.path} has an '
							f'empty block list in the TDXN -- leaving the live '
							f'blocks untouched', 'WARNING')
						continue
					try:
						seq.numBlocks = len(blocks)
						for i, block_data in enumerate(blocks):
							if not block_data:
								continue
							block = seq[i]
							for base_name, value in block_data.items():
								par = getattr(block.par, base_name, None)
								if par is None:
									try:
										par = block.par[base_name]
									except Exception:
										par = None
								if par is not None:
									self._setParValue(dest, par.name, value)
					except Exception as e:
						self._log(
							f'Failed to set sequence {seq_name} on '
							f'{dest.path}: {e}', 'WARNING')

				if tdn.get('read_only'):
					self._applyReadOnly(dest, tdn['read_only'])

				# Flags (v1.1+)
				tdxn_flags = tdn.get('flags', [])
				if tdxn_flags:
					if isinstance(tdxn_flags, list):
						for entry in tdxn_flags:
							if not _flagApplies(dest, str(entry).lstrip('-')):
								continue
							try:
								if entry.startswith('-'):
									setattr(dest, entry[1:], False)
								else:
									setattr(dest, entry, True)
							except Exception as e:
								self._log(
									f'Failed to set flag {entry} on '
									f'{dest.path}: {e}', 'DEBUG')
					elif isinstance(tdxn_flags, dict):
						for flag_name, value in tdxn_flags.items():
							if not _flagApplies(dest, flag_name):
								continue
							try:
								setattr(dest, flag_name, value)
							except Exception as e:
								self._log(
									f'Failed to set flag {flag_name} on '
									f'{dest.path}: {e}', 'DEBUG')

				# Color (v1.1+). Left out of a document that states its root
				# ('type'), it is the one TD gives the type: a rebuild keeps
				# this COMP, so its paint has to be undone. Not a tagged
				# COMP's: that paint is Embody's, and its own file holds it.
				tdxn_color = tdn.get('color')
				if (not tdxn_color and clear_first and tdn.get('type')
						and not self._hasTDXNTag(dest)
						and not self._hasTOXTag(dest)):
					tdxn_color = self.creationColor(dest)
				if tdxn_color:
					try:
						dest.color = tdxn_color
					except Exception as e:
						self._log(
							f'Failed to set color on {dest.path}: {e}',
							'DEBUG')

				# Tags (v1.1+)
				tdxn_tags = tdn.get('tags')
				if tdxn_tags:
					for tag in tdxn_tags:
						dest.tags.add(tag)

				# Comment (v1.1+)
				tdxn_comment = tdn.get('comment')
				if tdxn_comment is not None:
					dest.comment = tdxn_comment

				# Storage (v1.1+)
				self._applyStorage(dest, tdn.get('storage'))

			# Restore external connections captured before clear.
			# Also consume any stashed wires on dest.
			ext_restored = 0
			if captured_externals:
				try:
					ext_restored = self._restoreExternalConnections(
						dest, captured_externals)
				except Exception as e:
					self._log(
						f'External restore failed on {target_path}: {e}',
						'WARNING')
			for key in ('_tdn_external_wires', '_tdn_external_exports'):
				try:
					dest.unstore(key)
				except Exception:
					pass

			# Outermost import only: a nested tdn_ref import is mid-build.
			# Not while dest's cooking is off (an untrusted paste).
			still_erroring = []
			extensions_failed = []
			unapplied = {}
			exporters = []
			if _tdxn_seen is None:
				self._wireLate()
				exporters = list(dict.fromkeys(self._exporters))
				if dest.allowCooking:
					# extensions first: an expression that reads one clears
					# only when it recooks, and a Script CHOP cooks on its
					# own callbacks as its export flag turns on
					extensions_failed = self.reinitFailedExtensions(
						created, restored_shells)
				# then the exports: an expression may read what they drive
				inside = dest.path.rstrip('/') + '/'
				self.rearmExports(
					exporters, self._file_modes,
					rebuilt=lambda o: o.path.startswith(inside) and (
						o.path[len(inside):].split('/')[0] not in pre_existing))
				if dest.allowCooking:
					# dest too: a parameter of its own read while it stood
					# empty (a save, the frames before a rebuild at open)
					still_erroring = self.recookStaleErrors(
						[dest.path] + created, restored_shells)
				unapplied = self._settleUnapplied(retry=dest.allowCooking)

			# Warn about locked non-DATs this import created, only now that
			# every wire (external ones included) is back so sources trace;
			# shells left unfilled make tracing untrustworthy (issue #108).
			try:
				self._warnLockedNonDATs(
					dest, context='import', only=set(created),
					trace=restore_tdxn_shells)
			except Exception as e:
				self._log(f'Locked-content scan failed for {target_path}: '
						  f'{e}', 'WARNING')

			self._log(
				f'Imported {len(created)} operators into {target_path}',
				'SUCCESS')
			result = {
				'success': True,
				'destination': target_path,
				'created_count': len(created),
				'created_paths': created,
			}
			if restored_count:
				result['restored_file_links'] = restored_count
			if ext_restored:
				result['restored_external_connections'] = ext_restored
			if restored_shells:
				# Auditability: an import that rebuilt nested externalized
				# children from THEIR OWN files must say which -- any
				# unsaved live edits inside them were replaced by the disk
				# copies (review finding).
				result['restored_tdn_shells'] = restored_shells
			if still_erroring:
				result['still_erroring'] = still_erroring
			if extensions_failed:
				result['extensions_failed'] = extensions_failed
			if unapplied:
				result['unapplied_parameters'] = unapplied
			if _tdxn_seen is None and self._notCreated:
				result['not_created'] = list(self._notCreated)
			if exporters:
				# a caller that imports COMP by COMP binds them once more
				# when every COMP is back (rearmExports)
				result['exporters'] = exporters
			return result

		except Exception as e:
			self._log(f'Import failed: {e}', 'ERROR')
			ui.status = f'TDXN Import failed: {e}'
			# Clear any restore markers an aborted import stranded --
			# _pending_tdn_restore is skip-listed from serialization as
			# defence-in-depth, but a live stranded marker would still
			# trigger a surprise child re-import on the NEXT import of
			# this COMP (review blocker, 2026-08-12).
			try:
				self._restoreTDXNShells(dest, restore=False)
			except Exception:
				pass
			return {'error': f'Import failed: {e}'}
		finally:
			self._import_rebase = prev_import_rebase
			self._spawned_docks = prev_spawned_docks
			self._import_writer = prev_import_writer
			self._unapplied = prev_unapplied
			self._exporters = prev_exporters
			self._notCreated = prev_not_created
			self._file_modes = prev_file_modes
			self._late_wires = prev_late_wires
			# the creation probes an import asks for (_resetSpawnedFlags)
			self._cleanupScanWorkspace()

	def reinitFailedExtensions(self, created: list, shells: list = ()) -> list:
		"""Initialise again the extensions an import left failed.

		An extension read while its COMP was still being built (a bind, an
		expression, another extension's __init__) raises on what is not
		there yet. TD then holds the slot at None and never tries again, so
		the COMP stays dead until Re-Init (issue #209, the palette lister
		inside Function Store's sequencers; measured 2025.33230). Covers the
		COMPs the import built and everything inside them (a black-boxed
		clone's contents have no entry), each judged by _extensionFailed.
		Two passes, as recookStaleErrors: one extension may need another.
		Returns the paths still failing, each logged.
		"""
		still = []
		try:
			made = set(created)
			comps = {}
			for path in list(created) + list(shells):
				root = op(path)
				if (root is None or not root.isCOMP
						or (path in made and root.parent().path in made)):
					continue  # reached through the ancestor that was built
				for c in [root] + root.findChildren(type=COMP):
					comps[c.path] = c
			still = [c for c in comps.values() if self._extensionFailed(c)]
			for _ in range(2):
				for c in still:
					try:
						c.initializeExtensions()
					except Exception as e:
						self._log(f'Could not initialise the extensions of '
								  f'{c.path}: {e}', 'DEBUG')
				left = [c for c in still
						if c.valid and self._extensionFailed(c)]
				if len(left) == len(still):
					break
				still = left
		except Exception as e:
			self._log(f'Post-import extension check failed: {e}', 'WARNING')
		failed = [c.path for c in still if c.valid]
		for path in failed:
			self._log(
				f'An extension of {path} did not initialise after the import; '
				f'its error is on the COMP', 'WARNING')
		return failed

	@staticmethod
	def _extensionFailed(comp) -> bool:
		"""TD's state after an extension's __init__ raised: a script error
		on the COMP and a slot that names a class but holds no instance.
		The error is asked first: reading comp.extensions initialises a
		COMP nothing has read yet, and that is TD's to do. Never a COMP
		with cooking off: its extensions are code it must not run."""
		try:
			if not comp.allowCooking or not comp.scriptErrors(recurse=False):
				return False
			for i, ext in enumerate(comp.extensions):
				par = comp.par[f'ext{i}object']
				if ext is None and par is not None and (
						par.mode != ParMode.CONSTANT or str(par.val).strip()):
					return True
		except Exception:
			pass
		return False

	def recookStaleErrors(self, created: list, shells: list = ()) -> list:
		"""Force-cook the operators an import built that report an error.

		An operator cooks once on creation -- before the import wired it or
		filled the DAT its expression imports -- and keeps that cook's error
		("Not enough sources specified", "No input POP") until IT recooks:
		cooking its parent or a downstream operator does not clear it
		(measured 2025.33230; field 2026-10-24, issue #209).

		Only what the import created or refilled (`created` paths, the
		contents of `shells`), never an operator with no input and no
		expression (its error is its own: a device, a missing file). A COMP
		too: an error on one of its parameters (read while the module it
		imports did not compile) stays when the module is fine again, and
		its own cook runs none of its network (measured 2025.33230; issue
		#209, the Pathtracer's Samples). The second pass runs only when the
		first cleared something: an operator that recooked ahead of its
		upstream. Returns the paths still in error: a caller that imports
		COMP by COMP (project open, the save's restore) passes them back
		in once every COMP is built, since a reader of a nested TDXN COMP
		cooked here against an empty shell.
		"""
		stale = []
		try:
			built = [op(p) for p in created]
			for path in shells:
				shell = op(path)
				if shell is not None:
					built.extend(shell.findChildren())
			stale = [c for c in built
					 if c is not None and c.errors()
					 and (c.inputs or any(
						 p.mode != ParMode.CONSTANT for p in c.pars()))]
			for _ in range(2):
				for c in stale:
					try:
						c.cook(force=True)
					except Exception as e:
						self._log(f'Could not recook {c.path}: {e}', 'DEBUG')
				left = [c for c in stale if c.valid and c.errors()]
				if len(left) == len(stale):
					break
				stale = left
		except Exception as e:
			self._log(f'Post-import recook failed: {e}', 'WARNING')
		return [c.path for c in stale if c.valid]

	def exportingCHOPs(self) -> list:
		"""Every CHOP whose export flag is on. The save's strip reads them
		once for all the COMPs it empties: walking the project for each
		was 0.27 ms a COMP at 211 CHOPs, and grows with both (measured
		2026-12-05)."""
		return [c for c in root.findChildren(type=CHOP) if c.export]

	def exportersInto(self, comp: 'COMP',
					  chops: Optional[list] = None) -> list:
		"""Paths of the CHOPs outside `comp` that drive a parameter inside
		it: emptying or rebuilding comp destroys what they drive, and they
		have to be told to bind again (rearmExports). `chops` is an earlier
		exportingCHOPs(); one destroyed since is passed over."""
		inside = comp.path + '/'
		found = []
		for chop in (self.exportingCHOPs() if chops is None else chops):
			if not chop.valid or chop.path.startswith(inside):
				continue
			if any(p.owner.path.startswith(inside)
					for p in self._exportTargets(chop)):
				found.append(chop.path)
		return found

	@staticmethod
	def _exportTargets(chop) -> list:
		"""The parameters chop's exports take. A channel lists what it
		drives; an export table row that matches no channel takes its
		parameter all the same, and only the parameter knows (exportOP;
		TD's teapotExample, measured 2025.33230). TD reads a row's path
		as a sibling of the CHOP, '..' as its parent: neither op() call
		does both, so both are asked and a parameter another CHOP takes
		is not chop's."""
		targets = {}
		for chan in chop.chans():
			for p in chan.exports:
				targets[(p.owner.id, p.name)] = p
		if chop.par.exportmethod.eval() in ('datname', 'datindex'):
			table = chop.par.exporttable.eval()
			if table is not None and table.isDAT and table.numRows > 1:
				head = [c.val for c in table.row(0)]
				for r in range(1, table.numRows):
					row = dict(zip(head, (c.val for c in table.row(r))))
					if row.get('enable', '1') == '0':
						continue
					path = row.get('path') or ''
					for owner in (chop.parent().op(path), chop.op(path)):
						p = getattr(owner.par, row.get('parameter') or '',
									None) if owner is not None else None
						if p is not None and p.exportOP == chop:
							targets[(p.owner.id, p.name)] = p
							break
		return list(targets.values())

	def rearmExports(self, paths: list,
					 authored: Optional[dict] = None,
					 rebuilt: Optional[Callable] = None) -> None:
		"""Turn each CHOP's export flag on, off first where it is on: the
		CHOPs an import built (_deferExport) and the ones outside it that
		drive what it rebuilt (exportersInto).

		TD binds a CHOP's exports only as the flag turns on. A table that
		fills or an operator that is built afterwards is never picked up,
		and a recook does not help (measured 2025.33230; issue #209, field
		2026-12-05). Off hands a driven parameter back the mode it had, on
		takes it again. A DAT's export flag binds by itself.

		On also takes a parameter whose author set an expression or a
		constant over the export (TD's Widget menus). Those get their mode
		back: the ones live right now, and the ones the import's file set
		(`authored`, _file_modes), which a file never does for a parameter
		left to its export. An operator `rebuilt` says the import built is
		not read live: a table row takes a new parameter (exportOP) before
		the flag binds it, so it looks set over the export when it is not.
		"""
		for path in dict.fromkeys(paths):
			chop = op(path)
			if chop is None or not chop.isCHOP:
				continue
			try:
				live = {}
				if chop.export:
					live = {(p.owner.id, p.name): p.mode
							for p in self._exportTargets(chop)
							if p.mode != ParMode.EXPORT
							and not (rebuilt and rebuilt(p.owner))}
				chop.export = False
				chop.export = True
				if not (live or authored):
					continue
				for p in self._exportTargets(chop):
					key = (p.owner.id, p.name)
					mode = live.get(key)
					if mode is None and authored:
						mode = authored.get(key)
					if mode is not None and p.mode != mode:
						p.mode = mode
			except Exception as e:
				self._log(f'Could not bind the exports of {path} again: {e}',
						  'WARNING')

	def importNetworkFromFile(self, file_path: str, target_path: str = '/',
							   clear_first: bool = False) -> dict[str, Any]:
		"""
		Load a .tdn JSON file from disk and import it into a COMP.

		Args:
			file_path: Path to the .tdn file on disk
			target_path: Destination COMP path (default '/')
			clear_first: Delete all existing children before importing
		"""
		if not file_path:
			self._log('No TDXN file specified', 'WARNING')
			ui.status = 'TDXN Import: No file specified'
			return {'error': 'No TDXN file specified'}

		import os
		if not os.path.isfile(file_path):
			self._log(f'TDXN file not found: {file_path}', 'ERROR')
			ui.status = f'TDXN Import: File not found -- {file_path}'
			return {'error': f'TDXN file not found: {file_path}'}

		try:
			with open(file_path, 'r', encoding='utf-8') as f:
				tdxn_data = tdxn_load(f.read())
		except Exception as e:
			self._log(f'Invalid TDXN file: {e}', 'ERROR')
			ui.status = f'TDXN Import: Invalid TDXN -- {e}'
			return {'error': f'Invalid TDXN file: {e}'}

		self._log(f'Importing from {file_path} into {target_path}...', 'INFO')
		return self.ImportNetwork(target_path, tdxn_data, clear_first=clear_first)

	# =========================================================================
	# EXPORT INTERNALS
	# =========================================================================

	def _exportChildren(self, parent_op, options, depth):
		"""Recursively export children of a COMP."""
		max_depth = options.get('max_depth')
		if max_depth is not None and depth > max_depth:
			return []

		# Embody's COMP and tracking table are Embody state, never part of
		# the COMP that holds them; inlined, Embody alone was ~600 ops and
		# every tracked row rewrote the user's file (issue #176). Read once
		# per export, not per COMP.
		owned = options.get('embody_owned')
		if owned is None:
			owned = options['embody_owned'] = (
				self.ownerComp.ext.Embody.embodyOwnedPaths())

		result = []
		for child in self._exportableChildren(parent_op, depth, owned):
			# every child is written, an untouched one as a bare entry: the
			# importer clears what TD created inside a COMP before it builds
			# the listed children, so an entry left out is an operator lost
			op_data = self._exportSingleOp(child, options, depth)
			if op_data is not None:
				result.append(op_data)

		return result

	def _exportableChildren(self, parent_op, depth: int, owned) -> list:
		"""The children of parent_op an export writes as operator entries.
		The sync walk (_exportChildren) and the async one (_collectAllPaths)
		both ask here, so one network gives one file either way."""
		children = list(parent_op.children)

		# Detect accumulated companion duplicates (e.g. timer1_callbacks1,
		# timer1_callbacks2) left over from previous import cycles.
		# Signal: name minus trailing digits yields a sibling with the same
		# OPType, and both are docked to the same target operator.
		sibling_map = {c.name: c for c in children}
		skip = set()
		for child in children:
			name = child.name
			base = name.rstrip('0123456789')
			if base == name or base not in sibling_map:
				continue
			sibling = sibling_map[base]
			if sibling.opType != child.opType:
				continue
			if (child.dock is not None and sibling.dock is not None
					and child.dock.path == sibling.dock.path):
				skip.add(name)
				# The drop is unchanged, but content no file keeps and the
				# original does not share is then in no .tdxn either: WARNING
				# (issue #109). A copy of the original stays INFO. Once per
				# (path, level) per instance: this runs on every read too.
				unique = (child.family == 'DAT'
						  and self._datContentDisposition(child, False)
						  == 'embedded'
						  and TDXNExt._datHasContent(child)
						  and not TDXNExt._datSameContent(child, sibling))
				key = (child.path, 'WARNING' if unique else 'INFO')
				if key in self._companion_drop_logged:
					continue
				self._companion_drop_logged.add(key)
				if unique:
					self._log(
						f'Skipping duplicate companion {child.path} (original: '
						f'"{base}") -- its content is saved nowhere else and '
						f'will not be in the .tdxn; merge it into "{base}" or '
						f'rename it to keep it', 'WARNING')
				else:
					self._log(
						f'Skipping duplicate companion "{name}" '
						f'(original: "{base}")', 'INFO')

		result = []
		for child in children:
			# Skip system/internal paths (exact match or children)
			if child.path in SYSTEM_PATHS or child.path.startswith(
					_SYSTEM_PATH_PREFIXES):
				continue
			if child.path in owned:
				continue

			# Annotations are captured only by the `annotations:` section
			# (_exportAnnotations); an op-list entry would double-capture
			# ~180 lines of default-par noise each. Import rebuilds from
			# `annotations:` (Phase 7a).
			if child.type == 'annotate':
				continue

			# Excluded COMPs are invisible to TDXN -- but only at depth 0,
			# where the strip/clear passes preserve them. A nested excluded
			# COMP is NOT preserved, so skipping it here while strip
			# destroys it = data loss; serialize it as normal content and
			# warn that the tag had no effect at this depth.
			if self._hasExcludeTag(child):
				if depth == 0:
					continue
				self._log(
					f'Excluded COMP {child.path} is nested under a '
					f'non-excluded COMP -- whole-subtree exclusion only '
					f'applies to direct children of a TDXN boundary. It will '
					f'be serialized as normal content. Tag the intervening '
					f'COMP(s), or make it a direct child, to exclude it.',
					'WARNING')

			if child.name not in skip:
				result.append(child)

		return result

	def _missingCustomParDefs(self, dest, defs: list) -> list:
		"""The flat custom-par defs whose group `dest` lacks. A sequence's
		template pars go with their header: present when the header is."""
		if not defs:
			return []
		have = {pg.name for pg in dest.customParGroups}
		return [d for d in defs
				if (d.get('sequence') or d.get('name')) not in have]

	def _exportedColor(self, target) -> Optional[list]:
		"""The node colour to write, or None when it is the one TD gave this
		type at creation: that varies by type and build (0.67 for most, 0.55
		for a Button COMP on 2025.33230), and a fixed grey dropped every
		colour near it. A type with no probe writes its colour."""
		color = self._authoredColor(target)
		created = self._creationState(target)['color']
		if created is None or self._colorsDiffer(color, created):
			return [round(c, 4) for c in color]
		return None

	def _authoredColor(self, target) -> tuple:
		"""Node colour to serialize: EmbodyExt.authoredColor, the live colour
		when Embody cannot answer (an export must never fail on a colour)."""
		try:
			return self.ownerComp.ext.Embody.authoredColor(target)
		except Exception:
			return tuple(target.color)

	def _dropChildOwnedPars(self, data: dict, target: 'COMP',
							ref: str) -> None:
		"""A tdn_ref/tox_ref entry is placement only. The child's own file owns
		its custom pars (import Phase 0 creates them before its children) and a
		.tox reload replaces them (verified TD 2025.33230), so a copy here only
		doubled the parent and churned on every value. Their sequences go too:
		a shell without the pars logs 'Sequence not found' for each block.
		While the child's file is missing the copy stays: it is the only one."""
		try:
			if not self.ownerComp.ext.Embody.buildAbsolutePath(ref).is_file():
				return
		except Exception:
			return
		data.pop('custom_pars', None)
		seqs = data.get('sequences')
		if not seqs:
			return
		custom = {p.name for p in target.customPars if p.style == 'Sequence'}
		kept = {k: v for k, v in seqs.items() if k not in custom}
		if kept:
			data['sequences'] = kept
		else:
			del data['sequences']

	def _exportSingleOp(self, target, options, depth, recurse=True):
		"""Export a single operator to a dict. Which operators are written
		is _exportableChildren's call alone, never a check here: the async
		walk passes depth 0 for every operator."""
		# Per-op re-assert of the repair scope (see _relativeOPValue).
		self._export_root_path = options.get('root_path', self._export_root_path)
		data = {
			'name': target.name,
			# opType everywhere, never OPType: TD lets a promoted extension
			# member of that name replace it (T3D set 'noiseT3D', and the
			# COMP could not be created again; issue #209)
			'type': target.opType,
		}

		# Parameters (built-in, non-default only)
		params = self._exportBuiltinParams(target)
		if params:
			data['parameters'] = params

		read_only = self._exportReadOnly(target)
		if read_only:
			data['read_only'] = read_only

		# Built-in parameter sequences (v1.3+)
		sequences = self._exportBuiltinSequences(target)
		if sequences:
			data['sequences'] = sequences

		# Custom parameters (always all of them)
		custom_pars = self._exportCustomPars(target)
		if custom_pars:
			data['custom_pars'] = custom_pars

		# Flags (non-default only)
		flags = self._exportFlags(target)
		if flags:
			data['flags'] = flags

		text = self._fieldText(target)
		if text is not None:
			data['panel'] = {'field': text}

		# Position (omit if at origin [0, 0])
		if target.nodeX != 0 or target.nodeY != 0:
			data['position'] = [target.nodeX, target.nodeY]

		# Size: left out only for 200x100 on a type created at that size
		# (a TOP resized to 200x100 came back at its own 130x90)
		size = (target.nodeWidth, target.nodeHeight)
		if (size != DEFAULT_NODE_SIZE
				or size != self._creationState(target)['size']):
			data['size'] = list(size)

		color = self._exportedColor(target)
		if color:
			data['color'] = color

		# Comment
		if target.comment:
			data['comment'] = target.comment

		# Tags. OP.tags is a SET, so serializing it unsorted reorders the
		# block between exports and every 2+-tag operator shows a phantom
		# diff on each save (field 2026-08-27, moonshine output.tdn).
		# Import is order-independent (.add() into a set), and the rest of
		# Embody already sorts -- see EmbodyExt._computeTDXNFingerprint.
		tags = sorted(target.tags)
		if tags:
			data['tags'] = tags

		# Docking (omit when not docked)
		if target.dock is not None:
			dock_op = target.dock
			if dock_op.parent() == target.parent():
				data['dock'] = dock_op.name
			else:
				data['dock'] = dock_op.path

		# Storage (all serializable entries, skipping transient/internal keys)
		if options.get('include_storage', True):
			storage = self._exportStorage(target)
			if storage:
				data['storage'] = storage
		else:
			# Preserve Embody control keys even when storage is excluded
			storage = self._exportStorage(target)
			control_keys = {k: v for k, v in storage.items()
							if k in ('embed_dats_in_tdn', 'embed_storage_in_tdn')}
			if control_keys:
				data['storage'] = control_keys

		# Operator connections (left/right wires)
		connections = self._exportConnections(target)
		if connections:
			data['inputs'] = connections

		# COMP connections (top/bottom wires)
		if hasattr(target, 'inputCOMPConnectors'):
			comp_conns = self._exportCompConnections(target)
			if comp_conns:
				data['comp_inputs'] = comp_conns

		# DAT content: _datContentDisposition is the one rule, shared with
		# EmbodyExt's save-time check so the two cannot disagree (issue #109).
		if target.family == 'DAT':
			disposition = self._datContentDisposition(
				target, options.get('include_dat_content', True))
			if disposition == 'embedded':
				content_data = self._exportDATContent(target)
				if content_data:
					data.update(content_data)
			elif disposition == 'generated':
				data['dat_read_only'] = True

		# Emit child-reference metadata for COMPs whose contents are
		# managed by a separate file (TDXN/TOX externalization, or a
		# palette clone). This runs even when recurse=False (async
		# modular export) so the resulting shell carries a tdn_ref /
		# tox_ref / palette_clone marker instead of an unmarked empty
		# COMP. Without this, async exports of a parent containing
		# externalized children produce shells that look like normal
		# leaf COMPs and the importer cannot tell them apart.
		if target.isCOMP:
			# Blackbox eligibility = classified AND restorable. A palette
			# clone whose master is disabled/unresolvable exports fully --
			# there is nothing to re-clone from on rebuild.
			is_palette = self._isRestorablePaletteClone(target)
			handling = self._resolvePaletteHandling(target) if is_palette else None
			if is_palette and handling == 'blackbox':
				data['palette_clone'] = True
				# Palette clones diff against the CLONE SOURCE's values,
				# not p.default (they can differ, e.g. buttontype) --
				# else user values matching p.default drop from export
				# and are lost on rebuild.
				clone_source_params = self._getCloneSourceDiffs(target)
				if clone_source_params:
					if 'parameters' not in data:
						data['parameters'] = {}
					data['parameters'].update(clone_source_params)
				# clone/enablecloning are KEPT in the export: a blackboxed
				# entry has no children in the .tdn, so a rebuilt shell can
				# only refill itself by re-cloning -- stripping the clone
				# reference (as older versions did) left rebuilds empty.
				# The import side applies them only when the created op
				# didn't auto-set its own clone (see _applyPaletteCloneRef),
				# which keeps stale references in old files harmless.
			elif self._isSiblingCloneBlackbox(target):
				# Sibling clone black box (2026-09-16): an enabled clone whose
				# master is a sibling COMP writes its parameters (clone,
				# enablecloning, custom pars) and no children. Import Phase 3
				# sets the clone and TD refills it before Phase 5 wires its
				# connectors; TD re-syncs on every later master change and
				# Phase 8.7 pulses a re-sync anyway. Masters, immune clones
				# and clones of non-sibling masters export in full.
				pass
			elif (own := self._ownFileRef(
					target, options.get('embed_all')))[0]:
				# The child's network is in its own .tdxn or .tox: write the
				# pointer and stop, or its internals would be in two files.
				data[own[0]] = own[1]
				self._dropChildOwnedPars(data, target, own[1])
			elif recurse:
				max_depth = options.get('max_depth')
				if max_depth is None or depth < max_depth:
					children = self._exportChildren(
						target, options, depth + 1)
					# an empty list is a statement: the importer then clears
					# what TD creates inside this type (the torus1 an author
					# deleted from a Geometry COMP came back)
					if children or self._creationState(
							target)['spawns'] is not False:
						data['children'] = children
					comp_annotations = self._exportAnnotations(
						target, options.get('include_storage', True))
					if comp_annotations:
						data['annotations'] = comp_annotations
			elif (target.path in options.get('inline_comps', ())
					and self._creationState(target)['spawns'] is not False):
				# async: _assembleHierarchy replaces it when there are any
				data['children'] = []

		return data

	# =====================================================================
	# Divergent defaults - correct for p.default lying
	# =====================================================================

	def _loadDivergentDefaults(self):
		"""Load creation defaults, checking sources in priority order:

		1. CatalogManager (already populated from .embody/ catalog file)
		2. Embedded divergent_defaults tableDAT (bootstrap for known builds)
		3. Empty dict (on-the-fly fallback handles unknown types)
		"""
		self._divergent_loaded = True

		# Priority 1: CatalogManager may have already populated us
		if self._divergent_defaults:
			return

		self._divergent_defaults = {}

		# Priority 2: Try loading from .embody/ catalog file
		import json, os
		build_str = f'{app.version}.{app.build}'
		try:
			catalog_mgr = self.ownerComp.ext.CatalogManager
			catalog_path = catalog_mgr._getCatalogPath(build_str)
			if os.path.isfile(catalog_path):
				catalog = catalog_mgr._readCatalog(catalog_path)
				if catalog:
					self._divergent_defaults = catalog
					self._log(
						f'Loaded catalog from .embody/ for build '
						f'{build_str} ({len(catalog)} types)', 'DEBUG')
					return
		except Exception:
			pass

		# Priority 3: Fall back to embedded tableDAT
		table = self.ownerComp.op('divergent_defaults')
		if table is None or table.numRows < 2:
			return

		headers = [table[0, c].val for c in range(table.numCols)]
		build_cols = headers[3:]  # Skip op_type, par_name, style

		if build_str in build_cols:
			col_name = build_str
		elif build_cols:
			col_name = build_cols[-1]
			self._log(
				f'Divergent defaults: no column for build {build_str}, '
				f'using {col_name}', 'DEBUG')
		else:
			return

		col_idx = headers.index(col_name)

		for row_idx in range(1, table.numRows):
			op_type = table[row_idx, 0].val
			par_name = table[row_idx, 1].val
			style = table[row_idx, 2].val
			val_str = table[row_idx, col_idx].val

			if not val_str:
				continue

			val = self._deserializeDivergentValue(val_str, style)

			if op_type not in self._divergent_defaults:
				self._divergent_defaults[op_type] = {}
			self._divergent_defaults[op_type][par_name] = val

		self._log(
			f'Loaded divergent defaults from tableDAT: '
			f'{len(self._divergent_defaults)} op types from column '
			f'{col_name}', 'DEBUG')

	@staticmethod
	def _deserializeDivergentValue(val_str, style):
		"""Convert a stored divergent default string back to a typed value."""
		if style in ('Float', 'XY', 'XYZ', 'XYZW', 'UV', 'UVW', 'WH',
					 'RGB', 'RGBA'):
			try:
				return float(val_str)
			except ValueError:
				return val_str
		if style == 'Int':
			try:
				return int(val_str)
			except ValueError:
				return val_str
		if style == 'Toggle':
			return val_str == 'True'
		return val_str

	def _getDivergentDefaults(self, op_type):
		"""Get divergent defaults for an op type, loading if needed.

		Returns a dict of {par_name: creation_value} for params where
		p.default lies, or an empty dict if none.

		If the table loaded successfully, a missing op_type means "no
		divergent defaults for this type" - return {} without probing.
		On-the-fly probing only runs when the table has no data at all
		(missing DAT, empty table, or no build columns).
		"""
		if not self._divergent_loaded:
			self._loadDivergentDefaults()
		# If table loaded, trust it: missing type = no divergences
		if self._divergent_defaults:
			return self._divergent_defaults.get(op_type, {})
		# No table data - fall back to on-the-fly probing
		return self._getCreationValueOnTheFly(op_type)

	def _getCreationValueOnTheFly(self, op_type):
		"""Create a temp op, find params where val != default, cache result.

		This is the fallback when the divergent_defaults table doesn't
		have a column for the current TD build.
		"""
		if op_type in self._runtime_creation_cache:
			return self._runtime_creation_cache[op_type]

		vals = {}
		try:
			import td as _td
			cls = getattr(_td, op_type, None)
			if cls is not None:
				temp = self._scanWorkspace().create(cls, '_probe')
				try:
					for p in temp.pars():
						if p.isCustom or p.readOnly or p.sequence is not None:
							continue
						if p.name in SKIP_PARAMS:
							continue
						style = p.style
						if style in SKIP_BUILTIN_STYLES or style in ACTION_STYLES:
							continue
						try:
							if p.val != p.default:
								# Skip name-dependent values
								if '_probe' not in str(p.val):
									vals[p.name] = p.val
						except Exception:
							pass
				finally:
					temp.destroy()
		except Exception as e:
			# retried once, at the next export, as in _creationState
			self._creation_probe_failed.add(op_type)
			self._log(
				f'On-the-fly default probe failed for {op_type}: {e}',
				'WARNING')

		self._runtime_creation_cache[op_type] = vals
		return vals

	def _creationState(self, target):
		"""Per-OPType creation state, probed from one throwaway instance.

		'flags': DEFAULT_FLAGS creation values (they vary by type:
		geometryCOMP creates render/display ON, so diffing against the
		global table dropped "render off"). 'explicit': built-in pars whose
		creation state par.default cannot stand in for -- created in
		expression or bind mode (a Button COMP's clone, a CHOP's rate) or
		named after the operator (a Timer CHOP's callbacks). An author's
		constant on one is state even when it equals par.default.
		'read_only': built-in pars TD creates locked (a USD COMP's parent
		shortcut); any other lock is an author's.
		'values': creation values of _PROBED_CREATION_PARS. 'color', 'size':
		the node colour and size it is created with; 'spawns': TD creates
		operators inside it, read straight after create() (of 41 COMP types
		on 2025.33230 only the Time COMP fills later, and it is a /sys
		clone, black-boxed). All three None when there is no probe.
		'docks': {name suffix: (OPType, {par: value})} of the DATs TD docks
		to it, the constants that are not at par.default (_spawnedExplicit).
		'sequences': whether the type has a built-in sequence at all (True
		without a probe). Cached for the extension lifetime. A probe that raised falls back
		to DEFAULT_FLAGS and nothing else, and is retried once, at the next
		export, so one bad moment cannot flip a file for the session.
		create() alone opens no device and binds no port: 48 device and
		network types stayed at totalCooks 0 (measured 2026-12-02, 2025.33230).
		"""
		op_type = target.opType
		cached = self._creation_state_cache.get(op_type)
		if cached is not None:
			return cached

		state = {'flags': dict(DEFAULT_FLAGS), 'explicit': frozenset(),
				 'values': {}, 'color': None, 'size': None, 'spawns': None,
				 'read_only': frozenset(), 'docks': {}, 'sequences': True}
		try:
			import td as _td
			cls = getattr(_td, op_type, None)
			if cls is None:
				self._log(
					f'No creation-state probe for {op_type}: TD has no '
					f'class of that name, so it is compared with '
					f'par.default', 'WARNING')
			else:
				temp = self._scanWorkspace().create(cls, '_flagprobe')
				try:
					for flag_name in DEFAULT_FLAGS:
						if not _flagApplies(temp, flag_name):
							continue
						try:
							state['flags'][flag_name] = bool(
								getattr(temp, flag_name))
						except Exception:
							pass
					for name in _PROBED_CREATION_PARS:
						par = getattr(temp.par, name, None)
						if par is not None:
							state['values'][name] = par.val
					explicit = set()
					read_only = set()
					for p in temp.pars():
						try:
							if p.isCustom:
								continue
							if (p.mode != ParMode.CONSTANT
									or temp.name in str(p.val)):
								explicit.add(p.name)
							if p.readOnly:
								read_only.add(p.name)
						except Exception:
							pass  # one unreadable par must not cost the type
					state['explicit'] = frozenset(explicit)
					state['read_only'] = frozenset(read_only)
					state['sequences'] = bool(list(temp.seq))
					state['color'] = tuple(temp.color)
					state['size'] = (temp.nodeWidth, temp.nodeHeight)
					state['spawns'] = bool(temp.isCOMP and temp.children)
					state['docks'] = {
						d.name[len(temp.name):]: (d.opType, {
							p.name: p.val for p in d.pars()
							if not p.isCustom and p.mode == ParMode.CONSTANT
							and p.val != p.default})
						for d in temp.docked if d.name.startswith(temp.name)}
				finally:
					temp.destroy()
		except Exception as e:
			# without the probe this type falls back to par.default and
			# the issue #209 losses return for it: for this export only
			self._creation_probe_failed.add(op_type)
			self._log(
				f'Creation-state probe failed for {op_type}: {e}', 'WARNING')

		self._creation_state_cache[op_type] = state
		return state

	def _spawnedExplicit(self, target) -> frozenset:
		"""Built-in pars of a companion DAT that TD spawns away from the
		default an export compares with (a GLSL TOP's pixel DAT has
		Edit/View Extension at 'frag'). Written even at that default: left
		out, the rebuild kept TD's value (issue #209). Empty for anything
		that is not `<host><suffix>` docked to the host that spawns it."""
		host = target.dock
		if host is None or not target.name.startswith(host.name):
			return frozenset()
		spawned = self._creationState(host)['docks'].get(
			target.name[len(host.name):])
		if not spawned or spawned[0] != target.opType:
			return frozenset()
		defaults = self._defaults_cache[target.opType]
		return frozenset(
			name for name, value in spawned[1].items()
			if name in defaults
			and self._valuesDiffer(value, defaults[name]))

	def _scanWorkspace(self) -> 'COMP':
		"""The throwaway COMP the creation probes build in, made on demand."""
		if self._scan_workspace is None or not self._scan_workspace.valid:
			self._scan_workspace = self.ownerComp.create(
				baseCOMP, '_defaults_workspace')
			self._scan_workspace.viewer = False
		return self._scan_workspace

	def _cleanupScanWorkspace(self):
		"""Destroy the on-the-fly scan workspace if it exists."""
		if self._scan_workspace is not None:
			try:
				self._scan_workspace.destroy()
			except Exception:
				pass
			self._scan_workspace = None

	def _beginExport(self) -> None:
		"""Per-export reset, for the sync and the async export alike.

		Live-op caches only: _seq_default_blocks_cache and the creation
		probes survive exports (creation constants; a per-export clear
		would re-pay one create/destroy per OPType on every save). A probe
		that FAILED is dropped so it is retried: one bad moment must not
		write fallback state for the rest of the session. Once: a type TD
		cannot create here (heliosdacCHOP, field 2026-12-02) would pay a
		failing create() and a WARNING at every export.
		"""
		self._defaults_cache.clear()
		self._exportable_cache.clear()
		self._seen_pars_cache.clear()
		self._omit_warned.clear()
		self._clone_children_cache.clear()
		retry = self._creation_probe_failed - self._creation_probe_retried
		self._creation_probe_retried |= retry
		self._creation_probe_failed.clear()
		for failed in retry:
			self._creation_state_cache.pop(failed, None)
			self._runtime_creation_cache.pop(failed, None)
		if self._ANNOTATION_PROBE in retry:
			self._annotation_creation = None

	def creationColor(self, target) -> Optional[tuple]:
		"""The node colour TD gives a new operator of target's type, None
		when it cannot be probed. For callers outside an export: the probe
		workspace is removed before returning, never left inside Embody."""
		try:
			return self._creationState(target)['color']
		except Exception:
			return None
		finally:
			self._cleanupScanWorkspace()

	def _getCreationDefault(self, op_type, par_name, par):
		"""Get the true creation default for a parameter.

		Checks the divergent defaults catalog first, falls back to p.default.
		"""
		divergent = self._getDivergentDefaults(op_type)
		if par_name in divergent:
			return divergent[par_name]
		return par.default

	# Reserved tdn_exclude:<name> target -- a DAT's live CONTENT rather than a
	# parameter. For ops whose rows are runtime state with no authored value
	# (the log FIFO, a status readout): the "content exists nowhere else on
	# disk" safety net below would otherwise capture them on every export, and
	# a ring buffer rewrites the .tdn on every save.
	_DAT_CONTENT_EXCLUDE = 'dat_content'

	def _datContentExcluded(self, target) -> bool:
		"""Is this DAT's content opted out via tdn_exclude:dat_content?"""
		try:
			prefix = str(self.ownerComp.par.Tdxnexcludetag.eval()).strip()
			if not prefix:
				return False
			return f'{prefix}:{TDXNExt._DAT_CONTENT_EXCLUDE}' in target.tags
		except Exception:
			return False

	def _tagOmittedParNames(self, target):
		"""Par names excluded from value export by the operator's own
		tdn_exclude:<name> tags -- the project-side opt-out for runtime
		state (negotiated ports, session file paths; field 2026-08-24).
		Same prefix par as the whole-COMP exclude tag; the bare tag
		(no colon) never matches here. Top-level pars only;
		constant-mode values are what get omitted (an expression/bind
		is a reference, not leaked state -- same doctrine as
		_scrubTransientPars). Unknown or sequence-block names WARN
		once per export so a typo cannot silently no-op.
		"""
		try:
			tags = target.tags
			if not tags:
				return set()
			prefix = str(self.ownerComp.par.Tdxnexcludetag.eval()).strip()
			if not prefix:
				return set()
			marker = prefix + ':'
			names = set()
			for t in tags:
				if not t.startswith(marker):
					continue
				name = t[len(marker):].strip()
				if not name:
					continue
				if name == TDXNExt._DAT_CONTENT_EXCLUDE:
					# Reserved: handled by _datContentExcluded, not a par.
					continue
				warn_key = (target.path, name)
				par = getattr(target.par, name, None)
				if par is None:
					if warn_key not in self._omit_warned:
						self._omit_warned.add(warn_key)
						self._log(
							f'par-exclusion tag "{t}" names unknown '
							f'parameter on {target.path} -- nothing '
							f'omitted', 'WARNING')
					continue
				if par.sequence is not None:
					if warn_key not in self._omit_warned:
						self._omit_warned.add(warn_key)
						self._log(
							f'par-exclusion tag "{t}": "{name}" on '
							f'{target.path} is a sequence parameter '
							f'-- not omittable', 'WARNING')
					continue
				names.add(name)
			return names
		except Exception:
			return set()

	def _buildParCache(self, target):
		"""Build per-OPType cache of exportable parameter names and defaults.

		On the first operator of each OPType, we iterate all parameters and
		record which are exportable (non-custom, non-skip) and their default
		values. readOnly is NOT a reason to skip: it is per operator, so one
		locked `rows` dropped that parameter from every List COMP in the
		export, and a lock is authored state besides (issue #209). Subsequent operators of the same type skip all
		those per-parameter attribute checks (isCustom, readOnly, style) and
		default lookups -- replacing ~4 Python-to-C++ bridge calls per parameter
		with a single Python dict lookup.

		Uses the divergent defaults catalog to correct for params where
		TD's p.default doesn't match the actual creation value (e.g.
		cameraCOMP tz: p.default=0 but creation value is 5).
		"""
		op_type = target.opType
		self._exportable_cache[op_type] = {}
		self._defaults_cache[op_type] = {}
		self._seen_pars_cache[op_type] = set()
		for p in target.pars():
			self._cachePar(target, p)

	def _cachePar(self, target, p) -> None:
		"""Classify one parameter of target's type into the
		caches. Also for a name the type's first operator lacked: a plugin
		operator's parameters are its plugin's, one Audio VST CHOP's are
		not another's (issue #209, TD's audioAnalysis)."""
		op_type = target.opType
		self._seen_pars_cache[op_type].add(p.name)
		# custom on an operator no page can be added to: a plugin's, which
		# _exportCustomPars never writes (TD's audioAnalysis)
		if ((p.isCustom and hasattr(target, 'appendCustomPage'))
				or p.sequence is not None or p.name in SKIP_PARAMS
				or p.style in SKIP_BUILTIN_STYLES):
			return
		probed = self._creationState(target)['values']
		divergent = self._getDivergentDefaults(op_type)
		self._exportable_cache[op_type][p.name] = p.style in ACTION_STYLES
		self._defaults_cache[op_type][p.name] = probed.get(
			p.name, divergent.get(p.name, p.default))

	def _exportBuiltinParams(self, target):
		"""Export non-default built-in parameter values.

		Uses per-OPType caching to avoid redundant cross-bridge calls for
		isCustom, readOnly, style, and default on every parameter. For 412
		operators with ~100 params each, this eliminates ~160,000 bridge calls.
		"""
		op_type = target.opType
		if op_type not in self._exportable_cache:
			self._buildParCache(target)

		exportable = self._exportable_cache[op_type]
		defaults = self._defaults_cache[op_type]
		explicit = (self._creationState(target)['explicit']
					| self._spawnedExplicit(target))
		params = {}
		omit = self._tagOmittedParNames(target)

		seen = self._seen_pars_cache[op_type]
		for p in target.pars():
			name = p.name
			if name not in seen:
				self._cachePar(target, p)
			if name not in exportable:
				continue
			# Embody's link on a COMP it tracks: the table row is its record
			if name == 'externaltox' and (
					self._hasTOXTag(target) or self._hasTDXNTag(target)):
				continue

			try:
				mode = p.mode
				if mode == ParMode.EXPRESSION:
					params[name] = '=' + p.expr
				elif mode == ParMode.BIND:
					params[name] = self._getParRef(p)
				elif mode == ParMode.CONSTANT:
					# An action par ships no constant (see
					# _exportCustomParGroup).
					if name in omit or exportable[name]:
						continue
					current = p.val
					default = defaults.get(name)
					# Written even at par.default, or the import leaves
					# the creation expression or name in place (issue
					# #209; see _creationState).
					# and under a CHOP's export, where no entry means the
					# export has the parameter (rearmExports)
					if (name in explicit
							or self._valuesDiffer(current, default)
							or p.exportOP is not None):
						params[name] = self._serializeValue(current)
				# Skip EXPORT mode (set by the exporter op, not importable)
			except Exception as e:
				self._log(f'Error reading param {name} on {target.path}: {e}', 'DEBUG')

		return params

	def _exportReadOnly(self, target):
		"""Built-in parameters whose lock is not the one TD created them with.

		True when every built-in is locked (the palette locks whole
		operators), else a list: 'rows' locked by its author, '-parentshortcut'
		unlocked from a creation lock (_creationState). None when nothing
		differs. Custom parameters carry theirs in their definition. Embody
		sets and clears the lock on `file` and `externaltox` of an operator
		it tracks, so those two are never written for one.
		"""
		created = self._creationState(target)['read_only']
		pars = target.pars()
		locked = {p.name for p in pars if p.readOnly and not p.isCustom}
		if locked == created:
			return None
		if len(locked) == len(pars) - len(target.customPars):
			return True
		managed = set()
		try:
			if 'file' in locked and target.tags & set(
					self.ownerComp.ext.Embody.getTags('DAT')):
				managed.add('file')
			if 'externaltox' in locked and (
					self._hasTOXTag(target) or self._hasTDXNTag(target)):
				managed.add('externaltox')
		except Exception as e:
			self._log(f'Lock ownership check failed on {target.path}: {e}',
					  'DEBUG')
		return (sorted(locked - created - managed)
				+ sorted('-' + n for n in created - locked)) or None

	def _exportBuiltinSequences(self, target, scrub_transient=True):
		"""Export built-in parameter sequences with non-default block data.

		Discovers via ITERATING `target.seq` (the importer's path);
		pars()+isSequence misses sequences on an uncooked POP (measured
		2026-07-25, fresh linePOP -- dropped a populated sequence,
		Moonshine v6.0.157).

		ORDERING CONTRACT: enumerating target.seq MATERIALIZES the block
		pars -- list(target.seq) must run before the pars()-based
		grouping or the sequence is found empty (guarded by
		test_exporter_finds_sequences_on_an_untouched_uncooked_pop).

		Returns {seq_name: [block_data, ...]}; only sequences with a
		non-default numBlocks or block value.
		"""
		sequences = {}
		seen = set()
		# enumerating target.seq cooks target, and a first cook runs what
		# it drives (a legacy field's callbacks): only where there is one
		if not self._creationState(target)['sequences']:
			return sequences

		# Runtime-status sequences (A-50): same registry the custom-par
		# exporter consults, scoped by the comp's global OP shortcut.
		try:
			transient_names = self.ownerComp.ext.Embody._transientParNames(
				target)
		except Exception:
			transient_names = frozenset()

		try:
			all_seqs = list(target.seq)
		except Exception as e:
			self._log(f'Could not enumerate sequences on {target.path}: {e}',
			          'WARNING')
			return sequences

		for seq in all_seqs:
			if seq is None or seq.name in seen:
				continue
			seen.add(seq.name)

			seq_data = self._exportSequenceBlocks(target, seq)
			# Truthiness, not `is not None`: an empty list is unimportable
			# (TD refuses numBlocks=0), so it must never reach the file.
			# scrub_transient=False is the LIVE-read path (get_op): a runtime
			# status sequence must report its real values there, while an
			# EXPORT still ships none of them (A-50).
			if scrub_transient and seq_data and seq.name in transient_names:
				# Registered runtime-status sequence (A-50): ship no
				# session values. At the type-default block count the
				# whole key is omitted (default-omission, the amendment's
				# 'so the sequence is omitted'); a non-default count keeps
				# [{}]*len -- list length is the import-side numBlocks and
				# an empty list would mean numBlocks=0, which TD refuses.
				if (len(seq_data)
						== self._getDefaultSequenceBlockCount(target, seq)):
					seq_data = None
				else:
					seq_data = [{} for _ in seq_data]
			if seq_data:
				sequences[seq.name] = seq_data

		if not scrub_transient:
			# a live read ends no export: _freshBlockValues' probe workspace
			# would stay inside Embody and reach its next save
			self._cleanupScanWorkspace()
		return sequences

	def _exportSequenceBlocks(self, target, seq):
		"""Export blocks for a single sequence.

		Returns list of block dicts ({base_name: value}), or None if
		the sequence is entirely at defaults and can be omitted.

		Note: TD creates new wrapper objects for p.sequenceBlock on each
		access, so identity (``is``) and equality (``==``) comparisons
		fail. We compare by block index instead.
		"""
		# Group sequence parameters by block index
		block_pars = {}  # {block_index: [par, ...]}
		for p in target.pars():
			if p.sequence is None or p.sequence.name != seq.name:
				continue
			if p.isSequence:
				continue  # Skip the header par
			sb = p.sequenceBlock
			if sb is None:
				continue
			idx = sb.index
			block_pars.setdefault(idx, []).append(p)

		blocks = []
		has_any_nondefault = False
		fresh = self._freshBlockValues(target, seq, seq.numBlocks) or {}

		for block in seq.blocks:
			block_data = {}
			for p in block_pars.get(block.index, []):
				base_name = self._getSequenceBaseName(p, seq)
				# an action par ships no constant (see _exportCustomParGroup)
				value = (self._getParRef(p) if p.style in ACTION_STYLES
						 else self._getParValue(p))

				if value is not None:
					if p.name in fresh:
						differs = self._valuesDiffer(value, fresh[p.name])
					elif fresh:
						# a par no fresh operator has: other state added it
						# (a Line POP's colour attribute adds colour pars to
						# its points). Nothing says what a rebuild leaves it
						# at, and par.default did not: the palette histogram's
						# white line came back black (2025.33550).
						differs = True
					else:
						differs = self._valuesDiffer(
							value, self._serializeValue(self._getCreationDefault(
								target.opType, p.name, p)))
					if differs:
						block_data[base_name] = value
						has_any_nondefault = True

			blocks.append(block_data)

		if not blocks:
			# An empty read is never exportable: TD refuses numBlocks=0 on
			# any sequence with a 1-block minimum, so `name: []` would be a
			# document our own reader rejects (and diff_tdn would then
			# report the COMP permanently changed). Omit it and say so --
			# a silent omission here would be indistinguishable from a
			# sequence legitimately sitting at defaults.
			self._log(
				f'Sequence "{seq.name}" on {target.path} read back zero '
				f'blocks -- omitting it rather than writing an unimportable '
				f'empty list', 'WARNING')
			return None

		default_count = self._getDefaultSequenceBlockCount(target, seq)

		if len(blocks) == default_count and not has_any_nondefault:
			return None

		return blocks

	def _freshBlockValues(self, target, seq, n: int) -> Optional[dict]:
		"""{par name: serialized value} of seq's block pars on a NEW operator
		of target's type holding n blocks: what the importer's numBlocks = n
		leaves before it sets anything.

		par.default cannot stand in. A block is created at one set of values
		(a GLSL TOP's vector at 1 1 1 1) and, once its operator has been
		loaded from a file, reports block 0's defaults (0.5 0 0 0): an
		authored 0 read as the default, was left out and came back 1 (issue
		#209; measured 2025.33230). None for a sequence the type is not
		created with (a custom one) or a probe that failed; the caller then
		compares with par.default. One probe fills every sequence of the type
		at its creation count; kept for the session.
		"""
		op_type = target.opType
		key = (op_type, seq.name, n)
		if key in self._seq_fresh_cache:
			return self._seq_fresh_cache[key]
		builtin = self._seq_builtin_names.get(op_type)
		if builtin is not None and seq.name not in builtin:
			return None
		probe = None
		try:
			probe = self._scanWorkspace().create(op_type, '_seqprobe')
			# listing the sequences materializes their block pars first
			# (see _exportBuiltinSequences)
			seqs = [s for s in probe.seq if s is not None]
			self._seq_builtin_names[op_type] = frozenset(
				s.name for s in seqs)
			for s in seqs:
				if s.name == seq.name:
					s.numBlocks = n
			values = {}
			for p in probe.pars():
				if p.sequence is None or p.isSequence:
					continue
				values.setdefault(p.sequence.name, {})[p.name] = (
					self._getParRef(p) if p.style in ACTION_STYLES
					else self._getParValue(p))
			for s in seqs:
				self._seq_fresh_cache.setdefault(
					(op_type, s.name, s.numBlocks), values.get(s.name, {}))
		except Exception as e:
			self._log(f'Sequence value probe failed for {op_type}: {e}',
					  'DEBUG')
		finally:
			if probe is not None:
				try:
					probe.destroy()
				except Exception:
					pass
		return self._seq_fresh_cache.setdefault(key, None)

	@staticmethod
	def _getSequenceBaseName(par, seq):
		"""Extract base name from a sequence parameter's full name.

		E.g., 'comb2oper' with seq.name='comb' -> 'oper'
		"""
		after_prefix = par.name[len(seq.name):]
		return after_prefix.lstrip('0123456789')

	def _getDefaultSequenceBlockCount(self, target, seq):
		"""Get default numBlocks for a sequence on this op type.

		Probed from a throwaway instance (the _defaultComputeShaderText
		pattern), cached per (OPType, seq_name) for the session; 1 when
		the probe cannot run. The old hardcoded 1 exported [{}]*N for
		any all-default sequence above 1 block (field 2026-08-24).
		"""
		cache_key = (target.opType, seq.name)
		if cache_key not in self._seq_default_blocks_cache:
			self._probeSequenceDefaults(target)
		return self._seq_default_blocks_cache.get(cache_key, 1)

	def _probeSequenceDefaults(self, target):
		"""Record creation-default numBlocks for every sequence on
		target's op type from a throwaway instance -- created and
		destroyed inside ownerComp, invisible to exports because the
		walk snapshots child lists first (_exportChildren). One create
		per OPType per session; on failure (engine/license-gated
		types) each live sequence falls back to 1.
		"""
		op_type = target.opType
		throwaway = None
		try:
			throwaway = self.ownerComp.create(op_type)
			for s in throwaway.seq:
				if s is not None:
					self._seq_default_blocks_cache[(op_type, s.name)] = (
						s.numBlocks)
		except Exception as e:
			self._log(
				f'Sequence-default probe failed for {op_type}: {e}',
				'DEBUG')
		finally:
			if throwaway is not None:
				try:
					throwaway.destroy()
				except Exception:
					pass
		try:
			for s in target.seq:
				if s is not None:
					self._seq_default_blocks_cache.setdefault(
						(op_type, s.name), 1)
		except Exception:
			pass

	def _exportCustomPars(self, target):
		"""Export ALL custom parameters grouped by page.

		Returns a dict keyed by page name, where each value is a list of
		parameter definitions (without the 'page' field -- the key IS the page).

		For custom sequences: only the sequence header and the block 0 template
		parameters are exported as custom par definitions. Per-block instance
		parameters (block index > 0) are skipped -- their values are stored in
		the operator's `sequences` key by `_exportBuiltinSequences`. The
		template par's `name` field is normalized to its base name (the
		original capitalized form, e.g. `Itemlabel` instead of `Items0itemlabel`)
		so import can call `page.appendStr('Itemlabel')` correctly.
		"""
		# only where a page can be authored (COMPs, Script operators): TD
		# calls a POP's point page custom once the operator came from a
		# .toe or .tox, and the entry then changed with how it was made
		if not hasattr(target, 'appendCustomPage'):
			return {}

		# Runtime-status scrub (A-50), scoped by global OP shortcut (user
		# comps get empty sets). Registered pars record their RESTING
		# value (never par.default -- Status's '' is unreachable); omit
		# names drop the value key, definition ships. Registries live on
		# EmbodyExt; never cache the ext reference.
		try:
			embody_ext = self.ownerComp.ext.Embody
			transient = embody_ext._transientParNames(target)
			omit_names = embody_ext._tdxnValueOmitNames(target)
		except Exception:
			transient = {}
			omit_names = frozenset()
		# Project-side per-par opt-out (tdn_omit tags) joins the
		# registry omit set: definition ships, constant value does not.
		omit_names = frozenset(omit_names) | self._tagOmittedParNames(target)

		pages_dict = {}
		seen_names = set()
		tracked = self._hasTDXNTag(target)

		for page in target.customPages:
			page_pars = []
			for p in page.pars:
				if p.name in seen_names:
					continue

				# Skip per-block instance parameters (block index > 0).
				# Only block 0 represents the template; the rest are
				# auto-generated by TD's sequence machinery.
				sb = p.sequenceBlock
				if sb is not None and sb.index > 0:
					seen_names.add(p.name)
					continue

				# Get the tuplet (group of related pars)
				try:
					group = p.tuplet
				except Exception as e:
					self._log(f'Could not get tuplet for {p.name}: {e}', 'DEBUG')
					group = (p,)

				# Mark all pars in this group as seen
				for gp in group:
					seen_names.add(gp.name)

				# Export the group as a single definition (without page)
				par_def = self._exportCustomParGroup(page, group)
				if par_def:
					# For sequence template pars, normalize the name to its
					# base form (strip "{seqName}0" prefix). The base name
					# must start with an uppercase letter for appendStr/etc.
					if sb is not None and sb.index == 0 and p.sequence is not None:
						# the group's name, not its first component's: a
						# tuplet written as 'Cameratx' came back Cameratxx
						# (issue #209)
						base = par_def['name'][
							len(p.sequence.name):].lstrip('0123456789')
						# Capitalize first letter to satisfy TD's naming
						if base:
							base = base[0].upper() + base[1:]
							par_def['name'] = base
							par_def['sequence'] = p.sequence.name
							# Sequence template values are stored in
							# the `sequences` key, not `value` here
							par_def.pop('value', None)
							par_def.pop('values', None)
					par_name = par_def.get('name')
					# a tracked COMP's stamp values live in the table, and
					# Date changes at every save; on an untracked COMP a
					# page that survives the filter below keeps them
					stamp = (tracked and page.name == 'About'
							 and self.isStampDef(par_def))
					if par_name in transient or par_name in omit_names or stamp:
						# A-50 scrub: definition ships, session value does
						# not. Skip expression/bind values ('='/'~' encodes
						# the mode INTO the value -- scrubbing destroys the
						# reference) and tuplet 'values' lists.
						existing = par_def.get('value')
						is_ref = (isinstance(existing, str)
						          and existing[:1] in ('=', '~'))
						if not is_ref and 'values' not in par_def:
							if par_name in transient:
								resting = transient[par_name]
								if resting is None:
									par_def.pop('value', None)
								else:
									par_def['value'] = resting
							else:
								par_def.pop('value', None)
					page_pars.append(par_def)

			# an empty page too: a placeholder its author made, and the
			# pages after it keep their place (issue #209)
			pages_dict[page.name] = page_pars

		# Filter Embody-managed About pages (metadata lives in
		# externalizations.tsv): a page that is ONLY the per-comp metadata
		# stamp carries no authored content. A page with anything more --
		# including the Embody COMP's own About page -- keeps its
		# definitions; churning stamp VALUES are omitted above, never by
		# deleting definitions.
		about = pages_dict.get('About')
		if about and all(self.isStampDef(d) for d in about):
			pages_dict.pop('About', None)

		return pages_dict

	@staticmethod
	def isStampDef(par_def: dict) -> bool:
		"""True for the definition of one of Embody's About stamps: its
		name, its style and one component (a tuplet shares both). The
		caller knows the page (EmbodyExt.isStamp)."""
		style = _EMBODY_ABOUT_PARS.get(par_def.get('name'))
		return (style is not None and par_def.get('style') == style
				and 'size' not in par_def)

	# Standard defaults TD assigns to newly created custom parameters
	_STANDARD_DEFAULTS = {0, 0.0, '', False}

	def _exportCustomParGroup(self, page, group):
		"""Export a custom parameter group (tuplet) definition."""
		first_par = group[0]
		style = first_par.style
		base_name = self._getGroupBaseName(first_par, group)

		par_def = {
			'name': base_name,
			'style': style,
		}

		# Label -- only if different from name
		if first_par.label != base_name:
			par_def['label'] = first_par.label

		# Size for multi-component parameters (Float/Int with size > 1)
		if len(group) > 1 and style in ('Float', 'Int'):
			par_def['size'] = len(group)
		else:
			# Suffix styles: TD reports style 'RGBA' for both RGB (3) and
			# RGBA (4) groups, and 'XYZW' for XY/XYZ/XYZW. Record the true
			# arity when it differs from the style's full component count
			# so the importer appends the right variant even when the
			# group has no exported values.
			style_suffixes = STYLE_SUFFIXES.get(style)
			if style_suffixes and len(group) != len(style_suffixes):
				par_def['size'] = len(group)

		# Section break
		if first_par.startSection:
			par_def['startSection'] = True

		# Default and numeric range are PER-COMPONENT: every member of a
		# tuplet carries its own default/min/max/norm range, so reading
		# group[0] alone dropped every other component (issue #96). Scalar
		# when the group agrees, list when it does not; a scalar broadcasts
		# on import, which is also how pre-6.2.11 files read back.
		default_val = self._exportGroupDefault(group)
		if default_val is not None:
			par_def['default'] = default_val
		if first_par.isNumber:
			for attr, standard in (
					('min', 0), ('max', 1),
					('clampMin', False), ('clampMax', False),
					('normMin', 0), ('normMax', 1)):
				attr_val = self._exportGroupAttr(group, attr, standard)
				if attr_val is not None:
					par_def[attr] = attr_val

		# Menu entries
		if first_par.isMenu:
			if first_par.menuSource:
				# Dynamically populated -- store the source, not the entries
				par_def['menuSource'] = first_par.menuSource
			else:
				# Manually defined -- store entries
				names = list(first_par.menuNames)
				labels = list(first_par.menuLabels)
				par_def['menuNames'] = names
				if labels != names:
					par_def['menuLabels'] = labels

		# readOnly / help / enable are per-Par, not per-group: reading
		# first_par alone exported one component's value for the whole
		# tuplet, the same class as the range attributes above (issue #96).
		read_only = self._exportGroupAttr(group, 'readOnly', False)
		if read_only is not None:
			par_def['readOnly'] = read_only

		# Password masking: authored definition state, never exported, so it
		# was silently lost (differential round-trip probe 2026-09-04). TD
		# allows SETTING it on custom Str/Int/Float only; the member exists on
		# every Par and reads False elsewhere, so the helper omits it.
		password_val = self._exportGroupAttr(group, 'password', False)
		if password_val is not None:
			par_def['password'] = password_val

		# Style clone immunity: when True the par DEFINITION is left alone on
		# a clone sync instead of being matched to the master. Never exported,
		# so a reconstructed cloned COMP got clobbered on its next sync
		# (differential round-trip probe 2026-09-04).
		style_immune = self._exportGroupAttr(group, 'styleCloneImmune', False)
		if style_immune is not None:
			par_def['styleCloneImmune'] = style_immune

		# bindRange routes min/max/clamp/norm to the bind master. Never
		# exported, so a bound par rebuilt with it False and silently took its
		# own range back (differential round-trip probe 2026-09-04).
		bind_range = self._exportGroupAttr(group, 'bindRange', False)
		if bind_range is not None:
			# Tuplet-wide in TD (probed 2026-09-04), and the schema pins a
			# scalar. Collapse defensively: if TD ever lets components
			# disagree, emit a valid file and say so rather than writing a
			# list the published schema rejects.
			if isinstance(bind_range, list):
				self._log(
					f'bindRange disagrees across the {base_name} tuplet '
					f'({bind_range}); TD treats it as tuplet-wide -- '
					f'exporting {bool(bind_range[0])}', 'WARNING')
				bind_range = bool(bind_range[0])
			par_def['bindRange'] = bind_range

		# Default expression / bind: authored definition state, distinct from
		# the constant `default` AND from the par's live expr/bindExpr. Raw
		# strings -- the '='/'~' shorthand encodes value/values only.
		default_expr = self._exportGroupAttr(group, 'defaultExpr', '')
		if default_expr is not None:
			par_def['defaultExpr'] = default_expr
		default_bind = self._exportGroupAttr(group, 'defaultBindExpr', '')
		if default_bind is not None:
			par_def['defaultBindExpr'] = default_bind
		default_mode = self._exportGroupDefaultMode(group)
		if default_mode is not None:
			par_def['defaultMode'] = default_mode

		# Help text
		help_val = self._exportGroupAttr(group, 'help', '')
		if help_val is not None:
			par_def['help'] = help_val

		# Conditional greying: enableExpr wins, else a static enable=False.
		# Neither was exported before (TDXN review 2026-08-30).
		# Both are per-component, so they are NOT mutually exclusive across a
		# tuplet: one component can carry an expression while another is
		# statically disabled. Suppressing `enable` whenever any component had
		# an expr lost that second component's state.
		enable_expr = self._exportGroupAttr(group, 'enableExpr', '')
		if enable_expr is not None:
			par_def['enableExpr'] = enable_expr
		enable_val = self._exportGroupAttr(group, 'enable', True)
		if enable_val is not None:
			par_def['enable'] = enable_val

		# Action pars never serialize a CONSTANT: an export catching a
		# Pulse in flight writes `value: true` and import re-fires it on
		# every load (shipped twice, v6.0.243/244; _setParValue refuses one
		# too). An expression or bind is authored wiring and does ship
		# (issue #209).
		if style in ACTION_STYLES:
			ref = self._getParRef(first_par)
			if ref is not None:
				par_def['value'] = ref
			return par_def

		# Current values -- only if different from default
		if len(group) == 1:
			val = self._getParValue(first_par)
			if val is not None:
				default_val = self._serializeValue(first_par.default)
				# under a CHOP's export too: see _exportBuiltinParams
				if (self._valuesDiffer(val, default_val)
						or first_par.exportOP is not None):
					par_def['value'] = val
		else:
			values = []
			has_non_default = False
			for i, gp in enumerate(group):
				v = self._getParValue(gp)
				values.append(v)
				if v is not None:
					d = self._serializeValue(gp.default)
					if self._valuesDiffer(v, d) or gp.exportOP is not None:
						has_non_default = True
			if has_non_default:
				par_def['values'] = values

		return par_def

	def _exportGroupDefault(self, group):
		"""Serialized default of a tuplet: scalar, per-component list, or None.

		None when every component sits at a standard default (the field is
		then omitted). Same scalar-vs-list contract as _exportGroupAttr.
		"""
		vals = []
		for p in group:
			try:
				vals.append(self._serializeValue(p.default))
			except Exception:
				return None
		if not vals:
			return None
		try:
			if all(v in self._STANDARD_DEFAULTS for v in vals):
				return None
		except TypeError:
			pass
		if all(v == vals[0] for v in vals):
			return vals[0]
		return vals

	def _exportGroupDefaultMode(self, group):
		"""Per-component default MODE, as ParMode names.

		Ships whenever a defaultExpr/defaultBindExpr is set, not only when the
		mode is non-CONSTANT: assigning either auto-flips defaultMode, so a par
		authored with a default expression but forced back to CONSTANT would
		otherwise reconstruct as EXPRESSION and reset to the wrong value
		(probed 2026-09-04).
		"""
		try:
			names = [getattr(p.defaultMode, 'name', str(p.defaultMode))
					 for p in group]
			has_expr = any((getattr(p, 'defaultExpr', '')
							or getattr(p, 'defaultBindExpr', ''))
						   for p in group)
		except Exception:
			return None
		if not names:
			return None
		if all(n == 'CONSTANT' for n in names) and not has_expr:
			return None
		if all(n == names[0] for n in names):
			return names[0]
		return names

	def _exportGroupAttr(self, group, attr, standard):
		"""One definition attribute read across a whole tuplet.

		Returns None when every component holds TD's standard value, the
		scalar when the group agrees, else the per-component list.
		"""
		try:
			vals = [getattr(p, attr) for p in group]
		except Exception:
			return None
		if not vals or all(v == standard for v in vals):
			return None
		if all(v == vals[0] for v in vals):
			return vals[0]
		return vals

	@staticmethod
	def _getParRef(p):
		"""'=expr' or '~bind' shorthand when p is in that mode, else None."""
		mode = p.mode
		if mode == ParMode.EXPRESSION:
			return '=' + p.expr
		if mode == ParMode.BIND:
			# None on a bind with no expression (measured 2025.33230)
			return '~' + (p.bindExpr or '')
		return None

	def _getParValue(self, p):
		"""Get current value/expr/bind for a parameter. Returns serialized form."""
		try:
			if p.mode == ParMode.EXPRESSION:
				return '=' + p.expr
			elif p.mode == ParMode.BIND:
				return self._getParRef(p)
			elif p.mode == ParMode.CONSTANT:
				if p.isOP:
					# p.val, never p.eval(): the resolved OP's str() is an
					# absolute path, and None (unresolved name, pattern)
					# was dropped as a default. See _relativeOPValue (#132).
					return self._serializeValue(self._relativeOPValue(p))
				return self._serializeValue(p.eval())
			return None
		except Exception as e:
			self._log(f'Error reading value for param {p.name}: {e}', 'DEBUG')
			return None

	# Absolute OP references (#132). Through 6.2.56 a sequence-block or
	# custom OP par exported as str(p.eval()), an absolute path, so a COMP
	# rebuilt from that file points into its SOURCE (a clone drives the
	# master). The repair rewrites an in-root absolute value relative to
	# its owner: on export (_relativeOPValue, a live COMP already rebuilt
	# from a bad file) and on import (_rebaseImportedOPValue, the file).
	# Scope, narrow on purpose: those two par classes only (top-level
	# built-ins were always written as authored -- an absolute one is the
	# user's); one literal path only (a pattern or multi-op value stays
	# as authored: op() matches its first token); never at root '/' (no
	# outside). Lexical, so a tdn_ref shell's target need not exist yet.

	@staticmethod
	def _isLiteralOpPath(value: str) -> bool:
		"""One absolute op path: no pattern characters, whitespace
		(a multi-op value), empty, '.' or '..' segments."""
		if not value.startswith('/') or any(c in value for c in ' \t*?[]'):
			return False
		return all(seg not in ('', '.', '..') for seg in value[1:].split('/'))

	@staticmethod
	def _pathUnderRoot(value: str, root_path: Optional[str]) -> Optional[str]:
		"""Suffix of literal absolute path `value` strictly below
		`root_path`; None when outside, not literal, at the root itself,
		or the root is '/'."""
		root = (root_path or '').rstrip('/')
		if not root or not TDXNExt._isLiteralOpPath(value):
			return None
		if value.startswith(root + '/'):
			return value[len(root) + 1:]
		return None

	@staticmethod
	def _relativeOpPath(owner_path: str, target_path: str) -> str:
		"""OP.relativePath from paths alone: a reference resolves against
		the owner's parent network, and a COMP reaching its own descendant
		needs './'. Pinned to the live method by test_tdxn_op_refs."""
		if target_path.startswith(owner_path + '/'):
			return './' + target_path[len(owner_path) + 1:]
		return posixpath.relpath(
			target_path, posixpath.dirname(owner_path) or '/')

	def _relativeOPValue(self, p: 'Par') -> str:
		"""p.val, with an absolute path inside the export root rewritten
		owner-relative (repair; see the #132 note above). Read-only: the
		live parameter heals on its next reconstruction."""
		val = p.val
		if (not isinstance(val, str) or not val.startswith('/')
				or TDXNExt._pathUnderRoot(val, self._export_root_path) is None):
			return val
		try:
			rel = TDXNExt._relativeOpPath(p.owner.path, val)
		except Exception as e:
			self._log(f'Left {p.owner.path}.{p.name} = {val!r} absolute: {e}',
					  'DEBUG')
			return val
		self._log(f'Rebased {p.owner.path}.{p.name}: {val!r} -> {rel!r}', 'DEBUG')
		return rel

	def _rebaseImportedOPValue(self, par: 'Par', value: str) -> str:
		"""A pre-fix file's absolute value remapped onto the destination
		(repair; see the #132 note above). Anything else as authored."""
		rebase = self._import_rebase
		if not rebase or not value.startswith('/'):
			return value
		try:
			if not (par.isOP and (par.isCustom or par.sequence is not None)):
				return value
			source_root, dest = rebase
			suffix = TDXNExt._pathUnderRoot(value, source_root)
			if not suffix:
				return value
			rel = TDXNExt._relativeOpPath(par.owner.path, f'{dest.path}/{suffix}')
		except Exception as e:
			self._log(f'Left {par.owner.path}.{par.name} = {value!r} absolute: '
					  f'{e}', 'DEBUG')
			return value
		self._log(f'Rebased {par.owner.path}.{par.name}: {value!r} -> {rel!r}',
				  'DEBUG')
		return rel

	def _exportFlags(self, target):
		"""Export flags that differ from defaults as a string array.

		Flags with a default of False are listed by name when True.
		Flags with a default of True are listed with a '-' prefix when False.
		Example: ['viewer', 'display'] or ['-expose', '-render']

		Defaults are per-OPType creation values (_creationState),
		not the global DEFAULT_FLAGS table -- object COMPs create with
		render/display ON, so only a per-type baseline round-trips a
		user's render-off/display-off correctly.
		"""
		flags = []
		defaults = self._creationState(target)['flags']
		for flag_name, default_val in defaults.items():
			if not _flagApplies(target, flag_name):
				continue
			try:
				actual = getattr(target, flag_name)
				if actual != default_val:
					if default_val:
						# True-default flag set to False: use '-' prefix
						flags.append('-' + flag_name)
					else:
						flags.append(flag_name)
			except Exception as e:
				self._log(f'Error reading flag {flag_name} on {target.path}: {e}', 'DEBUG')
		return flags

	def _exportStorage(self, target) -> dict:
		"""target's storage as the `storage` block, keys sorted.

		Left out: SKIP_STORAGE_KEYS, and a value no file can carry, named
		once (_warnStorageSkip). TDStoreTools containers go under _DEPEND_KEY.
		"""
		try:
			raw_storage = target.storage
		except Exception:
			return {}

		if not raw_storage:
			return {}

		result = {}
		depend = {}
		# Sorted: dict order is insertion order, so a store/unstore cycle
		# reordered the storage: block and produced a phantom diff (the
		# same class the sorted-tags fix closed).
		for key, value in sorted(raw_storage.items(), key=lambda kv: str(kv[0])):
			# _DEPEND_KEY as a live key is what an older build left behind
			if key in SKIP_STORAGE_KEYS or key == _DEPEND_KEY:
				continue
			try:
				if not isinstance(key, str):
					raise TypeError('non-string key')
				name = str.__str__(key)
				if (type(value).__name__ in _DEPEND_TYPES
						and hasattr(value, 'getRaw')):
					depend[name] = self._serializeDepend(target, name, value)
				else:
					result[name] = self._serializeStorageValue(value, target)
			except Exception as e:
				# Any failure costs this key only, never the COMP's export.
				self._warnStorageSkip(target, key, value, e)
		if depend:
			result[_DEPEND_KEY] = depend
		return result

	def _serializeDepend(self, target, name: str, value) -> dict:
		"""A TDStoreTools container as {$type: <class>, $value: <raw>}.

		A DependDict goes item by item: one item no file can carry (an
		operator, an object) costs that item, and the StorageManager gives
		it its default again at the next init.
		"""
		kind = type(value).__name__
		raw = value.getRaw()
		if kind != 'DependDict':
			return {'$type': kind,
					'$value': self._serializeStorageValue(raw, target)}
		items = {}
		for k, v in sorted(raw.items(), key=lambda kv: str(kv[0])):
			try:
				if not isinstance(k, str):
					raise TypeError('non-string key')
				items[str.__str__(k)] = self._serializeStorageValue(v, target)
			except Exception as e:
				self._warnStorageSkip(target, f'{name}.{k}', v, e)
		return {'$type': kind, '$value': items}

	def _warnStorageSkip(self, target, key, value, err) -> None:
		"""Say once per session that a storage value is not in the file."""
		seen = (str(key), type(value).__name__)
		level = 'DEBUG' if seen in self._storage_skip_warned else 'WARNING'
		self._storage_skip_warned.add(seen)
		self._log(
			f'Storage "{key}" on {target.path} holds a '
			f'{type(value).__name__} a .tdxn cannot carry ({err}): it is '
			f'not in the file and is gone after a rebuild', level)

	def _restoreDependStorage(self, target, depend) -> None:
		"""Put a _DEPEND_KEY block back as TDStoreTools containers.

		A StorageManager adopts whatever sits under its key at init and
		keeps that object, so a DependDict already there is refilled in
		place, never replaced; keys the file lacks are left alone.
		"""
		if not isinstance(depend, dict):
			return
		import TDStoreTools
		for key, wrapped in depend.items():
			if key in SKIP_STORAGE_KEYS:
				continue
			try:
				kind = wrapped['$type']
				if kind not in _DEPEND_TYPES:
					raise TypeError(f'unknown container {kind!r}')
				value = self._deserializeStorageValue(wrapped['$value'], target)
				existing = target.storage.get(key)
				if (kind == 'DependDict'
						and type(existing).__name__ == 'DependDict'):
					for k, v in value.items():
						existing[k] = v
				else:
					target.store(key, getattr(TDStoreTools, kind)(value))
			except Exception as e:
				self._log(
					f'Failed to restore storage key "{key}" '
					f'on {target.path}: {e}', 'WARNING')

	def _serializeStorageValue(self, value, owner=None):
		"""Convert a storage value to a JSON-safe representation.

		Primitive types (str, int, float, bool, None) are stored directly.
		Collections (list, dict) are recursed. Non-JSON types (tuple, set,
		bytes) use a $type/$value wrapper. An operator is its path relative
		to `owner`, the operator whose storage holds it. Unserializable types
		raise TypeError.

		CONTRACT: every scalar returned is an EXACT bool/int/float/str. The
		YAML dumper represents by exact type, so a subclass that passes
		isinstance (np.float64, np.str_, an IntEnum) fails at DUMP time,
		outside _exportStorage's per-key catch, and takes the whole COMP's
		export with it (issue #209).
		"""
		if value is None:
			return None
		# NumPy scalars (duck-typed: numpy is not imported here) unwrap to
		# their Python value. An array, a matrix or a datetime stays skipped:
		# .item() would bring it back as a different type than was stored.
		if (type(value).__module__ == 'numpy'
				and getattr(value, 'ndim', None) == 0
				and type(value).__name__ not in (
					'ndarray', 'datetime64', 'timedelta64')):
			value = value.item()
		if isinstance(value, bool):
			return value
		if isinstance(value, int):
			return int(value)
		if isinstance(value, float):
			if math.isnan(value) or math.isinf(value):
				# int(inf) raises OverflowError, which escaped the
				# caller's catch and aborted the WHOLE export for one
				# value (TDXN review 2026-08-30). Skip it like nan.
				raise ValueError('non-finite float')
			# as stored: rounding to ten places and writing a whole float
			# as an int turned a matrix a hair off identity into ints, and
			# 1.0 came back 1 (issue #209). A parameter's value may round;
			# this is the user's data.
			return float(value)
		if isinstance(value, str):
			# str.__str__, not str(): a (str, Enum) member's str() is its
			# qualified name, not its value.
			return str.__str__(value)
		if isinstance(value, list):
			return [self._serializeStorageValue(v, owner) for v in value]
		if isinstance(value, dict):
			result = {}
			for k, v in value.items():
				if not isinstance(k, str):
					raise TypeError(f'Non-string dict key: {type(k).__name__}')
				result[str.__str__(k)] = self._serializeStorageValue(v, owner)
			return result
		if isinstance(value, tuple):
			return {
				'$type': 'tuple',
				'$value': [self._serializeStorageValue(v, owner) for v in value]
			}
		if isinstance(value, set):
			items = sorted(value, key=lambda x: (type(x).__name__, x))
			return {
				'$type': 'set',
				'$value': [self._serializeStorageValue(v, owner) for v in items]
			}
		if isinstance(value, bytes):
			import base64
			return {
				'$type': 'bytes',
				'$value': base64.b64encode(value).decode('ascii')
			}
		# what TD's own components keep in storage (a camera's transform,
		# a value its readers depend on): each was named in the log and
		# gone after a rebuild (issue #209)
		if isinstance(value, tdu.Dependency):
			return {
				'$type': 'Dependency',
				'$value': self._serializeStorageValue(value.peekVal, owner)
			}
		if isinstance(value, tdu.Matrix):
			return {'$type': 'Matrix', '$value': [float(v) for v in value.vals]}
		# a camera component's pivot is a Vector (palette sweep 2026-12-06)
		for kind, comps in _TDU_VECTOR_KINDS:
			if isinstance(value, getattr(tdu, kind)):
				return {'$type': kind,
						'$value': [float(getattr(value, c)) for c in comps]}
		# stoner's project COMP, bitwigSong's timer (palette sweep
		# 2026-12-06); TD remaps one the same way when it copies a COMP
		if isinstance(value, OP) and owner is not None:
			return {'$type': 'OP', '$value': _pathFrom(owner, value)}
		raise TypeError(f'Cannot serialize {type(value).__name__}')

	def _deserializeStorageValue(self, value, owner=None):
		"""Convert a JSON storage value back to a Python object.

		Handles the $type/$value wrappers _serializeStorageValue writes; an
		operator resolves from `owner`, and is None where it is missing.
		"""
		if value is None:
			return None
		if isinstance(value, bool):
			return value
		if isinstance(value, (int, float)):
			return value
		if isinstance(value, str):
			return value
		if isinstance(value, list):
			return [self._deserializeStorageValue(v, owner) for v in value]
		if isinstance(value, dict):
			if '$type' in value and '$value' in value and len(value) == 2:
				type_name = value['$type']
				raw = value['$value']
				if type_name == 'tuple':
					return tuple(
						self._deserializeStorageValue(v, owner) for v in raw)
				elif type_name == 'set':
					return set(
						self._deserializeStorageValue(v, owner) for v in raw)
				elif type_name == 'bytes':
					import base64
					return base64.b64decode(raw)
				elif type_name == 'Dependency':
					return tdu.Dependency(
						self._deserializeStorageValue(raw, owner))
				elif type_name == 'Matrix':
					return tdu.Matrix(list(raw))
				elif type_name in dict(_TDU_VECTOR_KINDS):
					return getattr(tdu, type_name)(*raw)
				elif type_name == 'OP':
					found = owner.op(raw) if (
						owner is not None and isinstance(raw, str)) else None
					if found is None:
						self._log(
							f'Storage on {getattr(owner, "path", "?")} names '
							f'operator {raw!r}, which is not there: None in '
							f'its place', 'WARNING')
					return found
				else:
					self._log(
						f'Unknown $type "{type_name}" in storage, '
						f'treating as plain dict', 'WARNING')
			return {
				k: self._deserializeStorageValue(v, owner)
				for k, v in value.items()
			}
		return value

	def _exportAnnotations(self, parent_op, storage: bool = True):
		"""Export annotations (comment, networkbox, annotate) from a COMP.

		Returns a list of annotation dicts. Only non-default properties
		are included to keep .tdn files compact.
		"""
		try:
			annotations = parent_op.findChildren(
				type=annotateCOMP, depth=1, includeUtility=True)
		except Exception:
			return []

		if not annotations:
			return []

		# Issue #86: the shipped Embot template keeps its parts; a LIVE bot
		# standing anywhere else never reaches disk. See
		# VIZ_BOT_ANNOTATION_PREFIX for why the carve-out is mandatory.
		try:
			is_bot_template = (parent_op.name == VIZ_BOT_TEMPLATE_COMP)
		except Exception:
			is_bot_template = False

		result = []
		omitted_bot = []
		for ann in sorted(annotations, key=lambda a: a.name):
			if not is_bot_template and \
					ann.name.startswith(VIZ_BOT_ANNOTATION_PREFIX):
				omitted_bot.append(ann.name)
				continue
			data = {'name': ann.name}

			mode = ann.par.Mode.eval()
			data['mode'] = mode

			title = ann.par.Titletext.eval()
			if title:
				data['title'] = title

			body = ann.par.Bodytext.eval()
			if body:
				data['text'] = body

			if ann.nodeX != 0 or ann.nodeY != 0:
				data['position'] = [ann.nodeX, ann.nodeY]

			data['size'] = [ann.nodeWidth, ann.nodeHeight]

			color = (
				ann.par.Backcolorr.eval(),
				ann.par.Backcolorg.eval(),
				ann.par.Backcolorb.eval(),
			)
			data['color'] = [round(c, 4) for c in color]
			self._exportAnnotationState(ann, data, storage)

			opacity = ann.par.Opacity.eval()
			if abs(opacity - 1.0) > 1e-6:
				data['opacity'] = round(opacity, 4)

			# Zero is a value: a fully transparent background could
			# neither be written nor restored (TDXN review 2026-08-30).
			alpha = ann.par.Backcoloralpha.eval()
			if abs(alpha - 1.0) > 1e-6:
				data['backAlpha'] = round(alpha, 4)

			titleHeight = ann.par.Titleheight.eval()
			if abs(titleHeight - 30) > 1e-6:
				data['titleHeight'] = titleHeight

			bodyFontSize = ann.par.Bodyfontsize.eval()
			if abs(bodyFontSize - 10) > 1e-6:
				data['bodyFontSize'] = bodyFontSize

			result.append(data)

		# Warn once per COMP per export: the filter can't tell a live Embot
		# part from a user annotation with the reserved prefix, and silent
		# dropping of user content reads as a bug.
		if omitted_bot:
			try:
				self._log(
					f'Omitted {len(omitted_bot)} annotation(s) named '
					f'"{VIZ_BOT_ANNOTATION_PREFIX}*" from the .tdn export of '
					f'{parent_op.path} ({", ".join(omitted_bot)}) -- that '
					f'prefix is reserved for Embot\'s live parts. Rename them '
					f'to keep them in the file.', 'WARNING')
			except Exception:
				pass

		return result

	# Annotation pars an entry's own keys carry, and the two that are not state.
	_ANNOTATION_KEYED_PARS = frozenset((
		'Mode', 'Titletext', 'Bodytext', 'Backcolorr', 'Backcolorg',
		'Backcolorb', 'Opacity', 'Backcoloralpha', 'Titleheight',
		'Bodyfontsize'))
	_ANNOTATION_BACKCOLOR = ('Backcolorr', 'Backcolorg', 'Backcolorb')
	_ANNOTATION_PROBE = 'annotation'  # its key among the failed probes

	def _annotationCreation(self) -> dict:
		"""{'pars': {custom par: serialized state}, 'color': node colour,
		'storage': its storage block, 'read_only': its locked built-ins} of
		a new annotation, probed once. Empty when the probe failed: one
		WARNING, then one retry, at the next export (_beginExport).
		new_annotation, never create(): that takes the keyboard."""
		if self._annotation_creation is None:
			self._annotation_creation = {}
			try:
				temp = mod.envoy_layout.new_annotation(
					self._scanWorkspace(), '_annprobe', fallback=False)
				if temp is None:
					raise RuntimeError('TDAnnotate has no annotate master')
				try:
					self._annotation_creation = {
						'pars': {p.name: self._getParValue(p)
								 for p in temp.customPars},
						'color': tuple(temp.color),
						'storage': self._exportStorage(temp),
						'read_only': {p.name for p in temp.pars()
									  if p.readOnly and not p.isCustom}}
				finally:
					temp.destroy()
			except Exception as e:
				self._creation_probe_failed.add(self._ANNOTATION_PROBE)
				self._log(f'Annotation probe failed: {e}', 'WARNING')
		return self._annotation_creation

	def _relinkAnnotationBackcolor(self, ann, color) -> None:
		"""Give Backcolor back the expressions a new annotation has (they
		follow the node colour) where an existing one holds constants; the
		colour itself when TD has no master to copy them from."""
		master = mod.envoy_layout.annotate_master()
		for i, par_name in enumerate(self._ANNOTATION_BACKCOLOR):
			if ann.par[par_name].mode == ParMode.CONSTANT:
				self._setParValue(
					ann, par_name, color[i] if master is None
					else self._getParValue(master.par[par_name]))

	def _exportAnnotationState(self, ann, data: dict,
							   storage: bool = True) -> None:
		"""What the nine summary keys cannot say: utility, tags, comment,
		whether the background follows the node colour, every custom par
		that differs from a new annotation's (the probe), and with
		`storage` its storage where that differs too."""
		if not ann.utility:
			data['utility'] = False
		tags = sorted(ann.tags)
		if tags:
			data['tags'] = tags
		if ann.comment:
			data['comment'] = ann.comment
		created = self._annotationCreation()
		if not created:
			return
		pars = created['pars']
		linked = all(
			ann.par[n].mode != ParMode.CONSTANT
			and self._getParValue(ann.par[n]) == pars.get(n)
			for n in self._ANNOTATION_BACKCOLOR)
		if linked:
			data['colorFromNode'] = True
		elif self._colorsDiffer(tuple(ann.color), created['color']):
			data['nodeColor'] = [round(c, 4) for c in ann.color]
		extra = {}
		added = []
		for p in ann.customPars:
			if p.readOnly or p.isPulse or p.isMomentary:
				continue
			if p.name not in pars:
				# an entry has no custom_pars to define it at import, and
				# import applies only an annotation's own (Phase 7a)
				added.append(p.name)
				continue
			value = self._getParValue(p)
			if p.name in self._ANNOTATION_KEYED_PARS:
				# a constant is in its summary key; a reference is not
				if p.mode == ParMode.CONSTANT or (
						linked and p.name in self._ANNOTATION_BACKCOLOR):
					continue
			elif value == pars.get(p.name):
				continue
			if value is not None:
				extra[p.name] = value
		if extra:
			data['parameters'] = extra
		# built-in locks as against a new annotation's, as an operator's
		# read_only (vstHost's Layer Zone, palette sweep 2026-12-06)
		locked = {p.name for p in ann.pars() if p.readOnly and not p.isCustom}
		was = created['read_only']
		if locked != was:
			data['read_only'] = (sorted(locked - was)
								 + ['-' + n for n in sorted(was - locked)])
		if storage:
			held = self._exportStorage(ann)
			if held != created.get('storage'):
				data['storage'] = held
		key = (ann.path, 'annotation_pars')
		if added and key not in self._omit_warned:
			self._omit_warned.add(key)
			self._log(
				f'{ann.path} has custom parameters a new annotation does '
				f'not ({", ".join(added[:5])}). A .tdxn annotation entry '
				f'cannot define them, so they are not written and a '
				f'rebuild will not have them.', 'WARNING')

	def _exportConnections(self, target):
		"""Export operator (left/right) input connections as a string array.

		Array position = input index. Entries are source operator names
		(sibling) or full paths (cross-network). Null entries for gaps.
		A wire that leaves the source's output connector N > 0 (a COMP with
		several Out OPs, any multi-output OP) is a mapping
		``{source: name, out: N}``; a bare name means output 0.
		Example: ['noise1'] or ['noise1', null, 'level1']
		or ['layer', {source: layer, out: 2}]

		MUST enumerate ``inputConnectors``, never ``OP.inputs``: inputs is
		a COMPACTED list of connected sources, so a wire on connector 1
		with connector 0 empty surfaced at position 0 and the gap was
		destroyed at export -- every sparse wire on a fixed-connector op
		(Displace, Matte, Lookup, Cross...) collapsed to the first input
		on reimport (field report + live repro, 2026-08-12). The import
		side and the spec both already handle the null gaps this now
		actually produces. The output index matters for the same reason:
		without it every wire reimported from output 0, so a COMP with
		out_line / out_params / out_fill fed its line stream to all three
		consumers (mandala specimen, 2026-09-15).
		"""
		inputs = []
		max_index = -1
		conn_map = {}
		try:
			for i, connector in enumerate(target.inputConnectors):
				for conn in connector.connections:
					source = conn.owner
					if source.parent() == target.parent():
						ref = source.name
					else:
						ref = source.path
					out_index = getattr(conn, 'index', 0) or 0
					conn_map[i] = (ref if out_index == 0
								   else {'source': ref, 'out': int(out_index)})
					max_index = i
		except Exception as e:
			# WARNING, not DEBUG: an exception mid-enumeration writes a
			# TRUNCATED inputs array -- silently dropped wires are the
			# exact failure this exporter exists to prevent (review).
			self._log(f'Error exporting connections on {target.path}: '
					  f'{e} -- the inputs array may be truncated',
					  'WARNING')

		if max_index < 0:
			return []

		# Build array with nulls for gaps
		for i in range(max_index + 1):
			inputs.append(conn_map.get(i))

		return inputs

	def _exportCompConnections(self, target):
		"""Export COMP (top/bottom) input connections as a string array."""
		inputs = []
		max_index = -1
		conn_map = {}
		try:
			for i, connector in enumerate(target.inputCOMPConnectors):
				for conn in connector.connections:
					source = conn.owner
					if source.parent() == target.parent():
						conn_map[i] = source.name
					else:
						conn_map[i] = source.path
					max_index = i
		except Exception as e:
			self._log(f'Error exporting COMP connections on '
					  f'{target.path}: {e} -- the comp_inputs array '
					  f'may be truncated', 'WARNING')

		if max_index < 0:
			return []

		for i in range(max_index + 1):
			inputs.append(conn_map.get(i))

		return inputs

	def _captureExternalConnections(self, comp) -> list:
		"""Capture sibling<->comp wires on comp's own connectors.

		Records wires going INTO comp's input connectors (from external
		siblings) and wires going OUT of comp's output connectors (to
		external siblings). Used to preserve external connections across
		strip/rebuild cycles where the internal in*/out* operators that
		define comp's connectors are destroyed and recreated.

		Returns a list of dicts with: direction ('input'|'output'),
		kind ('op'|'comp'), local_index, remote, remote_index.
		Returns [] when there's nothing to capture.
		"""
		parent = comp.parent()
		if not parent:
			return []
		conns = []

		def _rel(other):
			try:
				return other.name if other.parent() == parent else other.path
			except Exception:
				return other.path

		def _find_remote_index(remote_op, target_comp, remote_attr):
			try:
				for ri, r_conn in enumerate(getattr(remote_op, remote_attr, [])):
					for rc in r_conn.connections:
						if rc.owner is target_comp:
							return ri
			except Exception:
				pass
			return 0

		# INPUTS: walk comp's own input connectors.
		# conn.owner on an input connector yields the source (remote) op.
		for kind, local_attr, remote_out_attr in (
				('op', 'inputConnectors', 'outputConnectors'),
				('comp', 'inputCOMPConnectors', 'outputCOMPConnectors')):
			try:
				for i, connector in enumerate(getattr(comp, local_attr, [])):
					for c in connector.connections:
						src = c.owner
						if src is comp:
							continue
						conns.append({
							'direction': 'input',
							'kind': kind,
							'local_index': i,
							'remote': _rel(src),
							'remote_index': _find_remote_index(
								src, comp, remote_out_attr),
						})
			except Exception as e:
				self._log(
					f'External capture ({local_attr}) error on '
					f'{comp.path}: {e}', 'DEBUG')

		# OUTPUTS: walk comp's own output connectors.
		# conn.owner on an output connector yields the destination (remote) op.
		for kind, local_attr, remote_in_attr in (
				('op', 'outputConnectors', 'inputConnectors'),
				('comp', 'outputCOMPConnectors', 'inputCOMPConnectors')):
			try:
				for i, connector in enumerate(getattr(comp, local_attr, [])):
					for c in connector.connections:
						dst = c.owner
						if dst is comp:
							continue
						conns.append({
							'direction': 'output',
							'kind': kind,
							'local_index': i,
							'remote': _rel(dst),
							'remote_index': _find_remote_index(
								dst, comp, remote_in_attr),
						})
			except Exception as e:
				self._log(
					f'External capture ({local_attr}) error on '
					f'{comp.path}: {e}', 'DEBUG')

		return conns

	def _restoreExternalConnections(self, comp, conns) -> int:
		"""Restore captured external connections. Returns count restored.

		Tolerant of missing/renamed remote ops and connector count changes.
		Logs WARNING and skips individual wires on failure; never raises.
		"""
		if not conns:
			return 0
		parent = comp.parent()
		if not parent:
			return 0

		def _resolve(ref):
			o = parent.op(ref)
			if o:
				return o
			return op(ref)

		restored = 0
		for entry in conns:
			try:
				direction = entry.get('direction')
				kind = entry.get('kind', 'op')
				local_idx = entry.get('local_index', 0)
				remote_ref = entry.get('remote')
				remote_idx = entry.get('remote_index', 0)

				remote = _resolve(remote_ref) if remote_ref else None
				if not remote:
					self._log(
						f'External restore: remote op not found: '
						f'{remote_ref} ({direction} {kind}[{local_idx}] '
						f'on {comp.path})', 'WARNING')
					continue

				if direction == 'input':
					local_attr = ('inputConnectors' if kind == 'op'
									else 'inputCOMPConnectors')
					remote_attr = ('outputConnectors' if kind == 'op'
									else 'outputCOMPConnectors')
					local_conns = getattr(comp, local_attr, [])
					remote_conns = getattr(remote, remote_attr, [])
					if (local_idx >= len(local_conns)
							or remote_idx >= len(remote_conns)):
						self._log(
							f'External restore: connector index out of '
							f'range for {remote_ref}[{remote_idx}] -> '
							f'{comp.name}[{local_idx}] ({kind})', 'WARNING')
						continue
					remote_conns[remote_idx].connect(local_conns[local_idx])
					restored += 1
				elif direction == 'output':
					local_attr = ('outputConnectors' if kind == 'op'
									else 'outputCOMPConnectors')
					remote_attr = ('inputConnectors' if kind == 'op'
									else 'inputCOMPConnectors')
					local_conns = getattr(comp, local_attr, [])
					remote_conns = getattr(remote, remote_attr, [])
					if (local_idx >= len(local_conns)
							or remote_idx >= len(remote_conns)):
						self._log(
							f'External restore: connector index out of '
							f'range for {comp.name}[{local_idx}] -> '
							f'{remote_ref}[{remote_idx}] ({kind})', 'WARNING')
						continue
					local_conns[local_idx].connect(remote_conns[remote_idx])
					restored += 1
			except Exception as e:
				self._log(
					f'External restore error on {comp.path}: {entry}: {e}',
					'WARNING')

		if restored:
			self._log(
				f'Restored {restored} external connection(s) on {comp.path}',
				'INFO')
		return restored

	def _datContentDisposition(self, dat: DAT, include_dat_content: bool) -> str:
		"""What a TDXN export does with this DAT's content -- the one rule.

		'excluded'  -> nothing: tdxn_exclude:dat_content opts its rows out.
		'backed'    -> nothing: a file holds it and include_dat_content is off.
		'embedded'  -> dat_content: the option is on, an animationCOMP table,
		               or content saved nowhere else (dropping unbacked DATs
		               lost every shader in a crash, fork field 2026-08-21).
		'generated' -> dat_read_only: not editable; TD regenerates it on cook.
		_exportSingleOp and EmbodyExt's save-time check both read this
		(issue #109).
		"""
		if self._datContentExcluded(dat):
			return 'excluded'
		if not (include_dat_content or self._isInsideAnimationCOMP(dat)
				or not self._isDATContentSavedOnDisk(dat)):
			return 'backed'
		return 'embedded' if self._isDATEditable(dat) else 'generated'

	@staticmethod
	def _datHasContent(dat: DAT) -> bool:
		"""Non-empty text or at least one row; False when unreadable."""
		try:
			if dat.isTable:
				return dat.numRows > 0
			return bool((dat.text or '').strip())
		except Exception:
			return False

	@staticmethod
	def _datSameContent(a: DAT, b: DAT) -> bool:
		"""Identical text (a table's is its tab-delimited rows); False when
		unreadable, so a doubt reads as distinct content."""
		try:
			return a.text == b.text
		except Exception:
			return False

	def _isDATContentSavedOnDisk(self, dat_op):
		"""Does this DAT's content already live in a file on disk?

		True = embedding it in the .tdn would DUPLICATE what a .py/.txt
		already holds; False = the .tdn is the only place it can survive.
		Backed means an externalization tag or a `file` par (the 'backed'
		case of _datContentDisposition).

		Fail-safe: on any doubt return False, so the content gets embedded.
		A redundant copy costs bytes; a missing one costs the user's code.
		"""
		try:
			if dat_op.tags & set(self.ownerComp.ext.Embody.getTags('DAT')):
				return True
		except Exception:
			pass
		# A `file` par alone is a CLAIM: the path may not exist, or the
		# file may hold older text than the DAT (syncfile off). Both lost
		# authored text silently on the default export path (TDXN review
		# 2026-08-30). Trust the file only when it exists and, without
		# syncfile, when its text matches the DAT's.
		try:
			file_ref = str(dat_op.par.file.eval() or '').strip()
			if not file_ref:
				return False
			abs_path = file_ref
			if not os.path.isabs(abs_path):
				abs_path = os.path.join(project.folder, abs_path)
			if not os.path.isfile(abs_path):
				return False
			sync = getattr(dat_op.par, 'syncfile', None)
			if sync is not None and sync.eval():
				return True
			with open(abs_path, encoding='utf-8', errors='replace') as fh:
				disk = fh.read()
			norm = lambda t: t.replace('\r\n', '\n').replace('\r', '\n')
			return norm(disk) == norm(dat_op.text or '')
		except Exception:
			return False

	def _isDATEditable(self, dat_op):
		"""Is this DAT's content writable? Non-mutating, per-instance.

		Uses DAT.isEditable -- the old write-probe (dat.text = dat.text)
		corrupted live table DATs holding embedded tabs/newlines on every
		export (2026-07-03). True for locked DATs (content still
		exports), False for wired/auto-generated. Fail-open: False here
		silently drops user content; import downgrades gracefully.
		"""
		try:
			return bool(dat_op.isEditable)
		except Exception:
			return True

	def _defaultComputeShaderText(self, host_type: str) -> Optional[str]:
		"""The text TD gives a new host_type's docked <name>_compute DAT.

		Read off a throwaway of that type, cached per type: the template
		differs by host (glslTOP, glslPOP) and drifts across builds. None when
		it cannot be read; nothing is omitted for that type then.
		"""
		if host_type in self._default_compute_text:
			return self._default_compute_text[host_type]
		text = None
		throwaway = None
		try:
			throwaway = self.ownerComp.create(host_type)
			# a TOP's own op() does not see its siblings: throwaway.op() read
			# None, so no default was ever recognised (found 2026-12-03)
			compute = self.ownerComp.op(f'{throwaway.name}_compute')
			if compute is not None:
				text = compute.text
		except Exception as e:
			self._log(
				f'Default compute text of {host_type} not read: {e}', 'DEBUG')
		finally:
			try:
				if throwaway is not None:
					throwaway.destroy()
			except Exception:
				pass
		self._default_compute_text[host_type] = text
		return text

	def _exportDATContent(self, target):
		"""Export DAT text or table content."""
		try:
			if target.isTable:
				rows = []
				for r in range(target.numRows):
					row = []
					for c in range(target.numCols):
						row.append(target[r, c].val)
					rows.append(row)
				return {
					'dat_content': rows,
					'dat_content_format': 'table',
				}
			else:
				text = target.text
				# Boilerplate omission: a docked compute companion DAT whose
				# text is TD's default compute-shader template carries no
				# information -- TD auto-recreates it on glsl op create/import,
				# and _setDATContent only writes when dat_content is PRESENT.
				# Omitting it shrinks the file and removes the only tab-bearing
				# strings (so every surviving shader stays a clean | block).
				if (target.family == 'DAT' and target.dock is not None
						and target.name == f'{target.dock.name}_compute'
						and text == self._defaultComputeShaderText(
							target.dock.opType)):
					return None  # omit; TD recreates this exact default on glsl create
				if text:
					# v2.0: store the plain string; YAML's literal block scalar (|)
					# renders multi-line scripts readably and diffs line-by-line.
					return {
						'dat_content': text,
						'dat_content_format': 'text',
					}
		except Exception as e:
			self._log(f'Error reading DAT content from {target.path}: {e}', 'DEBUG')
		return None

	# =========================================================================
	# IMPORT INTERNALS
	# =========================================================================

	def _resolveOp(self, parent, op_def):
		"""Get the actual created operator for an op_def.

		Uses the stored reference from Phase 1 if available (handles
		auto-renamed operators correctly), falls back to name lookup.
		"""
		created = op_def.get('_created_op')
		if created and created.valid:
			return created
		return parent.op(op_def.get('name', ''))

	def _createOps(self, parent, op_defs, created, pre_existing=None):
		"""Phase 1: Create all operators depth-first.

		Stores a reference to each created operator in op_def['_created_op']
		so that Phases 2-7 can resolve the correct operator even when TD
		auto-renamed it due to name conflicts.

		Auto-created companion DATs (e.g. timerCHOP callbacks, rampTOP keys)
		are reused rather than duplicated -- if an operator with the target
		name already exists in the parent AND was NOT present before import
		started, it was auto-created by a sibling's create() earlier in
		this same import pass.

		Args:
			pre_existing: Set of operator names that existed in the parent
				before import started. Operators in this set are NOT reused
				(a new op is created, possibly auto-renamed by TD).
		"""
		if pre_existing is None:
			pre_existing = set()

		for op_def in op_defs:
			name = op_def.get('name')
			op_type = op_def.get('type')
			if not name or not op_type:
				continue

			# Reuse auto-created companions (e.g. timerCHOP callbacks,
			# rampTOP keys) -- but only if the op was NOT present before
			# import started (i.e. it was auto-created by a sibling's
			# create() earlier in this same import pass).
			existing = parent.op(name)
			if (existing is not None and name not in pre_existing
					and existing.opType != op_type):
				# its author replaced the companion with another type (a
				# Ramp TOP's keys as a Script DAT): build the entry's
				try:
					existing.dock = None  # see _undockChildren
					existing.destroy()
					existing = None
				except Exception as e:
					self._log(f'Could not replace {existing.path} with a '
							  f'{op_type}: {e}', 'WARNING')
			if existing is not None and name not in pre_existing:
				created.append(existing.path)
				op_def['_created_op'] = existing
				self._log(
					f'Reusing existing operator "{name}"', 'INFO')
				children = op_def.get('children', [])
				if children and existing.isCOMP:
					self._createOps(existing, children, created)
				continue

			try:
				new_op = parent.create(op_type, name)
				# TD ignores the name param for some palette types
				# (e.g. annotateCOMP). Explicitly rename to match the TDXN.
				if new_op.name != name:
					try:
						new_op.name = name
					except Exception:
						self._log(
							f'Operator "{name}" auto-named to '
							f'"{new_op.name}"', 'WARNING')
				created.append(new_op.path)
				op_def['_created_op'] = new_op
			except Exception as e:
				self._log(
					f'Failed to create {op_type} "{name}": {e}', 'WARNING')
				if self._notCreated is not None:
					self._notCreated.append({
						'path': f"{parent.path.rstrip('/')}/{name}",
						'type': op_type, 'error': str(e)})
				continue
			self._noteSpawnedDocks(
				new_op, op_def.get('parameters') or (), pre_existing)
			# locked before it views anything: locked in Phase 4, TD renders
			# what it views to capture it, and a Size from Window panel takes
			# the viewer's size (TD's kantanMapper, measured 2025.33230)
			if new_op.opType == 'opviewerTOP' and self._lockedIn(op_def):
				new_op.lock = True

			# NOTE on ENABLED clones with diverged children (e.g. a lister
			# whose config diverges from its /sys master): TD fires a
			# clone-establishment sync whenever clone/enablecloning is SET
			# programmatically, and that sync deletes non-master children
			# -- regardless of ordering (verified: establish-then-import,
			# import-then-establish, and enable-last all wipe). Only TD's
			# native .toe/.tox loader restores a diverged enabled clone,
			# so such COMPs belong in TOX strategy (or tdn_exclude), not
			# TDXN. The export is still faithful; the limit is rebuild.

			# Recurse into children for COMPs
			children = op_def.get('children')
			tdn_ref = op_def.get('tdn_ref')
			tox_ref = op_def.get('tox_ref')
			if tdn_ref and new_op.isCOMP:
				# This COMP's children come from a separate .tdn file.
				# Shell created here; marked so Phase 8.6 can fill it
				# from its own .tdn in the SAME import (startup
				# reconstruction passes restore_tdxn_shells=False and the
				# marker is simply cleared -- its loop imports every
				# tracked COMP itself, depth-sorted).
				try:
					new_op.store('_pending_tdn_restore', tdn_ref)
				except Exception:
					pass
				self._log(
					f'Skipping children of {new_op.path} -- '
					f'managed by {tdn_ref}', 'DEBUG')
			elif tox_ref and new_op.isCOMP:
				# Contents come from a separate .tox: shell only here,
				# marked in storage for the post-import restore pass.
				# Never loadTox inline -- it races RestoreTOXComps
				# (frame 45) and reconstruction (frame 60) would wipe
				# it via clear_first anyway.
				try:
					new_op.store('_pending_tox_restore', tox_ref)
				except Exception:
					pass
				self._log(
					f'Skipping children of {new_op.path} -- '
					f'managed by {tox_ref}', 'DEBUG')
			elif isinstance(children, list) and new_op.isCOMP:
				# The file lists this COMP's children (an empty list too):
				# clear what TD created inside it first, or its defaults
				# (torus1 in a geometryCOMP) persist beside them. No key
				# (an older file), or a null one, keeps TD's own.
				self._undockChildren(new_op)
				for default_child in list(new_op.children):
					try:
						default_child.destroy()
					except Exception:
						pass
				self._createOps(new_op, children, created)
		self._seedScriptCallbacks(op_defs)

	@staticmethod
	def _seedScriptCallbacks(op_defs) -> None:
		"""Give the DATs docked to each Script operator their text now,
		ahead of Phase 6. Reading a Script operator's data cooks it, with
		cooking off too, and a cook under TD's template callbacks runs the
		template's setup: Valuea and Valueb on an operator whose own setup
		adds nothing (measured 2025.33230; issue #209, TD's splitter)."""
		texts = {d.get('name'): d.get('dat_content') for d in op_defs
				 if d.get('dat_content_format', 'text') == 'text'
				 and not d.get('dat_read_only')}
		for op_def in op_defs:
			host = op_def.get('_created_op')
			if host is None or not host.opType.startswith('script'):
				continue
			for dat in host.docked:
				text = texts.get(dat.name)
				if isinstance(text, list):  # v1.5 wrote a list of lines
					text = '\n'.join(text)
				if isinstance(text, str) and dat.isDAT:
					try:
						dat.text = text
					except Exception:
						pass  # Phase 6 writes it again, and reports

	@staticmethod
	def _lockedIn(op_def: dict) -> bool:
		"""True when the entry's flags lock the operator (list or the
		legacy dict form, as _setFlags reads them)."""
		flags = op_def.get('flags') or []
		if isinstance(flags, dict):
			return bool(flags.get('lock'))
		return 'lock' in flags

	@staticmethod
	def _fieldText(target) -> Optional[str]:
		"""A Field COMP's text where its string table does not carry it, else
		None. A .tox keeps the text in the panel and no parameter holds it:
		a field with no table, or one whose first cook rewrites it (a float
		field turns '0.00' into '0.0'; TD's contextPath and tuikslider)."""
		if target.opType != 'fieldCOMP':
			return None
		text = target.panel.field.val
		s = target.op('string')
		held = (s[0, 0].val if s is not None and s.isTable
				and s.numRows and s.numCols else '')
		return None if text == held else text

	def _fieldTexts(self, parent, op_defs, out: list) -> list:
		"""[(Field COMP, text)] for every entry with a `panel` field."""
		for op_def in op_defs:
			text = (op_def.get('panel') or {}).get('field')
			children = op_def.get('children')
			if text is None and not children:
				continue
			target = self._resolveOp(parent, op_def)
			if not target:
				continue
			if text is not None and target.opType == 'fieldCOMP':
				out.append((target, str(text)))
			if children and target.isCOMP:
				self._fieldTexts(target, children, out)
		return out

	def _setFieldText(self, fld, text: str) -> None:
		"""Set a field's text. TD refuses it on a field that cooked disabled;
		enabled for one cook it takes it, and keeps it once disabled again."""
		try:
			fld.panel.field = text
			return
		except Exception as e:
			if 'disabled' not in str(e):
				self._log(f'Could not set the text of {fld.path}: {e}', 'DEBUG')
				return
		p = fld.par.enable
		mode, expr, val = p.mode, p.expr, p.val
		if mode not in (ParMode.CONSTANT, ParMode.EXPRESSION):
			self._log(f'Could not set the text of {fld.path}: disabled', 'DEBUG')
			return
		try:
			p.val = True
			fld.cook(force=True)
			fld.panel.field = text
		except Exception as e:
			self._log(f'Could not set the text of {fld.path}: {e}', 'DEBUG')
		finally:
			try:
				p.val = val
				if mode == ParMode.EXPRESSION:
					p.expr = expr
			except Exception as e:
				self._log(f'Could not put back Enable on {fld.path}: {e}',
						  'WARNING')

	def _syncFieldsQuietly(self, dest, op_defs, created: list) -> None:
		"""Phase 6c: cook every Text TOP that renders a Field COMP, then set
		the text each `panel` entry holds, with the imported Panel Execute
		DATs off. A legacy field takes its text (its string
		table's, written in Phase 6) from that TOP on its first cook, which a
		.tox load skips; in a rebuild that cook ran the callbacks as if the
		text were typed (TD's kantanMapper rewrote a pivot, measured
		2025.33230)."""
		ops = [o for o in (op(p) for p in created) if o is not None]
		tops = [o for o in ops if o.opType == 'textTOP'
				and o.par.field.eval()]
		texts = self._fieldTexts(dest, op_defs, [])
		if not tops and not texts:
			return
		quiet = [o for o in ops if o.opType == 'panelexecuteDAT'
				 and o.par.active.mode == ParMode.CONSTANT
				 and o.par.active.eval()]
		for o in quiet:
			o.par.active = False
		try:
			for top in tops:
				try:
					top.cook(force=True)
				except Exception as e:
					self._log(f'Could not cook {top.path}: {e}', 'DEBUG')
			for fld, text in texts:
				self._setFieldText(fld, text)
		finally:
			for o in quiet:
				o.par.active = True

	def _undockChildren(self, comp, keep=()) -> None:
		"""Clear every dock inside comp that points at a child about to be
		destroyed (all but the paths in `keep`). TD raises an uncatchable
		tdError when a dock target is destroyed before the operator docked
		to it, so this includes a kept child docked to a doomed sibling;
		docks between two kept children stay."""
		for child in list(comp.children):
			try:
				if child.dock is not None and child.dock.path not in keep:
					child.dock = None
			except Exception:
				pass

	def _noteSpawnedDocks(self, host, written, pre_existing=()) -> None:
		"""Record the DATs TD docked to a just-created operator: each with
		the host parameters that name it right now, and whether the host's
		entry writes (`written`) every parameter that names one of them.
		Never one that was there before the import (`pre_existing`, a
		merge): that is the user's own, whatever docks it."""
		try:
			docks = [d for d in host.docked if d.name not in pre_existing]
			if not docks:
				return
			names = {dock.name for dock in docks}
			named = {}
			for p in host.pars():
				if isinstance(p.val, str) and p.val in names:
					named.setdefault(p.val, []).append(p.name)
			naming = {n for pars in named.values() for n in pars}
			# with nothing to write the entry has said all it can: of 690
			# types on 2025.33230 only a Sync Out CHOP and a DirectX Out
			# TOP, whose one companion is an info DAT no parameter names
			spoken = naming.issubset(written)
			for dock in docks:
				self._spawned_docks.append((
					host.path, dock.path, named.get(dock.name, []), spoken))
		except Exception as e:
			self._log(f'Dock scan failed on {host}: {e}', 'DEBUG')

	@staticmethod
	def _writtenBy(tdn) -> tuple:
		"""The Embody version that wrote a file; () when its generator is
		not a plain one."""
		parts = str(tdn.get('generator') if isinstance(tdn, dict)
					else '').partition('Embody/')[2].split('.')
		try:
			return tuple(int(p) for p in parts[:3])
		except ValueError:
			return ()

	@staticmethod
	def _listsEveryChild(tdn) -> bool:
		"""True for a file whose exporter wrote every child (6.3.12 on)."""
		return TDXNExt._writtenBy(tdn) >= (6, 3, 12)

	@staticmethod
	def _listedPaths(parent_path: str, op_defs) -> set:
		"""Every path the document names under parent_path, whether or not
		its entry built anything (one with no type is skipped)."""
		listed = set()
		for op_def in op_defs if isinstance(op_defs, list) else ():
			name = op_def.get('name') if isinstance(op_def, dict) else None
			if name:
				path = parent_path.rstrip('/') + '/' + str(name)
				listed.add(path)
				listed |= TDXNExt._listedPaths(path, op_def.get('children'))
		return listed

	@staticmethod
	def _parNames(par, dock) -> bool:
		"""Whether par points at dock in the mode it is in: TD's creation
		name stays in the constant under an expression or a bind. In any
		mode it is read by its value too (the name need not be in the
		text); a value that cannot be evaluated is taken to name it."""
		name = dock.name
		text = {ParMode.EXPRESSION: par.expr,
				ParMode.BIND: par.bindExpr}.get(par.mode)
		if text is None:
			if par.val == name:
				return True
		elif re.search(r'(?<!\w)%s(?!\w)' % re.escape(name), text):
			return True
		try:
			value = par.eval()
		except Exception:
			return True
		return value == dock or value == name

	def _dropRemovedCompanions(self, claimed: set, lists_all: bool) -> None:
		"""Phase 3.5: destroy a DAT that TD docked to a new operator when the
		file shows its author had removed it.

		The file has no entry for it (`claimed` holds every path an entry
		created, reused or merely names), and either the host parameters that named it on
		creation no longer do (a Button COMP's `text` ships without its
		callbacks DAT, and every rebuild grew one, issue #209), or the file
		lists every child (`lists_all`) and its host entry wrote every
		parameter that names a companion (`spoken`, the shape an export
		gives): TD leaves the name in place when the DAT is deleted, and
		names an info DAT nowhere. An older file, or a hand-written entry
		without those parameters, proves nothing and keeps it. Held by
		path, never by operator.
		"""
		spawned, self._spawned_docks = self._spawned_docks, []
		for host_path, dock_path, named_by, spoken in spawned:
			try:
				host, dock = op(host_path), op(dock_path)
				if host is None or dock is None:
					continue
				if dock_path in claimed:
					self._resetSpawnedFlags(dock)
					continue
				# a parameter that is no longer there proves nothing ("is":
				# a Par equals None by its value)
				pars = [host.par[n] for n in named_by]
				unnamed = (bool(pars) and all(p is not None for p in pars)
						   and not any(self._parNames(p, dock) for p in pars))
				if unnamed or (lists_all and spoken):
					dock.dock = None  # see _undockChildren
					dock.destroy()
			except Exception as e:
				self._log(f'Companion check failed on {host_path}: {e}',
						  'WARNING')

	def _createCustomPars(self, parent, op_defs):
		"""Phase 2: Create custom parameters on all operators."""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			# A Script operator too (the only other operators with custom
			# pages): its callbacks build them on a cook that finds none,
			# after Phase 3 had nowhere to put the file's values, and with
			# the pages there TD runs no setup (measured 2025.33230; issue
			# #209, field 2026-12-05).
			custom_pars = op_def.get('custom_pars', {})
			if custom_pars and hasattr(target, 'appendCustomPage'):
				self._pythonOffFirst(target, op_def.get('flags'))
				# Palette clones already have their custom parameters from
				# the clone source. Replacing them with appendXXX(replace=True)
				# destroys the internal parameter bindings that the clone's
				# rendering network depends on. Skip creation; Phase 3 sets
				# values on the existing parameters directly.
				if not op_def.get('palette_clone', False):
					self._ensureCustomPages(target, custom_pars)
					flat_defs = self._flattenCustomPars(custom_pars)
					self._createCustomParsOnOp(target, flat_defs)

			# Recurse
			children = op_def.get('children', [])
			if children and target.isCOMP:
				self._createCustomPars(target, children)

	@staticmethod
	def _pythonOffFirst(target, flags) -> None:
		"""Turn target's Python flag off, when its entry does, before its
		custom parameters are made: turned off afterwards (Phase 4), TD
		flips every Menu's default mode to EXPRESSION (measured
		2025.33230; TD's own imageSearch, issue #209)."""
		off = ('-python' in flags if isinstance(flags, list)
			   else isinstance(flags, dict) and flags.get('python') is False)
		if off:
			try:
				target.python = False
			except Exception:
				pass  # Phase 4 sets it and says why it could not

	@staticmethod
	def _ensureCustomPages(target, custom_pars) -> None:
		"""Create every page the file names, in file order, before any
		parameter: a page with no parameters is a placeholder its author
		made, and nothing else would create it (issue #209)."""
		if isinstance(custom_pars, dict):
			for page_name, page_defs in custom_pars.items():
				if isinstance(page_defs, list):
					mod.embody_pardef.ensureCustomPage(target, page_name)

	@staticmethod
	def _flattenCustomPars(custom_pars):
		"""Normalize custom_pars to a flat list with 'page' on each def.

		Accepts:
		  - Dict keyed by page name (v1.0 format): {'About': [...], 'Controls': [...]}
		  - Legacy flat array with 'page' on each def: [{'name': ..., 'page': ...}]
		"""
		if isinstance(custom_pars, list):
			return custom_pars
		if isinstance(custom_pars, dict):
			flat = []
			for page_name, page_defs in custom_pars.items():
				if isinstance(page_defs, list):
					for par_def in page_defs:
						d = dict(par_def)
						d['page'] = page_name
						flat.append(d)
			return flat
		return []

	@staticmethod
	def _customParGroupBase(par_def, par_name, suffixes):
		"""Resolve a suffix-style custom par def to (base_name, arity).

		Spec: 'name' is the group base name; arity comes from 'size'
		(written when it differs from the style's full count), else the
		values array, else the style's full component count.

		Legacy compat: pre-'size' exports wrote the FIRST COMPONENT's
		name for PARTIAL-arity groups ('Anchorx' for an XY group,
		'Tintr' for RGB) -- full-arity groups were exported correctly.
		Detectable as: no 'size', values prove partial arity, and the
		name ends with the first suffix. Only then is the suffix
		stripped, so spec-correct base names that merely END in a
		suffix letter ('Labelbgcolor') are never mangled.
		"""
		comp_count = (par_def.get('size')
					  or len(par_def.get('values', []))
					  or len(suffixes))
		base_name = par_name
		if ('size' not in par_def
				and 0 < len(par_def.get('values', [])) < len(suffixes)
				and par_name.endswith(suffixes[0])):
			base_name = par_name[:-len(suffixes[0])]
		return base_name, comp_count

	def _resolveCustomParGroup(self, target, par_def, style, base_name,
							   def_name):
		"""Pars of a just-created custom tuplet, in component order.

		Component names come from the style's suffixes (Colorr/g/b/a) or,
		for a Float/Int with size > 1, from the numeric suffix (Size1..N).
		Falls back to the definition's own name for legacy defs that still
		carry a component suffix.
		"""
		suffixes = STYLE_SUFFIXES.get(style, [])
		if suffixes:
			count = (par_def.get('size')
					 or len(par_def.get('values') or ())
					 or len(suffixes))
			try:
				count = max(1, min(int(count), len(suffixes)))
			except (TypeError, ValueError):
				count = len(suffixes)
			names = [base_name + s for s in suffixes[:count]]
		else:
			try:
				size = int(par_def.get('size') or 1)
			except (TypeError, ValueError):
				size = 1
			if size > 1 and style in ('Float', 'Int'):
				names = [f'{base_name}{i + 1}' for i in range(size)]
			else:
				names = [base_name]

		pars = [p for p in (getattr(target.par, n, None) for n in names)
				if p is not None]
		if not pars:
			legacy = getattr(target.par, def_name, None)
			if legacy is not None:
				pars = [legacy]
		return pars

	def _applyGroupDefaultMode(self, group_pars, value):
		"""Apply ParMode names from a TDXN defaultMode field.

		Must run AFTER defaultExpr/defaultBindExpr -- assigning either flips
		defaultMode as a side effect, and the authored mode has to win.
		"""
		if isinstance(value, (list, tuple)):
			vals = list(value)
		else:
			vals = [value] * len(group_pars)
		for p, name in zip(group_pars, vals):
			mode = getattr(ParMode, str(name), None)
			if mode is None:
				self._log(
					f'Unknown defaultMode "{name}" for {p.name}', 'WARNING')
				continue
			try:
				p.defaultMode = mode
			except Exception as e:
				self._log(
					f'Could not set defaultMode on {p.name}: {e}', 'DEBUG')

	def _applyGroupAttr(self, group_pars, attr, value, numbers_only=False):
		"""Apply one definition attribute across a tuplet's components.

		A list maps 1:1 (a short list leaves the rest untouched); any other
		value broadcasts to every component.
		"""
		if isinstance(value, (list, tuple)):
			vals = list(value)
			if len(vals) != len(group_pars):
				# Never produced by the exporter; a hand-edited or foreign file
				# would otherwise drop the tail silently.
				self._log(
					f'{attr}: {len(vals)} value(s) for a '
					f'{len(group_pars)}-component tuplet -- extra/missing '
					f'entries ignored', 'WARNING')
		else:
			vals = [value] * len(group_pars)
		for p, v in zip(group_pars, vals):
			if numbers_only and not p.isNumber:
				continue
			try:
				setattr(p, attr, v)
			except Exception as e:
				self._log(
					f'Could not set {attr} on {p.name}: {e}', 'DEBUG')

	def _createCustomParsOnOp(self, target, custom_par_defs):
		"""Create custom parameters on a single operator.

		Custom sequences (Sequence-style headers + template pars marked
		with a `sequence` field) are created in this order:
		  1. Sequence header via appendSequence(name)
		  2. Template pars (each with a `sequence` field) via their normal
		     append method -- they auto-join the sequence because they
		     follow the sequence header in the page
		  3. After all template pars for a sequence are added, blockSize
		     is set to the count of template ParGroups for that sequence.
		Block-instance values (numBlocks + per-block values) are restored
		later in Phase 2.5 (_expandSequences).
		"""
		pages = {}  # Cache pages by name
		# Track template par counts per sequence for blockSize setting
		seq_template_counts = {}  # {seq_name: count}

		for par_def in custom_par_defs:
			style = par_def.get('style', 'Float')
			par_name = par_def.get('name', '')
			label = par_def.get('label', par_name)
			page_name = par_def.get('page', 'Custom')

			# Track template par counts: each par with a `sequence` field
			# is one ParGroup in that sequence's block template
			belongs_to_seq = par_def.get('sequence')
			if belongs_to_seq:
				seq_template_counts[belongs_to_seq] = (
					seq_template_counts.get(belongs_to_seq, 0) + 1)

			# Get or create page
			if page_name not in pages:
				page = mod.embody_pardef.ensureCustomPage(target, page_name)
				pages[page_name] = page

			page = pages[page_name]

			# Find append method
			method_name = STYLE_APPEND_MAP.get(style)
			if not method_name:
				self._log(
					f'Unknown par style "{style}" for {par_name}', 'WARNING')
				continue

			# Spec: 'name' is the GROUP base name without any component
			# suffix -- use it as-is. (An older blanket heuristic
			# stripped a trailing suffix letter, mangling legitimate
			# base names like 'Labelbgcolor' -> 'Labelbgcolo' + r/g/b.)
			suffixes = STYLE_SUFFIXES.get(style, [])
			if belongs_to_seq and () < self._import_writer < (6, 3, 15):
				# through 6.3.14 a tuplet in a custom sequence was written
				# under its first component ('Cameratx', 'Points1') and came
				# back Cameratxx, Points11 (issue #209)
				first = suffixes[0] if suffixes else (
					'1' if (par_def.get('size') or 1) > 1 else '')
				if first and par_name.endswith(first):
					par_name = par_name[:-len(first)]
			actual_par_name = par_name
			if suffixes:
				actual_par_name, comp_count = self._customParGroupBase(
					par_def, par_name, suffixes)
				# TD collapses every suffix family to its widest style:
				# 'RGBA' for RGB (3) and RGBA (4), 'XYZW' for XY/XYZ/XYZW,
				# 'UVW' for UV (2) and UVW (3) -- pick the append variant
				# from the true arity, never a silent downgrade to RGB for a
				# values-less RGBA group. UVW had no branch, so every UV
				# group came back with a phantom 'w' component (found by the
				# style x attribute matrix test, 2026-09-04).
				if style == 'RGBA' and comp_count <= 3:
					method_name = 'appendRGB'
				elif style == 'XYZW':
					if comp_count <= 2:
						method_name = 'appendXY'
					elif comp_count <= 3:
						method_name = 'appendXYZ'
				elif style == 'UVW' and comp_count <= 2:
					method_name = 'appendUV'

			append_method = getattr(page, method_name, None)
			if not append_method:
				self._log(
					f'Method {method_name} not found on Page', 'WARNING')
				continue

			try:
				# Build kwargs for append
				kwargs = {'label': label, 'replace': True}

				# Size for Float/Int multi-component
				size = par_def.get('size')
				if size and style in ('Float', 'Int'):
					kwargs['size'] = size

				append_method(actual_par_name, **kwargs)

				# Set properties on EVERY component. These attributes are
				# per-Par, and applying them to component 0 alone brought a
				# tuplet back with only its first component restored -- and a
				# Float/Int size>1 group not at all, since its base name
				# resolves to no Par (issue #96). A list maps 1:1, anything
				# else broadcasts (how pre-6.2.11 scalars read back).
				group_pars = self._resolveCustomParGroup(
					target, par_def, style, actual_par_name, par_name)
				if not group_pars:
					continue
				par = group_pars[0]
				if label == '':
					# append*(label='') labels it with its name
					self._applyGroupAttr(group_pars, 'label', '')

				# Numeric range
				for attr in ('min', 'max', 'clampMin', 'clampMax',
							 'normMin', 'normMax'):
					if par_def.get(attr) is not None:
						self._applyGroupAttr(
							group_pars, attr, par_def[attr], numbers_only=True)

				# Default value
				if 'default' in par_def and not par.isPulse:
					self._applyGroupAttr(
						group_pars, 'default', par_def['default'])
					if belongs_to_seq:
						# block 0, seeded here: blockSize renames it (Points1
						# to Screens0points1) before _setCustomParValues looks
						for p in group_pars:
							p.val = p.default

				# Menu entries
				if par.isMenu:
					if 'menuSource' in par_def:
						par.menuSource = par_def['menuSource']
					elif 'menuNames' in par_def:
						par.menuNames = par_def['menuNames']
						# Labels default to names if omitted
						par.menuLabels = par_def.get(
							'menuLabels', par_def['menuNames'])

				# Section break
				if par_def.get('startSection'):
					par.startSection = True

				# Every field below is per-component: `in par_def` rather than a
				# truthy test, so an explicit false and a per-component list both
				# still apply (a list is never falsy-correct here).
				if 'readOnly' in par_def:
					self._applyGroupAttr(
						group_pars, 'readOnly', par_def['readOnly'])

				# Password masking (see _exportCustomParGroup)
				if 'password' in par_def:
					self._applyGroupAttr(
						group_pars, 'password', par_def['password'])

				# Style clone immunity (see _exportCustomParGroup). Order does
				# not matter: it governs clone sync only and blocks no local
				# write (Par_Class). Do not "restore" an ordering around it.
				if 'styleCloneImmune' in par_def:
					self._applyGroupAttr(
						group_pars, 'styleCloneImmune',
						par_def['styleCloneImmune'])

				# bindRange MUST follow the range writes above: it routes
				# min/max/clamp/norm to the bind master, so an earlier write would
				# be overridden. Definition state -- Phase 2, never Phase 3.
				if 'bindRange' in par_def:
					# Scalar by contract; a hand-written list would otherwise
					# collapse to whatever the LAST component said.
					bind_val = par_def['bindRange']
					if isinstance(bind_val, (list, tuple)):
						self._log(
							f'bindRange is tuplet-wide; taking the first of '
							f'{list(bind_val)} for {par_name}', 'WARNING')
						bind_val = bool(bind_val[0]) if bind_val else False
					self._applyGroupAttr(group_pars, 'bindRange', bind_val)

				# Default expression / bind, then the authored default MODE last:
				# assigning either expression auto-flips defaultMode, so the mode
				# has to overwrite that side effect (probed 2026-09-04). Raw
				# strings -- never strip a leading '=' the author wrote.
				if 'defaultExpr' in par_def:
					self._applyGroupAttr(
						group_pars, 'defaultExpr', par_def['defaultExpr'])
				if 'defaultBindExpr' in par_def:
					self._applyGroupAttr(
						group_pars, 'defaultBindExpr',
						par_def['defaultBindExpr'])
				if 'defaultMode' in par_def:
					self._applyGroupDefaultMode(
						group_pars, par_def['defaultMode'])

				# Help text
				if 'help' in par_def:
					self._applyGroupAttr(group_pars, 'help', par_def['help'])

				# Conditional greying (see _exportCustomParGroup). Apply the
				# static state first, then the expression, so a component that
				# has an expr ends up driven by it and one that does not keeps
				# its authored enable.
				if 'enable' in par_def:
					self._applyGroupAttr(
						group_pars, 'enable', par_def['enable'])
				if 'enableExpr' in par_def:
					self._applyGroupAttr(
						group_pars, 'enableExpr', par_def['enableExpr'])

			except Exception as e:
				self._log(
					f'Failed to create custom par "{par_name}": {e}',
					'WARNING')
				# into the import's result: a name from before TD's naming
				# rule (PaneIndex, value0x) cannot be made again
				self._noteUnapplied(target, par_name, 'definition', None)

		# After all custom pars are created, set blockSize for each
		# custom sequence so its template is fully formed before
		# Phase 2.5 sets numBlocks and block values.
		for seq_name, count in seq_template_counts.items():
			# Same unhandled-None as the two numBlocks setters: the helper
			# returns None rather than raising, so a missing sequence used
			# to misreport as "Failed to set blockSize".
			seq = self._getSequenceByName(target, seq_name)
			if seq is None:
				self._log(
					f'Sequence "{seq_name}" not found on {target.path} -- '
					f'cannot set blockSize={count}', 'WARNING')
				continue
			try:
				seq.blockSize = count
			except Exception as e:
				self._log(
					f'Failed to set blockSize={count} on sequence '
					f'{seq_name} of {target.path}: {e}', 'WARNING')

	def _expandSequences(self, parent, op_defs, empty_only=False):
		"""Phases 2.5 + 5.5: Expand built-in and custom parameter sequences.

		Sets numBlocks for each sequence (creating parameter slots),
		then sets non-default block parameter values. Runs TWICE per
		import: pre-Phase-3 for sequences carrying values (their par
		slots must exist before _setParameters), and post-Phase-5
		(empty_only=True) for all-empty-block sequences -- those are
		pure numBlocks instructions, and applying one before wiring
		declared N inputs on an unwired input-tracking sequence
		(mergePOP 'input'): one phantom 'No input POP' reconstruction
		error per merge per open (field 2026-08-24). Post-wiring the
		count already matches and the set is a no-op.

		Custom sequences (defined via page.appendSequence) require
		blockSize to be set before numBlocks. This is done in
		_createCustomParsOnOp during Phase 2 based on the template
		par count from the TDXN.
		"""
		for op_def in op_defs:
			sequences = op_def.get('sequences')
			target = self._resolveOp(parent, op_def) if sequences else None

			if sequences and target:
				for seq_name, blocks in sequences.items():
					# Route to the correct pass (see docstring). An
					# empty/absent list is never a pure count -- the
					# pre pass owns its warning.
					is_pure_count = bool(blocks) and all(
						not b for b in blocks)
					if is_pure_count != empty_only:
						continue
					# _getSequenceByName RETURNS None, it never raises, so
					# the old try/except here could not fire -- a missing
					# sequence fell through and misreported as "Failed to
					# set numBlocks" from the AttributeError below.
					seq = self._getSequenceByName(target, seq_name)
					if seq is None:
						self._log(
							f'Sequence "{seq_name}" not found on '
							f'{target.path}', 'WARNING')
						continue

					if not blocks:
						# Do NOT clamp to the minimum. A legacy .tdn holding
						# `name: []` (written by a pre-fix exporter) would
						# then SET numBlocks=1 and destroy a live
						# multi-block sequence -- worse than the warning it
						# replaces. Leave the live blocks alone.
						self._log(
							f'Sequence "{seq_name}" on {target.path} has an '
							f'empty block list in the TDXN -- leaving the live '
							f'blocks untouched', 'WARNING')
						continue

					try:
						seq.numBlocks = len(blocks)
					except Exception as e:
						self._log(
							f'Failed to set numBlocks={len(blocks)} on '
							f'sequence {seq_name} of {target.path}: {e}',
							'WARNING')
						continue

					for i, block_data in enumerate(blocks):
						if not block_data:
							continue
						block = seq[i]
						for base_name, value in block_data.items():
							par = self._resolveSequenceBlockPar(
								target, seq, block, i, base_name)
							if par is None:
								self._log(
									f'Sequence param "{base_name}" not found '
									f'in {seq_name}[{i}] on {target.path}',
									'WARNING')
								continue
							self._setParValue(target, par.name, value)

			# Recurse into children
			children = op_def.get('children', [])
			if children:
				resolved = target or self._resolveOp(parent, op_def)
				if resolved and resolved.isCOMP:
					self._expandSequences(resolved, children, empty_only)

	@staticmethod
	def _getSequenceByName(target, seq_name):
		"""Resolve a built-in/custom sequence by name.

		`op.seq[name]` (subscript) silently returns None for some operators --
		notably POPs, whose point/prim/attr sequences appear in iteration but
		are not addressable by subscript -- and `op.seq.name` (attribute)
		raises there. Iteration finds them reliably on every op type, so
		resolve by iterating. Returns None when no sequence matches.
		"""
		try:
			return next((s for s in target.seq if s.name == seq_name), None)
		except Exception:
			return None

	@staticmethod
	def _resolveSequenceBlockPar(target, seq, block, block_index, base_name):
		"""Find a parameter inside a sequence block by base name.

		Tries (in order):
		  1. block.par.{baseName} -- works for built-in sequences
		  2. block.par[{baseName}] -- bracket access fallback
		  3. target.par.{seqName}{blockIndex}{lowercase baseName} -- works
		     for custom sequences where block.par attribute access returns
		     None (TD's custom-sequence block.par lookup is broken).
		"""
		# Try attribute access first (works for built-in seqs)
		par = getattr(block.par, base_name, None)
		if par is not None:
			return par
		# Try bracket access
		try:
			par = block.par[base_name]
			if par is not None:
				return par
		except Exception:
			pass
		# Try full prefixed name on the target (works for custom seqs).
		# Custom sequence pars are stored as {seqName}{blockIndex}{baseName_lower}
		full_lower = f'{seq.name}{block_index}{base_name.lower()}'
		par = getattr(target.par, full_lower, None)
		if par is not None:
			return par
		# Last resort: try without lowercasing (in case of edge cases)
		full_orig = f'{seq.name}{block_index}{base_name}'
		par = getattr(target.par, full_orig, None)
		return par

	def _setParameters(self, parent, op_defs):
		"""Phase 3: Set parameter values on all operators."""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			# Built-in parameters
			is_palette_clone = op_def.get('palette_clone', False)
			if is_palette_clone:
				# A blackboxed entry carries no children -- content comes
				# back ONLY by re-cloning. Apply the exported clone
				# reference FIRST (master content populates), so the
				# explicit parameter values below overwrite master values
				# (the buttontype problem) instead of the reverse.
				self._applyPaletteCloneRef(target, op_def)
			for par_name, value in self._cloningFirst(
					op_def.get('parameters', {})):
				# clone/enablecloning were handled by
				# _applyPaletteCloneRef above for palette clones -- never
				# set them again mid-loop, where a re-established clone
				# cook would clobber values already applied.
				if is_palette_clone and par_name in _PALETTE_CLONE_SKIP_PARAMS:
					continue
				self._setParValue(target, par_name, value)

			# Custom parameter values
			flat_defs = TDXNExt._flattenCustomPars(
				op_def.get('custom_pars', {}))
			self._setCustomParValues(
				target, flat_defs, from_master=is_palette_clone)

			# Recurse
			children = op_def.get('children', [])
			if children and target.isCOMP:
				self._setParameters(target, children)

	@staticmethod
	def _cloningFirst(params: dict) -> list:
		"""A built-in parameter dict's items with `enablecloning` first.

		`clone` applied while Enable Cloning is still at its default ON makes
		TD re-sync from the master at once, replacing authored children and
		custom pages. File order cannot be trusted to prevent that:
		type_defaults sorts `clone` ahead of `enablecloning` (issue #209).
		Only an OFF moves: turning cloning on stays after `clone`, as before.
		"""
		return sorted(params.items(), key=lambda kv: not (
			kv[0] == 'enablecloning' and not kv[1]))

	def _applyPaletteCloneRef(self, target, op_def):
		"""Re-establish a blackboxed palette clone's link to its master.

		A palette_clone entry carries no children in the .tdn -- the
		rebuilt shell refills itself only by re-cloning, so the exported
		clone reference must be applied. It is applied FIRST and the op
		force-cooked, so the master's content (children, custom pars,
		par values) lands before the explicit parameter values -- those
		then overwrite master values, not the reverse.

		The exported reference is used only when the created op did not
		auto-set its own RESOLVING clone (native widgets do:
		create(buttonCOMP) clones from /sys/TDTox/defaultCOMPs), so a
		stale reference in an old .tdn never overwrites a healthy
		auto-set link.
		"""
		params = op_def.get('parameters', {})
		clone_val = params.get('clone')
		if clone_val is None:
			return  # pre-fix .tdn (reference was stripped) -- nothing to apply
		clone_par = getattr(target.par, 'clone', None)
		if clone_par is None:
			return
		try:
			existing = clone_par.eval()
			if existing is not None and hasattr(existing, 'path'):
				return  # auto-set by create() and resolving -- keep it
		except Exception:
			pass  # broken auto-set value -- replace with the exported one
		# the master's content reads parent.<Shortcut> / op.<Shortcut>: name
		# the shell before it fills, or its first cook errors against nothing
		for name in ('parentshortcut', 'opshortcut'):
			if name in params:
				self._setParValue(target, name, params[name])
		enable_val = params.get('enablecloning')
		if enable_val is not None:
			self._setParValue(target, 'enablecloning', enable_val)
		self._setParValue(target, 'clone', clone_val)
		try:
			target.cook(force=True)
		except Exception:
			pass

	def _setCustomParValues(self, target, flat_defs, from_master=False):
		"""Set custom parameter values on a single operator from flat defs.

		Handles single values, multi-component values (RGB, XYZ, etc.),
		and expression/bind modes via _setParValue shorthand. `from_master`:
		target's parameters came from a clone master, not from these defs,
		so one the file leaves at its default holds the master's value.
		"""
		for par_def in flat_defs:
			par_name = par_def.get('name', '')
			style = par_def.get('style', '')

			# Single value
			if 'value' in par_def:
				value = par_def['value']
				if value is not None:
					self._setParValue(target, par_name, value)
			# A value equal to its (non-standard) default is OMITTED on export,
			# and append*(replace=True) + .default leave .val at 0 (probed
			# 2025.33230), so seed .val from `default` on EVERY component.
			# The single-component-only seed left every RGB/XYZ/size>1 tuplet
			# at 0 (field: Ditherizer 'Light Colour' pasted black, 2026-09-13).
			# A black-boxed palette clone is seeded at a standard default
			# too: the lister's master ships Allow Undo on, and a clone
			# that had it off came back on (issue #209).
			elif ('values' not in par_def
					and ('default' in par_def or from_master)
					and style not in ('Pulse', 'Momentary', 'Header',
									  'Sequence')):
				self._seedCustomParDefault(target, par_def, par_name, style)

			# Multi-component values
			if 'values' in par_def:
				suffixes = STYLE_SUFFIXES.get(style, [])
				values = par_def['values']

				if suffixes:
					# 'name' is the group base name (spec) -- components
					# are base+suffix, e.g. 'Labelbgcolor' + 'r'. Same
					# legacy-compat resolution as creation.
					base_name, _ = self._customParGroupBase(
						par_def, par_name, suffixes)
					# TD reports 'RGBA' for both RGB and RGBA;
					# use values count to pick correct suffixes
					actual_suffixes = suffixes[:len(values)]

					for suffix, val in zip(actual_suffixes, values):
						if val is not None:
							self._setParValue(
								target, base_name + suffix, val)
				elif style in ('Float', 'Int') and len(values) > 1:
					# Numeric multi-component: suffix is 1, 2, 3...
					for i, val in enumerate(values):
						if val is not None:
							self._setParValue(
								target, f'{par_name}{i+1}', val)

	def _customParComponentNames(self, par_def: dict, par_name: str,
								 style: str) -> list[str]:
		"""Component par names of a custom def, in component order.

		Suffix styles: base + suffix (Lightr/g/b, arity per
		_customParGroupBase); Float/Int size>1: numeric suffix (Range1..N);
		everything else: the name itself.
		"""
		suffixes = STYLE_SUFFIXES.get(style, [])
		if suffixes:
			base_name, count = self._customParGroupBase(
				par_def, par_name, suffixes)
			return [base_name + s for s in suffixes[:count]]
		try:
			size = int(par_def.get('size') or 1)
		except (TypeError, ValueError):
			size = 1
		if style in ('Float', 'Int') and size > 1:
			return [f'{par_name}{i + 1}' for i in range(size)]
		return [par_name]

	def _seedCustomParDefault(self, target: 'OP', par_def: dict,
							  par_name: str, style: str) -> None:
		"""Set each component's .val to its authored `default` (constant).

		A list maps 1:1, a scalar broadcasts (as _applyGroupAttr does). Raw
		.val assignment, never _setParValue: `default` is a constant by
		contract, so a Str default starting with '=' or '~' must not be read
		as expression/bind shorthand.
		"""
		names = self._customParComponentNames(par_def, par_name, style)
		# no `default` in the definition (a clone master's parameter at a
		# standard default): the parameter's own
		own = 'default' not in par_def
		default = par_def.get('default')
		if isinstance(default, (list, tuple)):
			defaults = list(default)
		else:
			defaults = [default] * len(names)
		for name, d in zip(names, defaults):
			if d is None and not own:
				continue
			par = getattr(target.par, name, None)
			if par is None or par.isPulse:
				continue
			try:
				want = par.default if own else d
				par.val = want
				if par.isMenu and par.menuSource and par.val != want:
					# as a value is in _setParValue: _settleUnapplied
					self._noteUnapplied(target, name, 'menu', want)
			except Exception as e:
				self._log(
					f'Could not seed {name} from its default on '
					f'{target.path}: {e}', 'DEBUG')

	def _setParValue(self, target, par_name, value):
		"""Set a single parameter value (constant, expression, or bind).

		Expression shorthand: strings starting with '=' are expressions,
		strings starting with '~' are bind expressions. Use '==' or '~~'
		to escape a literal leading '=' or '~'.
		"""
		# Embody's link on a COMP it tracks: no file sets it, as none Embody
		# writes carries it (_exportBuiltinParams)
		if par_name == 'externaltox' and (
				self._hasTOXTag(target) or self._hasTDXNTag(target)):
			return
		par = getattr(target.par, par_name, None)
		if par is None:
			self._noteUnapplied(target, par_name, 'value', value)
			return

		try:
			# A constant on an action par would FIRE it on load; only an
			# expression or bind is state there (see _exportCustomParGroup).
			is_ref = (isinstance(value, dict)
					  or (isinstance(value, str)
						  and value[:1] in ('=', '~')
						  and value[:2] not in ('==', '~~')))
			if not is_ref and (par.isPulse or par.isMomentary):
				return
			if isinstance(value, str):
				if value.startswith('='):
					if value.startswith('=='):
						# Escaped literal '='
						par.val = value[1:]
					else:
						par.expr = value[1:]
						par.mode = ParMode.EXPRESSION
				elif value.startswith('~'):
					if value.startswith('~~'):
						# Escaped literal '~'
						par.val = value[1:]
					else:
						par.bindExpr = value[1:]
						par.mode = ParMode.BIND
				else:
					par.val = self._rebaseImportedOPValue(par, value)
					if (par.isCustom and par.isMenu and par.menuSource
							and par.val != value):
						# its source listed nothing yet: _settleUnapplied
						self._noteUnapplied(target, par_name, 'menu', value)
			elif isinstance(value, dict):
				# Legacy v1.0 format support
				if 'expr' in value:
					par.expr = value['expr']
					par.mode = ParMode.EXPRESSION
				elif 'bind' in value:
					par.bindExpr = value['bind']
					par.mode = ParMode.BIND
			else:
				par.val = value
			if self._file_modes is not None:
				self._file_modes[(target.id, par.name)] = par.mode
		except Exception as e:
			self._log(
				f'Failed to set {par_name} on {target.path}: {e}', 'WARNING')

	def _setReadOnly(self, parent, op_defs) -> None:
		"""Phase 6b: apply each entry's `read_only` (see _exportReadOnly)."""
		for op_def in op_defs:
			spec = op_def.get('read_only')
			children = op_def.get('children')
			if not spec and not children:
				continue
			target = self._resolveOp(parent, op_def)
			if not target:
				continue
			if spec:
				self._applyReadOnly(target, spec)
			if children and target.isCOMP:
				self._setReadOnly(target, children)

	def _applyReadOnly(self, target, spec) -> None:
		"""Lock target's built-in parameters as a `read_only` value says:
		True for all of them, else names, '-name' to unlock."""
		try:
			if spec is True:
				for p in target.pars():
					if not p.isCustom:
						p.readOnly = True
				return
			for entry in spec if isinstance(spec, list) else ():
				name = str(entry).lstrip('-')
				locked = not str(entry).startswith('-')
				par = getattr(target.par, name, None)
				if par is None:
					self._noteUnapplied(target, name, 'lock', locked)
				else:
					par.readOnly = locked
		except Exception as e:
			self._log(f'Failed to set read_only on {target.path}: {e}',
					  'WARNING')

	def _noteUnapplied(self, target, par_name: str, kind: str, value) -> None:
		"""Remember a parameter the file sets ('value'), locks ('lock') or
		defines ('definition') and the operator lacks, or a menu value
		its source did not list yet ('menu'), for _settleUnapplied.
		Nothing outside an import."""
		if self._unapplied is not None:
			self._unapplied.setdefault(target.path, {}).setdefault(
				par_name, {})[kind] = value

	def _readBinds(self) -> None:
		"""Read each parameter the import's file bound. A master knows its
		bind references, and a menu that lists what they list (TD's
		recorder) has entries, only once the bound parameter was read;
		nothing reads it during an import (measured 2025.33230, #209)."""
		for (op_id, name), mode in (self._file_modes or {}).items():
			if mode != ParMode.BIND:
				continue
			try:
				getattr(op(op_id).par, name).eval()
			except Exception:
				pass  # gone, or a bind that does not resolve: TD shows it

	# operators named one by one before the rest are counted
	_UNAPPLIED_WARN_LIMIT = 10
	# types whose parameters are their plugin's, there once it loaded
	_PLUGIN_TYPES = ('cplusplus', 'audiovst')

	def _settleUnapplied(self, retry: bool) -> dict:
		"""Report the parameters this import set and an operator does not
		have, which used to vanish without a word, and the menus that never
		listed the value they were given; {path: [names]}.

		A C++ operator's parameters are its plugin's and exist only once it
		has loaded, so with `retry` one is cooked and asked again first
		(issue #209 finding C; not verified against a real plugin, there
		was none on the build machine 2026-12-03). Anything else is a
		parameter this TD build does not have.
		"""
		left = {}
		if any('menu' in state for entries in (self._unapplied or {}).values()
			   for state in entries.values()):
			self._readBinds()
		for path, entries in (self._unapplied or {}).items():
			target = op(path)
			if target is None:
				continue
			plugin = target.opType.startswith(self._PLUGIN_TYPES)
			if retry and plugin:
				try:
					target.cook(force=True)
				except Exception as e:
					self._log(f'Could not cook {path}: {e}', 'DEBUG')
			missing, unlisted = [], []
			for name, state in entries.items():
				par = getattr(target.par, name, None)
				if par is None:
					missing.append(name)
					continue
				if 'value' in state:
					self._setParValue(target, name, state['value'])
				if 'menu' in state:
					# a menu filled from an operator made or filled after
					# it: a COMP that is not cooking keeps the empty answer,
					# and the same source assigned again does nothing;
					# cleared first, it asks (measured 2025.33230)
					source = par.menuSource
					par.menuSource = ''
					par.menuSource = source
					try:
						par.val = state['menu']
					except Exception as e:
						self._log(f'Could not set {name} on {path}: {e}',
								  'DEBUG')
					if par.val != state['menu']:
						unlisted.append(name)
				if 'lock' in state:
					par.readOnly = state['lock']
			if not (missing or unlisted):
				continue
			left[path] = missing + unlisted
			if unlisted and len(left) <= self._UNAPPLIED_WARN_LIMIT:
				self._log(
					f'{path}: the menu of {", ".join(unlisted)} does not '
					f'list the value the file sets, which was not applied',
					'WARNING')
			if missing and len(left) <= self._UNAPPLIED_WARN_LIMIT:
				self._log(
					f'{path} has no parameter named {", ".join(missing)}: '
					f'what the file sets there was not applied'
					+ (' (a C++ or VST operator gets them from its '
					   'plugin; import again once it has loaded)'
					   if plugin else ''), 'WARNING')
		if len(left) > self._UNAPPLIED_WARN_LIMIT:
			self._log(
				f'{len(left) - self._UNAPPLIED_WARN_LIMIT} more operators '
				f'lack parameters the file sets; the import result lists '
				f'them all (unapplied_parameters)', 'WARNING')
		return left

	def _resetSpawnedFlags(self, dock) -> None:
		"""Give a companion TD spawned its type's creation flags: its entry
		is written against those, and TD spawns it with others (a GLSL TOP's
		DATs have their viewer on, a new text DAT has it off)."""
		for name, value in self._creationState(dock)['flags'].items():
			try:
				if _flagApplies(dock, name) and getattr(dock, name) != value:
					setattr(dock, name, value)
			except Exception as e:
				self._log(f'Could not reset {name} on {dock.path}: {e}',
						  'DEBUG')

	def _resyncSiblingClones(self, parent, op_defs):
		"""Phase 8.7: pulse Enable Cloning on every imported COMP whose entry
		had no children but an enabled clone reference (sibling clone black
		box, see _isSiblingCloneBlackbox). Recurses into exported children.
		"""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue
			kids = op_def.get('children')
			if kids:
				self._resyncSiblingClones(target, kids)
				continue
			params = op_def.get('parameters') or {}
			if not params.get('clone') or not target.isCOMP:
				continue
			pulse = getattr(target.par, 'enablecloningpulse', None)
			enable = getattr(target.par, 'enablecloning', None)
			if pulse is not None and enable is not None and enable.eval():
				try:
					pulse.pulse()
				except Exception as e:
					self._log(f'Clone re-sync failed on {target.path}: {e}', 'WARNING')

	def _deferExport(self, target, flag_name: str) -> bool:
		"""True for a CHOP's export flag: the import turns it on at the end
		instead (rearmExports).

		TD binds as the flag turns on, so here it would bind before what it
		drives is built, and it cooks the CHOP: a Script CHOP then ran the
		setup of TD's template callbacks, Phase 6 not having written its
		own yet, and kept the template's Valuea and Valueb (measured
		2025.33230; issue #209, field 2026-12-05).
		"""
		if (flag_name != 'export' or not target.isCHOP
				or self._exporters is None):
			return False
		self._exporters.append(target.path)
		return True

	def _setFlags(self, parent, op_defs):
		"""Phase 4: Set operator flags.

		Accepts array format: ['viewer', '-expose'] where '-' prefix means False.
		Also accepts legacy dict format: {'viewer': true} for compatibility.
		"""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			flags_data = op_def.get('flags', [])
			if isinstance(flags_data, list):
				for entry in flags_data:
					# The schema pins the flag names; the importer used to
					# setattr ANY name from the file (TDXN review 2026-08-30).
					if not isinstance(entry, str) or entry.lstrip('-') not in DEFAULT_FLAGS:
						self._log(f'Ignoring unknown flag {entry!r} on {target.path}', 'DEBUG')
						continue
					# COMP-only flags must not be forced onto a TOP/CHOP/SOP/DAT
					# now that the table carries them (2026-09-04).
					if not _flagApplies(target, entry.lstrip('-')):
						continue
					try:
						if entry.startswith('-'):
							setattr(target, entry[1:], False)
						elif not self._deferExport(target, entry):
							setattr(target, entry, True)
					except Exception as e:
						self._log(f'Failed to set flag {entry} on {target.path}: {e}', 'DEBUG')
			elif isinstance(flags_data, dict):
				# Legacy dict format
				for flag_name, value in flags_data.items():
					if not _flagApplies(target, flag_name):
						continue
					try:
						if not (value and self._deferExport(target, flag_name)):
							setattr(target, flag_name, value)
					except Exception as e:
						self._log(f'Failed to set flag {flag_name} on {target.path}: {e}', 'DEBUG')

			# Recurse
			children = op_def.get('children', [])
			if children and target.isCOMP:
				self._setFlags(target, children)

	def _wireConnections(self, parent, op_defs):
		"""Phase 5: Wire all connections.

		Accepts string array format: ['noise1', null, 'level1'] where
		position = input index. Also accepts legacy dict format for compat.
		"""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			# Operator connections (left/right)
			self._wireConnectionList(
				parent, target, op_def.get('inputs', []), comp=False)

			# COMP connections (top/bottom)
			self._wireConnectionList(
				parent, target, op_def.get('comp_inputs', []), comp=True)

			# Recurse
			children = op_def.get('children', [])
			if children and target.isCOMP:
				self._wireConnections(target, children)

	def _wireConnectionList(self, parent, target, conn_list, comp=False):
		"""Wire a list of connections (operator or COMP level).

		conn_list can be:
		  - String array: ['source1', null, 'source2'] (position = index)
		  - Mapping entries at their position: {'source': 'name', 'out': N}
		    when the wire leaves the source's output connector N (v2.1)
		  - Legacy dict array: [{'index': 0, 'source': 'name'}]
		"""
		for i, entry in enumerate(conn_list):
			# Determine source_ref, dest_index and the source output index
			out_index = 0
			if entry is None:
				continue
			if isinstance(entry, str):
				source_ref = entry
				dest_index = i
			elif isinstance(entry, dict):
				source_ref = entry.get('source')
				# legacy entries carry the destination index explicitly;
				# v2.1 mappings sit at their position like string entries
				dest_index = entry.get('index', i)
				try:
					out_index = int(entry.get('out', 0) or 0)
				except (TypeError, ValueError):
					out_index = 0
				if not source_ref:
					continue
			else:
				continue

			# Resolve source (sibling name or full path)
			source = parent.op(source_ref)
			if not source:
				source = op(source_ref)  # Try full path

			if not source:
				self._log(
					f'Connection source not found: {source_ref} -> '
					f'{target.name}[{dest_index}]', 'WARNING')
				continue

			try:
				if comp:
					if hasattr(source, 'outputCOMPConnectors'):
						source.outputCOMPConnectors[0].connect(
							target.inputCOMPConnectors[dest_index])
				else:
					src_conns = source.outputConnectors
					tgt_conns = target.inputConnectors
					if src_conns and out_index >= len(src_conns):
						self._log(
							f'Source output {out_index} missing: '
							f'{source_ref} -> {target.name}[{dest_index}] '
							f'(out={len(src_conns)})', 'WARNING')
						continue
					if src_conns and dest_index < len(tgt_conns):
						src_conns[out_index].connect(tgt_conns[dest_index])
					elif (src_conns and target.isCOMP
							and hasattr(target, 'inputCOMPConnectors')
							and dest_index < len(
								target.inputCOMPConnectors)):
						# COMPs that accept SOP/TOP/CHOP wire inputs
						# (geometryCOMP, cameraCOMP, lightCOMP, etc.)
						# may not expose inputConnectors until a cook
						# cycle runs. Fall back to COMP connectors.
						src_conns[out_index].connect(
							target.inputCOMPConnectors[dest_index])
					elif not src_conns and self._late_wires is not None:
						self._late_wires.append((parent.path, target.path, {
							'index': dest_index, 'source': source_ref,
							'out': out_index}))
					else:
						self._log(
							f'No connector available: {source_ref} -> '
							f'{target.name}[{dest_index}] '
							f'(out={len(src_conns)}, '
							f'in={len(tgt_conns)})', 'WARNING')
			except Exception as e:
				kind = 'COMP ' if comp else ''
				self._log(
					f'Failed to connect {kind}{source_ref} -> '
					f'{target.name}[{dest_index}]: {e}', 'WARNING')

	# an Engine COMP has no outputs until its engine loads, ~10 s (measured
	# 2025.33230, TD's sickEngine): a minute of tries, one every 30 frames
	_LATE_WIRE_TRIES = 120
	_LATE_WIRE_FRAMES = 30

	def _wireLate(self) -> None:
		"""Make the wires Phase 5 found no output for: a clone that reads its
		master's name off a table is filled, and has its outputs, only after
		the table has its rows (issue #209, TD's quadReproject); an Engine
		COMP only once its engine loads. Tried now, then again on later
		frames (_retryLateWires)."""
		pending, self._late_wires = self._late_wires or [], None
		self._retryLateWires(pending, self._LATE_WIRE_TRIES)

	def _retryLateWires(self, pending, tries: int) -> None:
		"""Wire each pending (parent path, target path, entry) whose source
		has an output now. The rest are tried again while tries remain, and
		logged on the last. An input wired meanwhile is left as it is, and
		one whose operators are gone is dropped."""
		waiting = []
		prev, self._late_wires = self._late_wires, (waiting if tries > 0 else None)
		try:
			for parent_path, target_path, entry in pending:
				parent, target = op(parent_path), op(target_path)
				if parent is None or target is None:
					continue
				conns = target.inputConnectors
				i = entry.get('index', 0)
				if i < len(conns) and conns[i].connections:
					continue
				self._wireConnectionList(parent, target, [entry])
		finally:
			self._late_wires = prev
		if waiting:
			if tries == self._LATE_WIRE_TRIES:
				self._log('Not wired yet, no output to wire from (tried again '
						  'every 30 frames for about a minute): ' + ', '.join(
							f"{e['source']} -> {t.rsplit('/', 1)[-1]}[{e['index']}]"
							for _, t, e in waiting), 'WARNING')
			self._scheduleLateWires(waiting, tries - 1)

	def _scheduleLateWires(self, pending, tries: int) -> None:
		run(self._retryLateWires, pending, tries,
			delayFrames=self._LATE_WIRE_FRAMES)

	def _setDATContent(self, parent, op_defs):
		"""Phase 6: Set DAT text/table content."""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			# Skip DATs marked as read-only during export (v1.2+).
			if op_def.get('dat_read_only'):
				children = op_def.get('children', [])
				if children and target.isCOMP:
					self._setDATContent(target, children)
				continue

			if 'dat_content' in op_def and target.family == 'DAT':
				try:
					fmt = op_def.get('dat_content_format', 'text')
					content = op_def['dat_content']
					if fmt == 'table':
						# a Set Size table answers a write to its cells by
						# zeroing Rows/Cols and dropping their expressions to
						# constant mode (measured 2025.33230): give both back.
						# Only upward: the content is never cut to fit.
						sized = [(p, p.mode, p.val) for p in (
							getattr(target.par, n, None) for n in ('rows', 'cols'))
							if p is not None]
						target.clear()
						for row in content:
							target.appendRow(row)
						for p, mode, val in sized:
							if mode != ParMode.CONSTANT:
								p.mode = mode
							elif p.val < val:
								p.val = val
					else:
						# v2.0 writes a plain string; v1.5 wrote a list of lines -- join for back-compat:
						target.text = '\n'.join(content) if isinstance(content, list) else content
				except Exception as e:
					# Downgrade "not editable" errors to DEBUG -- expected
					# for auto-generated companion DATs (info DATs, etc.)
					# from older .tdn files without the dat_read_only flag.
					err_str = str(e).lower()
					if 'not editable' in err_str:
						self._log(
							f'Skipping read-only DAT {target.path} '
							f'(auto-generated content)', 'DEBUG')
					else:
						self._log(
							f'Failed to set DAT content on '
							f'{target.path}: {e}', 'WARNING')

			# Recurse
			children = op_def.get('children', [])
			if children and target.isCOMP:
				self._setDATContent(target, children)

	def _applyStorage(self, target, storage) -> None:
		"""Store a `storage` block on target. SKIP_STORAGE_KEYS are left
		out here as on export: a runtime key that reached a file before it
		was skip-listed would otherwise come back and be written again, for
		good."""
		for key, value in (storage or {}).items():
			if key in SKIP_STORAGE_KEYS:
				continue
			if key == _DEPEND_KEY:
				self._restoreDependStorage(target, value)
				continue
			try:
				target.store(key, self._deserializeStorageValue(value, target))
			except Exception as e:
				self._log(
					f'Failed to restore storage key "{key}" '
					f'on {target.path}: {e}', 'WARNING')

	def _restoreStorage(self, parent, op_defs):
		"""Phase 6a: Restore operator storage from TDXN data."""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			self._applyStorage(target, op_def.get('storage'))

			startup_storage = op_def.get('startup_storage', {})
			if startup_storage:
				for key, value in startup_storage.items():
					if key in SKIP_STORAGE_KEYS:
						continue
					try:
						deserialized = self._deserializeStorageValue(
							value, target)
						target.storeStartupValue(key, deserialized)
					except Exception as e:
						self._log(
							f'Failed to restore startup storage key "{key}" '
							f'on {target.path}: {e}', 'WARNING')

			# Recurse
			children = op_def.get('children', [])
			if children and target.isCOMP:
				self._restoreStorage(target, children)

	def _setPositions(self, parent, op_defs):
		"""Phase 7: Set positions (last, since creation can shift things)."""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			pos = op_def.get('position', [0, 0])
			try:
				target.nodeX = pos[0]
				target.nodeY = pos[1]
			except Exception as e:
				self._log(f'Failed to set position on {target.path}: {e}', 'DEBUG')

			if 'size' in op_def:
				try:
					size = op_def['size']
					target.nodeWidth = size[0]
					target.nodeHeight = size[1]
				except Exception as e:
					self._log(f'Failed to set size on {target.path}: {e}', 'DEBUG')

			if 'color' in op_def:
				try:
					target.color = tuple(op_def['color'])
				except Exception as e:
					self._log(f'Failed to set color on {target.path}: {e}', 'DEBUG')

			if 'comment' in op_def:
				try:
					target.comment = op_def['comment']
				except Exception as e:
					self._log(f'Failed to set comment on {target.path}: {e}', 'DEBUG')

			if 'tags' in op_def:
				try:
					for tag in op_def['tags']:
						target.tags.add(tag)
				except Exception as e:
					self._log(f'Failed to set tags on {target.path}: {e}', 'DEBUG')

			# Recurse
			children = op_def.get('children', [])
			if children and target.isCOMP:
				self._setPositions(target, children)

	def _setDocking(self, parent, op_defs, exported=False):
		"""Phase 7b: Restore docking relationships. In a file from an
		export that writes `dock` (`exported`, 5.0.203 on), an entry with
		none that reused the DAT TD docked to its host is one the author
		undocked."""
		for op_def in op_defs:
			dock_ref = op_def.get('dock')
			children = op_def.get('children', [])

			if not dock_ref:
				target = self._resolveOp(parent, op_def)
				if not target:
					continue
				if (exported and op_def.get('_created_op') is target
						and target.dock is not None):
					try:
						target.dock = None
					except Exception as e:
						self._log(f'Failed to undock {target.path}: {e}',
								'WARNING')
				if children and target.isCOMP:
					self._setDocking(target, children, exported)
				continue

			target = self._resolveOp(parent, op_def)
			if not target:
				continue

			# Resolve dock target: sibling name first, then full path
			dock_target = parent.op(dock_ref)
			if not dock_target:
				dock_target = op(dock_ref)

			if dock_target:
				try:
					target.dock = dock_target
				except Exception as e:
					self._log(
						f'Failed to dock {target.path} to {dock_ref}: {e}',
						'WARNING')
			else:
				self._log(
					f'Dock target not found: {dock_ref} for {target.path}',
					'WARNING')

			# Recurse into children
			if children and target.isCOMP:
				self._setDocking(target, children, exported)

	def _createAnnotationsFromList(self, parent, annotations_data, created):
		"""Phase 7a: Create annotations in a COMP from an annotations array.

		Args:
			parent: The COMP to create annotations in
			annotations_data: List of annotation dicts from the .tdn
			created: List to append created annotation paths to
		"""
		for ann_def in annotations_data:
			try:
				name = ann_def.get('name')

				# Reuse existing annotateCOMP if one with this name already
				# exists (e.g., palette clone from the operators array).
				# Utility-aware: most annotations are utility ops and bare
				# parent.op() cannot see those -- without the fallback an
				# additive (clear_first=False) import would DUPLICATE every
				# existing annotation instead of updating it.
				ann = None
				if name:
					existing = parent.op(name)
					if existing is None:
						existing = next(
							(c for c in parent.findChildren(
								depth=1, includeUtility=True)
							 if c.name == name), None)
					if existing and existing.type == 'annotate':
						ann = existing

				if ann is None:
					# never create(): see envoy_layout.new_annotation
					ann = mod.envoy_layout.new_annotation(parent, name or None)
				# a utility, as the TD UI makes them, unless the file says not
				ann.utility = ann_def.get('utility', True)

				mode = ann_def.get('mode', 'annotate')
				ann.par.Mode = mode

				# no title is an empty one: a new annotation has TD's
				# 'Annotate' there, and kept it (issue #209)
				ann.par.Titletext = ann_def.get('title', '')

				text = ann_def.get('text', '')
				if text:
					ann.par.Bodytext = text

				pos = ann_def.get('position', [0, 0])
				ann.nodeX = pos[0]
				ann.nodeY = pos[1]

				size = ann_def.get('size')
				if size:
					ann.nodeWidth = size[0]
					ann.nodeHeight = size[1]

				color = ann_def.get('color')
				if color and ann_def.get('colorFromNode'):
					# Backcolor follows the node colour, as created; a
					# reused annotation may hold constants instead
					self._relinkAnnotationBackcolor(ann, color)
					ann.color = color
				elif color:
					ann.par.Backcolorr = color[0]
					ann.par.Backcolorg = color[1]
					ann.par.Backcolorb = color[2]
				if ann_def.get('nodeColor'):
					ann.color = ann_def['nodeColor']

				opacity = ann_def.get('opacity')
				if opacity is not None:
					ann.par.Opacity = opacity

				backAlpha = ann_def.get('backAlpha')
				if backAlpha is not None:
					ann.par.Backcoloralpha = backAlpha

				titleHeight = ann_def.get('titleHeight')
				if titleHeight is not None:
					ann.par.Titleheight = titleHeight

				bodyFontSize = ann_def.get('bodyFontSize')
				if bodyFontSize is not None:
					ann.par.Bodyfontsize = bodyFontSize

				# after the summary keys: a reference replaces its constant
				# only the annotation's own: by name this would also reach
				# the extension slots and global shortcut every COMP has
				own = {p.name for p in ann.customPars}
				foreign = []
				for par_name, value in (ann_def.get('parameters') or {}).items():
					if par_name in own:
						self._setParValue(ann, par_name, value)
					else:
						foreign.append(str(par_name))
				if foreign:
					self._log(
						f'Annotation "{name}" in {parent.path}: ignored '
						f'{", ".join(foreign[:5])} (not an annotation '
						f'parameter)', 'WARNING')
				if ann_def.get('read_only'):
					self._applyReadOnly(ann, ann_def['read_only'])
				for tag in ann_def.get('tags', ()):
					ann.tags.add(tag)
				if 'comment' in ann_def:
					ann.comment = ann_def['comment']
				self._applyStorage(ann, ann_def.get('storage'))

				created.append(ann.path)
			except Exception as e:
				self._log(
					f'Failed to create annotation '
					f'"{ann_def.get("name", "?")}": {e}', 'WARNING')

	def _importNestedAnnotations(self, parent, op_defs, created):
		"""Recursively create annotations from nested COMP data."""
		for op_def in op_defs:
			target = self._resolveOp(parent, op_def)
			if not target or not target.isCOMP:
				continue

			ann_data = op_def.get('annotations', [])
			if ann_data:
				self._createAnnotationsFromList(target, ann_data, created)

			children = op_def.get('children', [])
			if children:
				self._importNestedAnnotations(target, children, created)

	def _restoreFileLinks(self, dest) -> int:
		"""Phase 8: Restore file/syncfile parameters on externalized DATs.

		After TDXN reconstruction, DATs that were previously externalized need
		their `file` parameter re-established so TD can sync content from disk.
		Looks up each DAT in the externalizations table and restores the link.

		Args:
			dest: The reconstructed COMP operator

		Returns:
			Number of DATs whose file links were restored.
		"""
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			if not table or table.numRows < 2:
				return 0
		except Exception as e:
			self._log(f'Cannot restore file links: {e}', 'WARNING')
			return 0

		# Build lookup: op_path -> rel_file_path for DATs under dest
		dest_prefix = dest.path.rstrip('/') + '/'
		file_map = {}  # {op_path: rel_file_path}
		headers = [table[0, c].val for c in range(table.numCols)]
		has_strategy = 'strategy' in headers

		for i in range(1, table.numRows):
			row_path = table[i, 'path'].val
			if not row_path.startswith(dest_prefix):
				continue

			# Skip COMP entries (TOX/TDXN strategies)
			row_type = table[i, 'type'].val
			if has_strategy:
				strategy = normalized_strategy(table[i, 'strategy'].val)
				if strategy in ('tox', 'tdn'):
					continue
			else:
				if row_type in ('base', 'container', 'window',
								'opviewer', 'replicator', 'tdn'):
					continue

			rel_path = table[i, 'rel_file_path'].val
			if rel_path:
				file_map[row_path] = rel_path

		if not file_map:
			return 0

		restored = 0
		for op_path, rel_path in file_map.items():
			dat = op(op_path)
			if not dat or dat.family != 'DAT':
				continue

			try:
				normalized = self.ownerComp.ext.Embody.normalizePath(rel_path)
				dat.par.file = normalized
				dat.par.file.readOnly = True
				dat.par.syncfile = True
				restored += 1
			except Exception as e:
				self._log(
					f'Failed to restore file link on {op_path}: {e}',
					'WARNING')

		if restored:
			self._log(
				f'Restored file links on {restored} DAT(s) in {dest.path}',
				'INFO')

		return restored

	def _restoreTOXShells(self, dest) -> int:
		"""Phase 8.5: Load .tox content for empty shells created from tox_ref.

		_createOps tags any COMP it built from a `tox_ref` entry with a
		`_pending_tox_restore` storage key holding the relative tox path.
		This pass walks `dest`'s subtree, sets `externaltox` from that
		storage, calls `_reloadTox` (which pulses `enableexternaltoxpulse`
		-- the only working reload trigger on TD 2025; setting or toggling
		`enableexternaltox` does NOT re-read the .tox), then clears the
		marker.

		Without this, `ReconstructTDXNComps` (frame 60) with `clear_first=
		True` would destroy any TOX child that `RestoreTOXComps` (frame 45)
		had just rebuilt, and the .tox content would never reappear until
		the next project open.

		Args:
			dest: The reconstructed COMP operator

		Returns:
			Number of TOX shells restored.
		"""
		embody = self.ownerComp.ext.Embody
		restored = 0

		def _walk(comp):
			nonlocal restored
			for child in list(getattr(comp, 'children', ()) or ()):
				try:
					pending = child.fetch('_pending_tox_restore', None,
										search=False)
				except Exception:
					pending = None
				if pending:
					try:
						normalized = embody.normalizePath(pending)
						child.par.externaltox = normalized
						child.par.enableexternaltox = True
						embody._reloadTox(child)
						child.unstore('_pending_tox_restore')
						restored += 1
					except Exception as e:
						self._log(
							f'Failed to restore TOX shell {child.path}: {e}',
							'WARNING')
				else:
					if child.isCOMP:
						_walk(child)

		_walk(dest)
		if restored:
			self._log(
				f'Restored {restored} TOX shell(s) under {dest.path} from .tox',
				'INFO')
		return restored

	def _restoreTDXNShells(self, dest, restore: bool = True,
						  seen: Optional[set] = None,
						  restore_file_links: bool = True) -> list:
		"""Phase 8.6: Fill empty shells created from tdn_ref entries.

		TDXN counterpart of _restoreTOXShells: walks dest's subtree,
		imports each _pending_tdn_restore shell from its own file,
		recursing via ImportNetwork. `seen` is an ANCESTOR CHAIN, not a
		visited set: refuses true ref cycles while sibling shells
		pointing at the same file both fill. restore_file_links passes
		through unescalated. With restore=False only the markers are
		cleared (the caller's own loop imports every tracked COMP).
		Returns restored shell paths.
		"""
		embody = self.ownerComp.ext.Embody
		restored = []
		files = None  # tracked TDXN files, read once on the first shell
		if seen is None:
			seen = set()

		def _walk(comp):
			nonlocal files
			for child in list(getattr(comp, 'children', ()) or ()):
				try:
					pending = child.fetch('_pending_tdn_restore', None,
										search=False)
				except Exception:
					pending = None
				if pending:
					try:
						child.unstore('_pending_tdn_restore')
						# The shell is a new operator: its recovery pointer
						# went with the old one (issue #209). From the table,
						# never the ref: a pasted copy must not claim the
						# original's file (SKIP_STORAGE_KEYS).
						if files is None:
							files = self._tdxnFilesByPath()
						if files.get(child.path):
							child.store('_tdn_rel_path', files[child.path])
					except Exception:
						pass
					if not restore:
						continue
					try:
						abs_path = embody.buildAbsolutePath(pending)
						key = str(abs_path).replace('\\', '/').lower()
						if key in seen:
							self._log(
								f'TDXN shell restore: circular ref at '
								f'{child.path} ({pending}) -- skipping',
								'WARNING')
							continue
						if not abs_path.is_file():
							self._log(
								f'TDXN shell restore: file missing for '
								f'{child.path} ({pending}) -- left '
								f'empty', 'WARNING')
							continue
						doc = tdxn_load(
							abs_path.read_text(encoding='utf-8'))
						seen.add(key)
						try:
							res = self.ImportNetwork(
								child.path, doc, clear_first=True,
								restore_file_links=restore_file_links,
								restore_tdxn_shells=True,
								_tdxn_seen=seen)
						finally:
							seen.discard(key)
						if res.get('error'):
							self._log(
								f'TDXN shell restore failed for '
								f'{child.path}: {res["error"]}',
								'WARNING')
						else:
							restored.append(child.path)
					except Exception as e:
						self._log(
							f'Failed to restore TDXN shell '
							f'{child.path}: {e}', 'WARNING')
				else:
					if child.isCOMP:
						_walk(child)

		_walk(dest)
		if restored:
			shown = ', '.join(restored[:8])
			if len(restored) > 8:
				shown += f', ...and {len(restored) - 8} more'
			self._log(
				f'Restored {len(restored)} TDXN shell(s) under '
				f'{dest.path} from their own .tdn files: {shown}',
				'INFO')
		return restored

	# =========================================================================
	# ASYNC EXPORT HELPERS
	# =========================================================================

	def _collectAllPaths(self, parent_op, max_depth=None, depth=0,
					   embed_all=False, owned=None, inline=None):
		"""Recursively collect all exportable operator paths. `inline`, when
		given, gains every COMP whose children this file holds: the stops
		are _exportSingleOp's (palette and sibling-clone black boxes, a COMP
		with its own .tdxn or .tox, max_depth)."""
		paths = []
		if owned is None:
			owned = self.ownerComp.ext.Embody.embodyOwnedPaths()
		for child in self._exportableChildren(parent_op, depth, owned):
			paths.append(child.path)
			if not child.isCOMP:
				continue
			if (self._isRestorablePaletteClone(child)
					and self._resolvePaletteHandling(child) == 'blackbox'):
				continue
			if self._isSiblingCloneBlackbox(child):
				continue
			if self._ownFileRef(child, embed_all)[0]:
				continue
			if max_depth is None or depth < max_depth:
				if inline is not None:
					inline.add(child.path)
				paths.extend(
					self._collectAllPaths(child, max_depth, depth + 1,
										  embed_all, owned, inline))

		return paths

	@staticmethod
	def _assembleHierarchy(flat_results, root_path):
		"""Reassemble flat export results into nested hierarchy.

		Takes a dict of {op_path: op_data} and rebuilds the parent-child
		tree structure based on path relationships.
		"""
		# Group ops by their parent path
		children_by_parent = {}
		for path, data in flat_results.items():
			parent_path = path.rsplit('/', 1)[0] or '/'
			if parent_path not in children_by_parent:
				children_by_parent[parent_path] = []
			children_by_parent[parent_path].append((path, data))

		# Recursively attach children
		def attach_children(op_path, op_data):
			child_entries = children_by_parent.get(op_path, [])
			if child_entries:
				op_data['children'] = [d for _, d in child_entries]
				for child_path, child_data in child_entries:
					attach_children(child_path, child_data)

		# Build root-level list
		root_entries = children_by_parent.get(root_path, [])
		operators = []
		for path, data in root_entries:
			attach_children(path, data)
			operators.append(data)

		return operators

	@staticmethod
	def _attachAnnotations(operators, root_path, annotation_results):
		"""Attach annotation data from the main-thread collection to
		the assembled operator hierarchy (pure Python, no TD access).

		Args:
			operators: Assembled operator list (from _assembleHierarchy)
			root_path: TD root path of the export
			annotation_results: {parent_path: [annotation_dicts]} from main thread
		"""
		def _attach_recursive(ops, parent_path):
			for op_data in ops:
				op_path = parent_path.rstrip('/') + '/' + op_data['name']
				anns = annotation_results.get(op_path)
				if anns:
					op_data['annotations'] = anns
				children = op_data.get('children', [])
				if children:
					_attach_recursive(children, op_path)
		_attach_recursive(operators, root_path)

	# =========================================================================
	# PER-COMP SPLIT
	# =========================================================================

	@staticmethod
	def _splitPerComp(ops, root_path, project_name, base_dir):
		"""Split operator list into per-COMP files for multi-file TDXN export.

		Returns a dict mapping absolute file path -> list of op defs for that
		file. COMPs with a 'children' key get their own .tdn file; leaf ops
		stay in their parent file. 'children' is replaced with 'tdn_ref'
		(path relative to base_dir, forward-slash separated) in parent entries.

		Args:
			ops: List of operator defs (may include 'children' for COMPs)
			root_path: TD root path being exported (e.g., '/' or '/embody')
			project_name: Project name used as stem of root file for '/' exports
			base_dir: Absolute path to the base output directory

		Returns:
			dict mapping str(absolute_file_path) -> list of op defs
		"""
		from pathlib import Path
		base = Path(base_dir)
		result = {}

		if root_path == '/':
			root_file = base / f'{project_name}.tdn'
			root_dir = base
		else:
			path_obj = base / root_path.lstrip('/')
			root_file = path_obj.parent / (path_obj.name + '.tdn')
			root_dir = path_obj

		result[str(root_file)] = []

		def process(op_list, file_key, current_dir):
			for op_def in op_list:
				if 'children' in op_def:
					comp_name = op_def['name']
					comp_file = current_dir / f'{comp_name}.tdn'
					tdn_ref = str(comp_file.relative_to(base)).replace('\\', '/')
					entry = {k: v for k, v in op_def.items() if k != 'children'}
					entry['tdn_ref'] = tdn_ref
					result[file_key].append(entry)
					child_key = str(comp_file)
					result[child_key] = []
					process(op_def['children'], child_key, current_dir / comp_name)
				else:
					result[file_key].append(op_def)

		process(ops, str(root_file), root_dir)
		return result

	# =========================================================================
	# HELPERS
	# =========================================================================

	# Per-COMP storage key and valid values for palette handling decisions.
	_PALETTE_HANDLING_KEY = '_tdn_palette_handling'
	_PALETTE_HANDLING_VALUES = ('blackbox', 'fullexport')

	def _resolvePaletteHandling(self, target):
		"""Resolve how to handle a detected palette COMP during TDXN export.

		Precedence:
		  1. Per-COMP storage override (`_tdn_palette_handling`).
		  2. Embody `Tdxnpalettehandling` par:
		       - `blackbox` / `fullexport` -> return directly.
		       - `ask` -> prompt user via `_promptPaletteHandling`, which
		         stores the decision on the target and returns it.
		  3. Fallback: `blackbox` (safe default, preserves old behavior).
		"""
		try:
			stored = target.fetch(self._PALETTE_HANDLING_KEY, None,
								  search=False)
		except Exception:
			stored = None
		if stored in self._PALETTE_HANDLING_VALUES:
			return stored

		try:
			par_val = self.ownerComp.par.Tdxnpalettehandling.eval()
		except Exception:
			par_val = 'blackbox'

		if par_val in self._PALETTE_HANDLING_VALUES:
			return par_val

		# par_val == 'ask' (or unexpected).
		# Read-only / non-interactive callers (e.g. diff_tdn's gather) set
		# _tdxn_suppress_palette_prompt so export never blocks on a modal dialog
		# and never mutates the Tdxnpalettehandling par. Fall back to the safe
		# 'blackbox' handling and warn instead of prompting.
		if getattr(self, '_tdxn_suppress_palette_prompt', False):
			try:
				self._log(
					f'Palette handling is "ask" but export is non-interactive '
					f'for {target.path}; using "blackbox" (palette internals '
					f'export as references). Set Tdxnpalettehandling explicitly '
					f'to silence this.', 'WARNING')
			except Exception:
				pass
			return 'blackbox'

		return self._promptPaletteHandling(target)

	def _promptPaletteHandling(self, target):
		"""Prompt user for palette handling on this COMP; persist the choice.

		Four buttons:
		  0: Black Box (this COMP)     -> stored on target
		  1: Full Export (this COMP)   -> stored on target
		  2: Black Box for All         -> Tdxnpalettehandling = blackbox
		  3: Full Export for All       -> Tdxnpalettehandling = fullexport
		Returns the effective handling string.
		"""
		try:
			embody = self.ownerComp.ext.Embody
			choice = embody._messageBox(
				'Embody - Palette Component Detected',
				f'Palette component "{target.name}" ({target.opType}) found '
				f'in TDXN export at {target.path}.\n\n'
				f'- Black Box: reference the palette only; internals are '
				f're-dropped on import. Recommended for stock palette COMPs.\n'
				f'- Full Export: export all internals. Use when this COMP has '
				f'been heavily customized internally.',
				buttons=['Black Box', 'Full Export',
						 'Black Box for All', 'Full Export for All'])
		except Exception as e:
			self._log(
				f'Palette prompt failed on {target.path}: {e} '
				f'(defaulting to blackbox)', 'WARNING')
			return 'blackbox'

		if choice == 0:
			target.store(self._PALETTE_HANDLING_KEY, 'blackbox')
			return 'blackbox'
		if choice == 1:
			target.store(self._PALETTE_HANDLING_KEY, 'fullexport')
			return 'fullexport'
		if choice == 2:
			try:
				self.ownerComp.par.Tdxnpalettehandling = 'blackbox'
			except Exception:
				pass
			return 'blackbox'
		if choice == 3:
			try:
				self.ownerComp.par.Tdxnpalettehandling = 'fullexport'
			except Exception:
				pass
			return 'fullexport'
		# -1: suppressed or unanswered. Blackboxing drops a customized clone's
		# interior, so never silently. Inside a save every clone is collected
		# for ONE WARNING (flushPaletteUnanswered); otherwise WARNING once per
		# clone, DEBUG after (issue #109).
		if self.ownerComp.fetch('_suppress_dialogs', False, search=False):
			if target.path not in self._palette_unanswered_pending:
				self._palette_unanswered_pending.append(target.path)
			self._log(f'Palette handling for {target.path} not answered in the '
					  f'save window; exporting it as "blackbox"', 'DEBUG')
			return 'blackbox'
		first = target.path not in self._palette_unanswered_warned
		self._palette_unanswered_warned.add(target.path)
		self._log(
			f'Palette handling for {target.path} was not answered (dialog '
			f'closed, or nobody to answer it); using "blackbox": its internals '
			f'export as a reference, so any changes made inside it are not in '
			f'the .tdxn. Set Tdxnpalettehandling explicitly to choose.',
			'WARNING' if first else 'DEBUG')
		return 'blackbox'

	def flushPaletteUnanswered(self) -> None:
		"""Log the save's unanswered palette prompts as ONE WARNING, then
		clear them. execute.onProjectPreSave calls it after every export
		(issue #109 review); tier 2, for the COMP's own execute DAT."""
		pending = list(self._palette_unanswered_pending)
		self._palette_unanswered_pending.clear()
		if not pending:
			return
		shown = ', '.join(pending[:5])
		if len(pending) > 5:
			shown += f', ... (+{len(pending) - 5} more)'
		self._log(
			f'Palette handling was not answered for {len(pending)} clone(s) '
			f'during this save (dialogs are suppressed while saving): {shown}. '
			f'Each exported as "blackbox", so changes made inside them are not '
			f'in the .tdxn. Set Tdxnpalettehandling, or a per-COMP choice, to '
			f'decide.', 'WARNING')

	def _isPaletteClone(self, target):
		"""Check if a COMP is a palette component from TD's shipped palette.

		Detection uses two strategies, in order:

		1. Catalog lookup (fast path): if the operator's name and OPType
		   both match a known palette entry, it's a palette component.
		   The catalog is built by CatalogManagerExt at startup.

		2. Clone expression heuristic (fallback): checks the clone
		   parameter for known system prefixes (TDBasicWidgets, TDResources,
		   TDTox, /sys/). Catches components whose clone was set by the
		   palette drag-and-drop mechanism but whose name was changed.
		"""
		if not target.isCOMP:
			return False

		classified = False

		# --- Strategy 1: catalog lookup ---
		if self._palette_catalog:
			entry = self._palette_catalog.get(target.name)
			if entry:
				# Support both dict format {type, min_children} and legacy str
				if isinstance(entry, dict):
					expected_type = entry.get('type', '')
					min_children = entry.get('min_children', 0)
				else:
					expected_type = entry
					min_children = 0
				if target.opType == expected_type:
					# Child count floor: reject user COMPs with same name that
					# have far fewer children than the real palette component.
					# Threshold is half the scanned count (tolerates user mods).
					floor = max(1, min_children // 2) if min_children > 0 else 0
					if floor == 0 or len(target.children) >= floor:
						classified = True

		# --- Strategy 2: clone expression heuristic ---
		# Exclude /sys/TDTox/defaultCOMPs/* - these are TD's native-operator
		# templates (every fresh buttonCOMP/panelCOMP/etc. clones from there
		# by default). Not palette components; internals are minimal and
		# export cleanly. Treated like any other normal COMP.
		clone_par = getattr(target.par, 'clone', None)
		# 'is None', never truthiness: bool(Par) EVALUATES the parameter,
		# so a broken clone expression (e.g. a widget master that no
		# longer exists) raises tdError outside any guard and aborts the
		# whole export.
		if clone_par is None:
			return False
		try:
			clone_op = clone_par.eval()
		except Exception as e:
			# Broken clone expression (e.g. a widget master that no longer
			# exists). NOT a palette clone even if the expr names a palette
			# source: blackboxing omits children on the promise the master
			# restores them, and a missing master cannot -- full export is
			# the only faithful serialization.
			self._log(
				f'Broken clone expression on {target.path} -- '
				f'exporting fully: {e}', 'DEBUG')
			return False
		try:
			if not classified:
				if clone_op and hasattr(clone_op, 'path'):
					cpath = clone_op.path
					if cpath.startswith('/sys/TDTox/defaultCOMPs/'):
						return False
					if cpath.startswith('/sys/'):
						classified = True
				if not classified and clone_par.mode == ParMode.EXPRESSION:
					expr = clone_par.expr
					if 'defaultCOMPs' in expr:
						return False
					if any(s in expr for s in (
							'TDBasicWidgets', 'TDResources', 'TDTox')):
						classified = True
		except Exception as e:
			self._log(
				f'Error checking palette clone for {target.path}: {e}',
				'DEBUG')
			return False

		return classified

	def _cloneRestorable(self, target):
		"""True when TD's cloning can refill this COMP from its master.

		Blackboxing omits children/custom pars on the promise that
		re-cloning restores them on rebuild. That promise requires
		cloning to be ON and the master to resolve LIVE right now. A
		disabled or unresolvable clone (e.g. TauCeti widgets whose expr
		is "op.TDBasicWidgets... if hasattr(...) else ''") holds local
		authored content that only a full export preserves -- gate every
		blackbox decision on this, never on classification alone.
		"""
		try:
			clone_par = getattr(target.par, 'clone', None)
			if clone_par is None:
				return False
			enable_par = getattr(target.par, 'enablecloning', None)
			if enable_par is not None and not enable_par.eval():
				return False
			clone_op = clone_par.eval()
			return clone_op is not None and hasattr(clone_op, 'path')
		except Exception:
			return False

	def _isRestorablePaletteClone(self, target) -> bool:
		"""A palette component TD can refill from its master: the only kind
		treated as palette boilerplate. A user's own COMP that shares a
		palette name (`feedback`, `logger`; issue #209) has no live clone
		source and is ordinary content to every walk."""
		return self._isPaletteClone(target) and self._cloneRestorable(target)

	def _isSiblingCloneBlackbox(self, target):
		"""True when target is an enabled, non-immune clone of a sibling COMP
		that is not itself a clone: its children can be omitted from the
		file and rebuilt by cloning (see _exportSingleOp, Phase 8.7).
		"""
		try:
			if not target.isCOMP or self._isPaletteClone(target):
				return False
			if not self._cloneRestorable(target):
				return False
			master = target.par.clone.eval()
			if (master is None or not master.isCOMP
					or master.path == target.path
					or master.parent().path != target.parent().path):
				return False
			master_clone = getattr(master.par, 'clone', None)
			if master_clone is not None and master_clone.eval() is not None:
				return False
			if getattr(target, 'cloneImmune', False) or getattr(target, 'componentCloneImmune', False):
				return False
			for child in target.findChildren(includeUtility=True):
				if getattr(child, 'cloneImmune', False) or getattr(child, 'componentCloneImmune', False):
					return False
			# one walk of a master per export, however many clones it has
			held = self._clone_children_cache.get(master.path)
			if held is None:
				held = self._clone_children_cache[master.path] = frozenset(
					master.relativePath(c) for c in master.findChildren())
			extra = sorted(
				{target.relativePath(c) for c in target.findChildren()}
				- held)
			if extra:
				# written in full so the file shows them; TD removes
				# them at its next sync and no rebuild restores them
				key = (target.path, 'clone_diverged')
				if key not in self._omit_warned:
					self._omit_warned.add(key)
					self._log(
						f'{target.path} is an enabled clone of '
						f'{master.path} that holds operators its master '
						f'does not ({", ".join(extra[:5])}). They are '
						f'written to the file, but TouchDesigner removes '
						f'them at its next clone sync and a rebuild '
						f'cannot restore them. To keep them, turn Enable '
						f'Cloning off on it or externalize it as TOX.',
						'WARNING')
				return False
			return True
		except Exception:
			return False

	@staticmethod
	def _isInsideAnimationCOMP(target):
		"""Return True if target has an animationCOMP in its immediate parent.

		animationCOMP stores all keyframe data in direct-child tableDATs
		(keys, channels, graph, attributes). Checking only the direct parent
		is sufficient -- these DATs are never nested deeper inside the COMP.
		"""
		p = target.parent()
		return p is not None and p.opType == 'animationCOMP'

	def _getCloneSourceDiffs(self, target):
		"""Find params that differ from the clone source but match p.default.

		For palette clones, _exportBuiltinParams compares against p.default.
		But p.default can differ from the clone source's actual value (e.g.
		buttontype: p.default is "momentary" but clone source is "toggledown").
		This method finds params that were wrongly skipped because they match
		p.default but differ from the clone source -- these need to be exported
		so they survive the strip/restore rebuild cycle.
		"""
		clone_par = getattr(target.par, 'clone', None)
		# 'is None', never truthiness -- bool(Par) evaluates the parameter
		# and a broken clone expression raises (see _isPaletteClone).
		if clone_par is None:
			return {}
		try:
			clone_source = clone_par.eval()
			if not clone_source or not hasattr(clone_source, 'par'):
				return {}
		except Exception:
			return {}

		op_type = target.opType
		if op_type not in self._exportable_cache:
			self._buildParCache(target)
		exportable = self._exportable_cache[op_type]
		defaults = self._defaults_cache[op_type]

		diffs = {}
		for p in target.pars():
			name = p.name
			if name not in exportable or exportable[name]:
				continue  # unknown, or a Pulse/Momentary: never a constant
			if name in _PALETTE_CLONE_SKIP_PARAMS:
				continue
			if p.mode != ParMode.CONSTANT:
				continue  # Expressions already exported by _exportBuiltinParams
			try:
				current = p.val
				builtin_default = defaults.get(name)
				# Only interested in params that matched p.default
				# (and were therefore skipped) but differ from clone source
				if not self._valuesDiffer(current, builtin_default):
					src_par = getattr(clone_source.par, name, None)
					if src_par is not None:
						src_val = src_par.val if src_par.mode == ParMode.CONSTANT else src_par.eval()
						if self._valuesDiffer(current, src_val):
							diffs[name] = self._serializeValue(current)
			except Exception:
				pass
		return diffs

	def _tdxnFilesByPath(self) -> dict:
		"""{COMP path: rel file path} for every TDXN row in the externalizations table."""
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			if not table or table.numRows < 2:
				return {}
			if table[0, 'strategy'] is None:
				return {}
		except Exception:
			return {}
		files = {}
		for i in range(1, table.numRows):
			if normalized_strategy(table[i, 'strategy'].val) == 'tdn':
				files[table[i, 'path'].val] = table[i, 'rel_file_path'].val
		return files

	def _getTDXNExternalizedPaths(self) -> set:
		"""Return a set of all TDXN-strategy COMP paths from the externalizations table."""
		return set(self._tdxnFilesByPath())

	def _getTOXExternalizedPaths(self) -> set:
		"""Return a set of all TOX-strategy COMP paths from the externalizations table."""
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			if not table or table.numRows < 2:
				return set()
			if table[0, 'strategy'] is None:
				return set()
		except Exception:
			return set()
		paths = set()
		for i in range(1, table.numRows):
			if table[i, 'strategy'].val == 'tox':
				paths.add(table[i, 'path'].val)
		return paths

	def _stripNestedTDXNChildren(self, op_defs: list, parent_path: str,
								tdxn_paths: set) -> list:
		"""Remove children from op_defs for COMPs with their own TDXN entry.

		The child COMP shell is still created (its operator definition remains),
		but its children array is emptied -- the child's own .tdn file is the
		source of truth for its internal network.

		Args:
			op_defs: List of operator definitions (mutated in place)
			parent_path: TD path of the COMP being imported into
			tdxn_paths: Set of all TDXN-strategy paths from externalizations table

		Returns:
			List of child paths that were skipped (for logging)
		"""
		skipped = []
		for op_def in op_defs:
			name = op_def.get('name')
			if not name:
				continue
			child_path = f"{parent_path.rstrip('/')}/{name}"
			children = op_def.get('children')
			if children and child_path in tdxn_paths:
				op_def['children'] = []
				skipped.append(child_path)
			elif children:
				skipped.extend(
					self._stripNestedTDXNChildren(children, child_path, tdxn_paths))
		return skipped

	def _stripNestedTOXChildren(self, op_defs: list, parent_path: str,
								tox_paths: set) -> list:
		"""Remove children from op_defs for COMPs with their own TOX entry.

		The child COMP shell is still created (its operator definition remains),
		but its children array is emptied -- the child's own .tox file is the
		source of truth for its internal network. RestoreTOXComps loads the
		.tox content on project open; for runtime imports the externaltox
		parameter is preserved and the user can manually reload.

		Backward-compat path: pre-fix .tdn files may have TOX children
		embedded. This strip prevents those stale snapshots from being
		written into the live network.

		Args:
			op_defs: List of operator definitions (mutated in place)
			parent_path: TD path of the COMP being imported into
			tox_paths: Set of all TOX-strategy paths from externalizations table

		Returns:
			List of child paths that were skipped (for logging)
		"""
		skipped = []
		for op_def in op_defs:
			name = op_def.get('name')
			if not name:
				continue
			child_path = f"{parent_path.rstrip('/')}/{name}"
			children = op_def.get('children')
			if children and child_path in tox_paths:
				op_def['children'] = []
				skipped.append(child_path)
			elif children:
				skipped.extend(
					self._stripNestedTOXChildren(children, child_path, tox_paths))
		return skipped

	def _hasTDXNTag(self, target):
		"""Check if a COMP has its own TDXN externalization tag."""
		if not target.isCOMP:
			return False
		accepted = self.tdxnTags()
		return any(t in target.tags for t in accepted)

	def tdxnTags(self) -> list:
		"""Every tag string that marks a TDXN boundary.

		The configured tag first, then the legacy 'tdn' it replaced. Read
		BOTH, always: an existing network carries the literal old string on
		its operators, so a reader that matches only the configured value
		silently stops seeing every COMP a user already tagged -- they would
		look untagged, drop out of the lifecycle, and stop exporting, with no
		error anywhere. Writers use the configured value alone.
		"""
		try:
			configured = str(self.ownerComp.par.Tdxntag.val).strip()
		except Exception:
			configured = ''
		# Both KNOWN names are always accepted, not just the configured one
		# plus legacy: a project may already carry 'tdxn' tags while the par
		# reads 'tdn' (or the reverse) after a partial migration, and an
		# operator whose tag is not in this set drops out of the lifecycle
		# silently.
		tags = [t for t in (configured, TDXNExt._TDXN_TAG,
							TDXNExt._LEGACY_TDXN_TAG) if t]
		return list(dict.fromkeys(tags))

	def tdxnExcludeTags(self) -> list:
		"""Exclude-tag equivalents of tdxnTags -- same both-names rule."""
		try:
			configured = str(self.ownerComp.par.Tdxnexcludetag.eval()).strip()
		except Exception:
			configured = ''
		tags = [t for t in (configured, TDXNExt._TDXN_EXCLUDE_TAG,
							TDXNExt._LEGACY_TDXN_EXCLUDE_TAG) if t]
		return list(dict.fromkeys(tags))

	def migrateTagsToTDXN(self, dry_run: bool = False,
						  scope: str = '') -> dict:
		"""Re-tag operators carrying the legacy TDXN tags onto the configured ones.

		Readers accept both forever (see tdxnTags), so this is cosmetic
		rather than load-bearing -- nothing breaks if a user never runs it,
		which is why it is opt-in and not run on load.

		Rewrites three shapes: the bare boundary tag, the bare exclude tag,
		and any 'tdn_exclude:<suffix>' qualifier (dat_content and friends),
		whose suffix is preserved. Idempotent -- derived from the tags each
		operator actually carries, so a re-run after an interruption
		converges. Never removes a tag without adding its replacement.

		Args:
			dry_run: Compute the plan, change nothing.
			scope: Optional op-path prefix to limit the sweep.

		Returns:
			{'retagged': [...], 'excluded': [...], 'qualifiers': [...],
			 'count': int, 'dry_run': bool}
		"""
		new_tag = str(self.ownerComp.par.Tdxntag.val).strip()
		new_excl = str(self.ownerComp.par.Tdxnexcludetag.eval()).strip()
		old_tag = TDXNExt._LEGACY_TDXN_TAG
		old_excl = TDXNExt._LEGACY_TDXN_EXCLUDE_TAG
		out = {'retagged': [], 'excluded': [], 'qualifiers': [],
			   'count': 0, 'dry_run': bool(dry_run)}
		if not new_tag:
			out['refused'] = 'the TDXN tag parameter is empty'
			return out
		# An EMPTY exclude par is a supported state (it disables the whole
		# exclude family). Without this guard the rewrite below would drop
		# every legacy exclude tag and add '' in its place, silently making
		# app-managed COMPs exportable, strippable and reconstructable.
		if old_excl and not new_excl:
			out['refused'] = ('the TDXN exclude-tag parameter is empty -- '
							  'set it before migrating exclude tags')
			return out

		root = op('/')
		embody = self.ownerComp.path + '/'
		seen = set()
		candidates = []
		for tag in (old_tag, old_excl):
			if not tag:
				continue
			for o in root.findChildren(tags=[tag]):
				if o.id not in seen:
					seen.add(o.id)
					candidates.append(o)
		# Qualifier tags ('tdn_exclude:dat_content') are not matched by a
		# findChildren tag search, so sweep those separately.
		if old_excl:
			marker = old_excl + ':'
			for o in root.findChildren():
				try:
					if any(t.startswith(marker) for t in o.tags):
						if o.id not in seen:
							seen.add(o.id)
							candidates.append(o)
				except Exception:
					continue

		for o in candidates:
			try:
				path = o.path
			except Exception:
				continue
			if path.startswith(embody) or path == self.ownerComp.path:
				continue
			if scope and not (path == scope or path.startswith(scope + '/')):
				continue
			try:
				tags = set(o.tags)
			except Exception:
				continue
			add, drop, kind = set(), set(), None
			if old_tag in tags and old_tag != new_tag:
				add.add(new_tag); drop.add(old_tag); kind = 'retagged'
			if old_excl and old_excl in tags and old_excl != new_excl:
				add.add(new_excl); drop.add(old_excl); kind = kind or 'excluded'
			if old_excl and new_excl:
				marker = old_excl + ':'
				for t in tags:
					if t.startswith(marker) and old_excl != new_excl:
						add.add(new_excl + ':' + t[len(marker):])
						drop.add(t)
						kind = kind or 'qualifiers'
			if not add:
				continue
			out[kind if kind in out else 'retagged'].append(path)
			out['count'] += 1
			if dry_run:
				continue
			try:
				# Add before removing: an interruption between the two
				# leaves the operator carrying BOTH, which every reader
				# accepts, rather than neither.
				for t in add:
					o.tags.add(t)
				for t in drop:
					o.tags.discard(t)
			except Exception as e:
				self._log(f'Tag migration failed for {path}: {e}', 'ERROR')
		if out['count'] and not dry_run:
			self._log(f'Re-tagged {out["count"]} operator(s) from the legacy '
					  f'TDXN tags to {new_tag!r}/{new_excl!r}', 'INFO')
		return out

	def _hasExcludeTag(self, target):
		"""Is this COMP tagged for exclusion from the TDXN system?

		Excluded = invisible to TDXN (never exported, stripped, or
		reconstructed); the owning app manages its lifecycle. Annotation
		COMPs are never eligible. Honored only for DIRECT CHILDREN of a
		TDXN boundary -- deeper tags serialize as normal content with a
		warning (the strip/clear passes only preserve direct children).
		"""
		if not target.isCOMP or target.type == 'annotate':
			return False
		accepted = self.tdxnExcludeTags()
		return any(t in target.tags for t in accepted)

	def _hasTOXTag(self, target):
		"""Check if a COMP has its own TOX externalization tag."""
		if not target.isCOMP:
			return False
		tox_tag = self.ownerComp.par.Toxtag.val
		return tox_tag in target.tags

	def _ownFiles(self) -> dict:
		"""{COMP path: ('tdn_ref' | 'tox_ref', rel path)} for every row of
		the externalizations table that names a COMP's own .tdxn or .tox.

		The one reading of "has its own file": _ownFileRef for the exporter
		and the content scans, EmbodyExt._extBoundaryTags for the dirty
		check.
		"""
		files = {}
		keys = {'tdn': 'tdn_ref', 'tox': 'tox_ref'}
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			cols = [table.col(n) for n in ('path', 'strategy', 'rel_file_path')]
			if not all(cols):
				return files  # empty, or a legacy table with no strategy
			for path, strategy, rel in list(zip(*cols))[1:]:
				key = keys.get(normalized_strategy(strategy.val))
				if key and rel.val:
					files[path.val] = (key, rel.val)
		except Exception as e:
			# every tagged COMP then reads as untracked and is written into
			# its parent: nothing is lost, and the next export puts it back
			self._log(
				f'Could not read the externalizations table: {e}', 'WARNING')
		return files

	@contextlib.contextmanager
	def _frozenOwnFiles(self, files: Optional[dict] = None) -> Iterator[None]:
		"""One table read for a whole export or scan (re-entrant);
		_ownFileRef otherwise reads the table for every tagged COMP.

		`files` is a reading taken earlier. An async export's batches run
		frames after its path walk and reuse that walk's reading: a row
		arriving in between wrote a COMP as a reference with its children
		still listed, one leaving wrote it with none collected.
		"""
		outer = self._own_files
		if files is not None:
			self._own_files = files
		elif outer is None:
			self._own_files = self._ownFiles()
		try:
			yield
		finally:
			self._own_files = outer

	def _ownFileRef(self, comp, embed_all: bool = False) -> tuple:
		"""(key, rel path) for a COMP whose contents its own tracked file
		holds: ('tdn_ref' | 'tox_ref', path), else (None, None).

		The tag alone is not a boundary. A copy carries its source's tag
		until Update gives it a row; written as a boundary with no file,
		its contents were in no file at all and it rebuilt empty (issue
		#209, 2026-12-03). With no row it is ordinary content, named once.
		"""
		if embed_all or not (self._hasTDXNTag(comp) or self._hasTOXTag(comp)):
			return None, None
		files = self._own_files
		if files is None:
			files = self._ownFiles()
		own = files.get(comp.path)
		if own:
			return own
		if comp.path not in self._untracked_warned:
			self._untracked_warned.add(comp.path)
			self._log(
				f'{comp.path} is tagged for its own file but has no row in '
				f'the externalizations table yet (a copy, or a tag Update '
				f'has not reached): its contents are written into the file '
				f'of its parent until it has one', 'WARNING')
		return None, None

	def _validateTDXNRefs(self, op_defs: list, parent_path: str) -> list:
		"""Cross-validate tdn_ref pointers against the externalizations table.

		Checks two independent sources of truth:
		1. Each tdn_ref in the file corresponds to a table entry
		2. Each referenced .tdn file exists on disk

		Returns list of warning messages (empty = all valid).
		"""
		warnings = []
		tdxn_paths = self._getTDXNExternalizedPaths()

		for op_def in op_defs:
			tdn_ref = op_def.get('tdn_ref')
			name = op_def.get('name', '?')
			child_path = f"{parent_path.rstrip('/')}/{name}"

			if tdn_ref:
				# Check 1: table entry exists for this child
				if child_path not in tdxn_paths:
					warnings.append(
						f'tdn_ref for {child_path} points to {tdn_ref} '
						f'but no matching entry in externalizations table')

				# Check 2: referenced file exists on disk
				try:
					abs_path = self.ownerComp.ext.Embody.buildAbsolutePath(
						tdn_ref)
					if not abs_path.is_file():
						warnings.append(
							f'tdn_ref for {child_path}: file not found: '
							f'{tdn_ref}')
				except Exception:
					warnings.append(
						f'tdn_ref for {child_path}: cannot resolve path: '
						f'{tdn_ref}')

			# Recurse into children
			children = op_def.get('children', [])
			if children:
				warnings.extend(
					self._validateTDXNRefs(children, child_path))

		return warnings

	def _validateTOXRefs(self, op_defs: list, parent_path: str) -> list:
		"""Cross-validate tox_ref pointers against the externalizations table.

		Parity with _validateTDXNRefs. Checks two independent sources:
		1. Each tox_ref in the file corresponds to a table entry with strategy=tox
		2. Each referenced .tox file exists on disk

		Returns list of warning messages (empty = all valid).
		"""
		warnings = []
		tox_paths = self._getTOXExternalizedPaths()

		for op_def in op_defs:
			tox_ref = op_def.get('tox_ref')
			name = op_def.get('name', '?')
			child_path = f"{parent_path.rstrip('/')}/{name}"

			if tox_ref:
				# Check 1: table entry exists for this child
				if child_path not in tox_paths:
					warnings.append(
						f'tox_ref for {child_path} points to {tox_ref} '
						f'but no matching entry in externalizations table')

				# Check 2: referenced file exists on disk
				try:
					abs_path = self.ownerComp.ext.Embody.buildAbsolutePath(
						tox_ref)
					if not abs_path.is_file():
						warnings.append(
							f'tox_ref for {child_path}: file not found: '
							f'{tox_ref}')
				except Exception:
					warnings.append(
						f'tox_ref for {child_path}: cannot resolve path: '
						f'{tox_ref}')

			# Recurse into children
			children = op_def.get('children', [])
			if children:
				warnings.extend(
					self._validateTOXRefs(children, child_path))

		return warnings

	def _serializeValue(self, val):
		"""Convert a parameter value to a JSON-safe type.

		Strings starting with '=' or '~' are escaped with a double prefix
		to avoid collision with the expression/bind shorthand.
		"""
		if val is None:
			return ''
		if isinstance(val, bool):
			return val
		if isinstance(val, int):
			return val
		if isinstance(val, float):
			if math.isnan(val) or math.isinf(val):
				raise ValueError('non-finite parameter value')
			# Round to avoid floating point noise
			rounded = round(val, 10)
			# Convert to int if it's a whole number
			if rounded == int(rounded) and abs(rounded) < 2**53:
				return int(rounded)
			return rounded
		if isinstance(val, str):
			# Escape strings that start with = or ~ to avoid shorthand collision
			if val.startswith('=') or val.startswith('~'):
				return val[0] + val
			return val
		if isinstance(val, (list, tuple)):
			return [self._serializeValue(v) for v in val]
		return str(val)

	def _valuesDiffer(self, current, default):
		"""Compare parameter values, handling float precision and None."""
		# OP-reference params: None (no op connected) == '' (empty default)
		if current is None and default == '':
			return False
		if current == '' and default is None:
			return False
		if isinstance(current, float) and isinstance(default, (float, int)):
			# in the file's own precision (_serializeValue): a 1e-9 tolerance
			# called 0.01 equal to a Bloom TOP's float32 default, so it was
			# left out and came back as the default (issue #209)
			return round(current, 10) != round(float(default), 10)
		return current != default

	def _colorsDiffer(self, c1, c2):
		"""Whether two colours differ in the four places a file holds: a
		0.01 tolerance called a Button COMP at 0.56 the type's 0.55, left
		it out, and it came back 0.55 (issue #209)."""
		if len(c1) != len(c2):
			return True
		return any(round(a, 4) != round(b, 4) for a, b in zip(c1, c2))

	def _getGroupBaseName(self, first_par, group):
		"""Determine the base name of a parameter group."""
		if len(group) == 1:
			return first_par.name

		style = first_par.style
		suffixes = STYLE_SUFFIXES.get(style)

		# Strip the first component's suffix (e.g., 'x' from 'Posx').
		# Partial-arity groups count too: TD reports style 'RGBA' for an
		# RGB group and 'XYZW' for XY/XYZ, so requiring full arity here
		# made partial groups export the COMPONENT name ('Anchorx',
		# 'Tintr') instead of the base -- the spec requires the base.
		if suffixes and 2 <= len(group) <= len(suffixes):
			suffix = suffixes[0]
			name = first_par.name
			if name.endswith(suffix):
				return name[:-len(suffix)]

		# Float/Int with size > 1: suffix is '1', '2', etc.
		name = first_par.name
		if name.endswith('1'):
			return name[:-1]

		return first_par.name

	# =========================================================================
	# POST-PROCESSING OPTIMIZATIONS
	# =========================================================================

	@staticmethod
	def _compact_json_dumps(data):  # name kept; body now YAML v2.0
		"""Serialize a TDXN dict to a readable, deterministic YAML v2.0 string.

		The name is retained so all callers (TDXNExt 555/804, execute.py 187)
		stay valid. _tdxn_list_representer inlines short numeric vectors and
		literal block scalars render multi-line scripts readably -- replacing
		the old json.dumps(indent='\\t') + regex array-inlining serializer.
		"""
		return tdxn_dump(data)

	@staticmethod
	def _compute_type_defaults(operators):
		"""Find per-type properties shared by ALL operators of that type.

		A property enters type_defaults ONLY if present on every single
		operator of that type with the same value. This eliminates the need
		for a 'reset to default' marker.

		Supported properties: parameters, flags, size, color, tags.

		Returns dict: {op_type: {'parameters': {...}, 'flags': [...], ...}}
		"""
		from collections import Counter, defaultdict

		type_counts = Counter()
		# {op_type: {(par_name, val_json): count}}
		type_par_counts = defaultdict(lambda: Counter())
		# {op_type: {json_key: count}} for atomic properties
		type_flags_counts = defaultdict(lambda: Counter())
		type_size_counts = defaultdict(lambda: Counter())
		type_color_counts = defaultdict(lambda: Counter())
		type_tags_counts = defaultdict(lambda: Counter())

		def walk(ops):
			for op_data in ops:
				op_type = op_data.get('type', '')
				type_counts[op_type] += 1
				for pname, pval in op_data.get('parameters', {}).items():
					key = (pname, json.dumps(pval, sort_keys=True))
					type_par_counts[op_type][key] += 1
				if 'flags' in op_data:
					type_flags_counts[op_type][json.dumps(sorted(op_data['flags']))] += 1
				if 'size' in op_data:
					type_size_counts[op_type][json.dumps(op_data['size'])] += 1
				if 'color' in op_data:
					type_color_counts[op_type][json.dumps(op_data['color'])] += 1
				if 'tags' in op_data:
					type_tags_counts[op_type][json.dumps(sorted(op_data['tags']))] += 1
				if 'children' in op_data:
					walk(op_data['children'])

		walk(operators)

		result = {}
		for op_type, count in sorted(type_counts.items()):
			if count < 2:
				continue

			type_default = {}

			# Parameters (dict-level merge on import)
			unanimous = {}
			for (pname, pval_json), pcount in sorted(type_par_counts[op_type].items()):
				if pcount == count:
					unanimous[pname] = json.loads(pval_json)
			if unanimous:
				type_default['parameters'] = unanimous

			# Atomic properties (whole-value replacement on import)
			for prop, counter in [
				('flags', type_flags_counts),
				('size', type_size_counts),
				('color', type_color_counts),
				('tags', type_tags_counts),
			]:
				prop_counter = counter[op_type]
				if len(prop_counter) == 1:
					val_json, val_count = next(iter(prop_counter.items()))
					if val_count == count:
						type_default[prop] = json.loads(val_json)

			if type_default:
				result[op_type] = type_default

		return result

	@staticmethod
	def _strip_type_defaults(operators, type_defaults):
		"""Remove properties from operators that match their type_defaults.

		Strips parameters (per-key), flags, size, color, and tags (whole-value).
		Modifies operators in-place.
		"""
		def walk(ops):
			for op_data in ops:
				op_type = op_data.get('type', '')
				td = type_defaults.get(op_type, {})

				# Parameters (per-key stripping)
				td_params = td.get('parameters', {})
				if td_params and 'parameters' in op_data:
					for pname in list(op_data['parameters'].keys()):
						if pname in td_params:
							pval = op_data['parameters'][pname]
							if json.dumps(pval, sort_keys=True) == json.dumps(td_params[pname], sort_keys=True):
								del op_data['parameters'][pname]
					if not op_data['parameters']:
						del op_data['parameters']

				# Atomic properties (whole-value stripping)
				if 'flags' in td and 'flags' in op_data:
					if sorted(op_data['flags']) == sorted(td['flags']):
						del op_data['flags']
				if 'size' in td and 'size' in op_data:
					if op_data['size'] == td['size']:
						del op_data['size']
				if 'color' in td and 'color' in op_data:
					if op_data['color'] == td['color']:
						del op_data['color']
				if 'tags' in td and 'tags' in op_data:
					if sorted(op_data['tags']) == sorted(td['tags']):
						del op_data['tags']

				if 'children' in op_data:
					walk(op_data['children'])

		walk(operators)

	@staticmethod
	def _merge_type_defaults(op_defs, type_defaults):
		"""Merge type_defaults into operator defs for import.

		Parameters use dict-level merge (operator keys override individual
		defaults). Flags, size, color, and tags use whole-value replacement
		(operator either has its own or inherits entirely from type_defaults).

		Modifies in-place.
		"""
		if not type_defaults:
			return

		def walk(ops):
			for op_def in ops:
				op_type = op_def.get('type', '')
				td = type_defaults.get(op_type, {})
				if not td:
					walk(op_def.get('children') or [])
					continue

				# Parameters (dict-level merge)
				td_params = td.get('parameters', {})
				if td_params:
					if 'parameters' not in op_def:
						op_def['parameters'] = {}
					merged = dict(td_params)
					merged.update(op_def['parameters'])
					op_def['parameters'] = merged

				# Atomic properties (whole-value, op-specific wins)
				for prop in ('flags', 'size', 'color', 'tags'):
					if prop in td and prop not in op_def:
						op_def[prop] = list(td[prop])

				walk(op_def.get('children') or [])

		walk(op_defs)

	@staticmethod
	def _extract_par_templates(operators):
		"""Extract repeated custom parameter page definitions into templates.

		Groups by page: if the same page definition (all par defs sans values)
		appears on 2+ operators, it becomes a named template.

		Returns (par_templates_dict, operators) -- operators modified in-place.
		"""
		from collections import defaultdict

		def def_key(par_def):
			"""Hashable key from a par definition, excluding value/values."""
			return json.dumps(
				{k: v for k, v in par_def.items() if k not in ('value', 'values')},
				sort_keys=True)

		def page_key(page_defs):
			"""Hashable key for a page's full definition set."""
			return json.dumps([def_key(p) for p in page_defs], sort_keys=True)

		# Pass 1: count occurrences of each page definition
		page_counts = defaultdict(int)

		def count_walk(ops):
			for op_data in ops:
				cp = op_data.get('custom_pars', {})
				if isinstance(cp, dict):
					for page_name, page_defs in cp.items():
						# an empty page has nothing to share
						if isinstance(page_defs, list) and page_defs:
							pk = page_key(page_defs)
							page_counts[pk] += 1
				if 'children' in op_data:
					count_walk(op_data['children'])

		count_walk(operators)

		# Build templates for pages appearing 2+ times
		templates = {}
		key_to_name = {}
		name_seen = defaultdict(int)

		# Sort by key for deterministic naming
		for pk in sorted(page_counts.keys()):
			count = page_counts[pk]
			if count < 2:
				continue
			defs_json_list = json.loads(pk)
			# Reconstruct the actual definitions
			defs = [json.loads(d) for d in defs_json_list]

			# Derive name from first par's page (which we don't have here,
			# so use the template content to build a name)
			# Since we don't store page in the def, we'll name by content hash
			# Actually, let's find the page name from operators
			template_name = None
			# We'll set name during replacement pass when we see the page key
			key_to_name[pk] = defs  # Store defs temporarily

		if not key_to_name:
			return {}, operators

		# Pass 2: replace inline definitions with template references
		# Also collect page names for template naming
		pk_to_page_name = {}

		def replace_walk(ops):
			for op_data in ops:
				cp = op_data.get('custom_pars', {})
				if isinstance(cp, dict):
					for page_name in list(cp.keys()):
						page_defs = cp[page_name]
						if not isinstance(page_defs, list):
							continue
						pk = page_key(page_defs)
						if pk not in key_to_name:
							continue

						# Record page name for this template
						if pk not in pk_to_page_name:
							pk_to_page_name[pk] = page_name

						# Build template reference with value overrides
						ref = {'$t': pk}  # Placeholder, will replace with real name
						for par_def in page_defs:
							pname = par_def.get('name', '')
							if 'value' in par_def:
								ref[pname] = par_def['value']
							elif 'values' in par_def:
								ref[pname] = par_def['values']
						cp[page_name] = ref
				if 'children' in op_data:
					replace_walk(op_data['children'])

		replace_walk(operators)

		# Assign template names from collected page names
		final_templates = {}
		pk_to_final_name = {}
		for pk, defs in key_to_name.items():
			page_name = pk_to_page_name.get(pk, 'custom')
			base_name = page_name.lower().replace(' ', '_')
			name_seen[base_name] += 1
			if name_seen[base_name] > 1:
				template_name = f'{base_name}_{name_seen[base_name]}'
			else:
				template_name = base_name
			final_templates[template_name] = defs
			pk_to_final_name[pk] = template_name

		# Replace placeholder pk in $t references with real names
		def finalize_walk(ops):
			for op_data in ops:
				cp = op_data.get('custom_pars', {})
				if isinstance(cp, dict):
					for page_name, page_val in cp.items():
						if isinstance(page_val, dict) and '$t' in page_val:
							pk = page_val['$t']
							if pk in pk_to_final_name:
								page_val['$t'] = pk_to_final_name[pk]
				if 'children' in op_data:
					finalize_walk(op_data['children'])

		finalize_walk(operators)

		return final_templates, operators

	@staticmethod
	def _resolve_par_templates(op_defs, par_templates, log=None):
		"""Resolve $t template references in custom_pars back to full definitions.

		Modifies op_defs in-place. `log(message, level)` voices an unknown
		or empty template reference; the spec promises a warning and the
		page used to vanish silently (TDXN review 2026-08-30).
		"""
		if not par_templates:
			par_templates = {}

		def walk(ops):
			for op_def in ops:
				cp = op_def.get('custom_pars', {})
				if isinstance(cp, dict):
					for page_name, page_val in list(cp.items()):
						if isinstance(page_val, dict) and '$t' in page_val:
							template_name = page_val['$t']
							template_defs = par_templates.get(template_name, [])
							if not template_defs:
								if log:
									log(f'Unknown custom-parameter template '
										f'"{template_name}" referenced by page '
										f'"{page_name}" on {op_def.get("name")} '
										f'-- page skipped', 'WARNING')
								continue
							# Reconstruct full definitions with value overrides
							resolved = []
							for par_def in template_defs:
								merged = dict(par_def)
								pname = par_def.get('name', '')
								if pname in page_val:
									override = page_val[pname]
									if isinstance(override, list):
										merged['values'] = override
									else:
										merged['value'] = override
								resolved.append(merged)
							cp[page_name] = resolved
				walk(op_def.get('children') or [])

		walk(op_defs)

	def _getEmbodyVersion(self):
		"""Get the Embody version string from the ownerComp's Version parameter."""
		try:
			return str(self.ownerComp.par.Version.eval())
		except Exception:
			return 'unknown'

	def _getBuildNumber(self, root_op):
		"""Get build number from externalizations table, falling back to COMP par."""
		# TSV is source of truth
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			if table:
				headers = [table[0, c].val for c in range(table.numCols)]
				has_strategy = 'strategy' in headers
				for i in range(1, table.numRows):
					if table[i, 'path'].val != root_op.path:
						continue
					is_tdxn = False
					if has_strategy:
						is_tdxn = normalized_strategy(table[i, 'strategy'].val) == 'tdn'
					else:
						is_tdxn = table[i, 'type'].val == 'tdn'
					if is_tdxn:
						try:
							return int(table[i, 'build'].val)
						except (ValueError, TypeError):
							pass
		except Exception:
			pass
		# no tdn row: the stamp, or for a tagged COMP at its first export
		# whatever EmbodyExt.buildOf still knows (a TOX row mid-switch)
		try:
			embody = self.ownerComp.ext.Embody
			if (self._hasTDXNTag(root_op)
					or embody.stampPar(root_op, 'Build') is not None):
				return embody.buildOf(root_op)
		except Exception as e:
			self._log(f'No build number for {root_op.path}: {e}', 'WARNING')
		return None

	@staticmethod
	def _stripBuildSuffix(name: str) -> str:
		"""Strip trailing build number (.NNN) from a project name for stable filenames.

		Only removes a trailing dot-digits suffix -- the auto-incrementing build
		number that TD appends on save. Preserves deliberate user versioning.

		Examples: 'Embody-5.302' -> 'Embody-5', 'Embody-5' -> 'Embody-5',
		'demo' -> 'demo', 'Embody5' -> 'Embody5', 'Embody_5' -> 'Embody_5'.
		"""
		return re.sub(r'\.\d+$', '', name)

	def _resolveOutputPath(self, output_file, root_op):
		"""Resolve the output file path, matching the operator's TD path structure."""
		from pathlib import Path

		if output_file == 'auto':
			project_dir = Path(project.folder)
			# An 'auto' export is user-reachable (ctrl+shift+e, the toolbar,
			# MCP export_network) and _trackTDXNExport repoints the table row
			# at whatever we write. Minting unconditionally would therefore
			# write a sibling .tdxn for an already-tracked legacy COMP and
			# strand its .tdn untracked -- a silent migration. Ask what the
			# operator already uses; only an UNtracked one mints .tdxn.
			suffix = self.ownerComp.ext.Embody._trackedTDXNSuffix(root_op.path)

			if root_op.path == '/':
				# Root export: strip build number for stable git-diffable name
				raw_name = project.name.removesuffix('.toe')
				safe_name = TDXNExt._stripBuildSuffix(raw_name)
				try:
					ext_folder = self.ownerComp.ext.Embody.externalizationsFolder
					if ext_folder:
						out_dir = project_dir / ext_folder
						out_dir.mkdir(parents=True, exist_ok=True)
						return str(out_dir / f'{safe_name}{suffix}')
				except Exception as e:
					self._log(f'Could not resolve externalizations folder: {e}', 'WARNING')
				return str(project_dir / f'{safe_name}{suffix}')
			else:
				# Non-root: the SAME path the tracker mints, folder included.
				# Building it here from the TD path alone skipped the
				# externalizations folder, so an 'auto' export on a project
				# with a Folder par wrote beside the tracked file and
				# repointed the row (TDXN review 2026-08-30).
				rel_path = self.ownerComp.ext.Embody._buildTDXNRelPath(
					root_op, suffix=suffix)
				out_path = project_dir / rel_path
				out_path.parent.mkdir(parents=True, exist_ok=True)
				return str(out_path)

		# A relative output_file is relative to the PROJECT, never to the
		# process cwd (moonshine fidelity audit #4).
		# Rooted paths ('/tmp/x.tdn', a drive) are returned as-is; only a
		# bare relative path (no root, no drive) is anchored.
		out = Path(str(output_file))
		if not out.is_absolute() and not out.anchor:
			return str(Path(project.folder) / out)
		return str(output_file)

	def _trackedTDXNFileFor(self, root_path):
		"""Absolute path of the tsv row's file for a TDXN COMP, or None."""
		try:
			emb = self.ownerComp.ext.Embody
			rel = emb._getStrategyFilePath(root_path, 'tdn')
			return str(emb.buildAbsolutePath(rel)) if rel else None
		except Exception:
			return None

	@staticmethod
	def _samePath(a, b) -> bool:
		try:
			return (os.path.normcase(os.path.normpath(str(a)))
					== os.path.normcase(os.path.normpath(str(b))))
		except Exception:
			return False

	def _trackTDXNExport(self, root_path, file_path, build_num=None, touch_build=None,
	                    skipped=False, adhoc=False):
		"""Add/update a TDXN row in the externalizations table.

		NEW rows only for TDXN-tagged COMPs (plus root '/') -- ad-hoc file
		exports must not subscribe untagged COMPs to the strip/reconstruct
		lifecycle. Existing rows always update. Also stamps _tdn_rel_path
		on the COMP as a recovery breadcrumb (RecoverOrphanShells).

		skipped: the write was a no-op (identical network). The timestamp
		column records when the FILE changed, so it is left alone -- this
		was the third restamp path after saveTDXN and checkpoint, and the one
		that kept externalizations.tsv dirty after every Refresh (field
		2026-08-29). The row is written by INDEX here, which is why a
		path-keyed spy on _updateRowCells never saw it.

		adhoc: the export went somewhere other than the row's file (a
		snapshot). The row keeps pointing at the canonical file and the
		recovery breadcrumb is not touched -- repointing it was the other
		half of the canonical-file deletion (TDXN review 2026-08-30).
		"""
		if adhoc:
			self._log(f'Ad-hoc export of {root_path} to {file_path}: '
					  f'tracking row left at its canonical file', 'INFO')
			return
		try:
			table = self.ownerComp.ext.Embody.Externalizations
			if not table:
				return

			from pathlib import Path
			rel_path = self.ownerComp.ext.Embody.normalizePath(
				str(Path(file_path).relative_to(project.folder)))
			timestamp = datetime.now(timezone.utc).strftime(
				'%Y-%m-%d %H:%M:%S UTC')

			build_str = str(build_num) if build_num is not None else ''
			tb_str = str(touch_build) if touch_build is not None else ''

			target = op(root_path)

			def _stamp_recovery_pointer():
				# Skip '/' -- root cannot go missing, and its storage is
				# the project's own.
				if target is None or root_path == '/':
					return
				try:
					target.store('_tdn_rel_path', rel_path)
				except Exception:
					pass

			# Check for strategy column (new schema)
			headers = [table[0, c].val for c in range(table.numCols)]
			has_strategy = 'strategy' in headers

			# Update existing row if found -- check strategy='tdn' or type='tdn'
			for i in range(1, table.numRows):
				row_path = table[i, 'path'].val
				if row_path != root_path:
					continue
				is_tdxn_row = False
				if has_strategy and normalized_strategy(
						table[i, 'strategy'].val) == 'tdn':
					is_tdxn_row = True
				elif table[i, 'type'].val == 'tdn':
					is_tdxn_row = True
				if is_tdxn_row:
					# ONE row write, not five cell writes: the table is
					# syncfile-backed, so each changed cell rewrites the whole
					# .tsv (~15ms measured). See EmbodyExt._updateRowCells.
					cells = {
						'rel_file_path': rel_path,
						'dirty': '',
						'build': build_str,
						'touch_build': tb_str,
					}
					if not skipped:
						cells['timestamp'] = timestamp
					self.ownerComp.ext.Embody._updateRowCells(i, cells)
					_stamp_recovery_pointer()
					return

			# New rows require deliberate enrollment: the TDXN tag (or the
			# whole-project root). An ad-hoc export of an untagged COMP
			# writes its file but does NOT join the lifecycle.
			if root_path != '/':
				# BOTH accepted spellings: a COMP still carrying the legacy
				# 'tdn' tag is enrolled, not silently demoted to an ad-hoc
				# export the moment the default moved to 'tdxn'.
				accepted = [t for t in self.tdxnTags() if t]
				if not (target is not None and accepted
						and any(t in target.tags for t in accepted)):
					self._log(
						f'Ad-hoc TDXN export of untagged {root_path} not '
						f'tracked -- file written but not enrolled in the '
						f'save/reconstruct lifecycle (tag it to enroll)',
						'INFO')
					return

			# Add new row (schema-aware)
			if has_strategy:
				comp_type = target.type if target else 'base'
				table.appendRow([root_path, comp_type, TDXN_STRATEGY_CELL, rel_path,
								 timestamp, '', build_str, tb_str])
			else:
				table.appendRow([root_path, TDXN_STRATEGY_CELL, rel_path, timestamp,
								 '', build_str, tb_str])
			_stamp_recovery_pointer()
		except Exception as e:
			self._log(f'Failed to track TDXN export: {e}', 'WARNING')

	def _warnLargeTDXN(self, filepath: str, root_path: str) -> None:
		"""Show a one-time warning when a TDXN file exceeds the size threshold.

		Uses the Tdxncascadewarn parameter (ask/quiet) to control whether
		the dialog is shown. 'Don't show again' sets the parameter to
		'quiet' permanently.
		"""
		LARGE_TDXN_THRESHOLD = 5_000_000  # 5 MB

		# Already using cascade -- no point warning
		if self.ownerComp.par.Tdxncascade.eval():
			return

		warn_pref = getattr(self.ownerComp.par, 'Tdxncascadewarn', None)
		if warn_pref is None or warn_pref.eval() != 'ask':
			return

		try:
			file_size = Path(filepath).stat().st_size
		except Exception:
			return

		if file_size < LARGE_TDXN_THRESHOLD:
			return

		size_mb = file_size / (1024 * 1024)
		msg = (
			f'The TDXN file for {root_path} is {size_mb:.1f} MB.\n\n'
			f'Large TDXN files are difficult to diff in git. '
			f'Enable "Cascade to Children" on the TDXN page '
			f'to split each child COMP into its own .tdn file.')
		choice = self.ownerComp.ext.Embody._messageBox(
			'Large TDXN File',
			msg,
			buttons=['OK', "Don't show again"])

		if choice == 1:  # Don't show again
			self.ownerComp.par.Tdxncascadewarn = 'quiet'
			self._log('Large TDXN warning silenced', 'INFO')

	# --- Locked non-DAT content (issue #108) ---------------------------------
	# TDXN keeps the lock flag, not the frozen data. Each finding gets a
	# source state from a wire walk (_classifyLocked); ONE WARNING per root
	# carries it for MCP callers, and the dialog adds Switch to TOX.

	def _warnLockedNonDATs(self, root_op: 'COMP', context: str = 'export',
						   interactive: bool = True,
						   only: Optional[set] = None,
						   trace: bool = True) -> None:
		"""Scan a network for locked non-DAT operators and warn.

		Locked TOPs, CHOPs, SOPs and POPs keep their lock flag in TDXN but
		their frozen content (pixels, channels, geometry, points) is NOT
		stored. Each finding is labeled with its source (_classifyLocked).

		Export: ONE WARNING per root, always; then the dialog when
		interactive and Tdxnlockedwarn is 'ask'. While a batch sweep is
		active (beginLockedWarnBatch) findings are collected for ONE
		combined dialog at flushLockedWarnBatch -- a full-project
		externalization must never pop one modal per COMP.
		Import: log only.

		Args:
			root_op: The COMP to scan (recursively)
			context: 'export' shows a dialog + log; 'import' logs only
			interactive: False logs the export text without a dialog (MCP)
			only: Restrict findings to these op paths (an import's own ops)
			trace: False skips source tracing (nested shells still empty)
		"""
		with self._frozenOwnFiles():
			locked = self._findLockedNonDATs(root_op, only=only)
		if not locked:
			return
		n = len(locked)
		root = root_op.path
		if context != 'export' and not trace:
			self._log(
				f'Restored lock flag on {n} non-DAT operator(s) in {root} '
				f'-- the .tdxn holds no frozen data, so they are locked but '
				f'empty (sources not traced while nested TDXN COMPs are '
				f'still restoring)', 'WARNING')
			return
		try:
			states = self._classifyLocked(locked, root_op)
		except Exception:
			states = {}  # a classifier bug must never suppress the warning
		ordered = sorted(locked, key=lambda o: _LOCKED_STATE_ORDER.get(
			states.get(o.id, 'unknown'), 1))
		counts = {s: 0 for s in _LOCKED_STATE_ORDER}
		for o in locked:
			counts[states.get(o.id, 'unknown')] += 1
		summary = self._lockedSummary(ordered, states=states)
		tally = TDXNExt._lockedCountsText(counts)
		if context != 'export':
			self._log(
				f'Restored lock flag on {n} non-DAT operator(s) in {root}: '
				f'{summary} -- the .tdxn holds no frozen data, so they are '
				f'locked but empty; {tally}.', 'WARNING')
			return
		try:
			targets, uncovered = self._lockedSwitchTargets(locked, root_op)
		except Exception:
			targets, uncovered = [], n
		root_label = (root if uncovered and self._lockedRootSwitchable(root_op)
					  else None)
		mode = self._lockedLossMode()
		self._log(
			f'Locked non-DAT operators in {root}: {summary} -- '
			f'{_LOCKED_LOSS_SHORT[mode]}; {tally}.'
			f'{TDXNExt._lockedKeepHint(targets, uncovered, root_label)}',
			'WARNING')
		if not interactive or not self._lockedWarnEnabled():
			return
		if self._locked_warn_batch is not None:
			# Batch sweep active -- collect for one combined dialog.
			self._locked_warn_batch.append(
				(root, n, counts, tuple(targets), uncovered))
			return
		rows = [f'  - {o.path} ({o.family}): '
				f'{_LOCKED_SOURCE_LABELS[states.get(o.id, "unknown")]}'
				for o in ordered]
		tail = TDXNExt._lockedAdvice(targets, uncovered, counts['recooks'],
									 mode, single=True,
									 root_label=root_label)
		self._showLockedWarnDialog(
			self._fitLockedDialog(
				f'{n} locked non-DAT operator(s) in {root} '
				f'({TDXNExt._lockedCountsText(counts, short=True)}):',
				rows, tail,
				'operator(s)', _LOCKED_DIALOG_ROWS),
			switch_targets=tuple(targets))

	def _lockedSummary(self, locked: list, limit: int = 10,
					   states: Optional[dict] = None) -> str:
		"""Comma summary of locked ops, truncated to `limit` entries;
		with `states`, each entry names its source state."""
		if states is None:
			names = [f'{c.path} ({c.family})' for c in locked[:limit]]
		else:
			names = [f'{c.path} ({c.family}, source: '
					 f'{states.get(c.id, "unknown")})'
					 for c in locked[:limit]]
		summary = ', '.join(names)
		if len(locked) > limit:
			summary += f', ... and {len(locked) - limit} more'
		return summary

	@staticmethod
	def _lockedCountsText(counts: dict, short: bool = False) -> str:
		"""'1 no source, 2 not traced, 3 re-cook if unlocked' (nonzero)."""
		labels = (('none', 'no source'), ('unknown', 'not traced'),
				  ('recooks', 're-cook' if short else 're-cook if unlocked'))
		return ', '.join(f'{counts[k]} {label}' for k, label in labels
						 if counts.get(k))

	def _lockedLossMode(self) -> str:
		"""When frozen data dies, for this Embody's TDXN settings (see
		_lockedLossModeFor)."""
		try:
			create = getattr(self.ownerComp.par, 'Tdxncreateonstart', None)
			return TDXNExt._lockedLossModeFor(
				self.ownerComp.ext.Embody._tdxnMode(),
				bool(self.ownerComp.par.Tdxnstriponsave.eval()),
				bool(create.eval()) if create is not None else True)
		except Exception:
			return 'export'

	@staticmethod
	def _lockedLossModeFor(mode: str, strip_on_save: bool,
						   create_on_start: bool) -> str:
		"""'roundtrip' (Full + strip: each save rebuilds the COMP), 'reopen'
		(Full + create on start: the next open rebuilds it), else 'export'
		(the .toe keeps the data). Mirrors EmbodyExt._storageLossConsequence
		(issue #108 review). Pure."""
		if mode == 'full' and strip_on_save:
			return 'roundtrip'
		if mode == 'full' and create_on_start:
			return 'reopen'
		return 'export'

	def _lockedRootSwitchable(self, root_op: 'COMP') -> bool:
		"""True when the export root itself could be switched to TOX."""
		try:
			return self._lockedSwitchRefusal(root_op, allow_tdxn=True) is None
		except Exception:
			return False

	@staticmethod
	def _lockedKeepHint(targets: list, uncovered: int,
						root_label: Optional[str] = None) -> str:
		"""Remedy clause of the export WARNING: the exact tox calls.
		root_label names a root that could itself be switched. Lists EVERY
		target: the dialog trims its list and points here."""
		hint = ''
		if len(targets) > _LOCKED_TARGETS_SHOWN:
			hint += (f" Keep them: externalize_op('<COMP>', tag_type='tox') "
					 f"for each of these {len(targets)} COMPs: "
					 f"{', '.join(targets)}.")
		elif targets:
			hint += ' Keep them: ' + ', '.join(
				f"externalize_op('{t}', tag_type='tox')" for t in targets) + '.'
		if uncovered:
			hint += (f' {uncovered} operator(s) have no child COMP that can '
					 f"be switched: move them into one and tag it 'tox'")
			hint += (f', or switch {root_label} itself to TOX.'
					 if root_label else '.')
		return hint

	@staticmethod
	def _lockedAdvice(targets: list, uncovered: int, recooks: int,
					  mode: str, single: bool = False,
					  root_label: Optional[str] = None) -> str:
		"""Dialog tail: limitation, the .tox remedy, unlocking on its own.

		Unlocking never restores a frozen snapshot, so it is never listed
		as a way to keep data (issue #108).
		"""
		what = 'this COMP' if single else 'each COMP'
		paras = ['TDXN stores the lock flag but not the frozen pixel, '
				 'channel, geometry or point data. '
				 + _LOCKED_LOSS_TEXT[mode].format(what=what)]
		if targets:
			one = targets[0] if len(targets) == 1 else '<child>'
			keep = ["To keep the frozen data, store it in a .tox: Switch to "
					f"TOX (button) or externalize_op('{one}', "
					"tag_type='tox'); the TDXN parent then references it "
					"(tox_ref)."]
			# The button switches ALL targets, so say how many.
			shown = targets[:_LOCKED_TARGETS_SHOWN]
			line = (f'Switch to TOX tags {len(targets)} COMP(s): '
					+ ', '.join(shown))
			if len(targets) > len(shown):
				line += (f', ... and {len(targets) - len(shown)} more (the '
						 f'Embody log lists them all)')
			keep.append(line)
		else:
			keep = ['To keep the frozen data, store it in a .tox.']
		if uncovered:
			line = (f'{uncovered} operator(s) have no child COMP that can be '
					f"switched: move them into one and tag it 'tox'")
			if root_label:
				line += f', or switch {root_label} itself to TOX'
			keep.append(line + '.')
		paras.append('\n'.join(keep))
		if recooks:
			paras.append('If a fresh cook is acceptable, unlock the '
						 'operators marked re-cooks.')
		return '\n\n'.join(paras)

	def _fitLockedDialog(self, head: str, rows: list, tail: str,
						 noun: str, max_rows: int) -> str:
		"""Drop rows until the wrapped dialog fits _LOCKED_DIALOG_MAX_LINES."""
		shown = min(len(rows), max_rows)
		while True:
			body = list(rows[:shown])
			if shown < len(rows):
				body.append(f'  ... and {len(rows) - shown} more {noun} '
							f'(see the Embody log)')
			msg = f'{head}\n\n' + '\n'.join(body) + f'\n\n{tail}'
			try:
				wrapped = self.ownerComp.ext.Embody._wrapDialogText(msg)
			except Exception:
				wrapped = msg
			if (wrapped.count('\n') + 1 <= _LOCKED_DIALOG_MAX_LINES
					or shown <= 1):
				return msg
			shown -= 1

	def _lockedWarnEnabled(self) -> bool:
		"""True when the locked-content dialog should be shown.

		Defensive getattr (unlike other known pars): a .toe saved before
		the Tdxnlockedwarn parameter existed treats the missing par as
		'ask' -- warn by default, with _locked_warn_quiet as the
		session-scoped opt-out until the par exists. False while
		suppressLockedDialogs is active.
		"""
		if self._locked_warn_quiet or self._locked_dialog_suppress > 0:
			return False
		pref = getattr(self.ownerComp.par, 'Tdxnlockedwarn', None)
		return pref is None or pref.eval() == 'ask'

	@contextlib.contextmanager
	def suppressLockedDialogs(self) -> Iterator[None]:
		"""Log-only locked-content warnings inside this block (issue #108):
		MCP exports and the Switch to TOX re-export never raise the modal.
		Tier 2: envoy_ops and EmbodyExt (its Envoy paths and the Perform
		Mode bail of a deferred Update) enter it."""
		self._locked_dialog_suppress += 1
		try:
			yield
		finally:
			self._locked_dialog_suppress = max(
				0, self._locked_dialog_suppress - 1)

	def beginLockedWarnBatch(self):
		"""Collect locked-content warnings instead of showing per-export
		modals, until flushLockedWarnBatch shows one combined dialog.
		Idempotent: re-entering keeps the findings already collected."""
		if self._locked_warn_batch is None:
			self._locked_warn_batch = []

	def flushLockedWarnBatch(self) -> None:
		"""End a warning batch and show ONE combined dialog for every
		finding collected since beginLockedWarnBatch. No-op when the
		batch is empty or inactive, log-only while dialogs are suppressed.
		Always deactivates the batch, so a caller can flush from a
		finally block without leaking state."""
		batch = getattr(self, '_locked_warn_batch', None)
		self._locked_warn_batch = None
		if not batch:
			return
		if self._locked_dialog_suppress > 0:
			self._log(
				f'Locked-content dialog skipped for {len(batch)} COMP(s) '
				f'(locked-content dialogs suppressed) -- the WARNING '
				f'lines above list them', 'INFO')
			return
		rows = [f'  {entry[0]}: {entry[1]} '
				f'({TDXNExt._lockedCountsText(entry[2], short=True)})'
				for entry in batch]
		total = sum(entry[1] for entry in batch)
		targets = TDXNExt._collapseNestedPaths(
			[t for entry in batch for t in entry[3]])
		tail = TDXNExt._lockedAdvice(
			targets, sum(entry[4] for entry in batch),
			sum(entry[2].get('recooks', 0) for entry in batch),
			self._lockedLossMode())
		self._showLockedWarnDialog(
			self._fitLockedDialog(
				f'{total} locked non-DAT operator(s) across {len(batch)} '
				f'exported COMP(s):', rows, tail, 'COMP(s)',
				_LOCKED_COMBINED_ROWS),
			switch_targets=tuple(targets))

	def _showLockedWarnDialog(self, message: str,
							  switch_targets: tuple = ()) -> None:
		"""Locked-content modal: OK, "Don't show again", and Switch to TOX
		when there is a COMP to switch.

		Indices 0 and 1 never move (seeded tests answer 1). Switch to TOX
		(2) only schedules the deferred switch; a closed box returns -1
		and does nothing (probed 2025.33230). Routed through Embody's
		_messageBox so headless tests can seed responses and the
		save-window suppression applies. Opting out persists to the
		Tdxnlockedwarn parameter; if the par is missing (pre-par .toe),
		falls back to a session-scoped flag."""
		buttons = ['OK', "Don't show again"]
		if switch_targets:
			buttons.append('Switch to TOX')
		try:
			choice = self.ownerComp.ext.Embody._messageBox(
				'Embody -- Locked Content Warning', message,
				buttons=buttons)
		except Exception:
			return  # Non-fatal if dialog fails
		if choice == _LOCKED_SWITCH_BUTTON and switch_targets:
			self._scheduleLockedSwitch(list(switch_targets))
			return
		if choice != 1:
			return
		self._locked_warn_quiet = True
		pref = getattr(self.ownerComp.par, 'Tdxnlockedwarn', None)
		if pref is not None:
			pref.val = 'quiet'
			self._log('Locked content warning silenced', 'INFO')
		else:
			self._log(
				'Locked content warning silenced for this session only '
				'(Tdxnlockedwarn parameter missing -- opt-out cannot '
				'persist)', 'WARNING')

	def _findLockedNonDATs(self, root_op: 'COMP',
						   only: Optional[set] = None,
						   embed_all: bool = False) -> list:
		"""Collect locked TOP/CHOP/SOP/POP ops this export is responsible for.

		Skips system paths and Embody's own subtree (as the exporter
		does), ops inside clone/replicant interiors, and ops below a nested
		externalization boundary -- only locked content that THIS root's
		TDXN export would actually serialize (and lose) is reported.
		`only` narrows the result to those paths (an import's created ops);
		`embed_all` keeps the ops below a nested boundary (it inlines them).
		"""
		embody_prefix = self.ownerComp.path.rstrip('/') + '/'
		locked = []
		for child in root_op.findChildren():
			if child.lock and child.family in _LOCKED_DATA_FAMILIES:
				path = child.path
				if (path in SYSTEM_PATHS
						or path.startswith(_SYSTEM_PATH_PREFIXES)
						or path.startswith(embody_prefix)):
					continue
				if only is not None and path not in only:
					continue
				if self._isInsideCloneOrReplicant(child, root_op):
					continue
				if (not embed_all
						and self._isInsideNestedExternalization(child, root_op)):
					continue
				locked.append(child)
		return locked

	# --- Source classification -------------------------------------------
	# Wires only. Per op, in order: an OP-type parameter reference ->
	# 'unknown'; a generator (not isFilter) -> 'recooks'; else its inputs.
	# CONSERVATIVE: a locked op upstream is a dead end (it comes back empty),
	# so labels stand alone. Mixed inputs, cycles and a spent budget read
	# 'unknown'. The walk leaves the root only through the root's In ops.

	def _classifyLocked(self, locked: list, root_op: 'COMP',
						budget_s: Optional[float] = None,
						memo: Optional[dict] = None) -> dict:
		"""op.id -> 'recooks' | 'none' | 'unknown' for one scan's findings.

		One memo (op.id -> upstream state) is shared by every finding and
		one wall-clock budget bounds the scan; findings still pending when
		it runs out, or whose walk raised, read 'unknown'.
		"""
		budget = _LOCKED_CLASSIFY_BUDGET_S if budget_s is None else budget_s
		deadline = time.perf_counter() + budget
		memo = {} if memo is None else memo
		states = {}
		for finding in locked:
			if time.perf_counter() >= deadline:
				states[finding.id] = 'unknown'
				continue
			try:
				states[finding.id] = self._lockedSourceState(
					finding, root_op, memo, deadline)
			except Exception:
				states[finding.id] = 'unknown'
		return states

	def _lockedSourceState(self, target: 'OP', root_op: 'COMP',
						   memo: Optional[dict] = None,
						   deadline: Optional[float] = None) -> str:
		"""State of one locked op: would unlocking it ALONE produce output
		after a rebuild? Iterative DFS (no recursion limit); frames are
		[op, collected states, pending links, is_target]."""
		memo = {} if memo is None else memo
		first = self._lockedOpen(target, root_op, memo, is_target=True)
		if isinstance(first, str):
			return first
		stack = [first]
		while True:
			if deadline is not None and time.perf_counter() >= deadline:
				for frame in stack:
					if not frame[3]:
						memo[frame[0].id] = 'unknown'
				return 'unknown'
			frame = stack[-1]
			if frame[2]:
				item = frame[2].pop()
				nxt = (item if isinstance(item, str)
					   else self._lockedOpen(item, root_op, memo))
				if isinstance(nxt, str):
					frame[1].append(nxt)
				else:
					stack.append(nxt)
				continue
			stack.pop()
			seen = set(frame[1])
			state = (seen.pop() if len(seen) == 1
					 else 'none' if not seen else 'unknown')
			if not frame[3]:
				memo[frame[0].id] = state
			if not stack:
				return state
			stack[-1][1].append(state)

	def _lockedOpen(self, o: 'OP', root_op: 'COMP', memo: dict,
					is_target: bool = False) -> Union[str, list]:
		"""One walk step: a terminal state, or a new frame to expand.
		memo None marks an op in progress, so a wire cycle reads 'unknown'."""
		if not is_target:
			if o.id in memo:
				state = memo[o.id]
				return 'unknown' if state is None else state
			if o.lock:
				memo[o.id] = 'none'
				return 'none'
		state = self._lockedRefState(o)
		if state is None and not o.isFilter:
			state = 'recooks'
		if state is not None:
			if not is_target:
				memo[o.id] = state
			return state
		if not is_target:
			memo[o.id] = None
		return [o, [], self._lockedLinks(o, root_op), is_target]

	def _lockedRefState(self, o: 'OP') -> Optional[str]:
		"""'unknown' when an OP-type parameter points at an op (Select,
		Object Merge, OP Viewer, Render, CHOP to, Feedback, callbacks):
		parameter references are not traced. None otherwise."""
		for p in o.pars():
			if not p.isOP or p.name in _LOCKED_REF_PAR_SKIP:
				continue
			try:
				val = p.eval()
			except Exception:
				return 'unknown'
			if val is None or (isinstance(val, (str, list, tuple))
							   and not val):
				continue
			return 'unknown'
		return None

	def _lockedLinks(self, o: 'OP', root_op: 'COMP') -> list:
		"""Upstream items of one op: ops to walk, or terminal states.

		An In op follows its host COMP's connector, found by Connector.inOP
		identity (never by index); a wire into the root itself is a source.
		An unwired host falls back to the In op's own input (all four
		families probed 2025.33230; In_POP docs). A COMP link is a source
		when its data survives the rebuild, 'unknown' with no Out op,
		else walked through link.outOP.
		"""
		links = [c for conn in o.inputConnectors for c in conn.connections]
		if o.type == 'in':
			host = o.parent()
			conn = None
			if host is not None:
				for c in host.inputConnectors:
					if c.inOP is not None and c.inOP.id == o.id:
						conn = c
						break
			if conn is not None and conn.connections:
				if host.id == root_op.id:
					return ['recooks']
				links = list(conn.connections)
			elif conn is None and not links:
				return ['unknown']
		items = []
		for link in links:
			owner = link.owner
			if owner is None:
				items.append('unknown')
			elif not owner.isCOMP:
				items.append(owner)
			elif self._lockedCompKeepsData(owner):
				items.append('recooks')
			elif link.outOP is None:
				items.append('unknown')
			else:
				items.append(link.outOP)
		return items

	def _lockedCompKeepsData(self, comp: 'COMP') -> bool:
		"""A COMP whose output survives this root's rebuild: its own .tox
		(_ownFileRef), the owning app (exclude tag), its master or
		replicator."""
		return bool(self._ownFileRef(comp)[0] == 'tox_ref'
					or self._hasExcludeTag(comp)
					or getattr(comp, 'replicator', None) is not None
					or self.ownerComp.ext.Embody.isClone(comp))

	# --- Switch to TOX -----------------------------------------------------

	def _tdxnTaggedAncestor(self, comp: 'COMP') -> Optional['COMP']:
		"""Nearest strict ancestor carrying a TDXN tag, or None."""
		p = comp.parent()
		while p is not None and p.path != '/':
			if self._hasTDXNTag(p):
				return p
			p = p.parent()
		return None

	def _lockedSwitchTargets(self, locked: list,
							 root_op: 'COMP') -> tuple:
		"""(targets, uncovered) for Switch to TOX.

		A target is a finding's parent COMP strictly below the root, nested
		targets collapsed to the outermost (its .tox holds the inner ones).
		The root itself only when a TDXN-tagged ancestor will write its
		tox_ref (the Tdxncascade shape); a top-level root never is.
		"""
		ok = {}
		uncovered = 0
		tracked = self._getTDXNExternalizedPaths()
		for finding in locked:
			host = finding.parent()
			allow_tdxn = False
			if host is None or host.id == root_op.id:
				if self._tdxnTaggedAncestor(root_op) is None:
					uncovered += 1
					continue
				host, allow_tdxn = root_op, True
			if host.path not in ok:
				ok[host.path] = self._lockedSwitchRefusal(
					host, allow_tdxn=allow_tdxn, tracked=tracked) is None
			if not ok[host.path]:
				uncovered += 1
		targets = TDXNExt._collapseNestedPaths(
			[p for p, good in ok.items() if good])
		return targets, uncovered

	def _lockedSwitchRefusal(self, comp: Optional['OP'],
							 allow_tdxn: bool = False,
							 tracked: Optional[set] = None) -> Optional[str]:
		"""Why Switch to TOX must not tag `comp`, or None when it may.

		allow_tdxn admits the cascade root (its own TDXN tag goes, and its
		TDXN-tagged ancestor then writes tox_ref). tracked: the TDXN-tracked
		paths, read once by a caller checking many COMPs.
		"""
		if comp is None or not comp.valid:
			return 'no longer exists'
		if not comp.isCOMP:
			return 'not a COMP'
		path = comp.path
		own = self.ownerComp.path
		if (path == own or path.startswith(own + '/')
				or own.startswith(path.rstrip('/') + '/')):
			return "is Embody's own COMP, inside it, or contains it"
		if path in SYSTEM_PATHS or path.startswith(_SYSTEM_PATH_PREFIXES):
			return 'a TouchDesigner system COMP'
		if not self.ownerComp.ext.Embody.isOpProcessable(comp):
			return ('a clone, replicant, /local, engine, time or '
					'annotation COMP')
		if self.ownerComp.ext.Embody._isInsideAnnotate(comp):
			return 'inside an annotation'
		if self._isRestorablePaletteClone(comp):
			return 'a TD palette component'
		if self._hasTOXTag(comp):
			return 'already TOX'
		if self._hasExcludeTag(comp):
			return 'excluded from TDXN'
		if tracked is None:
			tracked = self._getTDXNExternalizedPaths()
		if self._hasTDXNTag(comp) or path in tracked:
			if not allow_tdxn:
				return 'has its own TDXN externalization'
			configured = self.ownerComp.par.Tdxntag.val
			if configured not in comp.tags or any(
					t in comp.tags for t in self.tdxnTags()
					if t != configured):
				return ('tracked as TDXN without the configured tag -- '
						'switch it from the Embody manager')
		ext_tox = comp.par.externaltox.eval()
		if ext_tox:
			return f'already links an external .tox ({ext_tox})'
		for d in comp.findChildren(type=COMP):
			if (self._hasTOXTag(d) or self._hasTDXNTag(d)
					or self._hasExcludeTag(d)):
				return f'contains the externalized COMP {d.path}'
		return None

	@staticmethod
	def _collapseNestedPaths(paths: list) -> list:
		"""Outermost paths only: an outer .tox already holds inner ones."""
		kept = []
		for p in sorted(set(paths), key=len):
			if not any(p == k or p.startswith(k.rstrip('/') + '/')
					   for k in kept):
				kept.append(p)
		return sorted(kept)

	def _scheduleLockedSwitch(self, paths: list, attempt: int = 0,
							  delay: int = _LOCKED_SWITCH_DELAY_FRAMES
							  ) -> None:
		"""Run switchLockedCompsToTOX a few frames out, never inline: the
		dialog fires inside an export whose caller stores the fingerprint
		after it returns, and inside Update's batch flush -- a retag there
		is absorbed into the baseline or re-enters the sweep."""
		run('o = op(%r)\nif o and o.valid: '
			'o.ext.TDXN.switchLockedCompsToTOX(%r, %d)'
			% (self.ownerComp.path, list(paths), attempt),
			fromOP=self.ownerComp, delayFrames=delay)
		if attempt == 0:
			self._log(f'Switch to TOX requested for {len(paths)} COMP(s): '
					  f'{", ".join(paths)}', 'INFO')

	def _lockedSwitchBusyReason(self) -> Optional[str]:
		"""What a deferred Switch to TOX must wait out, or None."""
		if self.ownerComp.fetch('_suppress_dialogs', False, search=False):
			return 'a project save'
		if getattr(self.ownerComp.ext.Embody, '_updd_state', None) is not None:
			return 'an Update sweep'
		state = self._export_state
		if state is not None and not state.get('done'):
			return 'an async TDXN export'
		if self.ownerComp.ext.Embody._testRunnerActive():
			return 'a test run'
		return None

	def switchLockedCompsToTOX(self, paths: list, attempt: int = 0) -> list:
		"""Deferred target of the dialog's Switch to TOX (tier 2: reached
		from the run() string in _scheduleLockedSwitch).

		Skips at once when Embody is disabled or in Perform Mode (checked
		first: waiting cannot help). Re-arms while a save, an Update sweep,
		an async export or a test run is in flight (every 30 frames, 10
		tries, then a WARNING with the manual command). Returns the paths
		actually switched.
		"""
		paths = [str(p) for p in (paths or [])]
		if not paths:
			return []
		manual = '; '.join(
			f"externalize_op('{p}', tag_type='tox')" for p in paths)
		if (self.ownerComp.par.Status.eval() == 'Disabled'
				or self.ownerComp.ext.Embody._performMode):
			self._log('Switch to TOX skipped: Embody is disabled or in '
					  f'Perform Mode. Tag later: {manual}', 'WARNING')
			return []
		busy = self._lockedSwitchBusyReason()
		if busy:
			if attempt < _LOCKED_SWITCH_MAX_ATTEMPTS:
				self._scheduleLockedSwitch(
					paths, attempt + 1, delay=_LOCKED_SWITCH_REARM_FRAMES)
			else:
				self._log(f'Switch to TOX gave up: {busy} kept Embody busy. '
						  f'Tag by hand: {manual}', 'WARNING')
			return []
		return self._switchLockedCore(paths)

	def _switchLockedCore(self, paths: list) -> list:
		"""Targeted switch, never a project-wide Update().

		Per COMP: applyTagToOperator(tox) + handleAddition -- the per-op
		path Update takes for a new TOX tag (.tox + row) -- then ONE
		saveTDXN per nearest tracked TDXN ancestor so its .tdxn writes
		tox_ref: the row, .tox and tox_ref externalize_op produces.
		Runs detached from a run() string, so every target and ancestor
		is guarded: a failure logs the manual command, never only the
		textport, and the other targets still switch.
		"""
		tox_tag = self.ownerComp.par.Toxtag.val
		tracked = self._getTDXNExternalizedPaths()
		switched, parent_of, from_tdxn = [], {}, set()
		for path in paths:
			try:
				comp = op(path)
				allow = bool(comp is not None and comp.valid and comp.isCOMP
							 and self._tdxnTaggedAncestor(comp) is not None)
				reason = self._lockedSwitchRefusal(comp, allow_tdxn=allow,
												   tracked=tracked)
				if reason:
					self._log(f'Switch to TOX skipped for {path}: {reason}',
							  'WARNING')
					continue
				was_tdxn = self._hasTDXNTag(comp)
				if not self.ownerComp.ext.Embody.applyTagToOperator(
						comp, tox_tag):
					self._log(f'Switch to TOX skipped for {path}: the tox '
							  f'tag was refused', 'WARNING')
					continue
				self.ownerComp.ext.Embody.handleAddition(comp)
				switched.append(path)
				if was_tdxn:
					from_tdxn.add(path)
				anc = comp.parent()
				while anc is not None and anc.path not in tracked:
					anc = anc.parent() if anc.path != '/' else None
				parent_of[path] = anc.path if anc is not None else None
			except Exception as e:
				self._log(f'Switch to TOX failed for {path}: {e}. Finish it '
						  f"with externalize_op('{path}', tag_type='tox')",
						  'WARNING')
		for anc_path in sorted({a for a in parent_of.values() if a}):
			if anc_path == '/':
				continue  # the project-wide snapshot updates on a full export
			try:
				with self.suppressLockedDialogs():
					self.ownerComp.ext.Embody.saveTDXN(anc_path)
			except Exception as e:
				self._log(f'Switch to TOX: re-exporting {anc_path} failed '
						  f'({e}); the next Update writes its tox_ref',
						  'WARNING')
		for path in switched:
			comp = op(path)
			tox = comp.par.externaltox.eval() if comp is not None else ''
			anc_path = parent_of.get(path)
			# A TDXN -> TOX switch drops the old .tdxn per Filecleanup.
			old = (' (its old .tdxn follows the Filecleanup preference)'
				   if path in from_tdxn else '')
			if not tox:
				self._log(f"{path} is tagged 'tox' but no .tox was written "
						  f'yet (project never saved?) -- the next Update '
						  f'writes it', 'WARNING')
			elif anc_path and anc_path != '/':
				self._log(f'Switched {path} to TOX ({tox}){old}; {anc_path} '
						  f'now references it (tox_ref)', 'SUCCESS')
			else:
				self._log(f'Switched {path} to TOX ({tox}){old}', 'SUCCESS')
		return switched

	def _isInsideCloneOrReplicant(self, child, root_op):
		"""True if child is a descendant of a clone or replicant COMP.

		Lock state inside clones is inherited from the master (user
		should fix it there). Lock state inside replicants is
		regenerated per-template by the replicatorCOMP. In both cases
		warning the user is noise, not signal. A self-referencing clone
		par (clone=me) marks a master, as in EmbodyExt.isInsideClone.
		"""
		p = child.parent()
		while p is not None and p is not root_op and p.path != '/':
			if p.replicator is not None:
				return True
			clone_par = getattr(p.par, 'clone', None)
			enable_par = getattr(p.par, 'enablecloning', None)
			if clone_par is not None and enable_par is not None:
				try:
					clone_val = clone_par.eval()
					if (clone_val and clone_val is not p
							and enable_par.eval()):
						return True
				except Exception:
					pass
			p = p.parent()
		return False

	def _isInsideNestedExternalization(self, child, root_op):
		"""True if child sits below a nested boundary this export skips.

		Mirrors the exporter's recursion stops (_collectAllPaths /
		_exportSingleOp): a tox/tdn-tagged COMP nested under root_op, with
		a row (_ownFileRef), owns its own export -- the exporter writes a
		tox_ref/tdn_ref pointer, not its content. Locked data there is
		that boundary's concern: a TOX-strategy COMP preserves locked
		TOP/CHOP/SOP data fine in its own .tox, and a nested TDXN-tagged
		COMP raises this same warning when it exports itself. An
		exclude-tagged subtree is invisible to TDXN entirely, so its
		locked content is the owning application's concern (issue #53).
		"""
		p = child.parent()
		while p is not None and p is not root_op and p.path != '/':
			if self._ownFileRef(p)[0] or self._hasExcludeTag(p):
				return True
			p = p.parent()
		return False

	def _log(self, message, level='INFO'):
		"""Log via Embody's centralized logger."""
		try:
			self.ownerComp.ext.Embody.Log(message, level, _depth=2)
			return
		except Exception:
			pass  # Fallback below handles this -- avoid recursion in logger
		# Fallback if Embody ext unavailable
		print(f'[TDXN][{level}] {message}')

	# =========================================================================
	# ROUND-TRIP SELF-CHECK -- the differ and its report are in tdxn_verify.
	# =========================================================================

	def VerifyRoundTrip(self, comp_path: str) -> dict[str, Any]:
		"""Export a COMP, rebuild it from that document in a throwaway COMP
		and report what the rebuild lost or changed.

		The COMP itself is only read. The document is whole (embed_all, DAT
		text embedded), so nothing is read from another file, and the
		rebuild does not cook: tdxn_verify.report lists what that leaves
		unchecked.

		Returns:
			dict with 'operators', 'total', 'differences' ({path, what,
			before, after}, the first 200), 'not_compared' and, when the
			import could not create an operator or a parameter,
			'not_created' / 'unapplied_parameters'; or 'error'
		"""
		comp = op(comp_path)
		if comp is None or not comp.isCOMP:
			return {'error': f'{comp_path} is not a COMP'}
		own = self.ownerComp.path + '/'
		prefix = comp.path.rstrip('/') + '/'
		if own.startswith(prefix) or prefix.startswith(own):
			return {'error': f'{comp.path} holds Embody or is inside it: '
							 f'Embody does not rebuild its own COMP'}
		storage = comp.fetch('embed_storage_in_tdn', None, search=False)
		if storage is None:
			storage = self.ownerComp.par.Embedstorageintdxns.eval()
		prev = getattr(self, '_tdxn_suppress_palette_prompt', False)
		self._tdxn_suppress_palette_prompt = True
		try:
			exported = self.ExportNetwork(
				root_path=comp.path, output_file=None,
				include_dat_content=True, include_storage=bool(storage),
				embed_all=True, interactive=False)
		finally:
			self._tdxn_suppress_palette_prompt = prev
		if not exported.get('success'):
			return {'error': f"export failed: {exported.get('error')}"}
		# no second DAT synced to a file of the original's
		TDXNExt._dropFileLinksWithContent(
			exported['tdn'].get('operators') or [])
		# through the serializer and the parser, as a file goes
		doc = tdxn_load(tdxn_dump(exported['tdn']))
		holder = self.ownerComp.create(baseCOMP, '_verify_workspace')
		try:
			holder.viewer = False
			holder.allowCooking = False
			rebuilt = holder.create(comp.opType, 'rebuilt')
			# its own flag too: the import's closing pass reads it, and
			# would initialise the copy's extensions beside the original's
			rebuilt.allowCooking = False
			imported = self.ImportNetwork(
				target_path=rebuilt.path, tdn=doc, clear_first=True)
			if not imported.get('success'):
				return {'error': f"import failed: {imported.get('error')}"}
			verify = self.ownerComp.op('tdxn_verify').module
			result = verify.report(
				comp, rebuilt, holder, ignore=self._embodyOwned(comp),
				storage=bool(storage))
			if imported.get('not_created'):
				result['not_created'] = [
					dict(n, path=n['path'].replace(rebuilt.path, comp.path, 1))
					for n in imported['not_created']]
			if imported.get('unapplied_parameters'):
				result['unapplied_parameters'] = {
					path.replace(rebuilt.path, comp.path, 1): names
					for path, names in
					imported['unapplied_parameters'].items()}
			return result
		finally:
			holder.destroy()

	def _embodyOwned(self, comp: 'COMP') -> set:
		"""(relative path, what) VerifyRoundTrip does not hold against a
		rebuild: Embody's stamps, link and storage keys, which come back
		from the table and never from the .tdxn, and every DAT's file link,
		which the throwaway is not given (_dropFileLinksWithContent)."""
		embody = self.ownerComp.ext.Embody
		tags = set(embody.getTags())
		owned = set()
		for o in [comp] + comp.findChildren(includeUtility=True):
			path = '.' if o == comp else comp.relativePath(o)
			for p in o.customPars:
				if embody.isStamp(p):
					owned.update({(path, f'pars {p.name}'),
								  (path, f'defs {p.name}'),
								  (path, f'pages {p.page.name}')})
			if o.isDAT:
				owned.update({(path, 'pars file'), (path, 'pars syncfile')})
			elif tags & set(o.tags):
				owned.add((path, 'pars externaltox'))
			owned.update((path, f'storage {key}') for key in o.storage
						 if key in SKIP_STORAGE_KEYS)
		return owned

	# =========================================================================
	# CLIPBOARD -- copy/paste networks as portable _embody_tdn envelopes.
	# Own-network round-trips (source 'embody') import directly -- trusted.
	# Community envelopes (source 'embody.tools') are delegated to ext.Collection,
	# which scans + default-inerts them before import so a stranger's code can
	# never execute on paste. Envelope helpers are module-level (above the class);
	# the untrusted sandbox lives in the Collection sub-COMP.
	# =========================================================================

	def copyNetworkToClipboard(self, comp: 'OP') -> dict:
		"""Export a COMP's network and write it to the OS clipboard as an
		_embody_tdn envelope (source 'embody' -- a trusted own-network copy).
		"""
		comp = op(comp) if isinstance(comp, str) else comp
		if comp is None or not comp.isCOMP:
			return {'ok': False, 'reason': 'not_a_comp'}
		# embed_all: portable, so a nested externalized COMP travels whole
		# rather than as a ref to this project's file (which holds its pars)
		export = self.ExportNetwork(root_path=comp.path, include_dat_content=True,
									 embed_all=True)
		if not isinstance(export, dict) or not export.get('success'):
			return {'ok': False, 'reason': 'export_failed', 'detail': (export or {}).get('error')}
		TDXNExt._dropFileLinksWithContent(export['tdn'].get('operators') or [])
		with self._frozenOwnFiles():
			locked = self._findLockedNonDATs(comp, embed_all=True)
		if locked:
			self._log(f'Clipboard copy of {comp.path} leaves out the frozen '
					  f'data of {len(locked)} locked operator(s): '
					  f'{self._lockedSummary(locked)} -- they paste locked '
					  f'but empty', 'WARNING')
		env = wrap_tdxn(export.get('tdn'), source='embody', slug=comp.name)
		ui.clipboard = to_clipboard_str(env)
		# Seed the clipboard watcher's seen-signature with what we just
		# wrote so it doesn't offer to paste our own outbound copy back.
		# Re-read ui.clipboard so the sig matches exactly; inbound TDXNs
		# are different strings and still prompt.
		try:
			raw = ui.clipboard or ''
			self._clip_last_sig = (len(raw), hash(raw))
		except Exception:
			pass
		op_count = len(env['tdn'].get('operators', []))
		self._log("Copied %s TDXN to clipboard (%d ops)" % (comp.name, op_count), 'SUCCESS')
		return {'ok': True, 'name': comp.name, 'op_count': op_count, 'sha256': env['sha256']}

	@staticmethod
	def _dropFileLinksWithContent(ops: list) -> None:
		"""A DAT whose content travels in a clipboard envelope loses its file
		link: pasted, the link shares the original's file and the paste's
		content write reverts any edit made there since the copy."""
		for o in ops:
			pars = o.get('parameters')
			if pars and 'dat_content' in o:
				pars.pop('file', None)
				pars.pop('syncfile', None)
				if not pars:
					del o['parameters']
			TDXNExt._dropFileLinksWithContent(o.get('children') or [])

	def copySelectedToClipboard(self) -> dict:
		"""Copy-TDXN shortcut handler (Shortcutcopytdxn binding, default
		ctrl+shift+c / cmd+shift+c): copy the COMP selected in the current
		network to the OS clipboard as a portable _embody_tdn envelope.
		Mirror of pasteNetworkAsNewComp (clipboard auto-paste). No-op
		(logged) when the current network has no single COMP selected.
		"""
		pane = ui.panes.current
		owner = pane.owner if pane else None
		if owner is None or not owner.isCOMP:
			return {'ok': False, 'reason': 'no_current_network'}
		comps = [c for c in owner.selectedChildren if c.isCOMP]
		if not comps:
			self._log('Copy TDXN: select a COMP in the network first', 'INFO')
			return {'ok': False, 'reason': 'no_comp_selected'}
		if len(comps) > 1:
			self._log('Copy TDXN: %d COMPs selected; copying the first (%s)'
					  % (len(comps), comps[0].name), 'INFO')
		return self.copyNetworkToClipboard(comps[0])

	def _planPasteFromClipboard(self) -> dict:
		"""Turn the clipboard into an import plan. Never executes anything.

		Own envelope source -> direct import. Community envelope source -> hand
		the inner tdn to ext.Collection (scan + default-inert) so nothing runs
		on paste. A bare .tdn document with no envelope -- e.g. a .tdn file's
		text copied from an editor -- carries NO provenance, so it is sandboxed
		(inert) like community content; use importNetworkFromFile for a trusted
		local file. Returns {'ok': False, ...} with no usable TDXN.
		"""
		raw = ui.clipboard or ''
		env = unwrap_clipboard(raw)
		if env is None:
			# No _embody_tdn envelope -- maybe a bare .tdn document (YAML or
			# JSON), e.g. a .tdn file's text copied from an editor. It carries
			# NO provenance, so treat it as untrusted: route through the
			# Collection sandbox (scan + default-inert) exactly like community
			# content, so pasting a stranger's .tdn can't run code on paste.
			# (A trusted local file should use importNetworkFromFile.)
			doc = None
			if raw.strip():
				try:
					doc = tdxn_load(raw)
				except Exception:
					doc = None
			if isinstance(doc, dict) and 'operators' in doc:
				collection = self.ownerComp.op('Collection')
				if collection is None:
					return {'ok': False, 'reason': 'collection_unavailable'}
				inert = collection.ext.Collection.PlanCommunityPaste(doc)
				return {'ok': True, 'source': 'file',
						'mode': inert.get('mode', 'inert'),
						'tdn': inert.get('tdn'),
						'capability': inert.get('capability'),
						'summary': inert.get('summary'),
						'slug': doc.get('slug'), 'version': doc.get('version'),
						'integrity_ok': True}
			return {'ok': False, 'reason': 'no_tdn'}
		tdn = env.get('tdn')
		source = env.get('source')
		plan = {'ok': True, 'source': source, 'slug': env.get('slug'),
				'version': env.get('version'),
				'integrity_ok': verify_envelope_integrity(env)}
		if source == 'embody':
			plan.update({'mode': 'direct', 'tdn': tdn, 'capability': None, 'summary': None})
			return plan
		# Community / untrusted -> the Collection sandbox owns scan + inert.
		collection = self.ownerComp.op('Collection')
		if collection is None:
			return {'ok': False, 'reason': 'collection_unavailable'}
		inert = collection.ext.Collection.PlanCommunityPaste(tdn if isinstance(tdn, dict) else {})
		plan.update({'mode': inert.get('mode', 'inert'), 'tdn': inert.get('tdn'),
					 'capability': inert.get('capability'), 'summary': inert.get('summary')})
		return plan

	def _importPlanned(self, target: 'OP', plan: dict):
		"""Import plan['tdn'] into target. For an UNTRUSTED plan (community/file --
		anything but a trusted own 'embody' envelope) the import runs with the
		target's cooking suspended: ImportNetwork sets parameters before flags, so a
		bypassed IO/Script op would briefly carry attacker-set file/url params before
		its bypass flag lands. Suspending cooking closes that window (and is harmless
		for the clean 'live' case, which cooks normally once restored)."""
		if plan.get('source') == 'embody':
			return self.ImportNetwork(target.path, plan['tdn'])
		prev = target.allowCooking
		target.allowCooking = False
		try:
			return self.ImportNetwork(target.path, plan['tdn'])
		finally:
			target.allowCooking = prev

	def pasteNetworkFromClipboard(self, target: 'OP') -> dict:
		"""Import a clipboard _embody_tdn envelope INTO the target COMP."""
		target = op(target) if isinstance(target, str) else target
		if target is None or not target.isCOMP:
			return {'ok': False, 'reason': 'not_a_comp'}
		plan = self._planPasteFromClipboard()
		if not plan.get('ok'):
			return plan
		kids = lambda: target.findChildren(depth=1, includeUtility=True)
		before = {c.path for c in kids()}
		res = self._importPlanned(target, plan)
		# the import lands at the TDXN's saved positions: clear what was there
		try:
			mod.envoy_layout.move_clear(
				target, [c for c in kids() if c.path not in before])
		except Exception as e:
			self._log(f'Paste placement skipped: {e}', 'WARNING')
		verdict = (plan.get('capability') or {}).get('verdict')
		self._log("Pasted TDXN into %s (mode=%s, source=%s, verdict=%s)"
				  % (target.name, plan['mode'], plan.get('source'), verdict), 'SUCCESS')
		return {'ok': True, 'target': target.path, 'mode': plan['mode'],
				'source': plan.get('source'), 'verdict': verdict,
				'summary': plan.get('summary'), 'import': res}

	def _placeAndSelectPasted(self, pane, owner, base) -> None:
		"""Place the pasted COMP at a clear spot beside the existing network, select it on
		its own + make it the current op, then PAN the view to centre it so the user sees
		it immediately.

		Why pan rather than place-at-view-centre: TD's network-view rectangle
		(pane.bottomLeft/topRight) reports stale coordinates from script and does not match
		the visible area, and pane.home()/homeSelected() are no-ops unless the pane is
		focused. But pane.x / pane.y -- the network coordinate at the pane centre -- IS
		writable, so assigning it reliably re-centres the view on the new COMP regardless of
		split-pane / toolbar / multi-monitor layout."""
		# right of everything, annotations included (utility, so not in .children)
		try:
			layout = mod.envoy_layout
			base.nodeX, base.nodeY = layout.beside_network(
				layout.footprints(owner, [base]), base.nodeHeight)
		except Exception as e:
			self._log(f'Paste placement skipped: {e}', 'WARNING')
		try:
			for c in owner.children:
				c.selected = (c is base)
			base.current = True
		except Exception:
			pass
		try:
			pane.x = base.nodeX + base.nodeWidth / 2.0
			pane.y = base.nodeY + base.nodeHeight / 2.0
		except Exception:
			pass

	def pasteNetworkAsNewComp(self) -> dict:
		"""Clipboard auto-paste handler (no key binding -- the watcher prompts
		on inbound TDXN): create a new COMP at the current network and
		paste the clipboard TDXN into it, named after the TDXN (its network_path
		basename, else slug). Accepts an Embody envelope or a bare .tdn
		document. No-op (logged) when the clipboard holds neither.
		"""
		pane = ui.panes.current
		owner = pane.owner if pane else None
		if owner is None or not owner.isCOMP:
			return {'ok': False, 'reason': 'no_current_network'}
		plan = self._planPasteFromClipboard()
		if not plan.get('ok'):
			self._log('Paste TDXN: clipboard holds no Embody envelope or .tdn document', 'INFO')
			return plan

		# Name the new COMP after the TDXN (network_path basename, else envelope
		# slug), sanitized; TD uniquifies collisions.
		comp_name = tdu.validName(resolve_tdxn_name(plan.get('tdn'), plan.get('slug')) or 'pasted_tdn') or 'pasted_tdn'
		base = owner.create(baseCOMP, comp_name)
		self._placeAndSelectPasted(pane, owner, base)
		res = self._importPlanned(base, plan)
		verdict = (plan.get('capability') or {}).get('verdict')
		self._log("Pasted new COMP '%s' from clipboard TDXN (mode=%s, source=%s, verdict=%s)"
				  % (base.name, plan['mode'], plan.get('source'), verdict), 'SUCCESS')
		return {'ok': True, 'comp': base.path, 'mode': plan['mode'],
				'source': plan.get('source'), 'verdict': verdict,
				'summary': plan.get('summary'), 'import': res}

	def clipboardHasNetwork(self) -> bool:
		"""True if the OS clipboard holds a valid _embody_tdn envelope."""
		try:
			return unwrap_clipboard(ui.clipboard or '') is not None
		except Exception:
			return False

	def _armClipboardWatch(self) -> None:
		"""Arm the clipboard watcher under a new generation: the clock, not a
		count, so a COMP swapped in by an update never shares one with the COMP
		it replaced (EnvoyExt._armWatchdog has the incident)."""
		gen = max(self.ownerComp.fetch('_clip_watch_gen', 0) + 1, time.time_ns())
		self.ownerComp.store('_clip_watch_gen', gen)
		# Pending run() calls can outlive COMP replacement during upgrades.
		run("o = op(%r)\nif o and o.valid: o.ext.TDXN._clipboardWatchTick(%d)" %
			(self.ownerComp.path, gen),
			fromOP=self.ownerComp, delayMilliSeconds=2500)

	def _clipboardWatchTick(self, gen: int = 0) -> None:
		"""Self-rescheduling clipboard watcher (the no-shortcut paste trigger).
		Generation-guarded: a reinit bumps the stored gen, so a prior instance's
		loop ends on its next tick. Never raises out (self-healing loop)."""
		if gen and gen != self.ownerComp.fetch('_clip_watch_gen', 0):
			return
		try:
			self._clipboardWatchPoll()
		except Exception:
			pass
		# Pending run() calls can outlive COMP replacement during upgrades.
		run("o = op(%r)\nif o and o.valid: o.ext.TDXN._clipboardWatchTick(%d)" %
			(self.ownerComp.path, gen),
			fromOP=self.ownerComp, delayMilliSeconds=1500)

	def _tdWindowActive(self) -> bool:
		"""Is the TD window the active (frontmost) application the user is working in?

		TD exposes no focus getter (only windowCOMP.setForeground(), a setter), so we
		compare the OS frontmost-application PID to TD's own PID (app.processId) via a
		fast, no-subprocess platform call -- NSWorkspace on macOS, GetForegroundWindow
		on Windows. (Cursor-rollover was tried first but only updates on a mouse-move
		over TD, so switching back with the cursor parked left the prompt stuck.)
		Fail-open (True) on any error / unknown platform, so the watcher is never
		permanently muted -- worst case it reverts to prompting whenever content
		appears."""
		try:
			pid = self._osFrontmostPid()
			return True if pid is None else (pid == app.processId)
		except Exception:
			return True

	def _osFrontmostPid(self):
		"""PID of the OS frontmost application, or None if it cannot be determined."""
		import sys
		plat = sys.platform
		try:
			if plat == 'darwin':
				return self._macFrontmostPid()
			if plat.startswith('win'):
				return self._winFrontmostPid()
		except Exception:
			return None
		return None

	def _macFrontmostPid(self):
		import ctypes
		import ctypes.util
		ctypes.cdll.LoadLibrary('/System/Library/Frameworks/AppKit.framework/AppKit')
		objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library('objc'))
		objc.objc_getClass.restype = ctypes.c_void_p
		objc.objc_getClass.argtypes = [ctypes.c_char_p]
		objc.sel_registerName.restype = ctypes.c_void_p
		objc.sel_registerName.argtypes = [ctypes.c_char_p]
		msg = objc.objc_msgSend
		msg.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
		msg.restype = ctypes.c_void_p
		ws = objc.objc_getClass(b'NSWorkspace')
		shared = msg(ws, objc.sel_registerName(b'sharedWorkspace'))
		front = msg(shared, objc.sel_registerName(b'frontmostApplication'))
		if not front:
			return None
		msg.restype = ctypes.c_int32
		return int(msg(front, objc.sel_registerName(b'processIdentifier')))

	def _winFrontmostPid(self):
		import ctypes
		user32 = ctypes.windll.user32
		# Explicit handle types -- a 64-bit HWND would be truncated under the default
		# c_int restype, yielding a wrong/zero handle on 64-bit Windows.
		user32.GetForegroundWindow.restype = ctypes.c_void_p
		user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
		hwnd = user32.GetForegroundWindow()
		if not hwnd:
			return None
		pid = ctypes.c_ulong(0)
		user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
		return int(pid.value) or None

	def _clipboardWatchPoll(self) -> None:
		"""One poll: when the OS clipboard changes to a NEW Embody envelope,
		offer (via the Embody message box, which self-suppresses during saves and
		tests) to paste it as a new COMP in the current network."""
		me = self.ownerComp
		par = getattr(me.par, 'Clipboardautopaste', None)
		if par is None or not par.eval():
			return
		if me.par.Performmode.eval():
			return
		raw = ui.clipboard or ''
		# an empty read (often another process holding the clipboard) says
		# nothing; recording it would forget the outbound or dismissed sig
		if not raw:
			return
		sig = (len(raw), hash(raw))
		if sig == self._clip_last_sig:
			return
		# Only surface the prompt while the user is actually in the TD window. If TD is
		# not the window they are working in (e.g. they copied a specimen in the browser),
		# do NOT record the sig -- a later poll re-checks the CURRENT clipboard once they
		# are back in TD, so if they changed their mind and copied a different specimen
		# meanwhile, that newer one wins.
		if not self._tdWindowActive():
			return
		# Record before prompting so a dismissed envelope never re-nags.
		self._clip_last_sig = sig
		env = unwrap_clipboard(raw)
		if env is None:
			return
		pane = ui.panes.current
		owner = pane.owner if pane else None
		if owner is None or not owner.isCOMP:
			return
		name = resolve_tdxn_name(env.get('tdn'), env.get('slug')) or 'network'
		note = self._clipboardSafetyNote(env)
		choice = self.ownerComp.ext.Embody._messageBox(
			'Embody TDXN from clipboard',
			'A TDXN named "%s" is on your clipboard.%s\n\n'
			'Embody it into %s as a new COMP?' % (name, note, owner.path),
			buttons=['Embody it', 'Dismiss'])
		if choice == 0:
			self.pasteNetworkAsNewComp()

	def _clipboardSafetyNote(self, env: dict) -> str:
		"""One-line provenance/safety note for the paste prompt.

		Empty for a trusted own 'embody' envelope. For community ('embody.tools')
		content the inner TDXN is scanned: a 'clean' specimen pastes live and working;
		anything flagged lists the risky surfaces that will be disabled on paste,
		and reassures that pure value expressions are KEPT (so the network still
		renders). Best-effort -- any scan error degrades to no note."""
		if env.get('source') == 'embody':
			return ''
		try:
			collection = self.ownerComp.op('Collection')
			if collection is None:
				return ''
			cap = collection.ext.Collection.ScanTdxn(env.get('tdn')) or {}
		except Exception:
			return ''
		verdict = cap.get('verdict')
		if verdict == 'clean':
			return '\n\nScanned clean -- pastes in live and ready to render.'
		if verdict == 'blocked':
			return ('\n\nImported in safe mode (could not be fully scanned) -- a few surfaces '
					'stay inactive; all parameters and expressions are live.')
		counts = cap.get('counts') or {}
		parts = []
		if counts.get('extensions'):
			parts.append('%d extension(s)' % counts['extensions'])
		if counts.get('execute_dats'):
			parts.append('%d script/callback surface(s)' % counts['execute_dats'])
		if counts.get('web_ops') or counts.get('denylisted_types'):
			parts.append('IO/network op(s)')
		if counts.get('storage_payloads'):
			parts.append('stored data')
		if counts.get('external_refs'):
			parts.append('external reference(s)')
		detail = ', '.join(parts) if parts else 'a few surfaces'
		return ('\n\nFrom embody.tools -- %s imported inactive for safety; all parameters '
				'and expressions stay live, so it renders.' % detail)
