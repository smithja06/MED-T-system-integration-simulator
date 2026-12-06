# syntax=docker/dockerfile:1.7
# MED-T System Integration Simulator: Linux container (Phase 5B). Local use only; never published.
#
#   docker build -t medt-sim:local --build-arg MEDT_SIM_COMMIT=$(git rev-parse --short HEAD) .
#   docker compose up            # complete simulator on http://127.0.0.1:8765 (loopback only)
#
# Stages: frontend (Node, production assets) -> native (g++, the UNMODIFIED pinned sketch + host harness)
# -> runtime (Python 3.14.2 slim, pinned requirements, non-root). Base images match the validated host versions.
ARG PYTHON_IMAGE=python:3.14.2-slim-trixie
ARG NODE_IMAGE=node:24.13.0-trixie-slim

FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN npm run build

FROM ${PYTHON_IMAGE} AS native
RUN apt-get update && apt-get install -y --no-install-recommends g++ && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY scripts/build_native.py scripts/
COPY backend/medt_sim/comms/native backend/medt_sim/comms/native
# build_native.py refuses to build unless the vendored sketch matches its pinned SHA-256
RUN python scripts/build_native.py && test -x build/native/medt_fw_host

FROM ${PYTHON_IMAGE} AS runtime
ARG MEDT_SIM_COMMIT=unknown
ARG MEDT_SIM_IMAGE=medt-sim:local
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/backend \
    MEDT_SIM_CONTAINER=1 \
    MEDT_SIM_MEDIA_DIR=/data/media \
    MEDT_SIM_RESULTS_DIR=/data/results/experiments \
    MEDT_SIM_HARDWARE_DIR=/data/results/hardware \
    MEDT_SIM_COMMIT=${MEDT_SIM_COMMIT} \
    MEDT_SIM_IMAGE=${MEDT_SIM_IMAGE}
LABEL org.opencontainers.image.title="medt-sim" org.opencontainers.image.revision="${MEDT_SIM_COMMIT}" \
      org.opencontainers.image.description="MED-T System Integration Simulator (local engineering tool, not published)" \
      medt-sim.frame-log="1"
WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt
RUN groupadd --system --gid 10001 medt && useradd --system --uid 10001 --gid medt --no-create-home medt \
    && mkdir -p /data/media /data/results && chown medt:medt /data/results
COPY --from=native /app/build/native/medt_fw_host /app/build/native/medt_fw_host
COPY --from=native /app/build/native/build_info.json /app/build/native/build_info.json
COPY --from=frontend /src/frontend/dist /app/frontend/dist
COPY backend/medt_sim /app/backend/medt_sim
COPY pyproject.toml LICENSE NOTICE PROVENANCE.md /app/
USER medt
EXPOSE 8765
CMD ["python", "-m", "medt_sim", "--container", "--port", "8765"]

# Validation target (not the runtime image): runtime + tests + pytest, used for Linux native-host checks.
FROM runtime AS test
USER root
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt -c constraints.txt
COPY backend/tests /app/backend/tests
COPY frontend/src/contracts /app/frontend/src/contracts
COPY scripts /app/scripts
COPY examples/hardware /app/examples/hardware
COPY frontend/package.json /app/frontend/package.json
RUN chown -R medt:medt /app/backend/tests
USER medt
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "backend/tests"]
