FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.12.19 /uv /bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 PATH=/srv/.venv/bin:$PATH
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY app ./app
COPY db ./db
COPY kb ./kb
COPY skills ./skills
COPY prompts ./prompts
COPY evals ./evals
RUN useradd -r giftops && mkdir -p evals/reports && chown giftops evals/reports
USER giftops
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090"]
