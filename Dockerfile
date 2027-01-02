FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS reader-runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WMR_DATABASE=/data/reader.sqlite3

# Official Debian Tesseract, fixed tested major/minor and exact fast English
# model. Package licensing notices remain in /usr/share/doc.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr=5.5.0-1+b1 tesseract-ocr-eng=1:4.1.0-2 \
    && printf '%s  %s\n' 7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2 /usr/share/tesseract-ocr/5/tessdata/eng.traineddata | sha256sum -c - \
    && tesseract --version | grep -Fx 'tesseract 5.5.0' \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip check \
    && groupadd --system --gid 10001 reader \
    && useradd --system --uid 10001 --gid reader --home-dir /nonexistent --shell /usr/sbin/nologin reader \
    && mkdir -p /data \
    && chown reader:reader /data
COPY reader/ reader/
COPY web/ web/

# The bundled UI, container label and HAOS app manifest share one release identity.
ARG BUILD_VERSION=0.11.0
RUN python -c "import pathlib, sys; expected = 'const APP_VERSION = ' + repr(sys.argv[1]) + ';'; assert expected in pathlib.Path('web/app.js').read_text(encoding='utf-8').splitlines()" "$BUILD_VERSION"
LABEL org.opencontainers.image.version="${BUILD_VERSION}"

# No model artifact is bundled. A trusted local package is an explicit diagnostic opt-in.
USER reader
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).close()"]
CMD ["uvicorn", "reader.app:app", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers", "--no-access-log"]

# Shared application image, with a tiny Supervisor-specific startup adapter.
FROM reader-runtime AS haos
ARG BUILD_ARCH=amd64
LABEL io.hass.type="app" io.hass.arch="${BUILD_ARCH}" io.hass.version="${BUILD_VERSION}"
USER root
COPY water_meter_reader/start.py /app/haos_start.py
ENV WMR_DEPLOYMENT=haos
# Allow slow Supervisor startup without weakening the ingress-only HTTP gate.
# Once healthy or past the startup window, three failed probes still fail health.
HEALTHCHECK --interval=10s --timeout=8s --start-period=90s --retries=3 \
    CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1',8080), timeout=5).close()"]
CMD ["python", "/app/haos_start.py"]

# Keep ordinary `docker build .` and Compose on the standalone target.
FROM reader-runtime AS standalone
