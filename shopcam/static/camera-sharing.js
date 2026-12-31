(() => {
  const toggle = document.querySelector("#camera-sharing-enabled");
  const feedback = document.querySelector("#camera-sharing-feedback");

  toggle.addEventListener("change", async () => {
    toggle.disabled = true;
    try {
      const response = await fetch("/api/system/camera-sharing", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-ShopCam-Token": document.querySelector('meta[name="shopcam-token"]').content,
        },
        body: JSON.stringify({ enabled: toggle.checked }),
        signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) throw new Error();
      toggle.checked = (await response.json()).enabled;
      feedback.textContent = toggle.checked ? "Camera sharing enabled." : "Camera sharing disabled.";
      toggle.disabled = false;
    } catch {
      feedback.textContent = "Could not confirm the change. Reload this page to check camera sharing.";
    }
  });

  for (const button of document.querySelectorAll("[data-copy-camera-url]")) {
    const field = document.getElementById(button.dataset.copyCameraUrl);
    field.value = new URL(field.value, window.location.origin).href;
    button.addEventListener("click", async () => {
      try {
        if (navigator.clipboard) {
          await navigator.clipboard.writeText(field.value);
        } else {
          field.select();
          if (!document.execCommand("copy")) throw new Error();
        }
        feedback.textContent = "Camera URL copied.";
      } catch {
        field.focus();
        field.select();
        feedback.textContent = "Camera URL selected. Use your browser's Copy command.";
      }
    });
  }
})();