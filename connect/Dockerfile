# syntax=docker/dockerfile:1
FROM rust:1.91-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends cmake && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
RUN cargo build --locked --release

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /build/target/release/printstash-connect /usr/local/bin/
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/printstash-connect"]
