#!/bin/bash
# NookOS first boot: runs once (needs internet). Safe to re-run.
set -x
exec >>/var/log/nookos-firstboot.log 2>&1
echo "=== NookOS first boot $(date) ==="
hostnamectl set-hostname nook || echo nook > /etc/hostname
grep -q "127.0.1.1.*nook" /etc/hosts || echo "127.0.1.1 nook" >> /etc/hosts
mkdir -p /srv/nook-site /opt/nookos/minecraft
chown -R nook:nook /srv/nook-site /opt/nookos 2>/dev/null || true
chmod -R a+rX /opt/nookos /srv/nook-site 2>/dev/null || true
# Wait for network (Wi-Fi may be set up via Imager / raspi-config / nmcli)
for i in $(seq 1 30); do ping -c1 -W2 deb.debian.org >/dev/null 2>&1 && break; sleep 5; done
export DEBIAN_FRONTEND=noninteractive
apt-get update || true
# Kiosk stack + mDNS (nook.local) + splash. Chromium pkg name differs by release.
apt-get install -y --no-install-recommends cage avahi-daemon plymouth plymouth-themes curl ca-certificates default-jre-headless || true
apt-get install -y --no-install-recommends chromium || apt-get install -y --no-install-recommends chromium-browser || true
systemctl enable avahi-daemon nookos-server.service 2>/dev/null || true
systemctl start avahi-daemon nookos-server.service 2>/dev/null || true
# Plymouth splash (best effort)
plymouth-set-default-theme -R nookos 2>/dev/null || true
# Kiosk autologin on tty1: cage + chromium fullscreen dashboard
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin nook --noclear %I $TERM
EOF
cat > /home/nook/.bash_profile <<'EOF'
if [ "$(tty)" = "/dev/tty1" ] && [ -z "$NOOK_KIOSK_STARTED" ]; then
  export NOOK_KIOSK_STARTED=1
  BROWSER=$(command -v chromium || command -v chromium-browser)
  if [ -n "$BROWSER" ] && command -v cage >/dev/null; then
    exec cage -- "$BROWSER" --kiosk --noerrdialogs --disable-infobars http://localhost:8080
  fi
fi
EOF
chown nook:nook /home/nook/.bash_profile 2>/dev/null || true
touch /var/lib/nookos-firstboot-done
systemctl disable nookos-firstboot.service || true
echo "=== NookOS first boot done. Rebooting into kiosk. ==="
reboot
