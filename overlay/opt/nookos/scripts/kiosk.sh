#!/bin/bash
# NookOS kiosk: native GTK shell under cage. No browser anywhere.
# Linux underneath: Ctrl+Alt+F2 = text login, Ctrl+Alt+F1 = back here.
command -v cage >/dev/null || exit 1
exec cage -- /usr/bin/python3 /opt/nookos/shell/nook_shell.py
