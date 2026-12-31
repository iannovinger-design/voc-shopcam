"""Root-owned Linux service with a fixed, authenticated set of appliance operations."""
import grp
import json
import logging
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import threading
import time
from zipfile import BadZipFile
from urllib.request import ProxyHandler, build_opener

from releases import fetch_file, release_manifest, stage_package, version
from uploaded_release import claim_upload, unpack_verified
from passwords import Attempts, crypt, valid_password, verify as verify_hash
import local_access
import network
from diagnostic_journal import recent_events

RUNTIME = Path("/run/voc-shopcam-admin")
STATE = Path("/var/lib/voc-shopcam-admin")
BACKUP_ACTIVE = Path("/run/voc-shopcam-backup-active")
CONFIG = Path("/etc/voc-shopcam")
PACKAGE = Path("/var/lib/voc-shopcam-releases")
CURRENT = Path("/opt/voc-shopcam/current/VERSION")
SETUP = CURRENT.parents[1] / "first-setup-required"
LOCAL = SETUP.with_name("local-install")
UNITS = ("voc-shopcam-camera.service", "voc-shopcam.service", "voc-shopcam-https.service")
ACCOUNT = re.compile(r"(?m)^([ \t]+)([A-Za-z0-9_.-]+) (\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53})[ \t]*$")
OPENER = build_opener(ProxyHandler({}))
LOCK = threading.Lock()
ATTEMPTS = Attempts()
LOG = logging.getLogger(__name__)
INSTALLER_FAILURES = {
    20: "Maintenance could not start. Wait until the recorder is idle and check for another maintenance operation.",
    21: "Release preparation failed. Check available storage and the system journal before retrying.",
    22: "Gateway or diagnostic setup failed. Check the system journal before retrying.",
    23: "Backup could not be completed. Check available storage and the system journal before retrying.",
    24: "Release activation failed. Check the installed version and service status before retrying.",
    25: "Service recovery needs attention. Keep the verified backup and check the system journal.",
}


class UpdateFailure(Exception):
    """A fixed, operator-facing update failure message."""


def run_installer(script, action):
    try:
        subprocess.run(["/bin/bash", str(script), action], check=True)
    except subprocess.CalledProcessError as error:
        LOG.warning("Appliance installer %s failed (status %s)", action, error.returncode)
        detail = INSTALLER_FAILURES.get(error.returncode,
                                        "Installer failed. Check the installed version and system journal before retrying.")
        raise UpdateFailure(detail) from error


def install_update(fields):
    phase = "verify signed release metadata"
    remedy = "Check the update channel and network, then check for updates again."
    try:
        with TemporaryDirectory(dir=STATE) as path:
            scratch = Path(path)
            manifest, source, remote = release_manifest(PACKAGE, CONFIG, fields.get("channel"), scratch)
            if (manifest["sha256"] != fields.get("digest")
                    or version(manifest["version"]) <= version(CURRENT.read_text().strip())):
                raise UpdateFailure("The signed release changed or is no longer newer. Check for updates again.")
            if remote:
                phase = "download the update archive"
                remedy = "Check the network connection and available storage before retrying."
                message("running", "Downloading the signed update package.", "install")
                name = f"ShopCam-Appliance-{manifest['version']}.tar.gz"
                fetch_file(remote, source / name, manifest["size"], 120)
            phase = "verify and stage the update archive"
            remedy = "Check available storage and check for updates again before retrying."
            message("running", "Verifying update package and preparing a backup.", "install")
            package = stage_package(source, manifest, scratch)
            phase = "start the verified installer"
            remedy = "Check the installed version and system journal before retrying."
            run_installer(package / "appliance/shopcam-appliance.sh", "update")
            phase = "confirm service health"
            health(require_camera=False)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        LOG.warning("Update failed during %s (%s)", phase, type(error).__name__)
        raise UpdateFailure(f"Could not {phase}. {remedy}") from error


def install_uploaded_update(fields):
    with TemporaryDirectory(dir=STATE) as path:
        scratch = Path(path)
        bundle = scratch / "upload.zip"
        message("running", "Checking the uploaded update and its signature.", "upload_install")
        try:
            claim_upload(fields.get("upload_id"), bundle)
            package = unpack_verified(bundle, CONFIG, scratch, CURRENT.read_text().strip())
        except (OSError, ValueError, BadZipFile, struct.error, tarfile.TarError, subprocess.SubprocessError) as error:
            LOG.warning("Uploaded update verification failed (%s)", type(error).__name__)
            raise UpdateFailure("Could not verify the uploaded update. Check the bundle, signing trust and installed version.") from error
        idle()
        message("running", "Update verified. Preparing the backup and installing.", "upload_install")
        run_installer(package / "appliance/shopcam-appliance.sh", "update")
        health(require_camera=False)


def run(*args, **options):
    return subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)


def message(state, detail, action=None):
    temporary = STATE / "status.tmp"
    temporary.write_text(json.dumps({"state": state, "detail": detail, "action": action}))
    temporary.chmod(0o644)
    temporary.replace(STATE / "status.json")


def health(*, require_camera=True):
    for _ in range(20):
        try:
            with OPENER.open("http://127.0.0.1:8765/api/status", timeout=2) as response:
                status = json.load(response)
                ready = status.get("camera", {}).get("ready")
                if type(ready) is bool and isinstance(status.get("recordings"), list) and (ready or not require_camera):
                    return
        except OSError:
            pass
        time.sleep(1)
    raise ValueError("Recorder or camera readiness did not recover." if require_camera else "Recorder did not recover.")


def idle():
    with OPENER.open("http://127.0.0.1:8765/api/status", timeout=3) as response:
        status = json.load(response)
    if (status.get("active") or status.get("configuring_camera")
            or Path("/var/lib/voc-shopcam/camera-request.json").exists()
            or any(take["state"] in ("queued", "rendering") for take in status["recordings"])):
        raise ValueError("Finish recording, rendering and camera configuration first.")


def credentials():
    config = (CONFIG / "Caddyfile").read_text()
    matches = list(ACCOUNT.finditer(config))
    if len(matches) != 1:
        raise ValueError("This appliance requires one configured browser account.")
    return config, matches[0]


def verify(password, matched):
    return verify_hash(password, matched[3])


def replace_gateway(changed, config):
    live = CONFIG / "Caddyfile"
    pending = CONFIG / "Caddyfile.admin-pending"
    def stage(text):
        with pending.open("x") as stream:
            stream.write(text)
        os.chown(pending, 0, live.stat().st_gid)
        pending.chmod(0o640)
    try:
        stage(changed)
        run("/usr/sbin/runuser", "-u", "caddy", "--", "env", "XDG_DATA_HOME=/var/lib/voc-shopcam-proxy",
            "XDG_CONFIG_HOME=/var/lib/voc-shopcam-proxy", "/usr/bin/caddy", "validate",
            "--config", str(pending), "--adapter", "caddyfile", timeout=20)
        pending.replace(live)
        try:
            run("/usr/bin/systemctl", "restart", UNITS[2], timeout=45)
        except (OSError, subprocess.SubprocessError):
            stage(config)
            pending.replace(live)
            run("/usr/bin/systemctl", "start", UNITS[2], timeout=45)
            raise
    finally:
        pending.unlink(missing_ok=True)


def new_credentials(fields, config, matched, username):
    password = valid_password(fields.get("new"))
    if password != fields.get("confirmation"):
        raise ValueError("The new passwords do not match.")
    if password == fields.get("password"):
        raise ValueError("Choose a different password.")
    digest = crypt(password).decode("ascii")
    return config[:matched.start(2)] + f"{username} {digest}" + config[matched.end(3):]


def setup_identity(fields, config, matched):
    if not SETUP.is_file() or not (CONFIG / "enrollment-secret").is_file():
        raise ValueError("Initial setup is already complete.")
    name, username = fields.get("hostname"), fields.get("username")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?", name):
        raise ValueError("Use up to 32 lowercase letters, numbers or hyphens for the device name.")
    if name in {"localhost", "raspberrypi", "shopcam"}:
        raise ValueError("Choose a unique device name, such as garage-shopcam.")
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,31}", username):
        raise ValueError("Use 2 to 32 letters, numbers, dots, hyphens or underscores for the username.")
    changed = new_credentials(fields, config, matched, username)
    previous = socket.gethostname()
    endpoints = CONFIG / "lan-endpoints.caddy"
    old_sites = endpoints.read_text()
    cloud = Path("/etc/cloud/cloud.cfg.d/91-voc-shopcam-hostname.cfg")
    sites_command = ("/usr/bin/python3", "/usr/lib/voc-shopcam-image/gateway-sync.py", "--no-restart")
    try:
        if name != previous:
            run("/usr/bin/hostnamectl", "set-hostname", name, timeout=15)
            run("/usr/bin/systemctl", "restart", "avahi-daemon.service", timeout=30)
        run(*sites_command, "--enrolled", timeout=15)
        replace_gateway(changed, config)
        cloud.write_text("preserve_hostname: true\n")
    except Exception:
        endpoints.write_text(old_sites)
        if name != previous:
            run("/usr/bin/hostnamectl", "set-hostname", previous, timeout=15)
            run("/usr/bin/systemctl", "restart", "avahi-daemon.service", timeout=30)
        if (CONFIG / "Caddyfile").read_text() != config:
            replace_gateway(config, changed)
        else:
            run("/usr/bin/systemctl", "restart", UNITS[2], timeout=45)
        raise
    SETUP.unlink()
    (CONFIG / "enrollment-secret").unlink(missing_ok=True)
    try:
        with open("/dev/tty9", "w") as terminal:
            terminal.write(f"\x1b[2J\x1b[HVOC ShopCam setup complete. Open https://{name}.local/\n")
    except OSError:
        pass


def operate(action, fields, config, matched):
    marker = RUNTIME / "maintenance"
    try:
        marker.touch(exist_ok=False)
        if action != "upload_install":
            idle()
        message("running", "Maintenance in progress.", action)
        completed = "Operation completed."
        if action == "network_scan":
            completed = "Wireless scan complete." if network.scan() else "No Wi-Fi networks found. Check signal or enter a hidden network."
        elif action == "network_country":
            network.set_country(fields.get("country"))
            publish_wireless_ip(None)
            completed = "Wi-Fi country saved. The adapter is ready to scan."
        elif action == "network_connect":
            completed = network.connect(fields, publish_wireless_ip)
        elif action == "network_forget":
            network.forget(fields.get("uuid"))
            publish_wireless_ip(None)
            completed = "Saved wireless network removed."
        elif action == "restart":
            run("/usr/bin/systemctl", "restart", *UNITS, timeout=90)
            health()
        elif action in ("ssh_enable", "ssh_disable"):
            local_access.set_ssh(action == "ssh_enable")
            completed = "SSH enabled." if action == "ssh_enable" else "SSH disabled."
        elif action == "ssh_setup":
            local_access.setup_ssh_owner(fields)
            completed = "Linux administrator created and SSH enabled."
        elif action in ("reboot", "poweroff"):
            message("scheduled", "Power action accepted by the appliance.", action)
            run("/usr/bin/systemctl", action, timeout=30)
            # Keep recorder mutations blocked until systemd stops the recorder.
            time.sleep(15)
            return
        elif action == "password":
            replace_gateway(new_credentials(fields, config, matched, matched[2]), config)
        elif action == "enroll":
            setup_identity(fields, config, matched)
        elif action == "enable_https":
            change_transport("pending")
        elif action == "confirm_https":
            change_transport("https")
        elif action in ("backup", "rollback"):
            if action == "rollback":
                local_access.prepare_rollback(fields.get("password"))
            run_installer(CURRENT.parent / "maintenance/shopcam-appliance.sh", action)
        elif action == "install":
            install_update(fields)
        elif action == "upload_install":
            install_uploaded_update(fields)
        message("complete", completed, action)
    except (network.NetworkError, UpdateFailure) as error:
        message("failed", str(error), action)
    except ValueError as error:
        # Only intentionally generated status text is exposed.
        detail = str(error) if type(error) is ValueError else "Invalid maintenance response."
        message("failed", detail, action)
    except Exception:
        message("failed", "Operation failed. Check the installed release and recovery instructions.", action)
    finally:
        if action not in ("reboot", "poweroff") or json.loads((STATE / "status.json").read_text())["state"] != "scheduled":
            marker.unlink(missing_ok=True)
        LOCK.release()


def change_transport(mode):
    state = local_access.TRANSPORT
    previous = json.loads(state.read_text()) if state.is_file() else {"mode": "http"}
    current = {"mode": mode}
    if mode == "pending":
        current["until"] = time.time() + 900
    sites = CONFIG / "lan-endpoints.caddy"
    original_sites = sites.read_text()
    live = (CONFIG / "Caddyfile").read_text()
    try:
        local_access.write_json(state, current, 0o644)
        run("/usr/bin/python3", "/usr/lib/voc-shopcam-image/gateway-sync.py", "--no-restart", timeout=15)
        replace_gateway(live, live)
        if mode == "pending":
            root_ca = "/var/lib/voc-shopcam-proxy/caddy/pki/authorities/local/root.crt"
            public_ca = "/opt/voc-shopcam/ShopCam-Local-CA.cer"
            run("/usr/bin/openssl", "x509", "-in", root_ca, "-outform", "DER",
                "-out", str(CONFIG / "ShopCam-Local-CA.cer"), timeout=15)
            run("/usr/bin/install", "-m", "0644", str(CONFIG / "ShopCam-Local-CA.cer"), public_ca, timeout=10)
    except Exception:
        local_access.write_json(state, previous, 0o644)
        sites.write_text(original_sites)
        run("/usr/bin/systemctl", "restart", UNITS[2], timeout=45)
        raise


def publish_wireless_ip(address):
    sites = CONFIG / "lan-endpoints.caddy"
    original = sites.read_text()
    live = (CONFIG / "Caddyfile").read_text()
    try:
        run("/usr/bin/python3", "/usr/lib/voc-shopcam-image/gateway-sync.py", "--no-restart", timeout=15)
        if sites.read_text() != original:
            replace_gateway(live, live)
        if address:
            port = 443 if local_access.transport() == "https" else 80
            for _ in range(20):
                try:
                    with socket.create_connection((address, port), timeout=0.5):
                        return
                except OSError:
                    time.sleep(0.2)
            raise network.NetworkError("ShopCam could not open its wireless address.")
    except Exception:
        if sites.read_text() != original:
            sites.write_text(original)
            run("/usr/bin/systemctl", "restart", UNITS[2], timeout=45)
        raise


def handle(fields):
    action = fields.get("action")
    installed = version(CURRENT.read_text().strip())
    local = LOCAL.is_file()
    if local:
        if action == "claim":
            return local_access.claim(fields)
        if local_access.pending():
            return {"error": "Complete initial setup first."}
        if action == "login":
            return local_access.login(fields)
        if action == "ssh_status":
            return local_access.ssh_status()
        if action == "diagnostic_journal":
            return recent_events()
        if action == "network_status":
            return network.status()
        if action == "network_profile":
            return network.profile(fields.get("uuid"))
    elif SETUP.is_file() != (action == "enroll"):
        return {"error": "Complete initial setup first." if SETUP.is_file() else "Initial setup is already complete."}
    if BACKUP_ACTIVE.is_file():
        return {"error": "ShopCam is undergoing maintenance."}
    if action == "check":
        with TemporaryDirectory(dir=STATE) as path:
            manifest, _, _ = release_manifest(PACKAGE, CONFIG, fields.get("channel"), Path(path))
        return {"release": manifest, "newer": version(manifest["version"]) > installed}
    options = ("restart", "reboot", "poweroff", "password", "install")
    options += ("enable_https", "confirm_https", "backup", "rollback", "ssh_enable", "ssh_disable", "ssh_setup", "upload_install",
                *network.NETWORK_ACTIONS) if local else ("enroll",)
    if action not in options or fields.get("confirmed") is not True:
        raise ValueError("Unknown or unconfirmed maintenance operation.")
    if action == "enable_https" and local_access.transport() != "http":
        return {"error": "HTTPS is already available."}
    if action == "confirm_https" and (fields.get("secure") is not True or local_access.transport() != "pending"):
        return {"error": "Open the verified HTTPS page before confirming secure mode."}
    config, matched = (None, None) if local else credentials()
    if action != "network_scan":
        if ATTEMPTS.blocked():
            return {"error": "Too many incorrect passwords. Wait a minute before trying again."}
        valid = (verify_hash(fields.get("password"), local_access.credentials()[1])
                 if local else verify(fields.get("password"), matched))
        ATTEMPTS.record(valid)
        if not valid:
            return {"error": "The current password was rejected."}
    if not LOCK.acquire(blocking=False):
        raise ValueError("Another administration operation is running.")
    if local and action == "password":
        try:
            local_access.change_password(fields)
            return {"changed": True}
        except ValueError as error:
            return {"error": str(error)}
        finally:
            LOCK.release()
    message("accepted", "Preparing the requested operation.", action)
    threading.Thread(target=operate, args=(action, fields, config, matched), daemon=True).start()
    return {"accepted": True}


def main():
    import pwd
    allowed = pwd.getpwnam("vocshopcam").pw_uid
    control = RUNTIME / "control.sock"
    control.unlink(missing_ok=True)
    (RUNTIME / "maintenance").unlink(missing_ok=True)
    message("idle", "The administration service is ready.")
    if LOCAL.is_file():
        try:
            network.recover_trial()
        except (OSError, ValueError):
            message("failed", "A previous wireless setup needs review. Use Ethernet to reconnect.", "network_connect")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(control))
        os.chown(control, 0, grp.getgrnam("vocshopcam").gr_gid)
        control.chmod(0o660)
        server.listen(8)
        while True:
            connection, _ = server.accept()
            with connection:
                _, peer, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if peer != allowed:
                    continue
                connection.settimeout(3)
                with connection.makefile("rwb") as stream:
                    try:
                        raw = stream.readline(8193)
                        fields = json.loads(raw) if raw.endswith(b"\n") and len(raw) <= 8192 else None
                        response = handle(fields) if isinstance(fields, dict) else {"error": "Invalid operation request."}
                    except network.NetworkError as error:
                        response = {"error": str(error)}
                    except ValueError:
                        response = {"error": "The request or signed release metadata is invalid."}
                    except (OSError, subprocess.SubprocessError):
                        response = {"error": "Administration resources or a trusted release feed are unavailable."}
                    try:
                        stream.write(json.dumps(response).encode() + b"\n")
                        stream.flush()
                    except OSError:
                        pass


if __name__ == "__main__":
    main()
