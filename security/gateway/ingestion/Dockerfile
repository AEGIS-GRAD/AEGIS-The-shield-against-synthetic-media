FROM python:3.11.18-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get upgrade -y --no-install-recommends && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 curl \
    && rm -rf /var/lib/apt/lists/* && \
    groupadd --gid 10001 appuser && \
    useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin appuser

COPY security/gateway/ingestion/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --upgrade pip==26.3 setuptools==84.2.1 wheel==0.48.0 \
    && rm -rf /usr/local/lib/python3.*/ensurepip \
    && find /usr -path "*/pip/_vendor/bom.cdx.json" -delete \
    && pip install --no-cache-dir -r /tmp/requirements.txt && rm -f /tmp/requirements.txt

COPY --chown=appuser:appuser security /app/security
COPY --chown=appuser:appuser engine/__init__.py /app/engine/__init__.py
COPY --chown=appuser:appuser engine/edge_model/__init__.py /app/engine/edge_model/__init__.py
COPY --chown=appuser:appuser engine/edge_model/streaming_rppg.py /app/engine/edge_model/streaming_rppg.py
COPY --chown=appuser:appuser engine/edge_model/swin3d_t_surveillance_int8.onnx /app/engine/edge_model/swin3d_t_surveillance_int8.onnx
# /data = writable evidence/alert volume (Week 12 Task 3); created here so Docker
# initialises the named volume with appuser ownership.
RUN chown -R appuser:appuser /app && mkdir -p /data/vault /data/alerts && chown -R appuser:appuser /data

ENV PYTHONPATH=/app:/app/security
ENV AEGIS_INGESTION_HOST=0.0.0.0
ENV AEGIS_INGESTION_PORT=8443
ENV AEGIS_TELEMETRY_HOST=0.0.0.0
ENV AEGIS_TELEMETRY_PORT=8444
ENV AEGIS_LIVE_INFERENCE=1

USER appuser
EXPOSE 8443 8444

HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fs http://localhost:8444/telemetry/health || exit 1

CMD ["python", "/app/security/gateway/ingestion/server.py"]
