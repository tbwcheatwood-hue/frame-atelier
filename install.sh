#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")"
command -v python3 >/dev/null || { echo 'Install Python 3.10+ and python3-venv, then retry.' >&2; exit 1; }
command -v ffmpeg >/dev/null || { echo 'FFmpeg is required for video export. On Debian/Ubuntu: sudo apt install ffmpeg' >&2; exit 1; }
if ! python3 -c 'import sys;sys.exit(sys.version_info < (3,10))'; then echo 'Python 3.10 or newer is required.' >&2; exit 1; fi
data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
prefix="$data_dir/frame-atelier"
apps="$data_dir/applications"
icons="$data_dir/icons/hicolor"
bin_dir="$HOME/.local/bin"
mkdir -p "$prefix" "$apps" "$bin_dir"
if [[ "$PWD" != "$(realpath "$prefix")" ]]; then
  cp -R fa assets launch.py requirements.txt "$prefix/"
fi
for size in 64 128 256 512; do
  if [[ -f "$prefix/assets/icon/frame-atelier-$size.png" ]]; then
    install -Dm644 "$prefix/assets/icon/frame-atelier-$size.png" \
      "$icons/${size}x${size}/apps/frame-atelier.png"
  fi
done
python3 -m venv "$prefix/.venv"
"$prefix/.venv/bin/python" -m pip install -r "$prefix/requirements.txt"
python3 - "$prefix" "$bin_dir" "$apps" "$icons" "$@" <<'PYINSTALL'
from pathlib import Path
import shlex, shutil, subprocess, sys

prefix, bindir, apps, icons = map(Path, sys.argv[1:5])
launcher = bindir / "frame-atelier"
launcher.write_text(
    "#!/bin/sh\nexec "
    + shlex.quote(str(prefix / ".venv/bin/python"))
    + " "
    + shlex.quote(str(prefix / "launch.py"))
    + ' "$@"\n'
)
launcher.chmod(0o755)

def desktop_exec(path: Path) -> str:
    raw = str(path)
    if any(ch in raw for ch in (' ', '\t', '"', '\\', '$', '`', '%')):
        escaped = (
            raw.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("$", "\\$")
            .replace("`", "\\`")
            .replace("%", "%%")
        )
        return f'"{escaped}"'
    return raw

exec_bin = desktop_exec(launcher)
icon_256 = icons / "256x256" / "apps" / "frame-atelier.png"
icon_val = str(icon_256) if icon_256.is_file() else "applications-graphics"

def make_entry(with_file_arg: bool) -> str:
    exec_line = f"{exec_bin} %f" if with_file_arg else exec_bin
    return (
        "[Desktop Entry]\n"
        "Version=1.1\n"
        "Type=Application\n"
        "Name=Frame Atelier\n"
        "GenericName=Offline Shot Editor\n"
        "Comment=Native offline 2.5D shot editor and H.264 compositor\n"
        f"Exec={exec_line}\n"
        f"TryExec={launcher}\n"
        f"Icon={icon_val}\n"
        "Terminal=false\n"
        "Categories=AudioVideo;Video;\n"
        "Keywords=frame;atelier;shot;editor;compositor;parallax;video;\n"
        "StartupNotify=true\n"
        "StartupWMClass=Frame Atelier\n"
    )

entry = apps / "frame-atelier.desktop"
entry.write_text(make_entry(with_file_arg=True))

desktop = Path.home() / "Desktop"
if shutil.which("xdg-user-dir"):
    x = subprocess.run(["xdg-user-dir", "DESKTOP"], text=True, capture_output=True)
    if x.returncode == 0 and x.stdout.strip() and Path(x.stdout.strip()) != Path.home():
        desktop = Path(x.stdout.strip())

if desktop.is_dir() or "--desktop" in sys.argv[5:]:
    desktop.mkdir(parents=True, exist_ok=True)
    shortcut = desktop / "Frame-Atelier.desktop"
    shortcut.write_text(make_entry(with_file_arg=False))
    shortcut.chmod(0o755)
    legacy = desktop / "Frame Atelier.desktop"
    if legacy.exists():
        legacy.unlink()
    if shutil.which("gio"):
        subprocess.run(["gio", "set", str(shortcut), "metadata::trusted", "true"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"Desktop shortcut: {shortcut}")

if shutil.which("update-desktop-database"):
    subprocess.run(["update-desktop-database", str(apps)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if shutil.which("gtk-update-icon-cache"):
    subprocess.run(["gtk-update-icon-cache", "-f", "-t", str(icons)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

print(f"Installed per-user. Launch from the app menu or run: {shlex.quote(str(launcher))}")
PYINSTALL
