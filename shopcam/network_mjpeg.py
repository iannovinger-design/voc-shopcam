"""Isolated HTTP MJPEG transport prototype for the recorder's camera feed."""
from email.message import Message
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address, IPv4Network
import threading
import time
from urllib.parse import urlsplit

from .camera import FrameReadError, _jpeg_ends_at_marker, ustreamer_now

PRIVATE = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
MAX_JPEG = 8 * 1024**2
HEADER_LIMIT = 4096
TIMEOUT = 1.5
MAX_PIXELS = 16_000_000
NETWORK_SELECTION = threading.Lock()


def _check_dimensions(jpeg):
    index = 2
    while index + 9 < len(jpeg):
        while jpeg[index] == 255:
            index += 1
        marker = jpeg[index]
        if marker in (0xc0, 0xc1, 0xc2):
            height = int.from_bytes(jpeg[index+4:index+6], "big")
            width = int.from_bytes(jpeg[index+6:index+8], "big")
            if 0 < width * height <= MAX_PIXELS:
                return
            break
        if marker in (0xda, 0xd9):
            break
        index += 1 + int.from_bytes(jpeg[index+1:index+3], "big")
    raise ValueError("Unsupported MJPEG image dimensions.")


def source_endpoint(url):
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii() or any(
        char.isspace() or ord(char) < 33 or ord(char) == 127 for char in url
    ):
        raise ValueError("Enter an HTTP camera URL on the local network.")
    parsed = urlsplit(url)
    if parsed.scheme != "http" or "@" in parsed.netloc or "#" in url:
        raise ValueError("Use a local HTTP camera URL without credentials or a fragment.")
    address = IPv4Address(parsed.hostname or "")
    if not any(address in network for network in PRIVATE):
        raise ValueError("Use the camera’s private IPv4 address.")
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    if target.startswith("//") or "\\" in target:
        raise ValueError("Invalid camera URL path.")
    port = 80 if parsed.port is None else parsed.port
    if port == 0:
        raise ValueError("Invalid camera port.")
    return str(address), port, target


class MultipartJpeg:
    def __init__(self, response):
        header = Message()
        header["Content-Type"] = response.getheader("Content-Type") or ""
        boundary = header.get_boundary()
        if (header.get_content_type() != "multipart/x-mixed-replace" or not boundary
                or not 1 <= len(boundary) <= 70 or any(not 33 <= ord(char) <= 126 for char in boundary)):
            raise ValueError("Expected an HTTP MJPEG stream with a multipart boundary.")
        self.response = response
        self.boundary = b"--" + boundary.encode("ascii")
        self.buffer = bytearray()

    def _fill(self, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for a complete JPEG part.")
        data = self.response.read1(65536)
        if not data:
            raise EOFError("The camera closed the stream.")
        self.buffer.extend(data)

    def _until(self, delimiter, limit, deadline, *, leave_delimiter=False):
        offset = 0
        while True:
            end = self.buffer.find(delimiter, offset)
            if 0 <= end <= limit:
                chunk = bytes(self.buffer[:end])
                del self.buffer[:end if leave_delimiter else end + len(delimiter)]
                return chunk
            if len(self.buffer) >= limit + len(delimiter):
                raise ValueError("Camera part exceeded the allowed size.")
            offset = max(0, len(self.buffer) - len(delimiter) + 1)
            self._fill(deadline)

    def read(self):
        deadline = time.monotonic() + 3
        line = self._until(b"\n", HEADER_LIMIT, deadline).rstrip(b"\r")
        if not line:
            line = self._until(b"\n", HEADER_LIMIT, deadline).rstrip(b"\r")
        if line != self.boundary:
            raise ValueError("Unexpected MJPEG multipart boundary.")
        headers = {}
        total = 0
        while True:
            line = self._until(b"\n", HEADER_LIMIT, deadline).rstrip(b"\r")
            if not line:
                break
            total += len(line) + 1
            key, sep, value = line.partition(b":")
            key = key.strip().lower()
            if total > HEADER_LIMIT or not sep or not key or key in headers:
                raise ValueError("Invalid MJPEG part headers.")
            headers[key] = value.strip()
        if headers.get(b"content-type", b"image/jpeg").lower() != b"image/jpeg":
            raise ValueError("The camera sent a non-JPEG part.")
        length = headers.get(b"content-length")
        if length is None:
            jpeg = self._until(b"\n" + self.boundary, MAX_JPEG + 1, deadline, leave_delimiter=True)
            if jpeg.endswith(b"\r"):
                jpeg = jpeg[:-1]
        else:
            if not length.isdigit() or len(length) > 8 or not 0 < int(length) <= MAX_JPEG:
                raise ValueError("Invalid MJPEG frame size.")
            size = int(length)
            while len(self.buffer) < size:
                self._fill(deadline)
            jpeg = bytes(self.buffer[:size])
            del self.buffer[:size]
        if len(jpeg) > MAX_JPEG:
            raise ValueError("MJPEG frame is too large.")
        cleaned = jpeg.rstrip(b"\x00")
        if not (len(jpeg) - len(cleaned) <= 7 and cleaned.startswith(b"\xff\xd8")
                and _jpeg_ends_at_marker(cleaned)):
            raise ValueError("The camera sent an incomplete or invalid JPEG.")
        _check_dimensions(cleaned)
        return cleaned


class NetworkMjpegCamera:
    label = "Network MJPEG camera"
    max_age = 2.5

    def __init__(self, url, *, connection_factory=HTTPConnection):
        self.address, self.port, self.target = source_endpoint(url)
        self.connection_factory = connection_factory
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.latest = None
        self.thread = None

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._pull, name="network-mjpeg", daemon=True)
            self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(6)

    def capture_time(self, received):
        return received

    def read(self):
        with self.lock:
            latest = self.latest
        if latest is None or ustreamer_now() - latest[0] > self.max_age:
            raise FrameReadError("network_camera_unavailable", "No recent network camera frame. Check the connection.")
        return latest

    def _pull(self):
        backoff = 0.5
        while not self.stop.is_set():
            connection = self.connection_factory(self.address, self.port, timeout=TIMEOUT)
            try:
                connection.connect()
                if connection.sock.getsockname()[0] == self.address:
                    raise ValueError("The camera address resolves to this appliance.")
                connection.request("GET", self.target, headers={"Accept": "multipart/x-mixed-replace"})
                with connection.getresponse() as response:
                    if response.status != 200:
                        raise ValueError("The network camera did not return HTTP 200.")
                    stream = MultipartJpeg(response)
                    while not self.stop.is_set():
                        jpeg = stream.read()
                        with self.lock:
                            self.latest = (ustreamer_now(), jpeg)
                        backoff = 0.5
            except (OSError, ValueError, EOFError, HTTPException):
                with self.lock:
                    self.latest = None
            finally:
                connection.close()
            self.stop.wait(backoff)
            backoff = min(8, backoff * 2)

class CameraSource:
    """Switch a lane between its existing USB provider and a persistent network stream."""

    def __init__(self, usb, settings):
        self.usb = usb
        self.label = usb.label
        self.network = None
        self.settings = settings
        self.network_url = None
        settings.source = self

    def start(self):
        profile = self.settings.network_profile()
        if profile:
            try:
                self.network = NetworkMjpegCamera(profile["url"])
                self.network_url = profile["url"]
                self.network.start()
            except (KeyError, ValueError):
                self.network = None

    def close(self):
        if self.network:
            self.network.close()

    def capture_time(self, stamp):
        return stamp

    def read(self):
        provider = self.network or self.usb
        return provider.read()

    def select_network(self, profile):
        from .camera_settings import write_json

        url = profile["url"]
        prior = self.network
        selected = prior if url == self.network_url and prior else NetworkMjpegCamera(url)
        selected.start()
        deadline = time.monotonic() + 8
        try:
            while True:
                try:
                    selected.read()
                    break
                except FrameReadError:
                    if time.monotonic() >= deadline:
                        raise ValueError("No fresh JPEGs arrived. Check the URL and close other camera viewers.") from None
                    time.sleep(0.12)
            write_json(self.settings.network_path, profile)
        except (OSError, ValueError):
            if selected is not prior:
                selected.close()
            raise
        self.network, self.network_url = selected, url
        if prior and prior is not selected:
            prior.close()

    def select_usb(self):
        self.settings.network_path.unlink(missing_ok=True)
        prior = self.network
        self.network, self.network_url = None, None
        if prior:
            prior.close()
