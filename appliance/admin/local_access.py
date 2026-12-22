"""Root-owned first account and transport configuration for fresh images."""
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
import time

from passwords import Attempts, crypt, valid_password, verify

STATE = Path("/var/lib/voc-shopcam-admin")
ACCOUNT = STATE / "local-account.json"
TRANSPORT = STATE / "transport.json"
FACTORY = Path("/opt/voc-shopcam/first-setup-required")
SSH_IMAGE = Path("/etc/ssh/sshd_config.d/00-voc-shopcam.conf")
SSH_POLICY = Path(__file__).resolve().parents[1] / SSH_IMAGE.name
SUDO_POLICY = Path("/etc/sudoers.d/99-voc-shopcam-owner")
PRIVATE_VALIDATION_KEY = Path("/usr/lib/voc-shopcam-image/private-validation-owner.pub")
SHADOW = Path("/etc/shadow")
LOGIN_ATTEMPTS = Attempts()
CLAIM_ATTEMPTS = Attempts()


def write_json(path, value, mode):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(value, stream)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    try:
        temporary.replace(path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def pending():
    return FACTORY.is_file() and not os.path.lexists(ACCOUNT)


def credentials():
    data = json.loads(ACCOUNT.read_text())
    name = data["username"]
    return name, shadow_digest(data.get("linux_username", name)) if data.get("linux_owner") else data["digest"]


def shadow_digest(name):
    return next((line.split(":", 2)[1] for line in SHADOW.read_text().splitlines()
                 if line.startswith(name + ":")), "!")


def set_linux_digest(name, digest):
    subprocess.run(["/usr/sbin/chpasswd", "--encrypted"], input=f"{name}:{digest}\n", text=True,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)


def linux_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", name):
        raise ValueError("Start the username with a lowercase letter and use lowercase letters, numbers, hyphens or underscores.")
    return name


def install_validation_key(account):
    directory = Path(account.pw_dir) / ".ssh"
    directory.mkdir(mode=0o700)
    authorized = directory / "authorized_keys"
    try:
        fd = os.open(authorized, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(PRIVATE_VALIDATION_KEY.read_bytes())
            os.fchown(stream.fileno(), account.pw_uid, account.pw_gid)
        os.chown(directory, account.pw_uid, account.pw_gid)
    except OSError:
        authorized.unlink(missing_ok=True)
        directory.rmdir()
        raise
    return authorized


def create_linux_owner(name, owner):
    import pwd

    linux_name(name)
    try:
        pwd.getpwnam(name)
    except KeyError:
        pass
    else:
        raise ValueError("That Linux username already exists. Choose a different username.")
    if SUDO_POLICY.exists():
        raise ValueError("A ShopCam Linux owner policy already exists. Review the appliance configuration.")
    subprocess.run(["/usr/sbin/useradd", "--create-home", "--shell", "/bin/bash", "--groups", "sudo", name],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
    authorized = None
    try:
        with SUDO_POLICY.open("x", encoding="ascii") as policy:
            os.fchmod(policy.fileno(), 0o440)
            policy.write(f"{name} ALL=(ALL:ALL) PASSWD: ALL\n")
        subprocess.run(["/usr/sbin/visudo", "-c", "-f", str(SUDO_POLICY)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        if PRIVATE_VALIDATION_KEY.is_file():
            authorized = install_validation_key(pwd.getpwnam(name))
        set_linux_digest(name, owner["digest"])
        write_json(ACCOUNT, {**owner, "linux_owner": True, "linux_username": name}, 0o600)
    except Exception:
        if authorized is not None:
            authorized.unlink(missing_ok=True)
            authorized.parent.rmdir()
        SUDO_POLICY.unlink(missing_ok=True)
        subprocess.run(["/usr/sbin/userdel", name], check=False, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=5)
        raise


def ssh_status():
    if not ACCOUNT.is_file():
        return {"username": None}
    owner = json.loads(ACCOUNT.read_text())
    active = subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", "ssh.service"], check=False,
                            timeout=2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    username = owner.get("linux_username", owner["username"]) if owner.get("linux_owner") else None
    return {"username": username, "enabled": active.returncode == 0,
            "setup_available": not username and SSH_POLICY.is_file(), "suggested_username": owner["username"]}


def setup_ssh_owner(fields):
    owner = json.loads(ACCOUNT.read_text())
    if owner.get("linux_owner"):
        raise ValueError("The Linux owner is already configured.")
    name = linux_name(fields.get("linux_username"))
    if not SSH_IMAGE.exists():
        subprocess.run(["/usr/bin/install", "-D", "-m", "0644", str(SSH_POLICY), str(SSH_IMAGE)], check=True, timeout=5)
    create_linux_owner(name, owner)
    set_ssh(True)


def set_ssh(enabled):
    if not json.loads(ACCOUNT.read_text()).get("linux_owner"):
        raise ValueError("This installation has no ShopCam-managed Linux owner account.")
    action = "enable" if enabled else "disable"
    if enabled:
        subprocess.run(["/usr/bin/ssh-keygen", "-A"], check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["/usr/bin/systemctl", action, "--now", "ssh.service"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)


def new_password(fields):
    password = valid_password(fields.get("new"))
    if password != fields.get("confirmation"):
        raise ValueError("The passwords do not match.")
    return password


def claim(fields):
    if not pending():
        return {"error": "ShopCam is already configured."}
    if CLAIM_ATTEMPTS.blocked():
        return {"error": "Too many setup attempts. Wait a minute before trying again."}
    name = fields.get("username")
    try:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,31}", name):
            raise ValueError("Use 2 to 32 letters, numbers, dots, hyphens or underscores for the username.")
        password = new_password(fields)
        digest = crypt(password).decode("ascii")
        if SSH_IMAGE.is_file():
            create_linux_owner(name, {"username": name, "digest": digest})
        else:
            write_json(ACCOUNT, {"username": name, "digest": digest}, 0o600)
    except ValueError as error:
        CLAIM_ATTEMPTS.record(False)
        return {"error": str(error)}
    FACTORY.unlink(missing_ok=True)
    return {"accepted": True}


def login(fields):
    if LOGIN_ATTEMPTS.blocked():
        return {"error": "Too many incorrect passwords. Wait a minute before trying again."}
    username, digest = credentials()
    valid = verify(fields.get("password"), digest) and fields.get("username") == username
    LOGIN_ATTEMPTS.record(valid)
    return {"accepted": True} if valid else {"error": "The username or password is incorrect."}


def change_password(fields):
    owner = json.loads(ACCOUNT.read_text())
    username, current = credentials()
    password = new_password(fields)
    if password == fields.get("password"):
        raise ValueError("Choose a different password.")
    digest = crypt(password).decode("ascii")
    if owner.get("linux_owner"):
        set_linux_digest(owner.get("linux_username", username), digest)
    try:
        write_json(ACCOUNT, {**owner, "digest": digest}, 0o600)
    except OSError:
        if owner.get("linux_owner"):
            set_linux_digest(owner.get("linux_username", username), current)
        raise


def prepare_rollback(password):
    owner = json.loads(ACCOUNT.read_text())
    if owner.get("linux_owner"):
        password = valid_password(password)
        write_json(ACCOUNT, {**owner, "digest": crypt(password).decode("ascii")}, 0o600)


def transport():
    try:
        data = json.loads(TRANSPORT.read_text())
    except FileNotFoundError:
        return "http"
    if data["mode"] == "pending" and data["until"] < time.time():
        return "http"
    return data["mode"]
