# C-Trap viewer for Lumicks Bluelake .h5 files

Open one Bluelake file, see what it contains, and choose what to look at.

## Install

Needs Python 3 with the packages in `requirements.txt` (numpy, h5py, scipy, matplotlib, PyQt5,
tifffile). pylake is not needed: the viewer has its own Bluelake reader.

    git clone https://github.com/madschr8/ctrap-viewer.git
    cd ctrap-viewer
    pip install -r requirements.txt

To update later: `git pull` in the same folder.

## Start

    python src/ctrap_viewer.py "path/to/file.h5"

or double-click `Kymograph Viewer.command` (the one launcher) and use *Open file…* (⌘O). You can also drop a file onto
the window. The last opened file is reopened at start.

## Layout

* **Left: what is in the file**, a simplified version of pylake's `print(file)`:
  * *Measurements*: the kymographs, scans, FD curves, markers and notes in the file. Click one to
    open it in its tab. The file's main measurement opens automatically.
  * *Channels*: Force HF/LF, Distance, Photon count, Trap/Bead position (and *More channels*),
    shown with rate and duration. Tick channels to plot them in **Channels vs time**.
  * *Force calibration*: each calibration with the trap stiffness κ. Click for all values.
  * *Settings*: channels with a single value (laser power, valves, trap 2 position).
  * *Notes on this file* (below the list): your own notes, saved automatically as
    `<file name>.notes.txt` next to the .h5 (the .h5 is never changed). Files with notes are
    marked ✎ in the drop-down.
  * ◀ ▶ (Alt+↑/↓) and the drop-down switch to the other files in the same folder.
    *Full file contents* lists every dataset.
* **Kymograph**: kymograph viewer (binning, blur, background, contrast, trace below). The zoom
  is kept when any setting changes; the toolbar's Home button returns to the full kymograph.
  * **✎ Event tracks** (button in the plot toolbar) opens a column on the right for marking
    binding events and condensates by hand. Press *Mark new track* (or **T** on the plot), click
    points along an event, then press Enter, double-click or right-click to finish. For every
    line between the first and last click the software then works on the **raw photon counts**,
    whatever the display settings:
    1. **Refines** the centre near your path (Gaussian fit or centroid, in a ± r px window).
    2. Sets the **spatial range**: fixed width, ± k·σ of the track's mean profile, or a
       threshold on the profile per line (for condensates whose size changes).
    3. Measures the **intensity**: photons in the range minus a local background from bands
       beside it.

    Results per track: dwell time (◂/▸ marks tracks cut off by the kymograph start/end),
    intensity vs time, the mean profile, and the MSD with the fit MSD = 2Dτ + 2σ²; all four are
    plotted below the kymograph for the selected track. The settings belong to each track
    (type label, channel, refinement, range, background, MSD lags). **Shift + scroll** changes
    the selected track's width. Tracks are saved automatically as `<name>.tracks.json` next to
    the .h5 (clicks + settings; results are recomputed), plus `<name>.tracks.csv` with the raw
    tracking per line (centre, Gaussian fit, range lo…hi, settings) and `<name>.kymo.csv` with the
    photon counts and the display settings (a kymograph with tracks reopens with those settings).
    **Red + green events**: for one molecule with two fluorophores, *Mark red + green event* (or
    **E**) lets you mark the event once; red and green are measured separately along the same
    path and over the same lines, so their intensities can be compared over time. They are two
    tracks (3R and 3G) with the same `event` number in the CSV. *Measure red + green* adds the
    other colour to an existing track. Measuring and saving run in the background.
    Background per track: local bands next to the event, a *marked region* (one rectangle per
    kymograph over an empty part, its mean used for all lines), or none.
    `notebooks/track_analysis_example.ipynb` redraws the kymograph and recomputes intensity, background,
    dwell time and MSD from these two CSV files only.
* **Confocal scan**: scan image per frame (or sum of frames), the same contrast controls, and
  the intensity profile along x summed over the rows that are visible. Zoom onto the DNA to get
  the protein distribution along it.
* **Force / FD**: force vs distance (or force and distance vs time) for FD curves and markers.
  Choice of force/distance channel, colour by time or stretch/relax, optional force-offset
  subtraction, eWLC (Odijk) model overlay and fit, pinning curves to compare (e.g. FD initial
  vs FD final of the same tether), CSV export.
* **Channels vs time**: the ticked channels stacked on one time axis (t = 0 at the start of
  the recording), with the measurements shaded. Time range: whole file or one measurement.
  * *Kymograph on top*: the file's kymograph exactly as set in the Kymograph tab; its settings
    move into this tab while it is shown, so contrast/binning can be changed here.
  * Zoom and scroll together: **drag left/right** in any plot to zoom into that time window
    (double-click = back), scroll up/down = zoom in time around the mouse, sideways or
    Shift+scroll = move in time; scrollbar, ◀ ▶, window length and *Show all* below the plot.
  * *Plot order & heights ▾*: ▲ ▼ per plot (kymograph included) to change the order, and a
    slider for its share of the height.
  * *Points*: 100 – 40 000 points per channel in the visible window; few points = block
    averages = the general trend (also for the ~15 Hz channels).
    Zooming in re-reads the channels for the visible window, so Force HF reaches full 78 kHz.
  * A cursor line runs through all plots; the line below the plot shows the time, the position
    on the kymograph and every channel's value there.
* **Folder overview**: thumbnails of all files in the folder of the open file, grouped by DNA
  tether; click one to open it. Rendered in the background only when the tab is opened and
  cached in `~/.cache/ctrap_viewer`. *Export PDF* gives one page per tether.

**Hiding panels**: *◀ Files* / *◀ Settings* (top right; they turn blue when a panel is
hidden), the ◀ buttons at the top of each panel, or ⌘1 / ⌘2. A hidden panel leaves a blue
vertical strip where it was (*▶ Show files* at the window edge, *▶ Show settings* at the left of
each tab's plot): click it to get the panel back. Hiding/showing never changes the window size.
The choice is remembered.

Every slider also has a number box: type a value and press Enter. Every control has an ⓘ button with the exact formula it applies (texts in `help_text.py`).

## What is in the .h5 file

| Group | What it is |
|---|---|
| `Photon count/Red, Green, Blue` | Raw single-photon counts from the APDs, one uint32 per sample at 78125 Hz (12.8 µs/sample). Mostly 0s and 1s. |
| `Info wave/Info wave` | Same rate. Maps samples to pixels: 0 = discard (mirror flyback), 1 = inside a pixel, 2 = last sample of a pixel. |
| `Kymograph/<name>`, `Scan/<name>` | JSON with scan geometry: pixel count and size per axis, pixel dwell time, scan center. No image is stored. |
| `FD Curve/<name>`, `Marker/<name>` | Only a name plus start/stop time; the data is in the force/distance channels. |
| `Force HF/*`, `Trap position/1X,1Y` | High-frequency (78 kHz) force and trap-position data. |
| `Force LF/*`, `Distance/*`, `Bead position/*` | Low-frequency (~15 Hz) timestamped data. FD curves use these. |
| `Calibration/*` | Force calibration (stiffness, Rd, Rf, …) as JSON. |

Kymographs and scans are rebuilt (`kymo_io.load_kymo`, `kymo_io.load_scan`) by summing the
photon counts of all samples in each pixel and folding the pixels into lines (kymograph) or
lines and frames (scan, x = fast axis). Each image pixel value is an integer **number of
detected photons**. A Marker export can contain several items (e.g. a kymograph and a
marker); all of them are listed.

## Files

    ctrap-viewer/
    ├── Kymograph Viewer.command    double-click to start (macOS)
    ├── README.md
    ├── requirements.txt
    ├── notebooks/
    │   └── track_analysis_example.ipynb   recompute track intensity/MSD from the CSV files
    └── src/                        the viewer's code

| `src/` | |
|---|---|
| **Main window** | |
| `ctrap_viewer.py` | Main window (start here) |
| `file_browser.py` | Left panel: simplified contents of one file |
| `overview.py`, `thumbnails.py` | Overview grid; thumbnail rendering and cache |
| **Tabs** | |
| `kymo_panel.py`, `scan_panel.py`, `fd_panel.py` | Kymograph, confocal scan and FD curve tabs |
| `channels_panel.py` | Channels vs time tab |
| `widgets.py` | Shared contrast/processing controls, ⓘ help and Copy figure buttons |
| `help_text.py` | ⓘ explanations |
| **Reading data** | |
| `kymo_io.py` | Reading items, channels, kymographs, scans, FD data and calibration from .h5 |
| `fd_models.py` | eWLC (Odijk) model and fit |
| **Event tracking** | |
| `tracking.py` | Event tracks: refinement, range, intensity, MSD, storage (`<name>.tracks.json`, `<name>.tracks.csv`) |
| `background.py` | Threads for analysis and saving, so the window does not wait |
| `tracking_ui.py` | Event-track column and analysis plots of the Kymograph tab |
| **Helpers** | |
| `notes.py` | Notes per file, stored as `<name>.notes.txt` next to the .h5 |
| `organize.py` | Sorts a day folder into one folder per tether (`DNA <n>`); also *File ▸ Organise day folder by tether…* |
