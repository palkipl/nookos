#!/usr/bin/env bash
# NookOS preinstalled ARM64 disk image builder (no installer, no loop devices).
# Output: ../nookos-arm64.qcow2  (GPT: 512M ESP + ext4 root, first boot = Nook setup)
set -euo pipefail
export PATH="/tmp/tools/usr/bin:/tmp/tools/usr/sbin:$PATH"
export LD_LIBRARY_PATH="/tmp/tools/usr/lib/x86_64-linux-gnu:/tmp/tools/lib/x86_64-linux-gnu:${LD_LIBRARY_PATH:-}"
cd "$(dirname "$0")"
WORK="$PWD/work"; mkdir -p "$WORK"
OVERLAY="$PWD/../overlay"
OUT="$PWD/../nookos-arm64.qcow2"
ROOTFS="$WORK/rootfs"
FINAL="$WORK/rootfs-final"
ESP_DIR="$WORK/esp"
IMG="$WORK/nookos.raw"
ESP_IMG="$WORK/esp.img"
ROOT_IMG="$WORK/root.img"
ROOT_SIZE_GB=12

# binfmt for arm64 chroot
mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc 2>/dev/null || true
sed 's|/usr/libexec/qemu-binfmt/aarch64-binfmt-P|/tmp/tools/usr/bin/qemu-aarch64-static|' /tmp/tools/usr/lib/binfmt.d/qemu-aarch64.conf > /proc/sys/fs/binfmt_misc/register 2>/dev/null || true

if [ ! -f "$WORK/rootfs.done" ]; then
  echo "rootfs not ready - run mmdebstrap stage first" >&2; exit 1
fi
echo "rootfs size:"; du -sh "$ROOTFS"
test ! -e "$ROOTFS/usr/bin/chromium" && echo "no chromium binary: OK"

# fresh final copy
rm -rf "$FINAL" "$ESP_DIR"
rsync -a "$ROOTFS/" "$FINAL/"
cp -a "$OVERLAY/." "$FINAL/"

# Ollama (arm64) + model, local only
if [ -f "$WORK/ollama-linux-arm64.tar.zst" ]; then
  tar --zstd -xf "$WORK/ollama-linux-arm64.tar.zst" -C "$FINAL/usr"
  rm -rf "$FINAL/usr/lib/ollama/cuda_v13"
  mkdir -p "$FINAL/var/lib/ollama/models"
  cp -a "$WORK/ollama-models/." "$FINAL/var/lib/ollama/models/"
  cat > "$FINAL/etc/systemd/system/ollama.service" <<'EOF'
[Unit]
Description=Ollama local AI (NookOS)
After=network.target
[Service]
ExecStart=/usr/bin/ollama serve
User=ollama
Group=ollama
Restart=always
RestartSec=3
Environment=HOME=/var/lib/ollama
Environment=OLLAMA_HOST=127.0.0.1:11434
Environment=OLLAMA_MODELS=/var/lib/ollama/models
[Install]
WantedBy=multi-user.target
EOF
  echo "ollama + llama3.2:1b installed"
fi

# identity + fstab (UUIDs generated first, baked into mkfs)
ROOT_UUID=$(cat /proc/sys/kernel/random/uuid)
ESP_UUID=$(printf '%04X%04X' $RANDOM $RANDOM)
cat > "$FINAL/etc/fstab" <<EOF
UUID=$ROOT_UUID / ext4 defaults,noatime 0 1
UUID=${ESP_UUID:0:4}-${ESP_UUID:4:4} /boot/efi vfat umask=0077 0 1
EOF
cat > "$FINAL/etc/os-release" <<'EOF'
PRETTY_NAME="NookOS 10.0.0"
NAME="NookOS"
VERSION_ID="10.0.0"
VERSION="10.0.0"
ID=nookos
ID_LIKE=debian
HOME_URL="https://github.com/palkipl/nookos"
EOF
echo nook > "$FINAL/etc/hostname"
printf '127.0.0.1 localhost\n127.0.1.1 nook\n' > "$FINAL/etc/hosts"
mkdir -p "$FINAL/etc/NetworkManager/conf.d"
printf '[main]\nplugins=keyfile\n[device]\nwifi.scan-rand-mac-address=no\n' > "$FINAL/etc/NetworkManager/conf.d/nookos.conf"
printf '\nNookOS 10.0.0 - your own little corner of the internet\n\n' > "$FINAL/etc/issue"
mkdir -p "$FINAL/boot/efi"
# grow-root service (if UTM disk enlarged)
cat > "$FINAL/etc/systemd/system/nookos-grow-root.service" <<'EOF'
[Unit]
Description=Grow NookOS root filesystem to fill disk
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/bin/bash -c 'ROOTDEV=$(findmnt -no SOURCE /); DISK=/dev/$(lsblk -no PKNAME $ROOTDEV); PART=$(echo $ROOTDEV | grep -o "[0-9]*$"); growpart $DISK $PART || true; resize2fs $ROOTDEV || true'
[Install]
WantedBy=multi-user.target
EOF

# chroot configure
mkdir -p "$FINAL/dev/pts" "$FINAL/proc" "$FINAL/sys"
mount -t proc proc "$FINAL/proc"; mount -t devpts devpts "$FINAL/dev/pts"
cp /etc/resolv.conf "$FINAL/etc/resolv.conf"
mkdir -p "$FINAL/tmp/debs"; cp "$WORK"/debs/*.deb "$FINAL/tmp/debs/" 2>/dev/null || true
cleanup(){ umount "$FINAL/dev/pts" "$FINAL/proc" 2>/dev/null || true; }
trap cleanup EXIT
chroot "$FINAL" /bin/bash <<'CHROOT'
set -e
export DEBIAN_FRONTEND=noninteractive
dpkg -i /tmp/debs/*.deb || apt-get install -y -qq --no-install-recommends librsvg2-common zstd
echo "en_US.UTF-8 UTF-8" > /etc/locale.gen; locale-gen en_US.UTF-8
ln -sf /usr/share/zoneinfo/America/Los_Angeles /etc/localtime
id nook >/dev/null 2>&1 || useradd -m -s /bin/bash nook
echo "nook:nook1234" | chpasswd
usermod -aG sudo,video,render,input,netdev nook
getent group seat >/dev/null && usermod -aG seat nook || true
id ollama >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d /var/lib/ollama ollama
chown -R ollama:ollama /var/lib/ollama 2>/dev/null || true
chown -R nook:nook /opt/nookos/data 2>/dev/null || true
chmod 440 /etc/sudoers.d/nookos-network 2>/dev/null || true
systemctl enable nookos-server.service nookos-kiosk.service nookos-grow-root.service nookos-auto-update.timer NetworkManager.service avahi-daemon.service ssh.service seatd.service ollama.service getty@tty2.service 2>/dev/null || true
systemctl disable nookos-firstboot.service 2>/dev/null || true
systemctl set-default multi-user.target
plymouth-set-default-theme nookos || true
sed -i 's/^COMPRESS=.*/COMPRESS=zstd/' /etc/initramfs-tools/initramfs.conf || true
update-initramfs -u
apt-get clean
rm -f /etc/ssh/ssh_host_* /etc/machine-id /var/lib/dbus/machine-id
rm -rf /var/log/* /var/cache/apt/archives/*.deb
touch /etc/machine-id
CHROOT
cleanup; trap - EXIT
# first boot = setup: no config
rm -f "$FINAL/opt/nookos/data/config.json"
rm -f "$FINAL/etc/resolv.conf"; ln -sf /run/NetworkManager/resolv.conf "$FINAL/etc/resolv.conf" || true

# GRUB EFI (built in chroot, embedded config finds root by UUID)
KVER=$(basename "$FINAL"/boot/vmlinuz-* | sed 's/vmlinuz-//')
echo "kernel $KVER root $ROOT_UUID"
mkdir -p "$ESP_DIR/EFI/BOOT" "$FINAL/boot/grub"
cat > "$FINAL/boot/grub/grub.cfg" <<EOF
set timeout=0
set default=0
insmod part_gpt
insmod ext2
search --no-floppy --fs-uuid --set=root $ROOT_UUID
menuentry "NookOS" {
  linux /boot/vmlinuz-$KVER root=UUID=$ROOT_UUID ro quiet splash loglevel=3 systemd.show_status=false console=tty1
  initrd /boot/initrd.img-$KVER
}
EOF
cat > "$WORK/grub-embedded.cfg" <<EOF
insmod part_gpt
insmod ext2
search --no-floppy --fs-uuid --set=root $ROOT_UUID
set prefix=(\$root)/boot/grub
configfile \$prefix/grub.cfg
EOF
mount -t proc proc "$FINAL/proc"
cp "$WORK/grub-embedded.cfg" "$FINAL/tmp/grub-embedded.cfg"
chroot "$FINAL" grub-mkimage -O arm64-efi -p /boot/grub -o /tmp/BOOTAA64.EFI -c /tmp/grub-embedded.cfg part_gpt ext2 fat search search_fs_uuid configfile normal linux echo test ls cat
umount "$FINAL/proc"
cp "$FINAL/tmp/BOOTAA64.EFI" "$ESP_DIR/EFI/BOOT/BOOTAA64.EFI"
ls -lh "$ESP_DIR/EFI/BOOT/BOOTAA64.EFI"

# ESP image via mtools
rm -f "$ESP_IMG"; truncate -s 512M "$ESP_IMG"
mkfs.vfat -F 32 -n NOOKOS --invariant -i "$ESP_UUID" "$ESP_IMG" >/dev/null
export MTOOLS_SKIP_CHECK=1
mmd -i "$ESP_IMG" ::EFI ::EFI/BOOT
mcopy -i "$ESP_IMG" "$ESP_DIR/EFI/BOOT/BOOTAA64.EFI" ::EFI/BOOT/BOOTAA64.EFI
mdir -i "$ESP_IMG" -s ::

# root ext4 image populated from directory (no mount needed)
rm -f "$ROOT_IMG"; truncate -s ${ROOT_SIZE_GB}G "$ROOT_IMG"
mkfs.ext4 -q -L nookos-root -U "$ROOT_UUID" -d "$FINAL" "$ROOT_IMG"
echo "root image done"; du -h "$ROOT_IMG"

# assemble GPT raw
rm -f "$IMG"; truncate -s $((512 + ROOT_SIZE_GB*1024 + 64))M "$IMG"
parted -s "$IMG" mklabel gpt
parted -s "$IMG" mkpart ESP fat32 1MiB 513MiB
parted -s "$IMG" set 1 esp on
parted -s "$IMG" mkpart root ext4 513MiB 100%
dd if="$ESP_IMG" of="$IMG" bs=1M seek=1 conv=notrunc status=none
dd if="$ROOT_IMG" of="$IMG" bs=1M seek=513 conv=notrunc status=none
parted -s "$IMG" print

# verify inside final rootfs
for s in nookos-server nookos-kiosk nookos-auto-update.timer ollama NetworkManager ssh seatd; do
  ls "$FINAL/etc/systemd/system/"*.wants/$s* >/dev/null 2>&1 && echo "enabled: $s" || echo "MISSING enable: $s"
done
test ! -e "$FINAL/etc/systemd/system/multi-user.target.wants/nookos-firstboot.service" && echo "firstboot not enabled: OK"
test -f "$FINAL/opt/nookos/shell/icons/home.svg" && echo "icons: OK"
test -x "$FINAL/usr/bin/ollama" && echo "ollama binary: OK"
test -f "$FINAL/var/lib/ollama/models/manifests/registry.ollama.ai/library/llama3.2/1b" && echo "model manifest: OK"
test ! -e "$FINAL/opt/nookos/data/config.json" && echo "first boot setup (no config): OK"
grep -rqi chromium "$FINAL/etc/systemd/system/nookos-kiosk.service" && echo "CHROMIUM FOUND" || echo "kiosk no chromium: OK"

qemu-img convert -c -O qcow2 "$IMG" "$OUT"
qemu-img check "$OUT"
qemu-img info "$OUT"
sha256sum "$OUT" | tee "$OUT.sha256"
ls -lh "$OUT"
echo "BUILD DONE"
