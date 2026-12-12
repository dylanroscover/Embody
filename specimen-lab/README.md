# Specimen lab

`Specimens.toe` is the TouchDesigner project where the embody.tools Specimens are built and published. It is kept apart from Embody's own development project (`dev/Embody-6.toe`) so that project stays small.

- `/specimen_lab` is externalized as TDXN (`specimen_lab.tdxn` plus `specimen_lab/`). On open, Embody rebuilds it from those files.
- Saving runs `specimen_publish.py`, which re-exports every Specimen in `../specimens/manifest.json` whose network changed. `specimen_bindings.py` strips the lab's file bindings first.
- On launch, `embody_latest.py` swaps in the Embody build in `../release/` when it is newer than the one in the project, and keeps your settings.
- Envoy listens on port 9880, so this project and the dev project can run at the same time.

## Run

Open `Specimens.toe` in TouchDesigner 2025.33230 or newer.
