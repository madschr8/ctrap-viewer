"""Notes about a data file, kept in a text file next to it.

  <folder>/<name>.h5   ->   <folder>/<name>.notes.txt

The .h5 itself is never modified. If the data folder cannot be written to, the note is kept in
~/C-Trap notes/<folder name>/<name>.notes.txt instead.
"""

import os
from pathlib import Path

FALLBACK_DIR = Path.home() / "C-Trap notes"


def sidecar_path(h5_path):
    p = Path(h5_path)
    return p.with_name(p.stem + ".notes.txt")


def fallback_dir(h5_path):
    """~/C-Trap notes/<day folder>[/<tether folder>] for a file that cannot get its notes next to it."""
    from organize import day_folder
    p = Path(h5_path)
    day = day_folder(p)
    return FALLBACK_DIR / day.name / p.parent.relative_to(day)


def fallback_path(h5_path):
    p = Path(h5_path)
    return fallback_dir(p) / (p.stem + ".notes.txt")


def find(h5_path):
    """The existing notes file for this .h5, or None."""
    for p in (sidecar_path(h5_path), fallback_path(h5_path)):
        if p.is_file():
            return p
    return None


def load(h5_path):
    p = find(h5_path)
    return (p.read_text(encoding="utf-8"), p) if p else ("", None)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save(h5_path, text):
    """Save the note; returns the path written (None when an empty note was removed).

    An empty note deletes the notes file so no empty files are left behind.
    """
    existing = find(h5_path)
    if not text.strip():
        if existing:
            existing.unlink()
        return None
    target = existing or sidecar_path(h5_path)
    try:
        _write(target, text)
        return target
    except OSError:
        if target == fallback_path(h5_path):
            raise
        target = fallback_path(h5_path)
        _write(target, text)
        return target
