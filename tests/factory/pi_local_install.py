"""ARM64 image acceptance against a real Caddy and recorder in an isolated namespace."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import http.cookiejar
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request, build_opener
from unittest.mock import patch

from werkzeug.serving import WSGIRequestHandler, make_server

from shopcam import web
from shopcam.camera import CameraFeed, SyntheticCamera
from shopcam.camera_settings import CameraSettings
from shopcam.recorder import Recorder

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "appliance/admin"))
sys.path.insert(0, str(root / "image"))
import gateway_fixture
import local_access


class Quiet(WSGIRequestHandler):
    def log_request(self, *_):
        pass


def trial(area):
    account = area / "account.json"
    factory = area / "factory"
    transport = area / "transport.json"
    marker = area / "local-install"
    factory.touch()
    marker.touch()
    lock = Lock()
    origin = "http://10.77.0.1"
    secure_origin = "https://10.77.0.1"
    config = area / "Caddyfile"
    endpoints = area / "lan-endpoints.caddy"
    gateway_log = area / "caddy.log"
    ffmpeg = Path(os.environ["SHOPCAM_TEST_FFMPEG"])
    if not ffmpeg.is_file():
        raise RuntimeError(f"Isolated software renderer is missing: {ffmpeg}")
    base_config = (root / "image/Caddyfile.local").read_text().replace(
        "import /etc/voc-shopcam/lan-endpoints.caddy", f"import {endpoints}")
    networks = [{"ifname": "fixture", "addr_info": [{"local": "10.77.0.1", "prefixlen": 24}]}]

    def configure(mode):
        with patch.object(Path, "exists", return_value=True):
            sites = gateway_fixture.local_sites("shopcam-test", networks, mode)
        endpoints.write_text(sites)
        config.write_text(base_config)

    def start_gateway():
        env = {**os.environ, "XDG_DATA_HOME": str(area), "XDG_CONFIG_HOME": str(area)}
        with gateway_log.open("ab") as log:
            return subprocess.Popen(["/usr/bin/caddy", "run", "--config", str(config), "--adapter", "caddyfile"],
                                    env=env, stdout=log, stderr=subprocess.STDOUT)

    def admin(action, **fields):
        with lock:
            if action == "claim":
                return local_access.claim(fields)
            if action == "login":
                return local_access.login(fields)
            if action in ("enable_https", "confirm_https"):
                return {"accepted": True}
            if action == "ssh_status":
                return {"username": None}
            raise AssertionError(action)

    def browser(context=None):
        handlers = [ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar())]
        if context:
            handlers.append(HTTPSHandler(context=context))
        return build_opener(*handlers)

    def get(client, path, base=origin):
        return client.open(Request(base + path, headers={"Accept": "text/html" if "/" == path else "*/*"}), timeout=4)

    def csrf(client, path, base=origin):
        with get(client, path, base) as response:
            return re.search(rb'name="shopcam-token" content="([^"]+)"', response.read())[1].decode()

    def post(client, path, fields, token, base=origin, supplied_origin=None):
        req = Request(base + path, data=json.dumps(fields).encode(), headers={
            "Content-Type": "application/json", "Origin": supplied_origin or base, "X-ShopCam-Token": token})
        try:
            with client.open(req, timeout=8) as response:
                data = response.read()
                return response.status, json.loads(data) if data else None
        except HTTPError as error:
            return error.code, None

    def unavailable(client, path, expected, base=origin):
        try:
            get(client, path, base)
        except HTTPError as error:
            assert error.code == expected, error.code
        else:
            raise AssertionError(path)

    def wait_url(client, path, base=origin):
        last_error = None
        for _ in range(50):
            if gateway.poll() is not None:
                raise AssertionError(f"Caddy stopped during startup with exit code {gateway.returncode}.")
            try:
                with get(client, path, base) as response:
                    return response.status
            except (OSError, URLError) as error:
                last_error = error
                sleep(0.2)
        raise AssertionError(f"{base}{path} did not become available: {last_error}")

    @contextlib.contextmanager
    def recorder_server():
        data = area / "data"
        settings = CameraSettings(data, synthetic=True)
        recorder = Recorder(data, CameraFeed(SyntheticCamera()), ffmpeg)
        recorder.start()
        server = make_server("127.0.0.1", 8765, web.create_app(recorder, settings),
                             threaded=True, request_handler=Quiet)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(f"Test recorder listening on {server.server_address}", flush=True)
        try:
            yield
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            recorder.close()

    with (patch.object(web, "LOCAL_INSTALL", marker), patch.object(web, "LOCAL_ACCOUNT", account),
          patch.object(web, "TRANSPORT", transport), patch.object(web, "SETUP", factory),
          patch.object(web, "request_admin", side_effect=admin),
          patch.object(local_access, "ACCOUNT", account), patch.object(local_access, "FACTORY", factory),
          patch.object(local_access, "SSH_IMAGE", root / "no-real-ssh-policy")):
        configure("http")
        gateway = start_gateway()
        try:
            with recorder_server():
                first, second = browser(), browser()
                assert wait_url(first, "/") == 200
                unavailable(first, "/api/status", 401)
                unavailable(first, "/api/camera", 401)
                unavailable(first, "/api/system", 401)
                unavailable(first, "/api/snapshots", 401)
                initial = [csrf(first, "/setup"), csrf(second, "/setup")]
                fields = {"username": "owner", "new": "abcdefgh", "confirmation": "abcdefgh"}
                assert post(first, "/api/setup/finish", fields, initial[0], supplied_origin="http://outside.local")[0] == 403
                with ThreadPoolExecutor() as parallel:
                    runs = [parallel.submit(post, client, "/api/setup/finish", fields, token)
                            for client, token in zip((first, second), initial)]
                    codes = [run.result()[0] for run in runs]
                assert codes.count(200) == 1 and any(code in (404, 409) for code in codes), codes
                owner = (first, second)[codes.index(200)]
                unavailable(browser(), "/setup", 404)
                token = csrf(owner, "/settings/camera")
                assert get(owner, "/api/system").status == 200
                profile = {"device": "synthetic", "format": "MJPEG", "width": 960, "height": 540,
                           "fps": 5, "rotation": 0, "horizontal": False, "vertical": False}
                assert post(owner, "/api/camera", profile, token)[0] == 204
                for _ in range(30):
                    if json.load(get(owner, "/api/status"))["camera"]["ready"]:
                        break
                    sleep(0.2)
                code, started = post(owner, "/api/recordings", {"name": "First take", "interval": 1, "fps": 24}, token)
                assert code == 201, code
                take = started["id"]
                assert post(owner, "/api/snapshots", {"name": "Frame during recording"}, "bad-token")[0] == 403
                code, still = post(owner, "/api/snapshots", {"name": "Frame during recording"}, token)
                assert code == 201, code
                still_id = still["id"]
                with get(owner, f"/snapshots/{still_id}/download") as response:
                    assert response.headers.get_content_type() == "image/jpeg"
                    assert "Frame during recording" in response.headers["Content-Disposition"]
                    assert response.read().startswith(b"\xff\xd8")
                assert post(owner, f"/api/snapshots/{still_id}/rename", {"name": "Saved frame"}, token)[0] == 204
                assert json.load(get(owner, "/api/storage"))["usage"]["snapshots"] > 0
                sleep(2)
                active = json.load(get(owner, "/api/status"))["active"]
                assert active["id"] == take and active["frames"] >= 2
                assert post(owner, f"/api/recordings/{take}/stop", {}, token)[0] == 204
                for _ in range(100):
                    clips = json.load(get(owner, "/api/status"))["recordings"]
                    if clips[0]["state"] == "ready":
                        break
                    sleep(0.2)
                assert clips[0]["state"] == "ready", clips[0]["state"]
                with get(owner, f"/recordings/{take}/video") as clip:
                    assert b"ftyp" in clip.read(32)
            with recorder_server():
                unavailable(owner, "/api/status", 401)
                new = browser()
                login = csrf(new, "/login")
                assert post(new, "/api/login", {"username": "owner", "password": "wrong"}, login)[0] == 409
                assert post(new, "/api/login", {"username": "owner", "password": "abcdefgh"}, login)[0] == 200
                assert json.load(get(new, "/api/status"))["recordings"][0]["id"] == take
                assert json.load(get(new, "/api/snapshots"))["items"][0]["name"] == "Saved frame"
                assert get(new, f"/snapshots/{still_id}/image").status == 200
                token = csrf(new, "/")
                assert post(new, f"/api/snapshots/{still_id}/delete", {}, token)[0] == 409
                assert post(new, f"/api/snapshots/{still_id}/delete", {"confirmed": True}, token)[0] == 204
                unavailable(new, f"/snapshots/{still_id}/image", 404)
                assert json.load(get(new, "/api/storage"))["usage"]["snapshots"] == 0
                unavailable(new, "/setup", 404)

                # Exercise both actual listeners with the same persistent account.
                gateway.terminate()
                gateway.wait(timeout=10)
                local_access.write_json(transport, {"mode": "pending", "until": 2**40}, 0o644)
                configure("pending")
                gateway = start_gateway()
                ca = area / "caddy/pki/authorities/local/root.crt"
                for _ in range(60):
                    if ca.is_file():
                        break
                    sleep(0.2)
                encrypted = browser(ssl.create_default_context(cafile=str(ca)))
                assert wait_url(encrypted, "/login", secure_origin) == 200
                assert get(new, "/api/system").status == 200
                secure_token = csrf(encrypted, "/login", secure_origin)
                assert post(encrypted, "/api/login", {"username": "owner", "password": "abcdefgh"},
                            secure_token, secure_origin)[0] == 200
                local_access.write_json(transport, {"mode": "https"}, 0o644)
                unavailable(new, "/api/system", 403)
                assert get(encrypted, "/api/system", secure_origin).status == 200
        except Exception:
            if gateway_log.exists():
                print(gateway_log.read_text(errors="replace"), file=sys.stderr, flush=True)
            raise
        finally:
            gateway.terminate()
            gateway.wait(timeout=10)


if __name__ == "__main__":
    assert sys.argv[1] != os.readlink("/proc/self/ns/net")
    subprocess.run(["/usr/sbin/ip", "addr", "add", "10.77.0.1/24", "dev", "lo"], check=True)
    with TemporaryDirectory(prefix="shopcam-local-") as directory:
        trial(Path(directory))
    print("ARM64: fresh enrollment, login, camera, concurrent snapshot and MP4, restart persistence, verified HTTPS.")
