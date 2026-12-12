# Video Converter

By Tridant (tridant.io). CC BY 4.0: use, change and share it, crediting Tridant.

A whole production tool, not a sketch: a TouchDesigner COMP that batch-converts 10-bit video masters and PNG stills
into LED-ready deliveries. Videos become NotchLC `.mov` files (or Apple ProRes 422 / 422 HQ) at 60 fps, interpolated
with RIFE 4.25; stills become processed PNGs. Everything goes through an LED-tuned chain: a wide deband for 8-bit
banding, a local deband, an LED sharpen and a blue-noise dither. Every output is checked against its source before it
is delivered, and a manifest records every delivery, so a second run renders nothing.

**Read this before you run it.** It needs Windows and an NVIDIA GPU. Its Install step downloads and runs third-party
tools (ffmpeg, a PyTorch CUDA environment and the RIFE model, about 5 GB, each pinned by hash), its extension runs
Python and subprocesses, and it moves files into the folders you give it. A copy pasted from embody.tools arrives with
its scripts off and does none of that; only an Import TDXN of the saved file runs it (Install, below).

## What it teaches
- **A job system inside TouchDesigner**: scan, plan against a manifest, analyze, render, QC, deliver, one file at a
  time, with every slow step on a worker thread that touches no TD object and the render stepped across real frames.
- **TD as an offline renderer**: a Movie File Out in stop-frame mode with one Add Frame per stepped frame, realtime off
  while it renders and restored on every exit path.
- **GLSL for LED gradients**: a coarse-to-fine wide deband that rebuilds 8-bit band steps into ramps without moving any
  pixel more than half a band, then a local deband, a structure-tensor sharpen and a blue-noise dither.
- **Parameters that own the schema**: get-or-create custom pages, per-look COMPs whose values follow the converter's
  through `parent.Converter.par.X` until you override them.
- **Tools that install themselves**: pinned, hash-checked downloads on a worker thread, with progress in a parameter.

## How it works
1. `ConverterExt` (the COMP's extension) scans the source folders, plans each file against the manifest and queues the
   ones that are new or changed.
2. Per file: `cvt_media` analyzes it with ffprobe and ffmpeg; `rife60.py` interpolates it to 60 fps in the PyTorch
   environment (or on a RIFE worker over a share); the LED chain renders it frame by frame into `moviefileout_video` or
   `moviefileout_still`.
3. `cvt_qc` checks the render against its source frame by frame; delivery moves it into the Destination and the
   manifest records it.
4. The chain: `moviefilein_src` -> `glsl_bandsx16` -> `glsl_bands16` -> `glsl_bands4` -> `glsl_bands1` ->
   `glsl_deband` -> `glsl_luma` -> `glsl_tensor` and `glsl_ratio` -> `glsl_final` -> `null_out` -> `out1`.

## Recreate it
> This one is too big to rebuild from a prompt; read it instead. To build the core idea: in TouchDesigner, debanded
> LED output from an 8-bit master is a GLSL chain that box-averages the source at 1/16, smooths it coarse to fine while
> clamping every pixel to within half a band step of the source, adds the correction back at full resolution, then
> sharpens and dithers with a blue-noise tile before an Out TOP named out1.

## Tips
- Start with **Scan**: it lists every file and what would happen to it, and renders nothing.
- Keep Scratch on the same drive as Destination, so a delivery is a rename.
- Set Sharpen to `off` to judge the deband alone; `subtle` is the default.

## Requirements

- Windows 10 or 11.
- An NVIDIA GPU with NVDEC and NVENC, and driver 570 or later. Hardware decode is the only 10-bit decode path in
  TouchDesigner. Install picks ffmpeg 9.0.1 for driver 610 or later and 8.0.1 for 570-609, and refuses an older
  driver.
- TouchDesigner 2025.33230 (the build it was made and tested with), with the project's working colour space set to
  Pass Through. A render refuses to start under any other colour space.
- About 5 GB of disk for Install: the PyTorch environment is 4.4 GB, ffmpeg 0.4 GB and RIFE 24 MB. Scratch also needs
  room for renders, and for the 60 fps intermediates (10-20 GB for a 6400 px wide wall).
- An internet connection the first time, for Install.

## Install

1. Save https://embody.tools/api/specimens/converter/tdn as `converter.tdxn`. Make an empty Base COMP (any name;
   its parent shortcut becomes `Converter`), go inside it and use Embody's **Import TDXN**, choosing **Current
   Network**. Copying it from the page and pasting ("Embody it") also works, but a paste from embody.tools always
   arrives with its scripts off, so it cannot run or install anything; Status says so.
2. On first load without its tools, the converter asks once whether to install them. Choose **Install**, or later pulse
   **Install** on its **Install** page. Install runs in the background: **Status** and **Install Status** show each
   step and the download progress, and TouchDesigner stays responsive.

Install puts everything in `%LOCALAPPDATA%\Tridant\Converter`:

| Folder | What it holds | Source |
|---|---|---|
| `ffmpeg\` | `ffmpeg.exe`, `ffprobe.exe`, and the build's `LICENSE` and `README.txt` | a gyan.dev full build (NVENC, NVDEC, NotchLC decode) |
| `env\` | a Python venv with `torch==2.11.0+cu128` and `numpy==2.2.6` | made with TouchDesigner's own Python 3.11; wheels from download.pytorch.org and PyPI |
| `rife\` | `flownet_v4.25.pkl`, the `rife425` package (`IFNet_HDv3_v4_25.py`, `warplayer.py`, an empty `__init__.py`) and `LICENSE-vs-rife` (MIT) | the vs-rife `model` release, and vs-rife at commit 3488617 |
| `scripts\` | `rife60.py`, `cvt_retime.py`, `rife_worker.py` | written from the COMP's own DATs |
| `bluenoise128.png` | the dither's blue-noise tile | decoded from the COMP's `bluenoise_b64` DAT |
| `scratch\` | renders before QC and delivery (the default **Scratch**) | |

Then Install points **ffmpeg**, **ffprobe**, **RIFE Python** and **RIFE Model** at these files.

How Install behaves:

- **Checks first.** Each step checks before it works and skips what is already good, so running Install again is safe
  and quick. It also repairs a step that broke.
- **Verified downloads.** Every file download is pinned by URL and SHA-256. It goes to `<name>.partial`, picks up where
  it left off after an interruption, is hashed, and only then is renamed into place.
- **Moves, never deletes.** The ffmpeg zip is removed once its four files are out. A torch environment that no longer
  runs (because TouchDesigner was moved or uninstalled, say) is moved aside to `env.old-<date>` and made again. Nothing
  is deleted recursively.
- **Self-check at the end.** ffmpeg encodes one frame with NVENC and decodes it back on the GPU, and the environment
  imports `rife60.py` and the RIFE model with CUDA.
- **Failures name their step.** A failure says which step failed and why, for example
  `Install failed at ffmpeg: download of https://... failed: ...`. **Stop** ends a download or pip at once.

**Check** reports each step's state without downloading or changing anything.

The 60 fps scripts and the blue-noise tile also refresh on their own. The COMP rewrites them in the install folder
whenever its DATs differ: the tile when the extension starts, the scripts before each interpolation. Updating the
COMP therefore updates them, without running Install again.

The environment depends on the TouchDesigner it was made with. After a TouchDesigner update that removes the old
build, run Install again: Check reports the broken environment, and Install moves it aside and makes a new one.

Install downloads third-party software, each under its own licence: ffmpeg (gyan.dev full build, GPL v3), PyTorch
(BSD), numpy (BSD) and RIFE / vs-rife (MIT).

## Run it

1. On the **Paths** page, set:
   - **Video Source**: the root of the video look folders.
   - **Still Source**: the root of the PNG stills. It can be the same folder; or turn **Include Stills** off.
   - **Destination**: an existing folder.

   While any of these is empty, the commands refuse to start and Status says which. While ffmpeg or ffprobe is
   missing, every command but Scan refuses and points at Install. The converter never creates the Destination folder itself. While it is missing, Process New, Watch and the
   redeliveries refuse to start, nothing is queued and no record changes; Scan still reports.
2. On the **Run** page:
   - **Scan** lists every file and its planned action in the `jobs` table inside the COMP. It renders nothing.
   - **Process New** scans, then analyzes, renders, checks and delivers each new file, one at a time. While a file is
     not yet stable, it waits **Stable Seconds** (10 s) and scans again.
   - **Watch** rescans every **Watch Interval** (30 s), and processes new files once two scans agree they are stable.
   - **Stop** ends the file in flight at whichever step it is in, clears the queue and turns Watch off.
     - A delivery already being moved completes. Otherwise nothing is delivered.
     - The stopped file is retried on the next run, and a stop does not count toward **Max Attempts**.
   - **Status** shows the current step, for example `rendering 3/7 01 Intro\clip_60fps.mov 41/90`.
3. The same actions from Python:

   ```python
   c = op('<your path>/Converter')   # or parent.Converter from inside the COMP
   c.Scan()
   c.ProcessNew()
   c.Stop()
   c.RedeliverLook('01 Intro')
   c.RedeliverFile(r'<source path, or 01 Intro\clip_60fps.mov>')
   c.Install()
   c.CheckInstall()
   ```

### Folders and names

Every folder under a source root that holds files is a look, at any depth, such as `01 Intro` or `Wall A\Loops`.
Files directly at the root are skipped.

Outputs keep their base names and mirror the source tree under the Destination as `<Destination>\<look>\<name>`:

- A video `01 Intro\clip.mp4` is delivered as `01 Intro\clip_60fps.mov`, or as `clip_30fps.mov` at Frame Rate 30.
- Stills keep their names.

Skipped files:

- dotfiles, `desktop.ini`, `.partial` files and `~$` lock files;
- Dropbox conflicted copies;
- names that UTF-8 cannot hold.

Files that are only in the cloud (online-only) plan as `wait` until they are downloaded.

**Other roots per folder.** The `destinations` table inside the COMP (columns `folder destination rename_from
rename_to`) maps a top-level source folder to a delivery root of its own. Every look under that folder delivers to
`<root>\<rest of the look path>\<name>`, without the top folder. Manifest records keep the full look path, so two roots
never share a record.

The converter never creates such a root either: while it is missing, that folder's files plan as `skip: destination
root missing`.

The optional `rename_from` and `rename_to` columns replace the first occurrence of a part of that folder's delivered
file names. Each row holds one pair and the pairs apply in row order; a folder with several pairs repeats its row. Only
the delivered name changes: the manifest key keeps the master's name.

### What a render does to TouchDesigner

A render switches `realTime` off and `cookRate` to 60. On every exit it restores both, and stops recording.

When the queue empties (done, stopped or failed), the source reader goes back to the 128x128 blue-noise tile. The chain
then gives back the last file's GPU memory until the next render: after a 6400x1600 video, the chain went from 725 MB
to 0.75 MB.

The COMP's output `out1` shows the chain's last frame. It is there for viewing: the writers read `null_out`, so
wiring `out1` changes nothing that is rendered or delivered.

## Settings and per-look overrides

The **Video**, **Still**, **Deband**, **Sharpen** and **Dither** pages hold the global defaults:

- **Video**: NotchLC Quality, Codec (below) and Frame Rate (60, 60force or 30, below).
- **Still**: Still Format, png16 or png8dither.
- **Deband**: threshold, radius and iterations, and the wide deband's Band Step (below).
- **Sharpen**: the preset (off, subtle, standard, strong, custom); the six amounts below it apply to custom only.
  Noise Sigma is 0 = measured per file.
- **Dither**: the mode, amount and animation.

Scan makes one COMP per look folder in `looks` inside the converter; its **Look Folder** parameter holds the folder. A
look COMP carries the same settings, and each one follows the converter's value until you set your own:

- **Override**: expand the parameter, switch it to constant mode and set a value. It no longer follows the global
  value.
- **Reset**: reset the parameter to its default (right-click menu, or `par.reset()`). It goes back to the expression
  `parent.Converter.par.<Name>` and follows the global value again.

Settings are hashed per look and kind, so a still setting never flags a video and a video setting never flags a still.
A changed hash shows up as `settings_changed`. Nothing re-renders until you call `RedeliverLook` or `RedeliverFile`.

## Codec

**Codec** (Video page, per look) is one of:

- `notchlc` (the default);
- `prores422`: Apple ProRes 422, `apcn`;
- `prores422hq`: ProRes 422 HQ, `apch`.

Both ProRes codecs write 10-bit 4:2:2 with the BT.709 matrix, primaries and transfer, limited range, in the same `.mov`
name. The LED chain is the same for all three.

Use HQ for ProRes. 422's quantizer zeroes the chain's 10-bit dither in flat dark gradients, so the darks band. On a dark
test master, the dark rows' share of flat pixels was:

| File | Flat pixels | Run length |
|---|---|---|
| master | 57 % | 29 px |
| 422 delivery | 98.5 % | 222 px |
| HQ delivery | 60.5 % | 9.6 px |

HQ files are 1.5-5 times the size of 422 ones.

TouchDesigner's own ProRes encoder writes the BT.2020 matrix, and tags it `bt2020nc`, whatever its output colour space.
A player that assumes BT.709 would show such a file at 38 dB against the master instead of 47. So a ProRes look:

1. Renders the chain into a ProRes 4444 XQ file in Scratch (`<name>.xq.mov`, 12-bit 4:4:4).
2. ffmpeg re-encodes that file as 422 or HQ with `prores_aw`: RGB by the file's own tags, then BT.709.
3. The 4444 XQ file is removed once the 422 one is written.

QC then requires the `prores` codec, the look's profile (`Standard` or `HQ`) and the BT.709 tags. NotchLC Quality does
not count toward a ProRes look's settings hash.

## Wide deband

Masters rendered at 8 bits arrive with their dark gradients as flat bands, one 8-bit level (4 codes10) apart, often
50-300 px wide. The deband (Threshold, Radius) smooths small steps within about 48 px and cannot reach the middle of a
band that wide. The wide deband runs before it and rebuilds each band step into the ramp it was rounded from, at any
brightness and in any colour, while every area keeps its own brightness:

- **How it works.** `glsl_bandsx16` takes the source's 16x16 box average.
  - `glsl_bands16` smooths it coarse to fine, clamping every pixel back to within half of **Band Step** of the source
    after each blur.
  - It then recentres three times: the correction's mean over the pixel's own plateau (same source level, per channel)
    is smoothed across plateaus and subtracted.
  - `glsl_bands4` and `glsl_bands1` each start from their own source plus the coarser level's correction, and smooth
    again with the same clamp.
- **Limits on what it moves.** No pixel moves by more than half of Band Step: 3 codes10 at the default 6. A neighbour
  more than two steps brighter or darker does not count, so a bright object does not pull the dark gradient beside
  it. True black stays black.
- **Turning it off.** Band Step 0 turns it off; Deband off turns off both stages.
- **Measured on a banded test master** (near-black frames, 1390 band edges): the step left where the master steps fell
  from 0.82 codes10 (90th percentile 2.24) to 0.06 (0.60). Strong edges kept 100.6 % of the source's contrast.
- **Cost.** GPU memory grows by about 9.6 bytes per pixel; a 1920x1080 movie rendered at 160 fps.

## 60 fps

**Frame Rate** (Video page, per look) is `60` (the default), `60force` or `30`:

- At `60` or `60force` a video is delivered as `<name>_60fps.mov`. A video that cannot reach 60 fps fails with the
  reason instead of going out at 30.
- At `30` a video is delivered as `<name>_30fps.mov`, rendered as the master is, with no interpolation. It needs a
  30 fps master.

At 60, the converter interpolates the master to 60 fps with RIFE 4.25 before the LED chain. The deband, sharpen and
dither (a new pattern every frame at 60 fps) therefore run on every output frame. The analysis picks the path for each
file:

| Master | What happens |
|---|---|
| clean 30 fps | an in-between after every frame |
| 24p held on a 30 fps timeline (every 5th frame repeats) | the repeats are dropped, then 24 -> 60: the in-betweens sit at 0.2, 0.4, 0.6 and 0.8 of the way |
| 24 fps | 24 -> 60 the same way |
| 24p cross-faded into 30, or a cadence that changes | refused: its in-betweens are double exposures, and interpolating warps the ghosts. `60force` interpolates it anyway, as clean 30. Re-export it without frame blending, or at 60 |
| a still held as a movie (motion under 0.01; moving content measures 1.6 and up) | doubled, whatever its cadence reading says |
| 60 fps | rendered as it is |

`rife60.py` does the interpolation in its own process, in the torch environment that **RIFE Python** names, with the
model in **RIFE Model**:

- **The intermediate.** It writes a lossless 10-bit HEVC (4:2:0 or 4:4:4, as the master) into Scratch beside the
  render, `<name>.60fps.mp4`. The TouchDesigner render reads it like any source, and QC compares the render with it.
- **Source frames.** Frames that land on the 60 fps grid are copied byte for byte. The step decodes the first 2
  seconds back and fails unless every copied frame among them is unchanged, and it counts every frame's packet.
- **Cleanup.** Once the 60 fps file is delivered, the intermediate is removed from Scratch: at the next file, or at the
  end of the run, once the reader has let go of it.
- **Cuts.** Between two frames more than 15 % of full scale apart in mean luma (a cut, the loop's seam included), it
  holds the frame before the cut instead of blending two scenes.
- **Loops.** Every clip loops: the last in-betweens lead back to the first frame.
- **Stop** ends the interpolation at once.

**Still titles and logos stay still.** RIFE drags a still title with the footage under it, so its strokes would break
up in every in-between and flicker at 60 fps. Before the frame loop, `rife60.py` reads 48 source frames spread over the
clip at half size and marks the still outlines: pixels whose luma stays within 12 codes10 (10th to 90th percentile),
and that step more than 48 codes10 to a neighbour's median. Within 6 px of an outline the in-between is the plain mix
of its two source frames, which is exact for anything that does not move; that hands back to RIFE over 4 px more.
Elsewhere RIFE runs as usual. The result's `still_px` counts the pixels the mix covers.

**Wide walls.** Walls wider than 3840 px have their flow estimated at half resolution, as RIFE advises above 4K.
Measured on an 11 GB RTX 2080 Ti:

| Width | In-betweens a second |
|---|---|
| 1920x1080 | about 19 |
| 3200 and 3840 | about 4 |
| 4800 | about 1 |

A 6400 px wall at full-resolution flow overflowed the card's memory and crawled. At half resolution, 60 in-betweens
took 46 s, but a 6400 px wall of 10 s still took about 9 minutes. Close other GPU applications for wide walls, or use
a worker machine (below).

A media server that plays a 60 fps file must output at 60 Hz, and 60 fps files are twice the size and data rate.

### Interpolating on another machine

With **RIFE Share** set, walls wider than 3840 px interpolate on a machine with a bigger GPU, and only the 60 fps file
travels back. The LED chain, QC and delivery stay here.

**Setting up the worker.** The worker needs the converter's `scripts` folder, a torch environment and the RIFE model.
The simplest way is TouchDesigner on that machine with this COMP in a project, and Install pulsed once. Then run:

    %LOCALAPPDATA%\Tridant\Converter\env\Scripts\python.exe -I %LOCALAPPDATA%\Tridant\Converter\scripts\rife_worker.py D:\rife --model %LOCALAPPDATA%\Tridant\Converter\rife --ffmpeg %LOCALAPPDATA%\Tridant\Converter\ffmpeg\ffmpeg.exe

Share `D:\rife` and set **RIFE Share** to its network path (`\\gpu-box\rife`).

**Queueing ahead.** When a run starts, a background thread queues the wide walls on the worker in queue order, at most
3 ahead (each holds 10-15 GB on the worker's disk). The worker therefore interpolates while this machine renders the
narrow ones.

**One job's round trip:**

1. The converter copies the master into `in\` and queues `jobs\<id>.json`.
2. The worker takes one job at a time, runs `rife60.py` and answers in `done\<id>.json`.
3. In its turn, the converter copies `out\<id>.60fps.mp4` back into Scratch and removes the job's files.

**Liveness and Stop.** The worker rewrites `worker.alive` every second or two. A wait fails when that file stops
changing for 90 s. Stop leaves `jobs\<id>.cancel` for the job in flight and every job queued ahead.

**Requirements on the worker.** Windows refuses network logons to accounts without a password, so the converter's login
needs one on the worker, or that machine's blank-password policy off. The worker needs a driver 570 or later, and an
ffmpeg whose NVENC API that driver offers: 9.0.1 needs 610, 8.0.1 needs 570. Install picks the right build.

## What QC checks

Every output is checked against its source, outside TouchDesigner, before it is delivered.

### Videos

`cvt_qc.verify_video` checks the look's codec, the same size, no audio, the source's exact frame count and frame rate,
and every frame in its place.

One decode of each file gives two small grey thumbnails per frame: a plain one (252x64), and a high-passed one (252x60)
in which the chain's broad changes (gain, sharpen halos, NotchLC blocks) drop out. NotchLC colour tags are not checked:
TouchDesigner writes NotchLC as BT.601 full range whatever the container says. A ProRes file must be tagged BT.709
(matrix, primaries, transfer) and limited range.

- **No gross error.** Each frame's plain thumbnail must reach 28 dB PSNR against its source frame's. A black,
  half-black or corrupt frame, or a frame of another clip, scores 19 dB or less; correct renders score 38 dB or more.
- **The right frame.** On the high-passed thumbnails, no other source frame may be twice as near the frame, by mean
  square, as its own source frame. A source frame counts as evidence only when it lies more than twice the render's own
  error from the frame's own source frame: the chain changes every frame a little, and a source frame closer than that
  proves nothing.
- **No shifted runs.** No run of two or more frames may sit more than halfway toward a neighbouring source frame. Only
  source steps larger than 0.4 times the render's error (and 0.1 code10 rms) are judged. A frame that leans toward both
  neighbours counts only by how much further it leans one way.
- **No repeats.** No frame may stand still where its source moves: an output step under a fiftieth of the source step
  it spans fails. Source steps under 0.1 code10 rms, or under twice the render's frame-to-frame error, are not judged.
  A step counts only by the share of the frames' structure the render keeps: near black the debands smooth most of a
  master's faint grain away.
- **Fades.** The identity and shift checks take a uniform contrast change out first. A frame shown out of place inside
  a pure fade, where only the brightness differs, is beyond this check.
- **Undecidable frames.** On a near-static wall every source frame can lie within twice the render's error of the
  frame's own. A frame shown out of place there passes, and QC counts it as `undecidable`. Black, foreign and corrupt
  frames are still caught there, and so are repeats where the source moves.

### Stills and panoramas

- **Stills** (`cvt_qc.verify_still`): the same size, the bit depth Still Format asks for, alpha present when the
  source has it, and a low-resolution RGB PSNR of at least 35 dB. An RGB source may come back with opaque alpha,
  because TouchDesigner always writes RGBA.
- **Panorama copy** (Panorama = copy, for `*_P.png`): a byte copy of the source PNG, checked by SHA-1.

A file that fails QC is not delivered. Its render stays in Scratch, and the manifest records the failure.

## The manifest and redelivery

The manifest (default `converter_state\<COMP name>\manifest.json`, relative to the project folder) holds one record per
destination file:

- its source: path, size, mtime and SHA-1;
- the settings hash;
- the delivered output's stat;
- the QC and analysis results, timings, status and attempts.

Only the running converter writes it. The plan for each scanned file follows from it:

| Plan action | Meaning |
|---|---|
| `render` | new, or a retry after a failure (up to **Max Attempts**) |
| `skip` | up to date (or not a candidate: the reason is shown) |
| `wait` | not stable yet, or online-only |
| `changed` | the source changed or the output went missing since delivery; **On Changed** `flag` reports it, `redeliver` renders it |
| `settings_changed` | the look's settings differ from the delivery's |
| `adopt` | a file without a record sits at the destination; it is verified against its source and recorded, or (**On Foreign** `conflict`) only reported |
| `conflict` | two sources map to one output, or a destination file that is not ours; never touched |
| `failed` | given up after Max Attempts |

`RedeliverFile` and `RedeliverLook` render files again whatever their state. They still wait for a stable local source
and never overwrite a conflict. A redelivery replaces the delivered file only after the new render passes QC.

## The run log

Every run writes a plain-text log, one file per run, in **Log Folder**. Empty means a `logs` folder beside the
manifest. Logs are named `<date>_<time>_<command>.log`, for example `2026-12-11_153012_processnew.log`, and hold:

- the run's folders, then what the scan planned, with every file it will not render and why;
- for each file, a timestamped line per step: what analysis found, the render's time, speed and settings, the QC
  numbers, and the delivered path and size. A failure gives its reason, the attempt, and what Scratch keeps;
- a summary: counts, the time the run took and its speed against real time, then the failed files again.

When a log is written:

- Scan, Process New and the redeliveries always write one, refusals included.
- Watch writes one only when a rescan queues work.
- A command given while a run is going adds its files to that run and its log.

## Delivery

Delivery moves the checked render from Scratch into `<Destination>\<look>\<name>`. On the same volume that is a rename.
Across volumes it is a copy to `.<name>.partial` beside the target, then a rename.

Nothing is ever deleted at the destination, and the scratch files of failed or stopped renders stay in Scratch.
Delivering into a synced folder (Dropbox, OneDrive) carries each file on as it lands.

## Limits

- **Video format.** Videos must be 10-bit masters: HEVC Main10, or HEVC Rext 4:4:4 10-bit.
  - An 8-bit source, such as an H.264 `yuv420p` master, is refused after analysis and before anything renders.
  - A 10-bit source that still decodes at 8 bits fails its render with `hardware decode fell back`.
- **60 fps.** It needs masters at 24, 30 or 60 fps, in 10-bit 4:2:0 or 4:4:4. A cross-faded master needs a re-export
  first, or `60force`.
- **Width.** H.264 sources wider than 4096 px are refused: the GPU decoder cannot read them, and the CPU decoder is
  8-bit. HEVC is fine up to 8192.
- **GPU memory.** Before each render the converter estimates the chain's GPU memory for the file's size. It refuses
  with an error when less than that plus 1 GB is free, as nvidia-smi reports it.
- **One render at a time** per converter, and Install refuses while a run is going (and a run while Install is).
- **Your playback chain.** Check that it reads 16-bit PNG and decodes TouchDesigner's NotchLC correctly with one test
  file of each. The LED link depth (10 or 8 bit) decides the Dither Mode.

## Licenses

Video Converter is by Tridant (tridant.io) under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Parts of
`rife60.py` are adapted from vs-rife (MIT, Copyright (c) 2021 HolyWu); the RIFE model is hzwer's Practical-RIFE (MIT,
Copyright (c) 2021 hzwer). Install downloads, and does not bundle: ffmpeg (gyan.dev full build, GPL v3), PyTorch and
numpy (BSD), RIFE (MIT). The blue-noise tile was generated in-house (void-and-cluster).
