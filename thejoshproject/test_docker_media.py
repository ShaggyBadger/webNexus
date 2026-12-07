from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings

from siteintel.models import USTPermit
from tankgauge.models import Store


@override_settings(ROOT_URLCONF="thejoshproject.urls_docker")
class DockerMediaTests(TransactionTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        settings = override_settings(MEDIA_ROOT=root)
        settings.enable()
        self.addCleanup(settings.disable)

        self.ticket_path = "veeder/2026/STORE_1/ticket.png"
        ticket_file = root / self.ticket_path
        ticket_file.parent.mkdir(parents=True)
        ticket_file.write_bytes(b"test ticket")

        self.permit_path = "ust_permits/permit.png"
        permit_file = root / self.permit_path
        permit_file.parent.mkdir()
        permit_file.write_bytes(b"test permit")
        store = Store.objects.create(store_num=1, store_name="Test Store")
        USTPermit.objects.create(
            store=store, expiration_date=date(2030, 1, 1), permit_image=self.permit_path
        )

        private_file = root / "documents" / "private.pdf"
        private_file.parent.mkdir()
        private_file.write_bytes(b"test private document")
        disguised_path = "ust_permits/disguised.png"
        (root / disguised_path).symlink_to(private_file)
        USTPermit.objects.create(
            store=store,
            is_active=False,
            expiration_date=date(2029, 1, 1),
            permit_image=disguised_path,
        )

        users = get_user_model().objects
        self.staff = users.create_user(username="test-staff", is_staff=True)
        self.reader = users.create_user(username="test-reader")

    def test_permit_images_require_authentication(self):
        url = f"/media/{self.permit_path}"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.reader)
        response = self.client.get(url)
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"test permit")

    def test_retired_veeder_images_are_not_served(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(f"/media/{self.ticket_path}").status_code, 404)

    def test_private_documents_cannot_be_served_as_direct_media(self):
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.get("/media/documents/private.pdf").status_code, 404
        )
        self.assertEqual(
            self.client.get("/media/ust_permits/disguised.png").status_code,
            404,
        )
