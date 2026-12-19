"use strict";

(() => {
  const panel = $("panel-batch");
  if (!panel) return;
  const list = $("batch-items");
  const rows = new Map();
  const dirty = new Set();
  const selected = new Set();
  const backlog = new Map();
  const originals = new Map();
  const matches = new Set();
  let deferredLinks = [];
  let targetChanged = false;
  let patternChanged = false;
  const subset = () => selected.size ? {items: [...selected]} : {};
  const picked = () => entries.filter(item => !selected.size || selected.has(item.id));
  const pending = () => [...Transfers.pending].filter(item => item.grouped);
  const actionErrors = new Map();
  const errorBox = $("batch-errors");
  const completed = $("batch-archive");
  const scope = `?page=${document.body.dataset.page}`;
  const batchRequest = (path, data) => request(path + scope, data);
  completed.href += scope;
  let entries = [];
  let busy = false;
  let settled = Promise.resolve();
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
      field.min = "0.01";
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
    if (!individual && targetChanged && !$("batch-target").checked) output.target_mb = null;
    if (!individual && patternChanged) output.pattern = form.elements.pattern.value;
    if (individual && !form.querySelector('[role="switch"]').checked) output.target_mb = null;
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
    const select = element("input");
    select.type = "checkbox";
    select.onchange = () => {
      if (select.checked) selected.add(id);
      else selected.delete(id);
      renderCounts();
      updateCommonTags();
    };
    const thumb = element("span", "", "batch-thumb");
    thumb.setAttribute("aria-hidden", "true");
    const picture = element("img");
    picture.loading = "lazy";
    picture.alt = "";
    thumb.append(picture);
    const proposed = element("span", "", "batch-filename");
    heading.append(select, thumb, name, type, proposed);
    const settings = element("details", "", "batch-row-options");
    settings.append(element("summary", "Réglages"));
    const form = element("form", "", "field-grid");
    const fieldLabel = element("label", "Format de sortie");
    const format = element("select");
    format.name = "format";
    fieldLabel.append(format);
    form.append(fieldLabel);
    const toggle = element("input");
    toggle.type = "checkbox";
    toggle.setAttribute("role", "switch");
    const switchLabel = element("label", "", "check");
    switchLabel.append(toggle, I18n.node("Compresser vers une taille cible"));
    form.append(switchLabel);
    input(form, "target_mb", "Taille maximale (Mio)", "number", "Sans limite");
    const target = form.elements.target_mb;
    target.required = true;
    toggle.onchange = () => { target.disabled = target.closest("label").hidden = !toggle.checked; };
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
    const meter = element("progress");
    meter.max = 100;
    I18n.attr(meter, "aria-label", "Progression de l’étape");
    state.append(status, meter);
    const actions = element("div", "", "batch-buttons batch-row-actions");
    const cancel = button("Annuler", "secondary task-cancel");
    cancel.addEventListener("click", () => {
      if (backlog.delete(id)) return render(entries);
      cancelTask(entries.find(item => item.id === id)?.jobs.at(-1), report);
    });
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
    const node = {row, name, type, select, thumb, picture, proposed, meter, toggle, settings, form, format, audio, sample, audioNotice, status, cancel, retry, remove,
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
    const info = entry.source?.info || {};
    const image = info.thumbnail || (info.preview === "image" && info.preview_url);
    node.picture.hidden = !image;
    if (image && node.picture.getAttribute("src") !== image) node.picture.src = image;
    node.thumb.dataset.kind = info.type || "pending";
    node.select.checked = selected.has(entry.id);
    I18n.attr(node.select, "aria-label", () => t("Sélectionner {name}", {name: entry.relative_path || entry.name}));
    node.proposed.hidden = !entry.proposed_name;
    node.proposed.textContent = entry.proposed_name ? "↳ " + entry.proposed_name : "";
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
      t(entry.type), matches.has(entry.id) && t("Contenu identique"), info.container || info.format, info.size && sizeText(info.size),
      info.duration && durationText(info.duration), info.width && info.width + " × " + info.height,
      chosen && "→ " + t(chosen.label),
      entry.options.target_mb && t("{size} max.", {size: sizeText(entry.options.target_mb * 1048576)}),
    ].filter(Boolean).join(" · "));
    const stage = phase === current.state ? current.stage : phase;
    node.meter.hidden = !isActive(current) && !backlog.has(entry.id);
    if (current.progress == null) node.meter.removeAttribute("value");
    else node.meter.value = current.progress;
    I18n.set(node.status, backlog.has(entry.id) ? stages.capacity : entry.state === "ready" && entry.launchable ? "Prêt" :
      () => progressText(phase === "cancelling" ? {progress: null} : current, stage || phase));
    const settings = entry.options._summary || {};
    I18n.set(node.plan, () => [
      entry.editing && t(settings.operation),
      !current.result.size && entry.estimated_size && t("Estimation {size}", {size: sizeText(entry.estimated_size)}),
      entry.editing && settings.rates?.video && t("Débit vidéo ≈ {rate}", {rate: rateText(settings.rates.video)}),
      entry.editing && settings.rates?.audio && t("Débit audio ≈ {rate}", {rate: rateText(settings.rates.audio)}),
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
    if (backlog.has(entry.id)) {
      node.cancel.hidden = node.cancel.disabled = false;
      node.row.dataset.state = "queued";
    }
    node.retry.hidden = !entry.retryable || backlog.has(entry.id);
    node.remove.hidden = backlog.has(entry.id) || isActive({state: phase});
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
    node.settings.hidden = !entry.editing || backlog.has(entry.id);
    node.sample.hidden = !entry.editing;
    if (!dirty.has(entry.id)) {
      const signature = JSON.stringify(entry.choices);
      if (node.signature !== signature) {
        node.format.replaceChildren(...entry.choices.map((choice) => I18n.option(choice.label, choice.id)));
        node.signature = signature;
      }
      if (chosen) node.format.value = chosen.id;
      node.toggle.checked = Boolean(entry.options.target_mb);
      node.toggle.onchange();
      node.form.elements.target_mb.value = entry.options.target_mb ?? "";
      node.form.elements.artist.value = entry.options.tags?.artist?.value ?? "";
      node.form.elements.album.value = entry.options.tags?.album?.value ?? "";
      node.form.elements.privacy.value = entry.options.privacy || "keep";
      rowAudio(node, entry, {audio_tracks: entry.options.audio_tracks, audio_default: entry.options.audio_default});
    }
    const choice = entry.choices.find(option => option.id === node.format.value) || chosen;
    showTagFields(node.form, choice?.tag_fields || []);
  }

  function stats(queued, total, done) {
    const bytes = item => item.source?.info.size;
    const final = item => item.result.size || item.estimated_size;
    const known = entries.every(bytes) && !deferredLinks.length;
    const size = known && entries.reduce((sum, item) => sum + bytes(item), 0) +
      queued.reduce((sum, task) => sum + task.file.size, 0);
    const estimate = !queued.length && !deferredLinks.length && entries.every(final) &&
      entries.reduce((sum, item) => sum + final(item), 0);
    const completed = known && entries.reduce((sum, item) => sum + (item.result.url ? bytes(item) : 0), 0);
    const percent = size ? completed * 100 / size : total ? done * 100 / total : 0;
    const remaining = entries.filter(item => !item.result.url && !item.error && item.state !== "cancelled");
    const eta = remaining.length === 1 && !queued.length && !deferredLinks.length && remaining[0].metrics?.eta;
    $("batch-meter").value = percent;
    $("batch-meter").dataset.waiting = backlog.size;
    $("batch-meter").dataset.links = deferredLinks.length;
    I18n.set($("batch-stats"), () => [
      size ? t("Volume traité {progress} %", {progress: I18n.number(percent)})
        : t("Fichiers terminés {progress} %", {progress: I18n.number(percent)}),
      size && t("Sources {size}", {size: sizeText(size)}),
      estimate && (done === total ? t("Résultats {size}", {size: sizeText(estimate)})
        : t("Estimation {size}", {size: sizeText(estimate)})),
      size && estimate && estimate < size && t("Gain ≈ {gain} %", {gain: I18n.number(100 * (1 - estimate / size))}),
      eta > 0 && t("Reste ≈ {time}", {time: durationText(eta)}),
    ].filter(Boolean).join(" · "));
    renderRail();
  }

  function sortRows() {
    const query = $("batch-search").value.toLocaleLowerCase().trim();
    const key = $("batch-sort").value;
    const direction = $("batch-order").getAttribute("aria-pressed") === "true" ? -1 : 1;
    const collator = new Intl.Collator(I18n.locale(), {numeric: true, sensitivity: "base"});
    function field(entry) {
      const info = entry.source?.info || {};
      return {added: entry.added, name: entry.name, type: t(entry.type), state: t(stages[entry.state]),
        size: info.size, format: info.container || info.format, duration: info.duration,
        progress: entry.state === "done" ? 100 : entry.progress}[key] ?? "";
    }
    const ordered = [...entries].sort((a, b) => direction * collator.compare(field(a), field(b)));
    let previous = null;
    for (const entry of ordered) {
      const row = rows.get(entry.id).row;
      row.hidden = ![entry.name, entry.relative_path, entry.proposed_name].some(name => name?.toLocaleLowerCase().includes(query));
      const next = previous ? previous.nextElementSibling : list.firstElementChild;
      if (row !== next && !row.contains(document.activeElement) && !row.contains($("sample-panel"))) list.insertBefore(row, next);
      previous = row;
    }
  }

  $("batch-sort").onchange = $("batch-search").oninput = sortRows;
  $("batch-order").onclick = event => {
    const node = event.currentTarget;
    node.setAttribute("aria-pressed", node.getAttribute("aria-pressed") !== "true");
    sortRows();
  };
  document.addEventListener("mediasmith:language", sortRows);
  $("batch-target").onchange = event => {
    const target = $("batch-apply").elements.target_mb;
    targetChanged = true;
    target.disabled = target.closest("label").hidden = !event.target.checked;
    if (!target.disabled) target.focus();
  };
  $("batch-apply").elements.pattern.oninput = () => { patternChanged = true; };
  for (const action of ["all", "none"]) {
    $("batch-" + action).onclick = () => {
      for (const [id, node] of rows) {
        if (action === "all" && !node.row.hidden) selected.add(id);
        if (action === "none") selected.delete(id);
        node.select.checked = selected.has(id);
      }
      renderCounts();
      updateCommonTags();
    };
  }
  for (const action of ["cancel", "remove"]) {
    $("batch-" + action).onclick = () => {
      for (const id of selected) backlog.delete(id);
      modify({action: action + "-selected", ...subset()});
    };
  }

  function renderCounts() {
    const choices = picked();
    const ready = choices.filter(entry => entry.launchable && !backlog.has(entry.id) && !actionErrors.has(entry.id)).length;
    const queued = pending();
    const moving = queued.filter(item => item.running && item.phase === "uploading").length;
    const failed = entries.filter((entry) => entry.state === "error" || entry.error || actionErrors.has(entry.id)).length;
    const running = moving + entries.filter(entry => ["running", "cancelling"].includes(entry.state)).length;
    const waiting = backlog.size + deferredLinks.length + queued.length - moving + entries.filter(entry => entry.state === "queued" || entry.state === "staging").length;
    const done = entries.filter((entry) => entry.result.url).length;
    const cancelled = entries.filter(entry => entry.state === "cancelled").length;
    const total = entries.length + queued.length + deferredLinks.length;
    $("batch-tools").hidden = total === 0;
    $("batch-empty").hidden = total !== 0;
    I18n.set($("batch-total"), () => plural(total, "{count} fichier", "{count} fichiers"));
    $("batch-remove").disabled = busy || !choices.some(entry => selected.has(entry.id) && !isActive(entry));
    $("batch-cancel").disabled = busy || !choices.some(entry => selected.has(entry.id) && (isActive(entry) || backlog.has(entry.id)));
    I18n.set($("batch-selected"), () => selected.size
      ? t("Sélection · {count} / {total}", {count: selected.size, total: entries.length})
      : t("Sans sélection, les actions concernent tout le lot."));
    I18n.set($("batch-apply").querySelector("button"), selected.size
      ? "Appliquer à la sélection" : "Appliquer à tous les éléments compatibles");
    stats(queued, total, done);
    I18n.set($("batch-counts"), () => total ? [
      t("{count} sur {total} terminés", {count: done, total}),
      t("{count} en cours", {count: running}),
      t("{count} en attente", {count: waiting}),
      t("{count} en erreur", {count: failed}),
      plural(entries.filter(item => item.launchable && !backlog.has(item.id)).length, "{count} prêt", "{count} prêts"),
      cancelled && plural(cancelled, "{count} annulé", "{count} annulés"),
      dirty.size && t("Enregistrez les réglages modifiés avant le lancement."),
    ].filter(Boolean).join(" · ") : "");
    $("batch-launch").disabled = busy || !ready || Boolean(dirty.size);
    I18n.set($("batch-launch"), ready ?
      () => plural(ready, "Convertir {count} fichier", "Convertir {count} fichiers") : "Convertir le lot");
    $("batch-retry").hidden = !choices.some((entry) => entry.retryable && entry.state === "error");
    $("batch-retry").disabled = busy || Boolean(dirty.size);
    completed.hidden = !choices.some(item => item.result.url);
    I18n.set(completed, selected.size ? "Télécharger la sélection en ZIP" : "Télécharger l’archive ZIP");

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
        selected.delete(id);
        matches.delete(id);
        backlog.delete(id);
        for (const [key, record] of originals) if (record.id === id) originals.delete(key);
        dirty.delete(id);
        actionErrors.delete(id);
      }
    }
    for (const entry of items) {
      const key = JSON.stringify([entry, backlog.has(entry.id), actionErrors.get(entry.id)]);
      if (rows.get(entry.id)?.key !== key) {
        updateRow(entry);
        rows.get(entry.id).key = key;
      }
      if (batchSample?.host === rows.get(entry.id).row && batchSample.context.job.id !== entry.source?.id) {
        batchSample = null;
        if (tab === "batch") samplePanel.show(null);
      }
    }
    sortRows();
    const common = $("batch-common-format");
    const formats = new Map();
    for (const entry of items.filter((item) => item.editing)) {
      for (const choice of entry.choices) formats.set(choice.id, choice.id === "mp4" ? "MP4" : choice.label);
    }
    const signature = JSON.stringify([...formats]);
    if (common.dataset.formats !== signature) {
      const previous = common.value;
      common.replaceChildren(I18n.option("Sans changement", ""),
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
      audio.replaceChildren(I18n.option("Sans changement", ""),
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
    for (const entry of picked().filter(item => item.editing)) {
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
    // A replacement may finish uploading during a change. Serialize it
    // with the active write instead of silently dropping the second change.
    if (payload.action === "replace") {
      while (busy) await settled;
    } else if (busy) return false;
    busy = true;
    let release;
    settled = new Promise(resolve => { release = resolve; });
    const previousIds = new Set(entries.map(entry => entry.id));
    snapshotCount++;
    report();
    renderCounts();
    try {
      const data = await batchRequest("/api/batch/change/", payload);
      if (saved) saved();
      if (payload.action === "urls" && data.remaining) {
        deferredLinks.push(...payload.urls.split("\n").filter(line => line.trim()).slice(-data.remaining));
      }
      if (["launch", "retry-all"].includes(payload.action)) {
        for (const id of payload.items || []) backlog.delete(id);
        for (const id of data.waiting || []) backlog.set(id, payload.action);
      }
      if (payload.item) actionErrors.delete(payload.item);
      if (payload.action === "apply") {
        for (const entry of picked()) actionErrors.delete(entry.id);
      }
      // Sealing a parallel import can race this response. Keep new rows
      // until the next complete server snapshot, without reviving removals.
      const returned = new Set(data.items.map(entry => entry.id));
      for (const entry of entries) {
        if (!previousIds.has(entry.id) && !returned.has(entry.id)) data.items.push(entry);
      }
      synchronize(data);
      if (payload.action === "apply") {
        announce(() => [plural(data.changed, "{count} élément réglé.", "{count} éléments réglés."),
          t("{count} sans réglage compatible.", {count: data.skipped})].join(" "));
        if (data.skipped) report(() => [
          plural(data.skipped, "{count} élément sans réglage compatible.", "{count} éléments sans réglage compatible."),
          t("Vérifiez le format ou la taille demandée."),
        ].join(" "));
      }
      return true;
    } catch (error) {
      report(error.message);
      return false;
    } finally {
      busy = false;
      release();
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
      if (busy) return;
      if (deferredLinks.length) {
        const urls = deferredLinks.splice(0).join("\n");
        if (!await modify({action: "urls", urls})) {
          $("batch-urls").value = [urls, $("batch-urls").value].filter(Boolean).join("\n");
        }
      } else if (backlog.size) {
        const action = backlog.values().next().value;
        const items = [...backlog.keys()].filter(id => backlog.get(id) === action);
        await modify({action, items});
      } else if (entries.length && (!panel.hidden || entries.some(isActive))) {
        const version = snapshotCount;
        const data = await batchRequest("/api/batch/");
        if (version === snapshotCount) render(data.items);
      }
    } catch (error) {
      if (!panel.hidden) report(error.message);
    } finally {
      if (backlog.size || deferredLinks.length || entries.some(isActive)) schedule(panel.hidden ? 1800 : 1000);
    }
  }

  async function enqueue(file, relative, key, replace) {
    const previous = originals.get(key);
    const record = {};
    originals.set(key, record);
    try {
      const sending = Transfers.send(file, relative, true);
      renderCounts();
      const data = await sending;
      if (!data) return;
      record.id = data.item.id;
      record.fingerprint = data.fingerprint;
      if (!replace && previous?.fingerprint === record.fingerprint) matches.add(record.id);
      snapshotCount++;
      if (!entries.some(entry => entry.id === record.id)) render([...entries, data.item]);
      if (replace) await modify({action: "replace", item: replace, replacement: record.id});
    } catch (error) {
      const warning = element("div", "", "duplicate");
      warning.append(element("p", () => file.name + " · " + I18n.message(error.message), "error"));
      const retry = button("Réessayer");
      retry.onclick = () => { warning.remove(); enqueue(file, relative, key); };
      const remove = button("Retirer");
      remove.onclick = () => warning.remove();
      warning.append(retry, remove);
      $("batch-duplicates").append(warning);
    } finally {
      if (!record.id && originals.get(key) === record) {
        if (previous) originals.set(key, previous);
        else originals.delete(key);
      }
      renderCounts();
      schedule(300);
    }
  }

  function duplicate(file, relative, key, original) {
    const warning = element("div", "", "duplicate");
    warning.append(element("strong", () => t("Doublon possible · {name}", {name: relative || file.name})));
    const choices = element("div", "", "batch-buttons");
    const keep = button("Conserver les deux");
    const skip = button("Ignorer");
    keep.onclick = () => { warning.remove(); enqueue(file, relative, key); };
    skip.onclick = () => warning.remove();
    choices.append(keep, skip);
    const entry = entries.find(item => item.id === original.id);
    if (entry && !isActive(entry) && !backlog.has(entry.id) && !entry.result.url &&
        entries.length + pending().length < Number(document.body.dataset.maxBatch)) {
      const replace = button("Remplacer");
      replace.onclick = () => { warning.remove(); enqueue(file, relative, key, entry.id); };
      choices.append(replace);
    }
    warning.append(choices);
    $("batch-duplicates").append(warning);
  }

  function addFiles(files, folders = new Map()) {
    if (!files.length || document.body.dataset.allowUpload === "0") return;
    report();
    const max = Number(document.body.dataset.maxMb) * 1048576;
    for (const file of files) {
      if (file.size > max) {
        report(() => t("{name} dépasse {size}.", {name: file.name, size: sizeText(max)}));
        continue;
      }
      const relative = folders.get(file) || file.webkitRelativePath || "";
      const key = file.name.normalize().toLowerCase() + ":" + file.size;
      if (originals.has(key)) duplicate(file, relative, key, originals.get(key));
      else if (entries.length + pending().length >= Number(document.body.dataset.maxBatch)) {
        return report(() => t("Ce dépôt dépasse {limit} fichiers. Déposez un dossier plus petit.", {limit: document.body.dataset.maxBatch}));
      } else enqueue(file, relative, key);
    }
  }

  for (const source of ["files", "folder"]) {
    const field = $(`batch-${source}`);
    $(`batch-${source}-button`).addEventListener("click", () => {
      field.click();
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
      if (event === "drop") collectDrop(interaction.dataTransfer);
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
    modify({action: "apply", ...subset(), ...data});
  });
  $("batch-launch").addEventListener("click", () => {
    const items = picked().filter(item => item.launchable && !backlog.has(item.id) && !actionErrors.has(item.id));
    if (items.length) modify({action: "launch", items: items.map(item => item.id)});
  });
  $("batch-retry").addEventListener("click", () => modify({action: "retry-all", ...subset()}));
  completed.addEventListener("click", async event => {
    if (completed.dataset.ready) return;
    event.preventDefault();
    if (archiving) return;
    archiving = true;
    completed.setAttribute("aria-busy", "true");
    try {
      const job = await batchRequest("/api/batch/archive/", subset());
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
  document.addEventListener("mediasmith:transfers", renderCounts);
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
