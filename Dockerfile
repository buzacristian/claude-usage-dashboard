FROM node:24-bookworm-slim AS ui
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CLAUDE_POOL_RUNTIME=docker CLAUDE_POOL_DATA_DIR=/data CLAUDE_POOL_ROTATION_LOG=/data/rotation.jsonl
WORKDIR /app
COPY server.py activity.py bridge_client.py workers.py docker_health.py ./
COPY --from=ui /build/dist ./frontend/dist
USER 501:20
EXPOSE 8080
CMD ["python", "server.py"]
