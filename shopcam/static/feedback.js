"use strict";

window.shopcamFeedback = {
  message(element, text, kind = "info") {
    element.textContent = text;
    element.dataset.feedback = kind;
  },
  password(password, confirmation) {
    if ([...password].length < 8) throw new Error("Use at least 8 characters. A longer passphrase is welcome.");
    if (new TextEncoder().encode(password).length > 72) {
      throw new Error("This password is too long to save. Shorten it and try again.");
    }
    if (password !== confirmation) throw new Error("The new passwords do not match.");
  },
  visibility(toggle, fields) {
    toggle.addEventListener("change", () => {
      fields.forEach((field) => { field.type = toggle.checked ? "text" : "password"; });
    });
  },
};
