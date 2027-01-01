# Use the same tested app code without duplicating its Python, web UI or rootfs.
# Bump the full commit and app version deliberately when upgrading the companion.
ARG FRAME_APP_COMMIT=652f7a5546466d24119b80a21aaf257913860d7d
FROM ghcr.io/home-assistant/base:3.24 AS upstream

ARG FRAME_APP_COMMIT
RUN apk add --no-cache git \
    && git init --quiet /upstream \
    && git -C /upstream remote add origin https://github.com/michaelkurath/epaper-photo-frame-ha.git \
    && git -C /upstream fetch --quiet --depth=1 origin "${FRAME_APP_COMMIT}" \
    && git -C /upstream checkout --quiet --detach FETCH_HEAD \
    && test "$(git -C /upstream rev-parse HEAD)" = "${FRAME_APP_COMMIT}"

FROM ghcr.io/home-assistant/base:3.24

ARG FRAME_APP_COMMIT
ARG BUILD_VERSION=0.6.23
ARG BUILD_ARCH
ENV EPAPER_DISPLAY_MODEL=spectra_13_3_ee02
ENV EPAPER_UPLOAD_PORT_HINT=8081

COPY --from=upstream /upstream/epaper_photo_frame/requirements.txt /tmp/requirements.txt

RUN apk add --no-cache nginx python3 py3-pip py3-opencv \
    && python3 -m venv --system-site-packages /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY --from=upstream /upstream/epaper_photo_frame/app /opt/epaper-photo-frame
RUN /opt/venv/bin/python /opt/epaper-photo-frame/frame_app/data/fetch_onnx_models.py
COPY --from=upstream /upstream/epaper_photo_frame/rootfs /

RUN chmod a+x \
      /etc/services.d/epaper-photo-frame/run \
      /etc/services.d/nginx/run \
    && mkdir -p /run/nginx

LABEL \
  io.hass.version="${BUILD_VERSION}" \
  io.hass.type="app" \
  io.hass.arch="${BUILD_ARCH}" \
  org.opencontainers.image.title="Home Assistant App: Forma Dashboard 13.3" \
  org.opencontainers.image.description="Independent EE02 frame on the same Home Assistant host" \
  org.opencontainers.image.source="https://github.com/michaelkurath/epaper-photo-frame-ha" \
  org.opencontainers.image.revision="${FRAME_APP_COMMIT}" \
  org.opencontainers.image.licenses="MIT"
