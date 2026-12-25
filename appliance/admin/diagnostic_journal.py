"""Bounded support events. Never forward raw journal text to the browser."""
from datetime import datetime, timezone
import json
import math
import re
import subprocess


CAMERA_LANE_SUFFIX = r"(?: \[(primary|secondary)\])?$"
SOURCES = {
    "camera": ("-u", "voc-shopcam-camera.service"),
    "application": ("-u", "voc-shopcam.service", "-u", "voc-shopcam-admin.service"),
    "kernel": ("_TRANSPORT=kernel",),
}
EVENTS = {
    "camera": ((r"Camera health: (fresh frames|stale frames|waiting for frames|device absent)" + CAMERA_LANE_SUFFIX, "Camera {1}"),
               (r"Camera recovery: restarting capture \(attempt ([1-3]) of 3\)" + CAMERA_LANE_SUFFIX, "Capture restart attempt {1} of 3"),
               (r"Camera recovery: fresh frames after restart" + CAMERA_LANE_SUFFIX, "Fresh frames after capture restart"),
               (r"Camera capture exited", "Capture process exited"),
               (r"Capturing started", "µStreamer started capture"),
               (r"Capturing stopped", "µStreamer stopped capture"),
               (r"(?:ERROR|fail).*?(?:timeout|buffer|device|video)", "µStreamer capture error")),
    "application": ((r"Render failed", "Recording render failed"),
                    (r"Failed|ERROR|Traceback|exception", "Application or administration error"),
                    (r"Started voc-shopcam", "ShopCam service started"),
                    (r"Stopped voc-shopcam", "ShopCam service stopped")),
    "kernel": ((r"under.?voltage|over.?current|throttl", "Power or throttling event"),
               (r"usb .*disconnect", "USB device disconnected"),
               (r"usb .*reset .*USB device", "USB device reset"),
               (r"(?:uvc|v4l2|xhci|usb).*(?:fail|error|timeout)", "USB or video driver error")),
}
REJECTIONS = {
    "oversized_payload", "invalid_jpeg_start", "invalid_jpeg_end", "incomplete_http", "http_timeout",
    "stale_timestamp", "non_advancing_timestamp", "negotiation_mismatch", "invalid_timestamp",
    "http_unavailable", "camera_offline", "not_jpeg",
}


def safe_mode(mode):
    if not isinstance(mode, dict):
        return {}
    result = {key: mode[key] for key in ("width", "height") if type(mode.get(key)) is int and 0 < mode[key] <= 65535}
    if mode.get("format") in ("MJPEG", "YUYV", "other"):
        result["format"] = mode["format"]
    fps = mode.get("fps")
    if type(fps) in (int, float) and 0 < fps <= 1000:
        result["fps"] = fps
    if type(mode.get("rotation")) is int and mode["rotation"] in (0, 90, 180, 270):
        result["rotation"] = mode["rotation"]
    result.update({key: mode[key] for key in ("horizontal", "vertical") if type(mode.get(key)) is bool})
    return result


def rejected_frame(message):
    try:
        data = json.loads(message.removeprefix("Camera rejected: "))
        if not isinstance(data, dict) or not isinstance(data.get("reason"), str) or data["reason"] not in REJECTIONS:
            return None
        event = {"event": "Camera frame rejected", "reason": data["reason"]}
        if data.get("camera") in ("primary", "secondary"):
            event["camera"] = data["camera"]
        for key in ("requested", "negotiated"):
            mode = safe_mode(data.get(key))
            if mode:
                event[key] = mode
        event.update({key: data[key] for key in ("payload_bytes", "frame_size_limit")
                      if type(data.get(key)) is int and 0 <= data[key] <= 64 * 1024 * 1024})
        snapshot_size = safe_mode({key: data.get(key) for key in ("width", "height")})
        if snapshot_size:
            event["snapshot_size"] = snapshot_size
        age = data.get("frame_age_seconds")
        if type(age) in (int, float) and -86400 <= age <= 86400:
            event["frame_age_seconds"] = age
        return event
    except (ValueError, OverflowError):
        return None


def classify(source, row):
    message = row.get("MESSAGE")
    if not isinstance(message, str):
        return None
    event = None
    if source == "camera" and message.startswith("Camera rejected: "):
        event = rejected_frame(message)
    if source == "camera" and message.startswith("Camera timing: "):
        try:
            observed = json.loads(message.removeprefix("Camera timing: "))
            if isinstance(observed, dict):
                timing = {key: value for key, value in observed.items()
                          if key in {"grab_age", "encode_end", "expose_end", "send"}
                          and type(value) in (int, float) and math.isfinite(value) and abs(value) <= 86400}
                event = {"event": "Camera frame timing", "timing_seconds": timing}
                if observed.get("camera") in ("primary", "secondary"):
                    event["camera"] = observed["camera"]
        except (ValueError, OverflowError):
            pass
    if event is None:
        for pattern, label in EVENTS[source]:
            match = re.search(pattern, message, re.IGNORECASE)
            if match:
                event = {"event": label.replace("{1}", match[1].lower()) if "{1}" in label else label}
                if source == "camera" and pattern.endswith(CAMERA_LANE_SUFFIX) and match.groups()[-1]:
                    event["camera"] = match.groups()[-1].lower()
                break
    if event is None:
        return None
    try:
        timestamp = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"]) / 1_000_000, timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None
    return {"source": source, "time": timestamp, **event}


def recent_events():
    events, missing = [], []
    for source, match in SOURCES.items():
        pattern = "|".join(rule for rule, _ in EVENTS[source])
        if source == "camera":
            pattern += "|^Camera timing: |^Camera rejected: "
        try:
            result = subprocess.run(["/usr/bin/journalctl", "--no-pager", "--utc", "--since=-48h",
                                     "--output=json", "--output-fields=MESSAGE", "--lines=16",
                                     "--case-sensitive=no", f"--grep={pattern}", *match], check=True,
                                    capture_output=True, timeout=1.5)
            for line in result.stdout.splitlines():
                event = classify(source, json.loads(line))
                if event:
                    events.append(event)
        except (OSError, subprocess.SubprocessError, ValueError):
            missing.append(source)
    return {"events": sorted(events, key=lambda row: row["time"], reverse=True),
            "unavailable_sources": missing, "hours": 48, "limit_per_source": 16}
