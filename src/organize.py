"""Sort a measurement-day folder into one subfolder per tether.

  20261204_sox2_80nM/20261204-120000 Kymograph DNA 6.0, ….h5     (+ .notes.txt, .tracks.json, …)
      ->  20261204_sox2_80nM/DNA 6/20261204-120000 Kymograph DNA 6.0, ….h5   (+ the same companions)

The tether is the "DNA <n>" in the file name ("DNA 6", "DNA 6.0" -> "DNA 6"). A file without a
DNA number gets a folder of its own, named after the measurement (time stamp and type removed);
files with the same time stamp (a Marker and its Kymograph) share one folder.
Companion files (same name + another extension: notes, tracks, kymograph CSV) move with their .h5.
Other files (pictures, …) stay where they are. Files are only moved, never changed or deleted;
nothing is overwritten.

Command line (shows the plan; add --apply to move):
    python organize.py "<day folder>" ["<day folder>" …] [--apply]
"""

import re
import sys
from pathlib import Path

DAY_RE = re.compile(r"^\d{8}")                       # day folders start with YYYYMMDD
STAMP_RE = re.compile(r"^\d{8}-\d{6}\s+")
TYPE_RE = re.compile(r"^(Kymograph|Marker|Scan|FD Curve|Point Scan)\s+", re.I)
DNA_RE = re.compile(r"\bDNA\s*(\d+)(?:\.0+)?(?![\d.])", re.I)


def day_folder(path):
    """The measurement-day folder of a file: the nearest folder named YYYYMMDD…, else its folder."""
    p = Path(path)
    for d in ([p] if p.is_dir() else []) + list(p.parents):
        if DAY_RE.match(d.name):
            return d
    return p if p.is_dir() else p.parent


def group_name(h5_name):
    """'DNA <n>' for a tether, else the measurement's description (safe as a folder name)."""
    base = TYPE_RE.sub("", STAMP_RE.sub("", Path(h5_name).stem))
    m = DNA_RE.search(base)
    if m:
        return f"DNA {int(m.group(1))}"
    safe = re.sub(r'[/\\:*?"<>|]', "-", base).strip().rstrip(".")
    return safe[:80].strip() or Path(h5_name).stem


def companions(h5):
    """Files next to the .h5 that belong to it: same name followed by '.' (notes, tracks, kymo CSV)."""
    h5 = Path(h5)
    return sorted(f for f in h5.parent.iterdir()
                  if f != h5 and f.is_file() and f.name.startswith(h5.stem + "."))


def plan(day):
    """[(source, destination)] for every .h5 directly in the day folder and its companions."""
    day = Path(day)
    files = sorted(day.glob("*.h5"), key=lambda p: p.name.lower())
    # files with the same time stamp are one measurement (e.g. a Marker and its Kymograph):
    # they share the folder of the Kymograph (or of the first file)
    by_stamp = {}
    for h5 in files:
        m = STAMP_RE.match(h5.name)
        if m:
            by_stamp.setdefault(m.group(0), []).append(h5)
    moves = []
    for h5 in files:
        name = group_name(h5.name)
        m = STAMP_RE.match(h5.name)
        if not name.startswith("DNA ") and m and len(by_stamp[m.group(0)]) > 1:
            same = by_stamp[m.group(0)]
            lead = next((f for f in same if " Kymograph " in f.name), same[0])
            name = group_name(lead.name)
        dest = day / name
        for f in [h5] + companions(h5):
            if not f.name.endswith(".tmp"):
                moves.append((f, dest / f.name))
    return moves


def apply(moves):
    """Move the files. Returns (moved, skipped) where skipped lists (source, reason)."""
    moved, skipped = [], []
    for src, dst in moves:
        if dst.exists():
            skipped.append((src, "already exists in the destination"))
            continue
        try:
            dst.parent.mkdir(exist_ok=True)
            src.rename(dst)
            moved.append((src, dst))
        except OSError as e:
            skipped.append((src, str(e)))
    return moved, skipped


def describe(day, moves):
    out = [f"{day}:"]
    by = {}
    for src, dst in moves:
        by.setdefault(dst.parent.name, []).append(src.name)
    for g in sorted(by, key=lambda n: (not n.startswith("DNA "), int(n[4:]) if n[4:].isdigit() else 0, n)):
        out.append(f"  {g}/")
        out += [f"      {n}" for n in by[g]]
    if not moves:
        out.append("  nothing to move (already organised)")
    return "\n".join(out)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--apply"]
    if not args:
        sys.exit(__doc__)
    for d in args:
        mv = plan(d)
        print(describe(d, mv))
        if "--apply" in sys.argv:
            done, skip = apply(mv)
            print(f"  moved {len(done)} file(s)" + "".join(f"\n  skipped {s.name}: {r}" for s, r in skip))
        print()
