"use strict";

(() => {
  const panel = $("panel-batch");
  if (!panel) return;
  const list = $("batch-items");
  const rows = new Map();
  const dirty = new Set();
  const actionErrors = new Map();
  const errorBox = $("batch-errors");
  const completed = $("batch-archive");
  const scope = `?page=${document.body.dataset.page}`;
  const batchRequest = (path, data) => request(path + scope, data);
  completed.href += scope;
  let entries = [];
  let busy = false;
  let refreshTimer;
  let snapshotCount = 0;
  let archiving = false;

  function button(text, className = "secondary") {
    const node = element("button", text, className);
    node.type = "button";
    return node;
  }

  function input(form, name, label, type, placeholder) {
    const wrapper = element("label", label);
    const field = element("input");
    field.name = name;
    field.type = type;
    I18n.attr(field, "placeholder", placeholder);
    if (type === "number") {
      field.min = "0.001";
      field.step = "any";
      field.setAttribute("list", "batch-target-presets");
    } else {
      field.maxLength = 500;
    }
    wrapper.append(field);
    form.append(wrapper);
  }

  function optionData(form, individual = false) {
    const output = {};
    for (const [key, value] of new FormData(form)) {
      if (key.startsWith("audio-")) continue;
      if (value !== "") output[key] = key === "target_mb" ? Number(value) : value;
      else if (individual && key !== "format") output[key] = key === "target_mb" ? null : "";
    }
    return output;
  }

  function showSample(id, track) {
    const entry = entries.find(item => item.id === id);
    if (!entry?.source) return;
    const node = rows.get(id);
    const context = {
      id: `batch:${id}:${entry.source.id}`, job: entry.source, info: entry.source.info, batch: true,
      settings: () => ({...optionData(node.form, true), ...node.audio.settings()}),
      submit: (settings, start, listen) => batchRequest("/api/batch/change/", {action: "preview", item: id, settings, start, listen}),
    };
    batchSample = {context, host: node.row};
    samplePanel.show(context, node.row);
    if (track) samplePanel.generate(track);
    else samplePanel.fields.generate.focus();
  }

  function rowAudio(node, entry, saved) {
    const format = node.form.elements.format.value;
    node.audio.configure(entry?.source?.info.audio_tracks, multiAudioFormats.has(format) || format === "max",
      Boolean(entry?.source) && format !== "video", saved);
  }

  function showTagFields(form, supported) {
    for (const key of ["artist", "album"]) {
      const field = form.elements[key];
      field.disabled = !supported.includes(key);
      field.closest("label").hidden = field.disabled;
    }
  }

  function createRow(id) {
    const row = element("li", "", "batch-row");
    row.dataset.batchItem = id;
    const heading = element("div", "", "batch-row-name");
    const name = element("strong");
    const type = element("span", "", "hint");
    heading.append(name, type);
    const settings = element("details", "", "batch-row-options");
    settings.append(element("summary", "Réglages"));
    const form = element("form", "", "field-grid");
    const fieldLabel = element("label", "Format de sortie");
    const format = element("select");
    format.name = "format";
    fieldLabel.append(format);
    form.append(fieldLabel);
    input(form, "target_mb", "Taille maximale (Mio)", "number", "Sans limite");
    input(form, "artist", "Artiste", "text", "Conserver");
    input(form, "album", "Album", "text", "Conserver");
    const privacy = $("batch-apply").elements.privacy.closest("label").cloneNode(true);
    I18n.bindTemplate(privacy);
    privacy.querySelector("option").remove();
    form.append(privacy);
    const save = button("Enregistrer");
    save.type = "submit";
    const audioField = element("fieldset", "", "audio-tracks");
    audioField.id = `batch-audio-${id}`;
    const audio = new AudioTrackEditor(audioField, () => {
      dirty.add(id);
      renderCounts();
      if (tab === "batch") samplePanel.refresh();
    }, track => showSample(id, track));
    form.append(audioField, save);
    settings.append(form);
    const state = element("div", "", "batch-row-state");
    const status = element("span");
    status.tabIndex = -1;
    state.append(status);
    const actions = element("div", "", "batch-buttons batch-row-actions");
    const cancel = button("Annuler", "secondary task-cancel");
    cancel.addEventListener("click", () => cancelTask(entries.find(item => item.id === id)?.jobs.at(-1), report));
    const retry = button("Relancer");
    retry.addEventListener("click", () => modify({action: "retry", item: id}));
    const remove = button("Retirer");
    remove.addEventListener("click", () => modify({action: "remove", item: id}));
    const download = element("a", "Télécharger", "primary");
    const sample = button("Aperçu du résultat");
    sample.addEventListener("click", () => showSample(id));
    const attachments = element("span", "", "batch-buttons");
    actions.append(download, attachments, sample, cancel, retry, remove);
    const error = element("p", "", "error batch-row-error");
    const diagnostic = element("details", "", "task-diagnostic batch-row-error");
    const diagnosticText = element("pre");
    diagnostic.append(element("summary", "Détails techniques"), diagnosticText);
    const plan = element("p", "", "hint batch-row-plan");
    const audioNotice = element("p", "", "hint batch-row-plan");
    row.append(heading, settings, state, actions, plan, audioNotice, error, diagnostic);
    const node = {row, name, type, settings, form, format, audio, sample, audioNotice, status, cancel, retry, remove,
      download, attachments, plan, error, diagnostic, diagnosticText};
    format.addEventListener("change", () => {
      const entry = entries.find(item => item.id === id);
      showTagFields(form, entry?.choices.find(choice => choice.id === format.value)?.tag_fields || []);
      rowAudio(node, entry);
    });
    form.addEventListener("input", () => {
      dirty.add(id);
      renderCounts();
      if (tab === "batch") samplePanel.refresh();
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      modify({action: "update", item: id, ...optionData(form, true), ...audio.settings()}, () => dirty.delete(id));
    });
    list.append(row);
    return node;
  }

  function updateRow(entry) {
    let node = rows.get(entry.id);
    if (!node) {
      node = createRow(entry.id);
      rows.set(entry.id, node);
    }
    I18n.set(node.name, () => {
      if (entry.relative_path || entry.type !== "URL directe" || entry.source) return entry.relative_path || entry.name;
      const link = /^Lien (\d+)$/.exec(entry.name);
      return link ? t("Lien {number}", {number: link[1]}) : t(entry.name);
    });
    const identity = entry.jobs.at(-1);
    const latest = pageJobs.get(identity);
    const current = isActive(entry) && ["cancelling", "cancelled", "done"].includes(latest?.state) ? latest : entry;
    const phase = cancellationState(identity, current.state);
    node.row.dataset.state = phase;
    const chosen = entry.choices.find((choice) => choice.id === entry.options.format) || entry.choices[0];
    I18n.set(node.type, () => [
      t(entry.type), t(chosen?.label),
      entry.options.target_mb && t("{size} Mio max.", {size: I18n.number(entry.options.target_mb, 3)}),
    ].filter(Boolean).join(" · "));
    const stage = phase === current.state ? current.stage : phase;
    I18n.set(node.status, entry.state === "ready" && entry.launchable ? "Prêt" :
      () => progressText(phase === "cancelling" ? {progress: null} : current, stage || phase));
    const settings = entry.options._summary || {};
    I18n.set(node.plan, () => [
      entry.editing && t(settings.operation),
      entry.editing && settings.estimate && t("Estimation {size}", {size: sizeText(settings.estimate)}),
      entry.editing && t(settings.warning),
      entry.editing && settings.conflicts?.length && t("La confidentialité retire {fields}.", {
        fields: settings.conflicts.map(key => t(key)).join(", "),
      }),
      entry.editing && audioSummary(settings),
      current.result.size && t("Fichier vérifié {size}", {size: sizeText(current.result.size)}),
    ].filter(Boolean).join(" · "));
    node.plan.hidden = !node.plan.textContent;
    const notice = entry.options.audio_notice;
    I18n.set(node.audioNotice, () => notice ? t("{language} indisponible. Piste proposée · {track}", {
      language: audioLanguage(notice.wanted), track: audioLabel(notice.track),
    }) : "");
    node.audioNotice.hidden = !notice || chosen?.id === "video";
    const error = entry.error || actionErrors.get(entry.id);
    I18n.set(node.error, error || "");
    node.error.hidden = !error;
    node.diagnostic.hidden = !entry.diagnostic;
    I18n.set(node.diagnosticText, () => taskDiagnostic(entry.jobs?.at(-1), entry.diagnostic));
    updateCancelButton(node.cancel, phase, entry.relative_path || entry.name, node.status);
    node.retry.hidden = !entry.retryable;
    node.remove.hidden = isActive({state: phase});
    node.download.hidden = !current.result.url;
    if (current.result.url) {
      node.download.href = current.result.url;
      node.download.dataset.outputName = current.result.name;
    }
    const sidecars = current.result.attachments || [];
    if (node.sidecars !== JSON.stringify(sidecars)) {
      node.sidecars = JSON.stringify(sidecars);
      node.attachments.replaceChildren(...sidecars.map((item) => {
        const link = element("a", () => item.name, "secondary");
        link.href = item.url;
        link.dataset.outputName = item.name;
        return link;
      }));
    }
    node.settings.hidden = !entry.editing;
    node.sample.hidden = !entry.editing;
    if (!dirty.has(entry.id)) {
      const signature = JSON.stringify(entry.choices);
      if (node.signature !== signature) {
        node.format.replaceChildren(...entry.choices.map((choice) => I18n.option(choice.label, choice.id)));
        node.signature = signature;
      }
      if (chosen) node.format.value = chosen.id;
      node.form.elements.target_mb.value = entry.options.target_mb ?? "";
      node.form.elements.artist.value = entry.options.tags?.artist?.value ?? "";
      node.form.elements.album.value = entry.options.tags?.album?.value ?? "";
      node.form.elements.privacy.value = entry.options.privacy || "keep";
      rowAudio(node, entry, {audio_tracks: entry.options.audio_tracks, audio_default: entry.options.audio_default});
    }
    const choice = entry.choices.find(option => option.id === node.format.value) || chosen;
    showTagFields(node.form, choice?.tag_fields || []);
  }

  function renderCounts() {
    const ready = entries.filter((entry) => entry.launchable && !actionErrors.has(entry.id)).length;
    const failed = entries.filter((entry) => entry.state === "error" || entry.error || actionErrors.has(entry.id)).length;
    const running = entries.filter(entry => ["running", "cancelling"].includes(entry.state)).length;
    const waiting = entries.filter(entry => entry.state === "queued" || entry.state === "staging").length;
    const done = entries.filter((entry) => entry.result.url).length;
    const cancelled = entries.filter(entry => entry.state === "cancelled").length;
    const total = entries.length;
    I18n.set($("batch-counts"), () => total ? [
      t("{count} sur {total} terminés", {count: done, total}),
      t("{count} en cours", {count: running}),
      t("{count} en attente", {count: waiting}),
      t("{count} en erreur", {count: failed}),
      plural(ready, "{count} prêt", "{count} prêts"),
      cancelled && plural(cancelled, "{count} annulé", "{count} annulés"),
      dirty.size && t("Enregistrez les réglages modifiés avant le lancement."),
    ].filter(Boolean).join(" · ") : "");
    $("batch-launch").disabled = busy || !ready || Boolean(dirty.size);
    I18n.set($("batch-launch"), ready ?
      () => plural(ready, "Convertir {count} fichier", "Convertir {count} fichiers") : "Convertir le lot");
    $("batch-retry").hidden = !entries.some((entry) => entry.retryable && entry.state === "error");
    $("batch-retry").disabled = busy || Boolean(dirty.size);
    completed.hidden = !done;
    for (const id of ["batch-files-button", "batch-folder-button"]) $(id).disabled = busy;
    $("batch-url-form").querySelector("button").disabled = busy;
    $("batch-apply").querySelector("button").disabled = busy;
  }

  function render(items) {
    entries = items;
    $("panel-batch").dataset.populated = Boolean(items.length);
    $("batch-apply").hidden = !items.length;
    I18n.set($("batch-total"), () => plural(items.length, "{count} fichier", "{count} fichiers"));
    document.dispatchEvent(new CustomEvent("mediasmith:batch", {detail: items}));
    $("batch-empty").hidden = Boolean(items.length);
    const ids = new Set(items.map((entry) => entry.id));
    for (const [id, node] of rows) {
      if (!ids.has(id)) {
        if (batchSample?.host === node.row) {
          batchSample = null;
          if (tab === "batch") samplePanel.show(null);
        }
        node.row.remove();
        rows.delete(id);
        dirty.delete(id);
        actionErrors.delete(id);
      }
    }
    for (const entry of items) {
      updateRow(entry);
      if (batchSample?.host === rows.get(entry.id).row && batchSample.context.job.id !== entry.source?.id) {
        batchSample = null;
        if (tab === "batch") samplePanel.show(null);
      }
    }
    const common = $("batch-common-format");
    const formats = new Map();
    for (const entry of items.filter((item) => item.editing)) {
      for (const choice of entry.choices) formats.set(choice.id, choice.id === "mp4" ? "MP4" : choice.label);
    }
    const signature = JSON.stringify([...formats]);
    if (common.dataset.formats !== signature) {
      const previous = common.value;
      common.replaceChildren(I18n.option("Conserver le choix de chaque élément", ""),
        ...[...formats].map(([value, name]) => I18n.option(name, value)));
      common.value = formats.has(previous) ? previous : "";
      common.dataset.formats = signature;
    }
    updateCommonTags();
    const audio = $("batch-apply").elements.audio_language;
    const languages = new Map(items.flatMap(entry => (entry.source?.info.audio_tracks || [])
      .filter(track => track.language).map(track => [audioLanguage(track.language), track.language])));
    const audioKey = JSON.stringify([...languages]);
    if (audio.dataset.languages !== audioKey) {
      const previous = audio.value;
      audio.replaceChildren(I18n.option("Conserver le choix de chaque élément", ""),
        ...[...languages].map(([, code]) => I18n.option(() => audioLanguage(code), code)));
      audio.value = [...languages.values()].includes(previous) ? previous : "";
      audio.dataset.languages = audioKey;
    }
    audio.disabled = !languages.size;
    audio.closest("label").hidden = audio.disabled;
    renderCounts();
    if (tab === "batch" && batchSample) samplePanel.refresh();
  }

  function updateCommonTags() {
    const common = $("batch-common-format").value;
    const supported = new Set();
    for (const entry of entries.filter(item => item.editing)) {
      const choice = entry.choices.find(option => option.id === common)
        || entry.choices.find(option => option.id === entry.options.format) || entry.choices[0];
      for (const field of choice?.tag_fields || []) supported.add(field);
    }
    showTagFields($("batch-apply"), [...supported]);
  }

  function report(message = "") {
    I18n.set(errorBox, message);
  }

  function synchronize(data) {
    for (const error of data.errors || []) actionErrors.set(error.item, error.message);
    render(data.items);
    if (data.errors?.length) {
      report(() => [plural(data.errors.length, "{count} élément à corriger.", "{count} éléments à corriger."),
        I18n.message(data.errors[0].message)].join(" "));
    }
  }

  async function modify(payload, saved) {
    if (busy) return;
    busy = true;
    snapshotCount++;
    report();
    renderCounts();
    try {
      const data = await batchRequest("/api/batch/change/", payload);
      if (saved) saved();
      if (payload.item) actionErrors.delete(payload.item);
      if (payload.action === "apply") actionErrors.clear();
      synchronize(data);
      if (payload.action === "apply") {
        announce(() => [plural(data.changed, "{count} élément réglé.", "{count} éléments réglés."),
          t("{count} sans réglage compatible.", {count: data.skipped})].join(" "));
        if (data.skipped) report(() => [
          plural(data.skipped, "{count} élément sans réglage compatible.", "{count} éléments sans réglage compatible."),
          t("Vérifiez le format ou la taille demandée."),
        ].join(" "));
      }
    } catch (error) {
      report(error.message);
    } finally {
      busy = false;
      renderCounts();
      schedule(300);
    }
  }

  function schedule(delay) {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(refresh, delay);
  }

  async function refresh() {
    try {
      if (entries.length && (!panel.hidden || entries.some(isActive)) && !busy) {
        const version = snapshotCount;
        const data = await batchRequest("/api/batch/");
        if (version === snapshotCount) render(data.items);
      }
    } catch (error) {
      if (!panel.hidden) report(error.message);
    } finally {
      if (entries.some(isActive)) schedule(panel.hidden ? 1600 : 850);
    }
  }

  async function addFiles(files, folders = new Map()) {
    if (busy || !files.length || document.body.dataset.allowUpload === "0") return;
    busy = true;
    snapshotCount++;
    report();
    renderCounts();
    const errors = [];
    const max = Number(document.body.dataset.maxMb) * 1048576;
    try {
      for (const file of files) {
        if (file.size > max) {
          errors.push(() => t("{name} dépasse {size}.", {name: file.name, size: sizeText(max)}));
          continue;
        }
        const data = new FormData();
        data.set("file", file);
        data.set("relative_path", folders.get(file) || file.webkitRelativePath || "");
        try {
          render((await batchRequest("/api/batch/upload/", data)).items);
        } catch (error) {
          errors.push(() => `${file.name} : ${I18n.message(error.message)}`);
        }
      }
      if (errors.length) report(() => errors.map(render => render()).join(" "));
    } finally {
      busy = false;
      renderCounts();
      schedule(300);
    }
  }

  for (const source of ["files", "folder"]) {
    const field = $(`batch-${source}`);
    $(`batch-${source}-button`).addEventListener("click", () => {
      if (!busy) field.click();
    });
    field.addEventListener("change", () => {
      addFiles([...field.files]);
      field.value = "";
    });
  }
  if (!("webkitdirectory" in $("batch-folder"))) {
    $("batch-folder-button").hidden = true;
    $("batch-folder-help").hidden = false;
  }
  const drop = $("batch-drop");
  async function* folderFiles(entry, path = "") {
    const relative = path ? `${path}/${entry.name}` : entry.name;
    if (entry.isFile) {
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      yield [file, path ? relative : ""];
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      while (true) {
        const children = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
        if (!children.length) break;
        for (const child of children) yield* folderFiles(child, relative);
      }
    }
  }

  async function collectDrop(transfer) {
    const files = [...transfer.files];
    const entries = Array.from(transfer.items || [], (item) => item.webkitGetAsEntry?.()).filter(Boolean);
    if (!entries.some((entry) => entry.isDirectory)) return addFiles(files);
    const folders = new Map();
    try {
      for (const entry of entries) {
        for await (const [file, relative] of folderFiles(entry)) {
          folders.set(file, relative);
          const limit = Number(document.body.dataset.maxBatch);
          if (folders.size > limit) return report(() => t("Ce dépôt dépasse {limit} fichiers. Déposez un dossier plus petit.", {limit}));
        }
      }
      await addFiles([...folders.keys()], folders);
    } catch {
      report("Ce dossier ne peut pas être lu. Sélectionnez les fichiers avec « Ajouter des fichiers ».");
    }
  }

  for (const event of ["dragover", "dragleave", "drop"]) {
    drop.addEventListener(event, (interaction) => {
      interaction.preventDefault();
      drop.classList.toggle("dragging", event === "dragover");
      if (event === "drop" && !busy) collectDrop(interaction.dataTransfer);
    });
  }
  $("batch-url-form").addEventListener("submit", (event) => {
    event.preventDefault();
    modify({action: "urls", urls: $("batch-urls").value}, () => { $("batch-urls").value = ""; });
  });
  $("batch-links-button").addEventListener("click", () => {
    const links = $("batch-links");
    links.hidden = !links.hidden;
    $("batch-links-button").setAttribute("aria-expanded", !links.hidden);
    if (!links.hidden) $("batch-urls").focus();
  });
  $("batch-common-format").addEventListener("change", updateCommonTags);
  $("batch-apply").addEventListener("submit", (event) => {
    event.preventDefault();
    if (dirty.size) return report("Enregistrez les réglages individuels avant d’appliquer des réglages communs.");
    const data = optionData(event.currentTarget);
    if (!Object.keys(data).length) return report("Choisissez au moins un réglage commun.");
    modify({action: "apply", ...data});
  });
  $("batch-launch").addEventListener("click", () => modify({action: "launch"}));
  $("batch-retry").addEventListener("click", () => modify({action: "retry-all"}));
  completed.addEventListener("click", async event => {
    if (completed.dataset.ready || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (archiving) return;
    archiving = true;
    completed.setAttribute("aria-busy", "true");
    try {
      const job = await batchRequest("/api/batch/archive/", {});
      trackJob(job);
      const finished = await waitForTask(job.id);
      const original = completed.href;
      completed.dataset.ready = "1";
      completed.href = finished.result.url;
      completed.click();
      completed.href = original;
      delete completed.dataset.ready;
    } catch (error) {
      report(error.message);
    } finally {
      archiving = false;
      completed.removeAttribute("aria-busy");
    }
  });
  document.addEventListener("mediasmith:cancel", event => {
    const entry = entries.find(item => item.jobs.at(-1) === event.detail);
    if (entry) {
      updateRow(entry);
      snapshotCount++;
      schedule(0);
    }
  });
  document.addEventListener("mediasmith:tab", event => {
    if (event.detail === "batch" && entries.length) schedule(0);
  });
})();
