#!/usr/bin/env bash
set -euo pipefail

# 在 Ubuntu 26.04 / 24.04 上安装轻量 K8s (k3s) 并初始化 p5-quant 命名空间与 PostgreSQL / SMTP Secrets
NAMESPACE="p5-quant"
SECRET_SRC_DIR="/opt/trade/user_data"

echo "=== [1/5] 配置 UFW 放行 K3s Pod/Service 内网网段（绝不放行公网 8080/5432） ==="
if command -v ufw >/dev/null 2>&1; then
  ufw allow OpenSSH || ufw allow 22/tcp
  ufw allow 80/tcp
  ufw allow from 10.42.0.0/16 to any
  ufw allow from 10.43.0.0/16 to any
  ufw allow in on cni0 || true
  ufw allow in on flannel.1 || true
  ufw --force enable
fi

echo "=== [2/5] 停止旧版 systemd 裸机服务（如有） ==="
for svc in p5-bot.service p5-monitor.service p5-dashboard.service; do
  if systemctl list-unit-files | grep -q "^${svc}"; then
    systemctl disable --now "${svc}" || true
  fi
done

echo "=== [3/5] 安装 / 校验 k3s 单节点轻量 K8s ==="
if ! command -v k3s >/dev/null 2>&1; then
  curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="--disable traefik --write-kubeconfig-mode 644" sh -
fi

echo "等待 k3s 节点就绪..."
for i in $(seq 1 30); do
  if k3s kubectl get nodes 2>/dev/null | grep -q " Ready "; then
    break
  fi
  sleep 2
done
k3s kubectl get nodes -o wide

echo "=== [4/5] 创建命名空间与 PostgreSQL / SMTP Secrets ==="
k3s kubectl create namespace "${NAMESPACE}" --dry-run=client -o yaml | k3s kubectl apply -f -

# 如尚未生成 PostgreSQL 强密码 Secret，自动生成高熵随机密码并落盘至 K8s Secret
if ! k3s kubectl -n "${NAMESPACE}" get secret p5-postgres-secret >/dev/null 2>&1; then
  PG_PASS="$(openssl rand -hex 20)"
  PG_URL="postgresql+psycopg://p5quant:${PG_PASS}@postgres:5432/p5quant"
  k3s kubectl -n "${NAMESPACE}" create secret generic p5-postgres-secret \
    --from-literal=POSTGRES_DB="p5quant" \
    --from-literal=POSTGRES_USER="p5quant" \
    --from-literal=POSTGRES_PASSWORD="${PG_PASS}" \
    --from-literal=P5_DB_URL="${PG_URL}"
  echo "已创建 p5-postgres-secret（随机 160-bit 强密码）"
else
  echo "p5-postgres-secret 已存在，保持原密码不变"
fi

# 从 /opt/trade/user_data/.smtp-monitor.env 同步 163 SMTP 凭据至 K8s Secret
if [ -f "${SECRET_SRC_DIR}/.smtp-monitor.env" ]; then
  k3s kubectl -n "${NAMESPACE}" create secret generic p5-smtp-secret \
    --from-env-file="${SECRET_SRC_DIR}/.smtp-monitor.env" \
    --dry-run=client -o yaml | k3s kubectl apply -f -
  echo "已同步 p5-smtp-secret"
else
  echo "[WARN] 未找到 ${SECRET_SRC_DIR}/.smtp-monitor.env，跳过 p5-smtp-secret"
fi

echo "=== [5/5] 验证 k3s 集群组件 ==="
k3s kubectl get pods -A
echo "=== k3s 初始化完成！ ==="
