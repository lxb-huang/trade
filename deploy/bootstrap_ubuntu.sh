#!/usr/bin/env bash
set -euo pipefail

# P5 海龟量化系统 Ubuntu 24.04 / 22.04 一键初始化脚本（幂等，可重复执行）
APP_DIR="${APP_DIR:-/opt/trade}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "=== [1/6] 检查系统信息与网络连通性 ==="
uname -a
cat /etc/os-release | grep -E '^(NAME|VERSION)=' || true

echo "--- 测试 Gate 永续 REST API 连通性 ---"
HTTP_CODE=$(curl -sS -o /tmp/gate_test.json -w "%{http_code}" --max-time 10 "https://api.gateio.ws/api/v4/futures/usdt/tickers?contract=BTC_USDT" || echo "000")
echo "Gate REST HTTP=${HTTP_CODE}"
if [ "${HTTP_CODE}" = "200" ]; then
  head -c 200 /tmp/gate_test.json; echo ""
else
  echo "[WARN] Gate REST 返回 ${HTTP_CODE}，请检查机房 IP 是否被拦截"
fi
rm -f /tmp/gate_test.json

echo "--- 测试 163 SMTP SSL (994 / 465) 端口连通性 ---"
for port in 994 465; do
  if timeout 5 bash -c "</dev/tcp/smtp.163.com/${port}" 2>/dev/null; then
    echo "smtp.163.com:${port} OPEN"
  else
    echo "smtp.163.com:${port} CLOSED/TIMEOUT"
  fi
done

echo "=== [2/6] 安装基础系统依赖 ==="
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  git curl ca-certificates rsync build-essential pkg-config \
  python3 python3-venv python3-dev python3-pip libssl-dev libffi-dev ufw

echo "=== [3/6] 配置 4GB Swap（防止回测或突发峰值 OOM） ==="
if ! swapon --show | grep -q '/swapfile'; then
  if [ ! -f /swapfile ]; then
    fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096 status=none
    chmod 600 /swapfile
    mkswap /swapfile
  fi
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
free -h

echo "=== [4/6] 初始化目录与 Python 虚拟环境 ==="
mkdir -p "${APP_DIR}/user_data/logs" "${APP_DIR}/target/release" "${APP_DIR}/frontend/dist"
if [ ! -x "${APP_DIR}/.venv/bin/python" ]; then
  "${PYTHON_BIN}" -m venv "${APP_DIR}/.venv"
fi
"${APP_DIR}/.venv/bin/python" -m pip install --upgrade pip wheel setuptools
"${APP_DIR}/.venv/bin/python" -m pip install --prefer-binary "freqtrade>=2026.1,<2027.0"

echo "=== [5/6] 配置 UFW 防火墙（仅开放 SSH 22，绝不裸露 8080） ==="
ufw allow OpenSSH || ufw allow 22/tcp
ufw --force enable
ufw status

echo "=== [6/6] 注册 systemd 守护服务（如代码已同步） ==="
if [ -d "${APP_DIR}/deploy/systemd" ]; then
  cp -f "${APP_DIR}/deploy/systemd/p5-bot.service" /etc/systemd/system/
  cp -f "${APP_DIR}/deploy/systemd/p5-monitor.service" /etc/systemd/system/
  cp -f "${APP_DIR}/deploy/systemd/p5-dashboard.service" /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable p5-bot.service p5-monitor.service p5-dashboard.service
fi

echo "=== 初始化完成！目录: ${APP_DIR} ==="
