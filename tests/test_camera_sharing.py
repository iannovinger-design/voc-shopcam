import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from shopcam import web
from shopcam.camera_sharing import CameraSharing
from shopcam.recorder import Recorder


ORIGIN = "http://shopcam.local"
PROXY = {"X-ShopCam-Origin": ORIGIN}
PRIMARY = "/camera/primary/"
SECONDARY = "/camera/secondary/"
SWITCH = "/api/system/camera-sharing"


class CameraSharingTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        local = root / "local-install"
        local.touch()
        self.feed = Mock()
        self.secondary = Mock()
        for feed, data in ((self.feed, b"usb-jpeg"), (self.secondary, b"network-jpeg")):
            feed.current.return_value = (SimpleNamespace(jpeg=data, sequence=1), None)
        self.enterContext(patch.multiple(
            web, LOCAL_INSTALL=local, SETUP=root / "setup", LOCAL_ACCOUNT=root / "account",
            MAINTENANCE=root / "maintenance", BACKUP_ACTIVE=root / "backup",
            TRANSPORT=root / "transport.json"))
        self.enterContext(patch.object(web, "request_admin", return_value={"accepted": True}))
        self.root = root
        self.recorder = Recorder(root, self.feed, "unused", secondary=self.secondary)
        self.addCleanup(self.recorder.owner.close)
        self.addCleanup(self.recorder.db.close)
        self.secondary_settings = SimpleNamespace(configured=lambda: True)
        self.app = web.create_app(self.recorder, secondary_settings=self.secondary_settings)
        self.client = self.app.test_client()
        self.browser = self.app.test_client()
        page = self.browser.get("/login", headers=PROXY).text
        csrf = page.split('name="shopcam-token" content="')[1].split('"')[0]
        response = self.browser.post("/api/login", json={"username": "test", "password": "fixture"},
                                     headers=PROXY | {"Origin": ORIGIN, "X-ShopCam-Token": csrf})
        self.assertEqual(response.status_code, 200)
        page = self.browser.get("/system", headers=PROXY).text
        self.csrf = page.split('name="shopcam-token" content="')[1].split('"')[0]
        self.assertIn("/camera/secondary/stream.mjpg", page)

    def set_sharing(self, enabled):
        reply = self.browser.post(SWITCH, json={"enabled": enabled},
                                  headers=PROXY | {"Origin": ORIGIN, "X-ShopCam-Token": self.csrf})
        self.assertEqual(reply.json, {"enabled": enabled})

    def test_public_jpeg_and_mjpeg_reuse_cached_bytes(self):
        for path, data in ((PRIMARY, b"usb-jpeg"), (SECONDARY, b"network-jpeg")):
            photo = self.client.get(path + "snapshot.jpg", headers=PROXY)
            self.assertEqual((photo.status_code, photo.mimetype, photo.data), (200, "image/jpeg", data))
            self.assertEqual(photo.headers["Cache-Control"], "no-store")
            stream = self.client.get(path + "stream.mjpg", headers=PROXY, buffered=False)
            with stream:
                self.assertIn("boundary=shopcam", stream.content_type)
                self.assertEqual(next(iter(stream.response)).split(b"\r\n\r\n")[1], data + b"\r\n")

    def test_admin_and_integration_stay_protected(self):
        for path in ("/api/status", "/api/preview.jpg", "/api/integration/preview.jpg",
                     "/api/system", "/api/snapshots", "/api/system/diagnostics"):
            self.assertEqual(self.client.get(path, headers=PROXY).status_code, 401, path)
        for path in (SWITCH, "/api/system/integrations", "/api/system/operation",
                     "/api/system/update-upload", "/api/integration/recordings/start"):
            self.assertEqual(self.client.post(path, json={"enabled": False}, headers=PROXY).status_code, 401, path)
        self.assertEqual(self.browser.post(SWITCH, json={"enabled": False}, headers=PROXY).status_code, 403)

    def test_disable_terminates_old_generation_and_persists(self):
        stream = self.client.get(PRIMARY + "stream.mjpg", headers=PROXY, buffered=False)
        with stream:
            next(iter(stream.response))
            self.set_sharing(False)
            self.assertEqual(self.client.get(PRIMARY + "snapshot.jpg", headers=PROXY).status_code, 404)
            self.assertEqual(self.client.get(PRIMARY + "stream.mjpg", headers=PROXY).status_code, 404)
            self.assertEqual(self.browser.get("/api/preview.jpg", headers=PROXY).status_code, 200)
            self.set_sharing(True)
            self.assertEqual(list(stream.response), [])
        self.assertEqual(self.client.get(PRIMARY + "snapshot.jpg", headers=PROXY).status_code, 200)
        self.set_sharing(False)
        self.recorder.owner.close()
        restarted = Recorder(self.root, self.feed, "unused", secondary=self.secondary)
        self.addCleanup(restarted.owner.close)
        self.addCleanup(restarted.db.close)
        client = web.create_app(restarted).test_client()
        self.assertEqual(client.get(PRIMARY + "snapshot.jpg", headers=PROXY).status_code, 404)

    def test_viewer_limit_preserves_admin_and_releases_slots(self):
        with self.client.get(PRIMARY + "stream.mjpg", headers=PROXY, buffered=False):
            with self.client.get(SECONDARY + "stream.mjpg", headers=PROXY, buffered=False):
                self.assertEqual(self.client.get(PRIMARY + "stream.mjpg", headers=PROXY).status_code, 503)
                self.assertEqual(self.client.head(PRIMARY + "stream.mjpg", headers=PROXY).status_code, 200)
                self.assertEqual(self.browser.get("/system", headers=PROXY).status_code, 200)
        with self.client.get(PRIMARY + "stream.mjpg", headers=PROXY, buffered=False) as stream:
            self.assertEqual(stream.status_code, 200)

    def test_inactive_slot_stale_frame_and_setup(self):
        self.secondary_settings.configured = lambda: False
        self.assertEqual(self.client.get(SECONDARY + "snapshot.jpg", headers=PROXY).status_code, 404)
        self.assertEqual(self.client.get(PRIMARY + "snapshot.jpg").status_code, 404)
        self.feed.current.return_value = (None, "Stale")
        self.assertEqual(self.client.get(PRIMARY + "snapshot.jpg", headers=PROXY).status_code, 503)
        self.assertEqual(self.client.get(PRIMARY + "stream.mjpg", headers=PROXY).status_code, 503)
        web.SETUP.touch()
        self.assertEqual(self.client.get(PRIMARY + "snapshot.jpg", headers=PROXY).status_code, 404)

    def test_shared_byte_budget_refills(self):
        with patch("shopcam.camera_sharing.time.monotonic", return_value=10) as clock:
            sharing = CameraSharing(True)
            self.assertTrue(sharing.spend(sharing.closed, sharing.BYTES_PER_SECOND))
            self.assertFalse(sharing.spend(sharing.closed, 1))
            clock.return_value = 10.5
            self.assertTrue(sharing.spend(sharing.closed, sharing.BYTES_PER_SECOND // 2))
            self.assertFalse(sharing.spend(sharing.closed, 1))


if __name__ == "__main__":
    unittest.main()