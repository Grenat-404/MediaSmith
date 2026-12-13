ARG PYTHON_IMAGE=python:3.13-slim-trixie
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MEDIASMITH_DATA=/data HOME=/tmp
WORKDIR /app

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ffmpeg gettext ca-certificates libseccomp2 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 mediasmith \
    && useradd --system --uid 10001 --gid 10001 --home-dir /tmp --shell /usr/sbin/nologin mediasmith \
    && install -d -m 0700 -o 10001 -g 10001 /data \
    && install -d -m 0755 -o 10001 -g 10001 /app/staticfiles

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY manage.py .
COPY mediasmith ./mediasmith
RUN cd /app/mediasmith && django-admin compilemessages
RUN chmod 755 /app/mediasmith/production-deno
USER 10001:10001
RUN SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(64))')" python manage.py collectstatic --noinput

ENV MEDIASMITH_PRODUCTION=1
EXPOSE 8000
CMD ["gunicorn", "--config", "python:mediasmith.gunicorn_conf", "mediasmith.wsgi:application"]
