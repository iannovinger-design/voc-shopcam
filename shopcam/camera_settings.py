"""Camera settings are exchanged with the sole µStreamer owner through the data directory."""
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4
from .camera import FrameReadError, UstreamerCamera
from .recorder import OperationError

CAMERA_HEALTH = Path('/run/voc-shopcam-camera/health.json')
MODE_KEYS = ('format', 'width', 'height', 'fps')


class CaptureDiagnostics:
    def __init__(self):
        self.last_logged = {}

    def reject(self, reason, profile, camera, negotiated=None):
        now = time.monotonic()
        if now - self.last_logged.get(reason, float('-inf')) < 60:
            return
        self.last_logged[reason] = now
        event = {"reason": reason, "requested": {key: profile.get(key) for key in
                  (*MODE_KEYS, 'rotation', 'horizontal', 'vertical')}, **camera.metadata}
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


def inventory():
    devices = []
    stable_ids = sorted(Path('/dev/v4l/by-id').glob('usb-*-video-index*'))
    port_paths = sorted(Path('/dev/v4l/by-path').glob('*usb*-video-index*'))
    endpoints = set()
    for device in stable_ids + port_paths:
        endpoint = device.resolve()
        if endpoint in endpoints:
            continue
        endpoints.add(endpoint)
        try:
            caps = subprocess.run(['v4l2-ctl', '-d', str(device), '--list-formats-ext'],
                                  capture_output=True, text=True, timeout=3, check=True).stdout
            properties = subprocess.run(['udevadm', 'info', '--query=property', '--name', str(device)],
                                        capture_output=True, text=True, timeout=3, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        supported = modes(caps)
        if supported:
            props = dict(line.split('=', 1) for line in properties.splitlines() if '=' in line)
            manufacturer = props.get('ID_VENDOR_FROM_DATABASE', props.get('ID_VENDOR', 'USB'))
            product = props.get('ID_MODEL_FROM_DATABASE', props.get('ID_V4L_PRODUCT', device.name))
            if (props.get('ID_VENDOR_ID'), props.get('ID_MODEL_ID')) == ('046d', '0990'):
                manufacturer = 'Logitech'
                product = 'QuickCam Pro 9000'
            devices.append({"device": str(device), "manufacturer": manufacturer,
                            "model": product,
                            "modes": supported})
    return devices


class CameraSettings:
    def __init__(self, root, synthetic=False):
        self.root = root
        self.synthetic = synthetic
        self.synthetic_mode = {"device": "synthetic", "format": "MJPEG", "width": 960, "height": 540, "fps": 5}

    def orientation(self):
        active = read_json(self.root / 'camera-profile.json', {})
        return active.get('rotation', 0), active.get('horizontal', False), active.get('vertical', False)

    def pending(self):
        return not self.synthetic and (self.root / 'camera-request.json').is_file()

    def status(self):
        if self.synthetic:
            return {"devices": [{"device": "synthetic", "manufacturer": "ShopCam", "model": "Synthetic camera",
                                  "modes": [{k: v for k, v in self.synthetic_mode.items() if k != 'device'}]}],
                    "profile": read_json(self.root / 'camera-profile.json', self.synthetic_mode)}
        return {"devices": read_json(self.root / 'camera-inventory.json', []),
                "profile": read_json(self.root / 'camera-profile.json', {})}

    def apply(self, data):
        keys = MODE_KEYS
        if (type(data.get('rotation')) is not int or data['rotation'] not in (0, 90, 180, 270)
                or any(type(data.get(key)) is not bool for key in ('horizontal', 'vertical'))):
            raise OperationError('Use an available rotation and flip setting.')
        choice = {key: data.get(key) for key in keys}
        if any(type(choice[k]) is not int for k in keys[1:]):
            raise OperationError('Select a supported camera mode.')
        if not any(device['device'] == data.get('device') and choice in device['modes'] for device in self.status()['devices']):
            raise OperationError('That camera mode is unavailable.')
        profile = choice | {key: data[key] for key in ('device', 'rotation', 'horizontal', 'vertical')}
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
                return
            time.sleep(0.2)
        raise OperationError('Camera service is still checking the configuration.')


def start_stream(profile):
    return subprocess.Popen(['/usr/bin/ustreamer', '--device', profile['device'], '--host', '127.0.0.1',
                             '--port', '8080', '--format', profile['format'], '--resolution',
                             f"{profile['width']}x{profile['height']}", '--desired-fps', str(profile['fps']),
                             '--buffers', '3', '--device-timeout', '20'])


def stop_stream(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=7)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


class CaptureHealth:
    """Allow the capture driver's own reconnect before recycling a live child."""

    def __init__(self, now):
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
                print('Camera recovery: fresh frames after restart', flush=True)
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
            print(f'Camera health: {state}', flush=True)
            if timing:
                print('Camera timing: ' + json.dumps(timing, sort_keys=True), flush=True)
            self.status = state
        if present and self.attempts < 3 and now - self.last_progress >= 30 * 2 ** self.attempts:
            self.attempts += 1
            self.restart_attempts += 1
            self.restart_pending = True
            self.last_progress = now
            print(f'Camera recovery: restarting capture (attempt {self.attempts} of 3)', flush=True)
            return True
        return False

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


def ready(process, profile, diagnostics=None):
    diagnostics = diagnostics if diagnostics is not None else CaptureDiagnostics()
    camera = UstreamerCamera('http://127.0.0.1:8080/snapshot')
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


def change_stream(process, profile, selected, diagnostics=None):
    hardware = ('device', 'width', 'height', 'fps', 'format')
    if all(selected[key] == profile[key] for key in hardware):
        return process, None
    stop_stream(process)
    try:
        candidate = start_stream(selected)
    except OSError:
        candidate = None
    if candidate is not None:
        if ready(candidate, selected, diagnostics):
            return candidate, None
        stop_stream(candidate)
    restored = start_stream(profile)
    if ready(restored, profile, diagnostics):
        return restored, 'The selected camera did not become ready. The previous working profile was restored.'
    return restored, 'The selected camera did not become ready. The previous profile was selected. Check its USB connection.'


def supervise(root, default_device):
    import signal

    def terminate(_sig, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    state = root / 'camera-profile.json'
    request = root / 'camera-request.json'
    profile = read_json(state, {"device": default_device, "format": "MJPEG", "width": 960, "height": 720, "fps": 5,
                                "rotation": 0, "horizontal": False, "vertical": False})
    write_json(state, profile)
    process = start_stream(profile)
    camera = UstreamerCamera('http://127.0.0.1:8080/snapshot')
    health = CaptureHealth(time.monotonic())
    diagnostics = CaptureDiagnostics()
    last_scan = 0
    next_probe = 0
    try:
        while process.poll() is None:
            if time.monotonic() - last_scan >= 15:
                write_json(root / 'camera-inventory.json', inventory())
                last_scan = time.monotonic()
            change = read_json(request, None)
            if change:
                prior_process = process
                selected = change['profile']
                process, error = change_stream(process, profile, selected, diagnostics)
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
            if time.monotonic() >= next_probe:
                present = Path(profile['device']).exists()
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
                if before != health.summary() and CAMERA_HEALTH.parent.is_dir():
                    write_json(CAMERA_HEALTH, health.summary())
                if recover:
                    stop_stream(process)
                    process = start_stream(profile)
                next_probe = time.monotonic() + 2
            time.sleep(0.3)
        print(f'Camera capture exited with status {process.returncode}', flush=True)
    finally:
        stop_stream(process)


if __name__ == '__main__':
    supervise(Path(sys.argv[1]), sys.argv[2])
