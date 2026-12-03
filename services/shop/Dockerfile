# syntax=docker/dockerfile:1
# Build from services/shop, with --target catalog or --target fulfilment.
FROM python:3.14-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir --root-user-action=ignore -r /dev/stdin <<'REQUIREMENTS'
aiohttp==3.13.5
prometheus-client==0.21.1
psycopg[binary]==3.3.8
opentelemetry-sdk==1.45.3
opentelemetry-exporter-otlp-proto-http==1.45.3
REQUIREMENTS
WORKDIR /app
COPY recycling_pool.py settings.py tracing.py ./
USER 10001:10001

FROM base AS catalog
COPY catalog.py ./
EXPOSE 8000
ENTRYPOINT ["python", "catalog.py"]

FROM base AS fulfilment
COPY fulfilment.py ./
EXPOSE 8001
ENTRYPOINT ["python", "fulfilment.py"]
