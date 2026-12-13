#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")"
command -v python3 >/dev/null || { echo 'Install Python 3.10+ and python3-venv, then retry.' >&2; exit 1; }
command -v ffmpeg >/dev/null || { echo 'FFmpeg is required for video export. On Debian/Ubuntu: sudo apt install ffmpeg' >&2; exit 1; }
if ! python3 -c 'import sys;sys.exit(sys.version_info < (3,10))'; then echo 'Python 3.10 or newer is required.' >&2; exit 1; fi
prefix="${XDG_DATA_HOME:-$HOME/.local/share}/frame-atelier"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
bin_dir="$HOME/.local/bin"
mkdir -p "$prefix" "$apps" "$bin_dir"
if [[ "$PWD" != "$(realpath "$prefix")" ]]; then
  cp -R fa assets launch.py requirements.txt "$prefix/"
fi
python3 -m venv "$prefix/.venv"
"$prefix/.venv/bin/python" -m pip install -r "$prefix/requirements.txt"
python3 - "$prefix" "$bin_dir" "$apps" "$@" <<'PYINSTALL'
from pathlib import Path
import shlex, shutil, subprocess, sys
prefix, bindir, apps = map(Path, sys.argv[1:4])
launcher=bindir/"frame-atelier"
launcher.write_text('#!/bin/sh\nexec '+shlex.quote(str(prefix/'.venv/bin/python'))+' '+shlex.quote(str(prefix/'launch.py'))+' "$@"\n')
launcher.chmod(0o755)
escaped = str(launcher).replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`").replace("%","%%")
entry=apps/"frame-atelier.desktop"
entry.write_text('[Desktop Entry]\nType=Application\nName=Frame Atelier\nComment=Offline shot editor\nExec="'+escaped+'" %f\nIcon=applications-graphics\nTerminal=false\nCategories=Graphics;AudioVideo;\n')
if "--desktop" in sys.argv[4:]:
    desktop=Path.home()/"Desktop"
    if shutil.which("xdg-user-dir"):
        x=subprocess.run(["xdg-user-dir","DESKTOP"],text=True,capture_output=True)
        if x.returncode==0 and x.stdout.strip() and Path(x.stdout.strip())!=Path.home():
            desktop=Path(x.stdout.strip())
    desktop.mkdir(parents=True,exist_ok=True)
    shortcut=desktop/"Frame Atelier.desktop"
    shutil.copyfile(entry,shortcut);shortcut.chmod(0o755)
    print(f"Desktop shortcut: {shortcut}")
print(f"Installed per-user. Launch from the app menu or run: {shlex.quote(str(launcher))}")
PYINSTALL
