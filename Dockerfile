# Image for one pipeline run: the container starts, runs once and exits (like a Cloud Run Job).
# Scheduling stays outside the container (DECISIONS.md no. 53).
FROM python:3.12-slim

# Print logs immediately (so `docker logs` is live) and do not write .pyc files.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Dependencies first: this layer is rebuilt only when requirements.txt changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/

# Run as an ordinary user, not root. UID 1000 matches the usual first user on Linux hosts, so the
# mounted data/raw folder stays writable.
RUN useradd --uid 1000 --create-home pipeline \
    && mkdir -p data/raw logs \
    && chown -R pipeline data logs
USER pipeline

# Exec form, so signals and the exit code pass straight through to the scheduler.
CMD ["python", "-m", "src.bmkg_pipeline.main"]
