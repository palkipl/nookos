#!/bin/bash
# NookOS wrapper around NVIDIA's preseed.sh (autoinstall early-command).
# 2026-12-29 uspyss0m on real Jetson: download OK, then this wrapper
# failed ("An error occurred") with nothing on screen. Raw preseed.sh
# (es6sggnc, no wrapper) had reached Step 13/100% on the same Jetson,
# so the wrapper must never be stricter than preseed itself:
#  - verify() is advisory: if /autoinstall.yaml exists and parses,
#    install proceeds even if placeholders remain (unused/commented
#    blocks keep placeholders on purpose).
#  - Every attempt and the log tail are shown on tty1 + stdout, so a
#    failure is visible in a photo instead of silent.
#  - Memory headroom first (payload is ~3.1GB in RAM tmpfs): drop
#    caches, zram swap, kill plymouth.
LOG=/run/nook-preseed.log
say() { echo "   $*" >>"$LOG"; }
echo preparing > /run/nook-stage 2>/dev/null || true
# Stale crash reports from earlier in this boot must not be read as
# a new failure by the cover screen (02kg4lni "stopped while
# preparing" may have been exactly that false alarm).
rm -f /var/crash/*.crash 2>/dev/null || true
# timedatectl stub, belt and braces: the layer ships it at both
# /usr/bin and /usr/local/bin, but the subiquity snap may still see
# the real one (needs systemd-timedated/dbus, exits 1 live, and
# subiquity crashed on `timedatectl list-timezones` 2026-12-29).
# Install to /usr/local/bin and bind-mount over /usr/bin so every
# PATH / absolute-path lookup lands on the stub. Advisory only:
# never fail the install over this.
for src in /usr/local/bin/timedatectl /usr/bin/timedatectl; do
    if [ -f "$src" ]; then
        cp -f "$src" /run/nook-timedatectl-stub 2>/dev/null && break
    fi
done
if [ -f /run/nook-timedatectl-stub ]; then
    chmod +x /run/nook-timedatectl-stub 2>/dev/null || true
    mkdir -p /usr/local/bin 2>/dev/null || true
    cp -f /run/nook-timedatectl-stub /usr/local/bin/timedatectl 2>/dev/null || true
    chmod +x /usr/local/bin/timedatectl 2>/dev/null || true
    mount --bind /usr/local/bin/timedatectl /usr/bin/timedatectl >>"$LOG" 2>&1 || \
        cp -f /run/nook-timedatectl-stub /usr/bin/timedatectl 2>/dev/null || true
fi
hash -r 2>/dev/null || true
for probe in /usr/local/bin/timedatectl /usr/bin/timedatectl timedatectl; do
    if "$probe" list-timezones >/dev/null 2>&1; then
        echo "timedatectl probe ok: $probe" >>"$LOG"
    else
        echo "timedatectl probe FAILED: $probe" >>"$LOG"
    fi
done
sync
echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
plymouth quit 2>/dev/null || true
if [ ! -e /dev/zram0 ]; then
    modprobe zram num_devices=1 2>/dev/null || true
fi
if [ -e /dev/zram0 ] && ! grep -q zram /proc/swaps 2>/dev/null; then
    echo zstd > /sys/block/zram0/comp_algorithm 2>/dev/null || true
    echo 3G > /sys/block/zram0/disksize 2>/dev/null || true
    mkswap /dev/zram0 >>"$LOG" 2>&1 && swapon -p 100 /dev/zram0 >>"$LOG" 2>&1 || true
fi
free -m >>"$LOG" 2>&1 || true
say "Preparing the installer..."
# 2026-12-30 real Jetson (Show problems photos): subiquity died at
# load_autoinstall_config with AutoinstallValidationError "Malformed
# autoinstall in 'updates' section", instance 'none'. This subiquity
# only accepts updates: security|all -- "none" is not in the enum.
# The template on the stick says `updates: none` (added to stop
# update downloads during install), so every install since then sat
# in ERROR state behind the cover screen. Rewrite to "security"
# (the default) in the template before preseed runs AND in the
# generated /autoinstall.yaml after: apt disable_suites already
# disables the security suite and fallback is offline-install, so
# no update download happens either way. Advisory: never fail here.
fix_updates() {
    for f in "$@"; do
        [ -f "$f" ] || continue
        if grep -q '^updates:[[:space:]]*none[[:space:]]*$' "$f" 2>/dev/null; then
            sed -i 's/^updates:[[:space:]]*none[[:space:]]*$/updates: security/' "$f" 2>/dev/null \
                && echo "fixed updates:none -> security in $f" >>"$LOG" \
                || echo "WARNING could not fix updates in $f" >>"$LOG"
        fi
    done
}
fix_updates /ai/jetsoniso_orin-ai.yaml /ai/jetsoniso_thor-ai.yaml \
            /ai/other-ai.yaml /ai/kvm-ai.yaml /autoinstall.yaml
verify() {
    [ -s /autoinstall.yaml ] || return 1
    python3 -c 'import yaml,sys; yaml.safe_load(open("/autoinstall.yaml"))' >>"$LOG" 2>&1 || return 1
    echo "leftover placeholders (advisory):" >>"$LOG"
    grep -v '^[[:space:]]*#' /autoinstall.yaml | grep -o 'CHANGE_[A-Z0-9_]*' | sort -u >>"$LOG" 2>/dev/null || true
    return 0
}
for attempt in 1 2 3; do
    echo "=== preseed attempt $attempt $(date) ===" >>"$LOG"
    bash /ai/preseed.sh jetsoniso >>"$LOG" 2>&1
    rc=$?
    echo "preseed rc=$rc" >>"$LOG"
    fix_updates /autoinstall.yaml
    if verify; then
        echo "preseed verified on attempt $attempt (rc=$rc)" >>"$LOG"
        # Preparation succeeded: clear any crash reports it left
        # behind and move the stage on, so the cover screen neither
        # false-alarms nor keeps saying "preparing".
        rm -f /var/crash/*.crash 2>/dev/null || true
        echo installing > /run/nook-stage 2>/dev/null || true
        say "Installer ready. Installing NookOS..."
        exit 0
    fi
    say "Still preparing the installer (try $attempt of 3)..."
    sync
    echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
    sleep 2
done
echo "preseed failed verification after 3 attempts" >>"$LOG"
say "Installer preparation failed."
exit 1
