"""Layout geometry for Embody and Envoy: network lint, dock hug,
auto-position, where an install or a paste lands, and the one way to make
an annotation (new_annotation).

Module DAT (mod.envoy_layout) called by EnvoyExt, EmbodyExt, TDXNExt,
envoy_ops and envoy_viz on
the MAIN THREAD only. No module-level TD access; every function takes ops
explicitly. Behavior contract is network-layout.md -- the tool layer
enforces it here.
"""

import math

# the annotation that explains an Embody install to whoever opens the network
INSTALL_NOTE = 'embody_note'


def lint_layout(comp):
    """Return layout-violation strings for a COMP's direct children: ops
    stacked at (0,0), overlapping ops, and docked DATs scattered far from
    their host. Enforces network-layout.md after execute_python, which --
    unlike create_op -- uses raw comp.create()/copy() and never positions."""
    try:
        kids = [c for c in comp.children if c.type != 'annotate']
    except Exception:
        return []
    if len(kids) < 2 or len(kids) > 250:
        return []
    docked = set()
    for c in kids:
        for d in getattr(c, 'docked', ()):
            docked.add(d.path)
    main = [c for c in kids if c.path not in docked]
    issues = []
    zeros = [c for c in main if c.nodeX == 0 and c.nodeY == 0]
    if len(zeros) >= 2:
        issues.append('%d ops stacked at (0,0): %s'
                      % (len(zeros), ', '.join(z.name for z in zeros[:6])))
    n = len(main)
    if n <= 80:
        ov = 0
        for i in range(n):
            a = main[i]
            for j in range(i + 1, n):
                b = main[j]
                if (a.nodeX < b.nodeX + b.nodeWidth and a.nodeX + a.nodeWidth > b.nodeX and
                        a.nodeY < b.nodeY + b.nodeHeight and a.nodeY + a.nodeHeight > b.nodeY):
                    ov += 1
        if ov:
            issues.append('%d overlapping op pair(s)' % ov)
    # Hug-scale threshold: a conforming dock row (network-layout.md) stays
    # within ~350u of its host on both axes even for a 4-dock glslmultiTOP;
    # anything past that is stranded, not docked.
    scattered = sum(1 for c in main for d in getattr(c, 'docked', ())
                    if abs(d.nodeX - c.nodeX) > 350 or abs(d.nodeY - c.nodeY) > 350)
    if scattered:
        issues.append('%d docked DAT(s) scattered far from host' % scattered)
    return issues


def same_network_docks(host):
    """Docked companions of `host` that live in host's OWN network (an
    extension code DAT docked from INSIDE a COMP renders elsewhere and
    must never be repositioned by parent-network coordinates)."""
    try:
        host_parent = host.parent()
        if host_parent is None:
            return []
        parent_path = host_parent.path
        return [d for d in getattr(host, 'docked', ())
                if d.valid and d.parent() is not None
                and d.parent().path == parent_path]
    except Exception:
        return []


def place_docked_ops(host):
    """Snap every docked companion (callback/shader/info DATs) into a
    tight row hugging the host's bottom edge, per network-layout.md:
    row 30 below the host, slots dock-width+20 apart, centered under
    the host. TD spawns docked ops at arbitrary coordinates and leaves
    them behind when their host moves, so the tool layer re-hugs them
    instead of relying on the caller. Returns the number placed."""
    docks = same_network_docks(host)
    if not docks:
        return 0
    try:
        dw = max(d.nodeWidth for d in docks)
        dh = max(d.nodeHeight for d in docks)
        step = dw + 20
        row_y = host.nodeY - dh - 30
        cx = host.nodeX + host.nodeWidth / 2.0
        n = len(docks)
        for i, d in enumerate(docks):
            d.nodeX = int(cx + (i - (n - 1) / 2.0) * step - dw / 2.0)
            d.nodeY = int(row_y)
        return n
    except Exception:
        return 0


def find_non_overlapping_position(parent, new_op):
    """Reposition new_op so it doesn't overlap any sibling in the parent
    COMP. The candidate footprint is widened to include the hug row that
    place_docked_ops hangs below the op, so a host with docked companions
    lands where the docks also fit."""
    MARGIN = 20

    own_docks = same_network_docks(new_op)
    own_dock_paths = {d.path for d in own_docks}
    # Annotations are containers, not obstacles -- ops belong INSIDE them
    # (network-layout.md), so they must not repel the position scan.
    siblings = [child for child in parent.children
                if child.path != new_op.path
                and child.path not in own_dock_paths
                and child.type != 'annotate']
    if not siblings:
        return  # No siblings -- default position is fine

    w = new_op.nodeWidth
    h = new_op.nodeHeight

    # Reserve the dock hug row below (and centered under) the host.
    extra_below = 0
    extra_side = 0
    if own_docks:
        dw = max(d.nodeWidth for d in own_docks)
        dh = max(d.nodeHeight for d in own_docks)
        extra_below = dh + 30
        row_w = len(own_docks) * (dw + 20)
        if row_w > w:
            extra_side = (row_w - w) / 2.0

    # Collect sibling bounding rectangles
    rects = [(s.nodeX, s.nodeY, s.nodeWidth, s.nodeHeight) for s in siblings]

    def has_overlap(x, y):
        x0 = x - extra_side
        y0 = y - extra_below
        fw = w + 2 * extra_side
        fh = h + extra_below
        for (sx, sy, sw, sh) in rects:
            if (x0 < sx + sw + MARGIN and x0 + fw + MARGIN > sx and
                    y0 < sy + sh + MARGIN and y0 + fh + MARGIN > sy):
                return True
        return False

    # If current position is already clear, nothing to do
    if not has_overlap(new_op.nodeX, new_op.nodeY):
        return

    # Grid scan: cell size = op footprint + margin
    step_x = w + 2 * extra_side + MARGIN
    step_y = h + extra_below + MARGIN

    # Start from top-left corner of existing layout
    origin_x = min(r[0] for r in rects)
    origin_y = max(r[1] for r in rects)  # highest Y = top

    for row in range(20):
        for col in range(20):
            test_x = origin_x + col * step_x
            test_y = origin_y - row * step_y  # scan downward
            if not has_overlap(test_x, test_y):
                new_op.nodeX = int(test_x)
                new_op.nodeY = int(test_y)
                return


def footprints(comp, skip=()):
    """(x, y, w, h) of every direct child of comp except `skip`. Annotations
    count: they are utility ops, invisible to .children. Embot's parts
    (envoy_bot_*) never do (network-layout.md)."""
    skip = {o.path for o in skip}
    return [(c.nodeX, c.nodeY, c.nodeWidth, c.nodeHeight)
            for c in comp.findChildren(depth=1, includeUtility=True)
            if c.path not in skip and not c.name.startswith('envoy_bot_')]


def overlaps(rect, rects):
    """True when rect (x, y, w, h) intersects any of rects."""
    x, y, w, h = rect
    return any(x < rx + rw and rx < x + w and y < ry + rh and ry < y + h
               for rx, ry, rw, rh in rects)


def beside_network(rects, height, gap=200):
    """Bottom-left (x, y) on the 200 grid for a block `height` tall, at least
    `gap` right of every rect, its top level with the network's top."""
    if not rects:
        return 0, 0
    right = max(x + w for x, _, w, _ in rects)
    top = max(y + h for _, y, _, h in rects)
    return (int(math.ceil((right + gap) / 200.0)) * 200,
            int(math.floor((top - height) / 200.0)) * 200)


def move_clear(comp, new_ops):
    """Shift ops just imported into comp right of everything else in it, as
    one block that keeps its own layout, when any of them lands on an
    existing op. Hosts move before their docks: TD may carry a dock along."""
    new_ops = list(new_ops)
    others = footprints(comp, new_ops)
    block = [(o.nodeX, o.nodeY, o.nodeWidth, o.nodeHeight) for o in new_ops]
    if not others or not any(overlaps(r, others) for r in block):
        return
    dx = beside_network(others, 0)[0] - min(r[0] for r in block)
    start = {o.path: o.nodeX for o in new_ops}
    for o in sorted(new_ops, key=lambda o: getattr(o, 'dock', None) is not None):
        o.nodeX = start[o.path] + dx


def annotate_master():
    """TD's own annotateCOMP, the one every new annotation is a copy of, or
    None in a build without it."""
    lib = getattr(op, 'TDAnnotate', None)
    return lib.op('annotate') if lib is not None else None


def new_annotation(parent, name=None, fallback=True):
    """A new annotateCOMP in parent that does not take the keyboard. Every
    Embody path creates annotations here, never with create(): TDAnnotate's
    OnCreate runs inside create() and focuses the title with its text
    selected, so the user's next keystroke retitles the note (field
    2026-11-28). A copy of TD's master skips OnCreate and is otherwise the
    same op (probed 2025.33230). Mode 'annotate', utility False, as create()
    leaves it; the current op is handed back. Without the master it falls
    back to create(), or returns None when fallback is off (a probe must
    never take the keyboard)."""
    prev = parent.currentChild
    master = annotate_master()
    if master is not None:
        ann = parent.copy(master, name=name or 'annotate1')
    elif not fallback:
        return None
    else:
        ann = parent.create(annotateCOMP)
        if name:
            ann.name = name  # create() ignores a name for annotations
    ann.current = False
    if prev is not None:
        prev.current = True
    return ann


def _note_rect(x, y, embody):
    """The install note around the table at (x, y) and Embody 200 right:
    70 padding, 250 on top for the title and a five-line body."""
    h = max(90, embody.nodeHeight)
    return (x - 70, y - 70, 200 + embody.nodeWidth + 140, h + 320)


def seat_install(host, embody, table, text):
    """Seat a fresh Embody install: the tracking table left of Embody, both
    inside one annotation. A graft or loadTox drops Embody at (0, 0), which
    in TD's blank project puts the table on /perform, so a seat that covers
    anything moves right of the network. Returns the note."""
    found = host.findChildren(name=INSTALL_NOTE, depth=1, includeUtility=True)
    note = found[0] if found else None
    skip = [embody, table] + list(getattr(embody, 'docked', ()))
    others = footprints(host, skip + ([note] if note else []))
    x, y = embody.nodeX - 200, embody.nodeY
    if overlaps(_note_rect(x, y, embody), others):
        x, y = beside_network(others, embody.nodeHeight, gap=400)
    table.nodeX, table.nodeY = x, y
    embody.nodeX, embody.nodeY = x + 200, y
    if note is None:
        note = new_annotation(host, INSTALL_NOTE)
        note.utility = True  # as TD draws them; hidden from tagging sweeps
    note.par.Titletext = 'Embody'
    note.par.Bodytext = text
    (note.nodeX, note.nodeY,
     note.nodeWidth, note.nodeHeight) = _note_rect(x, y, embody)
    return note
