# Application image for logmon (API, collector and notifier share it).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv

WORKDIR /app

# Dependencies first, so code changes do not invalidate this layer.
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

# Unprivileged user. The GID must match the host's logmon group, which can read the files that
# rsyslog writes (see README.md).
RUN groupadd --system --gid 10001 logmon \
 && useradd --system --uid 10001 --gid logmon --home /app --shell /usr/sbin/nologin logmon \
 && mkdir -p /var/log/remote \
 && chown logmon:logmon /app
USER logmon

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3).status == 200 else 1)" || exit 1

ENTRYPOINT ["logmon"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
