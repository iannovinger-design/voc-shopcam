"""Allowlisted NetworkManager operations for the appliance administration helper."""
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
from uuid import uuid4

from local_access import write_json

PROFILES = Path("/etc/NetworkManager/system-connections")
COUNTRIES = Path("/usr/share/zoneinfo/iso3166.tab")
STATE = Path("/var/lib/voc-shopcam-admin")
SCAN = STATE / "wireless-scan.json"
TRIAL = STATE / "wireless-trial.json"
RFKILL = Path("/sys/class/rfkill")
PRIVATE = tuple(ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
NETWORK_ACTIONS = {"network_country", "network_connect", "network_forget", "network_scan"}


class NetworkError(ValueError):
    pass


def command(*args, timeout=2):
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace",
                                env={**os.environ, "LC_ALL": "C"}, timeout=timeout, check=True)
    except (OSError, subprocess.SubprocessError):
        raise NetworkError("NetworkManager could not complete the request.") from None
    return result.stdout.strip("\n")


def nm(*args, wait=2):
    return command("/usr/bin/nmcli", "--wait", str(wait), *args, timeout=wait + 1)


def rows(value, columns):
    result = []
    for line in value.splitlines():
        fields = [""]
        escaped = False
        for char in line:
            if escaped:
                fields[-1] += char
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == ":":
                fields.append("")
            else:
                fields[-1] += char
        if not escaped and len(fields) == columns:
            result.append(fields)
    return result


def devices():
    return [dict(device=device, type=kind, state=state, connection="" if name == "--" else name)
            for device, kind, state, name in rows(nm("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"), 4)
            if kind in ("ethernet", "wifi")]


def wireless():
    matches = [row for row in devices() if row["type"] == "wifi"]
    if not matches:
        raise NetworkError("No Wi-Fi adapter was detected.")
    usable = [row for row in matches if row["state"] != "unmanaged"]
    if not usable:
        raise NetworkError("NetworkManager is not managing the Wi-Fi adapter. Keep Ethernet connected for support.")
    return min(usable, key=lambda row: (row["state"] == "unavailable", row["device"] != "wlan0", row["device"]))


def wifi_blocks():
    blocks = []
    for entry in RFKILL.glob("rfkill*"):
        try:
            if (entry / "type").read_text().strip() == "wlan":
                blocks.append({key: (entry / key).read_text().strip() == "1" for key in ("soft", "hard")})
        except FileNotFoundError:
            continue  # An adapter may disappear while its state is being read.
    return blocks


def ready_wireless():
    if not current_country():
        raise NetworkError("Set the Wi-Fi country before scanning or connecting.")
    adapter = wireless()
    blocks = wifi_blocks()
    if blocks and all(block["hard"] for block in blocks):
        raise NetworkError("The Wi-Fi radio is blocked by hardware. Keep Ethernet connected for support.")
    if any(block["soft"] and not block["hard"] for block in blocks):
        tool = shutil.which("rfkill")
        if not tool:
            raise NetworkError("The Pi is missing its Wi-Fi radio utility. Keep Ethernet connected for support.")
        command(tool, "unblock", "wlan")
    if nm("radio", "wifi") != "enabled":
        nm("radio", "wifi", "on")
    deadline = time.monotonic() + 6
    while adapter["state"] == "unavailable" and time.monotonic() < deadline:
        time.sleep(0.3)
        adapter = wireless()
    if nm("radio", "wifi") != "enabled":
        raise NetworkError("NetworkManager could not enable the Wi-Fi radio. Keep Ethernet connected for support.")
    if adapter["state"] == "unavailable":
        raise NetworkError("The Wi-Fi adapter is still unavailable. Keep Ethernet connected for support.")
    return adapter["device"]


def saved(active=False):
    args = ("--active",) if active else ()
    return [dict(uuid=identity, name=name, device="" if device == "--" else device)
            for identity, kind, name, device in rows(nm("-t", "-f", "UUID,TYPE,NAME,DEVICE", "connection", "show", *args), 4)
            if kind in ("wifi", "802-11-wireless") and re.fullmatch(r"[0-9a-f-]{36}", identity)]


def ip_status():
    output = command("/usr/sbin/ip", "-j", "address", "show", timeout=1.5)
    return {row["ifname"]: [item["local"] for item in row.get("addr_info", ())
                            if "local" in item and item.get("scope") == "global"]
            for row in json.loads(output) if "ifname" in row}


def country_options():
    return [{"code": code, "name": name} for code, name in (
        line.split("\t", 1) for line in COUNTRIES.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#"))]


def current_country():
    try:
        value = command("/usr/bin/raspi-config", "nonint", "get_wifi_country", timeout=2).strip()
    except NetworkError:
        return ""
    return value if re.fullmatch(r"[A-Z]{2}", value) else ""


def status():
    addresses = ip_status()
    interfaces = [dict(device, addresses=addresses.get(device["device"], [])) for device in devices()]
    try:
        discovered = json.loads(SCAN.read_text())
    except (FileNotFoundError, ValueError):
        discovered = []
    blocks = wifi_blocks()
    radio = {"enabled": nm("radio", "wifi") == "enabled", "soft_blocked": any(b["soft"] for b in blocks),
             "hard_blocked": bool(blocks) and all(b["hard"] for b in blocks)}
    return {"hostname": socket.gethostname(), "interfaces": interfaces, "country": current_country(), "radio": radio,
            "saved": saved()[:40], "discovered": discovered}


def scan():
    SCAN.unlink(missing_ok=True)
    output = nm("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "ifname", ready_wireless(), "--rescan", "yes", wait=20)
    found = {}
    for ssid, strength, security in rows(output, 3):
        if not ssid or not strength.isdecimal() or any(not char.isprintable() for char in ssid):
            continue
        advertised = security.upper()
        mode = ""
        if not any(part in advertised for part in ("802.1X", "EAP", "OWE", "WEP")):
            if "WPA2" in advertised:
                mode = "personal"
            elif "WPA3" in advertised:
                mode = "wpa3"
        item = {"ssid": ssid, "signal": min(100, int(strength)), "security": security if security != "--" else "Open", "mode": mode}
        key = (ssid, security)
        if key not in found or item["signal"] > found[key]["signal"]:
            found[key] = item
    write_json(SCAN, sorted(found.values(), key=lambda item: (-item["signal"], item["ssid"]))[:40], 0o644)
    return bool(found)


def set_country(value):
    if value not in {option["code"] for option in country_options()}:
        raise NetworkError("Select the country where the Pi is operating.")
    wireless()  # Leave an intentionally unmanaged device untouched.
    command("/usr/bin/raspi-config", "nonint", "do_wifi_country", value, timeout=15)
    if current_country() != value:
        raise NetworkError("The Pi did not report the selected Wi-Fi country.")
    SCAN.unlink(missing_ok=True)
    try:
        ready_wireless()
    except NetworkError as error:
        raise NetworkError(f"Country saved. {error}") from None


def validate_network(fields):
    name, password, mode, hidden = (fields.get(key) for key in ("ssid", "wifi_password", "security", "hidden"))
    if not isinstance(name, str) or not 1 <= len(name.encode("utf-8")) <= 32 or not name.isprintable():
        raise NetworkError("Enter a valid network name.")
    if mode not in ("personal", "wpa3") or type(hidden) is not bool:
        raise NetworkError("Choose WPA2/WPA3 Personal or WPA3 Personal.")
    if not isinstance(password, str) or not password.isprintable():
        raise NetworkError("Enter a valid wireless password.")
    if mode == "personal" and not (password.isascii() and 8 <= len(password) <= 63 or re.fullmatch(r"[0-9a-fA-F]{64}", password)):
        raise NetworkError("WPA2 requires 8 to 63 printable ASCII characters or a 64-digit hexadecimal key.")
    if mode == "wpa3" and not 1 <= len(password.encode("utf-8")) <= 63:
        raise NetworkError("Enter a WPA3 password of up to 63 bytes.")
    return name, password, mode, hidden


def profile_text(identity, iface, name, password, mode, hidden):
    def escape(value):
        return value.replace("\\", "\\\\").replace(" ", "\\s")
    ssid = "".join(f"{byte};" for byte in name.encode("utf-8"))
    key_management = "sae" if mode == "wpa3" else "wpa-psk"
    return (f"[connection]\nid={escape(name)}\nuuid={identity}\ntype=wifi\ninterface-name={iface}\nautoconnect=false\n"
            f"[wifi]\nmode=infrastructure\nssid={ssid}\nhidden={str(hidden).lower()}\n"
            f"[wifi-security]\nkey-mgmt={key_management}\nproto=rsn;\npsk={escape(password)}\npsk-flags=0\n"
            "[ipv4]\nmethod=auto\nroute-metric=600\n[ipv6]\nmethod=auto\nroute-metric=600\n")


def discard(identity):
    candidate = PROFILES / f"shopcam-{identity}.nmconnection"
    try:
        nm("connection", "delete", "uuid", identity)
    except NetworkError:
        candidate.unlink(missing_ok=True)
        nm("connection", "reload")


def recover_trial():
    if not TRIAL.is_file():
        return
    identity = json.loads(TRIAL.read_text())["uuid"]
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", identity):
        raise NetworkError("Invalid pending wireless profile.")
    discard(identity)
    TRIAL.unlink()


def supported_ip(iface):
    for value in ip_status().get(iface, ()):
        candidate = ipaddress.ip_address(value)
        if isinstance(candidate, ipaddress.IPv4Address) and any(candidate in scope for scope in PRIVATE):
            return value
    return None


def connect(fields, publish):
    name, password, mode, hidden = validate_network(fields)
    replacement = fields.get("replace")
    if replacement is not None and (
            not isinstance(replacement, str) or replacement not in {row["uuid"] for row in saved()}):
        raise NetworkError("Choose a saved Wi-Fi network to replace.")
    iface = ready_wireless()
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", iface):
        raise NetworkError("The wireless adapter name is unsupported.")
    previous = next((row["uuid"] for row in saved(active=True) if row["device"] == iface), None)
    identity = str(uuid4())
    path = PROFILES / f"shopcam-{identity}.nmconnection"
    recover_trial()
    write_json(TRIAL, {"uuid": identity}, 0o600)
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
            stream.write(profile_text(identity, iface, name, password, mode, hidden))
        nm("connection", "load", str(path))
        nm("connection", "up", "uuid", identity, "ifname", iface, wait=38)
        active = any(row["uuid"] == identity and row["device"] == iface for row in saved(active=True))
        address = supported_ip(iface) if active else None
        if not address:
            raise NetworkError("Wi-Fi connected without a usable private IPv4 address. Check the router’s DHCP settings.")
        publish(address)
        nm("connection", "modify", "uuid", identity, "connection.autoconnect", "yes", "connection.autoconnect-priority", "10")
        TRIAL.unlink()
    except (NetworkError, OSError, subprocess.SubprocessError):
        try:
            recover_trial()
            if previous and not any(row["uuid"] == previous for row in saved(active=True)):
                nm("connection", "up", "uuid", previous, "ifname", iface, wait=22)
            publish(None)
        except (NetworkError, OSError, subprocess.SubprocessError):
            raise NetworkError("Wi-Fi setup failed. Check Ethernet and your previous wireless connection.") from None
        raise NetworkError("Wi-Fi setup failed. Check the password, security type, signal and router settings. Your previous profile was kept.") from None
    if replacement:
        try:
            forget(replacement)
        except NetworkError:
            return f"Wi-Fi connected at {address}. The previous profile is still saved."
    return f"Wi-Fi connected. ShopCam is available at {address}."


def forget(identity):
    if not isinstance(identity, str) or identity not in {entry["uuid"] for entry in saved()}:
        raise NetworkError("Choose a saved Wi-Fi network.")
    nm("connection", "delete", "uuid", identity)


def profile(identity):
    if not isinstance(identity, str) or identity not in {entry["uuid"] for entry in saved()}:
        raise NetworkError("Choose a saved Wi-Fi network.")
    entries = nm("-e", "no", "-g", "802-11-wireless.ssid,802-11-wireless.hidden,802-11-wireless-security.key-mgmt",
                 "connection", "show", "uuid", identity).splitlines()
    if len(entries) != 3 or not entries[0].isprintable() or entries[2] not in ("wpa-psk", "sae"):
        raise NetworkError("Select a WPA2 or WPA3 Personal profile.")
    return {"ssid": entries[0], "hidden": entries[1] == "yes",
            "mode": "wpa3" if entries[2] == "sae" else "personal"}
