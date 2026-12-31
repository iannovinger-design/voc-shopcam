(() => {
  const field = (name) => document.getElementById("integration-" + name);
  const generate = field("generate");
  const revoke = field("revoke");
  const token = field("token");
  const control = field("control");
  const secret = field("secret");
  const feedback = field("feedback");
  let enabled = !revoke.disabled;

  async function change(action) {
    if (action !== "scope" && enabled && !window.confirm(action === "revoke"
      ? "Revoke the token and disable integration access?"
      : "Replace the token? Existing integrations will lose access.")) return;
    generate.disabled = revoke.disabled = control.disabled = true;
    token.value = "";
    secret.hidden = true;
    feedback.textContent = "";
    try {
      const response = await fetch("/api/system/integrations", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-ShopCam-Token": document.querySelector('meta[name="shopcam-token"]').content,
        },
        body: JSON.stringify({ action, recording_control: control.checked }),
      });
      if (!response.ok) throw new Error();
      const result = await response.json();
      enabled = result.enabled;
      control.checked = Boolean(result.recording_control);
      field("state").textContent = enabled ? "Enabled" : "Disabled";
      generate.textContent = enabled ? "Regenerate token" : "Enable and generate token";
      if (result.token) {
        token.value = result.token;
        secret.hidden = false;
      }
    } catch {
      feedback.textContent = "Could not confirm the change. Reload this page to check integration access.";
    } finally {
      generate.disabled = false;
      revoke.disabled = !enabled;
      control.disabled = false;
    }
  }

  generate.addEventListener("click", () => change("generate"));
  revoke.addEventListener("click", () => change("revoke"));
  control.addEventListener("change", () => { if (enabled) void change("scope"); });
  field("copy").addEventListener("click", async () => {
    try {
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(token.value);
      } else {
        token.select();
        if (!document.execCommand("copy")) throw new Error();
      }
      feedback.textContent = "Token copied.";
    } catch {
      token.focus();
      token.select();
      feedback.textContent = "Token selected. Use your browser's Copy command.";
    }
  });
})();
