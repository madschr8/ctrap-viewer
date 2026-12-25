"""Explanations shown by the (i) buttons in the viewer.

Notation used throughout:
  C[p, t]  photon count of pixel at position index p in line t (raw kymograph)
  p        position index, 0 … P-1   (P = 287 in a typical file, 100 nm each)
  t        line index,     0 … L-1   (one line every ~33 ms)
"""

_STYLE = """
<style>
 td { padding: 2px 8px; text-align: right; }
 th { padding: 2px 8px; color: #666; font-weight: normal; }
 .f { font-family: Menlo, monospace; background: #f2f2f2; padding: 6px; }
</style>
"""


def _grid(rows, row_labels, col_labels, highlight=None):
    """Small HTML table for worked examples. highlight: {(r, c): colour}."""
    highlight = highlight or {}
    h = "<table border='1' cellspacing='0'><tr><th></th>"
    h += "".join(f"<th>{c}</th>" for c in col_labels) + "</tr>"
    for r, (lab, row) in enumerate(zip(row_labels, rows)):
        h += f"<tr><th>{lab}</th>"
        for c, v in enumerate(row):
            bg = highlight.get((r, c))
            style = f" style='background:{bg}'" if bg else ""
            h += f"<td{style}>{v}</td>"
        h += "</tr>"
    return h + "</table>"


_A, _B, _C, _D = "#ffe0b2", "#c8e6c9", "#bbdefb", "#eeeeee"

HELP = {}

HELP["pipeline"] = ("How the image is computed", f"""{_STYLE}
<p>Every displayed pixel goes through these steps, in this order:</p>
<ol>
 <li><b>Reconstruction</b> (fixed): photon counts of all samples in a pixel are summed,
     using the Info wave → integer image C[p, t].</li>
 <li><b>Time binning</b> (sum of neighbouring lines)</li>
 <li><b>Position binning</b> (sum of neighbouring pixels)</li>
 <li><b>Gaussian blur</b></li>
 <li><b>Background subtraction</b></li>
</ol>
<p>Steps 1–5 change the <i>data</i>; their result is what “Export TIFF” saves.
The remaining steps only change how the data is <i>shown</i>:</p>
<ol start="6">
 <li><b>Min / Max</b> → scale to 0…1</li>
 <li><b>Gamma</b> → bend the 0…1 curve</li>
 <li><b>Colormap</b> (single channel) or <b>RGB mix</b> (composite) → colour</li>
 <li>Screen: each colour component 0…1 → 0…255</li>
</ol>
""")

HELP["display"] = ("Display mode", f"""{_STYLE}
<p><b>Red / Green / Blue</b>: show one channel. Its value v[p,t] (0…1, after Min/Max and
gamma of that channel) is looked up in the colormap.</p>
<p><b>RGB composite</b>: every enabled channel adds its colour, weighted by its value:</p>
<p class='f'>
R = v<sub>red</sub> + 0.2·v<sub>blue</sub><br>
G = v<sub>green</sub> + 0.5·v<sub>blue</sub><br>
B = v<sub>blue</sub><br>
then each component is clipped to 1.</p>
<p>The blue channel is drawn as light blue (0.2, 0.5, 1) instead of pure blue (0, 0, 1),
because pure blue looks very dark on screens. Red + green = yellow, all three = white.</p>
<p><b>Sum of channels</b>: S[p,t] = Σ<sub>c</sub> C<sub>c</sub>[p,t] over enabled channels.
This mode ignores the Min/Max/Gamma sliders and scales automatically:
min = 0.5th percentile, max = 99.8th percentile of S.</p>
""")

HELP["cmap"] = ("Colormap", f"""{_STYLE}
<p>A colormap is a lookup table of 256 colours. The displayed value v (0…1) picks an entry:</p>
<p class='f'>index = min(floor(v · 256), 255) &nbsp;&nbsp;→&nbsp;&nbsp; colour = table[index]</p>
<p>Example, v = 0.5 → index 128 → “gray”: (128,128,128); “magma”: a reddish purple.</p>
<p>The colormap never changes the data, only its appearance. “magma”, “inferno”, “viridis” and
“cividis” are <i>perceptually uniform</i>: equal steps in v look like equal steps in brightness.
Maps ending in “_r” are reversed.</p>
""")

HELP["invert"] = ("Invert colormap", f"""{_STYLE}
<p>Uses the table in reverse order:</p>
<p class='f'>colour = table[255 − index] &nbsp;(equivalent to using 1 − v)</p>
<p>Useful for printing: dark signal on a white background.</p>
""")

_tb_raw = [[1, 0, 2, 1, 0, 3, 1], [0, 1, 1, 0, 2, 0, 0]]
_tb_hl = {(r, c): [_A, _A, _B, _B, _C, _C, _D][c] for r in range(2) for c in range(7)}
_tb_out = [[1, 3, 3], [1, 1, 2]]
_tb_hl2 = {(r, c): [_A, _B, _C][c] for r in range(2) for c in range(3)}

HELP["tbin"] = ("Time binning", f"""{_STYLE}
<p>Adds up groups of <b>n</b> consecutive lines (columns) into one:</p>
<p class='f'>B[p, j] = Σ<sub>k=0…n−1</sub> C[p, j·n + k]
&nbsp;&nbsp;&nbsp; j = 0 … floor(L / n) − 1</p>
<p>The values are <b>sums, not averages</b>, so they stay photon counts. Lines left over at the
end (when L is not divisible by n) are dropped.</p>
<p><b>Example</b>, n = 2, two positions, seven lines:</p>
{_grid(_tb_raw, ["p0", "p1"], [f"t{i}" for i in range(7)], _tb_hl)}
<p>→</p>
{_grid(_tb_out, ["p0", "p1"], ["j0 = t0+t1", "j1 = t2+t3", "j2 = t4+t5"], _tb_hl2)}
<p>(t6 is dropped, grey.)</p>
<p><b>Effects</b></p>
<ul>
 <li>Time per column: n × line time (e.g. n = 4 → 4 × 33.4 ms = 134 ms).</li>
 <li>Photons per pixel: × n. Poisson noise ≈ √N, so signal-to-noise improves by √n.</li>
 <li>Exactly equivalent to having recorded with an n× longer pixel time
     (apart from the flyback dead time).</li>
 <li>Because values grow ~n×, the Min/Max limits are scaled along so the image keeps the same
     look.</li>
</ul>
""")

_pb_raw = [[1, 0, 2], [0, 1, 1], [3, 0, 0], [1, 2, 0], [2, 1, 1]]
_pb_hl = {(r, c): [_A, _A, _B, _B, _D][r] for r in range(5) for c in range(3)}
_pb_out = [[1, 1, 3], [4, 2, 0]]
_pb_hl2 = {(r, c): [_A, _B][r] for r in range(2) for c in range(3)}

HELP["pbin"] = ("Position binning", f"""{_STYLE}
<p>Adds up groups of <b>m</b> neighbouring pixels along the DNA (rows) into one:</p>
<p class='f'>B[i, t] = Σ<sub>k=0…m−1</sub> C[i·m + k, t]
&nbsp;&nbsp;&nbsp; i = 0 … floor(P / m) − 1</p>
<p>Pixels left over at the far end are dropped (287 px with m = 2 → 143 px; the last 100 nm
is not shown).</p>
<p><b>Example</b>, m = 2, five positions, three lines:</p>
{_grid(_pb_raw, ["p0", "p1", "p2", "p3", "p4"], ["t0", "t1", "t2"], _pb_hl)}
<p>→</p>
{_grid(_pb_out, ["i0 = p0+p1", "i1 = p2+p3"], ["t0", "t1", "t2"], _pb_hl2)}
<p>(p4 is dropped, grey.)</p>
<p><b>Effects</b></p>
<ul>
 <li>Pixel size: m × 100 nm.</li>
 <li>Photons per pixel: × m, signal-to-noise × √m.</li>
 <li>Loses little real detail while m × pixel size stays below ~150 nm, because the laser spot
     (~300 nm) already blurs over ~3 pixels.</li>
</ul>
<p>With both binnings active, each new pixel is the sum of an m × n block:
B[i, j] = Σ<sub>k</sub> Σ<sub>l</sub> C[i·m + k, j·n + l].</p>
""")

HELP["sigma"] = ("Gaussian blur", f"""{_STYLE}
<p>Replaces every pixel by a weighted average of its neighbours, with weights from a 2D Gaussian
of width σ (in pixels of the <i>binned</i> image, same σ along time and position):</p>
<p class='f'>G[p, t] = Σ<sub>Δp, Δt</sub> w(Δp, Δt) · B[p − Δp, t − Δt]<br><br>
w(Δp, Δt) ∝ exp( −(Δp² + Δt²) / (2σ²) ), &nbsp;&nbsp; Σ w = 1</p>
<p>The neighbourhood is cut off at 4σ. At the image edges the image is mirrored.</p>
<p><b>Example</b>, σ = 1, weights along one direction (the 2D weights are products of these):</p>
{_grid([["0.05", "0.24", "0.40", "0.24", "0.05"]], ["w"], ["−2", "−1", "0", "+1", "+2"])}
<p><b>Effects</b></p>
<ul>
 <li>The weights sum to 1, so the total photon count is preserved; values are no longer integers.</li>
 <li>Reduces pixel-to-pixel noise (roughly like binning over ~2σ pixels) but keeps the number of
     pixels, so the image looks smooth rather than blocky.</li>
 <li>Neighbouring pixels are no longer independent. Use it for display; for quantitative
     analysis binning is easier to interpret.</li>
 <li>σ = 0 switches it off.</li>
</ul>
""")

HELP["bg"] = ("Background subtraction", f"""{_STYLE}
<p><b>Subtract per-line median</b>: for every line (column) t, subtract the median over all
positions in that line:</p>
<p class='f'>D[p, t] = G[p, t] − median<sub>p'</sub> G[p', t]</p>
<p>Removes background that changes over time but is the same along the line,
e.g. laser power drifts or changes in the out-of-focus background.</p>
<p><b>Subtract per-position median</b>: for every position p (row), subtract the median over all
lines:</p>
<p class='f'>D[p, t] = G[p, t] − median<sub>t'</sub> G[p, t']</p>
<p>Removes things that are always there at a position (beads, stuck dirt, uneven
illumination along the scan), and keeps what changes, like binding events.</p>
<p><b>Example</b>, per-position, one row: [2, 3, 2, 9, 2] → median 2 → [0, 1, 0, 7, 0].</p>
<p>The median is used rather than the mean because it ignores the few bright pixels that
contain the actual signal. Values can become negative; they are shown as black
(Min ≥ 0).</p>
""")

HELP["trace"] = ("Trace below", f"""{_STYLE}
<p>Plots a force or distance channel on the same time axis as the kymograph
(t = 0 is the kymograph start time stored in the file).</p>
<p>To keep plotting fast the trace is reduced to at most 5000 points by averaging blocks of
b = floor(N / 5000) consecutive samples:</p>
<p class='f'>y<sub>k</sub> = (1/b) Σ<sub>i=0…b−1</sub> x[k·b + i]</p>
<p>For “Force HF” (78 kHz) over 83 s that is b ≈ 1300, i.e. ~17 ms per plotted point —
about half a kymograph line. The low-frequency channels (~15 Hz) are plotted unchanged.</p>
""")

HELP["min"] = ("Min", f"""{_STYLE}
<p>The value (in processed photon counts) shown as black. Together with Max:</p>
<p class='f'>v = clip( (x − Min) / (Max − Min), 0, 1 )</p>
<p>Everything ≤ Min becomes 0 (black). Raising Min hides background noise.</p>
<p>The slider has 1000 steps spanning 0 … the largest value in the processed channel.</p>
""")

HELP["max"] = ("Max", f"""{_STYLE}
<p>The value (in processed photon counts) shown at full brightness:</p>
<p class='f'>v = clip( (x − Min) / (Max − Min), 0, 1 )</p>
<p>Everything ≥ Max becomes 1 (saturated). Lowering Max stretches dim signal (e.g. DNA-bound
molecules) over more of the brightness range, at the cost of saturating bright things (beads).</p>
<p><b>Example</b>: Min = 0, Max = 6, pixel with 3 photons → v = 0.5; pixel with 10 photons →
v = 1 (saturated).</p>
""")

HELP["gamma"] = ("Gamma", f"""{_STYLE}
<p>Bends the 0…1 values after Min/Max:</p>
<p class='f'>v' = v<sup>1/γ</sup></p>
<p>0 and 1 stay fixed; values in between move:</p>
{_grid([["0.10", "0.25", "0.50", "0.75"],
        ["0.32", "0.50", "0.71", "0.87"],
        ["0.01", "0.06", "0.25", "0.56"]],
       ["γ = 1", "γ = 2", "γ = 0.5"], ["v = 0.1", "0.25", "0.5", "0.75"])}
<ul>
 <li>γ &gt; 1: dim values brighter → faint signal visible next to bright beads.</li>
 <li>γ &lt; 1: dim values darker → suppresses background.</li>
 <li>γ = 1: linear, the display is proportional to photon count.</li>
</ul>
<p>Note: with γ ≠ 1, brightness is no longer proportional to photon count; mention it when you
show such images.</p>
""")

HELP["auto"] = ("Auto contrast", f"""{_STYLE}
<p>Sets Min and Max from the distribution of all pixel values in the processed channel:</p>
<p class='f'>Min = max(0, 0.5th percentile)<br>
Max = 99.8th percentile</p>
<p>So 0.2 % of the pixels (the brightest) are saturated. Gamma is not changed.</p>
<p>If the image contains beads, they are usually the brightest 0.2 %, so Max ends up at bead
brightness and DNA signal looks dim; lower Max by hand.</p>
""")

HELP["channel"] = ("Channel on/off", f"""{_STYLE}
<p>The checkbox in the channel header includes (on) or excludes (off) the channel in
“RGB composite” and “Sum of channels”. It has no effect when a single channel is shown.</p>
<p>Each channel has its own Min, Max and Gamma, because the channels usually differ a lot in
brightness.</p>
""")

HELP["copy"] = ("Copy figure", f"""{_STYLE}
<p>Copies the figure exactly as it is shown (same channels, contrast, zoom and overlays) to the
clipboard as a PNG image at 300 dpi. Paste it straight into PowerPoint, Keynote or Word with
⌘V / Ctrl+V.</p>
<p>The image carries its resolution, so it pastes at the figure's physical size; resize the
window first if you want a different aspect ratio. Nothing is written to disk. For a vector
version (PDF/SVG) use “Save figure…”.</p>
""")

HELP["export"] = ("Export TIFF", f"""{_STYLE}
<p>Saves the processed data, after binning, blur and background subtraction (steps 1–5), as a
32-bit floating-point TIFF with one page per channel (ImageJ/Fiji hyperstack, rows = position,
columns = time).</p>
<p>With no processing switched on, the values are exactly the photon counts C[p, t].
Min/Max, gamma and colormap are <b>not</b> applied: they only affect the screen.</p>
""")


# --------------------------------------------------------------------------- confocal scans
HELP["frames"] = ("Frames", f"""{_STYLE}
<p>A scan is rebuilt exactly like a kymograph (photons summed per pixel using the Info wave),
then the pixel sequence is folded into frames:</p>
<p class='f'>I[f, y, x] = pixel number f·(N<sub>x</sub>·N<sub>y</sub>) + y·N<sub>x</sub> + x</p>
<p>x is the fast axis (one line), y the slow axis. Every line is scanned in the same direction
(the mirror flyback is discarded), so no lines are flipped.</p>
<p><b>Sum all</b>: I[y, x] = Σ<sub>f</sub> I[f, y, x]. Photon counts add up; signal-to-noise
improves by √(number of frames), but anything that moved between frames is smeared.</p>
""")

HELP["scanbin"] = ("Pixel binning (scan)", f"""{_STYLE}
<p>Adds up blocks of m × m neighbouring pixels (same m along x and y):</p>
<p class='f'>B[i, j] = Σ<sub>k=0…m−1</sub> Σ<sub>l=0…m−1</sub> I[i·m + k, j·m + l]</p>
<p>Pixel size becomes m × 100 nm; photons per pixel × m², signal-to-noise × m.
Rows/columns left over at the edge are dropped.</p>
""")

HELP["bg_scan"] = ("Background subtraction (scan)", f"""{_STYLE}
<p><b>Per-column median</b>: for every x, subtract the median over all rows y:</p>
<p class='f'>D[y, x] = G[y, x] − median<sub>y'</sub> G[y', x]</p>
<p><b>Per-row median</b>: for every y, subtract the median over all columns x:</p>
<p class='f'>D[y, x] = G[y, x] − median<sub>x'</sub> G[y, x']</p>
<p>Per-row removes background that differs from line to line (laser power drift while the
frame is recorded). The median ignores the few bright pixels with real signal.
Values can become negative and are shown as black.</p>
""")

HELP["profile"] = ("Profile of visible area", f"""{_STYLE}
<p>Sums the processed image (after binning, blur and background) over the rows that are
currently visible in the image, for every column:</p>
<p class='f'>P[x] = Σ<sub>y = y<sub>0</sub>…y<sub>1</sub></sub> D[y, x]</p>
<p>Zoom (magnifier in the toolbar) onto the DNA between the beads: the profile then shows the
fluorescence along the DNA, i.e. where proteins are bound. The rows used are written above the
profile. The profile uses photon counts; Min/Max/Gamma do not affect it.</p>
""")

HELP["export_scan"] = ("Export TIFF (scan)", f"""{_STYLE}
<p>Saves the processed frame (or sum of frames) after binning, blur and background subtraction
as a 32-bit floating-point TIFF, one page per channel (rows = y, columns = x).
With no processing, the values are exactly the photon counts.</p>
""")

# --------------------------------------------------------------------------- force-distance
HELP["fd_channels"] = ("Force and distance channels", f"""{_STYLE}
<p>The curve uses the low-frequency (“LF”, ~15 Hz) channels that Bluelake stores with a
timestamp per point:</p>
<ul>
<li><b>Force LF/Force 2x</b> (default): force on bead 2 along the DNA (x). Force 1x is usually
the same with opposite sign.</li>
<li><b>Force LF/Trap 1, Trap 2</b>: total force magnitude on each bead.</li>
<li><b>Distance/Distance 1</b> (default): bead-to-bead distance from the bright-field bead
tracking, in µm (surface to surface when the bead templates are set up that way).</li>
</ul>
<p>Only points with timestamps between the start and stop time of the FD curve / marker are
used. If force and distance have different timestamps, the force is linearly interpolated onto
the distance timestamps:</p>
<p class='f'>F(t<sub>d</sub>) = F<sub>i</sub> + (F<sub>i+1</sub> − F<sub>i</sub>)·(t<sub>d</sub> − t<sub>i</sub>)/(t<sub>i+1</sub> − t<sub>i</sub>)</p>
""")

HELP["fd_color"] = ("Colour", f"""{_STYLE}
<p><b>Colour by time</b>: each point is coloured from light (start) to dark (end) blue.
Shows the order of the points, so hysteresis loops can be followed.</p>
<p><b>Stretch / relax</b>: the distance is smoothed with a 5-point running mean, then</p>
<p class='f'>stretch if d(t<sub>i+1</sub>) − d(t<sub>i−1</sub>) ≥ 0, &nbsp; relax otherwise</p>
<p>(central difference of the smoothed distance). Stretch = blue, relax = orange.</p>
<p>The colouring does not change the data or the fit.</p>
""")

HELP["fd_offset"] = ("Force offset", f"""{_STYLE}
<p>If the force was not zeroed before the measurement, the curve is shifted up or down.
This option estimates the offset from the most slack part of the curve:</p>
<p class='f'>F<sub>0</sub> = median of F over the points with d ≤ 5th percentile of d<br>
F' = F − F<sub>0</sub></p>
<p>Only correct when the DNA is really slack (F ≈ 0) at the shortest distances in the curve.
The corrected force is also used by the fit and the CSV export.</p>
""")

HELP["ewlc"] = ("Extensible worm-like chain (Odijk)", f"""{_STYLE}
<p>Model for the extension of double-stranded DNA under tension (Odijk 1995):</p>
<p class='f'>d(F) = L<sub>c</sub> · ( 1 − ½ √( k<sub>B</sub>T / (F · L<sub>p</sub>) ) + F / S )</p>
<ul>
<li>L<sub>c</sub>: contour length. λ-DNA, 48.5 kbp × 0.34 nm = 16.5 µm.</li>
<li>L<sub>p</sub>: persistence length, ~50 nm for bare DNA in physiological salt.
Protein binding/condensation typically changes it.</li>
<li>S: stretch modulus, ~1000–1500 pN.</li>
<li>k<sub>B</sub>T = 4.11 pN·nm at 25 °C.</li>
</ul>
<p>Only valid between ~1 pN and the overstretching plateau (~60 pN, set “Fit to” ≤ 30–40 pN).</p>
<p><b>Fit</b>: the points with Fit from ≤ F ≤ Fit to (grey band) are fitted by least squares
on the distance:</p>
<p class='f'>minimise Σ<sub>i</sub> ( d<sub>i</sub> − d(F<sub>i</sub>; L<sub>c</sub>, L<sub>p</sub>, S) )²</p>
<p>(scipy curve_fit, starting from the values in the boxes). The ± values are the standard
errors from the covariance matrix; they assume independent points and are usually
too small. Stretch and relax points are both used.</p>
<p>Note: “Distance 1” is measured between bead surfaces only if the bead tracking templates
were set up that way; an offset in the distance shows up directly in L<sub>c</sub>.</p>
""")

HELP["fd_pin"] = ("Compare curves", f"""{_STYLE}
<p><b>Pin current</b> keeps the current curve on the plot as a coloured line while you select
other items, e.g. pin “DNA 6.0, FD initial”, then open “DNA 6.0, FD final” to see what the
protein did to the tether. Pinned curves use the same force/distance channels they were
loaded with, and the force offset setting.</p>
""")

HELP["overview"] = ("Overview", f"""{_STYLE}
<p>One preview per item (kymograph, scan, FD curve, marker) in the selected folder.
Click a preview to open it.</p>
<ul>
<li><b>Group by DNA tether</b>: items whose name contains “DNA &lt;number&gt;” are put in
one row per tether (“DNA 6.0, FD initial” and “DNA 6, kymo” both go to DNA 6). Items without
a number go under “Other”.</li>
<li><b>Kymographs</b>: RGB composite with the time axis binned to ≤ 600 columns, plus Force 2x
below. <b>Scans</b>: RGB composite (all frames summed). <b>FD curves</b>: force vs distance,
coloured by time. <b>Markers</b>: force vs distance if the distance changed by more than
0.5 µm, otherwise force vs time.</li>
<li>Preview contrast per channel: from the median (black) to the 99.5th (kymo) / 99th (scan)
percentile. A channel whose 99.5th percentile is less than 3·√(median+1) above its median
(only dark counts) is left out.</li>
</ul>
<p>Previews are rendered in the background and cached in ~/.cache/ctrap_viewer, so a folder
opens instantly the second time. A changed file gets a new preview.</p>
<p><b>Export PDF</b>: one A4 page per group (12 previews per page), useful for the lab notebook.</p>
""")

# --------------------------------------------------------------------------- single-file view
HELP["file_tree"] = ("What is in the file", f"""{_STYLE}
<p>A simplified version of what pylake's <code>print(file)</code> shows:</p>
<ul>
<li><b>Measurements</b>: the kymographs, scans, FD curves and markers saved in the file
(<code>file.kymos</code>, <code>file.scans</code>, <code>file.fdcurves</code>,
<code>file.markers</code>) and notes. Click one to open it. A measurement is only a name, a start
and a stop time (plus scan geometry for kymos/scans); its data comes from the channels below,
cut to that time range.</li>
<li><b>Channels</b>: data recorded over time. Tick channels to plot them in “Channels vs time”.
<i>Continuous</i> channels (Force HF, Photon count, Trap position) are sampled at a fixed rate
(78.125 kHz); the low-frequency channels (Force LF, Distance, Bead position) are timestamped
points at ~15 Hz. Instead of data type and size, the list shows rate and duration.</li>
<li><b>Force calibration</b>: every calibration stored in the file (pylake's
<code>file.force1x.calibration</code>), with trap stiffness κ, displacement sensitivity Rd and
force sensitivity Rf. Click for all fitted values and settings.</li>
<li><b>Settings</b>: channels with a single value, i.e. a setting that did not change during
the file (laser power, valves, trap 2 position).</li>
</ul>
<p>Left out: the <i>Info wave</i> (it only tells which photon samples belong to which pixel and is
used to rebuild kymographs and scans), data types and dataset sizes. “Full file contents” shows
everything.</p>
<p>◀ ▶ (Alt+↑/↓) and the drop-down open the other .h5 files in the same folder.</p>
""")

HELP["channels"] = ("Channels vs time", f"""{_STYLE}
<p>Every ticked channel gets its own plot; all share the time axis (seconds since the first
sample in the file). Shaded bands show when each measurement (kymograph, FD curve, …) ran.</p>
<p><b>Time range</b>: the whole file, or only the time span of one measurement.</p>
<p><b>Points per channel</b>: continuous channels (78 kHz, millions of samples) are reduced to at
most this many points by splitting the range into blocks of b samples:</p>
<p class='f'>force, position: &nbsp; y<sub>k</sub> = (1/b) Σ<sub>i</sub> x[k·b + i] &nbsp; (block mean)<br>
photon count: &nbsp; r<sub>k</sub> = Σ<sub>i</sub> n[k·b + i] / (b / 78125 Hz) &nbsp; (count rate, shown in kHz)</p>
<p>Example: 300 s at 78.125 kHz = 23.4 M samples, 4000 points → b = 5860 samples = 75 ms per
point. Block means hide fast spikes; raise the number of points (or choose a shorter range)
to see them.</p>
<p>Low-frequency channels (~15 Hz) are averaged the same way when they have more points than the
limit (e.g. 300 s = 4500 points; with Points = 250 → blocks of 18 points = 1.2 s), otherwise
plotted unchanged. Choose 100–500 points to see the general trend of a long recording.</p>
<p><b>Confocal diagnostics</b> (excitation laser powers) are settings, logged only when they
change, so they are drawn as steps: each value holds until the next logged value. The value at
the start of the plot is the last one logged before it, often long before the recording
started. These points are never averaged, and the cursor read-out shows the value in effect.
A laser with a single logged value can also be ticked; it is plotted as a flat line.</p>
<p><b>Plot order &amp; heights ▾</b>: ▲ ▼ move a plot (kymograph included) up or down; the slider
sets its relative height. The order is kept when you tick more channels or open another file.</p>
""")

HELP["navigate"] = ("Zoom and scroll", f"""{_STYLE}
<p>All plots in this tab share one time axis, so zooming or scrolling in any of them moves all of
them, kymograph included.</p>
<ul>
<li><b>Drag left/right</b> in any plot (with “Drag to zoom time” on): the time window you
drag over is shaded in all plots; on release it fills the view. Only time changes, the y-axes
are kept. <b>Double-click</b> goes back to the previous window (same as the toolbar's ←).
A click without dragging does nothing.</li>
<li><b>Scroll up/down</b> (mouse wheel or two fingers on the trackpad): zoom in/out in time,
centred on the mouse.</li>
<li><b>Scroll sideways</b> (trackpad) or <b>Shift + scroll</b>: move along time.</li>
<li><b>Scrollbar</b>, <b>◀ ▶</b> (half a window) and <b>Window</b> (length of the visible part
in seconds), <b>Show all</b>.</li>
<li>The toolbar's magnifier (drag a box, zooms time <i>and</i> y) and pan tools work as well;
while one of them is active, drag-to-zoom-time is off. Click the tool again to switch it off.</li>
<li><b>Plot heights ▾</b> (above the plot): a slider per plot sets its relative height, e.g.
kymograph 3 and each channel 1 → the kymograph gets 3/(3+n) of the height. The zoom is kept.</li>
</ul>
<p>The vertical line follows the mouse through all plots; the line under the plot gives the time
and the value of every channel at that time (the plotted point closest to the mouse),
and the position along the kymograph.</p>
<p>When you zoom in, the channels are re-read from the file for the visible window (plus half a
window either side), so the block size b shrinks with the window and fast events become visible:
e.g. with Points = 4000 the whole 290 s file shows Force HF as 36 ms blocks, a 2 s window as
0.5 ms blocks (39 samples), a 0.2 s window at the full 78 kHz. The force/distance y-axes rescale to the visible data.</p>
<p>The kymograph is drawn exactly as in the Kymograph tab (binning, blur, background, Min/Max,
gamma, colour). Its settings are shown on the left while this tab is open; changes apply to both
tabs.</p>
""")

HELP["notes"] = ("Notes on this file", f"""{_STYLE}
<p>Write anything about the measurement here (what happened, conditions, whether it is usable).
The text is saved automatically ~1 s after you stop typing, when you open another file and when
you close the program.</p>
<p>It is stored as a plain text file next to the data, with the same name:</p>
<p class='f'>20261204-115310 Kymograph DNA 6.0, ….h5<br>
20261204-115310 Kymograph DNA 6.0, ….notes.txt</p>
<p>so it stays with the data when the folder is copied or shared, and can be opened with any text
editor. The .h5 file itself is never changed. If the data folder cannot be written to, the note is
saved in ~/C-Trap notes/&lt;folder name&gt;/ instead (shown next to “saved ✓”).
Deleting all text deletes the notes file.</p>
<p>Files that have notes are marked with ✎ in the file drop-down. Notes written in Bluelake
itself are listed under Measurements as “Note”.</p>
""")

# --------------------------------------------------------------------------- event tracks
HELP["tracks"] = ("Event tracks: marking", f"""{_STYLE}
<p>Mark binding events or condensates by hand. The software then measures them on the
<b>raw photon counts</b> C[p, t] of the kymograph. The display settings (binning, blur,
background, contrast) only change what you see while clicking; they never change the numbers.</p>
<p><b>Marking</b> (button or <b>T</b> on the plot):</p>
<ul>
 <li>Click points along the event, from where it appears to where it disappears. Straight lines
     between the clicks form the <i>guide</i>. Click wherever the event changes direction; a
     point every few seconds is usually enough. Zoom in with the trackpad or mouse first (see
     <i>Zoom and move</i> below). A click only counts when the mouse does not move while the
     button is down; a drag moves the view instead.</li>
 <li><b>Enter</b>, a double-click or a right-click finishes the track. <b>Backspace</b> removes
     the last point and <b>Esc</b> cancels.</li>
 <li>The track covers every line whose centre lies between the first and the last click:
     line t belongs to the track when t<sub>first</sub> ≤ t<sub>centre</sub> ≤ t<sub>last</sub>.</li>
</ul>
<p><b>For each line of the track</b>:</p>
<ol>
 <li><b>Refinement</b>: the event's centre c[t] is found near the guide.</li>
 <li><b>Spatial range</b>: the pixels lo[t] … hi[t] around c[t] that belong to the event.</li>
 <li><b>Intensity</b>: I[t] = Σ<sub>p=lo…hi</sub> C[p,t] − (hi − lo + 1) · bg[t].</li>
</ol>
<p>From c[t] you get the MSD and D; from the first and last line you get the dwell time.</p>
<p><b>On the plot</b>: each track is drawn as its refined centre line. The selected track also
shows its range (shaded, with edge lines), the background bands (hatched) and your clicks (×).
Click a track to select it and <b>Delete</b> to remove it; the remaining tracks are then
numbered 1, 2, 3 … again in their order (the .tracks.csv is updated too). <b>Shift + scroll</b> changes the
selected track's half-width (or k, or threshold).</p>
<p><b>Zoom and move</b> (while the event tracks are shown; also while marking):</p>
<ul>
 <li><b>Scroll up/down</b> (two fingers on the trackpad or mouse wheel) or <b>pinch</b>: zoom
     time and position around the mouse. Hold <b>⌥ Alt</b> to zoom time only, <b>⌘ Cmd / Ctrl</b>
     to zoom position only. Over the trace below the kymograph only time zooms.</li>
 <li><b>Scroll sideways</b>: move along time. <b>Drag</b> on the kymograph: move in any direction.</li>
 <li><b>Double-click</b> on empty space (not while marking) or <b>H</b>: full kymograph.</li>
 <li>You cannot zoom out beyond the kymograph, nor in beyond 5 lines × 5 pixels. The toolbar's
     ← → buttons step through the views (one step per zoom gesture or drag); its magnifier and
     pan tools still work, but clicks on the plot are ignored while one of them is on.</li>
</ul>
<p><b>Colours</b>: the track colours are chosen for the image as it is displayed. Of ten vivid
candidates, the six with the largest colour difference ΔE (CIE L*a*b*) to the displayed pixels
are used; the score of a candidate is the 10th percentile of ΔE over all pixels or over the
brightest quarter of pixels (where the events are), whichever is lower. So on a red colormap no
red or orange is used. Changing colormap or contrast can therefore change the colours. Every line
and label also has a black outline, so it stays visible on light and dark parts of the image.
The number of each track sits in a box of its colour at the start of the track (white border =
selected). If there is no room, or the start is outside the zoomed view, it moves inside the plot,
just above the line.</p>
<p><b>✔ Done event tracking</b>: tick it when you have finished a kymograph. The file then shows
✔ in the file drop-down and the kymograph ✔ in the measurement list (✎ = the file has notes).
It is saved in the .tracks.json and as kymo_done (1/0) in the .tracks.csv, so the notebook can
analyse only finished kymographs. It changes nothing else.</p>
<p><b>Speed</b>: measuring and saving happen in the background, so you can go on clicking. A new track is
shown as its clicked path (dashed, “…” in the list) until it is measured. The plots below the kymograph
wait until you pause.</p>
<p><b>Saving</b>: tracks are saved automatically after every change (the .tracks.json right away, the .csv
files a few seconds later, and always before the program closes), next to the data as
<span class='f'>&lt;file name&gt;.tracks.json</span> (one file per .h5, tracks grouped per
kymograph). Only your clicks and the settings are stored; the results are recomputed when the
file is opened. Next to it, <span class='f'>&lt;file name&gt;.tracks.csv</span> holds the raw
tracking of every line (see ⓘ next to “Show CSV”). The .h5 is never changed. If the folder cannot
be written to, both files go to ~/C-Trap notes/&lt;folder&gt;/.</p>
<p><b>◂ ▸ in the Duration column</b>: the track touches the first or last line of the kymograph,
so the real event may be longer than measured (censored).</p>
""")

HELP["track_pair"] = ("Red + green events", f"""{_STYLE}
<p>For one molecule with a red and a green fluorophore, to compare the two intensities over time.
You mark the event <b>once</b>; red and green are then measured <b>separately</b> along the same path and
over exactly the same lines (the same time window).</p>
<p><b>Marking</b>: press the button (or <b>E</b> on the plot), click along the event from where the
first colour appears to where the last one disappears, and press Enter. If your display does not show
both red and green, it does so while you mark; your own display comes back afterwards and is what
gets saved.</p>
<p><b>Measuring</b>: the event is stored as two tracks with the same clicks and the same event number,
<b>3R</b> (channel Red) and <b>3G</b> (channel Green). Each is computed like any other track from the
photon counts of its own channel: centre, spatial range, background and intensity. So line t of 3R and
line t of 3G are the same moment, and I<sub>red</sub>[t] and I<sub>green</sub>[t] can be compared directly.</p>
<p><b>When one colour is dark</b> (bleached, or not there yet), its refinement follows noise near your path,
so its position and MSD mean nothing there. The intensity is hardly affected with the standard range
(± 3σ): in a simulated track it came out 0.02 photons/line too high in the dark part, against 5.5
photons/line in the bright part. With a much narrower range the noise peaks count more. To measure both
colours in exactly the same pixels, set Refinement to <i>None (use clicks)</i> and the range to
<i>Fixed width</i>.</p>
<p><b>Settings</b> apply to both colours (type, refinement, range, background …), so they are measured the
same way; only the channel differs. <b>Redraw path</b> gives both the new path, and <b>Delete</b> removes both.</p>
<p><b>Measure red + green</b> does the same for a track you already have: the other colour is added
with the same clicks (a track measured on Sum or Blue becomes the red part). <b>Keep only red / green</b>
removes the other colour again.</p>
<p><b>On the plot</b> both parts have the same colour and number: 3R solid with its number at the start,
3G dashed with its number at the end. The plots below show position, intensity and profile of both
colours; the MSD is of the selected one.</p>
""")

HELP["track_label"] = ("Track type", f"""{_STYLE}
<p>A free label (single, condensate, other, or type your own), stored with the track and
written to every row of the .tracks.csv so you can group the tracks later. It does not change any
calculation.</p>
<p>The settings in this box belong to the <b>selected</b> track: changing them recomputes that
track. With no track selected (Esc on the plot, or click on empty space) they are the settings
for the next track you mark. A new track always gets the settings shown here
(a red + green event always uses the channels Red and Green).</p>
""")

HELP["track_channel"] = ("Track channel", f"""{_STYLE}
<p>The photon-count channel used for refinement, range and intensity. <b>Sum</b> adds the
channels: C[p,t] = Σ<sub>c</sub> C<sub>c</sub>[p,t]. The default is the channel with the most
photons in the kymograph.</p>
""")

HELP["track_refine"] = ("Refinement (finding the centre)", f"""{_STYLE}
<p>Your clicks are accurate to about ±1–2 pixels (±100–200 nm). That jitter would look like
diffusion in the MSD, so the centre of the event is measured in the data on every line t.
The search uses the profile S[p,t] (C summed over ± “Lines summed” lines) in a window of
2r + 1 pixels (r = “Window ±”) around the guide g[t].</p>
<p><b>Centroid</b> (2 iterations, the second with the window re-centred on the first result):</p>
<p class='f'>w[p] = max(S[p,t] − median<sub>window</sub>(S[·,t]), 0)<br>
c[t] = Σ p·w[p] / Σ w[p]<br>
c[t] is limited to g[t] ± r (it never wanders further than r from your path)</p>
<p><b>Gaussian fit</b>: the centroid first, then a least-squares fit to the 2r + 1 pixels around
it (Levenberg–Marquardt):</p>
<p class='f'>S[p,t] ≈ a·exp(−(p − μ)² / 2s²) + b,  &nbsp; a, b ≥ 0, &nbsp; 0.3 ≤ s ≤ r<br>
c[t] = μ</p>
<p>A line where there are no photons above the median, or where μ ends on the window edge, has no
centre (failure). On such lines the range is placed on the guide and the MSD skips them; the
number of failed lines is shown under the track list.</p>
<p><b>None (use clicks)</b>: c[t] = g[t]. Fine for intensity and dwell time of a condensate, but
then the MSD only measures your clicks.</p>
<p><b>Which to use</b> (one simulated track each: 100 nm pixels, 33 ms lines, spot σ = 150 nm,
D = 0.01 and 0.05 µm²/s, 5 px window): for bright spots (peak ≈ 4 photons/px/line) both methods
gave D within ~15 %. For dim spots (peak ≈ 1.5 photons/px/line) the Gaussian fit gave D within
10 %, but the centroid was ~40 % too low; summing ±2 lines fixed it (see “Lines summed”).
So the Gaussian fit is the default.</p>
""")

HELP["track_refine_px"] = ("Refinement window", f"""{_STYLE}
<p>Half-width r of the search window, in pixels: the window is 2r + 1 pixels around the guide.
The centre can move at most r pixels away from your clicked path.</p>
<ul>
 <li>Too small: a moving event leaves the window between your clicks, and the centroid is pulled
     toward the window centre. That underestimates D (in simulations, r = 3 px gave D 30 % too
     low for D = 0.05 µm²/s with clicks every 3 s).</li>
 <li>Too large: a neighbouring event or a condensate edge gets into the window.</li>
</ul>
<p>Rule of thumb: r ≥ 2·(spot σ in px) + the largest distance between the event and your clicked
line. 5 px (500 nm) is a good start. In Threshold mode the peak is also searched within ± r.</p>
""")

HELP["track_refine_lines"] = ("Lines summed for refinement", f"""{_STYLE}
<p>Before refining, each line is replaced by the sum of itself and k lines on either side:</p>
<p class='f'>S[p,t] = Σ<sub>j=−k…k</sub> C[p, t+j]</p>
<p>This gives (2k + 1)× more photons per profile, so the centre of dim events is found much more
often. It is used only to <i>find the centre</i> (and the edges in Threshold mode); the
intensity always uses single lines.</p>
<p><b>Side effect on the MSD</b>: neighbouring centres now share data, so they are correlated
and the positions are smoothed over 2k + 1 lines. This lowers the MSD at short lags; in
simulations k = 2 gave D about 20 % too low for fast events and made σ<sub>loc</sub> ≈ 0. Use
k = 0 for MSD whenever the event is bright enough, and fit lags ≥ 2k + 1 when k > 0.</p>
""")

HELP["track_range"] = ("Spatial range", f"""{_STYLE}
<p>Which pixels belong to the event on each line: lo[t] … hi[t]. The intensity is summed over
them. Let i[t] = round(c[t]) be the pixel of the refined centre.</p>
<p><b>Fixed width</b> (single spots): h = round(half-width / pixel size)</p>
<p class='f'>lo = i − h, &nbsp; hi = i + h &nbsp;&nbsp; (2h + 1 pixels on every line)</p>
<p>For a diffraction-limited spot (σ ≈ 150 nm), ± 0.3 µm (7 px) contains ~95 % of its photons.</p>
<p><b>± k·σ of profile</b> (spots of unknown size): the mean profile of the track (C averaged
over all lines, aligned on i[t]) is fitted with a Gaussian, giving σ; then h = round(k·σ). It is
one width for the whole track. k = 2 → ~95 % of the photons of a Gaussian spot.</p>
<p><b>Threshold</b> (condensates, sizes that change over time): on each line the profile
S[p,t] (summed over ± “Lines summed”, then smoothed with a 1 px Gaussian) is searched for its
peak within ± r of i[t]. Then</p>
<p class='f'>base = median of the smoothed line (all pixels)<br>
level = base + f·(peak − base) &nbsp;&nbsp; (f = Threshold)<br>
lo, hi = the last pixels left and right of the peak that are still ≥ level</p>
<p>Finally lo and hi are each replaced by their median over ± “Edge median” lines, to suppress
single-line noise. f = 0.5 gives the full width at half maximum. Lower f gives a wider range.</p>
<p>The profile plot (third panel) shows the mean aligned profile with the mean range shaded, so
you can check that the range covers the event. <b>Shift + scroll</b> on the kymograph changes the
half-width (± 1 px), k (± 0.2) or the threshold (∓ 0.05) of the selected track.</p>
""")

HELP["track_bg"] = ("Background", f"""{_STYLE}
<p><b>Local bands</b>: two bands of w pixels (“Band width”), one on each side of the range, each
starting g pixels (“Gap”) from the range edge:</p>
<p class='f'>left: &nbsp;p = lo − g − w … lo − g − 1<br>
right: p = hi + g + 1 … hi + g + w<br>
bg[t] = (Σ<sub>bands</sub> C over ± m lines) / (number of band pixels over ± m lines)</p>
<p>That is the mean background per pixel per line, averaged over ± m lines (“Bg averaged”) to
reduce its noise. Bands are clipped at the kymograph edge. The gap keeps the tails of the event
out of the background. The selected track shows its bands hatched on the kymograph.</p>
<p>The intensity is then</p>
<p class='f'>I[t] = Σ<sub>p=lo…hi</sub> C[p,t] − (hi − lo + 1)·bg[t]</p>
<p>in photons per line. Divide by the line time for photons/s. Its noise per line is Poisson:
√(Σ C) plus the background noise.</p>
<p><b>Marked region</b>: one rectangle per kymograph that you drag over a part without events
(“▭ Mark region”). The background is the mean count per pixel per line in it, in the track's
channel, the same on every line:</p>
<p class='f'>bg = Σ<sub>region</sub> C[p,t] / (N<sub>lines</sub> · N<sub>px</sub>)</p>
<p>Use it when the background does not change along the DNA or in time, or when an event sits
next to a condensate, another event or the DNA end, where the local bands would measure
something else. See ⓘ next to “Region”.</p>
<p><b>None</b>: bg = 0; I is the raw sum.</p>
<p>If another event lies within the bands, the background is too high. Move the bands with Gap
or make them narrower, or use a marked region.</p>
""")

HELP["track_bg_region"] = ("Marked background region", f"""{_STYLE}
<p>Press <b>▭ Mark region</b> and drag a rectangle over a part of the kymograph that contains no
events. It is one region per kymograph, shared by all its tracks whose Background is “Marked
region”; marking a new one replaces it, ✕ removes it. It is drawn dashed on the kymograph.</p>
<p>The region holds every line whose centre lies inside the rectangle (l<sub>0</sub> … l<sub>1</sub>) and every
pixel whose centre lies inside it (p<sub>0</sub> … p<sub>1</sub>). For the track's channel:</p>
<p class='f'>bg = mean of C[p, l] over the region &nbsp;(photons per pixel per line)<br>
standard error = sd(C[p, l]) / √(N<sub>lines</sub> · N<sub>px</sub>)<br>
I[t] = Σ<sub>p=lo…hi</sub> C[p,t] − (hi − lo + 1) · bg</p>
<p>Both numbers are shown under the button (for the selected track's channel). A large region
makes bg very precise: e.g. 1000 lines × 30 px = 30 000 values, so with bg ≈ 0.5 the standard
error is ≈ 0.004 photons/px/line, about 0.03 photons per line for a 7-pixel range.</p>
<p><b>Assumption</b>: the background is the same everywhere on the kymograph. Check it: mark the
region on bare DNA (not on empty buffer above/below the DNA, if the background there differs)
and compare a second region elsewhere; the means should agree within a few standard errors.
A track that overlaps the region gets a warning.</p>
<p>Saved with the tracks (.tracks.json) and in the .tracks.csv as bg_line_start, bg_line_end,
bg_px_start, bg_px_end (inclusive indices).</p>
""")

HELP["track_msd"] = ("MSD and diffusion coefficient", f"""{_STYLE}
<p>From the refined positions x[t] = (c[t] + 0.5)·pixel size (µm), for lags n = 1 … N/2 lines:</p>
<p class='f'>MSD(n) = mean over t of (x[t+n] − x[t])² &nbsp;&nbsp; (pairs where both lines were refined)<br>
τ = n · line time</p>
<p>The first K lags (“MSD fit lags”) are fitted with a straight line (ordinary least squares):</p>
<p class='f'>MSD(τ) = 2D·τ + 2σ<sub>loc</sub>²</p>
<p>giving the 1-D diffusion coefficient D (µm²/s) and the localisation error σ<sub>loc</sub>
(the offset; shown as 0 if the fit gives a negative offset). The fit line and the points used
are shown in the fourth panel.</p>
<p><b>Choosing K</b>: the MSD at long lags uses few, strongly overlapping pairs and is very
noisy, so only the first lags are fitted. With a large localisation error relative to the
step per line, a few more lags help (Michalet 2010, Phys. Rev. E 82, 041914). 4 is a good
default for tracks of ≳ 100 lines; for short tracks use 2–3.</p>
<p><b>Notes</b></p>
<ul>
 <li>Each line scans the spot in ~1 ms (pixel dwell × spot size), much shorter than the line
     time, so motion blur within a line is neglected.</li>
 <li>D of a condensate is the D of its intensity centre.</li>
 <li>With “Lines summed” > 0 the positions are smoothed: see that ⓘ.</li>
 <li>With refinement “None” the MSD describes your clicks, not the event.</li>
 <li>Drift of the DNA/traps adds to the MSD. A stationary event marked on the same
     kymograph gives a quick check (its D should be ≈ 0).</li>
</ul>
""")

HELP["track_export"] = ("The tracks CSV", f"""{_STYLE}
<p>Next to <span class='f'>&lt;file&gt;.tracks.json</span> (your clicks and settings) the viewer
keeps two CSV files, so the analysis can be done from CSV files alone
(<span class='f'>notebooks/track_analysis_example.ipynb</span> in the program folder does it step by step).
<b>Show CSV</b> shows them in Finder.</p>
<p><b>&lt;file&gt;.kymo.csv</b>: the kymograph. At the top, lines <span class='f'># key = value</span>:
pixel size, line time, t0 (start of line 0) and the <b>display settings</b> (display mode, colormap,
binning, blur, background, and per channel on/off, min, max, gamma). Then one row per kymograph
line: <span class='f'>line, Red_0 … Red_&lt;P−1&gt;, Green_0, …</span> = raw photon counts per pixel.
It is written (in the background) when the kymograph has tracks and the display settings
differ from the saved ones, about 2 s after the last change. A kymograph with tracks
<b>opens with these saved settings</b>, so it looks as you left it. (A file with several
kymographs gets one <span class='f'>&lt;file&gt;.kymo.&lt;kymograph&gt;.csv</span> each.)
About 1 MB per 500 lines × 300 pixels × 3 channels.</p>
<p><b>&lt;file&gt;.tracks.csv</b>, updated in the background about two seconds after the last change, holds the
<b>raw tracking only</b>: where the event is and which pixels belong to it on every line, plus
the settings. Nothing derived (no intensity, background, MSD or D).</p>
<p>One row per track and kymograph line. Pixel p covers [p, p+1) pixel sizes from the top of the
kymograph, so its centre is at (p + 0.5) · pixel size; line l is image column l.</p>
<ul>
<li><b>file, kymograph, track, label</b>: which event.</li>
<li><b>line</b>: index of the kymograph line.</li>
<li><b>guide_px</b>: your clicked path on this line (straight lines between the clicks).</li>
<li><b>centre_px</b>: refined centre c[t]; empty where refinement failed.</li>
<li><b>fit_amplitude, fit_sigma_px, fit_baseline</b>: the Gaussian a·exp(−(p−c)²/2s²) + b fitted
on this line (Refinement = Gaussian fit only), in photons of the profile used (summed over
± refine_lines lines if that is above 0).</li>
<li><b>lo_px, hi_px</b>: the spatial range, first and last pixel (inclusive).</li>
<li><b>profile_sigma_px</b>: σ of the track's mean profile (same on every row of a track; used
by “± k·σ”).</li>
<li><b>event</b> (last column): the event number shown in the viewer. The red and green part of one
event share it, so count events, not tracks. Empty in rows written before this column existed:
use the track number there.</li>
<li><b>channel … msd_fit_lags</b>: the settings of the track (same on every row of a track).</li>
</ul>
<p>Saved in the same folder as the .tracks.json (next to the .h5, or ~/C-Trap notes/&lt;folder&gt;/
if that folder cannot be written to). Rows of other kymographs in the same .h5 are kept.</p>
""")

