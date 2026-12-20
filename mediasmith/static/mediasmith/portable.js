"use strict";

(() => {
  const call = (action, data = {}) => request("/portable/" + action + "/", data);
  const status = $("portable-saved");
  const inFlight = new Set();
  const fail = () => t("Opération impossible. Vérifiez le dossier, la place libre et le lanceur.");
  function show(message) {
    status.hidden = false;
    I18n.set(status, message);
    I18n.set($("output-status"), message);
  }
  async function refresh(command = "info") {
    try {
      const info = await call(command);
      I18n.set($("output-directory"), () => info.default ? "MediaSmith / Downloads" : info.folder);
      $("output-reset").hidden = info.default;
      $("portable-fat").hidden = !info.fat;
      for (const [id, [saved, total]] of Object.entries(info.writes)) {
        if (inFlight.has(id)) show(() => [sizeText(saved), sizeText(total)].join(" / "));
      }
    } catch { show(fail); }
  }
  I18n.set($("portable-network"), () => t("PORTABLE  /  Les liens HTTPS et YouTube nécessitent Internet. Activation dans le lanceur."));
  I18n.set($("portable-fat"), () => t("FAT32 · Maximum 4 Gio moins un octet. Préférez exFAT ou NTFS."));
  I18n.set($("portable-settings"), () => t("Paramètres ⚙"));
  $("portable-settings").onclick = () => call("settings").catch(() => show(fail));
  I18n.set($("portable-import"), () => t("Sélection directe dans Windows"));
  $("portable-import").onclick = () => submitSource("convert", "/portable/select/", {});
  $("output-location-actions").hidden = false;
  $("output-choose").onclick = () => refresh("folder");
  $("output-reset").onclick = () => refresh("reset");
  document.addEventListener("mediasmith:language", () => call("language", {language: I18n.locale()}).catch(() => show(fail)));
  window.addEventListener("focus", () => refresh());
  refresh();
  document.addEventListener("click", async event => {
    const link = event.target.closest("a[data-output-name]");
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const match = /^\/api\/jobs\/([a-f0-9-]+)\/(?:download|attachments\/(\d+))\/$/.exec(link.pathname);
    if (!match) return;
    event.preventDefault();
    const [, id, index] = match;
    if (inFlight.has(id)) return;
    inFlight.add(id);
    link.setAttribute("aria-busy", "true");
    const name = link.dataset.outputName;
    show(() => t("Enregistrement de {name}…", {name}));
    const timer = setInterval(() => refresh(), 750);
    try {
      const saved = await call("save", {id, index: index == null ? null : Number(index)});
      show(() => t("{name} enregistré dans {folder}.", saved));
      $("output-fallback").hidden = true;
    } catch (error) {
      show(error instanceof RequestError ? () => t(error.message) : fail);
      $("output-fallback").href = match[0];
      $("output-fallback").hidden = false;
    } finally {
      clearInterval(timer);
      inFlight.delete(id);
      link.removeAttribute("aria-busy");
    }
  });
})();
