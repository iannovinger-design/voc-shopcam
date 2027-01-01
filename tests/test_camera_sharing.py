from http.client import HTTPConnection
from itertools import count
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from shopcam import web
from shopcam.camera import Frame
from shopcam.camera_sharing import CameraSharing, CameraStreamChannel, create_camera_server
from waitress import wasyncore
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
                refused = self.client.get(PRIMARY + "stream.mjpg", headers=PROXY)
                self.assertEqual(refused.status_code, 503)
                self.assertIn(b"Both live stream slots are in use.", refused.data)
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
        unavailable = self.client.get(PRIMARY + "stream.mjpg", headers=PROXY)
        self.assertEqual(unavailable.status_code, 503)
        self.assertNotIn(b"Both live stream slots are in use.", unavailable.data)
        web.SETUP.touch()
        self.assertEqual(self.client.get(PRIMARY + "snapshot.jpg", headers=PROXY).status_code, 404)

    def test_stalled_socket_releases_slot_during_linked_recording(self):
        self.check_stalled_viewer()

    @unittest.skipUnless(os.environ.get("SHOPCAM_TEST_CADDY"), "Needs the appliance Caddy binary")
    def test_stalled_viewer_through_appliance_proxy(self):
        self.check_stalled_viewer(os.environ["SHOPCAM_TEST_CADDY"])

    def check_stalled_viewer(self, caddy=None):
        if not caddy:
            self.enterContext(patch.object(CameraStreamChannel, "WRITE_STALL_SECONDS", 1))
        self.enterContext(patch.object(CameraSharing, "FRAME_INTERVAL", 0.03))
        self.enterContext(patch.object(self.recorder, "_make_placeholder", return_value=b"fixture"))
        payload = b"x" * (128 * 1024)
        for feed in (self.feed, self.secondary):
            sequence = count()
            feed.current.side_effect = lambda sequence=sequence: (
                Frame(payload, next(sequence), time.monotonic()), None)
            feed.frame_for_slot.side_effect = lambda target, *_: (
                Frame(b"fixture", 1, time.monotonic(), target))

        self.recorder.start()
        self.addCleanup(self.recorder.close)
        self.enterContext(patch.object(self.recorder, "_render", return_value=1024))
        take = self.recorder.start_linked("Socket fixture", 1, 15)
        server = create_camera_server(self.app, host="127.0.0.1", port=0, threads=6,
                                      outbuf_high_watermark=128 * 1024)
        worker = threading.Thread(target=server.run, daemon=True)
        worker.start()

        def stop_server():
            server.trigger.pull_trigger(lambda: wasyncore.close_all(server._map))
            worker.join(5)
            server.task_dispatcher.shutdown()

        self.addCleanup(stop_server)
        address = ("127.0.0.1", int(server.effective_port))
        if caddy:
            fixture = Path(self.enterContext(tempfile.TemporaryDirectory()))
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                proxy_port = reservation.getsockname()[1]
            snippet = Path(__file__).resolve().parents[1] / "appliance/shopcam-maintenance.caddy"
            proxy = snippet.read_text().replace("127.0.0.1:8765", f"127.0.0.1:{address[1]}")
            config = fixture / "Caddyfile"
            config.write_text("{\n  admin off\n}\n"
                              f"http://127.0.0.1:{proxy_port} {{\n  route {{\n"
                              f"{proxy}\n  }}\n}}\n")
            log = self.enterContext((fixture / "caddy.log").open("w+"))
            process = subprocess.Popen([caddy, "run", "--config", str(config)],
                                       stdout=log, stderr=subprocess.STDOUT)

            def stop_proxy():
                process.terminate()
                process.wait(timeout=5)

            self.addCleanup(stop_proxy)
            address = ("127.0.0.1", proxy_port)
            deadline = time.monotonic() + 5
            while True:
                try:
                    with socket.create_connection(address, timeout=0.2):
                        break
                except OSError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        log.seek(0)
                        self.fail(log.read())
                    time.sleep(0.05)
        headers = PROXY | {"Host": "127.0.0.1"}

        def get(path):
            connection = HTTPConnection(*address, timeout=5)
            self.addCleanup(connection.close)
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            self.addCleanup(response.close)
            return response

        healthy = get(SECONDARY + "stream.mjpg")
        self.assertEqual(healthy.status, 200)
        observed = []
        stop_reading = threading.Event()

        def read_healthy():
            while not stop_reading.is_set():
                data = healthy.read(65536)
                if not data:
                    break
                observed.append(data.count(b"--shopcam"))

        reader = threading.Thread(target=read_healthy, daemon=True)
        reader.start()
        self.addCleanup(reader.join, 5)
        self.addCleanup(stop_reading.set)

        with socket.socket() as stalled:
            stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            stalled.settimeout(5)
            stalled.connect(address)
            stalled.sendall((f"GET {PRIMARY}stream.mjpg HTTP/1.1\r\n"
                             f"Host: 127.0.0.1\r\nX-ShopCam-Origin: {ORIGIN}\r\n\r\n").encode())
            self.assertIn(b"200 OK", stalled.recv(256))
            limited = get(PRIMARY + "stream.mjpg")
            self.assertEqual(limited.status, 503)
            limited.read()

            deadline = time.monotonic() + 35
            while True:
                replacement = get(PRIMARY + "stream.mjpg")
                if replacement.status == 200:
                    break
                self.assertEqual(replacement.status, 503)
                replacement.read()
                replacement.close()
                self.assertLess(time.monotonic(), deadline, "stalled viewer retained its slot")
                time.sleep(0.1)
            self.assertIn(b"--shopcam", replacement.read(256))
            replacement.close()
            before = sum(observed)
            while sum(observed) <= before:
                self.assertLess(time.monotonic(), deadline, "healthy viewer did not keep streaming")
                time.sleep(0.05)
            self.assertTrue(reader.is_alive())
            with self.recorder.lock:
                previous_slot = self.recorder.linked["slot"]
            while True:
                with self.recorder.lock:
                    self.assertEqual(self.recorder.linked["id"], take)
                    if self.recorder.linked["slot"] > previous_slot:
                        break
                self.assertLess(time.monotonic(), deadline, "linked recording stopped advancing")
                time.sleep(0.05)
            with self.recorder.lock:
                rows = self.recorder.db.execute(
                    "SELECT frames, missing_slots FROM recordings WHERE session_id=?", (take,)).fetchall()
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertGreater(row["frames"], 0)
                self.assertEqual(row["missing_slots"], 0)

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