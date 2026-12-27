#!/bin/sh
set -e

cd /opt/masoorin
echo "[masoorin] Updating strictly from origin/main..."
git fetch origin main
git checkout main
git pull --ff-only origin main

echo "[masoorin] Rebuilding and restarting containers..."
sudo docker compose up -d --build
sudo docker compose ps
echo "[masoorin] Update complete!"
