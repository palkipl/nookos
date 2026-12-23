# Publishing NookOS auto-updates

Status: prepared locally, **not pushed yet** — first publish needs the
owner's GitHub login approval. Nothing here has been pushed.

## How devices update

NookOS checks
`https://raw.githubusercontent.com/palkipl/nookos/main/version.json`
first (fallbacks: nook.luminoai.pro, mwcrobotics.org). Checks are triggered
by the NetworkManager dispatcher whenever the network comes up, and by
`nookos-auto-update.timer` (10 min after boot, then daily) where that unit
is intact. If `version.json` is newer than the device's
`/opt/nookos/VERSION`, the server downloads `payload_url`, verifies
`sha256`, backs up `shell/ server/ scripts/` + `VERSION`, swaps in the
payload's copies, writes the new VERSION, and reboots.

Payload layout must be `shell/… server/… scripts/… VERSION` at the top of
the tarball (or under a single `nookos/` folder). The old 10.0.0 payload
used `opt/nookos/…` and would have been rejected by the updater; do not
reuse that layout.

Kid-facing text (version.json notes, on-device messages) must never name
the hosting service. Say "Nook updates itself quietly in the background."

## First publish (after owner approves GitHub login)

```
cd ~/workspace/nook/nookos-repo
gh auth login
gh repo create palkipl/nookos --public --source=. --remote=origin --push
gh release create v12.0.0 updates/nookos-payload-12.0.0.tar.gz \
  --title "NookOS 12.0.0" \
  --notes "NookOS 12.0.0: smarter real AI models, setup that finds your internet by itself, and lots of polish. Nook updates itself quietly in the background."
```

That makes the already-committed 12.0.0 payload + version.json live.
Devices already on 12.0.0 see no update (equal version, no loop);
older devices update to 12.0.0.

## Every future update

```
cd ~/workspace/nook/nookos-repo
./publish-update.sh 12.0.1 "Kid-friendly notes about what got better."
```

The script refuses a version that is not greater than `version.json`,
refuses notes naming the hosting service, fails if `gh` is not logged in,
builds + verifies the payload (structure, py_compile, no data/caches/
secrets), updates `version.json` + sha256, commits, pushes, and creates
the `v<version>` release with the payload. Source defaults to
`../nookos/installer-build/work-v12/rootfs/opt/nookos`; pass another
`/opt/nookos` tree as the third argument or set `NOOKOS_SRC`.

Local dry run (build + version.json + commit, no push/release):

```
./publish-update.sh 12.0.1 "Notes." --local-only
```

Note: `--local-only` still commits and advances `version.json`, so the
next full publish must use a higher version, or publish that exact
version manually with the first-publish commands above.

## Known issue to fix in the next ISO

In the fixed8 rootfs, `/etc/systemd/system/nookos-auto-update.timer` is
0 bytes (the intended 154-byte unit is in `overlay/`). The enable symlink
exists, but an empty timer never fires. The NetworkManager dispatcher
(`50-nookos-update`) still triggers a check on every network-up, so
updates flow when a Nook connects; the daily timer check does not run
until an ISO ships the intact timer unit. Payloads only replace
`shell/ server/ scripts/`, so an update cannot repair `/etc` units.
