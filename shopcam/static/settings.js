"use strict";

const $ = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="shopcam-token"]').content;
const camera = document.body.dataset.page === "camera";
const cameraQuery = document.body.dataset.cameraId === "secondary" ? "?camera=secondary" : "";
let loaded = false;
let busy = false;
let devices = [];
let deviceSignature;
let cameraLocked = true;
let preview;
let usbProfile = {};
let networkProfile = {};

function networkSelected() {
  return $("camera-source").value === "network";
}

function showSource() {
  const network = networkSelected();
  $("network-camera-fields").hidden = !network;
  $("usb-camera-fields").hidden = network;
  $("camera-url").required = network;
  const profile = network ? networkProfile : usbProfile;
  $("camera-name").value = profile.name || "";
  $("rotation").value = profile.rotation || 0;
  $("horizontal").checked = !!profile.horizontal;
  $("vertical").checked = !!profile.vertical;
  if (network) $("camera-url").value = profile.url || "";
  enable();
}

function message(text) {
  $("message").textContent = text || "";
  $("message").hidden = !text;
}

function setOptions(id, items, preferred) {
  $(id).replaceChildren(...items.map(([value, label]) => new Option(label, value)));
  if (items.some(([value]) => String(value) === String(preferred))) $(id).value = preferred;
}

function updateModes(preferred = {}) {
  const modes = devices.find((device) => device.device === $("device").value)?.modes || [];
  const resolutions = (mode) => `${mode.width}x${mode.height}`;
  const formats = [...new Set(modes.map((mode) => mode.format))];
  setOptions("format", formats.map((format) => [format, format]), preferred.format);
  const formatModes = modes.filter((mode) => mode.format === $("format").value);
  const sizes = [...new Set(formatModes.map(resolutions))];
  setOptions("resolution", sizes.map((size) => [size, size.replace("x", " × ")]), preferred.resolution);
  const rates = [...new Set(formatModes.filter((mode) => resolutions(mode) === $("resolution").value)
    .map((mode) => mode.fps))];
  setOptions("fps", rates.map((rate) => [rate, `${rate} fps`]), preferred.fps);
  enable();
}

function enable() {
  $("save").disabled = busy || !loaded || (camera && (cameraLocked ||
    (networkSelected() ? !$("camera-url").value.trim() : !$("fps").value)));
  if (!camera) $("clean").disabled = busy || !loaded;
}

async function request(path, data) {
  const options = data ? {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ShopCam-Token": token },
    body: JSON.stringify(data),
  } : {};
  const response = await fetch(path, { ...options, signal: AbortSignal.timeout(data ? 80000 : 3500) });
  if (response.status === 204) return {};
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || "ShopCam could not complete that action.");
  return result;
}

async function update() {
  try {
    if (camera) {
      const result = await request(`/api/camera${cameraQuery}`);
      const signature = JSON.stringify(result.devices);
      if (!loaded || signature !== deviceSignature) {
        const profile = result.profile;
        devices = result.devices;
        deviceSignature = signature;
        setOptions("device", devices.map((device) => [device.device, `${device.manufacturer} ${device.model}`]),
          loaded ? $("device").value : profile.device);
        updateModes(loaded ? selectedMode() :
          { ...profile, resolution: `${profile.width}x${profile.height}` });
        if (!loaded) {
          usbProfile = profile;
          networkProfile = result.network || {};
          $("camera-source-row").hidden = !result.network_supported;
          $("camera-source").value = networkProfile.url ? "network" : "usb";
          showSource();
        }
      }
      cameraLocked = result.locked;
      $("camera-lock").hidden = !result.locked;
      $("readiness").textContent = result.ready ? "Camera ready" : result.error || "Camera unavailable";
    } else {
      const { usage, settings } = await request("/api/storage");
      for (const key of ["total", "free", "videos", "sources", "interrupted", "active", "snapshots"]) {
        const bytes = usage[key];
        const unit = bytes >= 1024 ** 3 ? 1024 ** 3 : 1024 ** 2;
        $(key).textContent = bytes === 0 ? "0 B" :
          `${(bytes / unit).toFixed(2)} ${unit === 1024 ** 3 ? "GiB" : "MiB"}`;
      }
      $("low").hidden = !usage.low;
      if (!loaded) {
        $("reserve").value = settings.reserve_mib;
        $("cleanup").checked = settings.cleanup_frames;
        $("retention").value = settings.retention_days;
      }
    }
    loaded = true;
  } catch (error) {
    loaded = false;
    message(error.message);
  } finally {
    enable();
  }
}

function selectedMode() {
  return { format: $("format").value, resolution: $("resolution").value, fps: Number($("fps").value) };
}

async function change(path, body, success, reloadCamera = false) {
  if (busy) return;
  busy = true;
  enable();
  message(camera ? "Checking the camera configuration…" : "Saving…");
  try {
    const result = await request(path, body);
    message(success(result));
  } catch (error) {
    message(error.message);
  } finally {
    busy = false;
    if (reloadCamera) loaded = false;
    await update();
  }
}

$("settings-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (camera) {
    const common = { name: $("camera-name").value, rotation: Number($("rotation").value),
      horizontal: $("horizontal").checked, vertical: $("vertical").checked };
    if (networkSelected()) {
      change(`/api/camera${cameraQuery}`, { ...common, source: "network", url: $("camera-url").value.trim() },
        () => "Network camera settings applied.", true);
      return;
    }
    const { format, resolution, fps } = selectedMode();
    const [width, height] = resolution.split("x").map(Number);
    change(`/api/camera${cameraQuery}`, { ...common, source: "usb", device: $("device").value, format, width, height, fps },
      () => "Camera settings applied.", true);
  } else {
    const retention = Number($("retention").value);
    if (retention > 0 && !confirm(`Automatically delete completed recordings older than ${retention} days?`)) return;
    change("/api/storage", { reserve_mib: Number($("reserve").value), cleanup_frames: $("cleanup").checked,
      retention_days: retention }, () => "Storage settings saved.");
  }
});

if (camera) {
  $("camera-source").addEventListener("change", showSource);
  $("camera-url").addEventListener("input", enable);
  for (const id of ["device", "format", "resolution"]) {
    $(id).addEventListener("change", () => updateModes(selectedMode()));
  }
  async function updatePreview() {
    try {
      const result = await fetch(`/api/preview.jpg${cameraQuery}`, { signal: AbortSignal.timeout(1700) });
      if (!result.ok) throw new Error();
      const previous = preview;
      preview = URL.createObjectURL(await result.blob());
      $("preview").src = preview;
      $("preview").hidden = false;
      if (previous) URL.revokeObjectURL(previous);
    } catch {
      $("preview").hidden = true;
    } finally {
      setTimeout(updatePreview, 300);
    }
  }
  updatePreview();
} else {
  $("clean").addEventListener("click", () => {
    if (confirm("Remove source frames from recordings with a verified finished video?")) {
      change("/api/storage/cleanup", { confirmed: true }, (result) => `Removed ${result.removed} source frames.`);
    }
  });
}

async function poll() {
  if (!busy || camera) await update();
  setTimeout(poll, camera ? 1500 : 4000);
}
poll();
