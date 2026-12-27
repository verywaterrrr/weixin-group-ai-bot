#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -qq
sudo apt-get install -y docker.io docker-compose-v2 python3-venv python3-pip git
sudo systemctl enable --now docker
sudo usermod -aG docker "$(id -un)"
