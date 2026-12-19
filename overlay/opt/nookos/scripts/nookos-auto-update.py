#!/usr/bin/env python3
"""Background auto-update: check GitHub version.json via local server, apply if newer."""
import json, urllib.request
def call(path, data=None):
    req = urllib.request.Request("http://127.0.0.1:8080" + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read() or b"{}")
try:
    info = call("/api/update/check")
    print("update check:", info)
    if info.get("update_available"):
        print("applying:", call("/api/update/apply", {"reboot": False}))
except Exception as e:
    print("auto-update skipped:", e)
