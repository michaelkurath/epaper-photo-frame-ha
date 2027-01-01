FROM ghcr.io/home-assistant/base:3.24

ARG BUILD_VERSION=0.6.26
ARG BUILD_ARCH

COPY requirements.txt /tmp/requirements.txt

RUN apk add --no-cache nginx python3 py3-pip py3-opencv \
    && python3 -m venv --system-site-packages /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY app /opt/epaper-photo-frame
RUN /opt/venv/bin/python /opt/epaper-photo-frame/frame_app/data/fetch_onnx_models.py
COPY rootfs /

RUN chmod a+x \
      /etc/services.d/epaper-photo-frame/run \
      /etc/services.d/nginx/run \
    && mkdir -p /run/nginx

LABEL \
  io.hass.version="${BUILD_VERSION}" \
  io.hass.type="app" \
  io.hass.arch="${BUILD_ARCH}" \
  org.opencontainers.image.title="Home Assistant App: Forma Dashboard" \
  org.opencontainers.image.description="Shared albums to Spectra 6 photo-frame service" \
  org.opencontainers.image.source="https://github.com/michaelkurath/epaper-photo-frame-ha" \
  org.opencontainers.image.licenses="MIT"
