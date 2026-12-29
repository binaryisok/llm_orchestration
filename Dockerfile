FROM python:3.12-slim
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.12.23 && uv sync --frozen --no-dev
COPY app app
COPY models.yaml .
RUN mkdir /data && chown 10001:10001 /data
LABEL org.opencontainers.image.source="https://github.com/binaryisok/llm_orchestration"
USER 10001:10001
EXPOSE 8000
CMD [".venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--ws-max-size", "2600000"]
