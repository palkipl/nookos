#!/bin/bash
# Nook installs everything itself. Parents install nothing, run no scripts.
# Triggered automatically on first Minecraft start (or by the update timer).
set -u
STATUS=/opt/nookos/data/install-status.json
mkdir -p /opt/nookos/data /opt/nookos/minecraft
progress(){ printf '{"state":"%s","percent":%s,"message":"%s"}\n' "$1" "$2" "$3" > "$STATUS.tmp" && mv "$STATUS.tmp" "$STATUS"; }
progress installing 5 "Nook is setting things up by itself..."
if ! command -v java >/dev/null 2>&1; then
  progress installing 15 "Getting Java for Minecraft..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y -qq --no-install-recommends default-jre-headless || { progress error 0 "Could not download Java. Check the internet and tap Start again."; exit 1; }
fi
if [ ! -f /opt/nookos/minecraft/server.jar ]; then
  progress installing 45 "Downloading Minecraft..."
  API=https://api.papermc.io/v2/projects/paper
  VER=$(curl -fsSL $API | python3 -c 'import json,sys;print(json.load(sys.stdin)["versions"][-1])') || { progress error 0 "Could not reach Minecraft download. Check internet, tap Start again."; exit 1; }
  BUILD=$(curl -fsSL $API/versions/$VER | python3 -c 'import json,sys;print(json.load(sys.stdin)["builds"][-1])')
  curl -fL --progress-bar -o /opt/nookos/minecraft/server.jar.part "$API/versions/$VER/builds/$BUILD/downloads/paper-$VER-$BUILD.jar" || { progress error 0 "Minecraft download stopped. Tap Start to try again."; exit 1; }
  mv /opt/nookos/minecraft/server.jar.part /opt/nookos/minecraft/server.jar
fi
echo "eula=true" > /opt/nookos/minecraft/eula.txt
progress installing 75 "Checking the local AI brain..."
if command -v ollama >/dev/null 2>&1; then
  if ! OLLAMA_HOST=127.0.0.1:11434 ollama list 2>/dev/null | grep -q "llama3.2:1b"; then
    OLLAMA_HOST=127.0.0.1:11434 ollama pull llama3.2:1b || true
  fi
fi
chown -R nook:nook /opt/nookos/minecraft /opt/nookos/data || true
progress done 100 "All set! Starting your world..."
systemctl start nookos-minecraft || true
