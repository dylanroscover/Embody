# YAML Schema

`.tdxn` files are YAML -- and so is this schema. `tdxn.schema.yaml` follows the [draft 2020-12 schema standard](https://json-schema.org) for validating structure and driving editor auto-completion.

## Schema File

The schema is available at [`tdxn.schema.yaml`](../tdxn.schema.yaml) in the repository.

You can reference it from the top of your `.tdxn` files for editor support:

```yaml
# yaml-language-server: $schema=https://raw.githubusercontent.com/dylanroscover/Embody/main/docs/tdxn.schema.yaml
format: tdxn
version: '2.0'
# ...
```

## What the Schema Validates

- **Document structure**: Required fields (`format`, `version`, `generator`, `td_build`, `network_path`, `options`, `operators`)
- **Operator objects**: Name, type, position, size, color, parameters, flags, connections, children
- **Custom parameters**: Page-grouped format, template references (`$t`), all 32 parameter styles
- **Type defaults**: Per-type shared properties (parameters, flags, size, color, tags)
- **Parameter templates**: Reusable custom parameter page definitions
- **Annotations**: Mode, title, text, position, size, color, opacity, extra parameters, tags, comment
- **Value types**: Constants (string, number, or boolean), plus expression (`=` prefix) and bind (`~` prefix) string shorthands
- **DAT content**: Both text and table formats

## Using with VS Code

With the [YAML extension](https://marketplace.visualstudio.com/items?itemName=redhat.vscode-yaml) installed, add this to your VS Code `settings.json`. The `files.associations` entry is what makes VS Code treat `.tdxn` files as YAML (they are not a built-in YAML extension) -- without it the YAML extension never activates on your `.tdxn` files and the schema does nothing:

```json
{
  "files.associations": {
    "*.tdxn": "yaml",
    "*.tdn": "yaml"
  },
  "yaml.schemas": {
    "./docs/tdxn.schema.yaml": ["*.tdxn", "*.tdn"]
  }
}
```

Both extensions are listed on purpose: networks externalized before Embody 6.1 keep the `.tdn` name and stay valid indefinitely, so a project can hold a mix. The schema file was renamed `tdn.schema.yaml` -> `tdxn.schema.yaml` in 6.2.30, and its `$id` moved with it. An editor still wired to the old raw URL gets a 404, not a stale schema -- repoint it at the URL above.

## Schema Overview

The schema defines these key structures:

### Top-Level Document

```
tdxn
├── format: "tdxn" | "tdn"
├── version: string
├── build: integer | null
├── generator: string
├── td_build: string
├── source_file: string (untracked exports only)
├── exported_at: date-time (untracked exports only)
├── network_path: string
├── options
│   ├── include_dat_content: boolean
│   └── include_storage: boolean
├── type_defaults: { type → properties }
├── par_templates: { name → [definitions] }
├── operators: [operator]
└── annotations: [annotation]
```

When the document represents a single COMP (not a whole project), that COMP's own properties also appear at the root -- `type`, `custom_pars`, `parameters`, `flags`, `color`, `tags`, `comment`, and `storage` (same shapes as on an operator).

### Operator Object

```
operator
├── name: string (required)
├── type: string (required)
├── position: [x, y]
├── size: [width, height]
├── color: [r, g, b]
├── comment: string
├── tags: [string]
├── dock: string  (name of the op this one is docked to)
├── parameters: { name → value }
├── custom_pars: { page → [definition] | {$t, ...values} }
├── flags: [string]
├── storage: object
├── startup_storage: object
├── inputs: [string | {source, out} | null]
├── comp_inputs: [string | {source, out} | null]
├── dat_content: string | [string] | [[string]]
├── dat_content_format: "text" | "table"
├── children: [operator]
├── annotations: [annotation]
├── sequences: { name → [blocks] }
├── dat_read_only: true
├── palette_clone: true
├── tdn_ref: string  (mutually exclusive with children — points to child .tdxn)
└── tox_ref: string  (mutually exclusive with children — points to child .tox)
```

A few fields also accept a legacy shape for back-compatibility (e.g. `inputs`/`comp_inputs` as `[{index, source}]`, `flags` as `{flag: boolean}`, a flat `custom_pars` array); the [Specification](specification.md) lists these with their inclusion conditions.

### Annotation Object

```
annotation
├── name: string (required)
├── mode: "annotate" | "comment" | "networkbox" (required)
├── title: string
├── text: string
├── position: [x, y]
├── size: [width, height] (required)
├── color: [r, g, b]
└── opacity: number
```

For the complete field reference with inclusion conditions and default values, see the [Specification](specification.md).
