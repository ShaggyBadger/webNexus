import json
import os
import subprocess
import sys
from unittest.mock import patch

from django.conf import settings
from django.test import RequestFactory, SimpleTestCase, override_settings

from thejoshproject.views import health_check


class ProductionSettingsTests(SimpleTestCase):
    def run_settings_check(self, checks, **overrides):
        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "thejoshproject.settings_production",
            "DJANGO_DEBUG": "True",
            "DJANGO_SECRET_KEY": "synthetic-test-secret",
            "WEBNEXUS_ALLOWED_HOSTS": "release.example.test",
            "WEBNEXUS_DB_HOST": "db",
            "WEBNEXUS_DB_NAME": "webnexus_test",
            "WEBNEXUS_DB_USER": "webnexus",
            "WEBNEXUS_DB_PASSWORD": "synthetic-test-password",
            "WEBNEXUS_REHEARSAL": "0",
            "STRIPE_BINDER_PAYMENT_LINK_URL": "https://buy.stripe.com/test_example",
            **overrides,
        }
        return subprocess.run(
            [sys.executable, "-c", f"from django.conf import settings\n{checks}"],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_production_keeps_proxy_security_and_integrations(self):
        result = self.run_settings_check(
            """
assert not settings.DEBUG
assert settings.ALLOWED_HOSTS == ["release.example.test", "localhost"]
assert settings.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
assert settings.SECURE_SSL_REDIRECT and settings.SESSION_COOKIE_SECURE
assert settings.CSRF_COOKIE_SECURE
assert settings.DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql"
assert settings.DATABASES["default"]["HOST"] == "db"
assert settings.ROOT_URLCONF == "thejoshproject.urls_docker"
assert settings.EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend"
assert settings.STRIPE_BINDER_PAYMENT_LINK_URL
"""
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rehearsal_disables_live_integrations(self):
        result = self.run_settings_check(
            """
assert settings.EMAIL_BACKEND == "django.core.mail.backends.dummy.EmailBackend"
assert not settings.STRIPE_BINDER_PAYMENT_LINK_URL
""",
            WEBNEXUS_REHEARSAL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wildcard_host_is_rejected(self):
        result = self.run_settings_check(
            "assert settings.ALLOWED_HOSTS", WEBNEXUS_ALLOWED_HOSTS="*"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WEBNEXUS_ALLOWED_HOSTS must list explicit hosts", result.stderr)


class ProductionHealthTests(SimpleTestCase):
    @override_settings(DEBUG=False)
    def test_database_failure_is_unavailable_without_client_error_details(self):
        request = RequestFactory().get("/system/health/")
        with (
            patch("thejoshproject.views.connection") as database,
            self.assertLogs("django.server", level="ERROR"),
        ):
            database.cursor.side_effect = RuntimeError("private database error")
            response = health_check(request)

        self.assertEqual(response.status_code, 503)
        data = json.loads(response.content)
        self.assertEqual(data["db_status"], "ERROR")
        self.assertNotIn("error_details", data)
        self.assertNotIn(b"private database error", response.content)
