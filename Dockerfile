FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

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
COPY requirements.txt requirements-phase.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-phase.txt \
    && pip check \
    && groupadd --system --gid 10001 reader \
    && useradd --system --uid 10001 --gid reader --home-dir /nonexistent --shell /usr/sbin/nologin reader \
    && mkdir -p /data \
    && chown reader:reader /data
COPY reader/ reader/
COPY web/ web/

# Official VisionState v2, immutable revision and checksum. Build-time only;
# no runtime download or model service. Create a traversable model directory
# before remote ADD; its 0444 file mode must not apply to a parent directory.
RUN install -d -m 0755 /opt/wmr-models
ADD --checksum=sha256:5644705e1f0e684b30bf3c7a6cb23e7eb1ddda616cd16b5321423f45bf7fd8b6 --chmod=0444 https://huggingface.co/oleost/visionstate-wheel-reader/resolve/3790010fabe91a100deb6a31b2aa34fb22fa6457/wheels-v2.onnx /opt/wmr-models/wheels-v2.onnx
COPY licenses/VisionState-wheel-reader-LICENSE /opt/wmr-models/LICENSE
COPY docs/wheel-phase-model.md /opt/wmr-models/ATTRIBUTION.md
RUN chmod 0755 /opt/wmr-models \
    && chmod 0444 /opt/wmr-models/wheels-v2.onnx /opt/wmr-models/LICENSE /opt/wmr-models/ATTRIBUTION.md \
    && printf '%s  %s\n' 5644705e1f0e684b30bf3c7a6cb23e7eb1ddda616cd16b5321423f45bf7fd8b6 /opt/wmr-models/wheels-v2.onnx | sha256sum -c - \
    && printf '%s  %s\n' b6f83845b79f9d4ae1b40311f0475a9544115061d25ec9baa69a102b01a16de1 /opt/wmr-models/LICENSE | sha256sum -c -

USER reader
# Validate the actual unprivileged user can traverse and read, but not
# modify or replace any of the pinned model artifacts.
RUN test -x /opt/wmr-models && test ! -w /opt/wmr-models \
    && test -r /opt/wmr-models/wheels-v2.onnx && test ! -w /opt/wmr-models/wheels-v2.onnx \
    && test -r /opt/wmr-models/LICENSE && test ! -w /opt/wmr-models/LICENSE \
    && test -r /opt/wmr-models/ATTRIBUTION.md && test ! -w /opt/wmr-models/ATTRIBUTION.md
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).close()"]
CMD ["uvicorn", "reader.app:app", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers", "--no-access-log"]
