import os

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F403


def required_env(name):
    value = os.environ.get(name)
    if not value or not value.strip():
        raise ImproperlyConfigured(f"{name} is required for production.")
    return value


SECRET_KEY = required_env("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = [
    host.strip()
    for host in required_env("WEBNEXUS_ALLOWED_HOSTS").split(",")
    if host.strip()
]
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured("WEBNEXUS_ALLOWED_HOSTS must list explicit hosts.")
ALLOWED_HOSTS.append("localhost")  # Internal container health check.
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("WEBNEXUS_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": required_env("WEBNEXUS_DB_NAME"),
        "USER": required_env("WEBNEXUS_DB_USER"),
        "PASSWORD": required_env("WEBNEXUS_DB_PASSWORD"),
        "HOST": os.environ.get("WEBNEXUS_DB_HOST", "db"),
        "PORT": "5432",
    }
}

ROOT_URLCONF = "thejoshproject.urls_docker"
legacy_static = BASE_DIR / "legacy-static"  # noqa: F405
if legacy_static.is_dir():
    STATICFILES_DIRS = [*STATICFILES_DIRS, legacy_static]  # noqa: F405

if os.environ.get("WEBNEXUS_REHEARSAL") == "1":
    EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    STRIPE_BINDER_PAYMENT_LINK_URL = ""
