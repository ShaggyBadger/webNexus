FROM python:3.13-slim-trixie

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

COPY . /app
COPY scripts/docker-entrypoint.sh /usr/local/bin/webnexus-entrypoint

ENTRYPOINT ["/usr/local/bin/webnexus-entrypoint"]
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
