"use strict";

(() => {
  const form = document.querySelector("[data-sign-in]");
  if (form) {
    const reveal = form.querySelector("[data-password-toggle]");
    const password = document.getElementById(reveal.getAttribute("aria-controls"));
    const submit = form.querySelector("[type=submit]");
    const label = submit.querySelector("[data-auth-label]");
    const status = document.querySelector("[data-auth-status]");
    const idle = label.textContent;
    reveal.hidden = false;
    reveal.addEventListener("click", () => {
      const visible = password.type === "password";
      password.type = visible ? "text" : "password";
      reveal.querySelector("span").textContent = visible ? "Masquer le mot de passe" : "Afficher le mot de passe";
      reveal.classList.toggle("is-revealed", visible);
    });
    form.addEventListener("submit", () => {
      submit.disabled = true;
      submit.setAttribute("aria-busy", "true");
      label.textContent = status.textContent = "Vérification…";
    });
    window.addEventListener("pageshow", () => {
      submit.disabled = false;
      submit.removeAttribute("aria-busy");
      label.textContent = idle;
      status.textContent = "";
    });
  }

  const menu = document.querySelector(".user-menu");
  if (menu) {
    const toggle = menu.querySelector("summary");
    menu.addEventListener("keydown", event => {
      if (event.key === "Escape" && menu.open) {
        event.preventDefault();
        menu.open = false;
        toggle.focus();
      }
    });
    document.addEventListener("pointerdown", event => {
      if (!menu.contains(event.target)) menu.open = false;
    });
  }

  if (document.body.classList.contains("auth-page")) {
    window.addEventListener("pagehide", event => {
      if (event.persisted) document.body.style.visibility = "hidden";
    });
    window.addEventListener("pageshow", event => {
      if (event.persisted) location.reload();
    });
  }
})();
