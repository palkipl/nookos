# NookOS

Kid-friendly home server OS. Preinstalled ARM64 disk image (no installer):
boot it and you land on the Nook setup screens. Native GTK UI (no browser),
local Ollama AI (llama3.2:1b preloaded), Minecraft/website/files/photos,
parent PIN and bedtime, background auto-updates from this repo.

- `overlay/` - everything installed into the image under /opt/nookos + systemd units
- `image-build/build-image.sh` - builds `nookos-arm64.qcow2` (UTM import)
- `version.json` - update manifest devices check in the background
- `updates/` - update payloads (also attached to GitHub Releases)

Login (SSH/console, Ctrl+Alt+F2): `nook` / `nook1234` - change it.
