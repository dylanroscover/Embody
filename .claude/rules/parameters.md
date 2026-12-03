# Parameter Rules

## Designing custom parameters

Creating or designing custom parameters: load `/parameter-design` FIRST. Code owns the schema, the user owns the value: every creation path is get-or-create, because extensions reinitialize on every source save and a blind `append*()` (its `replace=True` default) destroys a same-named par the user had set; never `Par.destroy()` on a style mismatch, it takes the value, expressions and exports with it. Route parameter callbacks through ONE dispatcher (`_on<Par>ValueChange(par, prev)` / `_on<Par>Pulse(par)` found by `getattr`), not one promoted method per parameter. A custom parameter is one of three state mechanisms, chosen by lifetime: it survives everything; `storage` survives an extension reinit but not a tox reload, and through a TDXN rebuild only on the rebuilt COMP itself (operators inside it get back what the `.tdxn` holds); a `tdu.Dependency` on `self` dies with every reinit (`/parameter-design`, Parameter, Storage, or Dependency?).

## Reading and writing values

- `.eval()` for the current runtime value; `.val` is the constant-mode value only.
- Setting `.val` silently switches the mode to CONSTANT and destroys an active expression; assign (`par.tx = 5`) only when you mean constant mode.
- Toggles take `0`/`1`, not `"True"`/`"False"` (`set_parameter` with `value="1"`).
- TD parameters stay TD objects: convert with `int()`, `float()`, `str()` before handing them to standard Python.
- Menu values are the lowercase token (`ortho`, `deg`, `aa8`); `set_parameter` rejects a wrong one and names the valid ones, and `describe_op_type` lists them before you guess.

## OP-reference values

Parameters that reference operators (Camera, Geometry, Lights, TOP, CHOP, SOP, DAT, MAT) follow the same rule as code: never an absolute path. A sibling is its name (`cam`), a child is `./render1`, one level up is `../shared/lut`. Anything that needs a shortcut goes in expression mode: `parent.Scene.op('cam')`, `op.Assets.op('texture1')` (with `set_parameter`, pass `expr=`). An OP-reference value is a path string and does not follow a rename of its target; sweep them after renames (`td-python.md`).
