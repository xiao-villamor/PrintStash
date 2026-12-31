# syntax=docker/dockerfile:1
# The camera gateway the advanced Compose stack runs as its own service. Its
# binary is static, so the same pinned release runs inside this image.
FROM alexxit/go2rtc:1.9.15@sha256:e098de5c2f8040dc3d4784ed2d5cfdac3b0979f9349afe587ef6a670a14b9f4d AS camera-gateway

FROM dependencies-image AS system

# FFmpeg serves the gateway's transcodes and H.264 snapshots. The VA-API
# drivers, plus Intel's media and Quick Sync runtimes on amd64, take effect only
# when a render device is handed to the container.
RUN apt-get update \
 && apt-get install -y --no-install-recommends nginx-light gettext-base tini \
    ffmpeg mesa-va-drivers \
 && if [ "$(dpkg --print-architecture)" = amd64 ]; then \
      apt-get install -y --no-install-recommends intel-media-va-driver libmfx-gen1.2; \
    fi \
 && rm -rf /var/lib/apt/lists/*

# The gateway's own identity: never PUID:PGID, so it cannot read /data.
RUN groupadd --system --gid 10002 printstash-camera \
 && useradd --system --uid 10002 --gid 10002 --no-create-home \
      --home-dir /nonexistent --shell /usr/sbin/nologin printstash-camera \
 && install -d -m 0755 /etc/printstash
COPY --from=camera-gateway /usr/local/bin/go2rtc /usr/local/bin/go2rtc
# Fail the build, not the first start, if a pinned release cannot run here.
RUN /usr/local/bin/go2rtc -version
COPY --chmod=0444 go2rtc.yaml /etc/printstash/go2rtc.yaml

FROM api-image

COPY --from=frontend-image /usr/share/nginx/html /usr/share/nginx/html
COPY --from=frontend-image /etc/nginx/templates/default.conf.template /app/nginx-server.template
COPY --from=frontend-image /etc/nginx/security-headers.conf /etc/nginx/security-headers.conf
# Retain the shared SPA, caching, security-header and WebSocket rules.
RUN sed -i 's|http://api:8000|http://127.0.0.1:8000|' /app/nginx-server.template
COPY --chmod=0644 nginx.conf /app/nginx.conf
COPY --chmod=0755 run.sh /app/unified-run.sh
COPY --chmod=0755 app.sh /app/unified-app.sh

# Source files can arrive from a checkout with umask 077. The API's COPY owns
# them as UID 10001; arbitrary PUID/PGID must also be able to read that code.
RUN chmod -R a+rX /app/app /app/alembic

ENV NGINX_CLIENT_MAX_BODY_SIZE=528m \
    VAULT_CAMERA_GATEWAY_URL=http://127.0.0.1:1984
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD curl -fsS http://127.0.0.1:3000/api/v1/health && curl -fsS -o /dev/null http://127.0.0.1:3000/
# run.sh starts the gateway as root, then hands nginx and the API to the API
# entrypoint: repair volume ownership, drop privileges, migrate.
ENTRYPOINT ["/usr/bin/tini", "--", "/app/unified-run.sh"]
CMD []
