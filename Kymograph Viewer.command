#!/bin/zsh
cd "$(dirname "$0")"
# use Anaconda's Python if it is installed there, otherwise the python3 on the PATH
PY=/opt/anaconda3/bin/python3
[ -x "$PY" ] || PY=python3
"$PY" src/ctrap_viewer.py "$@"
