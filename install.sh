#!/bin/sh
# Installs Lunoriy Remote for the current user, no root needed. --build compiles the core here, --remove takes everything but your key and settings away.
set -eu
cd "$(dirname "$0")"
version=0.1.0
id=io.github.lunoriy.Remote
data="${XDG_DATA_HOME:-$HOME/.local/share}"; app="$data/lunoriy-remote/app"; bin="$HOME/.local/bin/lunoriy-remote"; desktop="$data/applications/$id.desktop"; icon="$data/icons/hicolor/scalable/apps/$id.svg"
glass="$data/icons/GlasIcons/scalable/apps/$id.svg"; auto="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$id.desktop"
if [ "${1:-}" = "--remove" ]; then
  rm -rf "${app:?}"; rm -f "$bin" "$desktop" "$icon" "$glass" "$auto"
  echo "Removed. Key and settings are still in $data/lunoriy-remote"; exit 0
fi
python3 - <<'END' || { echo "Install what is missing and start again:"; echo "  sudo pacman -Syu --needed python-gobject libadwaita gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-plugins-ugly gst-libav gst-plugin-pipewire gst-plugin-gtk4 gst-plugin-va"; exit 1; }
import sys
try:
    import gi
    for n, v in (("Adw", "1"), ("Gst", "1.0"), ("GstVideo", "1.0"), ("GstApp", "1.0")):
        gi.require_version(n, v)
    from gi.repository import Adw, Gst
    assert hasattr(Adw, "AlertDialog")
except Exception as e:
    sys.exit(f"Missing: Python bindings for GTK 4, libadwaita 1.5 or GStreamer ({e})")
Gst.init(None)
missing = [n for n in ("pipewiresrc", "capssetter", "videoconvertscale", "x264enc", "h264parse", "avdec_h264", "gtk4paintablesink", "appsrc") if not Gst.ElementFactory.find(n)]
if missing:
    sys.exit("Missing parts of GStreamer: " + ", ".join(missing))
if not any(Gst.ElementFactory.find(n) for n in ("nvh264enc", "vah264enc", "vah264lpenc")):
    print("Note: without gst-plugin-va the processor compresses the picture instead of the graphics card. It works, but takes more power.")
END
mkdir -p "$app" "$(dirname "$bin")" "$(dirname "$desktop")" "$(dirname "$icon")"
new="$app/core.new"; trap 'rm -f "$new"' EXIT
if [ "${1:-}" != "--build" ] && [ "$(uname -m)" = x86_64 ]; then
  echo "Downloading the core …"
  curl -fL --progress-bar -o "$new" "https://github.com/Lunoriy/Lunoriy-Remote/releases/download/v$version/lunoriy-remote-core-x86_64"
  echo "$(cat core.sha256)  $new" | sha256sum -c --quiet - || { echo "The download is damaged, nothing was installed."; exit 1; }
else
  command -v cargo >/dev/null || { echo "Rust is needed to build the core: https://rustup.rs"; exit 1; }
  (cd core && CARGO_TARGET_DIR=target cargo build --release --locked)
  cp core/target/release/lunoriy-remote-core "$new"
fi
chmod +x "$new"; mv "$new" "$app/core"
rm -rf "${app:?}/lunoriyremote"; cp -r lunoriyremote "$app/"; rm -rf "$app/lunoriyremote/__pycache__"
cp lunoriyremote/icon.svg "$icon"; if [ -d "$(dirname "$glass")" ]; then cp lunoriyremote/icon.svg "$glass"; fi
cat > "$bin" <<END
#!/bin/sh
LUNORIY_REMOTE_CORE="$app/core" PYTHONPATH="$app" exec python3 -P -m lunoriyremote "\$@"
END
chmod +x "$bin"
cat > "$desktop" <<END
[Desktop Entry]
Type=Application
Name=Lunoriy Remote
GenericName=Remote desktop
Comment=See and control the screen of somebody you know
Exec=$bin
Icon=$id
Categories=Network;RemoteAccess;
Keywords=Screen;Remote;Share;Control;Help;
StartupNotify=true
END
update-desktop-database "$data/applications" 2>/dev/null || true
for t in hicolor GlasIcons; do gtk-update-icon-cache -qtf "$data/icons/$t" 2>/dev/null || true; done
echo "Done. Start Lunoriy Remote from the app menu or with: $bin"
