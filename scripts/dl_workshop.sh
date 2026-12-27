#!/usr/bin/env bash
# Baixa itens da Workshop do PZ para ./workshop (uso manual, fora do compose)
set -u
cd "$(dirname "$0")/.."
IMAGE="ghcr.io/meshi-team/project-zomboid-server:latest"
for id in "$@"; do
  if [ -d "workshop/content/108600/$id" ]; then
    echo "skip $id (já existe)"
    continue
  fi
  echo "=== baixando $id"
  docker run --rm -v "$PWD/workshop:/root/.local/share/Steam/steamapps/workshop" \
    "$IMAGE" /usr/bin/steamcmd +force_install_dir /root/.local/share/Steam \
    +login anonymous +workshop_download_item 108600 "$id" +quit 2>&1 | grep -E "Success|ERROR|Downloading item"
done
echo "DONE"
