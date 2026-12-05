# Stage 1: 编译 Linux 原生 Rust 信号引擎 librust_quant.so（Debian Bookworm glibc 2.36）
FROM rust:1.88-slim-bookworm AS rust-builder
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN cargo build --release --locked \
    && ls -lh target/release/librust_quant.so

# Stage 2: 构建 Vue 3 + TypeScript 60fps 实时控制台前端
FROM node:20-slim AS frontend-builder
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
RUN npm run build \
    && ls -lh dist/index.html dist/assets/

# Stage 3: 统一运行时镜像（Freqtrade + PostgreSQL psycopg v3 + FastAPI + Rust .so + Vue dist）
FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --upgrade pip wheel \
    && pip install --prefer-binary "freqtrade>=2026.1,<2027.0" "psycopg[binary]>=3.2,<4.0"

COPY web ./web
COPY scripts ./scripts
COPY user_data/strategies ./user_data/strategies
COPY user_data/config.turtle-p5.json ./user_data/config.turtle-p5.json
COPY user_data/backtest_reports ./user_data/backtest_reports
COPY deploy/k8s/entrypoint.sh /usr/local/bin/p5-entrypoint.sh
COPY --from=rust-builder /build/target/release/librust_quant.so ./target/release/librust_quant.so
COPY --from=frontend-builder /frontend/dist ./frontend/dist

RUN chmod +x /usr/local/bin/p5-entrypoint.sh \
    && mkdir -p /app/user_data/logs /app/shared/logs

ENTRYPOINT ["/usr/local/bin/p5-entrypoint.sh"]
CMD ["python", "/app/scripts/run_dashboard.py", "--host", "0.0.0.0", "--port", "8080"]
