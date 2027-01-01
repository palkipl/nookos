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

# 2026-12-31 real Jetson a8c60r8m: reached Step 12/13, errors,
# stuck 5-6h. Audit: NO late-command in the NVIDIA template has a
# timeout. Step 12 is efibootmgr (UEFI variables -- can hang forever
# on Jetson) + curtin rm; earlier apt/nv-update-initrd/depmod/
# bootloader steps are the same shape. Wrap every risky command in
# a hard timeout and make it fail-soft (|| true) so one hung tool
# can never freeze the install for hours again; the error stays in
# the log for Show problems. Text transform on the generated yaml
# only; advisory, never fail preparation over it.
#
# 2027-01-01 Show problems photos (stub4 run): the real root cause
# of the "step 12" hang was NOT a hung efibootmgr and NOT the
# timeout patch. Subiquity rejected the whole config at load:
# AutoinstallValidationError "Malformed autoinstall in
# 'late-commands' section", then sat in ERROR behind the cover
# screen. Reproduced locally on the a8c60r8m template: late-command
# item 18 (the KVER line) parses as a YAML *mapping*, not a string,
# because it is a plain (unquoted) scalar containing
#   echo "kernel version: ${KVER:-unknown}"
# and YAML reads "kernel version: ..." as key: value. The colon was
# added when that line was hardened (post-es6sggnc), so every build
# since has been malformed from the start; the cover screen's step
# reading was just leftover log text. Fix here (template on the
# stick cannot change without reflashing): drop that colon, then
# validate the patched file the way subiquity does (command items
# must be strings or lists of strings, updates/shutdown enums) and
# repair any remaining mapping item by re-joining key/value and
# re-dumping, so a malformed section can never reach subiquity.
fix_late_timeouts() {
    python3 - "$LOG" <<'PYEOF' >>"$LOG" 2>&1 || true
import re, sys
log = sys.argv[1]
try:
    text = open("/autoinstall.yaml").read()
except OSError as e:
    print(f"late-timeout patch skipped: {e}"); raise SystemExit
if 'echo "kernel version: ' in text:
    text = text.replace('echo "kernel version: ', 'echo "kernel version ')
    print("fixed malformed late-command: dropped colon in kernel version echo")
lines = text.splitlines(True)
# token wraps (work inside $() and multi-line bash -c too)
TOKENS = [(r"\befibootmgr\b", "timeout 30 efibootmgr"),
          (r"\bnv-update-initrd\b", "timeout 600 nv-update-initrd"),
          (r"\bdepmod\b", "timeout 300 depmod")]
# single-line list items: prefix timeout, append fail-soft
ITEMS = [(r"curtin in-target -- apt update", 300),
         (r"curtin in-target -- apt purge", 900),
         (r"curtin in-target -- apt clean", 300),
         (r"curtin in-target -- /bin/bash -c \"DEBIAN_FRONTEND.*apt-get install", 1800),
         (r"curtin in-target -- /bin/bash -c \"unset SNAP.*apt-get install", 900),
         (r"curtin in-target -- (groupadd|systemctl|rm )", 120),
         (r"mount --bind", 60),
         (r"curtin in-target -- /bin/bash -c 'REQUESTED=", 900),
         (r"curtin in-target -- bash -c 'command -v nvidia-ctk", 180),
         (r"bash /cdrom/nookos/nookos-jetson-install\.sh", 900)]
out, changed = [], 0
for ln in lines:
    orig = ln
    if "timeout " not in ln:
        for pat, rep in TOKENS:
            ln = re.sub(pat, rep, ln)
    m = re.match(r"^(\s*-\s+)(\S.*?)\s*$", ln.rstrip("\n"))
    if m and "timeout " not in m.group(2) and not m.group(2).startswith(("logger", "|")):
        for pat, secs in ITEMS:
            if re.match(pat, m.group(2)):
                ln = f"{m.group(1)}timeout {secs} {m.group(2)} || true\n"
                break
    elif m and "efibootmgr" in m.group(2) and "|| true" not in m.group(2) \
            and m.group(2).count("'") % 2 == 0 and not m.group(2).rstrip().endswith("do"):
        ln = ln.rstrip("\n") + " || true\n"
    if ln != orig: changed += 1
    out.append(ln)
open("/autoinstall.yaml", "w").writelines(out)
print(f"late-timeout patch: {changed} lines wrapped")
# Validate like subiquity (autoinstall-schema.json): command items
# string|array[string]; updates security|all; shutdown
# reboot|poweroff; version 1. Repair a mapping command item (the
# colon-in-plain-scalar trap) instead of letting subiquity reject
# the whole config and hang in ERROR behind the cover screen.
try:
    import yaml
    doc = yaml.safe_load(open("/autoinstall.yaml"))
    repaired = False
    if isinstance(doc, dict):
        if doc.get("updates") not in (None, "security", "all"):
            print(f"repairing updates {doc['updates']!r} -> security")
            doc["updates"] = "security"; repaired = True
        if doc.get("shutdown") not in (None, "reboot", "poweroff"):
            print(f"repairing shutdown {doc['shutdown']!r} -> reboot")
            doc["shutdown"] = "reboot"; repaired = True
        for sect in ("early-commands", "late-commands", "error-commands"):
            items = doc.get(sect)
            if not isinstance(items, list):
                continue
            for i, item in enumerate(items):
                if isinstance(item, dict) and len(item) == 1:
                    (k, v), = item.items()
                    items[i] = f"{k}: {v}"
                    print(f"repaired {sect}[{i}] mapping -> string")
                    repaired = True
    if repaired:
        with open("/autoinstall.yaml", "w") as f:
            yaml.safe_dump(doc, f, default_flow_style=False,
                           allow_unicode=True, width=10**9, sort_keys=False)
        print("autoinstall.yaml re-dumped after repair")
except Exception as e:
    print(f"autoinstall validation/repair skipped: {e}")
PYEOF
}

verify() {
    [ -s /autoinstall.yaml ] || return 1
    # Parse AND schema-check the sections subiquity validates, so a
    # malformed config fails here visibly (retry / fail screen)
    # instead of subiquity sitting in ERROR behind the cover screen
    # for hours (2026-12-30 updates:none, 2027-01-01 late-commands
    # mapping item). Mirrors autoinstall-schema.json for the
    # sections this template uses; unknown sections pass through.
    python3 - >>"$LOG" 2>&1 <<'PYEOF' || return 1
import sys, yaml
doc = yaml.safe_load(open("/autoinstall.yaml"))
assert isinstance(doc, dict), "autoinstall is not a mapping"
assert doc.get("version") == 1, f"version {doc.get('version')!r} != 1"
if "updates" in doc:
    assert doc["updates"] in ("security", "all"), f"updates {doc['updates']!r}"
if "shutdown" in doc:
    assert doc["shutdown"] in ("reboot", "poweroff"), f"shutdown {doc['shutdown']!r}"
for sect in ("early-commands", "late-commands", "error-commands"):
    if sect not in doc:
        continue
    assert isinstance(doc[sect], list), f"{sect} is not a list"
    for i, item in enumerate(doc[sect]):
        ok = isinstance(item, str) or (
            isinstance(item, list) and all(isinstance(x, str) for x in item))
        assert ok, f"{sect}[{i}] is {type(item).__name__}: {item!r:.200}"
apt = doc.get("apt") or {}
if "fallback" in apt:
    assert apt["fallback"] in ("abort", "continue-anyway", "offline-install"), apt["fallback"]
for k in ("preserve_sources_list", "geoip"):
    if k in apt:
        assert isinstance(apt[k], bool), f"apt.{k} {apt[k]!r}"
net = doc.get("network") or {}
if net:
    inner = net.get("network", net)
    assert inner.get("version") == 2, f"network version {inner.get('version')!r}"
for sect in ("storage", "reporting", "user-data"):
    if sect in doc:
        assert isinstance(doc[sect], dict), f"{sect} is not a mapping"
print("autoinstall schema check ok:",
      {k: (len(v) if isinstance(v, list) else type(v).__name__)
       for k, v in doc.items()})
PYEOF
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
    fix_late_timeouts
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
