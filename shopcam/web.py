import argparse
import hashlib
import hmac
from io import BytesIO
import logging
import re
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import sqlite3
import threading
import time

from flask import Flask, Response, abort, g, jsonify, make_response, redirect, render_template, request, send_file
from waitress import serve

from .camera import CameraFeed, SyntheticCamera, UstreamerCamera
from .camera_settings import CameraSettings, SECONDARY_DIR, SECONDARY_HEALTH, read_json
from .camera_sharing import CameraSharing, ViewerLimitReached, create_camera_server
from .local_sessions import Sessions
from .network_mjpeg import CameraSource
from .recorder import FPS, INTERVALS, PLAYBACK_RATES, OperationError, Recorder
from .release_info import release_info
from .snapshots import snapshot_name
from .system_admin import BACKUP_ACTIVE, MAINTENANCE, STATE, SystemStatus, request_admin

SETUP = Path("/opt/voc-shopcam/first-setup-required")
LOCAL_INSTALL = Path("/opt/voc-shopcam/local-install")
LOCAL_ACCOUNT = STATE.with_name("local-account.json")
TRANSPORT = STATE.with_name("transport.json")
SETUP_ENDPOINTS = {"setup_page", "setup_action", "static", "ca_download", "system_status", "status",
                   "preview", "camera_config", "apply_camera", "start_capture", "stop_capture", "video"}
MAX_UPDATE_BUNDLE = 256 * 1024 * 1024 + 32768


def maintenance_in_progress():
    return MAINTENANCE.is_file() or BACKUP_ACTIVE.is_file()


def create_app(recorder, camera_settings=None, public_ca=None, *, secondary_settings=None):
    camera_configs = {"primary": camera_settings, "secondary": secondary_settings}

    def camera_id():
        lane = request.args.get("camera", "primary")
        if lane not in recorder.cameras:
            abort(404)
        return lane

    def dual_available():
        if secondary_settings is None:
            return False
        return secondary_settings.configured() or len(read_json(recorder.root / "camera-inventory.json", [])) >= 2
    app = Flask(__name__)
    app.config.update(TRUSTED_HOSTS=["127.0.0.1", "localhost"], MAX_CONTENT_LENGTH=8192)
    token = secrets.token_urlsafe(32)
    release = release_info()
    system = SystemStatus(release["version"])
    sessions = Sessions()
    upload_lock = threading.Lock()
    sharing = CameraSharing(recorder.settings.get("camera_sharing", True))

    def enrollment_open():
        return SETUP.is_file() and not os.path.lexists(LOCAL_ACCOUNT)

    def transport():
        try:
            data = json.loads(TRANSPORT.read_text())
        except FileNotFoundError:
            return "http"
        if data["mode"] == "pending" and data["until"] < time.time():
            return "http"
        return data["mode"]

    def page_token():
        return g.session["csrf"] if LOCAL_INSTALL.is_file() and getattr(g, "session", None) else token

    def set_session(response, authenticated=False):
        identifier, g.session = sessions.start(g.secure, authenticated, g.identifier)
        if not identifier:
            abort(503)
        response.set_cookie(g.cookie, identifier, httponly=True, samesite="Strict", secure=g.secure)
        return response

    def integration_access():
        return recorder.db.execute(
            "SELECT token_hash, recording_control FROM integration_access WHERE id = 1"
        ).fetchone()

    def integration_gate():
        origin = request.headers.get("X-ShopCam-Origin", "")
        secure = origin.startswith("https://")
        mode = transport()
        if (not LOCAL_INSTALL.is_file() or enrollment_open()
                or not origin.startswith(("http://", "https://"))
                or (secure and mode == "http") or (not secure and mode == "https")):
            abort(403)
        authorization = request.headers.get("Authorization", "")
        match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_-]{43})", authorization)
        with recorder.lock:
            access = integration_access()
            if match and access and hmac.compare_digest(
                    access["token_hash"], hashlib.sha256(match[1].encode("ascii")).hexdigest()):
                g.integration = access
                return None
        return jsonify(error="A valid ShopCam integration token is required."), 401, {
            "WWW-Authenticate": 'Bearer realm="ShopCam Integrations"'
        }

    def session_gate():
        origin = request.headers.get("X-ShopCam-Origin", "")
        # The recorder listens on loopback. Caddy always sets the origin on LAN requests.
        if not origin:
            if request.method == "GET" and request.endpoint in ("status", "preview"):
                return None
            abort(403)
        g.secure = origin.startswith("https://")
        mode = transport()
        if (g.secure and mode == "http") or (not g.secure and mode == "https"):
            abort(403)
        g.cookie = "__Host-ShopCam" if g.secure else "ShopCamLocal"
        g.identifier = request.cookies.get(g.cookie)
        g.session = sessions.get(g.identifier, g.secure)
        public = {"static", "local_login", "local_login_action", "setup_page", "setup_action"}
        if request.endpoint not in public and not (g.session and g.session["authenticated"]):
            if (request.method == "GET" and not request.path.startswith("/api/")
                    and request.accept_mimetypes.accept_html):
                return redirect("/setup" if enrollment_open() else "/login")
            return jsonify(error="Sign in to ShopCam."), 401
        if request.method == "POST":
            if (request.headers.get("Origin") != origin or not g.session or not hmac.compare_digest(
                    g.session["csrf"].encode("ascii"), request.headers.get("X-ShopCam-Token", "").encode("utf-8"))):
                return jsonify(error="Reload ShopCam before making this change."), 403
        return None

    @app.context_processor
    def show_release():
        return {"release": release, "local_install": LOCAL_INSTALL.is_file()}

    @app.before_request
    def protect_writes():
        if request.endpoint in ("shared_snapshot", "shared_stream") and request.method in ("GET", "HEAD"):
            origin = request.headers.get("X-ShopCam-Origin", "")
            if not LOCAL_INSTALL.is_file() or SETUP.is_file() or not origin:
                abort(404)
            mode = transport()
            if (origin.startswith("https://") and mode == "http"
                    or origin.startswith("http://") and mode == "https"):
                abort(403)
            return None
        if (request.endpoint, request.method) in (
                ("integration_status", "GET"), ("integration_preview", "GET"),
                ("integration_start", "POST"), ("integration_stop", "POST")):
            # The exact integration handlers authorize under the recorder lock.
            return None
        local = LOCAL_INSTALL.is_file()
        if local:
            blocked = session_gate()
            if blocked is not None:
                return blocked
        elif SETUP.is_file() and request.endpoint not in SETUP_ENDPOINTS:
            if request.method == "GET" and request.accept_mimetypes.accept_html:
                return redirect("/setup")
            abort(403)
        if not local and request.method == "POST" and not hmac.compare_digest(
                token.encode("ascii"), request.headers.get("X-ShopCam-Token", "").encode("utf-8")):
            return jsonify(error="Reload ShopCam before making this change."), 403
        if request.method == "POST" and request.endpoint not in (
                "admin_action", "setup_action", "local_login_action", "local_logout") and maintenance_in_progress():
            raise OperationError("ShopCam is undergoing maintenance.")

    @app.after_request
    def protect_content(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(OperationError)
    def operation_error(error):
        return jsonify(error=str(error)), 409

    @app.get("/")
    def dashboard():
        return render_template("dashboard.html", token=page_token(), intervals=INTERVALS, rates=PLAYBACK_RATES)

    @app.get("/settings/<page>")
    def settings_page(page):
        if page not in ("camera", "storage", "onboarding"):
            abort(404)
        fingerprint = None
        if page == "onboarding" and public_ca and public_ca.is_file():
            fingerprint = hashlib.sha256(public_ca.read_bytes()).hexdigest()
        return render_template("settings.html", token=page_token(), page=page, fingerprint=fingerprint,
                               camera_id=camera_id() if page == "camera" else "primary",
                               dual_available=dual_available(), second_slot=secondary_settings is not None)

    @app.get("/system")
    def system_page():
        with recorder.lock:
            access = integration_access()
        return render_template("system.html", token=page_token(), integration_enabled=access is not None,
                               integration_control=bool(access and access["recording_control"]),
                               camera_sharing=sharing.enabled,
                               shared_lanes=[lane for lane in recorder.cameras if lane == "primary"
                                             or (secondary_settings and secondary_settings.configured())],
                               transport=transport() if LOCAL_INSTALL.is_file() else "")

    @app.get("/api/integration/status")
    def integration_status():
        with recorder.lock:
            blocked = integration_gate()
            if blocked is not None:
                return blocked
            cameras = {
                lane: {"ready": camera.current()[0] is not None, "active": lane in recorder.active_cameras}
                for lane, camera in recorder.cameras.items()
            }
            return jsonify(cameras=cameras, dual_available=dual_available(),
                           linked_active=bool(recorder.linked),
                           recording_control=bool(g.integration["recording_control"]))

    def integration_control_gate():
        blocked = integration_gate()
        if blocked is not None:
            return blocked
        if not g.integration["recording_control"]:
            return jsonify(error="Integration recording control is disabled."), 403
        if maintenance_in_progress():
            raise OperationError("ShopCam is undergoing maintenance.")
        return None

    @app.post("/api/integration/recordings/start")
    def integration_start():
        with recorder.lock:
            blocked = integration_control_gate()
            if blocked is not None:
                return blocked
            target = payload().get("target")
            if target not in ("primary", "secondary", "linked"):
                abort(400)
            lanes = ("primary", "secondary") if target == "linked" else (target,)
            if any(lane not in recorder.cameras for lane in lanes):
                raise OperationError("Choose an available camera.")
            if any(camera_configs[lane] and camera_configs[lane].pending() for lane in lanes):
                raise OperationError("Wait for camera configuration to finish.")
            name = "PiLight recording"
            interval, fps = recorder.settings["interval"], recorder.settings["fps"]
            if target == "linked":
                identifier = recorder.start_linked(name, interval, fps)
                active = recorder.linked
            else:
                identifier = recorder.start_capture(name, interval, fps, target)
                active = recorder.active_cameras[target]
            active["integration_owner"] = g.integration["token_hash"]
            return jsonify(id=identifier), 201

    @app.post("/api/integration/recordings/stop")
    def integration_stop():
        with recorder.lock:
            blocked = integration_control_gate()
            if blocked is not None:
                return blocked
            data = payload()
            target, identifier = data.get("target"), data.get("id")
            if target not in ("primary", "secondary", "linked") or not isinstance(identifier, str) or not re.fullmatch(
                    r"[0-9a-f]{32}", identifier):
                abort(400)
            active = recorder.linked if target == "linked" else recorder.active_cameras.get(target)
            if (not active or active["id"] != identifier
                    or active.get("integration_owner") != g.integration["token_hash"]):
                raise OperationError("That integration recording is no longer active or owned by this token.")
            if target == "linked":
                recorder.stop_linked(identifier)
            else:
                recorder.stop_capture(identifier)
            return "", 204

    @app.post("/api/system/integrations")
    def manage_integration():
        if not LOCAL_INSTALL.is_file():
            abort(404)
        data = payload()
        action = data.get("action")
        control = data.get("recording_control", False)
        if action not in ("generate", "revoke", "scope") or type(control) is not bool:
            abort(400)
        with recorder.lock, recorder.db:
            existing = integration_access()
            if control and not (existing and existing["recording_control"]):
                raise OperationError("New PiLight integration tokens are preview-only.")
            if action == "revoke":
                recorder.db.execute("DELETE FROM integration_access WHERE id = 1")
                return jsonify(enabled=False)
            if action == "scope":
                if existing is None:
                    raise OperationError("Enable integration access first.")
                recorder.db.execute("UPDATE integration_access SET recording_control = ? WHERE id = 1", (control,))
                return jsonify(enabled=True, recording_control=control)
            secret = secrets.token_urlsafe(32)
            digest = hashlib.sha256(secret.encode("ascii")).hexdigest()
            recorder.db.execute(
                "INSERT OR REPLACE INTO integration_access (id, token_hash, recording_control) VALUES (1, ?, ?)",
                (digest, control))
            return jsonify(enabled=True, token=secret, recording_control=control)

    @app.get("/system/network")
    def network_page():
        if not LOCAL_INSTALL.is_file():
            abort(404)
        countries = []
        try:
            for line in Path("/usr/share/zoneinfo/iso3166.tab").read_text(encoding="utf-8").splitlines():
                if line and not line.startswith("#"):
                    countries.append(line.split("\t", 1))
        except OSError:
            pass
        return render_template("network.html", token=page_token(), countries=sorted(countries, key=lambda item: item[1]),
                               encrypted=g.secure)

    @app.get("/api/system/network")
    def network_status():
        if not LOCAL_INSTALL.is_file():
            abort(404)
        return admin_request("network_status", {})

    @app.get("/api/system/network/<uuid:profile_id>")
    def network_profile(profile_id):
        if not LOCAL_INSTALL.is_file():
            abort(404)
        return admin_request("network_profile", {"uuid": str(profile_id)})

    @app.post("/api/system/network")
    def network_action():
        if not LOCAL_INSTALL.is_file():
            abort(404)
        fields = payload().copy()
        action = fields.pop("action", "")
        expected = {
            "scan": {"confirmed"},
            "country": {"confirmed", "password", "country"},
            "connect": {"confirmed", "password", "ssid", "wifi_password", "security", "hidden", "replace"},
            "forget": {"confirmed", "password", "uuid"},
        }
        if not isinstance(action, str) or action not in expected or fields.keys() != expected[action]:
            abort(400)
        return admin_request(f"network_{action}", fields)

    @app.get("/about")
    def about_page():
        return render_template("about.html")

    @app.get("/setup")
    def setup_page():
        if LOCAL_INSTALL.is_file():
            if not enrollment_open():
                abort(404)
            return account_form(True)
        if not SETUP.is_file():
            abort(404)
        fingerprint = hashlib.sha256(public_ca.read_bytes()).hexdigest() if public_ca and public_ca.is_file() else None
        return render_template("setup.html", token=token, fingerprint=fingerprint)

    @app.post("/api/setup/finish")
    def setup_action():
        if LOCAL_INSTALL.is_file():
            if not enrollment_open():
                abort(404)
            fields = payload()
            if set(fields) != {"username", "new", "confirmation"}:
                abort(400)
            return authenticate("claim", fields)
        if not SETUP.is_file():
            abort(404)
        fields = payload()
        if set(fields) != {"hostname", "username", "password", "new", "confirmation", "confirmed"}:
            abort(400)
        return admin_request("enroll", fields)

    def account_form(setup):
        if g.session:
            return render_template("account.html", setup=setup, token=page_token(), secure=g.secure)
        response = set_session(make_response())
        response.set_data(render_template("account.html", setup=setup, token=page_token(), secure=g.secure))
        return response

    @app.get("/login")
    def local_login():
        if not LOCAL_INSTALL.is_file():
            abort(404)
        if enrollment_open():
            return redirect("/setup")
        if g.session and g.session["authenticated"]:
            return redirect("/")
        return account_form(False)

    @app.post("/api/login")
    def local_login_action():
        if not LOCAL_INSTALL.is_file() or enrollment_open():
            abort(404)
        fields = payload()
        if set(fields) != {"username", "password"}:
            abort(400)
        return authenticate("login", fields)

    @app.post("/api/logout")
    def local_logout():
        if not LOCAL_INSTALL.is_file():
            abort(404)
        sessions.remove(g.identifier)
        response = make_response("", 204)
        response.delete_cookie(g.cookie, secure=g.secure, httponly=True, samesite="Strict")
        return response

    def authenticate(action, fields):
        try:
            result = request_admin(action, **fields)
        except (OSError, ValueError, AttributeError):
            return jsonify(error="ShopCam is starting. Try again in a moment."), 503
        if not result.get("accepted"):
            return jsonify(error=result.get("error", "Sign-in was rejected.")), 409
        return set_session(jsonify(accepted=True), authenticated=True)

    def system_report():
        snapshot = recorder.snapshot()
        camera_health = recorder.camera.frame_status()
        if not getattr(camera_settings, "source", None) or not camera_settings.network_profile():
            try:
                camera_health.update(json.loads(Path("/run/voc-shopcam-camera/health.json").read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                pass
        secondary_network = getattr(secondary_settings, "source", None) and secondary_settings.network_profile()
        secondary_health = {} if secondary_network else read_json(SECONDARY_HEALTH, {})
        try:
            operation = json.loads(STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            operation = {}
        return {**system.sample(), "release": release, "camera_ready": snapshot["camera"]["ready"],
                "camera_health": camera_health,
                **({"secondary_camera_health": recorder.cameras["secondary"].frame_status() |
                    secondary_health} if dual_available() else {}),
                "storage": snapshot["storage"],
                "busy": bool(snapshot["active"] or snapshot["configuring_camera"] or maintenance_in_progress()
                             or any(row["state"] in ("queued", "rendering") for row in snapshot["recordings"])),
                "issues": {"camera_unavailable": not snapshot["camera"]["ready"],
                           "failed_renders": sum(row["state"] == "failed" for row in snapshot["recordings"]),
                           "storage_low": snapshot["storage"]["low"]},
                "recent_errors": [{"time": row["started_at"], "issue": "Render failed"}
                                  for row in snapshot["recordings"] if row["state"] == "failed"][:5],
                "operation": operation}

    @app.get("/api/system")
    def system_status():
        report = system_report()
        if LOCAL_INSTALL.is_file():
            report.update(transport=transport(), previous_release=(SETUP.parent / "previous").is_symlink())
            try:
                report["ssh"] = request_admin("ssh_status")
            except (OSError, ValueError):
                report["ssh"] = {}
        return jsonify(report)

    @app.get("/api/system/diagnostics")
    def diagnostics():
        info = system_report()
        for key in ("hostname", "addresses", "operation", "recent_errors"):
            info.pop(key, None)
        if LOCAL_INSTALL.is_file():
            try:
                info["journal"] = request_admin("diagnostic_journal")
            except (OSError, ValueError):
                info["journal"] = {"events": [], "unavailable_sources": ["camera", "application", "kernel"]}
        response = jsonify(info)
        response.headers["Content-Disposition"] = 'attachment; filename="shopcam-diagnostics.json"'
        return response

    @app.get("/api/system/logs")
    def system_logs():
        if not LOCAL_INSTALL.is_file():
            abort(404)
        return admin_request("diagnostic_journal", {})

    @app.post("/api/system/update-upload")
    def upload_update():
        if not LOCAL_INSTALL.is_file() or enrollment_open():
            abort(404)
        with recorder.lock:
            state = recorder.snapshot()
            if (state["active"] or state["configuring_camera"]
                    or any(item["state"] in ("queued", "rendering") for item in state["recordings"])):
                raise OperationError("Finish recording, rendering or camera configuration before updating.")
        if not upload_lock.acquire(blocking=False):
            raise OperationError("An update upload is already in progress.")
        staged = None
        accepted = False
        try:
            request.max_content_length = MAX_UPDATE_BUNDLE + 65536
            uploaded = request.files.get("bundle")
            password = request.form.get("password", "")
            if uploaded is None or not password or len(password) > 1024:
                return jsonify(error="Choose a signed update bundle and enter your current password."), 400
            root = recorder.root / "update-uploads"
            root.mkdir(mode=0o700, exist_ok=True)
            for pending in root.iterdir():
                if (len(pending.name) == 32 and all(char in "0123456789abcdef" for char in pending.name)
                        and time.time() - pending.lstat().st_mtime > 15 * 60):
                    pending.unlink()
            if any(root.iterdir()):
                raise OperationError("Another staged update is pending. Check maintenance status.")
            identifier = secrets.token_hex(16)
            staged = root / identifier
            size = 0
            with staged.open("xb") as stream:
                for chunk in iter(lambda: uploaded.stream.read(1024 * 1024), b""):
                    size += len(chunk)
                    if size > MAX_UPDATE_BUNDLE:
                        return jsonify(error="The update bundle is too large."), 413
                    stream.write(chunk)
            result = request_admin("upload_install", confirmed=True, password=password, upload_id=identifier)
            accepted = result.get("accepted") is True
            return jsonify(result), 202 if accepted else 400
        except (OSError, ValueError):
            return jsonify(error="Could not stage the update. Check available storage and maintenance status."), 503
        finally:
            if staged is not None and not accepted:
                staged.unlink(missing_ok=True)
            upload_lock.release()

    @app.post("/api/system/operation")
    def admin_action():
        if maintenance_in_progress():
            raise OperationError("ShopCam is undergoing maintenance.")
        fields = payload().copy()
        action = fields.pop("action", None)
        operations = ("check", "restart", "reboot", "poweroff", "password", "install")
        local = LOCAL_INSTALL.is_file()
        if local:
            operations += ("backup", "rollback", "enable_https", "confirm_https", "ssh_enable", "ssh_disable", "ssh_setup")
        if not isinstance(action, str) or action not in operations:
            abort(400)
        allowed = {"confirmed", "password", "new", "confirmation", "channel", "digest"}
        if action == "ssh_setup":
            allowed.add("linux_username")
        if fields.keys() - allowed:
            abort(400)
        if local and action == "confirm_https":
            if not g.secure:
                abort(403)
            fields["secure"] = True
        if local and action == "password":
            try:
                result = request_admin(action, **fields)
            except (OSError, ValueError, AttributeError):
                return jsonify(error="Appliance administration is unavailable."), 503
            if result.get("changed"):
                sessions.revoke()
            return jsonify(result), (409 if "error" in result else 200)
        if local and action == "confirm_https":
            try:
                result = request_admin(action, **fields)
            except (OSError, ValueError, AttributeError):
                return jsonify(error="Appliance administration is unavailable."), 503
            if result.get("accepted"):
                sessions.revoke(http_only=True)
            return jsonify(result), (409 if "error" in result else 200)
        return admin_request(action, fields)

    def admin_request(action, fields):
        try:
            response = request_admin(action, **fields)
        except (OSError, ValueError, AttributeError):
            return jsonify(error="Appliance administration is unavailable."), 503
        return jsonify(response), (409 if "error" in response else 200)

    @app.get("/device/ShopCam-Local-CA.cer")
    def ca_download():
        if not public_ca or not public_ca.is_file():
            abort(404)
        return send_file(public_ca, mimetype="application/x-x509-ca-cert", as_attachment=True)

    @app.get("/api/camera")
    def camera_config():
        lane = camera_id()
        settings = camera_configs[lane]
        if settings is None:
            abort(404)
        frame, error = recorder.cameras[lane].current()
        with recorder.lock:
            locked = bool(lane in recorder.active_cameras or recorder.configuring(lane) or settings.pending())
        return jsonify(**settings.status(), ready=bool(frame), error=error, locked=locked,
                       name=settings.name(), dual_available=dual_available())

    @app.post("/api/camera")
    def apply_camera():
        lane = camera_id()
        settings = camera_configs[lane]
        if settings is None:
            abort(404)
        data = payload()
        if data.get("source") == "network" and (not LOCAL_INSTALL.is_file() or SETUP.is_file()):
            abort(403)
        flag = "configuring_camera" if lane == "primary" else "configuring_secondary"
        with recorder.lock:
            if lane in recorder.active_cameras or recorder.configuring(lane) or settings.pending() or maintenance_in_progress():
                raise OperationError("Finish recording or wait for the camera change before applying settings.")
            setattr(recorder, flag, True)
        try:
            settings.apply(data)
        finally:
            with recorder.lock:
                recorder.cameras[lane].invalidate()
                setattr(recorder, flag, False)
        return "", 204

    def payload():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400)
        return data

    @app.get("/api/storage")
    def storage():
        return jsonify(usage=recorder.storage_usage(), settings=recorder.snapshot()["settings"])

    @app.post("/api/storage")
    def save_storage():
        data = payload()
        recorder.storage_settings(data.get("reserve_mib"), data.get("cleanup_frames"), data.get("retention_days"))
        return "", 204

    @app.post("/api/storage/cleanup")
    def cleanup_storage():
        if payload().get("confirmed") is not True:
            raise OperationError("Confirm source-frame cleanup first.")
        return jsonify(removed=recorder.cleanup_sources())

    @app.get("/api/status")
    def status():
        return jsonify(recorder.snapshot() | {"dual_available": dual_available()})

    def cached_preview(lane):
        frame, error = recorder.cameras[lane].current()
        if not frame:
            return jsonify(error=error), 503
        return Response(frame.jpeg, mimetype="image/jpeg", headers={"X-Frame-Sequence": str(frame.sequence)})

    @app.post("/api/system/camera-sharing")
    def set_camera_sharing():
        if not LOCAL_INSTALL.is_file() or SETUP.is_file():
            abort(404)
        enabled = payload().get("enabled")
        if type(enabled) is not bool:
            abort(400)
        with recorder.lock:
            recorder.set_camera_sharing(enabled)
            sharing.enable(enabled)
        return jsonify(enabled=enabled)

    def shared_camera(lane):
        if (not sharing.enabled or lane not in ("primary", "secondary")
                or lane not in recorder.cameras
                or (lane == "secondary" and secondary_settings and not secondary_settings.configured())):
            abort(404)
        camera = recorder.cameras[lane]
        frame, _ = camera.current()
        if frame is None or len(frame.jpeg) > sharing.FRAME_LIMIT:
            abort(503)
        return camera, frame

    @app.get("/camera/<lane>/snapshot.jpg")
    def shared_snapshot(lane):
        _, frame = shared_camera(lane)
        if request.method != "HEAD" and not sharing.spend(sharing.closed, len(frame.jpeg)):
            abort(429)
        return Response(frame.jpeg, mimetype="image/jpeg")

    @app.get("/camera/<lane>/stream.mjpg")
    def shared_stream(lane):
        camera, _ = shared_camera(lane)
        content_type = "multipart/x-mixed-replace; boundary=shopcam"
        if request.method == "HEAD":
            return Response(content_type=content_type)
        try:
            closed = sharing.acquire()
        except ViewerLimitReached:
            abort(503, description="Both live stream slots are in use. Close another live stream and try again.")
        if closed is None:
            abort(404)
        response = Response(sharing.frames(camera, closed), content_type=content_type)
        response.call_on_close(sharing.release)
        return response

    @app.get("/api/preview.jpg")
    def preview():
        return cached_preview(camera_id())

    @app.get("/api/integration/preview.jpg")
    def integration_preview():
        with recorder.lock:
            blocked = integration_gate()
            if blocked is not None:
                return blocked
            return cached_preview(camera_id())

    @app.get("/api/snapshots")
    def snapshot_library():
        return jsonify(items=recorder.snapshots.library())

    @app.post("/api/snapshots")
    def capture_snapshot():
        name = valid_snapshot_name(payload().get("name", ""))
        lane = camera_id()
        settings = camera_configs[lane]
        try:
            identifier = recorder.capture_snapshot(name, lambda: maintenance_in_progress() or (
                settings is not None and settings.pending()), lane)
        except (sqlite3.Error, OSError) as error:
            app.logger.exception("Could not save snapshot")
            raise OperationError("ShopCam could not save the snapshot. Check local storage and try again.") from error
        return jsonify(id=identifier), 201

    def valid_snapshot_name(value):
        try:
            return snapshot_name(value)
        except ValueError as error:
            raise OperationError(str(error)) from error

    @app.post("/api/snapshots/<uuid:identifier>/rename")
    def rename_snapshot(identifier):
        name = valid_snapshot_name(payload().get("name"))
        if not recorder.snapshots.rename(str(identifier), name):
            abort(404)
        return "", 204

    @app.post("/api/snapshots/<uuid:identifier>/delete")
    def delete_snapshot(identifier):
        if payload().get("confirmed") is not True:
            raise OperationError("Confirm the permanent deletion first.")
        if not recorder.snapshots.delete(str(identifier)):
            abort(404)
        return "", 204

    @app.get("/snapshots/<uuid:identifier>/image")
    def view_snapshot(identifier):
        return snapshot_media(identifier, False)

    @app.get("/snapshots/<uuid:identifier>/download")
    def download_snapshot(identifier):
        return snapshot_media(identifier, True)

    def snapshot_media(identifier, download):
        snapshot = recorder.snapshots.get(str(identifier))
        if snapshot is None:
            abort(404)
        name = "".join(char for char in snapshot["name"] if char.isalnum() or char in " -_").strip()[:60]
        timestamp = snapshot["captured_at"][:26].replace(":", "-").replace(".", "-")
        return send_file(BytesIO(snapshot["jpeg"]), mimetype="image/jpeg", as_attachment=download,
                         download_name=f"{name or 'ShopCam snapshot'} {timestamp}Z.jpg")

    @app.post("/api/recordings")
    def start_capture():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="Recording settings are missing."), 400
        lane = camera_id()
        settings = camera_configs[lane]
        with recorder.lock:
            if maintenance_in_progress() or (settings and settings.pending()):
                raise OperationError("Wait for camera configuration to finish.")
            return jsonify(id=recorder.start_capture(data.get("name", ""), data.get("interval", 3), data.get("fps", FPS), lane)), 201

    @app.post("/api/linked")
    def start_linked():
        data = payload()
        with recorder.lock:
            if maintenance_in_progress() or any(settings and settings.pending() for settings in camera_configs.values()):
                raise OperationError("Wait for camera configuration to finish.")
            return jsonify(id=recorder.start_linked(data.get("name", ""), data.get("interval", 3), data.get("fps", FPS))), 201

    @app.post("/api/linked/<session_id>/stop")
    def stop_linked(session_id):
        recorder.stop_linked(session_id)
        return "", 204

    @app.get("/api/linked/<session_id>/timeline")
    def linked_timeline(session_id):
        timeline = recorder.timeline(session_id)
        if timeline is None:
            abort(404)
        return jsonify(timeline)

    @app.post("/api/recordings/<take_id>/rename")
    def rename(take_id):
        recorder.rename(take_id, payload().get("name"))
        return "", 204

    @app.post("/api/recordings/<take_id>/delete")
    def delete(take_id):
        if payload().get("confirmed") is not True:
            raise OperationError("Confirm the permanent deletion first.")
        recorder.delete(take_id)
        return "", 204

    @app.post("/api/recordings/<take_id>/stop")
    def stop_capture(take_id):
        recorder.stop_capture(take_id)
        return "", 204

    @app.post("/api/recordings/<take_id>/recover")
    def recover(take_id):
        with recorder.lock:
            if maintenance_in_progress():
                raise OperationError("ShopCam is undergoing maintenance.")
            recorder.retry(take_id)
        return "", 204

    @app.get("/recordings/<take_id>/video")
    def video(take_id):
        return media(take_id, download=False)

    @app.get("/recordings/<take_id>/download")
    def download(take_id):
        return media(take_id, download=True)

    def media(take_id, download):
        with recorder.lock:
            result = recorder.media(take_id)
            if result is None:
                abort(404)
            path, name = result
            # The title remains display metadata. The download name is an independent suggestion.
            take = recorder._get(take_id)
            if take and take["session_id"]:
                name += f' - {take["camera_name"] or "Camera"} ({take["camera_id"]})'
            filename = "".join(char for char in name if char.isalnum() or char in " -_").strip() or "ShopCam recording"
            try:
                return send_file(path, mimetype="video/mp4", conditional=True, as_attachment=download,
                                 download_name=f"{filename}.mp4")
            except FileNotFoundError:
                abort(404)

    return app


def main():
    parser = argparse.ArgumentParser(description="Run the local ShopCam manual recorder.")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--camera", choices=("synthetic", "ustreamer"), required=True)
    parser.add_argument("--snapshot-url", default="http://127.0.0.1:8080/snapshot")
    parser.add_argument("--dual-usb", action="store_true", help="Enable the second prototype camera lane.")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--hardware-h264", action=argparse.BooleanOptionalAction, default=True,
                        help="Render and verify MP4 with the Raspberry Pi hardware codec.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--public-ca", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    encoder = shutil.which(args.ffmpeg)
    if not encoder:
        parser.error("FFmpeg was not found. Set --ffmpeg to a full executable path.")
    try:
        provider = SyntheticCamera() if args.camera == "synthetic" else UstreamerCamera(args.snapshot_url)
        camera_settings = CameraSettings(args.data, synthetic=args.camera == "synthetic")
        if args.camera != "synthetic":
            provider = CameraSource(provider, camera_settings)
        secondary_settings = None
        secondary = None
        labels = None
        if args.dual_usb:
            secondary_settings = CameraSettings(args.data / SECONDARY_DIR, synthetic=args.camera == "synthetic", secondary=True)
            second_provider = (SyntheticCamera() if args.camera == "synthetic"
                               else UstreamerCamera("http://127.0.0.1:8081/snapshot"))
            if args.camera != "synthetic":
                second_provider = CameraSource(second_provider, secondary_settings)
            secondary = CameraFeed(second_provider, orientation=secondary_settings.orientation,
                                   buffered=True, enabled=secondary_settings.configured)
            labels = {"primary": lambda: camera_settings.name() if secondary_settings.configured() or camera_settings.network_profile() else provider.label,
                      "secondary": secondary_settings.name}
        primary = CameraFeed(provider, orientation=camera_settings.orientation,
                             buffered=secondary_settings.configured if secondary_settings else False)
        recorder = Recorder(args.data, primary, encoder, hardware_h264=args.hardware_h264,
                            secondary=secondary, camera_labels=labels)
    except (OperationError, ValueError) as error:
        parser.error(str(error))

    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    recorder.start()
    try:
        serve(create_app(recorder, camera_settings, args.public_ca, secondary_settings=secondary_settings),
              host="127.0.0.1", port=args.port, threads=6,
              outbuf_high_watermark=2 * 1024 * 1024, _server=create_camera_server)
    finally:
        recorder.close()


if __name__ == "__main__":
    main()
