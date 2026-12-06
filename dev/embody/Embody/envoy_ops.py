"""Envoy mutating tool handlers (module DAT).

Module DAT (mod.envoy_ops) called by EnvoyExt on the MAIN THREAD only.
Holds the private implementations behind the mutating MCP tools (create/
copy/delete/rename ops, parameters, connections, flags, position, DAT
content, annotations, externalization tagging, extension creation, network
import, cook). EnvoyExt keeps a thin delegating stub for each -- these
functions carry the real bodies.

No module-level TD access; every function takes the ext instance (`ext`)
as its first argument and reaches TD through it or through the TD globals
(op, ParMode, ...) that are available inside function bodies at call time.
Layout geometry stays on the ext (mod.envoy_layout stubs); calls that
route through the ext keep the `ext.` hop. Annotations come from
mod.envoy_layout.new_annotation directly.
"""

from __future__ import annotations
from typing import Optional


def create_op(ext, parent_path: str, op_type: str, name: Optional[str] = None,
              language: Optional[str] = None) -> dict:
    """Create an operator"""
    parent = ext._resolve_op(parent_path)
    if not parent:
        return {'error': f'Parent not found: {parent_path}'}

    if not hasattr(parent, 'create'):
        return {'error': f'Cannot create children in {parent_path} (not a COMP)'}

    try:
        # op_type can be a string like 'baseCOMP', 'noiseTOP', etc.
        new_op = parent.create(op_type, name) if name else parent.create(op_type)
        # a fresh textDAT reads 'text'; an agent's text DAT is almost always
        # code, so default python. Set before auto-externalize, which infers
        # the file type from the language (issue #139)
        if language is None and new_op.opType == 'textDAT':
            language = 'python'
        if language is not None:
            lang_par = getattr(new_op.par, 'language', None)
            valid = list(lang_par.menuNames) if lang_par is not None else []
            if language not in valid:
                new_op.destroy()
                return {'error': f'language {language!r} is not valid for {op_type}: '
                                 + (f'use one of {valid}' if valid
                                    else 'it has no Content Language parameter')}
            new_op.par.language = language
        ext._find_non_overlapping_position(parent, new_op)
        docks_placed = ext._placeDockedOps(new_op)
        # Auto-externalize per the Envoy 'Autoexternalize' preference. create_op
        # is the single creation chokepoint, so tagging here removes the LLM from
        # the externalization decision entirely. Additive + boundary-scoped;
        # never raises (must not break op creation).
        auto_tag = None
        try:
            auto_tag = op.Embody.ext.Embody.autoExternalizeNewOp(new_op)
        except Exception as e:
            ext._log(f'auto-externalize failed for {new_op.path}: {e}', 'WARNING')
        result = {
            'success': True,
            'path': new_op.path,
            'name': new_op.name,
            'type': new_op.opType,
            'family': new_op.family,
            'nodeX': new_op.nodeX,
            'nodeY': new_op.nodeY
        }
        if docks_placed:
            result['docks_placed'] = docks_placed
        if auto_tag:
            result['externalized'] = auto_tag
        return result
    except Exception as e:
        return {'error': f'Failed to create operator: {e}'}


def delete_op(ext, op_path: str) -> dict:
    """Delete an operator"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    try:
        name = target.name
        # Purge externalization tracking (ANY strategy) for this op + any
        # tracked descendant BEFORE destroying: an unsaved TDXN delete + crash
        # can't leave an orphan row that export-mode autosave recovery would
        # resurrect on next open, and non-TDXN rows/files no longer outlive
        # their deleted op (issue #57 follow-up).
        try:
            op.Embody.ext.Embody._purgeExternalizationTracking(op_path)
        except Exception:
            pass
        target.destroy()
        return {'success': True, 'deleted': op_path, 'name': name}
    except Exception as e:
        return {'error': f'Failed to delete operator: {e}'}


def set_parameter(ext, op_path: str, par_name: str, value=None,
                  mode: Optional[str] = None, expr: Optional[str] = None,
                  bind_expr: Optional[str] = None) -> dict:
    """Set a parameter value, expression, bind expression, or mode"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    if not hasattr(target.par, par_name):
        if not grow_sequence_for(ext, target, par_name):
            return {'error': f'Parameter not found: {par_name}'}

    try:
        par = getattr(target.par, par_name)

        # Set expression (automatically switches to EXPRESSION mode)
        if expr is not None:
            par.expr = expr
            par.mode = ParMode.EXPRESSION
        # Set bind expression (automatically switches to BIND mode)
        elif bind_expr is not None:
            par.bindExpr = bind_expr
            par.mode = ParMode.BIND
        # Set constant value (with type coercion for numeric/toggle pars)
        elif value is not None:
            if par.style == 'Pulse' or getattr(par, 'isPulse', False):
                # A Pulse has no value: writing one 'succeeded' and did
                # nothing (an update check never ran, field 2026-09-21).
                # Fire it and say so.
                par.pulse()
                return {'success': True, 'path': op_path,
                        'parameter': par_name, 'pulsed': True,
                        'value': '', 'mode': str(par.mode)}
            # TD silently coerces invalid Menu values to index 0 and reports
            # success; a lying success is worse than an error (guard adapted
            # from TDMCP).
            if (isinstance(value, str) and par.isMenu and par.style == 'Menu'
                    and value not in par.menuNames):
                menu_names = list(par.menuNames)
                menu_labels = list(par.menuLabels)
                msg = f'Invalid menu value {value!r} for {par_name}.'
                if value in menu_labels:
                    label_index = menu_labels.index(value)
                    if label_index < len(menu_names):
                        msg += f' Use menuNames value {menu_names[label_index]!r}.'
                return {
                    'error': msg,
                    'menuNames': menu_names,
                    'menuLabels': menu_labels,
                }
            if isinstance(value, str) and par.isNumber:
                try:
                    value = int(value) if par.isInt else float(value)
                except (ValueError, TypeError):
                    pass  # Let TD handle the string as-is
            elif isinstance(value, str) and par.isToggle:
                value = value not in ('0', 'false', 'False', '')
            par.val = value

        # Set mode explicitly if provided (overrides auto-set above)
        if mode is not None:
            mode_map = {
                'constant': ParMode.CONSTANT,
                'expression': ParMode.EXPRESSION,
                'export': ParMode.EXPORT,
                'bind': ParMode.BIND,
            }
            par_mode = mode_map.get(mode.lower())
            if par_mode is None:
                return {'error': f'Invalid mode: {mode}. Use: constant, expression, export, bind'}
            par.mode = par_mode

        return {
            'success': True,
            'path': op_path,
            'parameter': par_name,
            'value': str(par.eval()),
            'mode': str(par.mode)
        }
    except Exception as e:
        return {'error': f'Failed to set parameter: {e}'}


def grow_sequence_for(ext, target, par_name: str) -> bool:
    """Sequence blocks do not exist until numBlocks grows (e.g. const5name
    on a Constant CHOP with 3 blocks). Auto-grow the sequence so agents can
    address block N directly (adapted from TDMCP's _ensure_seq_block).
    Returns True when the parameter exists afterwards."""
    match = ext._SEQ_PAR_RE.match(par_name or '')
    if not match:
        return False
    prefix = match.group(1)
    idx = int(match.group(2))
    try:
        sequences = getattr(target, 'seq', None)
        seq = getattr(sequences, prefix, None) if sequences is not None else None
    except Exception:
        seq = None
    if seq is None:
        return False
    try:
        if idx >= seq.numBlocks:
            if idx >= 100:
                return False
            if seq.numBlocks >= 1:
                # Validate the block-0 suffix first so typos like
                # const5nam do not grow numBlocks before failing.
                if not hasattr(target.par, f'{prefix}0{match.group(3)}'):
                    return False
            seq.numBlocks = idx + 1
    except Exception:
        return False
    try:
        return hasattr(target.par, par_name)
    except Exception:
        return False


def connect_ops(ext, source_path: str, dest_path: str,
                source_index: int = 0, dest_index: int = 0,
                comp: bool = False) -> dict:
    """Connect two operators"""
    source = ext._resolve_op(source_path)
    dest = ext._resolve_op(dest_path)

    if not source:
        return {'error': f'Source not found: {source_path}'}
    if not dest:
        return {'error': f'Destination not found: {dest_path}'}

    try:
        if comp:
            if not hasattr(source, 'outputCOMPConnectors'):
                return {'error': f'Source {source_path} has no COMP connectors (not a COMP)'}
            if not hasattr(dest, 'inputCOMPConnectors'):
                return {'error': f'Destination {dest_path} has no COMP connectors (not a COMP)'}
            if source_index >= len(source.outputCOMPConnectors):
                return {'error': f'Source COMP output index {source_index} out of range'}
            if dest_index >= len(dest.inputCOMPConnectors):
                return {'error': f'Destination COMP input index {dest_index} out of range'}
            source.outputCOMPConnectors[source_index].connect(dest.inputCOMPConnectors[dest_index])
        else:
            if source_index >= len(source.outputConnectors):
                return {'error': f'Source output index {source_index} out of range'}
            if dest_index >= len(dest.inputConnectors):
                return {'error': f'Destination input index {dest_index} out of range'}
            source.outputConnectors[source_index].connect(dest.inputConnectors[dest_index])

        return {
            'success': True,
            'source': source_path,
            'destination': dest_path,
            'source_index': source_index,
            'dest_index': dest_index,
            'comp': comp
        }
    except Exception as e:
        return {'error': f'Failed to connect: {e}'}


def disconnect_op(ext, op_path: str, input_index: int = 0,
                  comp: bool = False) -> dict:
    """Disconnect an operator's input"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    try:
        if comp:
            if not hasattr(target, 'inputCOMPConnectors'):
                return {'error': f'{op_path} has no COMP connectors (not a COMP)'}
            if input_index >= len(target.inputCOMPConnectors):
                return {'error': f'COMP input index {input_index} out of range'}
            target.inputCOMPConnectors[input_index].disconnect()
        else:
            if input_index >= len(target.inputConnectors):
                return {'error': f'Input index {input_index} out of range'}
            target.inputConnectors[input_index].disconnect()

        return {'success': True, 'path': op_path, 'input_index': input_index, 'comp': comp}
    except Exception as e:
        return {'error': f'Failed to disconnect: {e}'}


def copy_op(ext, source_path: str, dest_parent: str, new_name: Optional[str] = None) -> dict:
    """Copy an operator"""
    source = ext._resolve_op(source_path)
    dest = ext._resolve_op(dest_parent)

    if not source:
        return {'error': f'Source not found: {source_path}'}
    if not dest:
        return {'error': f'Destination parent not found: {dest_parent}'}
    if not hasattr(dest, 'copy'):
        return {'error': f'{dest_parent} is not a COMP'}

    try:
        new_op = dest.copy(source, name=new_name) if new_name else dest.copy(source)
        ext._find_non_overlapping_position(dest, new_op)
        docks_placed = ext._placeDockedOps(new_op)
        # Auto-externalize the COPY per the Autoexternalize preference. The
        # copied-op path clears externalization state inherited from the
        # source (tags + file refs) so the copy is externalized fresh at its
        # own path and never shares the source's files. Never breaks the copy.
        auto_tag = None
        try:
            auto_tag = op.Embody.ext.Embody.autoExternalizeCopiedOp(new_op)
        except Exception as e:
            ext._log(f'auto-externalize (copy) failed for {new_op.path}: {e}', 'WARNING')
        result = {
            'success': True,
            'source': source_path,
            'new_path': new_op.path,
            'new_name': new_op.name,
            'nodeX': new_op.nodeX,
            'nodeY': new_op.nodeY
        }
        if docks_placed:
            result['docks_placed'] = docks_placed
        if auto_tag:
            result['externalized'] = auto_tag
        return result
    except Exception as e:
        return {'error': f'Failed to copy: {e}'}


def set_dat_content(ext, op_path: str, text: Optional[str] = None,
                    rows: Optional[list] = None, clear: bool = False,
                    confirm_wipe: bool = False) -> dict:
    """Set DAT content from text or table rows.

    Two guardrails:
    1. No-content guard: refuses calls with no actionable content
       (text=None, rows=None, clear=False) -- caller passed nothing.
    2. Wipe guard: refuses calls that would leave the DAT empty
       (text='', rows=[], or clear=True without replacement content)
       unless confirm_wipe=True. Catches the common accident pattern
       where an agent sends empty content from a malformed call and
       silently destroys user content.

    Note: `clear=True` is redundant when `text` or `rows` is also
    provided -- the assignment already replaces the entire content.
    """
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}
    if target.family != 'DAT':
        return {'error': f'{op_path} is not a DAT (family: {target.family})'}

    # No-content guard: caller passed nothing actionable. This is the
    # same failure shape as a wipe (silent confused call returning
    # success) so we refuse it the same way.
    if text is None and rows is None and not clear:
        return {'error': (
            f'No content provided for {op_path}. Pass text=, rows=, '
            f'or clear=True with confirm_wipe=True. set_dat_content '
            f'is full-replace -- if you want to edit existing content, '
            f'call get_dat_content first to read it.'
        )}

    # Wipe detection -- check the *resulting* state, not just inputs.
    # `clear=True, text="hello"` is an atomic replace, NOT a wipe.
    if not confirm_wipe:
        wipe_reason = None
        if text == '':
            wipe_reason = "text=''"
        elif rows is not None and len(rows) == 0:
            wipe_reason = 'rows=[]'
        elif clear and text is None and rows is None:
            wipe_reason = 'clear=True with no replacement content'
        if wipe_reason is not None:
            return {'error': (
                f'Refusing to wipe DAT {op_path}: call would set '
                f'content to empty ({wipe_reason}). This is almost '
                f'always an accident -- set_dat_content is full-'
                f'replace, not incremental. Likely fix: call '
                f'get_dat_content first, edit the returned content, '
                f'then send the complete result. Only retry with '
                f'confirm_wipe=True if you have already verified the '
                f'DAT must become empty (e.g. resetting a FIFO log).'
            )}

    try:
        if clear:
            target.clear()

        if text is not None:
            target.text = text
        elif rows is not None:
            target.clear()
            for row in rows:
                target.appendRow(row)

        return {
            'success': True,
            'path': op_path,
            'numRows': target.numRows,
            'numCols': target.numCols,
        }
    except Exception as e:
        return {'error': f'Failed to set DAT content: {e}'}


def edit_dat_content(ext, op_path: str, old_string: str,
                     new_string: str, replace_all: bool = False,
                     confirm_wipe: bool = False) -> dict:
    """Surgical text edit on a DAT -- replaces old_string with
    new_string. Mirrors Claude Code's Edit tool: by default
    old_string must appear exactly once in the DAT's text.

    Token-efficient alternative to set_dat_content for partial
    edits: only the changed substring crosses the wire, not the
    whole DAT.

    Text-only. Tables should use set_dat_content(rows=...) -- string
    matching across cells is a different beast.

    Guardrails:
    - Refuse empty old_string (would match every position).
    - Refuse old_string == new_string (no-op).
    - Refuse non-text DATs (point caller at set_dat_content).
    - Wipe guard: if the resulting text is empty, require
      confirm_wipe=True (mirrors set_dat_content semantics).
    - Not-found error includes diagnostics so the caller can
      self-correct without a second get_dat_content round-trip.
    """
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}
    if target.family != 'DAT':
        return {'error': f'{op_path} is not a DAT (family: {target.family})'}
    if not target.isText:
        return {'error': (
            f'{op_path} is not a text DAT (isText=False). '
            f'edit_dat_content is text-only -- use set_dat_content '
            f'with rows= for table DATs.'
        )}

    if old_string == '':
        return {'error': (
            f'old_string is empty. edit_dat_content requires a '
            f'non-empty search string -- an empty string would '
            f'match every position in the DAT.'
        )}
    if old_string == new_string:
        return {'error': (
            f'old_string and new_string are identical -- this '
            f'would be a no-op. If you meant to verify content, '
            f'use get_dat_content instead.'
        )}

    current = target.text
    count = current.count(old_string)
    if count == 0:
        ci_match = old_string.lower() in current.lower()
        hint = (
            ' A case-insensitive search would have matched -- '
            'check the casing of old_string.'
        ) if ci_match else ''
        return {'error': (
            f'old_string not found in {op_path} '
            f'(DAT length: {len(current)} chars, '
            f'{target.numRows} rows).{hint} Call get_dat_content '
            f'to inspect current content.'
        )}
    if count > 1 and not replace_all:
        return {'error': (
            f'old_string appears {count} times in {op_path}; '
            f'edit_dat_content requires a unique match by default. '
            f'Either widen old_string with surrounding context to '
            f'make it unique, or pass replace_all=True to replace '
            f'every occurrence.'
        )}

    if replace_all:
        new_text = current.replace(old_string, new_string)
    else:
        new_text = current.replace(old_string, new_string, 1)

    if new_text == '' and not confirm_wipe:
        return {'error': (
            f'Refusing to wipe DAT {op_path}: this edit would '
            f'leave the DAT empty. Pass confirm_wipe=True if '
            f'this is intentional (e.g. resetting a FIFO log).'
        )}

    try:
        target.text = new_text
        return {
            'success': True,
            'path': op_path,
            'replacements': count if replace_all else 1,
            'numRows': target.numRows,
            'numCols': target.numCols,
        }
    except Exception as e:
        return {'error': f'Failed to edit DAT content: {e}'}


def set_op_flags(ext, op_path: str, bypass: Optional[bool] = None, lock: Optional[bool] = None,
                 display: Optional[bool] = None, render: Optional[bool] = None,
                 viewer: Optional[bool] = None, current: Optional[bool] = None,
                 expose: Optional[bool] = None, allowCooking: Optional[bool] = None,
                 selected: Optional[bool] = None, cloneImmune: Optional[bool] = None,
                 componentCloneImmune: Optional[bool] = None,
                 showCustomOnly: Optional[bool] = None,
                 showDocked: Optional[bool] = None,
                 export: Optional[bool] = None,
                 template: Optional[bool] = None,
                 compare: Optional[bool] = None,
                 pickable: Optional[bool] = None,
                 python: Optional[bool] = None) -> dict:
    """Set flags on an operator"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    try:
        if bypass is not None:
            target.bypass = bypass
        if lock is not None:
            target.lock = lock
        if display is not None:
            target.display = display
        if render is not None:
            target.render = render
        if viewer is not None:
            target.viewer = viewer
        if current is not None:
            target.current = current
        if expose is not None:
            target.expose = expose
        if selected is not None:
            target.selected = selected
        if allowCooking is not None and target.isCOMP:
            target.allowCooking = allowCooking
        # Authored flags TDXN round-trips. componentCloneImmune and pickable
        # are a COMP's, export a CHOP's or DAT's, template and compare a
        # SOP's or POP's. Probe rather than assume, and say so when a flag
        # cannot be set instead of dropping it silently (2026-09-04).
        unsupported = []
        for name, value in (('cloneImmune', cloneImmune),
                            ('componentCloneImmune', componentCloneImmune),
                            ('showCustomOnly', showCustomOnly),
                            ('showDocked', showDocked),
                            ('export', export), ('template', template),
                            ('compare', compare), ('pickable', pickable),
                            ('python', python)):
            if value is None:
                continue
            if not hasattr(target, name):
                unsupported.append(name)
                continue
            setattr(target, name, value)

        result = ext._get_op_flags(op_path)
        if unsupported and isinstance(result, dict):
            result['unsupported_flags'] = unsupported
        return result
    except Exception as e:
        return {'error': f'Failed to set flags: {e}'}


def set_op_position(ext, op_path: str, x: Optional[int] = None, y: Optional[int] = None,
                    width: Optional[int] = None, height: Optional[int] = None,
                    color: Optional[list] = None, comment: Optional[str] = None) -> dict:
    """Set operator position and visual properties"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    try:
        if x is not None:
            target.nodeX = x
        if y is not None:
            target.nodeY = y
        if width is not None:
            target.nodeWidth = width
        if height is not None:
            target.nodeHeight = height
        if color is not None:
            target.color = tuple(color)
        if comment is not None:
            target.comment = comment

        # Docked companions follow their host: re-hug them below the new
        # position so a repositioned GLSL TOP / callback host never leaves
        # its shader/callback/info DATs stranded at the old spot.
        docks_moved = 0
        if x is not None or y is not None:
            docks_moved = ext._placeDockedOps(target)

        result = ext._get_op_position(op_path)
        if docks_moved:
            result['docks_moved'] = docks_moved

        # Check for overlaps with siblings after repositioning
        if (x is not None or y is not None) and target.parent():
            MARGIN = 20
            overlaps = []
            own_dock_paths = {d.path for d in ext._sameNetworkDocks(target)}
            tx, ty, tw, th = target.nodeX, target.nodeY, target.nodeWidth, target.nodeHeight
            for sibling in target.parent().children:
                if sibling.path == target.path:
                    continue
                if sibling.path in own_dock_paths:
                    continue
                if sibling.type == 'annotate':
                    continue  # annotations enclose ops by design
                sx, sy, sw, sh = sibling.nodeX, sibling.nodeY, sibling.nodeWidth, sibling.nodeHeight
                if (tx < sx + sw + MARGIN and tx + tw + MARGIN > sx and
                        ty < sy + sh + MARGIN and ty + th + MARGIN > sy):
                    overlaps.append(sibling.name)
            if overlaps:
                result['overlap_warning'] = f'Overlaps with: {", ".join(overlaps)}. Reposition to avoid.'

        return result
    except Exception as e:
        return {'error': f'Failed to set position: {e}'}


def create_annotation(ext, parent_path: str, mode: str = "annotate",
                      text: str = "", title: str = "",
                      x: Optional[int] = None, y: Optional[int] = None,
                      width: Optional[int] = None, height: Optional[int] = None,
                      color: Optional[list] = None, opacity: Optional[float] = None,
                      name: Optional[str] = None) -> dict:
    """Create an annotation in the network editor."""
    parent = ext._resolve_op(parent_path)
    if not parent:
        return {'error': f'Parent not found: {parent_path}'}
    if not hasattr(parent, 'create'):
        return {'error': f'Cannot create annotations in {parent_path} (not a COMP)'}

    valid_modes = ('comment', 'networkbox', 'annotate')
    if mode not in valid_modes:
        return {'error': f'Invalid mode: {mode}. Use: {", ".join(valid_modes)}'}

    try:
        # never create(): see envoy_layout.new_annotation
        ann = mod.envoy_layout.new_annotation(parent, name)

        # Match TD UI behavior: UI-drawn annotations are utility=True, and
        # Embody's TDXN import applies the same convention on every annotation
        # it (re)creates. A NON-utility annotation is an ordinary COMP
        # subtree -- visible to .children and every default findChildren --
        # which is exactly what let externalization sweeps tag its internal
        # widget ops as bogus per-op boundaries (TDXN annotation
        # double-serialization bug). All Envoy op-path tools resolve utility
        # ops via resolve_op, so nothing is lost by hiding it.
        ann.utility = True

        # Set mode first (affects default sizing/appearance)
        ann.par.Mode = mode

        # Set body text
        if text:
            ann.par.Bodytext = text

        # Set title text
        if title:
            ann.par.Titletext = title

        # Apply readable default sizes when not specified
        if width is None and height is None:
            # Estimate height from text line count
            lines = text.count('\n') + 1 if text else 1
            ann.nodeWidth = 400
            ann.nodeHeight = max(200, 60 + lines * 22)

        # Set position
        if x is not None:
            ann.nodeX = x
        if y is not None:
            ann.nodeY = y

        # Set explicit size (overrides defaults above)
        if width is not None:
            ann.nodeWidth = width
        if height is not None:
            ann.nodeHeight = height

        # Set background color
        if color is not None:
            ann.par.Backcolorr = color[0]
            ann.par.Backcolorg = color[1]
            ann.par.Backcolorb = color[2]

        # Set opacity
        if opacity is not None:
            ann.par.Opacity = opacity

        return {
            'success': True,
            'path': ann.path,
            'name': ann.name,
            'mode': mode,
            'nodeX': ann.nodeX,
            'nodeY': ann.nodeY,
            'nodeWidth': ann.nodeWidth,
            'nodeHeight': ann.nodeHeight,
        }
    except Exception as e:
        return {'error': f'Failed to create annotation: {e}'}


def set_annotation(ext, op_path: str, text: Optional[str] = None, title: Optional[str] = None,
                   color: Optional[list] = None, opacity: Optional[float] = None,
                   width: Optional[int] = None, height: Optional[int] = None,
                   x: Optional[int] = None, y: Optional[int] = None) -> dict:
    """Modify an existing annotation."""
    target = ext._resolve_annotation(op_path)
    if not target:
        return {'error': f'Annotation not found: {op_path}'}
    if target.type != 'annotate':
        return {'error': f'{op_path} is not an annotation (type: {target.type})'}

    try:
        if text is not None:
            target.par.Bodytext = text
        if title is not None:
            target.par.Titletext = title
        if color is not None:
            target.par.Backcolorr = color[0]
            target.par.Backcolorg = color[1]
            target.par.Backcolorb = color[2]
        if opacity is not None:
            target.par.Opacity = opacity
        if width is not None:
            target.nodeWidth = width
        if height is not None:
            target.nodeHeight = height
        if x is not None:
            target.nodeX = x
        if y is not None:
            target.nodeY = y

        return {
            'success': True,
            'path': op_path,
            'mode': target.par.Mode.eval(),
            'body_text': target.par.Bodytext.eval(),
            'title_text': target.par.Titletext.eval(),
            'nodeX': target.nodeX,
            'nodeY': target.nodeY,
            'nodeWidth': target.nodeWidth,
            'nodeHeight': target.nodeHeight,
            'opacity': target.par.Opacity.eval(),
        }
    except Exception as e:
        return {'error': f'Failed to set annotation: {e}'}


def rename_op(ext, op_path: str, new_name: str) -> dict:
    """Rename an operator"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    try:
        old_name = target.name
        target.name = new_name
        return {
            'success': True,
            'old_name': old_name,
            'new_name': target.name,
            'new_path': target.path,
        }
    except Exception as e:
        return {'error': f'Failed to rename: {e}'}


def cook_op(ext, op_path: str, force: bool = True,
            recurse: bool = False) -> dict:
    """Cook an operator"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    try:
        target.cook(force=force, recurse=recurse)
        return {
            'success': True,
            'path': op_path,
            'cookFrame': target.cookFrame,
        }
    except Exception as e:
        return {'error': f'Failed to cook: {e}'}


def externalize_op(ext, op_path: str, tag_type: Optional[str] = None) -> dict:
    """Tag an operator for Embody externalization and write it to disk"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    # Annotations are never externalized per-op: the annotateCOMP round-trips
    # through the parent TDXN COMP's semantic annotations: section, and its
    # internal widget ops are TD-managed stock content. Tagging either one
    # creates bogus boundaries whose reconstruction guts the widget.
    if target.family == 'COMP' and target.type == 'annotate':
        return {'error': f'{op_path} is an annotation. Annotations are '
                         f'captured semantically in the parent TDXN COMP\'s '
                         f'annotations: section -- edit via set_annotation; '
                         f'they are not externalizable per-op.'}
    if op.Embody.ext.Embody._isInsideAnnotate(target):
        return {'error': f'{op_path} is inside an annotation widget. '
                         f'Annotate internals are TD-managed stock content '
                         f'and are never externalized.'}

    # Update() returns at once while Embody is Disabled or in Perform Mode,
    # so the tag would land and nothing be written: refuse before tagging.
    # A project set up by embody_bootstrap stayed Disabled and this tool
    # answered success with file '' (issue #194). The codes ride on the
    # envelope, so no recovery-hint rule has to match the wording.
    if str(op.Embody.par.Status.eval()) == 'Disabled':
        return {'error': f'{op_path}: Embody is disabled, so nothing would be '
                         f'written and nothing was tagged. Enable it with the '
                         f'Enable / Update button on the Embody COMP '
                         f'(execute_python: op.Embody.par.Update.pulse()), '
                         f'then call externalize_op again.',
                'error_code': 'envoy.embody.disabled'}
    if op.Embody.ext.Embody._performMode:
        return {'error': f'{op_path}: Embody is in Perform Mode, which pauses '
                         f'externalization, so nothing would be written and '
                         f'nothing was tagged. Turn Perform Mode off on the '
                         f'Embody COMP, then call externalize_op again.',
                'error_code': 'envoy.embody.perform_mode'}

    try:
        # Determine tag based on operator type if not specified
        if not tag_type:
            if target.family == 'COMP':
                tag_type = 'tox'
            elif target.family == 'DAT':
                tag_type = op.Embody.ext.Embody._inferDATTagValue(target)
            else:
                return {'error': f'Cannot externalize {target.family} operators'}

        # The TDXN boundary tag has two accepted spellings (the configured
        # 'tdxn' and the legacy 'tdn' it replaced in 6.2.30). Normalize onto
        # the configured value BEFORE tagging, or a caller passing the other
        # one tags the COMP with a string the report branch below does not
        # recognize -- success with an empty 'file'.
        tdxn_tag = op.Embody.par.Tdxntag.eval()
        if tag_type in op.Embody.ext.Embody._tdxnTags():
            tag_type = tdxn_tag
        refusal = op.Embody.ext.Embody._tagRefusal(target, tag_type)
        if refusal:
            return {'error': f'{op_path}: not tagged {tag_type!r}: {refusal}.'}

        # The tagger REFUSES unknown values -- an unchecked return reported
        # success while nothing was tagged. MCP never raises the locked-
        # content modal: its WARNING rides back in _logs (issue #108).
        was_tox = op.Embody.par.Toxtag.eval() in target.tags
        with op.Embody.ext.TDXN.suppressLockedDialogs():
            tagged = op.Embody.ext.Embody.applyTagToOperator(target, tag_type)
            if tagged:
                op.Embody.Update()
        if (tag_type == tdxn_tag and target.family == 'COMP'
                and tag_type not in target.tags):
            # Past _tagRefusal a TDXN tag is only ever missing because the
            # export failed and rolled back (_handleTDXNAddition): on the
            # tagger's call, or in the sweep for a COMP tagged by hand.
            kept_tox = (' It is still externalized as TOX.'
                        if was_tox else '')
            return {'error': f'{op_path}: the TDXN export failed, so the tag '
                             f'was rolled back and no file was written for '
                             f'it. The cause is the "TDXN export failed" '
                             f'line in _logs (or get_logs); fix it and call '
                             f'externalize_op again'
                             + op.Embody.ext.Embody._keptTaggedChildrenNote(
                                 target) + '.' + kept_tox,
                    'error_code': 'envoy.embody.export_failed'}
        if not tagged:
            return {'error': f'{op_path}: tag_type {tag_type!r} was rejected. '
                             f'COMPs accept "tox" or {tdxn_tag!r} (the TDXN '
                             f'strategy tag, legacy "tdn" also accepted); '
                             f'DATs accept a source type such as "py". '
                             f'Nothing was tagged.'}

        # Report the file actually written for the strategy: TDXN comps track
        # their .tdxn in the externalizations table (externaltox would report
        # a stale/wrong .tox -- the tox par plays no role in TDXN strategy).
        if target.family == 'DAT':
            file_path = target.par.file.eval()
        elif tag_type == tdxn_tag:
            file_path = (op.Embody.ext.Embody._getStrategyFilePath(
                target.path, 'tdn')
                or target.fetch('_tdn_rel_path', '', search=False))
        else:
            file_path = target.par.externaltox.eval()
        saved = op.Embody.ext.Embody._projectSavedOnDisk()
        # A saved project that ends with no file wrote nothing: never success.
        if saved and not file_path:
            return {'error': f'{op_path}: tagged {tag_type!r}, but the sweep '
                             f'wrote no file for it. Read the Embody log with '
                             f'get_logs, fix the cause, then call '
                             f'save_externalization or externalize_op again.',
                    'error_code': 'envoy.embody.not_written'}
        result = {
            'success': True,
            'path': op_path,
            'tag': tag_type,
            'file': file_path
        }
        # On a never-saved project the tag applied but the disk write was
        # deferred by the save gate -- tell the caller instead of handing
        # back success with an empty file path.
        if not saved:
            result['deferred'] = True
            result['note'] = ('Project not saved yet: the tag is applied '
                              'and the file will be written by the first '
                              'sweep after the project is saved.')
        return result
    except Exception as e:
        return {'error': f'Failed to tag: {e}'}


def remove_externalization_tag(ext, op_path: str,
                               delete_file: bool = False) -> dict:
    """Remove Embody externalization tracking and clean up.

    Routes through Embody's own removal handlers rather than stripping
    tags raw: the Update sweep deliberately EXCLUDES TDXN comps from
    subtraction detection (their lifecycle belongs to RemoveTDXNEntry),
    so a raw tag-strip + Update left the table row and the
    _tdn_rel_path breadcrumb behind -- a ghost row that Refresh kept
    resurrecting.
    """
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    def _tracked_rows(embody_ext, path):
        """Registry rows tracking `path` or a descendant, by identity.

        Identity, not a numRows delta: this project supports concurrent AI
        sessions, and a peer's unrelated table write between two count
        snapshots would silently corrupt a delta.

        Never raises: this is called AFTER the removal has already run, so
        an exception here would turn a SUCCESSFUL destructive operation
        into an {'error': ...} response and invite the caller to retry
        completed work. Cells are read through _cellVal (issue #21's
        safe accessor), not raw `.val`.
        """
        try:
            table = embody_ext.Externalizations
            if not table or table.numRows < 2:
                return []
            prefix = path + '/'
            out = []
            for i in range(1, table.numRows):
                p = embody_ext._cellVal(i, 'path')
                if p == path or p.startswith(prefix):
                    out.append(p)
            return out
        except Exception:
            return []

    try:
        embody = op.Embody.ext.Embody
        removed = [tag for tag in embody.getTags()
                   if target.tags and tag in target.tags]
        is_tdxn = (op.Embody.par.Tdxntag.eval() in removed
                  or bool(embody._getStrategyFilePath(target.path, 'tdn')))
        rows_before = _tracked_rows(embody, target.path)

        if is_tdxn:
            # Strips tags, drops the row + _tdn_rel_path breadcrumb,
            # resets color (issue #48).
            embody.removeTDXNEntry(target.path, delete_file=delete_file)
        elif removed:
            rel_fp = embody.getExternalPath(target)
            embody.removeListerRow(target.path, rel_fp,
                                   delete_file=delete_file)
        # No tags and no TDXN row: nothing tracked -- report success with
        # an empty removal list (previous behavior, kept for callers that
        # untag defensively).

        rows_after = _tracked_rows(embody, target.path)
        # Multiset difference, NOT `p not in rows_after`. Duplicate-path
        # rows are a supported state; a membership test would see the path
        # still present and drop BOTH occurrences, reporting removed_rows
        # as [] after genuinely dropping a row -- exactly the "did anything
        # happen?" ambiguity these keys exist to remove.
        remaining = list(rows_after)
        removed_rows = []
        for p in rows_before:
            if p in remaining:
                remaining.remove(p)
            else:
                removed_rows.append(p)

        # removed_tags alone cannot tell "nothing happened" from "the row
        # went but there was no tag to strip" -- the shape a pre-guard
        # annotation artifact has. Report the two effects separately.
        if removed_rows and removed:
            summary = (f'removed {len(removed_rows)} registry row(s) and '
                       f'{len(removed)} tag(s)')
        elif removed_rows:
            summary = (f'removed {len(removed_rows)} registry row(s); the '
                       f'operator carried no externalization tag')
        elif removed:
            summary = (f'removed {len(removed)} tag(s); no registry row was '
                       f'tracking this operator')
        else:
            summary = 'nothing was tracked for this operator -- no change'

        return {
            'success': True,
            'path': op_path,
            'removed_tags': removed,
            'removed_rows': removed_rows,
            'removed_anything': bool(removed or removed_rows),
            'summary': summary,
            # Deletion is best-effort: RemoveListerRow's safety checks
            # (clones, files still referenced elsewhere) can keep the file.
            'file_delete_requested': bool(delete_file and (is_tdxn or removed))
        }
    except Exception as e:
        return {'error': f'Failed to remove tag: {e}'}


def save_externalization(ext, op_path: str) -> dict:
    """Force save an externalized operator"""
    target = ext._resolve_op(op_path)
    if not target:
        return {'error': f'Operator not found: {op_path}'}

    try:
        if target.family == 'COMP':
            strategy = op.Embody.ext.Embody._getCompStrategy(target)
            if strategy == 'tdn':
                # Log-only locked-content warning from MCP (issue #108).
                with op.Embody.ext.TDXN.suppressLockedDialogs():
                    written = op.Embody.ext.Embody.saveTDXN(op_path)
            else:
                written = op.Embody.Save(op_path)
            if not written:
                # Never report a refusal or failure as a save (review):
                # the empty-overwrite guard is the common refusal -- an
                # operator-empty COMP over a non-empty file on disk.
                return {'error': f'Save refused or failed for {op_path} '
                                 f'-- see the Embody log. (An EMPTY COMP '
                                 f'never auto-overwrites a non-empty '
                                 f'file; untrack it or delete the file '
                                 f'if the empty state is intended.)'}
        elif target.family == 'DAT':
            if hasattr(target.par, 'syncfile') and target.par.syncfile.eval():
                return {
                    'success': True,
                    'path': op_path,
                    'note': 'DAT is file-synced automatically by TouchDesigner'
                }
            else:
                return {'error': f'DAT at {op_path} does not have file sync enabled -- not externalized'}
        else:
            return {'error': f'Operator family "{target.family}" is not supported for save_externalization'}

        return {'success': True, 'path': op_path}
    except Exception as e:
        return {'error': f'Failed to save: {e}'}


def create_extension(ext, parent_path: str, class_name: str,
                     name: Optional[str] = None, code: Optional[str] = None,
                     promote: bool = True, ext_name: Optional[str] = None,
                     ext_index: Optional[int] = None,
                     existing_comp: bool = False,
                     parent_shortcut: Optional[str] = None) -> dict:
    """Create a TD extension: COMP + text DAT + extension wiring"""

    # Validate class_name
    if not class_name.isidentifier():
        return {'error': f'class_name must be a valid Python identifier, got: {class_name}'}
    # A parent shortcut is dereferenced as parent.<Name>, so it must be an
    # identifier too -- 'my feature' would be written verbatim and resolve nowhere.
    if parent_shortcut is not None and not str(parent_shortcut).isidentifier():
        return {'error': 'parent_shortcut must be a valid Python identifier '
                         f'(it is reached as parent.<Name>), got: {parent_shortcut!r}'}

    # Resolve or create the target COMP
    created_comp = False
    if existing_comp:
        comp = ext._resolve_op(parent_path)
        if not comp:
            return {'error': f'Operator not found: {parent_path}'}
        if not comp.isCOMP:
            return {'error': f'{parent_path} is not a COMP'}
    else:
        parent_op = ext._resolve_op(parent_path)
        if not parent_op:
            return {'error': f'Parent not found: {parent_path}'}
        if not hasattr(parent_op, 'create'):
            return {'error': f'Cannot create children in {parent_path} (not a COMP)'}
        comp_name = name or class_name
        try:
            comp = parent_op.create('baseCOMP', comp_name)
            ext._find_non_overlapping_position(parent_op, comp)
            created_comp = True
        except Exception as e:
            return {'error': f'Failed to create COMP: {e}'}

    # Find extension slot
    if ext_index is not None:
        if not (0 <= ext_index <= 3):
            if created_comp:
                comp.destroy()
            return {'error': f'ext_index must be 0-3, got {ext_index}'}
        existing_val = getattr(comp.par, f'ext{ext_index}object').eval()
        if existing_val:
            if created_comp:
                comp.destroy()
            return {'error': f'Extension slot {ext_index} is already in use (set to: {existing_val})'}
    else:
        ext_index = None
        for i in range(4):
            if not getattr(comp.par, f'ext{i}object').eval():
                ext_index = i
                break
        if ext_index is None:
            if created_comp:
                comp.destroy()
            return {'error': f'All 4 extension slots are occupied on {comp.path}'}

    # Check for name collision inside the COMP
    existing_dat = comp.op(class_name)
    if existing_dat:
        if created_comp:
            comp.destroy()
        return {'error': f"An operator named '{class_name}' already exists in {comp.path}"}

    # Create text DAT
    try:
        text_dat = comp.create('textDAT', class_name)
    except Exception as e:
        if created_comp:
            comp.destroy()
        return {'error': f'Failed to create text DAT: {e}'}
    text_dat.par.language = 'python'  # see create_op

    # Write extension code
    if code:
        text_dat.text = code
    else:
        # Skeleton follows the three tiers in td-python.md: only UpperCamelCase
        # is promoted to the COMP, so the lifecycle hooks are lowerCamel (tier 2)
        # and reached through .ext -- promoting a frame hook is a design flaw.
        # Typed (td-python.md, Type Hints): COMP is a real name inside TD, and
        # the hooks return nothing. The hint is the soft check a checker reads;
        # asType(checkType=True) is the runtime half.
        text_dat.text = (
            f'class {class_name}:\n'
            f'    """TODO: one line on what this component does."""\n'
            f'\n'
            f'    def __init__(self, ownerComp: COMP) -> None:\n'
            f'        self.ownerComp = ownerComp\n'
            f'\n'
            f'    def onDestroyTD(self) -> None:\n'
            f'        """Teardown of the OLD instance before TD reinitializes."""\n'
            f'        pass\n'
            f'\n'
            f'    def onInitTD(self) -> None:\n'
            f'        """End of the frame after init; the network is cooked."""\n'
            f'        pass\n'
        )

    # Set extension parameters
    effective_ext_name = ext_name or class_name
    try:
        getattr(comp.par, f'ext{ext_index}object').val = (
            f"op('./{class_name}').module.{class_name}(me)"
        )
        getattr(comp.par, f'ext{ext_index}name').val = effective_ext_name
        getattr(comp.par, f'ext{ext_index}promote').val = promote
    except Exception as e:
        if created_comp:
            comp.destroy()
        else:
            text_dat.destroy()
        return {'error': f'Failed to set extension parameters: {e}'}

    shortcut_warning = None
    # Optional parent shortcut. Without one, descendants have no
    # parent.<Name> to reach the COMP by and fall back to parent() chains,
    # which encode nesting depth (issue #94). Never overwrite an existing
    # shortcut -- that would silently re-point references already in use.
    if parent_shortcut:
        try:
            current = str(comp.par.parentshortcut.eval()).strip()
            if current and current != parent_shortcut:
                shortcut_warning = (f'parent_shortcut not set: {comp.path} already '
                                f'declares "{current}"')
            else:
                comp.par.parentshortcut = parent_shortcut
        except Exception as e:
            shortcut_warning = f'parent_shortcut could not be set: {e}'

    # Initialize the extension
    init_warning = None
    try:
        comp.initializeExtensions(ext_index)
    except Exception as e:
        init_warning = f'Extension created but initialization failed: {e}. Check the code for errors.'

    # Ensure viewer flag stays off (initializeExtensions can activate it)
    comp.viewer = False

    # Auto-externalize per the Autoexternalize preference. Externalize the
    # host COMP only if WE created it (COMP -> TDXN; the code DAT is then
    # captured inside it). The code DAT is always a fresh op: under 'dats'
    # (COMP not externalized) it becomes its own .py; under 'comps'/'both'
    # the COMP's TDXN already captures it, so its own call boundary-skips.
    auto_ext = {}
    try:
        emb = op.Embody.ext.Embody
        if created_comp:
            t = emb.autoExternalizeNewOp(comp)
            if t:
                auto_ext['comp'] = t
        t = emb.autoExternalizeNewOp(text_dat)
        if t:
            auto_ext['dat'] = t
    except Exception as e:
        ext._log(f'auto-externalize (extension) failed for {comp.path}: {e}', 'WARNING')

    result = {
        'success': True,
        'comp_path': comp.path,
        'comp_name': comp.name,
        'dat_path': text_dat.path,
        'class_name': class_name,
        'ext_index': ext_index,
        'ext_name': effective_ext_name,
        'promote': promote,
        'created_comp': created_comp,
    }
    if auto_ext:
        result['externalized'] = auto_ext

    # Both, never one or the other: an init failure must not hide a refused
    # shortcut (the silent-refusal shape issue #94 exists to remove).
    warnings = [w for w in (init_warning, shortcut_warning) if w]
    if warnings:
        result['warning'] = ' | '.join(warnings)

    return result


def import_network(ext, target_path, tdn, clear_first=False,
                   restore_tdxn_shells=True):
    """Delegate to TDXN extension for network import.

    restore_tdxn_shells=True (default) fills nested externalized-TDXN
    children from their own .tdn files in the same import, recursively
    -- one import of a deeply nested boundary therefore fans out into
    one ImportNetwork per nested tracked COMP (correctness over speed:
    an empty shell's stale fingerprint is the empty-overwrite data-loss
    vector). Pass False only when the caller re-imports every nested
    COMP itself. The result's 'restored_tdn_shells' lists what was
    rebuilt from disk -- unsaved live edits inside those children were
    replaced by the disk copies.
    """
    if not getattr(ext.ownerComp.ext, 'TDXN', None):
        return {'error': 'TDXN extension not loaded on Embody COMP'}
    return ext.ownerComp.ext.TDXN.ImportNetwork(
        target_path=target_path,
        tdn=tdn,
        clear_first=clear_first,
        restore_tdxn_shells=restore_tdxn_shells,
    )


# about 18 ms an operator (measured 2025.33230): 1000 stays well inside the
# 30 s operation timeout, on the main thread the whole time
_VERIFY_MAX_OPS = 1000


def verify_roundtrip(ext, op_path: str) -> dict:
    """Export a COMP and rebuild it in a throwaway -- see
    TDXNExt.VerifyRoundTrip. Refuses past _VERIFY_MAX_OPS operators."""
    comp = ext._resolve_op(op_path)
    if comp is None or not comp.isCOMP:
        return {'error': f'Not a COMP: {op_path}'}
    count = len(comp.findChildren(includeUtility=True))
    if count > _VERIFY_MAX_OPS:
        return {'error': (
            f'{comp.path} holds {count} operators; verify_roundtrip takes '
            f'at most {_VERIFY_MAX_OPS} in one call. Verify its COMPs one '
            f'at a time.')}
    return ext.ownerComp.ext.TDXN.VerifyRoundTrip(comp.path)
