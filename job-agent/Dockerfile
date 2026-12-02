FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
COPY alembic.ini ./
COPY alembic ./alembic
COPY scripts ./scripts
RUN python -m pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 jobagent \
    && mkdir -p /var/lib/job-agent \
    && chown jobagent:jobagent /var/lib/job-agent

USER jobagent
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
