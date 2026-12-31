"use strict";

const $ = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="shopcam-token"]').content;
let latest = null;
let busy = false;
let connected = false;
let statusRequest = 0;
let librarySignature = null;
let defaultsLoaded = false;

function status(element, text, kind = "") {
  element.classList.remove("good", "warning", "recording");
  if (kind) element.classList.add(kind);
  element.lastElementChild.textContent = text;
}

function duration(seconds) {
  const whole = Math.floor(seconds || 0);
  const pad = (n) => String(n).padStart(2, "0");
  const time = `${pad(Math.floor(whole / 60) % 60)}:${pad(whole % 60)}`;
  return whole >= 3600 ? `${Math.floor(whole / 3600)}:${time}` : time;
}

function storageSize(bytes) {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GiB`;
  if (bytes < 1024 ** 2) return `${Math.max(1, Math.round(bytes / 1024))} KiB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
}

function notice(message, state = "warning") {
  $("message").textContent = message || "";
  $("message").hidden = !message;
  $("message").dataset.feedback = state;
}

function actionButton(label, listener) {
  const button = document.createElement("button");
  button.className = "quiet";
  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", listener);
  return button;
}

function openPlayer(take) {
  $("clip-title").textContent = take.name;
  $("clip-video").src = `/recordings/${take.id}/video`;
  $("player").showModal();
}

$("player").addEventListener("close", () => {
  $("clip-video").pause();
  $("clip-video").removeAttribute("src");
  $("clip-video").load();
});

function renderLibrary(takes) {
  const filter = $("library-search").value.trim().toLocaleLowerCase();
  const sort = $("library-sort").value;
  const compare = {
    date: (a, b) => b.started_at.localeCompare(a.started_at),
    name: (a, b) => a.name.localeCompare(b.name),
    duration: (a, b) => b.elapsed - a.elapsed,
    size: (a, b) => b.output_bytes - a.output_bytes,
  };
  takes = takes.filter((take) => take.name.toLocaleLowerCase().includes(filter)).sort(compare[sort]);
  const signature = JSON.stringify([filter, sort, takes]);
  if (signature === librarySignature) return;
  librarySignature = signature;
  $("empty-library").hidden = takes.length > 0;
  $("empty-library").textContent = filter ? "No recordings match your search." :
    "Completed recordings and takes you can recover will appear here.";
  const fragment = document.createDocumentFragment();
  for (const take of takes) {
    const row = document.createElement("article");
    row.className = "library-row";
    const info = document.createElement("div");
    const title = document.createElement("h3");
    title.className = "take-title";
    title.textContent = take.name;
    const meta = document.createElement("div");
    meta.className = "take-meta";
    const date = new Date(take.started_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    const file = take.state === "ready" ? ` · ${(take.frames / take.fps).toFixed(1)} s video · ${storageSize(take.output_bytes)}` : "";
    meta.textContent = `${date} · ${duration(take.elapsed)} recorded · ${take.frames} frames · ${take.fps} fps${file}`;
    if (take.camera_name) meta.textContent += ` · ${take.camera_name}`;
    if (take.session_id) meta.textContent += ` · Linked · ${take.missing_slots} missing slots`;
    info.append(title, meta);
    if (take.detail) {
      const detail = document.createElement("div");
      detail.className = take.state === "ready" ? "take-detail" : "take-detail warning";
      detail.textContent = take.detail;
      info.append(detail);
    }
    const badge = document.createElement("span");
    badge.className = "status";
    badge.append(document.createElement("i"), document.createElement("span"));
    const names = { ready: take.partial ? "Recovered clip" : "Ready", queued: "Queued",
      rendering: "Rendering", interrupted: "Interrupted", failed: "Render failed" };
    status(badge, names[take.state] || take.state, take.state === "ready" ? "good" : "warning");
    const actions = document.createElement("div");
    actions.className = "row-actions";
    if (take.state === "ready") {
      actions.append(actionButton("Play", () => openPlayer(take)));
      const download = document.createElement("a");
      download.className = "quiet";
      download.href = `/recordings/${take.id}/download`;
      download.textContent = "Download";
      actions.append(download);
    } else if (["failed", "interrupted"].includes(take.state) && take.frames > 0) {
      actions.append(actionButton(take.state === "failed" ? "Retry render" : "Recover clip",
        () => change(`/api/recordings/${take.id}/recover`)));
    }
    actions.append(actionButton("Rename", () => {
      const name = window.prompt("Recording name", take.name);
      if (name !== null) change(`/api/recordings/${take.id}/rename`, { name });
    }));
    if (take.state === "ready" || (["interrupted", "failed"].includes(take.state) && !take.frames)) {
      actions.append(actionButton("Delete", () => {
        if (window.confirm(`Permanently delete “${take.name}” and its saved files?`)) {
          change(`/api/recordings/${take.id}/delete`, { confirmed: true });
        }
      }));
    }
    row.append(info, badge, actions);
    fragment.append(row);
  }
  $("library").replaceChildren(fragment);
}

function enableControls() {
  enableDualControls();
  $("start").disabled = busy || !connected || !latest || !latest.camera.ready || latest.storage.low ||
    !!latest.active || latest.configuring_camera;
  $("stop").disabled = busy || !connected || !latest || !latest.active;
  $("take-snapshot").disabled = busy || !connected || !latest?.camera.ready ||
    latest.storage.low || latest.configuring_camera;
}

function draw(data) {
  drawDual(data);
  const active = data.active;
  if (!defaultsLoaded) {
    $("interval").value = data.settings.interval;
    $("playback-rate").value = data.settings.fps;
    defaultsLoaded = true;
    showSpeed();
  }
  $("camera-mode").textContent = data.dual_available ? "" : data.camera.label;
  status($("camera-state"), data.camera.ready ? "Camera ready" : "Camera unavailable", data.camera.ready ? "good" : "warning");
  status($("record-state"), active ? "Recording" : "Idle", active ? "recording" : "");
  $("record-form").hidden = !!active;
  $("current-recording").hidden = !active;
  $("active-title").textContent = active ? active.name : "";
  $("elapsed").textContent = duration(active?.elapsed);
  $("frames").textContent = String(active?.frames || 0);
  $("estimate").textContent = `${active ? (active.frames / active.fps).toFixed(1) : "0.0"} s`;
  $("active-speed").textContent = active ? `Estimated playback speed ${active.interval * active.fps}×` : "";
  $("capture-warning").textContent = data.capture_warning || "";
  $("capture-warning").hidden = !data.capture_warning;
  $("storage-text").textContent = `${storageSize(data.storage.free)} free of ${storageSize(data.storage.total)}`;
  $("storage-meter").value = Math.round(100 * (1 - data.storage.free / data.storage.total));
  $("storage-meter").hidden = false;
  $("storage-warning").textContent = data.storage.low ? "Storage is low. Free space before recording, rendering or taking snapshots." : "";
  $("storage-warning").hidden = !data.storage.low;
  const rendering = data.recordings.filter((take) => take.state === "rendering").length;
  const queued = data.recordings.filter((take) => take.state === "queued").length;
  $("queue").textContent = [rendering && `${rendering} rendering`, queued && `${queued} queued`].filter(Boolean).join(" · ") || "Render queue idle";
  renderLibrary(data.recordings);
  enableControls();
}

async function refresh() {
  const sequence = ++statusRequest;
  try {
    const response = await fetch("/api/status", { signal: AbortSignal.timeout(2500) });
    if (response.headers.get("X-ShopCam-Maintenance") === "1") {
      location.replace("/system");
      return;
    }
    if (response.status === 401) {
      location.replace("/login");
      return;
    }
    if (!response.ok) throw new Error("Status unavailable");
    const data = await response.json();
    if (sequence !== statusRequest) return;
    latest = data;
    connected = true;
    status($("connection"), "ShopCam online", "good");
    draw(data);
  } catch {
    if (sequence !== statusRequest) return;
    connected = false;
    status($("connection"), "ShopCam disconnected", "warning");
    enableControls();
  }
}

async function change(path, payload) {
  if (busy) return;
  busy = true;
  enableControls();
  notice(null);
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-ShopCam-Token": token },
      body: JSON.stringify(payload || {}),
      signal: AbortSignal.timeout(4500),
    });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(result.error || "ShopCam could not complete that action.");
    }
    if (path === "/api/recordings") $("take-name").value = "";
    if (path.endsWith("/stop")) notice("Recording stopped. Check the render queue for its video.");
    return true;
  } catch (error) {
    notice(error.name === "TimeoutError" ? "The request timed out. Check ShopCam before retrying." : error.message);
    return false;
  } finally {
    busy = false;
    await refresh();
    enableControls();
  }
}

function showSpeed() {
  $("playback-speed").textContent = `Estimated playback speed ${$("interval").value * $("playback-rate").value}×`;
}
$("interval").addEventListener("change", showSpeed);
$("playback-rate").addEventListener("change", showSpeed);
$("library-search").addEventListener("input", () => latest && renderLibrary(latest.recordings));
$("library-sort").addEventListener("change", () => latest && renderLibrary(latest.recordings));
$("record-form").addEventListener("submit", (event) => {
  event.preventDefault();
  change("/api/recordings", { name: $("take-name").value, interval: Number($("interval").value),
    fps: Number($("playback-rate").value) });
});
$("stop").addEventListener("click", () => {
  if (latest?.active) change(`/api/recordings/${latest.active.id}/stop`);
});

async function refreshSnapshots() {
  try {
    const response = await fetch("/api/snapshots", { signal: AbortSignal.timeout(4500) });
    if (!response.ok) throw new Error("Could not load snapshots.");
    const { items } = await response.json();
    const fragment = document.createDocumentFragment();
    for (const item of items) {
      const title = item.name || "Workshop snapshot";
      const date = new Date(item.captured_at).toLocaleString([], { dateStyle: "medium", timeStyle: "medium" });
      const row = document.createElement("article");
      row.className = "library-row snapshot-row";
      const info = document.createElement("div");
      const name = document.createElement("h3");
      name.className = "take-title";
      name.textContent = title;
      const details = document.createElement("p");
      details.className = "take-meta";
      details.textContent = `${date} · ${storageSize(item.size)}`;
      info.append(name, details);
      const actions = document.createElement("div");
      actions.className = "row-actions";
      const media = `/snapshots/${item.id}`;
      const download = document.createElement("a");
      download.className = "quiet";
      download.href = `${media}/download`;
      download.textContent = "Download";
      actions.append(actionButton("Preview", () => {
        $("snapshot-title").textContent = title;
        $("snapshot-image").src = `${media}/image`;
        $("snapshot-player").showModal();
      }), download, actionButton("Rename", async () => {
        const proposed = window.prompt("Snapshot name", item.name);
        if (proposed !== null && await change(`/api${media}/rename`, { name: proposed })) refreshSnapshots();
      }), actionButton("Delete", async () => {
        if (window.confirm(`Permanently delete “${title}”?`) &&
            await change(`/api${media}/delete`, { confirmed: true })) refreshSnapshots();
      }));
      row.append(info, actions);
      fragment.append(row);
    }
    $("snapshot-library").replaceChildren(fragment);
    $("empty-snapshots").hidden = items.length > 0;
    $("empty-snapshots").textContent = "Saved snapshots will appear here.";
  } catch {
    $("empty-snapshots").hidden = false;
    $("empty-snapshots").textContent = "Could not load the snapshot library. Reload ShopCam to try again.";
  }
}

$("snapshot-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (await change("/api/snapshots", { name: $("snapshot-name").value })) {
    $("snapshot-name").value = "";
    notice("Snapshot saved.", "success");
    refreshSnapshots();
  }
});
$("snapshot-player").addEventListener("close", () => $("snapshot-image").removeAttribute("src"));


const lanes = ["primary", "secondary"];
const cameraPreviews = new Map();

function enableDualControls() {
  if (!latest?.dual_available) return;
  const blocked = busy || !connected || latest.storage.low;
  for (const lane of lanes) {
    const prefix = `dual-${lane}`;
    const camera = latest.cameras[lane];
    $(`${prefix}-start`).disabled = blocked || !camera.ready || !!camera.active || camera.configuring;
    $(`${prefix}-stop`).disabled = busy || !connected || !camera.active;
    $(`${prefix}-snapshot`).disabled = blocked || !camera.ready || camera.configuring;
  }
  $("dual-linked-start").disabled = blocked ||
    lanes.some(lane => {
      const camera = latest.cameras[lane];
      return !camera.ready || !!camera.active || camera.configuring;
    });
  $("dual-linked-stop").disabled = busy || !connected || !latest.linked;
}

function drawDual(data) {
  $("single-workspace").hidden = data.dual_available;
  let workspace = $("dual-workspace");
  if (!data.dual_available) {
    if (workspace) workspace.hidden = true;
    return;
  }
  if (!workspace) {
    const template = $("dual-layout");
    template.after(template.content.cloneNode(true));
    workspace = $("dual-workspace");
    bindDualControls();
  }
  workspace.hidden = false;
  for (const lane of lanes) {
    const prefix = `dual-${lane}`;
    const camera = data.cameras[lane];
    const active = camera.active;
    $(`${prefix}-title`).textContent = camera.label;
    status($(`${prefix}-status`), camera.ready ? "Camera ready" : "Camera unavailable",
      camera.ready ? "good" : "warning");
    $(`${prefix}-form`).hidden = !!active;
    $(`${prefix}-current`).hidden = !active;
    $(`${prefix}-active-title`).textContent = active?.name || "";
    $(`${prefix}-stop`).hidden = !!active?.session_id;
    $(`${prefix}-elapsed`).textContent = duration(active?.elapsed);
    $(`${prefix}-frames`).textContent = String(active ? active.frames - active.missing_slots : 0);
    $(`${prefix}-missing`).textContent = String(active?.missing_slots || 0);
    const error = camera.warning || (!camera.ready && camera.error) || "";
    $(`${prefix}-error`).textContent = error;
    $(`${prefix}-error`).hidden = !error;
  }
  $("dual-linked-form").hidden = !!data.linked;
  $("dual-linked-stop").hidden = !data.linked;
}

function bindRecording(prefix, path) {
  $(`${prefix}-form`).addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = $(`${prefix}-name`);
    if (await change(path, {
      name: name.value,
      interval: Number($(`${prefix}-interval`).value),
      fps: Number($(`${prefix}-fps`).value),
    })) name.value = "";
  });
}

function bindDualControls() {
  for (const lane of lanes) {
    const prefix = `dual-${lane}`;
    bindRecording(prefix, `/api/recordings?camera=${lane}`);
    $(`${prefix}-stop`).addEventListener("click", () => {
      const active = latest?.cameras[lane].active;
      if (active) change(`/api/recordings/${active.id}/stop`);
    });
    $(`${prefix}-snapshot`).addEventListener("click", async () => {
      if (await change(`/api/snapshots?camera=${lane}`)) {
        notice("Snapshot saved.", "success");
        refreshSnapshots();
      }
    });
  }
  bindRecording("dual-linked", "/api/linked");
  $("dual-linked-stop").addEventListener("click", () => {
    if (latest?.linked) change(`/api/linked/${latest.linked}/stop`);
  });
}

async function loadPreview(key, path, image, message) {
  try {
    const response = await fetch(path, { signal: AbortSignal.timeout(1700) });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(result.error || "Waiting for a camera frameâ€¦");
    }
    const sequence = response.headers.get("X-Frame-Sequence");
    const previous = cameraPreviews.get(key);
    if (sequence !== previous?.sequence || !previous?.url) {
      const url = URL.createObjectURL(await response.blob());
      image.src = url;
      if (previous) URL.revokeObjectURL(previous.url);
      cameraPreviews.set(key, { url, sequence });
    } else if (response.body) {
      await response.body.cancel();
    }
    image.hidden = false;
    message.hidden = true;
  } catch (error) {
    cameraPreviews.delete(key);
    if (image.src) URL.revokeObjectURL(image.src);
    image.removeAttribute("src");
    image.hidden = true;
    message.hidden = false;
    message.textContent = error.name === "TimeoutError" || error instanceof TypeError ?
      "Preview disconnected. Retryingâ€¦" : error.message;
  }
}

async function refreshPreview() {
  if (latest?.dual_available) {
    await Promise.all(lanes.map(lane => loadPreview(lane, `/api/preview.jpg?camera=${lane}`,
      $(`dual-${lane}-preview`), $(`dual-${lane}-preview-message`))));
  } else {
    await loadPreview("single", "/api/preview.jpg", $("preview-image"), $("preview-message"));
  }
  setTimeout(refreshPreview, 200);
}


async function updateStatus() {
  await refresh();
  setTimeout(updateStatus, 650);
}

updateStatus();
refreshPreview();
refreshSnapshots();
