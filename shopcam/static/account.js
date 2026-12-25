"use strict";

const form = document.getElementById("account");
const setup = form.dataset.setup === "yes";
const password = document.getElementById("password");
const confirmation = document.getElementById("confirmation");
const result = document.getElementById("account-result");
const feedback = window.shopcamFeedback;
feedback.visibility(document.getElementById("show-password"), confirmation ? [password, confirmation] : [password]);
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  result.hidden = true;
  try {
    const username = document.getElementById("username").value.trim();
    if (setup) feedback.password(password.value, confirmation.value);
    const fields = setup ? { username, new: password.value, confirmation: confirmation.value } :
      { username, password: password.value };
    const response = await fetch(setup ? "/api/setup/finish" : "/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json",
        "X-ShopCam-Token": document.querySelector('meta[name="shopcam-token"]').content },
      body: JSON.stringify(fields),
    });
    if (setup && response.status === 404) {
      location.replace("/login");
      return;
    }
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw new Error(detail.error || "ShopCam could not complete this request.");
    }
    location.replace(setup ? "/settings/camera" : "/");
  } catch (error) {
    feedback.message(result, error.message, "error");
    result.hidden = false;
  } finally {
    button.disabled = false;
  }
});
