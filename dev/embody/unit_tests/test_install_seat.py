"""Off-TD tests for where a fresh Embody install and a pasted COMP land
(envoy_layout.seat_install / beside_network). No TouchDesigner import:
fake ops carry only the node geometry the layout code reads.

The field case (2026-11-28): the bootstrap grafts Embody into TD's blank
project at (0, 0); its tracking table then landed at (-200, 0), on top of
/perform.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

LAYOUT_PY = (Path(__file__).resolve().parents[1] / 'Embody'
             / 'envoy_layout.py')
_spec = importlib.util.spec_from_file_location('seat_envoy_layout', LAYOUT_PY)
layout = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(layout)
layout.annotateCOMP = 'annotateCOMP'  # a TD global the module names


class _Op(SimpleNamespace):
    pass


def _op(name, x, y, w=160, h=130):
    return _Op(name=name, path='/' + name, nodeX=x, nodeY=y,
               nodeWidth=w, nodeHeight=h, docked=[], current=False,
               activeViewer=False)


class _Host:
    """A network: findChildren(depth=1, includeUtility=True) and create()."""

    def __init__(self, *kids):
        self.kids = list(kids)

    def findChildren(self, name=None, depth=None, includeUtility=False):
        return [k for k in self.kids if name is None or k.name == name]

    @property
    def currentChild(self):
        return next((k for k in self.kids if k.current), None)

    def _add(self, name, editing):
        for k in self.kids:
            k.current = False
        note = _op(name, 0, 0, 382, 288)
        note.par = SimpleNamespace(Mode='annotate')
        note.current = note.activeViewer = True
        note.utility = False
        note.Editing = editing
        self.kids.append(note)
        return note

    def create(self, cls):
        # TDAnnotate's OnCreate (probed 2026-11-28): Editing on, title
        # keyboard-focused, so the user's next keystroke retitles the note
        return self._add('annotate1', editing=True)

    def copy(self, master, name=None):
        assert master is _MASTER
        return self._add(name or 'annotate', editing=False)


_MASTER = object()
layout.op = SimpleNamespace(TDAnnotate=SimpleNamespace(
    op=lambda n: _MASTER if n == 'annotate' else None))


def _rect(o):
    return (o.nodeX, o.nodeY, o.nodeWidth, o.nodeHeight)


def _blank_root():
    """TD's NewProject.toe root, with Embody grafted at (0, 0)."""
    embody = _op('Embody', 0, 0)
    table = _op('externalizations', -200, 0, 130, 90)
    others = [_op('local', -600, -800), _op('perform', -200, 40),
              _op('project1', 200, 100, 400, 244)]
    return _Host(embody, table, *others), embody, table, others


def test_a_graft_at_the_blank_root_moves_clear_of_perform_and_project1():
    host, embody, table, others = _blank_root()
    note = layout.seat_install(host, embody, table, 'body')
    rects = [_rect(o) for o in others]
    for placed in (embody, table, note):
        assert not layout.overlaps(_rect(placed), rects), placed.name


def test_the_seat_is_on_the_grid_table_left_of_embody_inside_the_note():
    host, embody, table, _ = _blank_root()
    note = layout.seat_install(host, embody, table, 'body')
    assert table.nodeX % 200 == 0 and table.nodeY % 200 == 0
    assert (embody.nodeX, embody.nodeY) == (table.nodeX + 200, table.nodeY)
    assert note.nodeX < table.nodeX
    assert note.nodeY < table.nodeY
    assert note.nodeX + note.nodeWidth > embody.nodeX + embody.nodeWidth
    assert note.nodeY + note.nodeHeight > embody.nodeY + embody.nodeHeight


def test_the_note_is_a_named_utility_annotation_with_the_text():
    host, embody, table, _ = _blank_root()
    note = layout.seat_install(host, embody, table, 'Embody v6.3.9 ...')
    assert note.name == layout.INSTALL_NOTE and note.utility is True
    assert note.par.Mode == 'annotate'
    assert note.par.Titletext == 'Embody'
    assert note.par.Bodytext == 'Embody v6.3.9 ...'


def test_the_note_does_not_take_the_keyboard():
    host, embody, table, _ = _blank_root()
    embody.current = True
    note = layout.seat_install(host, embody, table, 'body')
    assert note.Editing is False  # made by copy: OnCreate never ran
    assert note.activeViewer  # TD's normal state; turning it off is wrong
    assert host.currentChild is embody


def test_no_embody_module_creates_an_annotation_directly():
    """Only new_annotation may call create() for an annotateCOMP, and only
    as its fallback when TD has no TDAnnotate master."""
    import re
    raw = re.compile(r"\.create\(\s*['\"]?annotateCOMP")
    hits = []
    for py in LAYOUT_PY.parent.rglob('*.py'):
        for n, line in enumerate(py.read_text(encoding='utf-8').splitlines(), 1):
            if raw.search(line):
                hits.append(f'{py.name}:{n}')
    assert hits == ['envoy_layout.py:%d' % _fallback_line()], hits


def _fallback_line():
    src = LAYOUT_PY.read_text(encoding='utf-8').splitlines()
    return next(n for n, line in enumerate(src, 1)
                if 'ann = parent.create(annotateCOMP)' in line)


def test_a_clear_spot_is_kept():
    """The starter's /project1 holds nothing else: Embody stays where the
    loadTox put it."""
    embody = _op('Embody', 0, 0)
    table = _op('externalizations', 0, 0, 130, 90)
    host = _Host(embody, table)
    layout.seat_install(host, embody, table, 'body')
    assert (embody.nodeX, embody.nodeY) == (0, 0)
    assert (table.nodeX, table.nodeY) == (-200, 0)


def test_a_second_seat_reuses_the_note():
    host, embody, table, _ = _blank_root()
    first = layout.seat_install(host, embody, table, 'one')
    second = layout.seat_install(host, embody, table, 'two')
    assert first is second
    assert [k.name for k in host.kids].count(layout.INSTALL_NOTE) == 1
    assert second.par.Bodytext == 'two'


def test_annotations_are_obstacles_too():
    """A user's annotation over the default spot pushes the seat out."""
    embody = _op('Embody', 0, 0)
    table = _op('externalizations', 0, 0, 130, 90)
    box = _op('annotate7', -400, -200, 800, 600)
    host = _Host(embody, table, box)
    note = layout.seat_install(host, embody, table, 'body')
    assert not layout.overlaps(_rect(note), [_rect(box)])


def test_beside_network_is_right_of_everything_and_top_aligned():
    rects = [(-200, 40, 160, 130), (200, 100, 400, 244)]
    x, y = layout.beside_network(rects, 130)
    assert x >= 600 + 200 and x % 200 == 0
    assert y % 200 == 0 and y + 130 <= 344
    assert not layout.overlaps((x, y, 160, 130), rects)


def test_beside_an_empty_network_is_the_origin():
    assert layout.beside_network([], 130) == (0, 0)


def test_embot_is_not_an_obstacle():
    """network-layout.md: envoy_bot_* parts are Embot's, never counted."""
    host = _Host(_op('envoy_bot_body', 0, 0), _op('perform', 400, 0))
    assert layout.footprints(host) == [(400, 0, 160, 130)]


def test_a_paste_into_a_busy_comp_moves_clear_as_one_block():
    """The tagger's paste-into imports at the specimen's saved positions;
    the imported block keeps its shape and moves right of what was there."""
    old = [_op('noise1', 0, 0), _op('null1', 200, 0, 130, 90)]
    new = [_op('glsl1', 0, 0), _op('out1', 200, -200, 130, 90)]
    host = _Host(*old, *new)
    layout.move_clear(host, new)
    rects = [_rect(o) for o in old]
    for o in new:
        assert not layout.overlaps(_rect(o), rects), o.name
    assert new[0].nodeX % 200 == 0
    assert (new[1].nodeX - new[0].nodeX, new[1].nodeY - new[0].nodeY) == (200, -200)


def test_a_paste_into_an_empty_comp_stays_put():
    new = [_op('glsl1', 0, 0)]
    layout.move_clear(_Host(*new), new)
    assert (new[0].nodeX, new[0].nodeY) == (0, 0)
