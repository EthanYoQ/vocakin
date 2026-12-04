# VocaKin 镜像：前端构建后由 FastAPI 托管。构建上下文是仓库根目录：
#   docker build -f deploy/Dockerfile -t vocakin .

FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build


FROM python:3.13-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

WORKDIR /app/server
# 先只装依赖，代码改动不会让这一层失效
COPY server/pyproject.toml server/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY server/ ./
RUN uv sync --frozen --no-dev
COPY --from=web /web/dist /app/web/dist

RUN useradd --system --uid 10001 --no-create-home vocakin \
    && mkdir /data && chown vocakin /data
USER vocakin
ENV PATH=/app/server/.venv/bin:$PATH \
    VOCAKIN_DATA_DIR=/data
VOLUME /data

# 监听地址和端口由 docker-compose.yml 的 command 决定；这里给本机试跑用的默认值
CMD ["python", "-m", "vocakin", "--host", "0.0.0.0", "--port", "8770"]
