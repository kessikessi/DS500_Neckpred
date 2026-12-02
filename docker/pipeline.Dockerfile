# Image for all pipeline jobs: migrations, scheduler and every job started by it.
# Built for amd64 and arm64 (Oracle Ampere VM) by GitHub Actions.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NECKAR_MIGRATIONS_DIR=/srv/db/migrations \
    NECKAR_SCHEDULE_FILE=/srv/schedule.txt

WORKDIR /srv

# Install the package first, so code changes do not reinstall dependencies.
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .

COPY db/migrations ./db/migrations
COPY docker/schedule.txt ./schedule.txt

RUN useradd --create-home --uid 10001 neckar \
    && mkdir -p /srv/models && chown neckar /srv/models
USER neckar

CMD ["neckar", "scheduler"]
