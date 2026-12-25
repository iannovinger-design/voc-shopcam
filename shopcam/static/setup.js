"use strict";

const byId = (id) => document.getElementById(id);
const feedback = window.shopcamFeedback;
const token = document.querySelector('meta[name="shopcam-token"]').content;
let camera;
let snapshot;
let waiting = false;
let finishing = false;
let complete = false;
let initialized = false;
let privateIp;
const device = byId("device");
const mode = byId("mode");

function note(text, kind) {
  feedback.message(byId("message"), text, kind);
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ShopCam-Token": token },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, { ...options, signal: AbortSignal.timeout(body === undefined ? 5000 : 80000) });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data.error || "ShopCam could not complete this request.");
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? {} : response.json();
}

function modes() {
  return camera?.devices.find((item) => item.device === device.value)?.modes || [];
}

function renderModes(preferred) {
  mode.replaceChildren(...modes().map((item, index) =>
    new Option(`${item.format} · ${item.width} × ${item.height} · ${item.fps} fps`, String(index))));
  const index = modes().findIndex((item) => ["format", "width", "height", "fps"]
    .every((field) => item[field] === preferred?.[field]));
  if (index >= 0) mode.value = index;
}

function renderCamera(next) {
  const prior = modes()[Number(mode.value)];
  const selected = device.value || next.profile?.device;
  const changed = JSON.stringify(camera?.devices) !== JSON.stringify(next.devices);
  camera = next;
  if (changed) {
    device.replaceChildren(...next.devices.map((item) =>
      new Option(`${item.manufacturer} ${item.model}`, item.device)));
    if (next.devices.some((item) => item.device === selected)) device.value = selected;
    renderModes(prior || next.profile);
  }
  byId("camera-status").textContent = next.ready ? "Camera ready" : next.error || "Waiting for a camera.";
  const preview = byId("setup-preview");
  preview.hidden = !next.ready;
  if (next.ready) preview.src = `/api/preview.jpg?t=${Date.now()}`;
}

function renderStatus(info, capture) {
  privateIp = info.addresses?.find((address) => /^\d+\.\d+\.\d+\.\d+$/.test(address));
  if (!initialized) {
    initialized = true;
    byId("hostname").value = info.hostname;
    note("Ready to configure.", "info");
  }
  const statuses = {
    Hardware: info.model || "Unavailable",
    Network: info.addresses?.join(", ") || "Local connection",
    Storage: `${(info.storage.free / 1024 ** 3).toFixed(1)} GiB available`,
  };
  const rows = Object.entries(statuses).map(([label, value]) => {
    const line = document.createElement("div");
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = value;
    line.append(term, description);
    return line;
  });
  byId("device-status").replaceChildren(...rows);
  snapshot = capture;
  const take = capture.recordings.find((recording) => recording.name === "Setup test recording");
  const video = byId("test-video");
  if (take?.state === "ready") {
    const url = `/recordings/${take.id}/video`;
    if (video.getAttribute("src") !== url) video.src = url;
    video.hidden = false;
  }
  byId("test-status").textContent = capture.active ? "Recording a test clip. Select Stop to render it." :
    take?.state === "ready" ? "Test recording ready to play." :
      take?.state === "rendering" || take?.state === "queued" ? "Rendering the test recording…" : "";
  controls(info);
}

function controls(info) {
  byId("apply-camera").disabled = waiting || finishing || camera?.locked || !modes().length;
  byId("test-start").disabled = waiting || finishing || !camera?.ready || !!snapshot?.active || !!info?.storage.low;
  byId("test-stop").disabled = waiting || finishing || !snapshot?.active;
  byId("finish").disabled = waiting || finishing || !info?.admin_available || info.busy;
}

function completed() {
  complete = true;
  byId("setup-form").hidden = true;
  byId("finished").hidden = false;
  note("Initial setup is complete. Sign in using the administrator account you chose.", "success");
}

async function poll() {
  if (complete) return;
  try {
    const info = await api("/api/system");
    if (finishing) {
      if (info.operation.state === "failed") {
        finishing = false;
        note(info.operation.detail, "error");
      } else if (info.operation.state === "complete") {
        completed();
        return;
      }
    }
    const [cameraStatus, capture] = await Promise.all([api("/api/camera"), api("/api/status")]);
    renderCamera(cameraStatus);
    renderStatus(info, capture);
  } catch (error) {
    if (finishing && error.status === 401) completed();
    else if (!finishing) note("Waiting for appliance status. The browser will retry.", "warning");
  } finally {
    if (!complete) setTimeout(poll, 1800);
  }
}

async function change(path, body) {
  waiting = true;
  controls();
  try {
    await api(path, body);
  } catch (error) {
    note(error.message, "error");
  } finally {
    waiting = false;
  }
}

device.addEventListener("change", () => renderModes());
byId("camera-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const selected = modes()[Number(mode.value)];
  if (selected) change("/api/camera", { ...selected, device: device.value, rotation: 0, horizontal: false, vertical: false });
});
byId("test-start").addEventListener("click", () =>
  change("/api/recordings", { name: "Setup test recording", interval: 1, fps: 25 }));
byId("test-stop").addEventListener("click", () => {
  if (snapshot?.active) change(`/api/recordings/${snapshot.active.id}/stop`, {});
});
feedback.visibility(byId("show-password"), ["setup-code", "new-password", "confirmation"].map(byId));
byId("setup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = {
    hostname: byId("hostname").value.trim().toLowerCase(), username: byId("username").value.trim(),
    password: byId("setup-code").value, new: byId("new-password").value,
    confirmation: byId("confirmation").value, confirmed: true,
  };
  try {
    feedback.password(payload.new, payload.confirmation);
    if (!/^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$/.test(payload.hostname)) {
      throw new Error("Use up to 32 lowercase letters, numbers or hyphens for the device name.");
    }
    finishing = true;
    controls();
    const ipOrigin = /^\d+\.\d+\.\d+\.\d+$/.test(location.hostname);
    byId("new-site").href = ipOrigin ? location.origin + "/" : `https://${payload.hostname}.local/`;
    note("Saving your settings. The HTTPS connection may restart briefly.", "info");
    await api("/api/setup/finish", payload);
    for (const name of ["setup-code", "new-password", "confirmation"]) byId(name).value = "";
    if (privateIp && !ipOrigin) {
      byId("fallback-site").href = `https://${privateIp}/`;
      byId("fallback").hidden = false;
    }
    byId("finished").hidden = false;
    note("Settings are being applied. Open ShopCam at the address below when it comes back online.", "info");
  } catch (error) {
    finishing = false;
    note(error.message, "error");
    form.querySelector("#finish").disabled = false;
  }
});
poll();
