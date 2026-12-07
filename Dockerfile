FROM python:3.13-slim-trixie AS dependencies

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git libmagic1t64 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
# The deployed app retains its MySQL driver. The Docker app uses PostgreSQL.
RUN sed '/^mysqlclient==/d' /tmp/requirements.txt > /tmp/requirements-docker.txt \
    && pip install --no-cache-dir -r /tmp/requirements-docker.txt 'psycopg[binary]==3.2.12'

FROM dependencies AS production
RUN pip install --no-cache-dir 'gunicorn==27.0.1'
COPY . /app
RUN chmod -R a+rX /app
ARG WEBNEXUS_RELEASE_SHA
LABEL org.opencontainers.image.revision=$WEBNEXUS_RELEASE_SHA
ENV DJANGO_SETTINGS_MODULE=thejoshproject.settings_production \
    MPLCONFIGDIR=/tmp/webnexus-matplotlib \
    GUNICORN_CMD_ARGS="--workers 1 --threads 4"
USER 10001:10001
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "thejoshproject.wsgi:application"]

FROM postgres:17-alpine AS production-db
COPY --chmod=0555 scripts/init-production-postgres.sh /docker-entrypoint-initdb.d/10-webnexus.sh

FROM dependencies AS development
COPY . /app
COPY scripts/docker-entrypoint.sh /usr/local/bin/webnexus-entrypoint

ENTRYPOINT ["/usr/local/bin/webnexus-entrypoint"]
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
