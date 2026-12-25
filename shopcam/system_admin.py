"""Unprivileged system status and client for the Linux administration socket."""
import json
from pathlib import Path
import socket
import subprocess

RUNTIME = Path("/run/voc-shopcam-admin")
SOCKET = RUNTIME / "control.sock"
MAINTENANCE = RUNTIME / "maintenance"
BACKUP_ACTIVE = Path("/run/voc-shopcam-backup-active")
STATE = Path("/var/lib/voc-shopcam-admin/status.json")


def read(path, fallback="Unavailable"):
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return fallback


def request_admin(action, **fields):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(7)
        connection.connect(str(SOCKET))
        with connection.makefile("rwb") as stream:
            stream.write(json.dumps({"action": action, **fields}).encode() + b"\n")
            stream.flush()
            return json.loads(stream.readline(16384))


class SystemStatus:
    def __init__(self, installed_version):
        self.version = installed_version
        self.previous_cpu = None

    def sample(self):
        result = {"installed": self.version, "hostname": socket.gethostname(),
                  "admin_available": SOCKET.is_socket()}
        if not Path("/proc/stat").is_file():
            return result
        counters = [int(value) for value in read("/proc/stat").splitlines()[0].split()[1:9]]
        total, idle = sum(counters), sum(counters[3:5])
        if self.previous_cpu and total > self.previous_cpu[0]:
            result["cpu_pct"] = round(100 * (1 - (idle - self.previous_cpu[1]) / (total - self.previous_cpu[0])), 1)
        self.previous_cpu = total, idle
        result["uptime_seconds"] = int(float(read("/proc/uptime").split()[0]))
        memory = dict((line.split(":")[0], int(line.split()[1])) for line in read("/proc/meminfo").splitlines())
        result["memory"] = {"total_kib": memory["MemTotal"], "available_kib": memory["MemAvailable"]}
        temperature = read("/sys/class/thermal/thermal_zone0/temp", "")
        if temperature.isdigit():
            result["temperature_c"] = int(temperature) / 1000
        result["model"] = read("/proc/device-tree/model").rstrip("\0")
        for line in read("/etc/os-release").splitlines():
            if line.startswith("PRETTY_NAME="):
                result["os"] = line.split("=", 1)[1].strip('"')
        try:
            devices = subprocess.run(["/usr/sbin/ip", "-j", "address", "show", "up"],
                                     text=True, capture_output=True, timeout=2, check=True)
            result["addresses"] = [item["local"] for interface in json.loads(devices.stdout)
                                   if interface.get("ifname") != "lo"
                                   for item in interface.get("addr_info", ()) if "local" in item]
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        try:
            units = ["voc-shopcam-camera.service", "voc-shopcam.service", "voc-shopcam-https.service",
                     "voc-shopcam-admin.service"]
            states = subprocess.run(["/usr/bin/systemctl", "is-active", *units],
                                    text=True, capture_output=True, timeout=2)
            result["services"] = dict(zip(units, states.stdout.splitlines()))
        except (OSError, subprocess.SubprocessError):
            pass
        return result
