# Troubleshooting

## Verbose (Debug) Logging

For verbose path logging and troubleshooting, turn on the **Verbose** parameter on the Embody COMP (or from code, `op.Embody.par.Verbose = True`). This unblocks all `DEBUG`-level messages — including detailed externalization path resolution — which are otherwise suppressed. With Verbose on they flow to the log FIFO, to the log file (in your Log Folder, `logs` by default), and to the textport when **Print** is enabled.

## Common Issues

### Timeline Paused

Embody requires the timeline to be running. A warning will appear in the textport if the timeline is paused. Resume the timeline to restore normal operation.

### Clone/Replicant Operators

Clones and replicants cannot be externalized. Embody will show a warning if you try to tag them. This is by design — these operators are managed by TouchDesigner's clone system.

### Engine COMPs

Engine, time, and annotate COMPs are not supported for externalization.

### File Path Conflicts

If you see warnings about duplicate file paths, this means two operators are pointing to the same external file. See [Duplicate Path Handling](externalization.md#duplicate-path-handling) for resolution options.

### Externalization Not Updating

If externalized files aren't updating on save:

1. Check that the operator is tagged (look for the tag indicator)
2. Verify the operator is marked as dirty
3. Try a manual update with ++ctrl+shift+u++
4. Check the textport/logs for error messages

### Content Missing After a Save or Reopen (TDXN)

If something inside a TDXN-managed COMP comes back empty after a save or a reopen:

1. **A DAT is empty**: unexternalized, editable DAT content is always written into the `.tdxn`. A DAT that comes back empty is either generated (TouchDesigner regenerates its content on cook, so it is written as `dat_read_only`) or tagged `tdxn_exclude:dat_content`. Check the log for a **WARNING** naming it, such as a skipped duplicate companion.
2. **Storage is missing**: turn on **Embed Storage** (`Embedstorageintdxns`), or the COMP's **Embed storage in tdxn** toggle in the tagging menu. In Roundtrip mode the save logs a **WARNING** when it will lose storage. A value no file can hold (an operator, a NumPy array, an object of your own class) is left out and named once per session: **"Storage "..." on ... holds a ... a .tdxn cannot carry"**. Keep such a value somewhere it can be rebuilt from, or store what it was built from. What a `StorageManager` keeps (TDStoreTools) is written and comes back.
3. **Check the Content Safety parameter**: when set to *Never Warn* (`ignore`), a save logs nothing about content the `.tdxn` cannot hold. Use *Warn Each Save* (`ask`) to see it.

See [Content Safety](externalization.md#content-safety-save-time-check) for details on how the safety check works.

### "Is Tagged for Its Own File but Has No Row"

**"... is tagged for its own file but has no row in the externalizations table"** (a **WARNING** on export): the COMP carries the TDXN or TOX tag, and Embody tracks no file for it. This is what a copy of a tracked COMP looks like until Embody gives it a file of its own. Nothing is lost: its contents are written into the parent's `.tdxn` until then. Run **Update** (++ctrl+shift+u++) to give it its own file, or remove the tag if it should stay part of the parent. Embody 6.3.13 and earlier wrote such a COMP with no contents at all, so it came back empty after a rebuild.

If the same export also logs **"Could not read the externalizations table"**, every tagged COMP was read as having no row and was written into its parent. Nothing is lost, and the next export puts each one back in its own file; report the log line if it repeats.

### A Save Logged "Was Not Answered" or "Content Check Failed"

A save never shows a dialog: TouchDesigner has the `.toe` open for writing, and a modal then can freeze the save. A prompt that would have appeared takes its safe default instead, and the save logs what it did -- a **WARNING** in the log, also listed in `get_job_status(job_id)["warnings"]` for a `save_project` job:

- **"Palette handling was not answered for N clone(s) during this save"**: those palette components were exported as black boxes (a reference only), so any changes made inside them are not in the `.tdxn`. Set **Palette Handling** (`Tdxnpalettehandling`), or choose per COMP, to decide.
- **"Duplicate Paths Detected was not answered"**: operators sharing one externalized file path were auto-resolved -- the first stays master, the rest are tagged as clones. Review them in the Embody manager.
- **"Tdxndatsafety = 'externalize': dialogs stayed suppressed"**: the deferred filing of unexternalized DATs gave up because a save or test run kept dialogs suppressed. Nothing is lost -- the content stays in the `.tdxn` -- and the next save retries.
- **"TDXN content check failed (export continues)"** (an **ERROR**): the save-time content report hit an internal error. The export and strip still ran; please report the log line.

### An Export Logged "Creation-state probe failed" or "Annotation probe failed"

To leave out what TouchDesigner sets by itself, an export creates one throwaway operator of each type and reads its state. When that fails, the export logs this **WARNING** and compares operators of that type against parameter defaults instead, for that export only. The file it writes can then miss a setting you returned to its default where TouchDesigner creates the type with another value, so a rebuild from it brings TouchDesigner's value back. The probe runs once more at the next export. A file written while it failed is rewritten the next time its COMP changes, or at once with **Save tdxn** in the tagger (`save_externalization`). A type TouchDesigner cannot create on this machine (a device operator without its driver) logs the warning twice and is compared against defaults for the rest of the session.

**Annotation probe failed** is the same failure for annotations, with a different loss: nothing is compared, so that export writes no annotation's node color, its link to the node color, or its parameters (the OP Viewer page, expressions), and a rebuild from the file loses them. Fix it the same way.

Two more warnings belong to this family. **On-the-fly default probe failed for ...** is logged beside a failed probe and needs nothing of its own. **No creation-state probe for ...: TD has no class of that name** names an operator type this TouchDesigner build does not know by that name; its operators are compared against parameter defaults.

### A COMP Was "Left Alone" or a Save Was "REFUSED"

Both mean a TOX-tracked COMP's **External .tox** now points at a different file than the one Embody tracks for it -- usually because your own project code switched it (for example, loading a per-machine variant on startup). Embody treats that as your choice:

- **"Left '...' alone: its externaltox '...' differs from the table's '...'"** (a **WARNING** on project open): Embody did not reload the tracked `.tox` over the one you loaded.
- **"REFUSED save of '...': its externaltox '...' differs from the table's '...'"** (a **WARNING** on save): Embody did not write the COMP into a file it does not track.

If the COMP was never meant to be tracked (a `tox` tag that predates Embody), remove its tracking in the manager and keep the file. If the new file is the one to track, remove the tracking and externalize the COMP again.

### "Refusing to tag" or "Embody Is Tracking Itself"

- **"Refusing to tag '...'"** (a **WARNING**): the operator can never be externalized: Embody itself or anything inside it, TouchDesigner's system COMPs (`/perform`, `/ui`, `/sys`, `/local`) or anything inside them, the root `/`, an annotation, or a TOX tag on the COMP that holds Embody (tag that one TDXN). A tag typed by hand on such an operator logs **"Not externalizing '...'"** instead. See [What stays out](externalization.md#what-stays-out).
- **The "Embody -- Embody Is Tracking Itself" dialog** appears after updating a project that Externalize Full Project over-tagged in Embody 6.2.75 or earlier. See [Cleaning up after Embody 6.2.75 or earlier](externalization.md#cleaning-up-after-embody-6275-or-earlier).

### My Own Build, Date or Touchbuild Parameter Was Relabelled and Locked

Embody 6.3.11 and earlier treated any custom parameter named `Build`, `Date` or `Touchbuild` on an externalized COMP as its own build stamp, whatever page it was on. One in the stamp's own style (an Int `Build`, a Str `Date` or `Touchbuild`) was relabelled, made read-only and overwritten on every save; one in another style made externalizing the COMP fail. From 6.3.13 only a parameter in that style on a page named `About` is a stamp, and yours is left alone. One case remains: your own Int `Build`, or Str `Date` or `Touchbuild`, on a page you named `About` is still taken for a stamp, so rename the parameter or the page. A parameter already taken over stays as it was left, because Embody cannot know what it held: clear **Read Only** on it in the Component Editor, and set its label and value again.

### Cross-Platform Issues

Embody normalizes all paths to forward slashes (`/`). If you're collaborating across Windows and macOS and encountering path issues, ensure you're using a recent version of Embody with cross-platform path handling.
