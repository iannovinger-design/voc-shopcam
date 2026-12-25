"use strict";

const byId = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="shopcam-token"]').content;
const confirmDialog = byId("network-confirm");
const join = byId("join-form");
const notice = byId("network-message");
const feedback = window.shopcamFeedback;
let pending;
let submission = false;
let ready = false;
let wifi = false;
let country = "";
let hidden = false;
let replaces = null;
let scanned = "";
let saved = "";
let operation = "";

function tell(detail, state = "info") { feedback.message(notice, detail, state); }

function controls() {
  byId("scan").disabled = byId("hidden-network").disabled = !ready || !wifi || !country;
  byId("country-form").querySelector("button").disabled = !ready || !wifi;
  join.querySelector("button").disabled = !ready || !wifi || !country;
  for (const button of document.querySelectorAll("#saved-networks button, #networks button")) button.disabled = !ready;
}

async function request(path, options) {
  const response = await fetch(path, { ...options, signal: AbortSignal.timeout(7500) });
  if (response.status === 401) {
    location.replace("/login");
    throw new Error("Sign in again.");
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || "ShopCam could not complete the network request.");
  return result;
}

function ask(title, detail, fields) {
  pending = fields;
  byId("confirm-title").textContent = title;
  byId("confirm-note").textContent = detail;
  confirmDialog.showModal();
}

function choose(entry, identity = null) {
  replaces = identity;
  hidden = entry?.hidden ?? !entry;
  join.hidden = false;
  byId("ssid").value = entry?.ssid || "";
  byId("ssid").readOnly = !hidden && !replaces;
  byId("security").value = entry?.mode || "personal";
  byId("security").disabled = !hidden && !replaces;
  byId("wifi-password").value = "";
  byId(hidden ? "ssid" : "wifi-password").focus();
}

function list(items, target, render) {
  byId(target).replaceChildren(...items.map(render));
}

function metric(label, value) {
  const row = document.createElement("div");
  const title = document.createElement("dt");
  const field = document.createElement("dd");
  title.textContent = label;
  field.textContent = value;
  row.append(title, field);
  return row;
}

function button(label, click) {
  const control = document.createElement("button");
  control.type = "button";
  control.className = "quiet";
  control.textContent = label;
  control.addEventListener("click", click);
  return control;
}

function show(data) {
  wifi = data.interfaces.some((row) => row.type === "wifi");
  if (data.country !== country || !byId("country").value) byId("country").value = data.country;
  country = data.country;
  const rows = data.interfaces.map((row) => metric(row.type === "wifi" ? `Wi-Fi · ${row.device}` : `Ethernet · ${row.device}`,
    [row.state, row.connection, row.addresses.join(", ")].filter(Boolean).join(" · ")));
  const radio = data.radio;
  if (radio && wifi) rows.push(metric("Wi-Fi radio", radio.hard_blocked ? "Hardware blocked" :
    radio.soft_blocked ? "Software blocked" : radio.enabled ? "Enabled" : "Disabled"));
  byId("connections").replaceChildren(metric("Hostname", data.hostname), ...rows);
  const address = data.interfaces.find((row) => row.type === "wifi" && row.state === "connected")?.addresses
    .find((ip) => /^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)/.test(ip));
  byId("wireless-link").hidden = !address;
  if (address) {
    const link = byId("wireless-link").querySelector("a");
    link.href = `${location.protocol}//${address}/`;
    link.textContent = `Open ShopCam at ${address}`;
  }
  const scanKey = JSON.stringify(data.discovered);
  if (scanKey !== scanned) {
    scanned = scanKey;
    list(data.discovered, "networks", (entry) => {
      const row = document.createElement("li");
      const label = `${entry.ssid} · ${entry.signal}% · ${entry.security}`;
      if (entry.mode) row.append(button(label, () => choose(entry)));
      else row.textContent = label;
      return row;
    });
  }
  const savedKey = JSON.stringify(data.saved);
  if (savedKey !== saved) {
    saved = savedKey;
    list(data.saved, "saved-networks", (entry) => {
      const row = document.createElement("li");
      row.append(`${entry.name}${entry.device ? " · Connected" : ""} `,
        button("Change", async () => {
          try { choose(await request(`/api/system/network/${entry.uuid}`), entry.uuid); }
          catch (error) { tell(error.message, "error"); }
        }),
        button("Forget", () => ask("Forget wireless network",
          `Remove ${entry.name} from this appliance? If this is your active Wi-Fi, use Ethernet to reconnect.`,
          { action: "forget", uuid: entry.uuid })));
      return row;
    });
  }
}

async function refresh() {
  try {
    const system = await request("/api/system");
    ready = system.admin_available && !system.busy && !submission;
    // A network operation can tie up the helper briefly while the gateway refreshes.
    if (!system.busy && !submission) show(await request("/api/system/network"));
    const current = system.operation;
    const key = JSON.stringify(current);
    if (current.action?.startsWith("network_") && key !== operation) {
      operation = key;
      tell(current.detail, { failed: "error", complete: "success" }[current.state] || "info");
    } else if (!notice.dataset.feedback && !submission) {
      tell(wifi ? (country ? "Network settings are ready." : "Select your Wi-Fi country first.") :
        "No managed Wi-Fi adapter detected.", wifi && country ? "info" : "warning");
    }
  } catch (error) {
    ready = false;
    if (!submission) tell(error.message, "warning");
  } finally {
    controls();
    setTimeout(refresh, 2200);
  }
}

async function submit(fields) {
  submission = true;
  ready = false;
  controls();
  tell("Sending request…");
  try {
    await request("/api/system/network", { method: "POST",
      headers: { "Content-Type": "application/json", "X-ShopCam-Token": token },
      body: JSON.stringify({ confirmed: true, ...fields }) });
    tell("Request accepted. Keep Ethernet connected while ShopCam checks Wi-Fi.");
  } catch (error) {
    tell(error.message, "error");
  } finally {
    submission = false;
  }
}

byId("scan").addEventListener("click", () => submit({ action: "scan" }));
byId("hidden-network").addEventListener("click", () => choose());
byId("country-form").addEventListener("submit", (event) => {
  event.preventDefault();
  ask("Set Wi-Fi country", "Changing country can briefly interrupt Wi-Fi.", { action: "country", country: byId("country").value });
});
join.addEventListener("submit", (event) => {
  event.preventDefault();
  ask("Connect to Wi-Fi", "Keep Ethernet connected until you have opened the new wireless address.",
    { action: "connect", ssid: byId("ssid").value, security: byId("security").value, hidden, replace: replaces });
});
byId("cancel").addEventListener("click", () => confirmDialog.close());
byId("confirm-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const fields = { ...pending, password: byId("admin-password").value };
  if (fields.action === "connect") {
    fields.wifi_password = byId("wifi-password").value;
    byId("wifi-password").value = "";
    byId("show-wifi-password").checked = false;
    byId("show-wifi-password").dispatchEvent(new Event("change"));
  }
  confirmDialog.close();
  submit(fields);
});
confirmDialog.addEventListener("close", () => {
  byId("confirm-form").reset();
  pending = undefined;
});
feedback.visibility(byId("show-wifi-password"), [byId("wifi-password")]);
refresh();
