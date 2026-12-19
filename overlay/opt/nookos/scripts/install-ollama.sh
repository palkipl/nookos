#!/bin/bash
# Install Ollama + one small model. Run as root with internet. ~2 GB download.
set -e
curl -fsSL https://ollama.com/install.sh | sh
systemctl enable --now ollama || true
sleep 3
ollama pull llama3.2:1b
echo "Done. AI Helper tile should now work. Bigger model: ollama pull qwen3:1.7b"
