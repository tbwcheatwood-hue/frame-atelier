#!/usr/bin/env bash
# Install Frame Atelier for the current user. Re-running updates the install.
set -euo pipefail

src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$src"

command -v python3 >/dev/null 2>&1 || {
  echo 'Install Python 3.10+ and python3-venv, then retry.' >&2
  exit 1
}
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo 'Python 3.10 or newer is required.' >&2
  exit 1
fi
python3 -c 'import venv' >/dev/null 2>&1 || {
  echo 'The python3-venv package is required. On Debian/Ubuntu: sudo apt install python3-venv' >&2
  exit 1
}
command -v ffmpeg >/dev/null 2>&1 || {
  echo 'FFmpeg is required for video export. On Debian/Ubuntu: sudo apt install ffmpeg' >&2
  exit 1
}

data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
prefix="$data_dir/frame-atelier"
apps="$data_dir/applications"
icons="$data_dir/icons/hicolor"
bin_dir="$HOME/.local/bin"
mkdir -p "$prefix" "$apps" "$bin_dir"

# Copy only the runtime tree, and drop stale files from an older install so a
# removed module can never shadow the current one.
if [[ "$src" != "$(realpath "$prefix")" ]]; then
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete "$src/fa/" "$prefix/fa/"
    rsync -a --delete "$src/assets/" "$prefix/assets/"
  else
    rm -rf "$prefix/fa" "$prefix/assets"
    cp -R "$src/fa" "$src/assets" "$prefix/"
  fi
  cp -f "$src/launch.py" "$src/requirements.txt" "$prefix/"
fi
if [[ -d "$prefix/fa" ]]; then
  find "$prefix/fa" -type d -name __pycache__ -prune -exec rm -rf -- {} + 2>/dev/null || true
  find "$prefix/fa" -type f -name '*.pyc' -delete 2>/dev/null || true
fi

for size in 64 128 256 512; do
  if [[ -f "$prefix/assets/icon/frame-atelier-$size.png" ]]; then
    install -Dm644 "$prefix/assets/icon/frame-atelier-$size.png" \
      "$icons/${size}x${size}/apps/frame-atelier.png"
  fi
done

if [[ ! -x "$prefix/.venv/bin/python" ]]; then
  python3 -m venv "$prefix/.venv" || {
    echo 'Could not create the virtual environment. Install python3-venv.' >&2
    exit 1
  }
fi
"$prefix/.venv/bin/python" -m pip install --disable-pip-version-check -q \
  -r "$prefix/requirements.txt"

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
        f"TryExec={desktop_exec(launcher)}\n"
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
    try:
        x = subprocess.run(["xdg-user-dir", "DESKTOP"], text=True,
                           capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        x = None
    if x is not None and x.returncode == 0 and x.stdout.strip():
        candidate = Path(x.stdout.strip())
        if candidate != Path.home():
            desktop = candidate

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
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=False)
    print(f"Desktop shortcut: {shortcut}")

if shutil.which("update-desktop-database"):
    subprocess.run(["update-desktop-database", str(apps)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=30, check=False)
if shutil.which("gtk-update-icon-cache"):
    subprocess.run(["gtk-update-icon-cache", "-f", "-t", str(icons)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=30, check=False)

print(f"Installed per-user. Launch from the app menu or run: {shlex.quote(str(launcher))}")
PYINSTALL
