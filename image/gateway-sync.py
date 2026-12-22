"""Keep Caddy listener names aligned with the appliance's private DHCP addresses."""
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile

CONFIG = Path("/etc/voc-shopcam")
ENDPOINTS = CONFIG / "lan-endpoints.caddy"
UNIT = "voc-shopcam-https.service"
PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def addresses(links):
    items = set()
    for link in links:
        name = link.get("ifname")
        if not name or not (Path("/sys/class/net") / name / "device").exists():
            continue
        for info in link.get("addr_info", ()):
            value = IPv4Address(info["local"])
            if any(value in network for network in PRIVATE):
                items.add(value)
    return sorted(items)


def local_sites(host, links, mode):
    if not HOSTNAME.fullmatch(host):
        raise ValueError("Invalid local appliance hostname")
    interfaces = set()
    for link in links:
        name = link.get("ifname")
        if not name or not (Path("/sys/class/net") / name / "device").exists():
            continue
        for info in link.get("addr_info", ()):
            nic = IPv4Interface((info["local"], info["prefixlen"]))
            if any(nic.network.subnet_of(scope) for scope in PRIVATE):
                interfaces.add(nic)
    if not interfaces:
        return "# No private LAN connection yet.\n"
    names = [f"{host}.local", *sorted({str(nic.ip) for nic in interfaces})]
    bind = " ".join(sorted({f"tcp4/{nic.ip}" for nic in interfaces}))
    networks = " ".join(sorted({str(nic.network) for nic in interfaces}))
    schemes = ("http", "https") if mode == "pending" else (mode,)
    sites = []
    for scheme in schemes:
        endpoints = ", ".join(f"{scheme}://{name}" for name in names)
        tls = "    tls internal\n" if scheme == "https" else ""
        sites.append(f"{endpoints} {{\n    bind {bind}\n{tls}"
                     f"    route {{\n        @outside not remote_ip {networks}\n"
                     "        abort @outside\n        import shopcam_local_proxy\n    }\n}\n")
    return "\n".join(sites)


def local_mode():
    settings = Path("/var/lib/voc-shopcam-admin/transport.json")
    if not settings.is_file():
        return "http"
    data = json.loads(settings.read_text())
    if data["mode"] == "pending" and data["until"] < time.time():
        return "http"
    return data["mode"]


def site_config(host, local, publish_setup=True):
    if not HOSTNAME.fullmatch(host):
        raise ValueError("Invalid local appliance hostname")
    names = [f"{host}.local", *map(str, local)]
    secure = ", ".join(f"https://{name}" for name in names)
    result = f"{secure} {{\n    import shopcam_https\n}}\n"
    if publish_setup:
        setup = ", ".join(f"http://{name}" for name in names)
        result += f"\n{setup} {{\n    import shopcam_setup\n}}\n"
    return result


def write_atomic(path, content):
    with NamedTemporaryFile(mode="w", dir=path.parent, prefix=".lan-addresses-", delete=False) as output:
        pending = Path(output.name)
        output.write(content)
    try:
        pending.chmod(0o644)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def systemctl(*args, check=True):
    return subprocess.run(["/usr/bin/systemctl", *args], check=check)


def sync(restart=True, enrolled=False):
    if restart and Path("/run/voc-shopcam-admin/maintenance").exists():
        return
    links = json.loads(subprocess.check_output(["/usr/sbin/ip", "-j", "-4", "addr", "show", "up", "scope", "global"]))
    pending = Path("/opt/voc-shopcam/first-setup-required").is_file() and not enrolled
    host = socket.gethostname().split(".")[0]
    if Path("/opt/voc-shopcam/local-install").is_file():
        current = local_sites(host, links, local_mode())
    else:
        current = site_config(host, addresses(links), pending)
    previous = ENDPOINTS.read_text() if ENDPOINTS.is_file() else None
    if current == previous:
        return
    write_atomic(ENDPOINTS, current)
    if not restart or systemctl("is-active", "--quiet", UNIT, check=False).returncode:
        return
    try:
        subprocess.run(["/usr/sbin/runuser", "-u", "caddy", "--", "env",
                        "XDG_DATA_HOME=/var/lib/voc-shopcam-proxy", "XDG_CONFIG_HOME=/var/lib/voc-shopcam-proxy",
                        "/usr/bin/caddy", "validate", "--config", str(CONFIG / "Caddyfile"),
                        "--adapter", "caddyfile"], check=True)
        systemctl("restart", UNIT)
    except (OSError, subprocess.CalledProcessError):
        if previous is None:
            ENDPOINTS.unlink(missing_ok=True)
        else:
            write_atomic(ENDPOINTS, previous)
        systemctl("start", UNIT, check=False)
        raise


if __name__ == "__main__":
    import fcntl

    with open("/run/voc-shopcam-gateway-sync.lock", "w", encoding="ascii") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sync(restart="--no-restart" not in sys.argv[1:], enrolled="--enrolled" in sys.argv[1:])
