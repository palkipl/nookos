#!/bin/bash
# NookOS Jetson installer hook.
# Runs inside the NVIDIA Jetson ISO installer (autoinstall late-commands),
# with the installed system mounted at /target and this payload at /cdrom/nookos.
# It turns the stock L4T install into standalone NookOS: no desktop, no
# Ubuntu first-run setup, boots straight into the Nook kiosk.
# Everything here is offline; packages that need the internet are fetched
# on first boot by nookos-jetson-firstboot.service behind the splash screen.
set -u
T=/target
P=/cdrom/nookos
log(){ echo "[nookos-install] $*"; echo "$(date +%H:%M:%S) $*" >> /run/nook-hook.log 2>/dev/null || true; }
[ -d "$T/etc" ] || { log "no /target, skipping"; exit 0; }
[ -d "$P/opt/nookos" ] || { log "no payload at $P, skipping"; exit 0; }

log "copying NookOS payload"
mkdir -p "$T/opt" "$T/srv/nook-site" "$T/var/lib/ollama/models" \
         "$T/opt/nookos/data/apps" "$T/opt/nookos/data/files" \
         "$T/opt/nookos/data/photos" "$T/opt/nookos/minecraft"
timeout 600 cp -a "$P/opt/nookos" "$T/opt/" || log "payload copy timed out/failed"
cp -a "$P/etc/systemd/system/." "$T/etc/systemd/system/" 2>/dev/null || true
mkdir -p "$T/etc/NetworkManager/dispatcher.d" "$T/usr/share/plymouth/themes"
cp -a "$P/etc/NetworkManager/dispatcher.d/." "$T/etc/NetworkManager/dispatcher.d/" 2>/dev/null || true
cp -a "$P/usr/share/plymouth/themes/nookos" "$T/usr/share/plymouth/themes/" 2>/dev/null || true
cp -a "$P/srv/nook-site/." "$T/srv/nook-site/" 2>/dev/null || true
chmod 755 "$T/etc/NetworkManager/dispatcher.d/50-nookos-update" 2>/dev/null || true
chmod +x "$T"/opt/nookos/scripts/* 2>/dev/null || true

log "creating users"
timeout 180 chroot "$T" /bin/bash -c '
  id nook >/dev/null 2>&1 || useradd -m -u 1000 -s /bin/bash nook
  id ollama >/dev/null 2>&1 || useradd -r -d /var/lib/ollama -s /usr/sbin/nologin ollama
  usermod -aG video,render,input,audio,seat,plugdev,netdev nook 2>/dev/null || \
  usermod -aG video,render,input,audio,plugdev,netdev nook 2>/dev/null || true
  echo "nook:nookos" | chpasswd
  passwd -l root >/dev/null 2>&1 || true
' || true
timeout 300 chown -R 1000:1000 "$T/opt/nookos" "$T/srv/nook-site" 2>/dev/null || true
timeout 120 chown -R 990:990 "$T/var/lib/ollama" 2>/dev/null || true

log "hostname + quiet boot"
echo nook > "$T/etc/hostname"
grep -q "127.0.1.1.*nook" "$T/etc/hosts" 2>/dev/null || echo "127.0.1.1 nook" >> "$T/etc/hosts"
# L4T boot config: quiet splash, no console text for kids
for f in "$T/boot/extlinux/extlinux.conf"; do
  [ -f "$f" ] || continue
  cp -a "$f" "$f.nookos-backup" 2>/dev/null || true
  sed -i 's/console=ttyTCU0[^ ]*//g; s/console=tty0//g' "$f" || true
  sed -i 's/^TIMEOUT .*/TIMEOUT 10/; s/^MENU TITLE .*/MENU TITLE NookOS/' "$f" || true
  if ! grep -q "splash" "$f"; then
    sed -i 's/\(APPEND.*\)/\1 quiet splash loglevel=0 vt.global_cursor_default=0 plymouth.ignore-serial-consoles/' "$f" || true
  fi
done
# os-release branding (kid/parent visible places only say NookOS)
cat > "$T/etc/os-release" <<'EOF'
PRETTY_NAME="NookOS 12.1.0"
NAME="NookOS"
VERSION_ID="12.1.0"
VERSION="12.1.0"
ID=nookos
ID_LIKE=ubuntu
HOME_URL="https://github.com/palkipl/nookos"
EOF

log "disabling desktop / first-run setup, enabling Nook services"
timeout 180 chroot "$T" /bin/bash -c '
  systemctl set-default multi-user.target 2>/dev/null || true
  rm -f /etc/nv/nvautoconfig
  for u in gdm.service gdm3.service lightdm.service sddm.service \
           oem-config.service oem-config.target ubiquity.service \
           nv-oobe.service nv-oobe.target \
           first-boot-complete.target gnome-initial-setup.service \
           getty@tty1.service; do
    systemctl disable "$u" 2>/dev/null || true
    systemctl mask "$u" 2>/dev/null || true
  done
  systemctl enable NetworkManager.service wpa_supplicant.service \
    nookos-server.service nookos-kiosk.service nookos-ai-setup.service \
    nookos-jetson-firstboot.service nookos-auto-update.timer 2>/dev/null || true
  # ollama binary arrives on first boot; enable now so it starts after install
  systemctl enable ollama.service 2>/dev/null || true
' || true


log "target network: NetworkManager owns cable DHCP"
# Installer live env needs renderer: networkd (netplan shim), but the
# installed system runs NetworkManager (Wi-Fi setup needs it) and
# systemd-networkd is not enabled there. Leaving renderer: networkd in
# the target meant no DHCP on first boot -> firstboot could not fetch
# cage -> black screen forever (2027-01-01, log 5EUD6P install).
mkdir -p "$T/etc/netplan"
cat > "$T/etc/netplan/00-installer-config.yaml" <<'EOF'
network:
  version: 2
  renderer: NetworkManager
  ethernets:
    eth0:
      match:
        name: "en*"
      dhcp4: true
      dhcp6: false
      optional: true
EOF
chmod 600 "$T/etc/netplan/00-installer-config.yaml"
# Firstboot must not mark itself done (and reboot into a black kiosk)
# if the kiosk stack never arrived; leave it enabled to retry next boot.
FB="$T/opt/nookos/scripts/nookos-jetson-firstboot.sh"
if [ -f "$FB" ] && ! grep -q "cage missing" "$FB"; then
  python3 - "$FB" <<'PYEOF' || true
import sys
p = sys.argv[1]
s = open(p).read()
guard = 'command -v cage >/dev/null || { echo "cage missing, will retry next boot"; exit 0; }\n'
s = s.replace("touch /var/lib/nookos-jetson-firstboot-done",
              guard + "touch /var/lib/nookos-jetson-firstboot-done", 1)
open(p, "w").write(s)
PYEOF
fi

log "removing installer-only apt allowances"
# AllowInsecure was only so the offline pool (signed with a key the
# target does not trust yet) could be used during install.
for f in "$T"/etc/apt/apt.conf.d/94curtin-config; do
  [ -f "$f" ] && sed -i '/AllowInsecureRepositories/d; /AllowDowngradeToInsecureRepositories/d; /AllowUnauthenticated/d' "$f" || true
done

log "done"
exit 0
