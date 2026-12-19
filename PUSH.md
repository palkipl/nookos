# Publish this repo (needs your GitHub login - not pushed yet)

```
cd nookos-repo
gh auth login
gh repo create palkipl/nookos --public --source=. --remote=origin --push
gh release create v10.0.0 updates/nookos-payload-10.0.0.tar.gz --title "NookOS 10.0.0" --notes "Preinstalled image payload"
```

Devices check https://raw.githubusercontent.com/palkipl/nookos/main/version.json
in the background (10 min after boot, then daily) and apply newer payloads
from the GitHub release automatically, with backup + restart.
To ship an update: bump VERSION, rebuild payload tarball, update version.json
(version + sha256 + payload_url), commit, push, create the release.
