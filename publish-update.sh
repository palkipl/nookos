#!/usr/bin/env bash
# Publish a NookOS auto-update.
#
# Usage:
#   ./publish-update.sh <version> "<kid-friendly notes>" [source-opt-nookos-dir] [--local-only]
#
# Examples:
#   ./publish-update.sh 12.0.1 "Small fixes and a faster home screen."
#   ./publish-update.sh 12.0.0 "First update." --local-only
#
# What it does, in order:
#   1. Checks the new version is greater than the one in version.json.
#   2. Builds updates/nookos-payload-<version>.tar.gz from the source
#      /opt/nookos tree (shell, server, scripts, VERSION only;
#      no data/, no caches, no __pycache__).
#      Payload layout is shell/... server/... scripts/... VERSION at the
#      top level, which is what update_apply() in nookos_server.py expects.
#   3. Verifies the payload: structure check + py_compile of shell/server.
#   4. Writes version.json (version, payload_url, sha256, notes).
#   5. Commits version.json + payload locally.
#   6. Unless --local-only: checks gh is logged in, pushes (creating the
#      palkipl/nookos repo on first publish), and creates the release
#      v<version> with the payload attached.
#
# Devices poll raw.githubusercontent.com/palkipl/nookos/main/version.json,
# compare versions, download the payload from the release, verify sha256,
# back up shell/server/scripts, swap in the new ones, and reboot.
# Kid-facing notes must never mention the hosting service by name;
# this script refuses notes that do.
set -euo pipefail
cd "$(dirname "$0")"

VERSION="${1:-}"
NOTES="${2:-}"
SRC="${NOOKOS_SRC:-../nookos/installer-build/work-v12/rootfs/opt/nookos}"
LOCAL_ONLY=0
for arg in "${@:3}"; do
  case "$arg" in
    --local-only) LOCAL_ONLY=1 ;;
    *) SRC="$arg" ;;
  esac
done

die() { echo "ERROR: $*" >&2; exit 1; }
step() { echo "==> $*"; }

[ -n "$VERSION" ] || die "usage: $0 <version> \"<notes>\" [source-dir] [--local-only]"
[ -n "$NOTES" ] || die "notes are required (kid-friendly, one or two sentences)"
echo "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' || die "version must look like 12.0.1, got: $VERSION"
echo "$NOTES" | grep -qi 'github' && die "notes are shown to kids; do not name the hosting service"
[ -d "$SRC/shell" ] && [ -d "$SRC/server" ] && [ -d "$SRC/scripts" ] \
  || die "source $SRC must contain shell/, server/ and scripts/"
[ -f "$SRC/shell/nook_shell.py" ] || [ -f "$SRC/shell/index.html" ] \
  || die "source shell/ has neither nook_shell.py nor index.html (updater would reject it)"
[ -f "$SRC/server/nookos_server.py" ] || die "source server/nookos_server.py missing"

step "Checking $VERSION is newer than the published version"
python3 - "$VERSION" <<'PY'
import json, re, sys
new = sys.argv[1]
try:
    cur = json.load(open("version.json")).get("version", "0.0.0")
except Exception:
    cur = "0.0.0"
def vt(v): return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", str(v))[:4])
if vt(new) <= vt(cur):
    sys.exit(f"ERROR: {new} is not greater than current {cur}; refusing (would loop or downgrade devices)")
print(f"    current {cur} -> new {new}: OK")
PY

if [ "$LOCAL_ONLY" -eq 0 ]; then
  step "Checking gh login (needed to push + release)"
  command -v gh >/dev/null || die "gh is not installed"
  gh auth status >/dev/null 2>&1 || die "gh is not logged in. Run: gh auth login  (then re-run this script)"
  echo "    gh logged in: OK"
else
  step "Local-only mode: skipping gh login check, push and release"
fi

PAYLOAD="updates/nookos-payload-${VERSION}.tar.gz"
step "Building $PAYLOAD from $SRC"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
for part in shell server scripts; do
  cp -a "$SRC/$part" "$STAGE/$part"
done
echo "$VERSION" > "$STAGE/VERSION"
find "$STAGE" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$STAGE" \( -name '*.pyc' -o -name '.DS_Store' \) -delete
# Refuse to ship anything that looks like a secret or user data.
if grep -rInE "(api[_-]?key|secret|password)\s*[:=]\s*['\"][^'\"]{8,}" "$STAGE" >/dev/null 2>&1; then
  die "possible secret found in payload staging; inspect $SRC before publishing"
fi
mkdir -p updates
tar --sort=name --owner=0 --group=0 --numeric-owner -cf - -C "$STAGE" shell server scripts VERSION \
  | gzip -n > "$PAYLOAD"
echo "    built: $(stat -c%s "$PAYLOAD") bytes"

step "Verifying payload structure + py_compile (same checks the device runs)"
python3 - "$PAYLOAD" <<'PY'
import py_compile, sys, tarfile, tempfile, pathlib
payload = sys.argv[1]
with tempfile.TemporaryDirectory() as td:
    with tarfile.open(payload) as tf:
        for m in tf.getmembers():
            p = pathlib.Path(m.name)
            assert not p.is_absolute() and ".." not in p.parts, f"unsafe path {m.name}"
        tf.extractall(td)
    src = pathlib.Path(td) / "nookos"
    if not src.exists():
        src = pathlib.Path(td)
    assert (src / "shell/nook_shell.py").exists() or (src / "shell/index.html").exists(), "shell missing"
    assert not (src / "data").exists(), "data/ must not ship in a payload"
    assert not list(src.rglob("__pycache__")), "__pycache__ must not ship"
    for f in ("shell/nook_shell.py", "server/nookos_server.py"):
        if (src / f).exists():
            # cfile outside the tree so py_compile does not create __pycache__ in it
            py_compile.compile(str(src / f), cfile=str(pathlib.Path(td) / "check.pyc"), doraise=True)
    print("    structure + py_compile: OK")
PY

SHA="$(sha256sum "$PAYLOAD" | cut -d' ' -f1)"
step "Writing version.json (sha256 $SHA)"
python3 - "$VERSION" "$NOTES" "$SHA" <<'PY'
import json, sys
version, notes, sha = sys.argv[1], sys.argv[2], sys.argv[3]
data = {
    "channel": "stable",
    "notes": notes,
    "payload_url": f"https://github.com/palkipl/nookos/releases/download/v{version}/nookos-payload-{version}.tar.gz",
    "sha256": sha,
    "version": version,
}
with open("version.json", "w") as f:
    json.dump(data, f, indent=2, sort_keys=True)
    f.write("\n")
print("    version.json updated")
PY

step "Committing version.json + payload locally"
git add version.json "$PAYLOAD"
if git diff --cached --quiet; then
  echo "    nothing new to commit"
else
  git commit -m "NookOS $VERSION update payload"
fi

if [ "$LOCAL_ONLY" -eq 1 ]; then
  step "Local-only done. NOT pushed, no release created."
  echo "    When ready: ./publish-update.sh <next-version> \"<notes>\"  (full publish)"
  echo "    Or publish this exact version by pushing + releasing manually (see PUSH.md)."
  exit 0
fi

step "Pushing to palkipl/nookos"
if git remote get-url origin >/dev/null 2>&1; then
  git push origin HEAD
else
  gh repo create palkipl/nookos --public --source=. --remote=origin --push
fi

step "Creating release v$VERSION with payload"
if gh release view "v$VERSION" >/dev/null 2>&1; then
  die "release v$VERSION already exists; bump the version instead of replacing a published payload"
fi
gh release create "v$VERSION" "$PAYLOAD" --title "NookOS $VERSION" --notes "$NOTES"

step "Done. Devices will pick up $VERSION on their next background check."
