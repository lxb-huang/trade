#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${P5_DATA_DIR:-/app/shared}"
mkdir -p "${DATA_DIR}/logs"

if [ ! -f "${DATA_DIR}/config.turtle-p5.json" ]; then
  cp /app/user_data/config.turtle-p5.json "${DATA_DIR}/config.turtle-p5.json"
fi

exec "$@"
