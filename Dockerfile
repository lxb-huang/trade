FROM rust:1.82-bookworm AS rust-build
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
RUN cargo build --release --locked

FROM freqtradeorg/freqtrade:2026.11
COPY --from=rust-build /build/target/release/librust_quant.so /opt/rust-quant/librust_quant.so
COPY --from=rust-build /build/target/release/validate /opt/rust-quant/validate
COPY --from=rust-build /build/target/release/validate_daily /opt/rust-quant/validate_daily
COPY scripts/run_validation.py scripts/run_futures_validation.py scripts/import_gate_candles.py /opt/rust-quant/
ENV RUST_QUANT_LIB=/opt/rust-quant/librust_quant.so
ENV RUST_QUANT_VALIDATOR=/opt/rust-quant/validate
ENV RUST_QUANT_DAILY_VALIDATOR=/opt/rust-quant/validate_daily
