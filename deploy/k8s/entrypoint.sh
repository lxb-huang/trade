#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${P5_DATA_DIR:-/app/shared}"
mkdir -p "${DATA_DIR}/logs"

if [ ! -f "${DATA_DIR}/config.turtle-p5.json" ]; then
  cp /app/user_data/config.turtle-p5.json "${DATA_DIR}/config.turtle-p5.json"
fi

for cfg in config.short-swing.json config.short-swing-v3-6x.json config.short-swing-balanced.json config.short-swing-5m.json config.short-swing-15m.json; do
  if [ -f "/app/user_data/${cfg}" ] && [ ! -f "${DATA_DIR}/${cfg}" ]; then
    cp "/app/user_data/${cfg}" "${DATA_DIR}/${cfg}"
  fi
done

exec "$@"
