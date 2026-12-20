FROM python:3.14-slim

# Set by the release workflow to the tag without the v; a local build reports "dev".
ARG VERSION=dev
ENV DIFFPLANE_VERSION=$VERSION

LABEL org.opencontainers.image.licenses="GPL-3.0-or-later" \
      org.opencontainers.image.source="https://github.com/diffplane/diffplane"

WORKDIR /app

# Install system dependencies. `upgrade` applies Debian security fixes published
# since the base image was built (OpenSSL, zstd, shadow at the time of writing).
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    curl \
    postgresql-client \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for better caching
COPY requirements.txt .
# pip is removed once the dependencies are in: nothing uses it at runtime, and it
# bundles its own copies of urllib3, msgpack and setuptools that lag the fixed
# releases and are reported by image scanners.
RUN pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y pip

# Copy application code
COPY . .

# Migrations and seeding are NOT run here: there is no database during
# `docker build`, so the previous `RUN python migrate.py || echo ...` steps
# could only ever fail silently. They run at container start instead -- see the
# `command:` in docker-compose.yml, or your orchestrator's init container.

# Run as a non-root user. The uid is a build arg because, with
# POLICY_IMPORT_ENABLED=true, the app writes imported policies into the
# bind-mounted ./policies directory; it must match the owner of that directory on
# the host or the write is denied. Defaults to 1000. /anchors is where audit
# checkpoints are written (AUDIT_ANCHOR_FILE) when a volume is mounted there.
ARG APP_UID=1000
RUN useradd --create-home --uid ${APP_UID} diffplane \
    && chown -R diffplane:diffplane /app \
    && mkdir -p /anchors && chown diffplane:diffplane /anchors
USER diffplane

EXPOSE 8080

# No --reload: that is a development file-watcher and has no place in an image
# that may be deployed as-is (the Helm chart does not override the command).
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
