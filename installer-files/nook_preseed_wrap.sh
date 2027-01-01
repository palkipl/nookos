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
if 'timeout 1500 apt-get install' in text:
    text = text.replace('timeout 1500 apt-get install',
                        'timeout 2700 apt-get install')
    print("step5 apt install timeout 1500 -> 2700 (huge package list, log 4HP7GH)")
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

# 2027-01-01 stub5 run, all 12 Show-problems pages: install never
# reached curtin. Subiquity network controller died on
# `netplan apply` exit 1, state ERROR, then sat behind the cover
# screen looping IPv6 addr_change + udevadm settle for 20+ min.
# Why: our downloader brings the cable up with dhcpcd and STOPs
# systemd-networkd (dhcp_round), and leaves it stopped with dhcpcd
# holding the lease. Subiquity then writes its netplan config and
# runs netplan apply against a stopped networkd / foreign DHCP
# client; netplan's busctl restart call also has a short default
# timeout (NVIDIA patches it to 120s, but only for kvm/l4t
# platform types -- ours is jetsoniso, so unpatched).
# Fix: hand the cable back to netplan/networkd in a known-good
# state BEFORE subiquity loads the generated config (this wrap is
# an early-command; the full autoinstall.yaml is only loaded
# after early-commands): explicit renderer networkd + dhcp6 off
# in the autoinstall network section, same config pre-written to
# /etc/netplan (0600, conflicting live configs moved aside),
# dhcpcd released on ethernet only (Wi-Fi lease untouched, Wi-Fi
# password never saved), networkd unmasked/started, netplan
# busctl timeout patched, and netplan generate+apply run here
# with a timeout so subiquity's apply is an idempotent no-op.
# Advisory throughout: never fail preparation over network.
fix_network() {
    python3 - >>"$LOG" 2>&1 <<'PYEOF' || true
import yaml
doc = yaml.safe_load(open("/autoinstall.yaml"))
net = doc.get("network") if isinstance(doc, dict) else None
if not isinstance(net, dict):
    net = {"version": 2, "ethernets": {"nook-eth": {
        "match": {"name": "en*"}, "dhcp4": True, "optional": True}}}
    doc["network"] = net
    print("network section was missing; added cable DHCP default")
net["version"] = 2
net["renderer"] = "networkd"
eth = net.get("ethernets")
if not isinstance(eth, dict) or not eth:
    eth = {"nook-eth": {"match": {"name": "en*"}}}
    net["ethernets"] = eth
for name, cfg in eth.items():
    if not isinstance(cfg, dict):
        cfg = {}; eth[name] = cfg
    cfg.setdefault("match", {"name": "en*"})
    cfg["dhcp4"] = True
    cfg["dhcp6"] = False
    cfg["optional"] = True
# Wi-Fi is joined live by the downloader only; never persist it
# (or its password) into the autoinstall/target netplan.
net.pop("wifis", None)
with open("/autoinstall.yaml", "w") as f:
    yaml.safe_dump(doc, f, default_flow_style=False,
                   allow_unicode=True, width=10**9, sort_keys=False)
print("network section normalized: renderer networkd, cable dhcp4, dhcp6 off")
PYEOF
    # netplan busctl timeout (NVIDIA increase_netplan_timeout,
    # applied for every platform, not just kvm/l4t)
    for apply_py in /usr/share/netplan/netplan_cli/cli/commands/apply.py; do
        if [ -e "$apply_py" ] && ! grep -q -- '--timeout=120' "$apply_py"; then
            sed -i '/busctl, "call"/ s/"call"/"call", "--timeout=120"/' "$apply_py" \
                && echo "patched netplan apply busctl timeout=120" >>"$LOG" \
                || echo "WARNING netplan timeout patch failed" >>"$LOG"
        fi
    done
    # stub8 (log D6J3QQ, 2027-01-01): stub6/7 hand-back was not
    # enough. This live env has NO io.netplan.Netplan D-Bus
    # service ("not provided by any .service files"), and
    # systemd-networkd/resolved fail to start, so real
    # `netplan generate`/`apply` ALWAYS exit 1 here and
    # subiquity's network controller ERRORs before curtin.
    # Fix: shim netplan. generate/apply run the C generate
    # binary directly (no D-Bus), reload networkd only if it
    # is already active, and exit 0. The dhcpcd lease that
    # downloaded the payload stays up for apt; the target
    # still gets the netplan config subiquity/curtin copies.
    # Other subcommands pass through to the real netplan.
    {
        echo "netplan diag: dbus=$(systemctl is-active dbus 2>/dev/null) networkd=$(systemctl is-active systemd-networkd 2>/dev/null)"
        ls /usr/share/dbus-1/system-services/io.netplan.Netplan.service \
           /usr/libexec/netplan-dbus /usr/lib/netplan/generate \
           /usr/libexec/netplan/generate 2>&1
    } >>"$LOG" 2>&1 || true
    if [ -e /usr/sbin/netplan ] \
        && ! grep -q NOOK-NETPLAN-SHIM /usr/sbin/netplan 2>/dev/null; then
        mv -f /usr/sbin/netplan /usr/sbin/netplan.nook-real 2>/dev/null || true
    fi
    cat > /usr/sbin/netplan <<'SHIMEOF'
#!/bin/sh
# NOOK-NETPLAN-SHIM: live installer env has no io.netplan.Netplan
# D-Bus service, so real netplan generate/apply exit 1 and
# subiquity ERRORs before installing. Generate directly, exit 0.
LOG=/run/nook-netplan-shim.log
gen() {
    for g in /usr/libexec/netplan/generate /usr/lib/netplan/generate \
             /lib/netplan/generate; do
        if [ -x "$g" ]; then
            timeout 30 "$g" "$@" >>"$LOG" 2>&1
            echo "shim generate rc=$? via $g" >>"$LOG" 2>/dev/null
            return 0
        fi
    done
    echo "shim: no netplan generate binary found" >>"$LOG" 2>/dev/null
    return 0
}
case "$1" in
    generate)
        shift; gen "$@"; exit 0 ;;
    apply)
        gen
        if [ "$(systemctl is-active systemd-networkd 2>/dev/null)" = active ]; then
            timeout 10 networkctl reload >>"$LOG" 2>&1 || true
        fi
        echo "shim apply ok" >>"$LOG" 2>/dev/null
        exit 0 ;;
    *)
        if [ -x /usr/sbin/netplan.nook-real ]; then
            exec /usr/sbin/netplan.nook-real "$@"
        fi
        exit 0 ;;
esac
SHIMEOF
    chmod 755 /usr/sbin/netplan 2>/dev/null || true
    mkdir -p /usr/local/bin /usr/local/sbin 2>/dev/null || true
    cp -f /usr/sbin/netplan /usr/local/bin/netplan 2>/dev/null || true
    cp -f /usr/sbin/netplan /usr/local/sbin/netplan 2>/dev/null || true
    chmod 755 /usr/local/bin/netplan /usr/local/sbin/netplan 2>/dev/null || true
    echo "netplan shim installed (generate/apply exit 0, no D-Bus)" >>"$LOG"
    # stub11 (log 5EUD6P, 2027-01-01): install reached DONE,
    # then subiquity Shutdown/copy_logs_to_target ran
    # `systemd-run --wait ...` which fails in this live env
    # (no working systemd/D-Bus, same root as netplan), state
    # flipped DONE->ERROR and it never rebooted. Shim
    # systemd-run: strip its options, exec the command directly.
    for d in /usr/local/bin /usr/local/sbin; do
        mkdir -p "$d" 2>/dev/null || true
        cat > "$d/systemd-run" <<'SRUNEOF'
#!/bin/sh
# NOOK-SYSTEMD-RUN-SHIM: no working systemd/D-Bus in live env;
# run the command directly instead of failing (log 5EUD6P).
while [ $# -gt 0 ]; do
    case "$1" in
        --wait|--same-dir|--collect|--quiet|-q|--no-block|--user|--system|--scope) shift ;;
        --property|--setenv|--unit|--description|--working-directory|--uid|--gid|--slice|--machine) shift 2 ;;
        --property=*|--setenv=*|--unit=*|--description=*|--working-directory=*|--uid=*|--gid=*|--slice=*|--machine=*|--on-*=*) shift ;;
        --) shift; break ;;
        -*) shift ;;
        *) break ;;
    esac
done
[ $# -gt 0 ] || exit 0
exec "$@"
SRUNEOF
        chmod 755 "$d/systemd-run" 2>/dev/null || true
    done
    echo "systemd-run shim installed (exec directly, no D-Bus)" >>"$LOG"
    rm -f /run/systemd/network/99-nook.network 2>/dev/null || true
    # Pre-write the exact config subiquity will apply; move any
    # conflicting live netplan files aside first.
    mkdir -p /etc/netplan /run/nook-netplan-backup 2>/dev/null || true
    for f in /etc/netplan/*.yaml /etc/netplan/*.yml; do
        [ -e "$f" ] || continue
        [ "$f" = "/etc/netplan/00-installer-config.yaml" ] && continue
        mv -f "$f" /run/nook-netplan-backup/ 2>/dev/null \
            && echo "moved aside live netplan $f" >>"$LOG" || true
    done
    cat > /etc/netplan/00-installer-config.yaml <<'EOF'
network:
  version: 2
  renderer: networkd
  ethernets:
    nook-eth:
      match:
        name: "en*"
      dhcp4: true
      dhcp6: false
      optional: true
EOF
    chmod 600 /etc/netplan/00-installer-config.yaml 2>/dev/null || true
    # Do NOT start networkd/resolved or release dhcpcd: both
    # failed/flapped in the live env (D6J3QQ) and the existing
    # lease is the working network. Shim apply is the no-op
    # subiquity needs; target config is already written above.
    timeout 30 /usr/sbin/netplan generate >>"$LOG" 2>&1 \
        && echo "netplan generate ok (shim)" >>"$LOG" \
        || echo "WARNING netplan generate failed (see above)" >>"$LOG"
    timeout 30 /usr/sbin/netplan apply >>"$LOG" 2>&1 \
        && echo "netplan apply ok (shim, pre-applied for subiquity)" >>"$LOG" \
        || echo "WARNING netplan apply failed here; subiquity will retry" >>"$LOG"
    cat /run/nook-netplan-shim.log >>"$LOG" 2>/dev/null || true
    ip -4 -br addr >>"$LOG" 2>&1 || true
    # Safety: if ethernet somehow lost IPv4, get a lease back.
    if ! ip -4 -br addr show scope global 2>/dev/null | grep -q '^en'; then
        for iface_path in /sys/class/net/en*; do
            [ -e "$iface_path" ] || continue
            iface=$(basename "$iface_path")
            echo "no IPv4 on $iface; dhcpcd restore" >>"$LOG"
            timeout 45 dhcpcd -4 -1 -t 30 --noarp "$iface" >>"$LOG" 2>&1 || true
        done
        ip -4 -br addr >>"$LOG" 2>&1 || true
    fi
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
    # 2027-01-01: netplan apply exit 1 killed the network
    # controller before storage/install. Validate the shape
    # netplan will consume, not just the version number.
    assert inner.get("renderer", "networkd") in ("networkd", "NetworkManager"), \
        f"network renderer {inner.get('renderer')!r}"
    assert "wifis" not in inner, "wifis must not persist (password safety)"
    eth = inner.get("ethernets") or {}
    assert isinstance(eth, dict) and eth, "network.ethernets missing/empty"
    for name, cfg in eth.items():
        assert isinstance(cfg, dict), f"ethernets.{name} is not a mapping"
        assert isinstance(cfg.get("dhcp4", True), bool), f"ethernets.{name}.dhcp4"
        assert isinstance(cfg.get("dhcp6", False), bool), f"ethernets.{name}.dhcp6"
        assert isinstance(cfg.get("optional", True), bool), f"ethernets.{name}.optional"
        match = cfg.get("match") or {}
        assert isinstance(match, dict), f"ethernets.{name}.match is not a mapping"
        if "name" in match:
            assert isinstance(match["name"], str), f"ethernets.{name}.match.name"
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
    fix_network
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
