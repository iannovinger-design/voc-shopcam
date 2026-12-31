"""Manage independent USB capture profiles and capture processes."""
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import threading
from uuid import uuid4
from .camera import FrameReadError, UstreamerCamera
from .recorder import OperationError

CAMERA_HEALTH = Path('/run/voc-shopcam-camera/health.json')
SECONDARY_DIR = 'camera-secondary'
SECONDARY_HEALTH = CAMERA_HEALTH.with_name('secondary-health.json')
MODE_KEYS = ('format', 'width', 'height', 'fps')


class CaptureDiagnostics:
    def __init__(self, lane=None):
        self.lane = lane
        self.last_logged = {}

    def reject(self, reason, profile, camera, negotiated=None):
        now = time.monotonic()
        if now - self.last_logged.get(reason, float('-inf')) < 60:
            return
        self.last_logged[reason] = now
        event = {"reason": reason, "requested": {key: profile.get(key) for key in
                  (*MODE_KEYS, 'rotation', 'horizontal', 'vertical')}, **camera.metadata}
        if self.lane is not None:
            event['camera'] = self.lane
        if 'grab_age' in camera.timing:
            event['frame_age_seconds'] = camera.timing['grab_age']
        if negotiated is not None:
            event['negotiated'] = negotiated
        print('Camera rejected: ' + json.dumps(event, sort_keys=True), flush=True)

def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, value):
    pending = path.with_suffix(f".{uuid4().hex}.tmp")
    pending.write_text(json.dumps(value), encoding="utf-8")
    pending.replace(path)


def modes(text):
    result = []
    pixel = None
    size = None
    for line in text.splitlines():
        found = re.search(r"\[\d+\]: '([^']+)'", line)
        if found:
            pixel = {"MJPG": "MJPEG", "YUYV": "YUYV"}.get(found[1])
            size = None
        found = re.search(r"Size: Discrete (\d+)x(\d+)", line)
        if found:
            size = [int(found[1]), int(found[2])]
        found = re.search(r"\(([\d.]+) fps\)", line)
        if found and pixel and size and float(found[1]).is_integer():
            result.append({"format": pixel, "width": size[0], "height": size[1], "fps": int(float(found[1]))})
    return result


def usb_parent(device):
    endpoint = Path(device).resolve()
    hardware = (Path('/sys/class/video4linux') / endpoint.name / 'device').resolve()
    return next((part for part in (hardware, *hardware.parents)
                 if (part/'idVendor').is_file() and (part/'idProduct').is_file()), endpoint)


def inventory():
    devices = []
    stable_ids = sorted(Path('/dev/v4l/by-id').glob('usb-*-video-index*'))
    port_paths = sorted(Path('/dev/v4l/by-path').glob('*usb*-video-index*'))
    endpoints = set()
    for device in stable_ids + port_paths:
        endpoint = usb_parent(device)
        if endpoint in endpoints:
            continue
        try:
            caps = subprocess.run(['v4l2-ctl', '-d', str(device), '--list-formats-ext'],
                                  capture_output=True, text=True, timeout=3, check=True).stdout
            properties = subprocess.run(['udevadm', 'info', '--query=property', '--name', str(device)],
                                        capture_output=True, text=True, timeout=3, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        supported = modes(caps)
        if supported:
            endpoints.add(endpoint)
            props = dict(line.split('=', 1) for line in properties.splitlines() if '=' in line)
            manufacturer = props.get('ID_VENDOR_FROM_DATABASE', props.get('ID_VENDOR', 'USB'))
            product = props.get('ID_MODEL_FROM_DATABASE', props.get('ID_V4L_PRODUCT', device.name))
            if (props.get('ID_VENDOR_ID'), props.get('ID_MODEL_ID')) == ('046d', '0990'):
                manufacturer = 'Logitech'
                product = 'QuickCam Pro 9000'
            serial = props.get('ID_SERIAL_SHORT')
            alternatives = [path for path in port_paths if path.resolve() == device.resolve()]
            fallback = str(alternatives[0]) if alternatives else str(device)
            devices.append({"device": str(device) if serial else fallback, "manufacturer": manufacturer,
                            "model": product, "_port": fallback,
                            "_serial": (props.get('ID_VENDOR_ID'), props.get('ID_MODEL_ID'), serial),
                            "modes": supported})
    for item in devices:
        if sum(other["_serial"] == item["_serial"] for other in devices) > 1:
            item["device"] = item["_port"]
    for item in devices:
        del item["_serial"], item["_port"]
    return devices


class CameraSettings:
    def __init__(self, root, synthetic=False, *, secondary=False):
        self.root = root
        self.synthetic = synthetic
        self.secondary = secondary
        self.inventory_root = root.parent if secondary else root
        self.source = None
        self.network_path = root / 'network-camera.json'
        self.synthetic_mode = {"device": "synthetic", "format": "MJPEG", "width": 960, "height": 540, "fps": 5}

    def orientation(self):
        active = self.network_profile() or read_json(self.root / 'camera-profile.json', {})
        return active.get('rotation', 0), active.get('horizontal', False), active.get('vertical', False)

    def pending(self):
        return not self.synthetic and (self.root / 'camera-request.json').is_file()

    def configured(self):
        return self.synthetic or bool(self.network_profile()) or (self.root / 'camera-profile.json').is_file()

    def network_profile(self):
        return read_json(self.network_path, {}) if self.source else {}

    def name(self):
        return (self.network_profile() or read_json(self.root / 'camera-profile.json', {})).get('name') or (
            'Camera 2' if self.secondary else 'Camera 1')

    def status(self):
        if self.synthetic:
            return {"devices": [{"device": "synthetic", "manufacturer": "ShopCam", "model": "Synthetic camera",
                                  "modes": [{k: v for k, v in self.synthetic_mode.items() if k != 'device'}]}],
                    "profile": read_json(self.root / 'camera-profile.json', self.synthetic_mode)}
        devices = read_json(self.inventory_root / 'camera-inventory.json', [])
        peer = (self.inventory_root if self.secondary else self.root / SECONDARY_DIR) / 'camera-profile.json'
        peer_path = read_json(peer, {}).get('device')
        if peer_path:
            assigned = usb_parent(peer_path)
            devices = [device for device in devices if usb_parent(device["device"]) != assigned]
        usb = read_json(self.root / 'camera-profile.json', {})
        return {"devices": devices, "profile": usb, "network": self.network_profile(),
                "network_supported": self.source is not None}

    def apply(self, data):
        keys = MODE_KEYS
        if (type(data.get('rotation')) is not int or data['rotation'] not in (0, 90, 180, 270)
                or any(type(data.get(key)) is not bool for key in ('horizontal', 'vertical'))):
            raise OperationError('Use an available rotation and flip setting.')
        if data.get("source") == "network":
            from .network_mjpeg import NETWORK_SELECTION, source_endpoint

            if self.source is None:
                raise OperationError("Network cameras are unavailable in this environment.")
            name = data.get("name", "")
            if not isinstance(name, str) or len(name) > 50 or any(ord(char) < 32 for char in name):
                raise OperationError("Use a camera name of up to 50 characters.")
            url = data.get("url")
            try:
                endpoint = source_endpoint(url)
            except ValueError:
                raise OperationError("Enter a valid local HTTP MJPEG URL using the camera’s private IPv4 address.") from None
            profile = {key: data[key] for key in ("rotation", "horizontal", "vertical")}
            profile.update(url=url, name=name.strip())
            peer = self.inventory_root if self.secondary else self.root / SECONDARY_DIR
            self.root.mkdir(parents=True, exist_ok=True)
            with NETWORK_SELECTION:
                other = read_json(peer / "network-camera.json", {})
                if other and source_endpoint(other.get("url")) == endpoint:
                    raise OperationError("That network stream is already assigned to the other camera.")
                try:
                    self.source.select_network(profile)
                except ValueError as error:
                    raise OperationError(str(error)) from None
                except OSError:
                    raise OperationError("Could not save the network camera settings.") from None
            return
        choice = {key: data.get(key) for key in keys}
        if any(type(choice[k]) is not int for k in keys[1:]):
            raise OperationError('Select a supported camera mode.')
        if not any(device['device'] == data.get('device') and choice in device['modes'] for device in self.status()['devices']):
            raise OperationError('That camera mode is unavailable.')
        profile = choice | {key: data[key] for key in ('device', 'rotation', 'horizontal', 'vertical')}
        saved = read_json(self.root / 'camera-profile.json', {})
        if 'name' in data or 'name' in saved:
            name = data.get('name', saved.get('name'))
            if not isinstance(name, str) or len(name) > 50 or any(ord(value) < 32 for value in name):
                raise OperationError('Use a camera name of up to 50 characters.')
            if name.strip():
                profile['name'] = name.strip()
        self.root.mkdir(parents=True, exist_ok=True)
        if self.synthetic:
            write_json(self.root / 'camera-profile.json', profile)
            return
        request = self.root / 'camera-request.json'
        if request.is_file():
            raise OperationError('A camera configuration is already pending.')
        change = uuid4().hex
        write_json(request, {'id': change, 'profile': profile})
        until = time.monotonic() + 75
        while time.monotonic() < until:
            response = read_json(self.root / 'camera-response.json', {})
            if response.get('id') == change:
                if response.get('error'):
                    raise OperationError(response['error'])
                if self.source:
                    self.source.select_usb()
                return
            time.sleep(0.2)
        raise OperationError('Camera service is still checking the configuration.')


def start_stream(profile, port=8080):
    return subprocess.Popen(['/usr/bin/ustreamer', '--device', profile['device'], '--host', '127.0.0.1',
                             '--port', str(port), '--format', profile['format'], '--resolution',
                             f"{profile['width']}x{profile['height']}", '--desired-fps', str(profile['fps']),
                             '--buffers', '3', '--device-timeout', '20'])


def stop_stream(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=7)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


class CaptureHealth:
    """Allow the capture driver's own reconnect before recycling a live child."""

    def __init__(self, now, *, lane=None):
        self.lane = lane
        self.last_progress = now
        self.last_stamp = None
        self.healthy_since = None
        self.attempts = 0
        self.status = None
        self.interruptions = 0
        self.recoveries = 0
        self.restart_attempts = 0
        self.restart_pending = False
        self.last_recovery_unix = None

    def observe(self, now, present, stamp, timing=None):
        if not present:
            if self.status != 'device absent':
                self.last_stamp = self.healthy_since = None
                self.attempts = 0
                self.restart_pending = False
            self.last_progress = now
            state = 'device absent'
        elif stamp is not None and (self.last_stamp is None or stamp > self.last_stamp):
            self.last_stamp = stamp
            self.last_progress = now
            if self.restart_pending:
                self.recoveries += 1
                self.restart_pending = False
                self.last_recovery_unix = time.time()
                self.log('Camera recovery: fresh frames after restart')
            if self.healthy_since is None:
                self.healthy_since = now
            if now - self.healthy_since >= 60:
                self.attempts = 0
            state = 'fresh frames'
        else:
            self.healthy_since = None
            state = 'waiting for frames' if self.last_stamp is None else 'stale frames'
        if state != self.status:
            if self.status == 'fresh frames':
                self.interruptions += 1
            self.log(f'Camera health: {state}')
            if timing:
                data = timing | ({'camera': self.lane} if self.lane else {})
                print('Camera timing: ' + json.dumps(data, sort_keys=True), flush=True)
            self.status = state
        if present and self.attempts < 3 and now - self.last_progress >= 30 * 2 ** self.attempts:
            self.attempts += 1
            self.restart_attempts += 1
            self.restart_pending = True
            self.last_progress = now
            self.log(f'Camera recovery: restarting capture (attempt {self.attempts} of 3)')
            return True
        return False

    def log(self, message):
        print(f'{message} [{self.lane}]' if self.lane else message, flush=True)

    def summary(self):
        return {key: getattr(self, key) for key in ('status', 'interruptions', 'recoveries', 'restart_attempts',
                                                   'last_recovery_unix')}


def negotiated_mode(device):
    caps = subprocess.run(['v4l2-ctl', '-d', device, '--get-fmt-video', '--get-parm'],
                          capture_output=True, text=True, timeout=2, check=True).stdout
    mode = {}
    pixel = re.search(r"Pixel Format\s*:\s*'([^']+)'", caps)
    if pixel:
        mode['format'] = {'MJPG': 'MJPEG', 'YUYV': 'YUYV'}.get(pixel[1], 'other')
    dimensions = re.search(r'Width/Height\s*:\s*(\d+)\s*/\s*(\d+)', caps)
    if dimensions:
        mode.update(width=int(dimensions[1]), height=int(dimensions[2]))
    rate = re.search(r'Frames per second\s*:\s*([\d.]+)', caps)
    if rate:
        mode['fps'] = float(rate[1])
    return mode


def ready(process, profile, diagnostics=None, port=8080):
    diagnostics = diagnostics if diagnostics is not None else CaptureDiagnostics()
    camera = UstreamerCamera(f'http://127.0.0.1:{port}/snapshot')
    until = time.monotonic() + 25
    previous = None
    while process.poll() is None and time.monotonic() < until:
        try:
            stamp, _ = camera.read(timeout=1)
            if any(camera.metadata.get(key) != profile[key] for key in ('width', 'height')):
                diagnostics.reject('negotiation_mismatch', profile, camera)
            elif previous is None:
                previous = stamp
            elif stamp <= previous:
                diagnostics.reject('non_advancing_timestamp', profile, camera)
            else:
                actual = negotiated_mode(profile['device'])
                if (actual.get('format') == profile['format'] and actual.get('fps') == profile['fps']
                        and all(key not in actual or actual[key] == profile[key] for key in ('width', 'height'))):
                    return True
                diagnostics.reject('negotiation_mismatch', profile, camera, actual)
                return False
        except FrameReadError as error:
            diagnostics.reject(error.reason, profile, camera)
        except (OSError, ValueError, subprocess.SubprocessError):
            diagnostics.reject('negotiation_mismatch', profile, camera)
        time.sleep(0.25)
    return False


def change_stream(process, profile, selected, diagnostics=None, port=8080):
    hardware = ('device', 'width', 'height', 'fps', 'format')
    if process is not None and all(selected[key] == profile.get(key) for key in hardware):
        return process, None
    stop_stream(process)
    try:
        candidate = start_stream(selected, port)
    except OSError:
        candidate = None
    if candidate is not None:
        if ready(candidate, selected, diagnostics, port):
            return candidate, None
        stop_stream(candidate)
    if not profile:
        return None, 'The selected camera did not become ready. Check its USB connection.'
    restored = start_stream(profile, port)
    if ready(restored, profile, diagnostics, port):
        return restored, 'The selected camera did not become ready. The previous working profile was restored.'
    return restored, 'The selected camera did not become ready. The previous profile was selected. Check its USB connection.'


def supervise_lane(root, default, peer, port, health_path, stopped, selection, scan=False):
    state = root / 'camera-profile.json'
    request = root / 'camera-request.json'
    profile = read_json(state, default)
    if profile and not state.exists():
        write_json(state, profile)
    process = None
    camera = UstreamerCamera(f'http://127.0.0.1:{port}/snapshot')
    lane = "primary" if scan else "secondary"
    health = CaptureHealth(time.monotonic(), lane=lane)
    diagnostics = CaptureDiagnostics(lane)
    last_scan = 0
    next_probe = retry_after = 0
    try:
        while not stopped.is_set():
            if scan and time.monotonic() - last_scan >= 15:
                devices = inventory()
                write_json(root / 'camera-inventory.json', devices)
                if profile.get("device", "").startswith("/dev/video"):
                    stable = next((item['device'] for item in devices
                                   if Path(item['device']).resolve() == Path(profile['device']).resolve()), None)
                    if stable:
                        profile = profile | {"device": stable}
                        write_json(state, profile)
                last_scan = time.monotonic()
            change = read_json(request, None)
            if change:
                prior_process = process
                selected = change['profile']
                with selection:
                    other = read_json(peer, {})
                    if other.get('device') and usb_parent(other['device']) == usb_parent(selected['device']):
                        error = 'That USB camera is already assigned to the other view.'
                    else:
                        process, error = change_stream(process, profile, selected, diagnostics, port)
                        if not error:
                            profile = selected
                            write_json(state, profile)
                write_json(root / 'camera-response.json', {'id': change['id'], 'error': error})
                request.unlink()
                if process is not prior_process:
                    health.last_progress = time.monotonic()
                    health.last_stamp = health.healthy_since = None
                    health.attempts = 0
                    health.restart_pending = False
            present = bool(profile.get('device')) and Path(profile['device']).exists()
            if present and (process is None or process.poll() is not None) and time.monotonic() >= retry_after:
                with selection:
                    other = read_json(peer, {})
                    if not other.get('device') or usb_parent(other['device']) != usb_parent(profile['device']):
                        try:
                            process = start_stream(profile, port)
                        except OSError as error:
                            print(f'Camera {port} failed to start: {error}', flush=True)
                    retry_after = time.monotonic() + 4
            if time.monotonic() >= next_probe:
                stamp = None
                if present:
                    try:
                        stamp, _ = camera.read()
                    except FrameReadError as error:
                        diagnostics.reject(error.reason, profile, camera)
                    else:
                        if health.last_stamp is not None and stamp <= health.last_stamp:
                            diagnostics.reject('non_advancing_timestamp', profile, camera)
                now = time.monotonic()
                before = health.summary()
                recover = health.observe(now, present, stamp, camera.timing if present else None)
                if (before != health.summary() or not health_path.exists()) and health_path.parent.is_dir():
                    write_json(health_path, health.summary())
                if recover:
                    stop_stream(process)
                    process = None
                    retry_after = time.monotonic()
                next_probe = time.monotonic() + 2
            stopped.wait(0.3)
    finally:
        stop_stream(process)


def supervise(root, default_device):
    import signal

    stopped = threading.Event()
    selection = threading.Lock()
    secondary = root / SECONDARY_DIR
    secondary.mkdir(exist_ok=True)
    default = {"device": default_device, "format": "MJPEG", "width": 960, "height": 720, "fps": 5,
               "rotation": 0, "horizontal": False, "vertical": False}
    def worker(*args):
        while not stopped.is_set():
            try:
                supervise_lane(*args)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                print(f'Camera {args[3]} supervisor failed: {error}', flush=True)
                stopped.wait(4)
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    lanes = [
        (root, default, secondary / 'camera-profile.json', 8080, CAMERA_HEALTH, stopped, selection, True),
        (secondary, {}, root / 'camera-profile.json', 8081, SECONDARY_HEALTH, stopped, selection),
    ]
    threads = [threading.Thread(target=worker, args=lane) for lane in lanes]
    for thread in threads:
        thread.start()
    try:
        stopped.wait()
    finally:
        stopped.set()
        for thread in threads:
            thread.join()


if __name__ == '__main__':
    supervise(Path(sys.argv[1]), sys.argv[2])
