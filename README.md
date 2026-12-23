# NookOS base image — Raspberry Pi 5

A flashable Raspberry Pi OS Lite (64-bit, Trixie) image with the NookOS
kid-server shell and services scaffold baked in.

## ⚠️ Default login — change it immediately

- User: **`nook`** · Password: **`nook1234`** · SSH is **enabled**
- First thing after boot: `passwd` (and ideally add your SSH key, then
  disable password SSH). Anyone on your network can try this password
  until you change it. Parent PIN is set in first-boot setup.

## Flash it from your Mac (real Raspberry Pi 5)

1. Install **Raspberry Pi Imager** (raspberrypi.com/software).
2. Insert a microSD card (16 GB+) or NVMe drive.
3. In Imager: **Choose OS → Use custom** → pick `nookos-pi5.img.xz`.
4. **Choose Storage** → your card. **Next → Write.**
   - If Imager offers OS customisation, you may set Wi-Fi there — but
     don't change the username, or the kiosk autologin (user `nook`) breaks.
   - No Wi-Fi set in Imager? Plug in ethernet for first boot, or set
     Wi-Fi later with `sudo raspi-config` / `nmtui` over SSH/console.
5. Put the card in the Pi 5, connect the touchscreen/HDMI + power.
6. **First boot takes a while** (several minutes, needs internet): it
   installs the kiosk browser (cage + Chromium), Avahi (`nook.local`),
   Plymouth splash and Java, enables services, then **reboots itself**
   into the full-screen Nook dashboard.
7. From another device: `ssh nook@nook.local`, dashboard at
   `http://nook.local:8080`, kid site at `http://nook.local:8080/site/`.

Verify the download first (Mac Terminal):
`shasum -a 256 nookos-pi5.img.xz` and compare with `nookos-pi5.img.xz.sha256`.

## What works vs. what's scaffold

Works out of the box (after first-boot install):
- Full-screen NookOS dashboard kiosk (Minecraft / Website Builder /
  Files / AI Helper / Parents tiles), auto-start on boot
- Website server: dashboard on `:8080`, kid site at `:8080/site/`,
  Website Builder tile publishes text to the kid site
- Real storage meter, `nook.local` mDNS hostname, SSH
- Plymouth boot splash theme (best effort; set on first boot)

Scaffold — install on demand (kept out of the image for size/licensing):
- **Minecraft**: `sudo bash /opt/nookos/scripts/install-minecraft.sh`
  downloads PaperMC, then accept the EULA (`echo eula=true > /opt/nookos/minecraft/eula.txt`)
  and `sudo systemctl enable --now nookos-minecraft`. Friends join
  `nook.local:25565`. Parent approval/whitelist not built yet.
- **Local AI**: `sudo bash /opt/nookos/scripts/install-ollama.sh`
  installs Ollama + `llama3.2:1b` (~1–2 GB download). AI Helper tile
  then talks to it. Bigger model: `ollama pull qwen3:1.7b`.
- Parent PIN, bedtime, visitor approvals: working in the shell (v6).
  Custom domain wizard: later; site name is nook.luminoai.pro/s/<name>.

## Test on your Mac with UTM (no Pi needed)

UTM runs generic arm64 Linux well (Apple Silicon: virtualize; Intel Mac:
QEMU emulation, slower), but it **cannot emulate Raspberry Pi 5 hardware**
(GPIO, DSI touchscreen, Pi firmware/bootloader). The Pi `.img` above is
for a real Pi 5 via Imager and generally **won't boot directly in UTM** —
UTM needs a generic arm64 kernel/UEFI setup, not Pi boot files.

For a Mac test of the NookOS shell/services, use a generic Debian VM:

1. Download the Debian arm64 installer ISO:
   `https://cdimage.debian.org/debian-cd/current/arm64/iso-cd/` (netinst).
   On an Intel Mac use the `amd64` ISO instead — the shell works the same.
2. UTM → **Create a New Virtual Machine → Virtualize** (Apple Silicon) or
   **Emulate** (Intel) → **Linux** → select the ISO.
3. Settings: **4 GB RAM, 4 CPU cores, 32 GB disk** (64 GB if you'll test
   Minecraft + Ollama), display 1280×800 or larger, network **Shared**
   (bridged if you want `nook.local` reachable from other devices).
4. Install Debian (standard system utilities + SSH server; a desktop is
   optional — with one, you can open the dashboard in the VM browser).
5. Copy this `nookos` folder into the VM (UTM shared folder, or
   `scp -r` over SSH), then inside the VM:
   `sudo bash install-in-utm.sh`
6. Open `http://localhost:8080` in the VM browser (or install cage +
   Chromium via the script and run the kiosk command from
   `/opt/nookos/scripts/firstboot.sh`).

That tests the dashboard, website builder, storage meter, and (if you run
the install scripts) Minecraft + Ollama. It does **not** test Pi boot,
touchscreen/DSI, GPIO button/LED HAT, or Plymouth on Pi firmware.

Quickest shell-only peek on the Mac itself (no VM):
`python3 overlay/opt/nookos/server/nookos_server.py` then open
`http://localhost:8080`.

## Rebuild the image

```
cd nookos
python3 build_nookos.py            # downloads base image if needed
```

`build_nookos.py` downloads Raspberry Pi OS Lite arm64, injects
`overlay/` into the root filesystem (via `debugfs`, no loop mount or
qemu needed), writes boot-partition files (`ssh`, `userconf.txt`,
splash cmdline) with a small FAT32 writer, enables the systemd units,
and writes `nookos-pi5.img.xz` + `.sha256`. Edit anything under
`overlay/` (shell HTML, server, scripts, units) and rebuild.

Note: packages (Chromium, cage, Java, Ollama, Minecraft) are installed
on first boot / on demand, not baked into the image — that's why the
image stays small and first boot needs internet.

## NookOS ARM64 ISO for UTM (Apple Silicon) — no Debian setup

`nookos-arm64.iso` v9 (NookOS 9.0.0) installs itself in **one boot**.
v5 boot-tested successfully in UTM 2026-12-19; v6–v9 are
structure-checked and server-tested, **not yet boot-tested**.

NookOS is its own distro: a minimal headless Debian base underneath
(no desktop), branded NookOS (`/etc/os-release`, GRUB distributor,
Plymouth splash, hostname `nook`), with **its own native GTK UI** —
**no Chromium/browser in the boot path at all**, so there is no
password manager, no save-password popup, and no browser settings
pages to reach. The native shell (`opt/nookos/shell/nook_shell.py`)
draws the dashboard itself and talks to the local Nook server APIs.

What v9 does:
- **One boot, zero questions**: single GRUB entry ("Install NookOS",
  1-second timer), graphical installer with preseed embedded in its
  initrd — no language, user, disk, or mirror screens. Installs to
  the whole virtual disk, ejects the ISO, reboots.
- **First boot = Nook setup screens**: animated welcome → kid name →
  parent PIN → Wi-Fi → finish, with progress dots. Shown once.
  No login prompt, no terminal on the main screen.
- **Native panels**: home tiles + dock, Minecraft start/stop,
  Website (AI maker + site name), Files/notes, AI Photos count,
  AI Helper, My Apps (create/list), Network/Wi-Fi connect,
  Parents (PIN, bedtime, visitors, change PIN), Settings
  (about/storage, name, updates check, restart).
  Honest limit: custom AI apps are HTML by design, so *playing* one
  in the native shell is not built yet (create/list works); the web
  dashboard HTML still ships for `http://nook.local:8080` from
  another device, but nothing on the Nook screen uses a browser.
- **Recovery**: if the server is slow, the native shell shows a
  "Nook is waking up…" screen and keeps retrying; the kiosk service
  restarts itself if it ever exits.
- **Linux underneath (keyboard only, no button in the kid UI)**:
  press **Ctrl+Alt+F2** for a normal Linux text login
  (`nook` / `nook1234` — change it with `passwd`), and
  **Ctrl+Alt+F1** to go back to the Nook dashboard.
  SSH also works: `ssh nook@nook.local`.
- Auto-updates from `https://nook.luminoai.pro/version.json`
  (payload + checksum in `~/workspace/nook/website/`).

UTM steps — use a **fresh VM** (delete old VM/disk first):

1. Create a New Virtual Machine → **Virtualize** → **Linux** →
   Boot from ISO image → Browse → `nookos-arm64.iso`.
2. Settings: **4 GB RAM, 4 CPU cores, 32 GB disk** (64 GB for
   Minecraft + Ollama), network **Shared**.
3. Start it and leave it alone. It installs, reboots, and lands on
   the Nook setup screens. If it ever boots the installer again,
   remove the ISO drive in UTM (like v5).
4. Login (SSH/console): **`nook` / `nook1234`** — change it.
   Needs internet during install (Debian mirror).

Rebuild: `bash iso-build/build-iso.sh` (needs `xorriso` + `cpio`).
This ISO is for UTM/generic ARM64 only; the Pi 5 uses `nookos-pi5.img.xz`.

## NookOS 10.0.0 preinstalled image (2026-12-19)
File: `nookos-arm64.qcow2` (3.03 GiB, virtual 12.6 GiB)
SHA-256: 98747295905366d97619bfe2056851d7b8b506e41ec94e4c4312182f7094f7bf
No Debian installer at all. Boot = Nook setup screens.

UTM: Create VM -> Virtualize -> Linux -> skip ISO (no boot image),
4 GB RAM, 4 cores -> Drives -> Import nookos-arm64.qcow2
(delete the default empty drive if UTM made one) -> Shared network -> Start.
Enlarging the drive later auto-grows the root filesystem.

Includes: native GTK UI (no Chromium, drawn SVG icons, no emoji icons),
dock always visible, Files app removed, Ollama + llama3.2:1b preloaded
(localhost only), AI Photos on-device picture maker, Minecraft/Java
auto-install on first Start with progress bar, background GitHub
auto-updates (repo must be pushed first - see nookos-repo/PUSH.md).
Not boot-tested yet - structure-verified only.

## Two download channels (installer vs updates)

NookOS uses two separate channels in this repo. They never mix:

1. **Installer channel** — `installer.json` (repo root) + `installer-*`
   releases. The small net installer (under 1 GB, boots from USB on a
   Jetson Orin Nano) reads only `installer.json`, downloads the system
   payload parts listed there, verifies each part's sha256, and installs
   NookOS onto the NVMe SSD. Only used at install time.
2. **Update channel** — `version.json` (repo root) + `v*` releases.
   A Nook that is already running checks only `version.json` and pulls
   the small update payload. Only used after install.

Installer payload parts are one tar split into <2 GB pieces
(`pool/` + `dists/` + the generic-hwe layer from the Jetson ISO).
Update payloads are the small shell/server tarball from
`publish-update.sh`. Different manifests, different releases,
different versioning.
