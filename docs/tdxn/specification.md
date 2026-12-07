# TDXN Specification

**Version 2.2**

TDXN is the substrate that makes "create at the speed of thought" possible. It's the format your AI agent reads to understand what's on the screen, the format that lets you compare two attempts side by side, and the format a network rebuilds itself from on the next project open. Without it, AI-driven TouchDesigner work is one-directional — you generate, and you're stuck with what you got. With it, every step of the loop — generate, compare, revert, branch — runs at the speed of typing.

TDXN (TouchDesigner eXternal Network) is a YAML-based file format for representing TouchDesigner operator networks as human-readable, diffable text. It stores only non-default properties, keeping files minimal.

- File extension: `.tdxn`
- MIME type: `application/yaml`
- Encoding: UTF-8
- Schema: [`tdxn.schema.yaml`](../tdxn.schema.yaml) — validates the parsed structure.

---

## Document Structure

A `.tdxn` file is a YAML document with the following top-level fields:

```yaml
format: tdxn
version: '2.2'
build: 1
generator: Embody/6.0.4
td_build: '2025.32050'
network_path: /
type: containerCOMP
options:
  include_dat_content: true
  include_storage: true
type_defaults: { ... }
par_templates: { ... }
custom_pars: { ... }
parameters: { ... }
sequences: { ... }
flags: [ ... ]
color: [0.3, 0.5, 0.9]
tags: [tdxn]
comment: Main UI container
storage: { ... }
operators: [ ... ]
annotations: [ ... ]
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `format` | string | Yes | `"tdxn"` as of Embody 6.1; `"tdn"` in files written by 6.0 and earlier, and by any older Embody that re-exports one. Both are permanently valid on read. |
| `version` | string | Yes | Format version. Currently `2.2`. See [Back-compatibility](#back-compatibility) for how older versions are read. |
| `build` | integer | No | Embody build number for the exported COMP. Incremented each time the network is saved via Embody. Useful for version tracking and git diffs. **Omitted entirely** when the COMP has no build tracking (an untracked or portable network — no externalizations-table row and no `Build` parameter). Older files may carry an explicit `build: null`; readers still accept it. Whether `build` is written also decides the provenance fields: a tracked file carries `build` and omits `source_file` / `exported_at`; an untracked one carries those two instead. |
| `generator` | string | Yes | Tool that produced the file (e.g., `"Embody/6.0.4"`). |
| `td_build` | string | Yes | TouchDesigner version and build number (e.g., `"2025.32050"`). |
| `source_file` | string | No | Basename of the `.toe` project file the COMP was exported from (e.g., `"MyProject.toe"`). Informational provenance only; not used on import. Written only when the export has no `build`; exports of tracked COMPs no longer record it. Older files may carry it either way. |
| `exported_at` | string | No | ISO 8601 UTC timestamp of export (e.g., `"2025-02-19T12:34:56Z"`). Written only when the export has no `build`; for a tracked COMP the export time lives in the `externalizations.tsv` `timestamp` column and git history. Older files may carry it either way. |
| `network_path` | string | Yes | The COMP path represented by this file (e.g., `"/"` for the entire project). On paste/import as a *new* COMP, its basename names the new COMP (e.g., `"/specimen_lab/noise_terrain"` -> `noise_terrain`), sanitized via `tdu.validName`, collisions uniquified. |
| `type` | string | No | TouchDesigner operator type of the target COMP (e.g., `"baseCOMP"`, `"containerCOMP"`, `"geometryCOMP"`). Added in v1.1. Makes the file self-describing for portable import into other projects. On import, a mismatch between this field and the destination COMP's type triggers a warning. |
| `options` | object | Yes | Export settings used when generating this file. |
| `options.include_dat_content` | boolean | Yes | Whether DAT text/table content was included in the export. |
| `options.include_storage` | boolean | No | Whether operator storage entries were included in the export. Absent means `true` (included). Added in v1.2. Can be toggled per-COMP via the `embed_storage_in_tdn` storage key. |
| `type_defaults` | object | No | Per-type shared properties (parameters, flags, size, color, tags). See [Type Defaults](#type-defaults). |
| `par_templates` | object | No | Reusable custom parameter page definitions. See [Parameter Templates](#parameter-templates). |
| `custom_pars` | object | No | Target COMP's own custom parameter definitions and values. Same format as operator-level [`custom_pars`](#custom-parameters). Only present if the target COMP has custom parameters. |
| `parameters` | object | No | Target COMP's own non-default built-in parameter values. Same format as operator-level [`parameters`](#built-in-parameters). Only present if the target COMP has non-default built-in parameters. |
| `read_only` | `true` or array | No | Target COMP's own built-in parameter locks. Same format as operator-level [`read_only`](#read-only-parameters). |
| `sequences` | object | No | Target COMP's own built-in/custom parameter sequences with non-default block counts or values. Same format as operator-level [`sequences`](#built-in-parameter-sequences). Added in v1.3. |
| `flags` | array | No | Target COMP's own non-default [flags](#flags). Same format as operator-level flags. Added in v1.1. |
| `color` | `[r, g, b]` | No | Target COMP's node color, if different from the color TouchDesigner gives its operator type at creation. RGB floats 0.0–1.0, rounded to 4 decimal places. Added in v1.1. On import with `clear_first` an absent `color` sets the COMP back to that creation color, unless the COMP carries a TOX or TDXN tag (the tag colors it) or the document has no root `type`; a merge leaves the COMP's color alone. |
| `tags` | array of strings | No | Target COMP's tags, if any. Added in v1.1. |
| `comment` | string | No | Target COMP's node comment, if non-empty. Added in v1.1. |
| `storage` | object | No | Target COMP's persistent [storage entries](#operator-storage). Same format as operator-level storage. Added in v1.1. |
| `operators` | array | Yes | Array of [operator objects](#operator-object). |
| `annotations` | array | No | Array of [annotation objects](#annotations). Only present if the root COMP contains annotations. |

---

## Operator Object

Each entry in the `operators` array (and in nested `children` arrays) is an operator object:

```yaml
- name: noise1
  type: noiseTOP
  position: [200, -100]
  size: [300, 150]
  color: [0.2, 0.6, 0.9]
  comment: Primary noise source
  tags: [audio, generator]
  parameters: { ... }
  custom_pars: { ... }
  flags: [ ... ]
  storage: { ... }
  startup_storage: { ... }
  inputs: [ ... ]
  comp_inputs: [ ... ]
  dat_content: ...
  dat_content_format: text
  children: [ ... ]
  palette_clone: true
```

### Field Reference

| Field | Type | Required | Condition for inclusion |
|-------|------|----------|------------------------|
| `name` | string | Yes | Always included. The operator's name. |
| `type` | string | Yes | Always included. TouchDesigner operator type (e.g., `"baseCOMP"`, `"noiseTOP"`, `"textDAT"`, `"waveCHOP"`). |
| `position` | `[x, y]` | No | Omitted when `[0, 0]` (default). Included only for operators not at the origin. |
| `size` | `[width, height]` | No | Omitted only when the tile is `[200, 100]` and TouchDesigner creates this operator type at that size. A tile resized to `[200, 100]` on a type created at another size is written. |
| `color` | `[r, g, b]` | No | Only if different from the color TouchDesigner gives this operator type at creation, compared in 4 decimals. That color varies by type and build, so there is no fixed default: absent means "keep the creation color". RGB values are floats from 0.0 to 1.0, rounded to 4 decimal places. |
| `comment` | string | No | Only if non-empty. Annotation text on the node. |
| `tags` | array of strings | No | Only if the operator has tags. |
| `dock` | string | No | Only if the operator is docked to another operator. Sibling name or full path. |
| `parameters` | object | No | Only if there are non-default [built-in parameters](#built-in-parameters) (after [type_defaults](#type-defaults) are factored out). |
| `read_only` | `true` or array | No | Only if a built-in parameter's lock differs from the one TouchDesigner creates it with. See [Read-Only Parameters](#read-only-parameters). |
| `custom_pars` | object | No | Only if the operator has [custom parameters](#custom-parameters). Dict keyed by page name. |
| `flags` | array | No | Only if any [flags](#flags) differ from their defaults. |
| `storage` | object | No | Only if the operator has non-transient [storage entries](#operator-storage). Dict of key-value pairs. |
| `panel` | object | No | A Field COMP's text, `{field: <text>}`, only where its `string` table does not carry it: a field with no table, or one whose first cook rewrites the text (a float field turns `0.00` into `0.0`). A `.tox` keeps that text in the panel and no parameter holds it. Set in phase 6c. *Embody v6.3.16.* |
| `startup_storage` | object | No | **Import-only.** Restored via `storeStartupValue()` on import; TouchDesigner exposes no read-back accessor for the startup dictionary, so the exporter never writes this field. |
| `inputs` | array | No | Only if the operator has [operator-level connections](#operator-connections). |
| `comp_inputs` | array | No | Only if the operator has [COMP-level connections](#comp-connections). COMPs only. |
| `dat_content` | string or array | No | Only for editable DAT-family operators when `include_dat_content` is `true`, the DAT is inside an `animationCOMP`, or its content is saved nowhere else on disk; never for a DAT tagged `tdxn_exclude:dat_content`. See [DAT Content](#dat-content). |
| `dat_content_format` | string | No | `"text"` or `"table"`. Present whenever `dat_content` is present. |
| `dat_read_only` | boolean | No | `true` for a DAT whose content is read-only (TD auto-generates it and rejects writes on import). Written in place of `dat_content`. See [DAT Content](#dat-content). |
| `children` | array | No | COMPs only (excluding palette and sibling-clone black boxes, `tdn_ref`/`tox_ref` entries and COMPs past `max_depth`). Nested operator objects; an empty array is a statement that the COMP holds nothing. See [Children and Hierarchy](#children-and-hierarchy). |
| `annotations` | array | No | Only for COMPs with [annotations](#annotations). Contains annotation objects. |
| `palette_clone` | boolean | No | `true` if this COMP is cloned from the TouchDesigner palette (`/sys/`). When set, children are not exported (TD recreates them from the clone source). |
| `sequences` | object | No | Only if the operator has built-in parameter sequences with non-default block counts or values. See [Built-in Parameter Sequences](#built-in-parameter-sequences). *Added in v1.3.* |
| `tdn_ref` | string | No | Only for COMPs with their own TDXN externalization. Relative file path to the child's `.tdxn` file. Mutually exclusive with `children`; the entry also carries no `custom_pars`. See [COMP References](#comp-references-tdn_ref). *Added in v1.2.* |
| `tox_ref` | string | No | Only for COMPs with their own TOX externalization. Relative file path to the child's `.tox` file. Mutually exclusive with `children`; the entry also carries no `custom_pars`. See [TOX References](#tox-references-tox_ref). *Added in v1.4.* |

### Compact Formatting

Short numeric vectors (position, size, color — up to four elements) are written inline with YAML flow style; longer or non-numeric sequences fall to block style:

```yaml
position: [200, -100]
size: [300, 150]
color: [0.2, 0.6, 0.9]
tags:
  - audio
  - generator
inputs:
  - noise1
```

This keeps the most common short vectors compact while longer arrays stay readable line-by-line.

---

## Back-compatibility

### Storage types, sequence tuplets and companions (within 2.2)

Embody v6.3.15 changes what an export writes in eight places, with no format version bump:

- a float in storage is written exactly and as a float (a whole one was written as an integer,
  a long one rounded to 10 decimals);
- a `tdu.Dependency` and a `tdu.Matrix` in storage are wrapped (`$type: Dependency`, `Matrix`)
  where they were left out with a warning;
- an annotation entry carries `storage` when the annotation's differs from a new one's;
- a node color is compared with its type's in the 4 decimals the file holds, where 0.01 per
  channel used to count as untouched;
- a tuplet in a custom sequence is named by its group (`Camerat`), where older files have its
  first component (`Cameratx`);
- a built-in parameter that TouchDesigner sets away from its default on a docked DAT it spawns
  (`extension: frag` on a GLSL TOP's pixel DAT) is always written, so one set back to the
  default says so;
- a bind with no expression is written as `~`, where the value was dropped;
- a constant on a parameter a CHOP exports to is always written, at its default too: an
  entry there says the author set a constant over the export, no entry that the export
  has the parameter.

A re-export can therefore rewrite lines in a file whose network did not change (`20` becomes
`20.0` in storage, a color a hundredth off its type's appears). An older build reads the new
wrappers as plain dictionaries with a warning, ignores an annotation's `storage`, and builds a
v6.3.15 sequence tuplet correctly. v6.3.15 reads a file of any age with these rules: an
annotation entry with no `title` gets an empty title; a custom-sequence tuplet in a file whose
`generator` is v6.3.14 or earlier is read as a first-component name; a docked DAT TouchDesigner
spawned as another type than its entry names is replaced by the entry's type; an operator whose
entry turns its Python flag off has it turned off before its custom parameters are created; and
a custom menu value its `menuSource` did not list yet is set once more at the end of the import.
A file from before the eighth change has no entry for a constant set over an export at its
default, so that one parameter comes back exported until the COMP is exported again.
A vendored copy of `docs/tdxn.schema.yaml` from before this change rejects an annotation's
`storage` -- refresh it.

### Locks, five flags and empty pages (within 2.2)

The release after v6.3.13 writes a `read_only` key (built-in parameter locks), the flags `export`,
`template`, `compare`, `pickable` and `python`, the values of read-only built-in parameters,
an expression or bind on `reinitextensions`, and a custom page that holds no parameters
(`Page: []`). There is no format version bump: an older build ignores the new key and the
new flag names, and skips an empty page. Three comparisons changed, so a re-export can
rewrite lines in a file whose network did not change: a float is compared with its default
in the file's 10 decimals, a sequence block is compared with the values a new block is
created with, and a docked operator TouchDesigner spawned with its host is reset to its
type's creation flags before its entry's flags are applied. A file written by v6.3.13 or earlier
can be missing a sequence block value that equalled the loaded block's default (a GLSL TOP
vector component at `0`); it imports as it always did, and the next export from the live
network writes the value.
A vendored copy of `docs/tdxn.schema.yaml` from before this change rejects `read_only` and
the new flags -- refresh it.

### Colors, empty COMPs and annotations (within 2.2)

Embody v6.3.13 stopped comparing node colors with a fixed gray (the comparison is per operator
type, see `color`), writes every child operator, writes `children: []` for an emptied COMP, and
added `utility`, `colorFromNode`, `nodeColor`, `parameters`, `tags` and `comment` to annotation
entries. There is no format version bump: an older build ignores the new keys. It sets an
annotation's `color` as constants, so an annotation that followed its node color stops following
it there. v6.3.13 applies three of its rules to a file of any age: a rebuild (`clear_first`) sets
an untagged root COMP back to its type's color when the file names the root `type` and omits
`color`, an explicit
`children: []` clears what TouchDesigner creates inside that type, and a docked DAT that
TouchDesigner spawns with its host, and that the file has no entry for, is removed when no
parameter of the host names it any more.
A vendored copy of `docs/tdxn.schema.yaml` from before this change rejects the new annotation
keys -- refresh it.

### `exported_at` became optional (within 2.1)

Exports of tracked COMPs stopped writing `exported_at` and `source_file`: both changed on every
save and nothing read them. The schema therefore no longer requires `exported_at`; readers never
required either field, so there is no format version bump. A vendored copy of
`docs/tdxn.schema.yaml` from before this change rejects new tracked files -- refresh it.

### v2.2: reference entries carry no `custom_pars`

A parent's `tdn_ref` and `tox_ref` entries no longer repeat the child's custom parameters or
their sequences; the child's own `.tdxn` carries them at its root and a `.tox` reload replaces
them (see [COMP References](#comp-references-tdn_ref) and
[TOX References](#tox-references-tox_ref)). `custom_pars` was always optional, so the schema is
unchanged and older files, which keep their copy, still import. The version is bumped anyway
because an Embody older than v6.2.71 mis-builds such a file: it creates a nested COMP's custom
parameters only at the end of that COMP's import, so an extension inside it that reads them in
`__init__` fails. With the bump, such a build logs `TDXN file is v2.2, newer than this build` on
open instead of failing silently (v6.2.71 builds these files correctly and logs the same line).
Files written by v6.2.71 itself still say `2.1` with bare `tdn_ref` entries; an older build
misreads those silently until they are next saved. Every `.tdxn` is rewritten once, on its next
save, to carry the new version, and a team mixing builds rewrites the version back and forth.

### v2.1: widened definition fields

v2.1 changes no structure and adds no required field. It exists to mark one
thing: several custom-parameter definition fields that were always scalars can
now also be a **per-component array** (see
[Per-component definition fields](#per-component-definition-fields)) --
`default`, `min`, `max`, `clampMin`, `clampMax`, `normMin`, `normMax`,
`readOnly`, `password`, `styleCloneImmune`, `defaultExpr`, `defaultBindExpr`,
`defaultMode`, `help`, `enable` and `enableExpr`.

Purely *new* keys would not have needed a version bump -- readers are required
to ignore unknown fields. A widened **type** on an existing key is different: a
pre-2.1 reader evaluates `readOnly: [false, true]` as a truthy value and forces
the whole tuplet read-only, and drops `enable: [true, false]` entirely, both
silently. Since an array is only ever written when a tuplet's components
genuinely disagree, most files are unaffected -- but the bump makes an older
build log `TDXN file is v2.1, newer than this build; some content may not
import` rather than quietly reconstructing the wrong state. Older builds still
read v2.1 files; only mixed tuplets are misread.

v2.0 is the first YAML release of the format. Because YAML is a strict superset of JSON, importers read **both** new YAML files and legacy JSON `.tdn` (versions `1.x`) transparently:

- Importers parse **json-first**: a document beginning with `{` or `[` is read by the JSON parser (with any leading UTF-8 BOM and whitespace stripped first), and only otherwise by the YAML parser. Correctness is therefore independent of whether a fast YAML C library is present.
- Legacy `.tdn` were tab-indented JSON, which YAML forbids as indentation; the json-first path reads them losslessly.
- The v1.5 array-of-lines `dat_content` and the older newline-escaped string form both still import (see [DAT Content](#dat-content)).

Migration is **lazy**: an existing JSON `.tdn` is rewritten as YAML the next time Embody saves it. A v2.0 YAML file opened by a pre-2.0 Embody build (JSON-only reader) will not parse — new builds read old files, but old builds cannot read new ones.

**Hand-edit caveats** (do not apply to Embody-written files, which never emit these): a hand-written YAML float needing float typing must include a decimal point (`1.0e-07`, not `1e-07`); duplicate mapping keys are silently last-wins; the loader is YAML 1.1, so an unquoted `012` is octal `10`, `0x10` is `16`, `on`/`off`/`yes`/`no` are booleans and `~` is null -- quote such strings. Round-trip through Embody after manual edits.

---

## Built-in Parameters

The `parameters` object maps parameter names to their values. Only built-in (non-custom) parameters whose current value differs from their default are included. Parameters shared unanimously across all operators of a type are factored into [type_defaults](#type-defaults) instead.

### Parameter Modes

Parameters can be in one of three exportable modes:

**Constant** — the value is stored directly:
```yaml
parameters:
  tx: 100
  name: hello
  active: true
```

**Expression** — prefixed with `=`. A Python expression that TouchDesigner evaluates each frame:
```yaml
parameters:
  tx: =absTime.frame * 0.1
  resizecomp: =me
```

**Bind** — prefixed with `~`. A reference expression that binds this parameter to another:
```yaml
parameters:
  tx: "~op('controller').par.posx"
```

!!! note
    A fourth mode, **Export**, exists in TouchDesigner but is not stored in TDXN. Export mode is set by the exporting operator, not the parameter itself, and cannot be meaningfully imported.

### Escaping

Constant string values that literally start with `=` or `~` are escaped by doubling the prefix:

| Stored value | Meaning |
|-------------|---------|
| `"=foo"` | Expression: `foo` |
| `"==foo"` | Constant string: `"=foo"` |
| `"~bar"` | Bind expression: `bar` |
| `"~~bar"` | Constant string: `"~bar"` |

### Skipped Parameters

The following built-in parameters are never exported, as they are internal actions or not meaningful outside a live project:

**By name:**

- `reloadtox`
- `savecustom`
- `pageindex`

`enableexternaltox`, `reloadcustom` and `savebackup` are authored toggles and ARE exported when they differ from the value TouchDesigner creates the operator with (a Button COMP is created with Enable External .tox off). Through 6.3.9 they were skipped and every one came back on.

`externaltox` (External .tox) is exported for a COMP Embody does not track, where the path is the author's own link to a `.tox`. Setting it on import loads nothing, with Enable External .tox on or off; TouchDesigner loads the file when the project next opens, as it does for the original. On a COMP that carries Embody's TOX or TDXN tag the path is Embody's: it is never written, and a file that carries one does not set it there (see [`tox_ref`](#tox-references-tox_ref)). Through 6.3.14 it was never written, and such a link came back an empty string. The Collection's [capability scan](../platform/contribute.md) counts a path here as an external reference, so a submission that carries one is not self-contained.

!!! info
    `file` and `syncfile` parameters ARE exported when non-default, so that TDXN files are self-contained for externalized DATs. This ensures file references survive import into a different project.

**By style:**

- `Header` — visual section dividers (no value)

`Pulse` and `Momentary` parameters, built-in and custom, never export a **constant** (a file that carried one would fire the action on every load, and the importer refuses to apply one). An expression or bind on one is authored wiring and is exported in the usual `=` / `~` shorthand.

### Values Written Even at the Default

A built-in parameter is normally written only when it differs from its default. Two kinds are written whenever they hold a constant, because the state TouchDesigner creates them in is not their default: parameters created in expression mode (a Button COMP's `clone`, a Movie File In TOP's `index`, a CHOP's `rate`) and parameters created holding a name derived from the operator (a Timer CHOP's `callbacks`). Without the explicit value, a `clone` cleared to empty or an `index` frozen at `0` would be rebuilt as the creation expression.

**Other exclusions:**

- Custom parameters (handled separately in `custom_pars`)

### Read-Only Parameters

A read-only built-in parameter is exported like any other: its value, expression or bind is
written when it differs from the default, and the importer can set it. (Through 6.3.13 a
read-only parameter was skipped, and because the list of exported names was built once per
operator type, one locked `rows` on a List COMP dropped `rows` from every List COMP in the
file.)

The lock itself is the `read_only` key, written only when it differs from the state
TouchDesigner creates the operator type in:

```yaml
- name: list1
  type: listCOMP
  parameters:
    rows: 7
  read_only:
  - lockfirstrow
  - rows
```

- An array of built-in parameter names. A plain name is locked; a name with a `-` prefix is
  unlocked, for a parameter TouchDesigner creates locked (a USD COMP's `parentshortcut`).
- `read_only: true` when every built-in parameter of the operator is locked, as the palette
  does to whole operators.
- Custom parameters are not listed here: their lock is the `readOnly` field of their
  [definition](#custom-parameter-definition).
- Embody sets and clears the lock on `file` (a DAT it tracks) and `externaltox` (a COMP with
  a TOX tag) itself, so those two are never listed for such an operator.
- Applied after every value and sequence block is set (import Phase 6b). A name the
  operator does not have is reported with the [unapplied parameters](#unapplied-parameters).

### Per-Parameter Omission (`tdxn_exclude:<par>` tags)

A project can exclude an individual parameter's **value** from export by tagging the operator itself with the suffixed form of the exclude tag:

```
tdxn_exclude:<parname>
```

One tag per parameter (`tdxn_exclude:file`, `tdxn_exclude:Port`). The operator, its wiring, and its other parameters export normally; the named parameter's **constant value** is left out of the document. This is the opt-out for runtime state that must not be committed — a negotiated port, a session-specific file path, a live readout. (The **bare** tag on a COMP is the whole-COMP exclusion described elsewhere; the colon-suffixed form never affects COMP visibility.)

- **Constant values only.** An expression or bind on the tagged parameter still exports — a reference is authored configuration, not leaked session state.
- **Custom parameters**: the definition still ships (style, range, default, help); only its `value` key is dropped.
- **Visible by design**: the tag round-trips in the operator's `tags:` list, so the exported document records *why* the parameter is absent — and because the marker survives reconstruction, the next export omits it again.
- **Top-level parameters only**: sequence block parameters are not omittable.
- **Validation**: a tag naming a parameter the operator does not have logs a `WARNING` at export ("nothing omitted"), so a typo cannot silently no-op.
- The prefix is the same `Tdxnexcludetag` parameter that governs whole-COMP exclusion (default `tdxn_exclude`); clearing it disables the whole family.

The Embody UI exposes this through the tagger's **Exclude from tdxn** action on TDXN COMPs — a drop-zone panel that toggles `tdxn_exclude:<par>` for dragged parameters (and the bare whole-COMP `tdxn_exclude` for dragged COMPs), listing every exclusion in the COMP's subtree, each removable via its **×**.

### Non-Default Comparison

A constant parameter is included only if its current value differs from its default:

- **Floats**: compared in the file's own precision, 10 decimals (`round(current, 10) != round(default, 10)`). Through 6.3.13 the test was `abs(current - default) > 1e-9`, which called `0.01` equal to a Bloom TOP's float32 default (`0.0099999998`) and left it out.
- **OP-reference parameters**: `None` and `""` are treated as equivalent (both mean "no operator connected")
- **All other types**: standard equality comparison (`!=`)

### OP-Reference Values

A constant-mode OP-reference parameter -- a `TOP`/`CHOP`/`DAT`/`COMP`/`OP`-style built-in, a sequence block's operator slot such as a GLSL MAT sampler's `top`, or a custom `OP`-style parameter -- is written **as authored**: the typed string, normally a sibling name or a relative path, including a name that does not resolve yet and a pattern such as `constant*`. It is never the resolved operator's absolute path. (Embody 6.2.56 and earlier wrote sequence-block and custom values as `str(p.eval())` -- an absolute path, or nothing when the name did not resolve; see [issue #132](https://github.com/dylanroscover/Embody/issues/132).)

**Repair of absolute values.** A sequence-block or custom OP value that is an absolute path *inside* the exported network is rewritten relative to its owner on export (`/proj/comp/tex` on `/proj/comp/glsl` becomes `tex`; from one level down, `../tex`), and such a value in an older file is remapped onto the destination COMP on import, so a copy or a clone drives its own operators. The repair is deliberately narrow: only those two parameter classes (a top-level built-in was always written as authored, so an absolute value there is the user's and is kept); only a single literal path (a pattern or a space-separated multi-operator value stays as authored); never for a whole-project document (`network_path: /`). An export does not modify the live parameter; it takes the relative form on its next reconstruction.

### Divergent Defaults and the Creation-Defaults Catalog

Some TouchDesigner operators reset certain parameters during initialization, meaning the value reported by `p.default` differs from the value TouchDesigner actually assigns when the operator is created. For example:

- `cameraCOMP` `tz`: `p.default` reports `0`, but TD creates cameras with `tz = 5`
- `lightCOMP` `tz`: `p.default` reports `0`, but TD creates lights with `tz = 5`
- `renderTOP` resolution parameters: reported defaults differ from creation values

If TDXN used `p.default` directly for non-default comparison, a user-set value that happens to match `p.default` but differs from the actual creation value would be silently omitted from export. On import, TD would create the operator with the (different) creation value, and the user's intended value would be lost. Conversely, a parameter at the true creation value might be incorrectly included in the export, bloating the file with false positives.

#### The Catalog System

Embody solves this with a three-tier system that discovers and caches the true creation values for every operator type:

**1. Background scan at startup**

On project open, the `CatalogManager` extension checks whether a creation-values catalog exists for the current TD build (stored as a JSON file in the `.embody/` directory at the project root). If no catalog exists, it runs a background scan:

- Iterates every creatable operator type in TouchDesigner (TOPs, CHOPs, SOPs, DATs, MATs, COMPs, POPs)
- Creates a temporary instance of each type
- Records `p.val` (the actual value TD assigned) for every parameter, skipping custom, read-only, and sequence parameters, a small set of known non-portable parameter names and styles, and name-dependent values (e.g. callback-DAT paths that embed the probe operator's name)

The catalog stores **all** creation values, not just divergent ones. This means TDXN always has the ground-truth creation value for every parameter — `_getCreationDefault()` returns the catalog value directly, falling back to `p.default` only for parameters the catalog doesn't cover. The divergent-default problem (where `p.val` differs from `p.default`) is solved implicitly: by recording what TD actually assigns, the catalog captures both correct and divergent defaults without needing to distinguish between them.

The scan processes 1–2 operator types per frame to avoid dropping frames. The resulting catalog is written to `.embody/catalog_{build}.json` (e.g., `.embody/catalog_099.2025.32280.json`) and cached for future sessions on the same TD build.

**2. Export/import correction**

During TDXN export, the `_getCreationDefault()` method checks the catalog before falling back to `p.default`:

```python
def _getCreationDefault(self, op_type, par_name, par):
    divergent = self._getDivergentDefaults(op_type)
    if par_name in divergent:
        return divergent[par_name]
    return par.default
```

This means TDXN compares parameter values against the *actual creation value*, not the *reported default*. Parameters are included in the export if and only if the user's value truly differs from what TD would assign to a freshly created operator.

**3. Cross-build patching**

When a `.tdxn` file is opened on a different TD build than the one that exported it, creation defaults may have shifted between builds. The `CatalogManager` handles this automatically:

1. Reads the `td_build` field from each `.tdxn` file header
2. Loads the catalog for the source build (if available)
3. Loads the catalog for the current build
4. Finds parameters whose creation defaults changed between the two builds
5. For each affected operator, checks if the current value matches the *new* default — if so, the parameter was omitted during export (because it matched the *old* default), and TD has now assigned the wrong new default
6. Patches those parameters back to the old creation value

A summary dialog is shown to the user listing every corrected parameter.

#### Fallback chain

The catalog is loaded in priority order:

1. **`.embody/` catalog file** — per-build JSON written by the background scan
2. **Embedded `divergent_defaults` table** — a DAT inside the Embody COMP with bootstrap data for known TD builds
3. **On-the-fly probing** — if neither source has data for the current build, a temporary operator is created at export time to discover the true creation value

This ensures correct non-default comparison regardless of TD version, even on builds that Embody has never seen before.

---

## Built-in Parameter Sequences

*Added in v1.3.*

Many TouchDesigner operators have **resizable parameter blocks** — mathmixPOP Combine blocks, glslPOP/glslTOP uniform sequences, attributePOP attribute blocks, constantCHOP channel blocks, etc. These are called **parameter sequences** in TD's API.

The `sequences` object stores per-operator sequence data. It is keyed by sequence name, where each value is an array of block objects containing only non-default parameter values using **base names** (without the sequence prefix or block index):

```yaml
- name: mathmix1
  type: mathmixPOP
  sequences:
    comb:
    - {oper: A, scopea: P, result: startPos}
    - {oper: A + B, scopea: vel, scopeb: direction, result: vel}
    - {}
```

### Design

- **Array length = `numBlocks`**: The importer sets `seq.numBlocks = len(blocks)` to create the right number of parameter slots before setting values.
- **Base names**: `"oper"` rather than `"comb0oper"`. The full parameter name is `{seqName}{blockIndex}{baseName}` (e.g., `comb2oper`), but only the base name is stored. This makes the format portable and readable.
- **Empty objects `{}`**: Represent blocks where all parameters are at their default values. Included to preserve correct block count and ordering.
- **Omission**: The `sequences` key is omitted entirely when all sequences on the operator have their default block count and all block values are defaults.
- **Default block count**: probed from a throwaway instance of the operator type (once per type per session), never assumed to be `1`. A sequence sitting *below* its type-default count therefore still exports its all-default block list, so the shrink survives reimport.
- **Block defaults**: a block value is compared with the value a new operator of the type holds in that block after `numBlocks` is set to the same count (probed once per type and count), not with `par.default`. The two differ: a GLSL TOP creates a new vector block at `1 1 1 1`, and once the operator has been loaded from a file every block reports the first block's defaults (`0.5 0 0 0`), so through 6.3.13 an authored `0` was left out and rebuilt as `1`. A custom sequence has no such probe and is compared with `par.default`.
- **Value shorthand**: Same as built-in parameters — `=` prefix for expressions, `~` prefix for binds, literal values for constants.

### Import Phase

Sequences are expanded in two passes:

- **Phase 2.5** (before Phase 3 parameter setting): sequences whose blocks carry values. This ensures the dynamically-created sequence parameters exist before Phase 3 attempts to set values on them.
- **Phase 5.5** (after Phase 5 wiring): sequences whose blocks are **all empty** (`[{}, {}, ...]`). An all-empty list is purely a `numBlocks` instruction, and some sequences track the operator's wired inputs (a `mergePOP`'s `input` sequence grows one block per connection). Applying such a count before wiring declares inputs on an unwired operator and latches a `No input POP`-class error that surfaces as a reconstruction error on project open. Applied after wiring, the count already matches and the set is a no-op — while independent sequences still receive their count correctly.

### Exclusion from type_defaults

Sequence data is **never included in `type_defaults`**. Sequences are inherently per-instance (different operators have different block counts), so they cannot be compressed into per-type defaults.

---

## Custom Parameters

The `custom_pars` object maps page names to arrays of parameter definitions. Unlike built-in parameters, custom parameters are **always fully exported** (including their definitions, ranges, and current values) because the importer must recreate them from scratch.

!!! note
    Only COMPs can have custom parameters in TouchDesigner.

!!! note "Transient status parameters (Embody-managed COMPs)"
    Parameters registered as runtime status readouts on Embody-managed
    COMPs (registry: `EmbodyExt._TRANSIENT_STATUS_PARS`, scoped by the
    COMP's global OP shortcut) are exported with their declared **resting
    value** instead of the session value -- a status like
    `Running on port 9872` is machine state, not authored config, and
    would otherwise churn in version control on every export. Companion
    registry `_TDN_VALUE_OMIT_PARS` drops the `value` key of
    machine-written metadata stamps (`Build`, `Date`; definitions still
    ship). `_TRANSIENT_STATUS_PARS` also holds a few **user preferences**
    whose live value is restored per machine from `.embody/config.json`
    rather than from the file -- `Convoyenable`, `Clipboardautopaste`,
    `Filecleanup`, `Toxdropexpr` -- exported with their resting value
    (`keep`, `ask`, ...) like any other registered status par, so a receipt
    or a released `.tox` never carries one developer's (or the test
    runner's) setting into every project. The **Externalizations** table link is registered the same way (resting: its empty default) because an OP path is a location inside the authoring project, and `ExportPortableTox` additionally empties the Embody COMP's *storage* around the release save -- neither belongs in a shipped `.tox`. Expression
    and bind values (the `=`/`~` shorthand) are never replaced. A
    registered parameter **sequence** exports no block values; its block
    count ships only when it differs from the type default. User COMPs
    are never affected -- the registries key on global OP shortcuts.

    One page is dropped outright rather than value-stripped: an `About`
    page whose parameters are **only** Embody's per-COMP metadata stamp
    (`Build`, `Date`, `Touchbuild`) is omitted from `custom_pars`
    entirely, because those values are reconstructed from
    `externalizations.tsv` on import. The stamp is written on every
    externalized COMP, so most COMPs' `.tdxn` files carry no About page
    at all. An About page holding any additional authored parameter --
    including the Embody COMP's own, larger About page -- is exported
    normally. So is a parameter that only shares a stamp's name: on
    another page, or in another style than the stamp's (`Build` is an
    Int, `Date` and `Touchbuild` are Str), it is the author's own.

### Page-Grouped Format

Custom parameters are grouped by page name. Each page contains an array of parameter definitions:

```yaml
custom_pars:
  Controls:
  - name: Speed
    style: Float
    default: 1
    max: 10
    clampMin: true
    normMax: 5
    value: 2.5
  - name: Mode
    style: Menu
    menuNames: [linear, ease, bounce]
    menuLabels: [Linear, Ease In/Out, Bounce]
    value: 1
  About:
  - name: Build
    style: Int
    label: Build Number
    readOnly: true
    value: 14
```

A page with no parameters is written as an empty array (`Notes: []`) and created on import, so a placeholder page and the order of the pages around it survive. An Embody About page that holds only the metadata stamp is still left out.

The page name is the dict key — individual parameter definitions do not include a `"page"` field.

### Template References

When a page's parameter definitions match a [parameter template](#parameter-templates), the page is stored as a template reference with value overrides:

```yaml
custom_pars:
  About:
    $t: about
    Build: 14
    Date: 2026-02-19 16:09:43 UTC
    Touchbuild: '2025.32050'
```

The `$t` field names the template. Other keys are parameter value overrides (parameter name → current value). See [Parameter Templates](#parameter-templates).

### Custom Parameter Definition

| Field | Type | Condition | Description |
|-------|------|-----------|-------------|
| `name` | string | Always | Base name of the parameter. For multi-component parameters, this is the group name without any suffix (e.g., `"Pos"` for a group of `Posx`, `Posy`, `Posz`). |
| `label` | string | If different from `name` | Display label shown in the parameter dialog. Omitted when the label matches the parameter name. |
| `style` | string | Always | Parameter style. See [Supported Styles](#supported-styles). |
| `size` | integer | Multi-component `Float`/`Int`; suffix-style groups with non-full arity | Number of components when > 1 (e.g., `3` for a 3-component float). Also written for suffix-style groups (`RGBA`, `XYZW`, `UVW`) whose component count differs from the style's full size — TouchDesigner reports style `RGBA` for both RGB (3) and RGBA (4) groups, `XYZW` for XY/XYZ/XYZW, and `UVW` for both UV (2) and UVW (3), so `size` disambiguates (e.g. `3` for an RGB group, `2` for a UV group). When omitted on a suffix-style group, importers use the `values` length, else the style's full component count. |
| `default` | any or array | If non-standard | Default value. Omitted when every component's default is a standard value (`0`, `0.0`, `""`, or `false`). Per-component: a scalar when the whole tuplet agrees, an array (one entry per component) when it does not. See [Per-component definition fields](#per-component-definition-fields). |
| `min` | number or array | If != `0` | Minimum value. Per-component (see below). |
| `max` | number or array | If != `1` | Maximum value. Per-component (see below). |
| `clampMin` | boolean or array | If `true` | Whether the value is clamped to `min`. Per-component (see below). |
| `clampMax` | boolean or array | If `true` | Whether the value is clamped to `max`. Per-component (see below). |
| `normMin` | number or array | If != `0` | Normalized range minimum (for slider UI). Per-component (see below). |
| `normMax` | number or array | If != `1` | Normalized range maximum (for slider UI). Per-component (see below). |
| `menuNames` | array of strings | Manually defined menus | Internal names for each menu option. |
| `menuLabels` | array of strings | If different from `menuNames` | Display labels for each menu option. Omitted when labels match names. |
| `menuSource` | string | Dynamically populated menus | DAT path or expression that populates the menu. When present, `menuNames`/`menuLabels` are omitted. |
| `startSection` | boolean | If `true` | Whether this parameter starts a new visual section. |
| `readOnly` | boolean or array | If `true` | Whether the parameter is read-only. Per-component (see below). |
| `password` | boolean or array | If `true` | Masks the value as asterisks in the parameter dialog. TouchDesigner allows it on custom `Str`/`Int`/`Float` parameters. Per-component. |
| `styleCloneImmune` | boolean or array | If `true` | Keeps the parameter *definition* from being matched to the master on a clone sync. Per-component. |
| `bindRange` | boolean | If `true` | Routes `min`/`max`/`clampMin`/`clampMax`/`normMin`/`normMax`/`normVal` to the bind master. **Tuplet-wide**, not per-component — TouchDesigner propagates it across every component of a group, so it always serializes as a scalar (verified 2026-09-04). |
| `defaultExpr` | string or array | If non-empty | The parameter's default *expression*, distinct from the constant `default` and from the parameter's live `value`. Stored raw — the `=`/`~` shorthand applies to `value`/`values` only. Per-component. |
| `defaultBindExpr` | string or array | If non-empty | The parameter's default bind expression. Stored raw, same as `defaultExpr`. Per-component. |
| `defaultMode` | string or array | If not `CONSTANT`, or whenever `defaultExpr`/`defaultBindExpr` is set | `ParMode` name (`CONSTANT`, `EXPRESSION`, `EXPORT`, `BIND` -- all four, verified 2026-09-04) the parameter resets to. Written even when `CONSTANT` if a default expression is present: assigning `defaultExpr` auto-flips `defaultMode` to `EXPRESSION`, so a parameter authored with a default expression but forced back to `CONSTANT` would otherwise reconstruct with the wrong reset behavior (verified 2026-09-04). On import it is applied **after** the expressions, to override that side effect. Per-component. |
| `enable` | boolean or array | If `false` | Static enable state (greyed out when `false`). Omitted when an `enableExpr` is set. Per-component. |
| `enableExpr` | string or array | If set | Python expression that controls the enable state (conditional greying). Per-component in TDXN, though TouchDesigner documents it as shared across a ParGroup. |
| `sequence` | string | Template pars of a custom sequence | Name of the custom sequence this definition belongs to. The definition's `name` is then the parameter's name inside a block, capitalized: `Sop` for `Screens0sop`, and for a tuplet its group, `Camerat` for `Screens0cameratx/y/z`. Files from Embody v6.3.14 or earlier name a tuplet there by its first component (`Cameratx`, `Points1`); the importer reads the file's `generator` and takes the suffix off. |
| `help` | string or array | If non-empty | Tooltip help text shown when hovering the parameter in the dialog. Omitted when empty. Per-component. |
| `value` | any | Single-component, if non-default | Current value. Can be a constant, `"=expr"` string, or `"~bind"` string. Omitted when the value equals the default; the importer then seeds the value from `default`, since TouchDesigner leaves a freshly created parameter at `0`/`""` regardless of its default. |
| `values` | array | Multi-component, if any non-default | Current values for each component. Same format as `value` per element. Omitted when all values equal their defaults; the importer then seeds every component from `default` (a scalar broadcasts, a list maps per component). |

#### Per-component definition fields

`default`, `min`, `max`, `clampMin`, `clampMax`, `normMin`, `normMax`, `readOnly`,
`password`, `styleCloneImmune`, `defaultExpr`, `defaultBindExpr`, `defaultMode`,
`help`, `enable` and `enableExpr` belong to each *component* of a tuplet, not to
the group: an `RGBA` parameter has four independent defaults, a `WH` two
independent norm ranges, and a tuplet can be read-only in one component only.

`bindRange` is the documented exception — TouchDesigner propagates it across the
whole tuplet, so it always serializes as a scalar.

- Written as a **scalar** when every component holds the same value (the common
  case, and what single-component parameters always produce).
- Written as an **array**, one entry per component in group order, when the
  components differ.

```yaml
- name: Color
  style: RGBA
  default: [0.1, 0.2, 0.3, 1]     # per component
- name: Size
  style: WH
  default: [500, 250]
  normMax: [1000, 2000]
- name: Pos
  style: XYZ
  default: 2.5                    # all three components agree
```

Readers broadcast a scalar across every component and map an array 1:1 (a short
array leaves the remaining components untouched). Files written before Embody
6.2.11 carry only the first component's value as a scalar; reading them
broadcasts that value, which is why a vector parameter's defaults can shift
once on the first re-read of an old file.

### Supported Styles

All 32 parameter styles recognized by TDXN:

| Style | Category | Description |
|-------|----------|-------------|
| `Float` | Numeric | Floating-point number. Supports `size` > 1 for multi-component (suffixed `1`, `2`, `3`...). |
| `Int` | Numeric | Integer number. Supports `size` > 1 for multi-component (suffixed `1`, `2`, `3`...). |
| `XY` | Numeric compound | Two-component float (`x`, `y`). |
| `XYZ` | Numeric compound | Three-component float (`x`, `y`, `z`). |
| `XYZW` | Numeric compound | Four-component float (`x`, `y`, `z`, `w`). |
| `WH` | Numeric compound | Two-component float (`w`, `h`). |
| `UV` | Numeric compound | Two-component float (`u`, `v`). |
| `UVW` | Numeric compound | Three-component float (`u`, `v`, `w`). |
| `RGB` | Numeric compound | Three-component float (`r`, `g`, `b`). |
| `RGBA` | Numeric compound | Four-component float (`r`, `g`, `b`, `a`). |
| `Str` | String | Text string. |
| `Menu` | Menu | Dropdown menu. Uses `menuNames`/`menuLabels` for static menus, or `menuSource` for dynamic menus. |
| `StrMenu` | Menu | Editable string with dropdown suggestions. Uses `menuNames`/`menuLabels` or `menuSource`. |
| `Toggle` | Boolean | On/off checkbox. |
| `Pulse` | Action | Fire-once button (no persistent value). |
| `Momentary` | Action | Button that is active while held. |
| `Header` | Visual | Section header label (no value). |
| `File` | Path | File path selector (open). |
| `FileSave` | Path | File path selector (save). |
| `Folder` | Path | Folder path selector. |
| `Python` | Code | Python expression field. |
| `OP` | Reference | Operator path reference (any type). |
| `COMP` | Reference | COMP operator reference. |
| `TOP` | Reference | TOP operator reference. |
| `CHOP` | Reference | CHOP operator reference. |
| `SOP` | Reference | SOP operator reference. |
| `DAT` | Reference | DAT operator reference. |
| `MAT` | Reference | MAT operator reference. |
| `POP` | Reference | POP operator reference. |
| `Object` | Reference | Object COMP reference. |
| `PanelCOMP` | Reference | Panel COMP reference. |
| `Sequence` | Sequence | Sequence block parameter. |

### Multi-Component Parameters

Some parameters consist of multiple related components grouped together (called "tuplets" in TouchDesigner).

**Compound styles** (XY, XYZ, XYZW, WH, UV, UVW, RGB, RGBA) have named suffixes:

```yaml
- name: Pos
  style: XYZ
  values: [10.0, 20.0, 30.0]
```

This creates three parameters: `Posx`, `Posy`, `Posz`. The suffix mappings are:

| Style | Suffixes |
|-------|----------|
| `XY` | `x`, `y` |
| `XYZ` | `x`, `y`, `z` |
| `XYZW` | `x`, `y`, `z`, `w` |
| `WH` | `w`, `h` |
| `UV` | `u`, `v` |
| `UVW` | `u`, `v`, `w` |
| `RGB` | `r`, `g`, `b` |
| `RGBA` | `r`, `g`, `b`, `a` |

**Numeric multi-component** (Float or Int with `size` > 1) use numeric suffixes:

```yaml
- name: Weight
  style: Float
  size: 3
  values: [0.5, 0.3, 0.2]
```

This creates three parameters: `Weight1`, `Weight2`, `Weight3`.

---

## Type Defaults

The `type_defaults` section hoists properties that are shared unanimously across **all** operators of a given type into a single location, removing them from individual operators. Supported properties: `parameters`, `flags`, `size`, `color`, and `tags`.

```yaml
type_defaults:
  containerCOMP:
    parameters:
      borderover: false
      reloadbuiltin: false
      resizecomp: =me
      repocomp: =me
    flags:
    - viewer
    size: [300, 150]
  textDAT:
    parameters:
      language: text
    flags:
    - viewer
    size: [130, 90]
    tags:
    - source
```

### Unanimity Rule

A property enters `type_defaults` **only** if:

1. The operator type appears 2+ times in the export
2. The property is present on **every** operator of that type
3. The property has the **same value** across all operators of that type

This eliminates the need for a "reset to default" marker — if a property is in `type_defaults`, every operator of that type has it.

### Import Behavior

On import, `type_defaults` are merged into each operator before the relevant import phase. `parameters` use dict-level merge (operator-specific keys override individual defaults). `flags`, `size`, `color`, and `tags` use whole-value replacement (the operator either has its own value or inherits entirely from type_defaults):

```
effective_params = type_defaults[op_type].parameters | operator.parameters
effective_flags  = operator.flags  ?? type_defaults[op_type].flags
effective_size   = operator.size   ?? type_defaults[op_type].size
effective_color  = operator.color  ?? type_defaults[op_type].color
effective_tags   = operator.tags   ?? type_defaults[op_type].tags
```

### When Type Defaults are Omitted

- If no types have 2+ operators with shared properties, the `type_defaults` key is absent
- Single-instance operator types never contribute to type_defaults

---

## Parameter Templates

The `par_templates` section extracts custom parameter page definitions that repeat across 2+ operators into named, reusable templates.

```yaml
par_templates:
  about:
  - {name: Build, style: Int, label: Build Number, readOnly: true}
  - {name: Date, style: Str, label: Build Date, readOnly: true}
  - {name: Touchbuild, style: Str, label: Touch Build, readOnly: true}
```

Templates contain parameter definitions **without values** — they define the structure (name, style, label, ranges, etc.) of a page's parameters.

### Template References

Operators reference templates via `$t` in their `custom_pars`:

```yaml
custom_pars:
  About:
    $t: about
    Build: 14
    Date: 2026-02-19 16:09:43 UTC
    Touchbuild: '2025.32050'
```

| Field | Description |
|-------|-------------|
| `$t` | Template name (matches a key in `par_templates`) |
| Other keys | Value overrides: parameter name → current value |

### Import Behavior

On import, `$t` references are resolved before Phase 2 (create custom parameters). Each template reference is expanded back into a full array of parameter definitions, with value overrides applied:

```yaml
# Resolved from template + overrides:
About:
- {name: Build, style: Int, label: Build Number, readOnly: true, value: 14}
- {name: Date, style: Str, label: Build Date, readOnly: true, value: 2026-02-19 16:09:43 UTC}
- {name: Touchbuild, style: Str, label: Touch Build, readOnly: true, value: '2025.32050'}
```

### Template Naming

Template names are derived from the page name (lowercased, spaces replaced with underscores). Collision suffixes (`_2`, `_3`) are added if multiple distinct page definitions share the same page name.

### When Templates are Omitted

- If no page definition appears on 2+ operators, the `par_templates` key is absent
- Pages unique to a single operator are always stored inline

---

## Flags

The `flags` array contains string names of flags whose values differ from their defaults.

| Flag | Default | Description |
|------|---------|-------------|
| `bypass` | `false` | Operator is skipped in the processing chain. |
| `lock` | `false` | Operator output is locked (frozen). See [Lock Flag Limitation](#lock-flag-limitation). |
| `display` | `false` | Marks this operator as the display output (blue flag). |
| `render` | `false` | Marks this operator for rendering (purple flag). |
| `viewer` | `false` | Shows the operator's viewer on its node tile. |
| `expose` | `true` | Whether the node is visible in the network editor. |
| `allowCooking` | `true` | Whether the COMP is allowed to cook. Readable on any operator, but **only a COMP can disable it**. |
| `cloneImmune` | `false` | The operator is immune to clone re-sync. Present on every operator, not COMPs only (verified 2026-09-04). |
| `componentCloneImmune` | `false` | The "including children" state of the Immune flag: the COMP **and**, recursively, every node inside it are immune to clone re-sync. Paired with `cloneImmune` (which covers the node alone) as the Python half of one three-state UI flag. **COMPs only** (the attribute does not exist on other operators). |
| `showCustomOnly` | `false` | The parameter dialog shows only custom pages. Present on every operator. |
| `showDocked` | `true` | Docked operators are shown attached to their host. Present on every operator; being `true` by default, it serializes as `-showDocked` when turned off. |
| `export` | `false` | The operator exports: a CHOP or DAT drives the parameters its channels or rows name. **CHOPs and DATs only.** Without it every parameter the operator drove comes back a constant. On import a CHOP's flag is turned on once the whole network is built (phase 9.45), because TouchDesigner binds a CHOP's exports only as the flag turns on. |
| `template` | `false` | Template flag. **SOPs and POPs only.** |
| `compare` | `false` | Compare flag. **SOPs and POPs only.** |
| `pickable` | `false` | The COMP can be picked in a viewer. **COMPs only**; object COMPs (Geometry, Camera, Light) are created with it on, so there it serializes as `-pickable`. |
| `python` | `true` | The operator's expressions are Python; `-python` means Tscript. |

An importer ignores any flag name outside this table (it never assigns arbitrary attributes from a file), and additionally skips any flag the destination operator cannot carry — `componentCloneImmune` on a TOP, or `allowCooking` on anything that is not a COMP.

!!! note "Defaults are per-type creation values"
    The exporter compares each flag against the **creation defaults probed for that operator type** — the same catalog-probe mechanism used for [parameter creation defaults](#divergent-defaults-and-the-creation-defaults-catalog): a temporary operator of the type is created and its actual flag values recorded. The table above is the common fallback baseline, used when probing is unavailable, not a guarantee for every operator type. For a type whose creation default differs from the listed value, an omitted flag means "this type's creation default", not the value in the table.

### Format

Flags that default to `false` are listed by name when set to `true`:
```yaml
flags:
- viewer
- display
```

Flags that default to `true` use a `-` prefix when set to `false`:
```yaml
flags:
- -expose
```

Combined example — viewer on, cooking disabled:
```yaml
flags:
- viewer
- -allowCooking
```

### Lock Flag Limitation

!!! warning "Locked content is NOT preserved for TOPs, CHOPs, SOPs, or POPs"

    TDXN preserves the **lock flag** for all operator families, but it **cannot store frozen pixel, channel, geometry, or point data**. After a TDXN round-trip (export + import), locked non-DAT operators will be locked but **empty** — no texture, no samples, no mesh, no points.

    **This is by design, not a bug.** Storing binary data would defeat TDXN's purpose as a diffable, version-control-friendly format. A single locked 4K TOP could add over 100 MB to a `.tdxn` file.

    **When the data is lost.** In the default Export mode (`Tdxnmode` = `export`) the `.toe` keeps the frozen data. It is lost only when the COMP is rebuilt from its `.tdxn`: Roundtrip mode, `import_network` with `clear_first`, crash recovery of a missing COMP, or a checkout without the `.toe`. In Roundtrip mode (Full mode with strip on save) every save rebuilds the COMP from its `.tdxn`, so the data is lost at the next save.

    Embody warns you at save time if your network contains locked non-DAT operators. The warning covers only operators the export itself serializes — locked content inside a nested tox/tdn-tagged child COMP (exported separately as its own boundary) or an exclude-tagged subtree does not trigger it.

The `lock` flag applies to **all** operator families — DATs, TOPs, CHOPs, SOPs, and POPs — freezing their cooked output so it no longer updates from inputs or parameters. However, TDXN only persists the frozen data for DATs.

| Family | Flag persisted? | Frozen data persisted? | Notes |
|--------|:-:|:-:|---|
| **DAT** | Yes | Yes (via `dat_content`) | Full round-trip: both the lock state and text/table content are preserved. |
| **TOP** | Yes | **No** | Pixel data is not stored. On import, the lock flag is set but no texture data exists. The operator will appear black. A locked OP Viewer TOP is locked as it is created, so it never renders what it views: a render would set a Size from Window panel's width and height to the viewer's resolution (measured on TD 2025.33230). Unlocking it renders, as it would in the `.tox`. |
| **CHOP** | Yes | **No** | Channel data is not stored. On import, the lock flag is set but no sample data exists. |
| **SOP** | Yes | **No** | Geometry data is not stored. On import, the lock flag is set but no mesh data exists. |
| **POP** | Yes | **No** | Point data is not stored. On import, the lock flag is set but no points exist. |

#### Source labels

The warning labels each locked operator with what unlocking it would do after a rebuild, traced along wires only:

| Dialog label | Log token | Meaning |
|---|---|---|
| re-cooks if unlocked | `source: recooks` | Unlocking this operator alone produces output again. The frozen snapshot is **replaced, not restored**: unlocking never brings the locked data back. |
| NO SOURCE | `source: none` | Nothing wired in survives a rebuild. Unlocking leaves it empty. |
| source not traced | `source: unknown` | The source could not be traced. Treat it as no source. |

A generator is a source. A filter follows its inputs. An In operator follows its COMP's input connector, and falls back to its own input when that connector is unwired; a wire into the exported COMP itself counts as a source. A locked operator upstream is a dead end, because it comes back empty too, unless it sits inside a TOX-tagged, exclude-tagged, clone, or replicant COMP whose data survives. Parameter references (Select, Object Merge, OP Viewer, Render, CHOP to, Feedback, Script callbacks), mixed sources and very large scans read **source not traced**. Expressions are not traced.

Every export that writes a COMP's `.tdxn` file -- `externalize_op`, `save_externalization`, or a save that re-exports a changed COMP -- logs **one WARNING per exported COMP** with each operator's `source:` token and the exact `externalize_op(..., tag_type='tox')` call that keeps them, so MCP callers and scripted exports get the same answer as the dialog. A save that finds the COMP unchanged, autosave checkpoints, and ad-hoc snapshots of a tracked COMP skip the scan. Envoy's `externalize_op`, `save_externalization` and `export_network`, and the Autoexternalize step of `create_op`, `copy_op` and `create_extension`, never show the dialog; Python run through `execute_python` that calls Update or saveTDXN still can.

**Workarounds:**

- **Keep the data in a .tox.** Click **Switch to TOX** in the dialog, or run `externalize_op('<child COMP>', tag_type='tox')`. The narrowest COMP below the TDXN COMP that holds the locked operators is stored as a `.tox`, and the parent `.tdxn` references it with `tox_ref`; a `.tox` keeps locked TOP, CHOP, SOP, and POP data. The switch runs a few frames after the dialog closes. Operators sitting directly in a top-level TDXN COMP have no narrower COMP: move them into a child COMP first (a TDXN COMP nested in another one, the Tdxncascade shape, can itself be switched).
- **Unlock** only when a fresh cook is acceptable, and only operators marked **re-cooks**. An operator marked NO SOURCE has nothing to re-cook from, so unlocking leaves it empty; one marked source not traced may have none, so treat it the same.
- **Store data externally** — write pixel data to image files, channel data to CSV, etc., and reference them from your network.

---

## Connections

TouchDesigner operators have two kinds of connections. TDXN stores both as string arrays where array position equals the input index.

### Operator Connections

Standard wiring between operators (left/right connectors). Stored in the `inputs` array:

```yaml
inputs:
- noise1
```

Multi-input example — `noise1` at index 0, nothing at index 1, `level1` at index 2:
```yaml
inputs:
- noise1
- null
- level1
```

A bare name always means the source's **output connector 0**. When the wire leaves a later output connector — a COMP holding several Out OPs (`out_line`, `out_params`, `out_fill`), or any multi-output operator — the entry is a mapping that names the output as well (v2.1; entries stay at their input position):
```yaml
inputs:
- layer                     # layer's output 0 -> input 0
- {source: layer, out: 2}   # layer's output 2 -> input 1
```
Readers that predate `out` wire such entries from output 0, which is exactly what happened before the key existed: every consumer of a multi-output COMP received the same stream.

### COMP Connections

COMP-level wiring (top/bottom connectors). Only applicable to COMPs. Stored in the `comp_inputs` array:

```yaml
comp_inputs:
- container1
```

### Source Resolution

Each string element references the source operator:

- If the source operator is a **sibling** (same parent), only the operator **name** is stored (e.g., `"noise1"`).
- If the source is in a **different parent**, the full **path** is stored (e.g., `"/project/other/transform1"`).
- `null` means no connection at that index.

On import, the source is resolved by first looking for a sibling with that name, then falling back to interpreting it as a full path.

### Array Length

The array is truncated at the **last connected index** — trailing `null`
entries never appear. Dynamic multi-input operators (Switch, Composite,
Merge) always expose one trailing empty connector in TouchDesigner; it is
never serialized, so densely wired networks produce byte-identical
`inputs` arrays across exports. An exporter that emitted trailing nulls
would produce a spurious diff on every multi-input operator in every
file.

Indices are derived from the operator's real **input connectors**, never
from TouchDesigner's `OP.inputs` (a compacted list of connected sources
that cannot represent a gap) — a wire on connector 2 with connectors 0-1
empty exports as `[null, null, "src"]`, and reimports onto connector 2.

### Known Limitation: Source Output Index

Each element names the source operator only; there is no field for the
source's **output connector index**. A multi-output source (e.g. a COMP
with several Out operators) wired from output 1 or higher is re-imported
from output 0. Representing it would require a format extension (the
importer already tolerates dict-shaped entries for forward
compatibility).

---

## Docking

Operators in TouchDesigner can be visually docked to other operators. A docked operator moves with its host in the network editor and can be collapsed into the host's tile.

When an operator is docked, TDXN records a `"dock"` field on it:

| Field | Type | Condition |
|-------|------|-----------|
| `dock` | string | Only if the operator is docked to another operator. |

The value is the **sibling name** of the dock host when they share a parent COMP, or the **full operator path** for cross-hierarchy docking. This follows the same reference convention as [operator connections](#connections).

Docking is a purely visual/organizational relationship — it has no effect on operator behavior, data flow, or cooking. It is omitted from `type_defaults` because docking is always instance-specific.

**Example:**

```yaml
- name: info1
  type: infoDAT
  dock: noise1
```

During import, the dock target is resolved by sibling name first, then full path fallback. If the target cannot be found, a warning is logged and docking is skipped gracefully. In a file written by Embody v5.0.203 or later (the first to write `dock`; read from `generator`), an entry with no `dock` is undocked on import, including a DAT TouchDesigner docks to its host on creation. An older file, or a hand-written one with no such `generator`, keeps that dock.

---

## DAT Content

DAT-family operators can include their text or table data. The `include_dat_content` option controls only content a file already holds; content saved nowhere else is always included (see [Inclusion Conditions](#inclusion-conditions)).

### Text Format

For text-based DATs (textDAT, etc.):

```yaml
- name: script1
  type: textDAT
  dat_content: |
    print('hello world')
    print('goodbye')
  dat_content_format: text
```

- `dat_content`: the DAT's text, stored in v2.0 as a **plain string**. Multi-line scripts are rendered on disk as a YAML **literal block scalar** (`|`), so the text stays human-readable and git diffs it line-by-line. Single-line content stays a compact inline string.
- `dat_content_format`: `text`

**Trailing-newline chomping.** YAML's literal block scalar preserves the exact number of trailing newlines through a chomping indicator chosen automatically by the writer: `|-` (strip) when the text has no trailing newline, `|` (clip) for a single trailing newline, and `|+` (keep) for two or more. The round-trip is therefore byte-exact for trailing whitespace.

**Back-compatibility:** v1.5 stored a multi-line text DAT's `dat_content` as an **array of line-strings**, and v1.x earlier stored it as a single newline-escaped string. Both still import unchanged — a string is used as-is, an array is joined with `\n`. Examples of the still-valid legacy forms:

```json
{
  "name": "script1",
  "type": "textDAT",
  "dat_content": ["print('hello world')", "print('goodbye')"],
  "dat_content_format": "text"
}
```

```json
{
  "name": "script1",
  "type": "textDAT",
  "dat_content": "print('hello world')\nprint('goodbye')",
  "dat_content_format": "text"
}
```

### Table Format

For table-based DATs (tableDAT, etc.):

```yaml
- name: lookup1
  type: tableDAT
  dat_content:
    - [name, value, type]
    - [speed, '1.5', float]
    - [active, '1', int]
  dat_content_format: table
```

- `dat_content`: array of row arrays (each row is an array of cell value strings)
- `dat_content_format`: `table`

### Inclusion Conditions

DAT content is only included when:

1. The operator belongs to the DAT family
2. The DAT is not tagged `tdxn_exclude:dat_content` (the exclude-tag prefix plus the reserved name `dat_content`), which drops its rows while the operator still exports
3. The `include_dat_content` option is `true`, **OR** the DAT lives inside an `animationCOMP` (its keys/channels/graph/attributes tableDATs hold all keyframe data and are always saved regardless of the option), **OR** its content is saved nowhere else on disk (no externalization tag, and no `file` parameter pointing at an existing file that is synced or holds the same text). With the option `false`, only content a file already holds is skipped; unbacked content is never dropped
4. The DAT is editable (`DAT.isEditable`); otherwise it carries `dat_read_only: true` instead (below)
5. The DAT has content (non-empty text or at least one row)

**Read-only DATs.** When a DAT's content is read-only (e.g. `glsl1_info`, `popto1` — TD auto-generates their content and rejects writes on import), its text is **not** serialized. Instead the operator carries `dat_read_only: true` so the importer knows to skip content restoration for it.

### Boilerplate Omission

The text of an auto-created default docked compute DAT (the "Example Compute Shader" companion that TouchDesigner spawns alongside a `glslTOP`, `glslmultiTOP`, `glslPOP` or `glsladvancedPOP`) is **not serialized** while it still matches the default of its host's own type (the TOPs, the POP and the advanced POP each ship a different one, read from a fresh operator of that type); the operator's entry is still written. TD recreates the exact default on import, so omitting the text keeps the file smaller with no loss. A compute DAT whose shader has been edited away from the default is exported normally.

---

## Operator Storage

Every TouchDesigner operator has a `.storage` dictionary for persistent Python data. TDXN exports all serializable storage entries except known transient/internal keys used by Embody's runtime. Keys are written in sorted order. A non-finite float (`nan`, `inf`) is skipped and named in the log like any other value no file can carry, never aborting the export. NumPy scalars and subclasses of the basic types (`np.float64`, an `IntEnum`) are written as the plain value and come back as plain Python values; a NumPy array is skipped like any other non-serializable value.

A TDStoreTools container (the `DependDict` a `StorageManager` keeps its values in, a `DependList`, a `DependSet`) is written under the reserved storage key `$depend`, one entry per container: `{<key>: {$type: DependDict, $value: {...}}}`. Its contents follow [Value Serialization](#value-serialization); an item of a `DependDict` that no file can carry costs that item only. See [Import Behavior](#import-behavior) for how it comes back.

!!! warning "Reserved keys"
    A two-key mapping of exactly `$type` and `$value` is the wrapper the format uses for tuples, sets, bytes, a `tdu.Dependency`, a `tdu.Matrix` and the `tdu` vector types (see [Value Serialization](#value-serialization)); a user dictionary of that exact shape is reconstructed as the wrapped type on import. Any other dictionary containing `$type` is a plain dictionary. The storage key `$depend` belongs to the format: a key of that name in an operator's own storage is not exported.

### Per-COMP Storage Toggle

Storage export can be disabled per-COMP by setting the `embed_storage_in_tdn` storage key to `false` on the target COMP, or globally via Embody's `Embedstorageintdxns` parameter. When disabled, the `options.include_storage` field is `false` and operator storage entries are omitted — except for Embody control keys (`embed_dats_in_tdn`, `embed_storage_in_tdn`) which are always preserved to maintain round-trip fidelity of export preferences.

### Format

```yaml
- name: my_comp
  type: baseCOMP
  storage:
    count: 42
    label: hello
    items: [1, 2, 3]
    config: {key: value}
    coords: {$type: tuple, $value: [10, 20]}
    tags: {$type: set, $value: [a, b, c]}
    raw: {$type: bytes, $value: AAEC/w==}
```

### Value Serialization

Python types that map directly to JSON are stored as-is. Non-JSON types use a `$type`/`$value` wrapper:

| Python Type | JSON Representation |
|-------------|---------------------|
| `str`, `int`, `bool` | Direct JSON value |
| `float` | Direct JSON value, exact and always a float (`20.0`, never `20`). Through Embody v6.3.14 a whole float was written as an integer and a long one rounded to 10 decimals. |
| `None` | `null` |
| `list` | JSON array (recursive) |
| `dict` | JSON object (recursive, string keys only) |
| `tuple` | `{"$type": "tuple", "$value": [...]}` |
| `set` | `{"$type": "set", "$value": [...]}` (sorted for determinism) |
| `bytes` | `{"$type": "bytes", "$value": "<base64>"}` |
| `tdu.Dependency` | `{"$type": "Dependency", "$value": <its value>}` (read with `peekVal`; comes back as a new `tdu.Dependency`). *Embody v6.3.15.* |
| `tdu.Matrix` | `{"$type": "Matrix", "$value": [16 numbers]}` (its `vals`). *Embody v6.3.15.* |
| `tdu.Vector`, `tdu.Position` | `{"$type": "Vector", "$value": [x, y, z]}` (`Position` likewise). *Embody v6.3.16.* |
| `tdu.Quaternion` | `{"$type": "Quaternion", "$value": [x, y, z, w]}`. *Embody v6.3.16.* |
| `tdu.Color` | `{"$type": "Color", "$value": [r, g, b, a]}`. *Embody v6.3.16.* |
| operator | `{"$type": "OP", "$value": "<path>"}`: its path from the operator whose storage holds it (`.` itself, `./child`, `../sibling`), so it names the rebuilt operator, as TouchDesigner remaps one when it copies a COMP. One that is not there on import comes back `None`, with a WARNING. *Embody v6.3.16.* |

Values that cannot be serialized to JSON (threading objects, NumPy arrays, custom class instances) are left out of the file. The export says so once per session for each key and type, at WARNING: `Storage "<key>" on <path> holds a <type> a .tdxn cannot carry`; repeats log at DEBUG.

### Skipped Keys

The following storage keys are never exported — runtime and session state managed by Embody, grouped by what each family holds:

| Category | Keys |
|----------|------|
| Embody runtime / UI state | `_git_root`, `envoy_running`, `envoy_shutdown_event`, `claudius_running`, `expanded_paths`, `expand_order`, `git_status`, `manage_file_path`, `visible_count`, `hover`, `pressed`, `_tip_trace` |
| Dirty-detection baselines | `_tdn_fingerprints` |
| Strip and restore markers | `_tdn_stripped_paths`, `_tdn_rel_path`, `_pending_tox_restore`, `_pending_tdn_restore` |
| Lifecycle flags | `_suppress_dialogs`, `_init_complete`, `_start_in_progress`, `_release_hook_active`, `_tdn_restore_failures` |
| Test-runner bookkeeping | `_test_saved_filecleanup`, `_test_saved_toxdropexpr`, `_test_saved_status`, `_smoke_test_responses`, `test_results`, `cp_summary`, `_test_run_active`, `_test_run_owner` |
| Loop generation counters | `_watchdog_gen`, `_clip_watch_gen`, `_shortcut_rec_gen`, `_convoy_gen` |

Two families are worth understanding rather than just listing. The **restore markers** are per-`.toe` recovery state: a serialized `_tdn_rel_path` would make every pasted copy claim the original's file, and a serialized `_pending_tdn_restore` would be replayed by Phase 6a on every import, re-importing the child from a baked ref path forever. The **generation counters** are bumped on every extension reinit purely so a previous instance's pending `run()` tick retires itself; because they change constantly, exporting them rewrote several lines of committed `.tdxn` files on every save.

### Startup Storage

TouchDesigner supports `storeStartupValue(key, value)` — values that reset to their initial state on every project open, regardless of what they were when the file was saved. TDXN supports this via an optional `startup_storage` field:

```yaml
- name: my_comp
  type: baseCOMP
  storage: {runtime_count: 0}
  startup_storage: {version: 1, default_mode: auto}
```

On import, keys in `startup_storage` are restored via `storeStartupValue()`, while keys in `storage` use `store()`.

**Export limitation:** TouchDesigner provides no API to introspect which storage keys were set with `storeStartupValue()` vs `store()`. During automatic export, all entries go into `storage`. The `startup_storage` field must be populated manually or by tools that know the intent (e.g., code generators, StorageManager-aware exporters).

### Import Behavior

Storage is restored during Phase 6a (after DAT content, before positions). Keys in `storage` are restored via `op.store(key, value)`. Keys in `startup_storage` are restored via `op.storeStartupValue(key, value)`. `$type` wrappers are deserialized back to their Python types. Unknown `$type` values are treated as plain dicts with a warning logged.

Each entry of `$depend` is rebuilt as its TDStoreTools class and stored under its key. A `DependDict` already there (a `StorageManager` that initialised first holds on to its own) is refilled in place with the file's values, never replaced, and keys the file lacks are left as they are. A reader older than `$depend` restores it as one plain dictionary under that key and leaves the `StorageManager`'s own key unset, so the extension starts from its defaults.

The [skip list](#skipped-keys) is applied on import as well: a skipped key found in a `.tdxn` is ignored rather than restored. A stale entry written by an older build therefore dies on the next round-trip instead of ratcheting forward forever.

---

## Children and Hierarchy

COMPs can contain child operators. These are stored in the `children` array, which contains nested operator objects following the exact same schema:

```yaml
- name: container1
  type: baseCOMP
  children:
  - name: noise1
    type: noiseTOP
  - name: null1
    type: nullTOP
    position: [300, 0]
    inputs:
    - noise1
```

Note that `container1` omits `position` (defaults to `[0, 0]`) and `noise1` also omits `position`. Only `null1` at `[300, 0]` includes its position.

Every child is written, an untouched one as a bare `name`/`type` entry like `noise1` above. Not written as children: annotations (they go to `annotations`), Embody's own operators, TouchDesigner's system paths, a COMP carrying the exclude tag directly under the exported COMP, and a duplicate of a docked companion DAT. [Boilerplate Omission](#boilerplate-omission) drops a DAT's text, never its entry.

On import, a `children` array is the whole content of the COMP it sits on: operators TouchDesigner creates inside a new COMP of that type (the `torus1` in a Geometry COMP) are removed before the listed ones are built. `children: []` is written for an emptied COMP of such a type, so what its author deleted stays deleted. An entry with no `children` key keeps what TouchDesigner creates; files written before Embody v6.3.13 have none on an empty COMP. An explicit `children: []` is read this way in a file of any age, hand-written ones included. A `tdn_ref` or `tox_ref` entry has no `children`: its content comes from the file it names. The importer reads a `children` key with no value (`children:`) as no key; Embody never writes one.

The same holds for a DAT TouchDesigner docks to a new operator (a Timer CHOP's callbacks DAT, a GLSL TOP's info DAT). Import removes one the file has no entry for (Phase 3.5) when the file shows its author removed it, in either of two ways: no host parameter that named it at creation names it now; or the file was written by Embody v6.3.13 or later, which writes an entry for every docked DAT that exists, and the host's entry writes every parameter that names one of its companions. A bare hand-written `name`/`type` entry, and an older file whose host still names the DAT, keep it. Two operator types have a companion no parameter names at all, a Sync Out CHOP and a DirectX Out TOP (their info DAT; measured across every type on build 2025.33230): from Embody v6.3.15 a file that lists every child and has no entry for that DAT removes it, hand-written host entries included. When editing a file Embody v6.3.13 or later wrote, a host entry that writes a companion-naming parameter (`callbacks: timer1_callbacks`) needs the companion's own entry beside it (with `dock: timer1` to keep it docked), or the import removes the DAT.

An entry that names a docked DAT TouchDesigner spawns is applied to that DAT, so its entry says only what differs from its type's defaults. Where TouchDesigner spawns it away from a default (a GLSL TOP's pixel DAT has Edit/View Extension at `frag`, its info DAT has `op` set to the host), the export always writes that parameter, at the default too; an entry written by hand that leaves it out keeps what TouchDesigner made. An entry of another type than the spawned DAT (a Ramp TOP's `ramp1_keys` kept as a Script DAT) replaces it (v6.3.15; earlier builds kept the spawned type).

Nesting is recursive — COMPs inside COMPs can have their own `children`. The optional `max_depth` export parameter limits recursion depth (`null` means unlimited). COMPs may also contain an `annotations` array alongside `children` — see [Annotations](#annotations).

### Nested TDXN-Externalized COMPs

When a parent TDXN file contains `children` for a child COMP that has its **own** TDXN externalization entry in the externalizations table, the child's `children` array is **skipped during import**. The child COMP shell is still created (its operator definition — name, type, position, parameters — is applied), but its internal network is **not** populated from the parent's snapshot. The child's own `.tdxn` file is the source of truth for its contents.

This prevents a common problem: if a child COMP is updated and re-exported to its own `.tdxn` file, but the parent is not re-exported, importing the parent would silently overwrite the child with stale data. By skipping nested TDXN children, each `.tdxn` file owns exactly one level of the hierarchy.

**What this means in practice:**

- **Export** writes a [`tdn_ref`](#comp-references-tdn_ref) pointer in place of the child's `children`. An `embed_all` export still writes the full recursive hierarchy, for a self-contained portable snapshot.
- **Import** detects child COMPs with their own TDXN entries and skips their children. A log message is emitted for each skipped child (e.g., `Skipping children of /project/parent/child — has its own TDXN externalization`).
- **Reconstruction on project open** imports parents before children (sorted by path depth). Combined with the skip logic, this means each COMP's network is populated exactly once, from its own authoritative `.tdxn` file.

If a child COMP is removed from the externalizations table (no longer tagged for TDXN), its `children` array in the parent TDXN will be imported normally — no special handling needed.

### COMP References (`tdn_ref`)

*Added in TDXN v1.2.*

When a parent COMP is exported and a child COMP has its own TDXN externalization, the parent's operator definition for that child includes a `tdn_ref` field instead of a `children` array:

```yaml
- name: audio_mixer
  type: baseCOMP
  tdn_ref: Embody/project1/audio_mixer.tdxn
  position: [600, 0]
```

| Field | Type | Description |
|---|---|---|
| `tdn_ref` | `string` | Relative file path from the externalization folder to the child's `.tdxn` file. Includes the COMP name in the path for cross-validation. |

**Mutually exclusive with `children`**: When `tdn_ref` is present, the operator definition does not contain a `children` array. The COMP's internal network is defined entirely in the referenced file.

**A tag with no row is content**: the reference is written only when the externalizations table has a row for the child (this holds for `tox_ref` too). A COMP that carries the TDXN or TOX tag and has no row, such as a copy of a tracked COMP before the next Update gives it a file of its own, is written like any other COMP: its `children` go into the parent's file, and the export logs a **WARNING** naming it once per session. The save-time content checks and the dirty check use the same rule, so they look inside it. Embody v6.3.13 and earlier wrote such a COMP with neither a reference nor `children`, and it rebuilt empty.

**Placement only**: the entry records how the COMP sits in its parent (name, type, built-in parameters and sequences, flags, position, size, color, comment, tags, storage, wires, dock) and carries **no `custom_pars`** and no custom-parameter sequences. The child's own file holds them at its root, and import [Phase 0](#import-process) creates them before the child's operators, so anything inside the COMP finds them while it builds. While the referenced file is missing from disk the entry keeps the copy, since it is the only one. A second copy in the parent was overwritten on every import and changed the parent file whenever a value changed.

**Resolution**: On import, the importer creates the COMP shell (name, type, position, parameters, flags) and marks it with a `_pending_tdn_restore` storage key holding the ref path. [Phase 8.6](#import-process) then imports the referenced `.tdxn` into that shell **in the same import**, re-entering the importer so deeper nesting recurses naturally; an ancestor-chain guard refuses a true ref cycle (`A.tdxn` -> `B.tdxn` -> `A.tdxn`) while two sibling shells pointing at the same file both fill. A nested externalized COMP is therefore never left empty by an import — an empty shell reads as changed content and the next automatic export would overwrite the child's own good `.tdxn`.

Two callers pass `restore_tdxn_shells=False` and skip Phase 8.6: **startup reconstruction** (`ext.Embody.reconstructTDXNComps`) and the **post-save restore**. Their own depth-sorted loops already import every tracked TDXN COMP exactly once, parents before children, so filling shells inline would import the same files twice. In that mode the markers are only cleared, never acted on.

**Cross-validation**: The `tdn_ref` value is checked against two independent sources:

1. **Externalizations table**: The child COMP's path must have an entry with `strategy='tdxn'` and a matching `rel_file_path`.
2. **Disk**: The referenced `.tdxn` file must exist at the resolved absolute path.

Mismatches produce warnings, not errors — the COMP shell is always created regardless. This ensures graceful degradation when files are moved or the table is out of sync.

**Backward compatibility**:

- Files **without** `tdn_ref` (TDXN v1.1 and earlier) continue to work. The existing `_stripNestedTDNChildren` mechanism handles them via the externalizations table.
- Files **with** `tdn_ref` imported by an older Embody that doesn't recognize the field will silently ignore it. The `_stripNestedTDNChildren` path handles the nested COMP correctly as a fallback.
- The `embed_all=True` export option suppresses `tdn_ref` and inlines all children, producing a fully self-contained file regardless of child externalization status.

### TOX References (`tox_ref`)

*Added in TDXN v1.4.*

The same ownership principle applies when a child COMP is externalized as `.tox` instead of `.tdxn`. The parent's operator definition for that child includes a `tox_ref` field instead of a `children` array:

```yaml
- name: wave_speed
  type: sliderCOMP
  tags:
  - tox
  tox_ref: Embody/project1/wave_speed.tox
  position: [475, 425]
```

| Field | Type | Description |
|---|---|---|
| `tox_ref` | `string` | Relative file path from the externalization folder to the child's `.tox` file. |

**Mutually exclusive with `children`**: When `tox_ref` is present, the operator definition does not contain a `children` array. The COMP's internal network is defined entirely in the referenced `.tox` file. This prevents the parent `.tdxn` from duplicating the contents of the child `.tox`, which would otherwise pollute `type_defaults` with the child's internal operator types and bloat the parent file.

**Resolution**: On import, the importer creates the COMP shell (name, type, position, parameters, flags) but does not populate its children. `externaltox` is **not** present in the parent `.tdxn`'s parameter dict (on a tracked COMP it is Embody's, and excluded from TDXN export). Instead, the importer stores the `tox_ref` path on the new shell as `_pending_tox_restore` storage, then a post-import phase (`_restoreTOXShells`) sets `externaltox` from that marker and calls `_reloadTox` to load the `.tox` content immediately. This means the `.tox` content is fully restored after import — both for runtime imports (e.g. `import_network` via MCP) and for project-open reconstruction. `ext.Embody.restoreTOXComps` (frame 45) still handles the case where the parent `.tdxn` is not re-imported and the table is the only source.

**No `custom_pars`**: like a `tdn_ref` entry, a `tox_ref` entry records only placement. Reloading a `.tox` with Reload Custom Parameters on (the default, and TDXN never exports it, so a rebuilt shell always has it) replaces the COMP's custom parameters and their values with the file's own (verified on TouchDesigner 2025.33230), so a copy in the parent was overwritten.

**TOX vs TDXN, when to use which**:

- **TOX**: opaque binary encapsulation. The `.tox` is a single self-contained file, fast to load, but not git-diffable. Suitable for palette widgets, third-party COMPs, and anything where you don't need text-level review of internals.
- **TDXN**: text/YAML snapshot of the network. Fully git-diffable. Use this when you want pull requests to show changes to the COMP's internals.

Both strategies receive the same ownership treatment in parent `.tdxn` files — neither embeds children into the parent. The strategy choice is about the **child file format**, not whether the parent embeds.

**Backward compatibility**:

- Pre-v1.4 `.tdn` files that embedded TOX children's contents still import correctly: on import, `_stripNestedTOXChildren` consults the externalizations table and clears any embedded `children` for TOX-tagged paths. The COMP shell is created and `ext.Embody.restoreTOXComps` loads from the `.tox` file.
- Files **with** `tox_ref` imported by an older Embody that doesn't recognize the field will silently ignore it. The strip path handles the nested COMP correctly as a fallback.
- The `embed_all=True` export option suppresses `tox_ref` and inlines all children.

### Palette Clones

COMPs that originate from the TouchDesigner palette (e.g. `abletonLink`, Widget components, anything under `Samples/Palette/`) are detected and marked with `"palette_clone": true`. Their children are **not** exported because TouchDesigner automatically recreates them from the palette source when the project loads.

**Parameter handling for palette clones**: During export, parameters are compared against two baselines — the built-in default (`p.default`) and the clone source's actual value. If a parameter matches `p.default` but differs from the clone source, it is still exported. This prevents user-set values from being silently dropped when they happen to match the built-in default but not the clone source (e.g., a `buttontype` whose `p.default` is `"momentary"` but whose clone source is `"toggledown"`). A custom parameter of a black-boxed palette clone that the file leaves at its default is set to that default on import, since the parameter comes from the clone master holding the master's value (the lister ships Allow Undo on; a clone with it off came back on through 6.3.13). The `clone` and `enablecloning` parameters are always excluded — TD auto-sets these during rebuild.

#### Palette Detection

Detection uses two strategies:

1. **Palette catalog** (primary): Embody ships a catalog at `embody/Embody/palette_catalog.tsv` built by scanning every `.tox` in TD's installed palette directory. The catalog records each component's `name`, `OPType`, and `min_children` count (264 entries for TD 099.2025.32280). A COMP is detected as a palette if its name matches a catalog entry, its `OPType` matches, and it has at least `min_children // 2` children (a floor that tolerates user modifications while rejecting empty user COMPs that happen to share a palette name).
2. **Clone expression heuristic** (fallback): if the `clone` parameter points to `/sys/` or references `TDBasicWidgets`, `TDResources`, or `TDTox`, the COMP is detected as a palette. Catches cases where the catalog doesn't cover the current TD build. **Exception**: paths and expressions under `/sys/TDTox/defaultCOMPs/` are explicitly excluded. That directory holds TD's native-operator templates — every freshly-created `buttonCOMP`, `panelCOMP`, etc. clones from there by default, and those are stock types, not palette components. Export them as regular COMPs.

A detected COMP is treated as palette boilerplate only when TouchDesigner can refill it: Enable Cloning is on and its `clone` parameter resolves to a live master. A COMP that merely shares a palette component's name and size has no such master and is ordinary content: it exports in full, never prompts, and can be externalized.

The catalog is loaded into memory by `CatalogManagerExt.EnsureCatalogs()` at startup from the shipped TSV (skipping a runtime scan) or from `.embody/catalog_<build>.json` if already cached locally.

#### Palette Handling

When the export path encounters a detected palette COMP, the `Tdxnpalettehandling` parameter on Embody's TDXN page decides what to do:

| Value | Behavior |
|---|---|
| `Ask` (default) | On first encounter of each palette COMP, prompts with four buttons: **Black Box** (this COMP), **Full Export** (this COMP), **Black Box for All** (flips the project-wide par), **Full Export for All** (flips the project-wide par). The per-COMP decision is persisted via `comp.store('_tdn_palette_handling', 'blackbox'|'fullexport')` so subsequent exports don't re-prompt. |
| `Black Box` | Always emit `"palette_clone": true` with parameter overrides only. Children are re-dropped from the palette on import. Correct for stock palette COMPs; lets upstream palette updates from Derivative flow through on round-trip. |
| `Full Export` | Always export all internal children as if the COMP were a regular user COMP. Use when you've heavily customized the palette internals and need that state preserved across round-trip. |

Per-COMP stored decisions take precedence over the project-wide par. To reset a COMP's stored decision, call `comp.unstore('_tdn_palette_handling')`.

---

### Sibling Clones

An enabled clone (`enablecloning` on, `clone` resolving) whose master is a sibling COMP in the same network exports as its parameters only: `clone`, `enablecloning`, its custom parameter values, and no `children`. On import, Phase 3 sets the clone reference and TouchDesigner refills the COMP from the master before Phase 5 wires its connectors; a final pass (Phase 8.7) pulses a re-sync. A master, a clone that is itself a clone, a clone with an immune node inside it, or a clone whose master lives elsewhere exports in full. So does an enabled clone holding operators its master does not, with a WARNING: the file shows them, but TouchDesigner removes them at its next clone sync and no rebuild restores them (turn Enable Cloning off on it, or externalize it as TOX, to keep them). This is the shape to reach for whenever several COMPs share the same internals: one master, clones that differ only in their custom parameter values (32 mandala layers went from 12 children each in the file to their values, 2026-09-16).

## Annotations

Annotations are visual documentation elements in TouchDesigner networks (comments, network boxes, and annotate panels). They are stored in an `annotations` array at the top level (for root-level annotations) and optionally on each COMP operator (for nested annotations).

```yaml
operators: [ ... ]
annotations:
- name: annot_core
  mode: annotate
  title: Core Tests
  text: Unit tests for core functionality
  position: [-70, -300]
  size: [1070, 660]
  color: [0.5, 0.5, 0.5]
  opacity: 0.8
```

For nested COMPs, `annotations` appears alongside `children`:

```yaml
- name: container1
  type: baseCOMP
  children: [ ... ]
  annotations:
  - name: annot1
    mode: comment
    text: Signal processing chain
```

### Annotation Object

| Field | Type | Required | Condition for inclusion |
|-------|------|----------|------------------------|
| `name` | string | Yes | Always included. The annotation operator's name. |
| `mode` | string | Yes | Always included. One of `"annotate"`, `"comment"`, or `"networkbox"`. |
| `title` | string | No | Only if non-empty. Title bar text (for `annotate` and `networkbox` modes). An entry without one is rebuilt with an empty title (through Embody v6.3.14 it kept the `Annotate` TouchDesigner gives a new annotation). |
| `text` | string | No | Only if non-empty. Body text content. |
| `position` | `[x, y]` | No | Omitted when `[0, 0]` (default). |
| `size` | `[width, height]` | Yes | Always included — annotations have no standard default size. |
| `color` | `[r, g, b]` | No | Background color as it evaluates at export. Always written since Embody v6.3.13; older files omit a color near the old fixed gray. |
| `colorFromNode` | boolean | No | `true` when the background still follows the node color, as on a new annotation. Import then sets the node color to `color` and leaves the background's expression in place. |
| `nodeColor` | `[r, g, b]` | No | The annotation's own node color, when the background does not follow it and it differs from a new annotation's. |
| `opacity` | number | No | Only if different from `1.0`. Background opacity (0.0 to 1.0). |
| `backAlpha` | number | No | Only if different from `1.0`. Background alpha; `0.0` is a value and round-trips. |
| `titleHeight` | number | No | Only if different from `30`. Title bar height. |
| `bodyFontSize` | number | No | Only if different from `10`. Body text size. |
| `utility` | boolean | No | `false` for an annotation that is not a utility operator. Absent means utility, as TouchDesigner creates them. |
| `parameters` | object | No | Every other parameter on the annotation's own pages that differs from a new annotation's (the OP Viewer page, title alignment, word wrap), and any parameter above that holds an expression or bind instead of a constant. Pulse, Momentary and read-only parameters are not written, nor are the parameters every COMP has (Extensions, Common). Same value format as operator [`parameters`](#built-in-parameters). Applied after the keys above; a name that is not one of the annotation's own parameters is ignored. A custom parameter you add to an annotation is not written: the export logs a WARNING that names it. |
| `read_only` | array of strings | No | Built-in parameters whose lock differs from a new annotation's: a name is locked, `-name` unlocked. Same entries as operator [`read_only`](#read-only-parameters); applied after `parameters`. *Embody v6.3.16.* |
| `tags` | array of strings | No | Only if non-empty. |
| `comment` | string | No | Only if non-empty. |
| `storage` | object | No | The annotation's storage where it differs from a new annotation's (its Enclose OPs switch lives there). Same format as [operator storage](#operator-storage); left out when the export carries no storage. *Embody v6.3.15.* |

### Export Behavior

Annotation COMPs (`annotateCOMP`) are serialized **exclusively** to the `annotations` array — never as `operators` entries. The exporter skips any `annotateCOMP` child of a network, even a non-utility one. This matters because TD's stock annotate is a *palette clone* with an extension and ~40 custom parameters: capturing it as a regular operator would dump well over 100 lines of `custom_pars`/`par_templates` per annotation that exactly duplicate (in a far heavier form) what the compact `annotations` entry already records. The `annotations` array is the single source of truth for annotations; the round-trip rebuilds them from it (see Import Behavior).

### Import Behavior

Annotations are created during Phase 7a (after operator positions, before file link restoration). Each annotation is created as an `annotateCOMP` and made a utility operator unless its entry says `utility: false` (TD's native behavior — annotations are utility operators hidden from `.children`).

---

## Value Serialization

All parameter and content values are converted to JSON-safe types using these rules, applied in order:

| Python Type | JSON Output | Rule |
|-------------|-------------|------|
| `None` | string | Converted to empty string `""`. |
| `bool` | boolean | Stored as-is (`true`/`false`). |
| `int` | number | Stored as-is. |
| `float` | number (int) | If the value is a whole number (and fits in 53-bit integer range), it is converted to an integer. E.g., `1.0` becomes `1`. |
| `float` | number (float) | Rounded to 10 decimal places to eliminate floating-point noise. |
| `str` | string | Stored as-is (with `=`/`~` [escaping](#escaping) applied for parameter values). |
| `list` / `tuple` | array | Each element is recursively serialized. |
| Any other type | string | Converted via `str()`. |

**Color values** (`color` field on operators) are rounded to 4 decimal places.

---

## System Exclusions

The following top-level paths and all their descendants are always excluded from export. These contain TouchDesigner system internals that should not be version-controlled:

| Path | Contents |
|------|----------|
| `/local` | Local parameters |
| `/sys` | System operators (Thread Manager, TDJSON, etc.) |
| `/perform` | Performance monitoring |
| `/ui` | UI framework operators |

An operator is excluded if its path equals one of these or starts with one followed by `/` (e.g., `/sys/TDResources` is excluded).

---

## Import Process

Importing a `.tdxn` file reconstructs the network in a pre-phase plus a series of ordered phases. This ordering ensures that dependencies are satisfied — for example, operators must exist before they can be connected, and positions are set last because creating operators may shift existing nodes.

When `clear_first` is set, existing children are destroyed before import — **except** COMPs carrying the exclude tag (the `Tdxnexcludetag` parameter's value, `tdxn_exclude` by default), which are preserved. Excluded COMPs are invisible to TDXN (absent from the `.tdxn`), so destroying them would be permanent data loss; the owning app manages their lifecycle instead.

| Phase | Action | Details |
|-------|--------|---------|
| Pre | **Resolve templates and defaults** | If `par_templates` is present, `$t` references in `custom_pars` are expanded to full definitions with value overrides. If `type_defaults` is present, shared properties are merged into each operator (`parameters` via dict merge, `flags`/`size`/`color`/`tags` via whole-value injection; operator-specific values take precedence). Stale entries matching a preserved excluded COMP, and children of nested TDXN/TOX-externalized COMPs, are dropped so their own files stay authoritative. |
| 0 | **Create target custom parameters** | The target COMP's own root-level `custom_pars` that it does not have yet (all of them on a bare shell created from a `tdn_ref`, new ones on a reload) are created and their values set before any child exists, so an extension or expression inside the COMP finds them mid-build. Parameters it already has are left to Phase 9, and Phase 9 does not re-create the ones Phase 0 made. A COMP nested inline in the same file still gets its parameters in Phase 2. |
| 1 | **Create operators** | All operators are created depth-first. COMPs are created first so their children can be placed inside them. A DAT docked to a Script operator gets its text here, ahead of phase 6: reading a Script operator's data cooks it, even in a COMP that is not cooking, and a cook under TouchDesigner's template callbacks adds the template's `Valuea` and `Valueb`. A locked OP Viewer TOP is locked as it is created, before phase 3 points it at anything: locked later, TouchDesigner renders what it views to capture it, and a Size from Window panel takes the viewer's size (*Embody v6.3.16*). |
| 2 | **Create custom parameters** | Custom parameter definitions are created on COMPs and on Script operators (pages, types, ranges, menu entries, defaults). An operator whose entry turns its Python flag off has it turned off first: turned off afterwards, TouchDesigner changes every custom Menu's default mode to expression. A Script operator's callbacks build its pages only on a cook that finds none, so with the file's pages in place no setup runs over them and the file's values hold. |
| 2.5 | **Expand sequences** | Built-in/custom parameter sequences (`sequences` key) have their block counts and sequence parameters created before any values are set. *Added in v1.3.* |
| 3 | **Set parameter values** | Both built-in and custom parameter values are applied. `=` prefix sets expression mode, `~` prefix sets bind mode, all other values set constant mode. A custom parameter whose `value`/`values` was omitted (it equalled its default) is seeded from `default` on every component, the first block of a custom sequence included. An absolute OP-reference value inside the document's `network_path` (a sequence block or custom parameter, from an Embody 6.2.56-or-earlier export) is remapped relative to its owner in the destination -- see [OP-Reference Values](#op-reference-values). `enablecloning: false` is applied before `clone`, so a COMP whose cloning is off is never re-synced from its master. A constant on a Pulse or Momentary parameter is ignored. A custom menu value that its `menuSource` does not list yet (the source is a table filled in phase 6, or an operator not created yet) is set once more at the end of the import, after the source is asked again and every parameter the file bound has been read (a menu can list what a parameter bound to it lists, and knows of that parameter only once it was read). A value the menu still does not list is reported in `unapplied_parameters`. |
| 3.5 | **Drop removed companions** | A DAT TouchDesigner docked to a just-created operator is destroyed when the file has no entry for it and shows its author removed it: no host parameter that named it at creation names it now, or the file lists every child (Embody v6.3.13 or later) and the host's entry writes every parameter that names a companion. See [Children and Hierarchy](#children-and-hierarchy). |
| 4 | **Set flags** | Operator flags are applied. Array entries without `-` prefix set the flag to `true`; entries with `-` prefix set to `false`. A CHOP's `export` flag is not turned on here but in phase 9.45: turning it on cooks the CHOP, and a Script CHOP then ran the setup of TouchDesigner's template callbacks before phase 6 had written its own. |
| 5 | **Wire connections** | Operator and COMP connections are established. Source references are resolved (sibling name first, then full path). Array position equals input index. A wire whose source has no output yet (a clone that reads its master's name off a table phase 6 fills) is made at the end of the import. One still without an output, such as an Engine COMP whose engine has not loaded (about 10 seconds), is tried again every 30 frames for about a minute, then logged as a **WARNING** (*Embody v6.3.16*). A retry leaves an input that has been wired in the meantime alone. |
| 6 | **Set DAT content** | Text or table data is loaded into DAT operators. A Set Size table keeps its Rows and Cols, expressions included: TouchDesigner zeroes them and drops their expressions to constants when the cells are written, so an empty sized table (0 rows, 3 columns) once came back 0 by 0. |
| 6a | **Restore storage** | Storage key-value pairs are restored via `op.store()`. `$type` wrappers are deserialized to Python types (tuple, set, bytes, `tdu.Dependency`, `tdu.Matrix`, `tdu.Vector`, `tdu.Position`, `tdu.Quaternion`, `tdu.Color`, an operator); `$depend` entries come back as TDStoreTools containers. |
| 6b | **Lock parameters** | Each entry's [`read_only`](#read-only-parameters) is applied, after every value and sequence block is in. |
| 6c | **Sync legacy fields** | With the Panel Execute DATs this import created turned off, every Text TOP that renders a legacy Field COMP is cooked once: a field takes its text (its `string` table's, written in phase 6) from that TOP on its first cook, which a `.tox` load skips. Then each operator's `panel` text is set; a field that cooked disabled is enabled for that one cook and its Enable parameter put back. A `.tox` load runs no Panel Execute callback, so neither does the import; before, the first cook after a rebuild ran them as if the text had been typed. A Slider or Button COMP needs nothing here: its value is its Value parameters, and its `u`, `v` and `state` panel values only mirror the last click. *Embody v6.3.16.* |
| 7 | **Set positions** | Node positions, sizes, colors, and comments are applied (later phases still follow). Missing position defaults to `[0, 0]`. |
| 7b | **Set docking** | Docking relationships between operators are restored; in a file from Embody v5.0.203 or later an entry with no `dock` is undocked. See [Docking](#docking). |
| 7a | **Create annotations** | Annotations are created from the `annotations` array (top-level and per-COMP). Each annotation is created as an `annotateCOMP`, a utility operator unless its entry says otherwise, then its mode, title, body text, position, size, color, opacity, remaining `parameters`, tags, comment and `storage` are set. |
| 8 | **Restore file links** | File/syncfile parameters are restored on externalized DATs. |
| 8.5 | **Restore TOX content** | `.tox` content is loaded into `tox_ref` shells so their internals are present immediately after import. |
| 8.6 | **Restore nested TDXN content** | `tdn_ref` shells are imported from their own `.tdxn` files (recursively, with an ancestor-chain cycle guard) so their internals are present immediately after import. Skipped by startup reconstruction and the post-save restore, whose own depth-sorted loops import every tracked TDXN COMP exactly once. See [COMP References](#comp-references-tdn_ref). A rebuilt shell that the externalizations table tracks gets its `_tdn_rel_path` recovery pointer back. |
| 9 | **Apply target COMP properties** | The target COMP's own type, custom and built-in parameters, flags, color, tags, and comment are applied — last, so extension reinit triggered by recreating source DATs cannot overwrite them. |
| 9.4 | **Initialise failed extensions** | An extension that was read while its COMP was still being built (by a bind, an expression or another extension) raises on what is not there yet; TouchDesigner then leaves the slot empty and does not try again. Every COMP this import built that has a script error of its own and an extension slot that names a class but holds no instance is initialised again (not while the target's cooking is off, and never a COMP whose own cooking is off). The result lists the ones that still fail as `extensions_failed`. |
| 9.45 | **Bind CHOP exports again** | TouchDesigner binds a CHOP's exports only as its export flag turns on: an export table filled in phase 6, or an operator built later (a nested `tdn_ref` shell, a COMP rebuilt after this one), is never picked up, and a recook does not help. A CHOP this import built gets its flag turned on here, once, instead of in phase 4, and after the extensions of 9.4: a Script CHOP cooks on its own callbacks as the flag turns on, and they may read one. Every CHOP outside the target COMP that drove a parameter inside it before the rebuild has its flag turned off and on again: found live before `clear_first` empties the COMP, or read from the `_tdn_external_exports` storage the save's strip leaves on the COMP. The result lists them as `exporters`; startup reconstruction and the post-save restore bind those once more after every COMP is rebuilt. A parameter the file sets an expression or a constant on, over an export, has that mode put back once the flag is on: turning the flag on hands the parameter to the export. A CHOP exporting through a table (export method by DAT name or index) can take a parameter no channel lists; those are found from the table's rows, each path read as TouchDesigner reads it (beside the CHOP, `..` for its parent). A parameter this import built is never taken for an author's override just because its export has not bound yet. A DAT's export flag binds by itself. |
| 9.5 | **Recook stale errors** | An operator that cooked before its input was wired, or before the DAT its expression reads was filled, keeps that error until it cooks again. Operators this import created, and the target COMP itself, that still report an error and have an input or an expression are force-cooked (not while the target's cooking is off). That includes a COMP with an error on one of its own parameters, such as "Module compilation error" from a read made before the module's DAT was filled: a COMP's own cook runs none of its network. The result lists any still in error as `still_erroring`; startup reconstruction and the post-save restore cook those once more after every COMP is rebuilt, for operators that read into a nested TDXN COMP. |
| 10 | **Warn about locked non-DATs** | Locked TOP/CHOP/SOP/POP operators this import created are logged with their source, after every wire (the target COMP's own external wires included) is restored. The lock is preserved but the frozen data is not (see [Lock Flag Limitation](#lock-flag-limitation)). Startup reconstruction and the post-save restore log only the count, since nested shells are not filled yet. |

The importer accepts either a full `.tdxn` document (with metadata) or just the `operators` array directly.

### Unapplied Parameters

A value, expression, bind or lock the file sets on a parameter the operator does not have, and a custom parameter the file defines that TouchDesigner refuses to create (a name from before its naming rule, such as `PaneIndex` or `value0x`), and a custom menu value its menu never lists, is reported, not dropped: one `WARNING` per operator (the first ten, then a count) and an `unapplied_parameters` entry in the import result, `{operator path: [parameter names]}`. The usual causes are a parameter this TouchDesigner build no longer has, a black-boxed palette clone whose master lacks a custom parameter, and a C++ operator (`cplusplusTOP` and its family) or an Audio VST CHOP whose parameters belong to a plugin that has not loaded. For either, the importer cooks it once and tries again before reporting. On export, a plugin's parameters are written like built-in ones, and each operator's parameters are checked by name, so a parameter the first operator of its type lacked is still written for the next. If the plugin is missing, the values stay in the file only until the next export of that operator, which cannot write parameters the operator does not have.

### Extension Initialization Timing

!!! danger "Extensions initialize BEFORE TDXN import"
    When a TDXN COMP is reconstructed (on project open or after save), the COMP shell is created first and any extensions on it initialize immediately. The TDXN import runs **after** extension initialization, calling `ImportNetwork` with `clear_first=True` — which deletes all children and recreates them from the `.tdxn` file. This means any state set up by `onInitTD` inside the COMP is **overwritten**.

**Timeline on project open:**

| Step | Frame | What happens |
|------|-------|--------------|
| 1 | Early | COMP shell created (exists but empty) |
| 2 | Early | Extension `__init__` runs |
| 3 | End of frame | `onInitTD` fires — network may not exist yet |
| 4 | Frame 60 | `ext.Embody.reconstructTDXNComps` runs `ImportNetwork(clear_first=True)` |
| 5 | Frame 60+ | All children deleted and recreated from `.tdxn` |

**Timeline on save (strip/restore cycle):**

| Step | What happens |
|------|--------------|
| 1 | Pre-save: every TDXN COMP is exported (a childless one too, unless the empty-overwrite guard refuses), then children are stripped from the COMPs that have them. A COMP is not stripped that save when a TDXN COMP inside it did not export |
| 2 | `.toe` saved without TDXN children |
| 3 | Post-save: `ImportNetwork` re-imports children from `.tdxn`, shallowest first; a nested TDXN COMP the strip destroyed is re-imported from its own file. A failed import rolls back to the newest backup only while the COMP is still empty |
| 4 | Extensions may reinitialize during restore |

**Impact:** If an extension's `onInitTD` creates operators, sets parameter values, writes to storage on an operator inside the COMP, or builds any state inside the COMP, that work is destroyed by the import (the rebuilt COMP's own storage survives). This affects extensions that live inside TDXN COMPs **and** extensions whose ownerComp is a TDXN-strategy COMP.

**Solution:** Defer initialization using `run()` with `delayFrames`:

```python
def onInitTD(self):
    run('args[0].postInit()', self, delayFrames=5)

def postInit(self):
    """Runs after TDXN import completes. Safe to set up state."""
    pass
```

The deferred method must be **idempotent** — it will run on every project open, after every save, and on manual reimport. Use a delay of at least 5 frames to ensure all import phases have completed.

For full guidance on writing extensions that coexist with TDXN, see the [Extensions](../td-development/extensions.md#initialization-and-tdxn-import-timing) documentation.

### Version Compatibility

When importing a full `.tdxn` document, the importer checks the metadata fields for compatibility:

- **`version`**: Compared against the current TDXN format version. Because older files remain back-compatible, a warning is logged **only when the file's version is newer** than the running build (the genuinely risky direction, where the file may use schema this build does not understand). Equal or older versions import silently.
- **`td_build`**: Compared against the running TouchDesigner version. An informational message is logged if they differ, since operator types and parameter defaults may vary between TD builds.
- **`build`**: Logged for informational purposes, identifying which save iteration is being imported.

These checks are non-blocking — the import always proceeds regardless of mismatches.

---

## Virtual File System (VFS) — Not Supported

**TDXN does not capture a COMP's Virtual File System, and this is not planned.**
Files embedded in a COMP's VFS — fonts, images, shaders, lookup tables, anything
addressed as `vfs://...` — are **not exported and are lost** when the COMP is
reconstructed from its `.tdxn`.

Verified 2026-09-04: a COMP holding one embedded file exports with no trace of
the file or its payload, and the rebuilt COMP's VFS is empty. Any parameter or
script referencing `vfs://` fails to resolve after reconstruction.

**Why it is excluded.** TDXN's entire purpose is a line-diffable, mergeable text
representation of a network. A VFS holds arbitrary binary payloads; carrying them
inline (base64 or otherwise) would destroy line-level diffability and inflate
files without bound — a single embedded font would dwarf the network it belongs
to, and every re-export would churn the blob.

**What to do instead**, for a COMP that genuinely needs embedded files:

- **Externalize it with the TOX strategy rather than TDXN.** A `.tox` is
  TouchDesigner's own container format and *does* preserve VFS contents
  (verified 2026-09-04: embedded file and payload survive a `.tox` save and
  re-instantiate intact). The trade is the usual one — a `.tox` is binary and
  does not diff.
- **Or keep the assets as real files on disk** beside the project and reference
  them by path. Path-valued parameters round-trip through TDXN normally, so the
  network stays diffable and the assets stay in version control as themselves.

There is no warning-free middle ground: if a COMP carries VFS files and is
externalized as TDXN, those files do not come back.

---

## Round-Trip Guarantees

For most networks, export → import → re-export produces identical `.tdxn` output. The format is designed to be stable across round-trips, with a few documented exceptions.

### Preserved

- **Target COMP metadata** (v1.1+): type, flags, color, tags, comment, storage
- Operator names, types, and hierarchy
- Non-default parameter values (constant, expression, and bind modes)
- Constant OP-reference strings as authored, including unresolved names and patterns (see [OP-Reference Values](#op-reference-values))
- Custom parameter definitions (all fields, all styles)
- Flags, connections, positions, sizes, colors, comments, tags
- Built-in parameter locks (`read_only`) and the values behind them
- Operator storage (serializable entries only — see [Operator Storage](#operator-storage))
- Annotations (mode, title, body text, position, size, color, opacity, every other parameter on the annotation's own pages that differs from a new annotation's, expressions, tags, comment, the utility flag, storage)
- DAT text and table content (byte-for-byte when `include_dat_content` is `true`)
- Float values (stable after the first export — see below)
- Type defaults and parameter templates (re-computed on each export)

### Known Exceptions

**Palette clones** — On first export, a palette-cloned COMP is marked `"palette_clone": true` and its children are skipped. After import, TouchDesigner materializes the children from the clone source. A subsequent re-export will include those children as regular operators. This means the second export is larger than the first. Parameters that match `p.default` but differ from the clone source are preserved (see [Palette Clones](#palette-clones)).

**Color precision** — A node color is compared with the one TouchDesigner gives that operator type at creation in 4 decimals, the precision the file holds, and written when it differs. (Through Embody v6.3.14 a color within `0.01` per channel counted as untouched, so a Button COMP at `0.56` came back at its type's `0.55`.)

**Float precision** — Parameter values are rounded to 10 decimal places on first export (a float in storage is written exactly). This can change the last digits of very precise values (e.g., `3.14159265358979` → `3.1415926536`). After that first rounding, subsequent exports are stable.

**Type defaults recomputation** — Type defaults and parameter templates are recomputed from scratch on each export. If operator populations change between exports (operators added/removed), different properties may qualify as "unanimous" for type_defaults, and different pages may qualify as templates. The final network state is always identical, but the YAML structure may differ.

**Locked non-DAT data** — When a TOP, CHOP, SOP, or POP is locked, TDXN preserves the lock flag but not the frozen pixel, channel, geometry, or point data. After import, the operator is locked but empty. See [Lock Flag Limitation](#lock-flag-limitation).

**Virtual File System** — A COMP's embedded VFS files are never exported and do not survive reconstruction. This is deliberate and permanent; see [Virtual File System (VFS) — Not Supported](#virtual-file-system-vfs-not-supported).

### Intentionally Excluded

The following are never exported and are not considered a loss:

- **Export-mode parameters** — set by the exporting operator, not the parameter itself
- **Header style, and constants on Pulse / Momentary parameters** — no persistent state (an expression or bind on a Pulse / Momentary is exported)
- **COMP externalization parameters** (`reloadtox`, and `externaltox` on a COMP Embody tracks) — COMP `.tox` externalization is managed separately by Embody
- **Transient storage keys** — runtime state used by Embody (`envoy_running`, `_git_root`, etc.)
- **Non-serializable storage values** — threading objects, NumPy arrays, custom class instances

---

## Error Handling

TDXN import is **best-effort** — individual failures should not abort the entire operation. This section describes the expected behavior for developers working with TDXN files.

### Unknown Fields

Developers should ignore unknown fields when parsing TDXN documents. This ensures forward compatibility — a file exported by a newer version of Embody can still be imported by an older version, with unrecognized fields silently skipped.

### Failure Modes

| Situation | Expected behavior |
|-----------|-------------------|
| Unknown field in any object | Ignore it. |
| Missing required field (`name`, `type`) on an operator | Skip that operator silently (no log emitted). |
| Missing connection source (operator not found) | Skip that connection, log a warning. |
| Unrecognized custom parameter `style` | Skip that parameter definition, log a warning. |
| Unrecognized flag name | Ignore it. |
| Parameter the operator does not have | Skip it, log one warning per operator, list it in `unapplied_parameters`. See [Unapplied Parameters](#unapplied-parameters). |
| Operator that cannot be created (a type this TouchDesigner build does not have) | Skip it and its children, log a warning, list it in `not_created` (`path`, `type`, `error`). The import still reports success. |
| Extension that fails to initialise after the import | Log a warning, list the COMP in `extensions_failed`. |
| Invalid parameter value type | Attempt type coercion; if impossible, skip with a warning. |
| Version mismatch (`version`, `td_build`) | Proceed with import. For `version`, log a warning only when the file is newer than the running build; older or equal versions are silent. For `td_build`, log an informational message. |
| Target COMP type mismatch (`type` vs destination) | Log a warning, proceed with import. The file's `type` field is informational — import does not change the destination COMP's type. |
| Unknown `$t` template reference | Log a warning, skip that page. |
| Missing `type_defaults` entry for a type | No-op (operator uses its own properties). |
| Non-serializable storage value on export | Skip that value; WARNING once per session for each key and type, DEBUG after. |
| An operator that cannot be read during an asynchronous export | The export fails as a whole and writes no file. |
| Unknown `$type` in storage on import | Treat as plain dict, log a warning. |
| Failed `store()` call on import | Skip that key, log a warning. |

### General Principle

Log warnings for skipped items where practical (a few malformed cases, like an op-def missing `name`/`type`, are skipped silently) so the developer can inspect the result. Never abort an entire import because a single operator, parameter, or connection failed — the partial result is more useful than no result.

---

## Complete Example

A realistic `.tdxn` file demonstrating all major features:

```yaml
format: tdxn
version: '2.2'
build: 3
generator: Embody/6.0.4
td_build: '2025.32050'
network_path: /
type: baseCOMP
options:
  include_dat_content: true
  include_storage: true
type_defaults:
  baseCOMP:
    parameters:
      resizecomp: =me
      repocomp: =me
par_templates:
  about:
    - {name: Build, style: Int, label: Build Number, readOnly: true}
    - {name: Version, style: Str, label: Version, readOnly: true}
operators:
  - name: controller
    type: baseCOMP
    color: [0.2, 0.4, 0.8]
    comment: Main controller
    tags: [core]
    custom_pars:
      Controls:
        - name: Speed
          style: Float
          default: 1
          max: 10
          clampMin: true
          normMax: 5
          value: 2.5
        - name: Mode
          style: Menu
          menuNames: [linear, ease, bounce]
          menuLabels: [Linear, Ease In/Out, Bounce]
          value: 1
        - name: Color
          style: RGB
          clampMin: true
          clampMax: true
          values: [1, 0.5, 0]
      About:
        $t: about
        Build: 3
        Version: 1.0.0
    flags: [viewer]
    comp_inputs: [renderer]
    children:
      - name: noise1
        type: noiseTOP
        parameters:
          type: sparse
          amp: 0.8
          period: 2
          monochrome: true
          resolutionw: 1920
          resolutionh: 1080
      - name: level1
        type: levelTOP
        position: [300, 0]
        parameters:
          opacity: =parent().par.Speed / 10
        inputs: [noise1]
        flags: [display]
      - name: config
        type: tableDAT
        position: [0, -200]
        dat_content:
          - [key, value]
          - [resolution, 1920x1080]
          - [fps, '60']
        dat_content_format: table
        flags: [lock]
      - name: script1
        type: textDAT
        position: [300, -200]
        dat_content: |
          # Initialize
          print('Controller ready')
        dat_content_format: text
  - name: renderer
    type: baseCOMP
    position: [500, 0]
    size: [300, 150]
    custom_pars:
      About:
        $t: about
        Build: 1
        Version: 0.9.0
```

Key observations:

- **`type_defaults`**: Both `baseCOMP`s share `resizecomp` and `repocomp` expressions, so those are hoisted out of individual operators
- **`par_templates`**: The "About" page definition is shared between `controller` and `renderer`, with different values
- **Expression shorthand**: `=parent().par.Speed / 10` instead of a nested `{expr: ...}` mapping
- **Flags as arrays**: `[viewer]`, `[display]`, `[lock]`
- **Simplified connections**: `[noise1]` instead of a list of `{index: 0, source: noise1}` mappings
- **Optional position**: `noise1` at `[0, 0]` omits `position`; `controller` at `[0, 0]` also omits it
- **Compact formatting**: Short numeric/string vectors like `[300, 0]`, `[0.2, 0.4, 0.8]`, `[core]` use inline YAML flow style

---

## Changelog

| Version | Date | Changes |
|---------|------|---------|
| 1.0 | 2026-02-19 | Initial release with 8 format optimizations: expression shorthand (`=`/`~` prefixes), flags as arrays, page-grouped custom parameters, type defaults, parameter templates, optional position, simplified connections, compact formatting. |
| 1.0 | 2026-02-22 | Extended `type_defaults` to support `flags`, `size`, `color`, and `tags` in addition to `parameters`. Backward-compatible: old importers ignore unknown keys, new importers handle files without the new keys. |
| 1.0 | 2026-03-01 | Added annotation support (`annotations` array at top level and per-COMP). Added Phase 7a to import process. Removed `file`/`syncfile` from SKIP_PARAMS so DAT file references are preserved in TDXN exports. Pre-save now auto-exports current state before stripping TDXN COMPs. |
| 1.3 | 2026-04-07 | Added built-in parameter sequence support (`sequences` key on operator objects). Operators with resizable parameter blocks (mathmixPOP, glslPOP, attributePOP, constantCHOP, etc.) now round-trip correctly. Added Phase 2.5 to import process. Sequence parameters excluded from `type_defaults` compression and `_buildParCache`. |
| 1.4 | 2026-05-XX | Added `tox_ref` for COMPs with their own TOX externalization (relative path to the child's `.tox`, mutually exclusive with `children`). |
| 1.5 | 2026-06-10 | A text DAT's `dat_content` may now be an **array of line-strings** (multi-line) as well as a plain string (single-line), rejoined with `\n` on import. Keeps `.tdxn` files readable and git-diffable line-by-line. Import is fully back-compatible with the v1.x string form. The version-mismatch warning now fires only when the file is newer than the running build. |
| 2.0 | 2026-06-10 | The on-disk format is now **YAML** (a strict JSON superset). Multi-line `dat_content` reverts to a **plain string** rendered as a YAML literal block scalar (`|`), preserving exact trailing newlines via `\|`/`\|-`/`\|+` chomping. Importers parse json-first (BOM/whitespace-stripped), so legacy tab-indented JSON `.tdn` (v1.x/v1.5) still load losslessly with no migration gate. Auto-created default docked compute DATs are no longer serialized (TD recreates them on import). Files are roughly 17% smaller and read top-to-bottom without escaped newlines. MIME type is now `application/yaml`. |
| 2.1 | 2026-09-04 | Several custom-parameter definition fields (`default`, `min`, `max`, `readOnly`, `enable`, ...) may be a per-component array when a tuplet's components disagree. No structural change. |
| 2.2 | 2026-10-08 | `tdn_ref` and `tox_ref` entries no longer carry the child's `custom_pars` or their sequences: the child's own file owns them. No structural change. |
