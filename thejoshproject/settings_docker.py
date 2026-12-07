import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .settings import *  # noqa: F403

SECRET_KEY = os.environ["WEBNEXUS_SECRET_KEY"]
DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
SECURE_PROXY_SSL_HEADER = None
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["WEBNEXUS_DB_NAME"],
        "USER": os.environ["POSTGRES_USER"],
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "HOST": "db",
        "PORT": "5432",
    }
}

MEDIA_ROOT = Path(os.environ["WEBNEXUS_MEDIA_ROOT"])
DEPLOYED_STATIC = MEDIA_ROOT.parent / "static"
if DEPLOYED_STATIC.is_dir():
    STATICFILES_DIRS = [*STATICFILES_DIRS, DEPLOYED_STATIC]  # noqa: F405
ROOT_URLCONF = "thejoshproject.urls_docker"

if "test" in sys.argv:
    _test_media = TemporaryDirectory(prefix="webnexus-test-media-")
    MEDIA_ROOT = Path(_test_media.name)

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
STRIPE_BINDER_PAYMENT_LINK_URL = ""
