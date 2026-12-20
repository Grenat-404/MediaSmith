"use strict";

(() => {
  const widget = document.getElementById("output-location");
  const destination = document.getElementById("output-directory");
  const actions = document.getElementById("output-location-actions");
  const choose = document.getElementById("output-choose");
  const reset = document.getElementById("output-reset");
  const status = document.getElementById("output-status");
  const fallback = document.getElementById("output-fallback");
  let directory = null;
  let reservations = Promise.resolve();
  const writing = new WeakSet();

  document.addEventListener("mediasmith:tab", event => {
    const target = document.getElementById(`${event.detail}-output-location`);
    if (widget.parentNode !== target) target.append(widget);
  });

  if (document.getElementById("portable-settings")) return;

  function showDestination() {
    I18n.set(destination, () => directory?.name || t("Téléchargements du navigateur"));
    reset.hidden = !directory;
    status.textContent = "";
    fallback.hidden = true;
  }

  actions.hidden = !window.isSecureContext || typeof window.showDirectoryPicker !== "function";
  choose.addEventListener("click", async () => {
    try {
      directory = await window.showDirectoryPicker({mode: "readwrite"});
      showDestination();
    } catch (error) {
      if (error.name !== "AbortError") I18n.set(status, "Le navigateur n’a pas pu ouvrir le sélecteur de dossier.");
    }
  });
  reset.addEventListener("click", () => {
    directory = null;
    showDestination();
    choose.focus();
  });

  async function availableFile(folder, original) {
    const dot = original.lastIndexOf(".");
    const stem = dot > 0 ? original.slice(0, dot) : original;
    const suffix = dot > 0 ? original.slice(dot) : "";
    for (let index = 0; ; index++) {
      const name = index ? `${stem} (${index})${suffix}` : original;
      try {
        await folder.getFileHandle(name);
      } catch (error) {
        if (error.name === "NotFoundError") return folder.getFileHandle(name, {create: true});
        if (error.name !== "TypeMismatchError") throw error;
      }
    }
  }

  function reserveFile(folder, name) {
    const allocate = () => navigator.locks
      ? navigator.locks.request("mediasmith-output-names", () => availableFile(folder, name))
      : availableFile(folder, name);
    const result = reservations.then(allocate);
    reservations = result.catch(() => {});
    return result;
  }

  async function saveFile(folder, url, name) {
    const response = await fetch(url);
    if (!response.ok || !response.body) throw new Error("Réponse de téléchargement indisponible.");
    let file;
    try {
      file = await reserveFile(folder, name);
      const writer = await file.createWritable();
      const total = Number(response.headers.get("Content-Length"));
      let saved = 0, tick = 0;
      const meter = new TransformStream({
        transform(chunk, controller) {
          controller.enqueue(chunk);
          saved += chunk.byteLength;
          if (performance.now() - tick < 200 && saved !== total) return;
          tick = performance.now();
          I18n.set(status, () => [t("Enregistrement de {name}…", {name}), sizeText(saved),
            total > 0 && t("{progress} %", {progress: I18n.number(saved * 100 / total)})].filter(Boolean).join(" · "));
        },
      });
      await response.body.pipeThrough(meter).pipeTo(writer);
      return file.name;
    } catch (error) {
      await response.body.cancel().catch(() => {});
      if (file) {
        try {
          const current = await folder.getFileHandle(file.name);
          if (await file.isSameEntry(current) && (await current.getFile()).size === 0) await folder.removeEntry(file.name);
        } catch { /* The failed download is already reported. */ }
      }
      throw error;
    }
  }

  document.addEventListener("click", async event => {
    const link = event.target.closest("a[data-output-name]");
    if (!link || !directory || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (writing.has(link)) return;
    const folder = directory;
    const url = link.href;
    const name = link.dataset.outputName;
    writing.add(link);
    link.setAttribute("aria-busy", "true");
    I18n.set(status, () => t("Enregistrement de {name}…", {name}));
    fallback.hidden = true;
    try {
      const saved = await saveFile(folder, url, name);
      I18n.set(status, () => t("{name} enregistré dans {folder}.", {name: saved, folder: folder.name}));
    } catch (error) {
      console.error("MediaSmith : enregistrement du fichier", error);
      I18n.set(status, () => t("Impossible d’enregistrer {name} dans {folder}.", {name, folder: folder.name}));
      fallback.href = url;
      fallback.hidden = false;
    } finally {
      writing.delete(link);
      link.removeAttribute("aria-busy");
    }
  });
})();
