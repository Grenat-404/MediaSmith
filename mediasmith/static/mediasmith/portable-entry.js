"use strict";

(async () => {
  const ticket = location.hash.slice(1);
  history.replaceState(null, "", "/portable/start/");
  if (!ticket) return;
  const response = await fetch("/portable/exchange/", {
    method: "POST", cache: "no-store", credentials: "same-origin", redirect: "error",
    headers: {"X-Station-Ticket": ticket, "X-CSRFToken": document.querySelector('meta[name="csrf-token"]').content},
  });
  if (response.status === 204) location.replace("/");
})();
