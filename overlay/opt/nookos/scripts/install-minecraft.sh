#!/bin/bash
# Download PaperMC (latest) into /opt/nookos/minecraft. Run as root with internet.
# NOTE: Minecraft server software is Mojang/Microsoft's; you must accept the EULA.
set -e
mkdir -p /opt/nookos/minecraft && cd /opt/nookos/minecraft
API=https://api.papermc.io/v2/projects/paper
VER=$(curl -fsSL $API | python3 -c 'import json,sys;print(json.load(sys.stdin)["versions"][-1])')
BUILD=$(curl -fsSL $API/versions/$VER | python3 -c 'import json,sys;print(json.load(sys.stdin)["builds"][-1])')
curl -fL -o server.jar "$API/versions/$VER/builds/$BUILD/downloads/paper-$VER-$BUILD.jar"
echo "Downloaded Paper $VER build $BUILD"
echo "To accept the Minecraft EULA and start:  echo eula=true > eula.txt"
echo "Then: systemctl enable --now nookos-minecraft"
chown -R nook:nook /opt/nookos/minecraft || true
