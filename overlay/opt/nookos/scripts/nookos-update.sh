#!/bin/sh
# Publish/apply helper. Device auto-update is in the dashboard server:
# it checks https://nook.luminoai.pro/version.json (fallback mwcrobotics),
# downloads payload_url tar.gz, verifies sha256, backs up shell/server/scripts
# to data/backup-<oldversion>, swaps in new ones, restarts/reboots.
# Rollback: copy data/backup-<oldversion>/{shell,server,scripts} back to
# /opt/nookos/ and restart nookos-server.
# Publishing: bump VERSION, tar payload (see website/updates/README.md),
# upload payload first, then version.json with its sha256.
exec python3 -c "import sys; sys.path.insert(0,'/opt/nookos/server'); import nookos_server as n; print(n.update_check() if '--check' in sys.argv else n.update_apply(reboot='--reboot' in sys.argv))" "$@"
