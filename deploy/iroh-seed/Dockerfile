# Multi-stage static x86_64 musl build for unifideck-iroh (works on SteamOS, Linux, and TrueNAS)
FROM rust:1.95-alpine AS builder
RUN apk add --no-cache musl-dev gcc make perl pkgconfig

WORKDIR /build
COPY tools/unifideck-iroh/Cargo.toml tools/unifideck-iroh/Cargo.lock ./
COPY tools/unifideck-iroh/src ./src

RUN cargo build --release --locked \
    && strip target/release/unifideck-iroh

FROM alpine:3.21 AS runtime
RUN apk add --no-cache ca-certificates curl

COPY --from=builder /build/target/release/unifideck-iroh /usr/local/bin/unifideck-iroh

VOLUME ["/data"]
ENV UNIFIDECK_IROH_DATA_DIR=/data
ENV UNIFIDECK_IROH_PORT=11204
ENV UNIFIDECK_IROH_HEALTH_PORT=9876

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${UNIFIDECK_IROH_HEALTH_PORT}/health || exit 1

ENTRYPOINT ["/usr/local/bin/unifideck-iroh", "seed"]
