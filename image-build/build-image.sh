#!/bin/bash
# NookOS preinstalled disk image (UTM ARM64): NO installer at all.
# Boot the image -> Nook setup screens. Headless Debian base underneath,
# native GTK Nook UI, no Chromium.
set -euo pipefail
cd "$(dirname "$0")"
NOOKOS_DIR="$(cd .. && pwd)"
WORK="$PWD/work"
ROOTFS="$WORK/rootfs"
RAW="$WORK/nookos-arm64.raw"
OUT="$NOOKOS_DIR/nookos-arm64.qcow2"
VERSION="10.0.0"
mkdir -p "$WORK"

# --- qemu binfmt for arm64 chroot (per mount-namespace, do it here) ---
if [ ! -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
  mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc 2>/dev/null || true
  cat /usr/lib/binfmt.d/qemu-aarch64.conf > /proc/sys/fs/binfmt_misc/register 2>/dev/null || true
fi
ls /proc/sys/fs/binfmt_misc/

# --- 1. arm64 rootfs via mmdebstrap ---
if [ ! -f "$WORK/rootfs.done" ]; then
  rm -rf "$ROOTFS"
  mmdebstrap --architectures=arm64 --components=main,non-free-firmware \
    --variant=minbase --mode=root \
    --include=systemd,systemd-sysv,dbus,udev,kmod,initramfs-tools,linux-image-arm64,grub-efi-arm64-bin,grub-common,e2fsprogs,dosfstools,fdisk,cloud-guest-utils,locales,tzdata,console-setup,keyboard-configuration,openssh-server,sudo,cage,seatd,python3,python3-gi,gir1.2-gtk-4.0,plymouth,plymouth-themes,network-manager,avahi-daemon,curl,ca-certificates,fonts-dejavu-core,librsvg2-common,iw,wpasupplicant,iproute2,iputils-ping,vim-tiny,less,firmware-linux-free \
    trixie "$ROOTFS" http://deb.debian.org/debian
  touch "$WORK/rootfs.done"
fi
echo "rootfs size:"; du -sh "$ROOTFS"
test ! -e "$ROOTFS/usr/bin/chromium" && echo "no chromium binary: OK"

# --- 2. disk image: GPT, ESP 512M + ext4 root (16G sparse) ---
rm -f "$RAW"
truncate -s 16G "$RAW"
parted -s "$RAW" mklabel gpt \
  mkpart ESP fat32 1MiB 513MiB set 1 esp on \
  mkpart root ext4 513MiB 100%
LOOP="$(losetup -f --show -P "$RAW")"
echo "loop=$LOOP"
cleanup() {
  umount "$WORK/mnt/boot/efi" 2>/dev/null || true
  umount "$WORK/mnt/dev/pts" 2>/dev/null || true
  umount "$WORK/mnt/dev" 2>/dev/null || true
  umount "$WORK/mnt/proc" 2>/dev/null || true
  umount "$WORK/mnt/sys" 2>/dev/null || true
  umount "$WORK/mnt/run" 2>/dev/null || true
  umount "$WORK/mnt" 2>/dev/null || true
  losetup -d "$LOOP" 2>/dev/null || true
}
trap cleanup EXIT
mkfs.vfat -F 32 -n NOOKOS_EFI "${LOOP}p1" >/dev/null
mkfs.ext4 -q -L nookos-root "${LOOP}p2"
ROOT_UUID="$(blkid -s UUID -o value "${LOOP}p2")"
ESP_UUID="$(blkid -s UUID -o value "${LOOP}p1")"
echo "root UUID=$ROOT_UUID esp UUID=$ESP_UUID"
mkdir -p "$WORK/mnt"
mount "${LOOP}p2" "$WORK/mnt"
mkdir -p "$WORK/mnt/boot/efi"
mount "${LOOP}p1" "$WORK/mnt/boot/efi"
rsync -aHAX --exclude=/proc/* --exclude=/sys/* --exclude=/dev/* --exclude=/run/* \
  "$ROOTFS"/ "$WORK/mnt"/
M="$WORK/mnt"

# --- 3. Nook overlay + identity (same as v9 late.sh, minus installer) ---
cp -r "$NOOKOS_DIR/overlay/opt/nookos" "$M/opt/"
mkdir -p "$M/srv"; cp -r "$NOOKOS_DIR/overlay/srv/nook-site" "$M/srv/"
cp "$NOOKOS_DIR"/overlay/etc/systemd/system/nookos-*.service "$M/etc/systemd/system/"
mkdir -p "$M/usr/share/plymouth/themes" "$M/etc/sudoers.d"
cp -r "$NOOKOS_DIR/overlay/usr/share/plymouth/themes/nookos" "$M/usr/share/plymouth/themes/"
cp "$NOOKOS_DIR/overlay/etc/sudoers.d/nookos-network" "$M/etc/sudoers.d/"
chmod 440 "$M/etc/sudoers.d/nookos-network"
echo "$VERSION" > "$M/opt/nookos/VERSION"
cat > "$M/etc/os-release" <<EOF
PRETTY_NAME="NookOS $VERSION"
NAME="NookOS"
VERSION_ID="$VERSION"
VERSION="$VERSION"
ID=nookos
ID_LIKE=debian
HOME_URL="https://nook.luminoai.pro/"
SUPPORT_URL="https://nook.luminoai.pro/"
EOF
printf 'DISTRIB_ID=NookOS\nDISTRIB_RELEASE=%s\nDISTRIB_DESCRIPTION="NookOS %s"\n' "$VERSION" "$VERSION" > "$M/etc/lsb-release"
echo nook > "$M/etc/hostname"
grep -q "127.0.1.1.*nook" "$M/etc/hosts" || echo "127.0.1.1 nook" >> "$M/etc/hosts"
printf 'auto lo\niface lo inet loopback\n' > "$M/etc/network/interfaces"
mkdir -p "$M/etc/NetworkManager/conf.d"
printf '[main]\nplugins=keyfile\n[ifupdown]\nmanaged=true\n' > "$M/etc/NetworkManager/conf.d/10-nookos.conf"
printf 'NookOS Linux. Log in as nook. Ctrl+Alt+F1 goes back to Nook.\n\n' > "$M/etc/issue"
cat > "$M/etc/fstab" <<EOF
UUID=$ROOT_UUID / ext4 defaults,noatime 0 1
UUID=$ESP_UUID /boot/efi vfat umask=0077 0 1
EOF
# --- Ollama local AI (preinstalled, model preloaded, no cloud) ---
if [ -f "$WORK/ollama-linux-arm64.tar.zst" ]; then
  tar --zstd -xf "$WORK/ollama-linux-arm64.tar.zst" -C "$M/usr"
  # prune other-GPU runner libs; keep CPU + Jetson (production target)
  rm -rf "$M/usr/lib/ollama/cuda_v12" "$M/usr/lib/ollama/cuda_v13" 2>/dev/null || true
  mkdir -p "$M/var/lib/ollama/models"
  cp -r "$WORK/ollama-models/." "$M/var/lib/ollama/models/"
  cat > "$M/etc/systemd/system/ollama.service" <<'EOF2'
[Unit]
Description=Ollama local AI (NookOS)
After=network.target
[Service]
User=ollama
Group=ollama
ExecStart=/usr/bin/ollama serve
Environment=HOME=/var/lib/ollama
Environment=OLLAMA_HOST=127.0.0.1:11434
Environment=OLLAMA_MODELS=/var/lib/ollama/models
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF2
  echo "ollama installed:"; du -sh "$M/usr/lib/ollama" "$M/var/lib/ollama" 2>/dev/null || true
else
  echo "WARNING: ollama tarball missing, AI will use template fallback"
fi
# grow root partition/filesystem if the UTM disk is enlarged later
cat > "$M/opt/nookos/scripts/grow-root.sh" <<'EOF'
#!/bin/bash
ROOT_DEV="$(findmnt -n -o SOURCE /)"
DISK="/dev/$(lsblk -n -o PKNAME "$ROOT_DEV")"
PART="$(lsblk -n -o PARTN "$ROOT_DEV")"
growpart "$DISK" "$PART" || true
resize2fs "$ROOT_DEV" || true
EOF
chmod +x "$M/opt/nookos/scripts/"*.sh
cat > "$M/etc/systemd/system/nookos-grow-root.service" <<'EOF'
[Unit]
Description=Grow NookOS root filesystem to fill the disk
After=systemd-remount-fs.service
Before=nookos-server.service nookos-kiosk.service
[Service]
Type=oneshot
ExecStart=/opt/nookos/scripts/grow-root.sh
SuccessExitStatus=0 1
[Install]
WantedBy=multi-user.target
EOF

# --- 4. configure inside arm64 chroot ---
mount --bind /dev "$M/dev"; mount --bind /dev/pts "$M/dev/pts"
mount -t proc proc "$M/proc"; mount -t sysfs sys "$M/sys"
mount -t tmpfs tmpfs "$M/run"
cp /etc/resolv.conf "$M/etc/resolv.conf" || true
cat > "$M/tmp/configure.sh" <<'EOF'
#!/bin/bash
set -x
export DEBIAN_FRONTEND=noninteractive
echo "en_US.UTF-8 UTF-8" > /etc/locale.gen
locale-gen en_US.UTF-8 || true
echo "LANG=en_US.UTF-8" > /etc/locale.conf
ln -sf /usr/share/zoneinfo/America/Los_Angeles /etc/localtime
echo "America/Los_Angeles" > /etc/timezone
id nook || useradd -m -s /bin/bash nook
echo "nook:nook1234" | chpasswd
usermod -aG sudo,video,render,input,seat,netdev nook || true
id ollama || useradd -r -d /var/lib/ollama -s /usr/sbin/nologin ollama
mkdir -p /var/lib/ollama/models
chown -R ollama:ollama /var/lib/ollama
apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends librsvg2-common || true
chown -R nook:nook /opt/nookos /srv/nook-site /home/nook
rm -rf /opt/nookos/data
# native shell + server on boot; firstboot installer service NOT enabled
systemctl enable nookos-server.service nookos-kiosk.service nookos-grow-root.service nookos-auto-update.timer ollama.service NetworkManager avahi-daemon ssh seatd getty@tty2.service || systemctl enable nookos-server.service nookos-kiosk.service nookos-grow-root.service NetworkManager avahi-daemon ssh seatd getty@tty2.service
systemctl disable nookos-firstboot.service 2>/dev/null || true
systemctl set-default multi-user.target
plymouth-set-default-theme nookos || true
update-initramfs -u -k all
apt-get clean || true
rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb
rm -f /etc/ssh/ssh_host_*_key /etc/ssh/ssh_host_*_key.pub
: > /etc/machine-id
rm -f /var/lib/dbus/machine-id /var/lib/systemd/random-seed
find /var/log -type f -delete 2>/dev/null || true
EOF
chroot "$M" /bin/bash /tmp/configure.sh
rm -f "$M/tmp/configure.sh" "$M/etc/resolv.conf"
ln -sf ../run/systemd/resolve/stub-resolv.conf "$M/etc/resolv.conf" 2>/dev/null || true

# --- 5. GRUB EFI (removable path, no NVRAM needed in UTM) ---
mkdir -p "$M/boot/grub" "$M/boot/efi/EFI/BOOT"
cat > "$M/boot/grub/grub.cfg" <<EOF
set timeout=1
set default=0
insmod part_gpt
insmod ext2
search --fs-uuid $ROOT_UUID --set=root
menuentry "NookOS" {
  linux /vmlinuz root=UUID=$ROOT_UUID ro quiet splash console=tty0
  initrd /initrd.img
}
EOF
cat > "$WORK/embed.cfg" <<EOF
search --fs-uuid $ROOT_UUID --set=root
configfile /boot/grub/grub.cfg
EOF
cp "$WORK/embed.cfg" "$M/tmp/embed.cfg"
chroot "$M" grub-mkimage -O arm64-efi -o /boot/efi/EFI/BOOT/BOOTAA64.EFI \
  -c /tmp/embed.cfg -p /boot/grub \
  part_gpt part_msdos fat ext2 normal search search_fs_uuid linux echo configfile ls cat test sleep
rm -f "$M/tmp/embed.cfg"
ls -lh "$M/boot/efi/EFI/BOOT/BOOTAA64.EFI" "$M/vmlinuz" "$M/initrd.img"
file "$M/boot/efi/EFI/BOOT/BOOTAA64.EFI" || true
echo "--- enabled units ---"
ls "$M/etc/systemd/system/multi-user.target.wants/"
test ! -e "$M/etc/systemd/system/multi-user.target.wants/nookos-firstboot.service" && echo "firstboot NOT enabled: OK"
grep -ri chromium "$M/var/lib/dpkg/status" && echo "CHROMIUM FOUND" || echo "no chromium package: OK"
test ! -e "$M/opt/nookos/data/config.json" && echo "no setup config (first boot = setup): OK"

sync
cleanup; trap - EXIT

# --- 6. compress to qcow2 for UTM import ---
qemu-img convert -c -O qcow2 "$RAW" "$OUT"
qemu-img check "$OUT"
qemu-img info "$OUT"
sfdisk -l "$RAW"
sha256sum "$OUT" | tee "$OUT.sha256"
ls -lh "$OUT"
echo "DONE $OUT"
