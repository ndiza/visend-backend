# syntax=docker/dockerfile:1
# Image du backend VISEND. Cibles : `dev` (tests, développement) et `prod` (par défaut).

FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore
RUN groupadd --system app && useradd --system --gid app --home-dir /app app
WORKDIR /app
COPY requirements/ requirements/
RUN pip install -r requirements/base.txt

FROM base AS dev
RUN pip install -r requirements/dev.txt
COPY --chown=app:app . .
USER app
EXPOSE 8000
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

FROM base AS prod
COPY --chown=app:app . .
# Valeurs factices réservées à la collecte des fichiers statiques au build (aucun secret).
RUN DJANGO_SETTINGS_MODULE=config.settings.production \
    DJANGO_SECRET_KEY=build-only-placeholder \
    DATABASE_URL=postgres://build:build@localhost:5432/build \
    python manage.py collectstatic --noinput \
    && mkdir -p /app/media /app/private_media && chown app:app /app/media /app/private_media \
    && chmod 700 /app/private_media
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"
# --no-control-socket : gunicorn 27 ouvre par défaut un socket de contrôle dans
# $HOME/.gunicorn (ici /app/.gunicorn), mais /app n'est pas inscriptible par l'utilisateur non
# root « app » -> « [ERROR] Control server error: [Errno 13] Permission denied ». Ce socket de
# contrôle n'est pas utilisé ici : désactivé (vérifié avec `gunicorn --help`, gunicorn==27.0.1).
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--access-logfile", "-", "--no-control-socket"]
