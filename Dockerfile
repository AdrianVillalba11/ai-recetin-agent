# ── Etapa 1: instalar dependencias ──────────────────────────────────────────
# Se hace aparte para que la imagen final no cargue con herramientas de build.
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# ── Etapa 2: imagen de ejecución ────────────────────────────────────────────
FROM python:3.13-slim
WORKDIR /srv
ENV PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1

# Usuario sin privilegios; solo puede escribir en tokens/ y out/.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir tokens out && chown appuser tokens out
COPY --from=build /srv/.venv .venv
COPY app app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health')"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
