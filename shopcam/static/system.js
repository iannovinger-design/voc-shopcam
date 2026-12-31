"use strict";

const $ = (id) => document.getElementById(id);
const feedback = window.shopcamFeedback;
const statusMessage = (text, kind = "info") => feedback.message($("status"), text, kind);
let token = document.querySelector('meta[name="shopcam-token"]').content;
let release;
let action;
let disconnected = false;
let submitted = false;
let suggestedLinuxUsername = "";
const buttons = [...document.querySelectorAll("[data-action]")];
const install = buttons.find((button) => button.dataset.action === "install");

function localTime(value) {
  return typeof value === "number" ? new Date(value * 1000).toLocaleString() : undefined;
}

function bytes(value) {
  return value === undefined ? "—" : `${(value / 1024 ** 3).toFixed(2)} GiB`;
}

function render(data) {
  const metrics = {
    Installed: data.installed,
    Available: release?.version || "Check for updates",
    Device: data.model,
    "Operating system": data.os,
    CPU: data.cpu_pct === undefined ? undefined : `${data.cpu_pct}%`,
    Temperature: data.temperature_c === undefined ? undefined : `${data.temperature_c.toFixed(1)} °C`,
    Memory: data.memory && `${bytes((data.memory.total_kib - data.memory.available_kib) * 1024)} used`,
    Storage: `${bytes(data.storage.free)} free of ${bytes(data.storage.total)}`,
    Uptime: data.uptime_seconds === undefined ? undefined : `${Math.floor(data.uptime_seconds / 60)} min`,
    Hostname: data.hostname,
    Addresses: data.addresses?.join(", "),
    Camera: data.camera_ready ? "Ready" : "Unavailable",
  };
  if (data.camera_health) {
    const camera = data.camera_health;
    metrics["Last camera frame"] = localTime(camera.last_frame_unix);
    metrics["Frame age"] = typeof camera.age_seconds === "number" ? `${camera.age_seconds.toFixed(2)} s` : undefined;
    metrics["Camera interruptions"] = camera.interruptions?.toString();
    metrics["Capture restart attempts"] = camera.restart_attempts?.toString();
    metrics["Automatic camera recoveries"] = camera.recoveries?.toString();
    metrics["Last automatic recovery"] = localTime(camera.last_recovery_unix);
  }
  if (data.ssh?.username) {
    const address = data.addresses?.find(value => /^\d+\.\d+\.\d+\.\d+$/.test(value)) || data.hostname;
    metrics.SSH = data.ssh.enabled ? "Enabled" : "Disabled";
    metrics["Linux username"] = data.ssh.username;
    if (address) metrics["Connect by SSH"] = `ssh ${data.ssh.username}@${address}`;
  }
  suggestedLinuxUsername = data.ssh?.suggested_username || "";
  for (const [name, state] of Object.entries(data.services || {})) metrics[name] = state;
  $("metrics").replaceChildren(...Object.entries(metrics).map(([label, value]) => {
    const row = document.createElement("div");
    const title = document.createElement("dt");
    const field = document.createElement("dd");
    title.textContent = label;
    field.textContent = value || "—";
    row.append(title, field);
    return row;
  }));
  $("issues").textContent = [
    data.issues.camera_unavailable && "Camera unavailable",
    data.issues.storage_low && "Storage below reserve",
    data.issues.failed_renders && `${data.issues.failed_renders} failed renders`,
    ...data.recent_errors.map((entry) => `${entry.issue} · ${new Date(entry.time).toLocaleString()}`),
  ].filter(Boolean).join(" · ");
  $("availability").textContent = data.busy ? "Finish recording, rendering or maintenance first." :
    (data.admin_available ? "" : "Appliance administration is unavailable in this environment.");
  buttons.forEach((button) => {
    button.disabled = submitted || !data.admin_available || data.busy ||
      (button === install && (!release || release.version === data.installed));
  });
  $("check").disabled = submitted || !data.admin_available;
  if ($("transport-mode")) {
    $("transport-mode").textContent = data.transport === "https" ? "HTTPS enabled" :
      "Trusted local network. HTTP is unencrypted.";
    $("secure-onboarding").hidden = data.transport !== "pending";
    buttons.find((button) => button.dataset.action === "enable_https").hidden = data.transport !== "http";
    buttons.find((button) => button.dataset.action === "rollback").hidden = !data.previous_release;
    buttons.find((button) => button.dataset.action === "ssh_enable").hidden = !data.ssh?.username || data.ssh.enabled;
    buttons.find((button) => button.dataset.action === "ssh_disable").hidden = !data.ssh?.username || !data.ssh.enabled;
    buttons.find((button) => button.dataset.action === "ssh_setup").hidden = !data.ssh?.setup_available;
  }
  if (data.operation.detail && (!submitted || data.operation.state === "failed")) {
    const kind = { failed: "error", complete: "success" }[data.operation.state] || "info";
    statusMessage(data.operation.detail, kind);
  }
}

$("diagnostic-logs")?.addEventListener("toggle", async (event) => {
  if (!event.target.open) return;
  const status = $("diagnostic-status");
  status.textContent = "Reading recent events…";
  try {
    const response = await fetch("/api/system/logs", { signal: AbortSignal.timeout(6500) });
    if (!response.ok) throw new Error();
    const result = await response.json();
    $("diagnostic-events").replaceChildren(...result.events.map((item) => {
      const row = document.createElement("li");
      const reason = item.reason ? ` · ${item.reason.replaceAll("_", " ")}` : "";
      const camera = { primary: " · Camera 1", secondary: " · Camera 2" }[item.camera] || "";
      row.textContent = `${new Date(item.time).toLocaleString()} · ${item.source}${camera} · ${item.event}${reason}`;
      return row;
    }));
    status.textContent = result.unavailable_sources.length ? `Unavailable sources: ${result.unavailable_sources.join(", ")}` :
      (result.events.length ? "Showing recent sanitized events." : "No matching events in the past 48 hours.");
  } catch {
    status.textContent = "Diagnostic logs are temporarily unavailable.";
  }
});

async function poll() {
  try {
    const reply = await fetch("/api/system", { signal: AbortSignal.timeout(4000) });
    if (reply.headers.get("X-ShopCam-Maintenance") === "1") {
      location.replace("/system");
      return;
    }
    if (reply.status === 401) {
      location.replace("/login");
      return;
    }
    if (!reply.ok) throw new Error();
    if (disconnected) {
      const page = await fetch("/system", { signal: AbortSignal.timeout(4000) });
      const documentText = new DOMParser().parseFromString(await page.text(), "text/html");
      const refreshed = documentText.querySelector('meta[name="shopcam-token"]')?.content;
      if (refreshed) token = refreshed;
      statusMessage("Connected to ShopCam.", "success");
      disconnected = false;
    }
    render(await reply.json());
  } catch {
    disconnected = true;
    buttons.forEach((button) => { button.disabled = true; });
    $("check").disabled = true;
    statusMessage("ShopCam is offline. Trying to reconnect…", "warning");
  } finally {
    setTimeout(poll, 2500);
  }
}

async function send(payload) {
  const reply = await fetch("/api/system/operation", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ShopCam-Token": token },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(8000),
  });
  const result = await reply.json();
  if (!reply.ok) throw new Error(result.error || "Operation rejected.");
  return result;
}

$("channel").addEventListener("change", () => {
  release = null;
  install.hidden = true;
  $("release").textContent = "";
});
$("check").addEventListener("click", async () => {
  submitted = true;
  release = null;
  install.hidden = true;
  $("release").textContent = "Checking signed release information…";
  const channel = $("channel").value;
  try {
    const result = await send({ action: "check", channel });
    if (channel !== $("channel").value) return;
    release = result.release;
    install.hidden = !result.newer;
    $("release").textContent = `${release.version} · ${release.notes}`;
  } catch (error) {
    $("release").textContent = error.message;
  } finally {
    submitted = false;
  }
});
buttons.forEach((button) => button.addEventListener("click", () => {
  action = button.dataset.action;
  $("approval-title").textContent = button.textContent;
  $("ssh-name-label").hidden = action !== "ssh_setup";
  $("ssh-name").required = action === "ssh_setup";
  $("update-bundle-label").hidden = action !== "upload_install";
  $("update-bundle").required = action === "upload_install";
  if (action === "ssh_setup") $("ssh-name").value = suggestedLinuxUsername;
  $("new-label").hidden = action !== "password";
  $("confirm-label").hidden = action !== "password";
  $("password-guide").hidden = action !== "password";
  $("new-password").required = action === "password";
  $("confirm-password").required = action === "password";
  $("approval-error").hidden = true;
  $("approve").showModal();
}));
$("cancel").addEventListener("click", () => $("approve").close());
feedback.visibility($("show-passwords"), ["password", "new-password", "confirm-password"].map($));
$("approve").addEventListener("close", () => {
  $("approval-form").reset();
  $("show-passwords").dispatchEvent(new Event("change"));
});
$("approval-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = { action, confirmed: true, password: $("password").value };
  if (action === "ssh_setup") payload.linux_username = $("ssh-name").value.trim();
  if (action === "password") {
    payload.new = $("new-password").value;
    payload.confirmation = $("confirm-password").value;
    try {
      feedback.password(payload.new, payload.confirmation);
    } catch (error) {
      feedback.message($("approval-error"), error.message, "error");
      $("approval-error").hidden = false;
      return;
    }
  }
  if (action === "install" && release) Object.assign(payload, { channel: release.channel, digest: release.sha256 });
  let bundle;
  if (action === "upload_install") {
    bundle = new FormData();
    bundle.append("bundle", $("update-bundle").files[0]);
    bundle.append("password", payload.password);
  }
  $("approve").close();
  submitted = true;
  statusMessage(bundle ? "Uploading the signed update. Keep this page open." : "Submitting request…");
  try {
    let result;
    if (bundle) {
      const reply = await fetch("/api/system/update-upload", {
        method: "POST", headers: { "X-ShopCam-Token": token }, body: bundle,
        signal: AbortSignal.timeout(180000),
      });
      if (reply.status === 413) throw new Error("The update bundle is too large.");
      result = await reply.json();
      if (!reply.ok) throw new Error(result.error || "The update upload was rejected.");
    } else {
      result = await send(payload);
    }
    if (result.changed) {
      location.replace("/login");
      return;
    }
    statusMessage("Request accepted. The browser will reconnect if services restart.");
  } catch (error) {
    statusMessage(error.message, "error");
  } finally {
    submitted = false;
  }
});
$("sign-out")?.addEventListener("click", async () => {
  const reply = await fetch("/api/logout", { method: "POST", headers: { "X-ShopCam-Token": token } });
  if (reply.ok || reply.status === 401) location.replace("/login");
});
if ($("secure-link")) $("secure-link").href = `https://${location.hostname}/system`;
poll();
