"use strict";

const $ = (id) => document.getElementById(id);
const sourceTabs = ["youtube", "convert"];
const tabs = [...sourceTabs, "batch"];
const sources = {youtube: null, convert: null};
const submitting = {youtube: false, convert: false};
const stages = {
  queued: "En attente", downloading: "Téléchargement", analysing: "Analyse",
  converting: "Conversion", assembling: "Assemblage des pistes", archiving: "Création du ZIP", ready: "Analysé",
  done: "Terminé", error: "Erreur", cancelling: "Annulation en cours…", cancelled: "Annulé",
};
const tasks = new Map();
const pageJobs = new Map();
const taskActions = new Map();
const cancellingRequests = new Set();
const uploadLimit = document.querySelector("[data-upload-limit]");
if (uploadLimit) I18n.set(uploadLimit, () => sizeText(Number(document.body.dataset.maxMb) * 1048576));
let tab = {"#convertir": "convert", "#lot": "batch"}[location.hash] || "youtube";
const planVersion = {youtube: 0, convert: 0};
const planTimer = {};
const planFingerprint = {};
const launching = {youtube: false, convert: false};
const taskWaiters = new Map();
const samplePanel = new SamplePanel($("sample-panel"));
const editors = Object.fromEntries(sourceTabs.map(name => [name, new ExportEditor(name, () => schedulePlan(name), syncMonitor)]));
const dockedPlayer = window.matchMedia("(min-width: 1024px)");
const youtubeOptions = $("youtube-options");
let railJobs = [];
let railBatch = [];
let refreshTimer;
let refreshVersion = 0;

function isActive(job) {
  return job && ["queued", "running", "cancelling"].includes(job.state);
}

function sizeText(bytes) {
  if (bytes >= 1073741824) return `${I18n.number(bytes / 1073741824)} ${t("Go")}`;
  if (bytes >= 1048576) return `${I18n.number(bytes / 1048576)} ${t("Mo")}`;
  if (bytes >= 1024) return `${I18n.number(bytes / 1024)} ${t("Ko")}`;
  return `${I18n.number(bytes)} ${t("o")}`;
}

function durationText(seconds) {
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  const rest = String(total % 60).padStart(2, "0");
  if (minutes < 60) return `${minutes}:${rest}`;
  return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}:${rest}`;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) I18n.set(node, text);
  if (className) node.className = className;
  return node;
}

class RequestError extends Error {}

async function request(path, data) {
  const options = {headers: {"Accept": "application/json"}};
  if (data !== undefined) {
    options.method = "POST";
    options.headers["X-CSRFToken"] = document.querySelector('meta[name="csrf-token"]').content;
    if (data instanceof FormData) {
      options.body = data;
    } else {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(data);
    }
  }
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = response.status === 413 ? "Le fichier dépasse la limite de taille autorisée." : "Le serveur ne répond pas à cette demande.";
    throw new RequestError(body.error_source || body.error || message);
  }
  return body;
}

function activate(next, focus = false) {
  tab = next;
  for (const name of tabs) {
    const current = name === next;
    const control = $(`tab-${name}`);
    control.setAttribute("aria-selected", current);
    control.tabIndex = current ? 0 : -1;
    $(`panel-${name}`).hidden = !current;
    if (current && focus) control.focus();
  }
  document.querySelector(".workspace-grid").hidden = next === "batch";
  history.replaceState(null, "", {convert: "#convertir", batch: "#lot"}[next] || location.pathname + location.search);
  for (const [name, editor] of Object.entries(editors)) if (name !== next) editor.player?.pause();
  renderPreview();
  syncMonitor();
  renderRail();
  document.dispatchEvent(new CustomEvent("mediasmith:tab", {detail: next}));
}

for (const name of tabs) {
  $(`tab-${name}`).addEventListener("click", () => activate(name));
  $(`tab-${name}`).addEventListener("keydown", (event) => {
    const index = tabs.indexOf(name);
    const keys = {ArrowLeft: tabs[(index + tabs.length - 1) % tabs.length], ArrowRight: tabs[(index + 1) % tabs.length],
      Home: tabs[0], End: tabs.at(-1)};
    if (!keys[event.key]) return;
    event.preventDefault();
    activate(keys[event.key], true);
  });
}

function renderPreview() {
  if (tab === "batch") {
    samplePanel.show(batchSample?.context || null, batchSample?.host);
    return;
  }
  const job = sources[tab];
  const info = job?.info || {};
  const ready = job?.state === "ready";
  const thumbnail = ready && (info.thumbnail || (info.preview === "image" && info.preview_url));
  const audio = ready && info.preview === "audio" && info.preview_url;
  const picture = $("media-preview");
  const player = $("audio-preview");
  const monitor = $("monitor");
  $("monitor-empty").hidden = Boolean(thumbnail || audio);
  monitor.classList.toggle("has-media", Boolean(thumbnail || audio));
  monitor.classList.toggle("show-alpha", Boolean(info.alpha));
  monitor.classList.toggle("show-background", Boolean(info.alpha && !$("background-field").hidden && tab === "convert"));
  monitor.style.setProperty("--jpeg-background", $("convert-options").elements.background.value);
  picture.hidden = !thumbnail;
  player.hidden = !audio;
  if (thumbnail && picture.getAttribute("src") !== thumbnail) picture.src = thumbnail;
  if (!thumbnail) picture.removeAttribute("src");
  I18n.attr(picture, "alt", info.thumbnail ? "Miniature YouTube" : "Aperçu du fichier source");
  if (audio && player.getAttribute("src") !== audio) player.src = audio;
  if (!audio && player.hasAttribute("src")) {
    player.removeAttribute("src");
    player.load();
  }
  $("monitor-status").hidden = !job;
  $("monitor-status").dataset.state = job?.state || "";
  I18n.set($("monitor-status"), ready ? "Source analysée" : job ? stages[job.stage] : "");
  I18n.set($("monitor-message"), ready ? "Aucun aperçu disponible" : job?.state === "error" ? "Aperçu indisponible"
    : isActive(job) ? stages[job.stage] : "En attente de source");
  $("media-title").hidden = !ready;
  $("media-title").textContent = info.title || "";
  const rows = [
    info.type === "youtube" ? ["Source", "YouTube"] : [info.type === "image" ? "Format" : "Conteneur", info.container || info.format],
    ["Durée", info.duration && durationText(info.duration)],
    ["Résolution", info.width && info.height ? `${info.width} × ${info.height}` : info.qualities?.map(h => `${h}p`).join(", ")],
    ["Vidéo", info.video_codec && (() => [codecText(info.video_codec), info.fps && `${I18n.number(info.fps)} ${t("i/s")}`].filter(Boolean).join(" · "))],
    ["Audio", info.audio_codec ? codecText(info.audio_codec) : (info.type === "video" && !info.audio ? "Aucune piste" : "")],
    ["Échantillonnage", info.type === "audio" && info.sample_rate && (() => `${I18n.number(info.sample_rate)} Hz`)],
    ["Canaux", info.type === "audio" && info.channels],
    ["Transparence", info.type === "image" && (info.alpha ? "Oui" : "Non")],
    ["Taille", info.size && (() => sizeText(info.size))],
    ["Images", info.frames > 1 && (() => t("{count} · première image traitée", {count: I18n.number(info.frames)}))],
  ].filter(([, value]) => value);
  $("media-properties").hidden = !ready || !rows.length;
  $("media-properties").replaceChildren(...rows.map(([key, value]) => {
    const row = element("div");
    row.append(element("dt", key), element("dd", value));
    return row;
  }));
  samplePanel.show(ready ? sampleContext(tab) : null);
  syncMonitor();
}

let batchSample = null;

function sampleContext(name) {
  const job = sources[name];
  return {id: job.id, job, info: job.info,
    player: () => editors[name].player || (job.info.type === "audio" ? $("audio-preview") : null),
    settings: () => settingsFor(name),
    submit: (settings, start, listen) => request(`/api/jobs/${job.id}/preview/create/`, {...settings, start, listen})};
}

function listenToTrack(name, track) {
  if (name !== tab || !sources[name]) return;
  samplePanel.show(sampleContext(name));
  samplePanel.generate(track);
}

function codecText(codec) {
  return {h264: "H.264", hevc: "H.265", vp9: "VP9", av1: "AV1", aac: "AAC", opus: "Opus"}[codec] || codec.toUpperCase();
}

function syncMonitor() {
  const host = $("monitor-playback");
  const editor = editors[tab];
  for (const candidate of Object.values(editors)) {
    const dock = candidate === editor && dockedPlayer.matches && candidate.field("trim-panel").open;
    candidate.placePlayer(dock ? host : null);
  }
  $("monitor").classList.toggle("is-playing", Boolean(host.querySelector(".clip-player:not([hidden])")));
  if ($("monitor").classList.contains("is-playing")) $("audio-preview").pause();
  const play = $("monitor-play");
  const cover = $("monitor-cover");
  play.hidden = !editor?.job?.info.duration || editor.field("trim-panel").hidden;
  cover.hidden = !editor?.job || !editor.output || editor.field("cover-action").disabled;
  $("monitor-tools").hidden = play.hidden && cover.hidden;
  if (!editor) return;
  for (const [button, field] of [[play, "trim-panel"], [cover, "cover-panel"]]) {
    const panel = editor.field(field);
    button.setAttribute("aria-controls", panel.id);
    button.setAttribute("aria-expanded", panel.open);
  }
}

dockedPlayer.addEventListener("change", syncMonitor);
for (const [button, field] of [["monitor-play", "trim-panel"], ["monitor-cover", "cover-panel"]]) {
  $(button).addEventListener("click", () => {
    const panel = editors[tab]?.field(field);
    if (!panel) return;
    panel.open = true;
    panel.querySelector("summary").focus();
    syncMonitor();
  });
}

$("media-preview").addEventListener("error", () => {
  if (!$("media-preview").hasAttribute("src")) return;
  $("media-preview").hidden = true;
  $("monitor-empty").hidden = false;
  I18n.set($("monitor-message"), "Aucun aperçu disponible");
});

function announce(message) {
  I18n.set($("announcement"), message);
}

function sourceError(name, message, input) {
  I18n.set($(`${name}-error`), message);
  if (input) {
    input.setAttribute("aria-invalid", "true");
    input.focus();
  }
}

function setSource(name, job) {
  const previous = sources[name];
  sources[name] = job;
  try {
    if (previous?.id !== job?.id || previous?.state !== job?.state) {
      if (job?.state === "error") {
        if (name === "youtube") $("youtube-url").setAttribute("aria-invalid", "true");
        sourceError(name, job.error);
      }
      if (job?.state === "ready") announce(() => t("Source analysée. {title}", {title: job.info.title}));
      if (name === "youtube") prepareYoutube(job);
      else prepareConversion(job);
    }
    if (name === tab && (previous?.id !== job?.id || previous?.stage !== job?.stage)) renderPreview();
  } catch (error) {
    console.error("MediaSmith : affichage de l’analyse", error);
    if (job?.state !== "error") sourceError(name, "L’affichage de l’analyse a échoué. Réessayez.");
  } finally {
    allowInputs(name);
  }
}

function allowInputs(name) {
  const busy = submitting[name] || isActive(sources[name]);
  const form = $(name === "youtube" ? "youtube-form" : "remote-form");
  form.querySelector("button").disabled = Boolean(busy) || document.body.dataset[name === "youtube" ? "allowYoutube" : "allowDirect"] === "0";
  if (name === "convert") $("file-picker").disabled = Boolean(busy) || document.body.dataset.allowUpload === "0";
}

async function submitSource(name, path, data, input) {
  if (submitting[name] || isActive(sources[name])) return;
  submitting[name] = true;
  allowInputs(name);
  if (data instanceof FormData) I18n.set($("upload-status"), "Envoi du fichier au serveur…");
  $(`${name}-error`).textContent = "";
  if (input) input.removeAttribute("aria-invalid");
  try {
    setSource(name, null);
    const job = await request(path, data);
    if (!job.id || !job.state) throw new Error("Réponse de création de tâche incomplète.");
    trackJob(job, {retry: () => submitSource(name, path, input ? {url: input.value} : data, input)});
    setSource(name, job);
    announce("Source ajoutée à la file de traitements.");
  } catch (error) {
    if (error instanceof RequestError) sourceError(name, error.message, input);
    else {
      console.error("MediaSmith : démarrage de l’analyse", error);
      sourceError(name, "L’analyse n’a pas pu démarrer. Réessayez.");
    }
  } finally {
    submitting[name] = false;
    if (data instanceof FormData) $("upload-status").textContent = "";
    allowInputs(name);
  }
}

function urlForm(form, name, input, path) {
  $(form).addEventListener("submit", (event) => {
    event.preventDefault();
    submitSource(name, path, {url: $(input).value}, $(input));
  });
  $(input).addEventListener("input", () => {
    $(input).removeAttribute("aria-invalid");
    $(`${name}-error`).textContent = "";
  });
}

urlForm("youtube-form", "youtube", "youtube-url", "/api/source/youtube/");
urlForm("remote-form", "convert", "direct-url", "/api/source/url/");

function importFile(file) {
  if (!file) return;
  const maximum = Number(document.body.dataset.maxMb);
  if (file.size > maximum * 1048576) {
    sourceError("convert", () => t("Le fichier dépasse la limite de {size}.", {size: sizeText(maximum * 1048576)}));
    $("file-picker").focus();
    return;
  }
  const data = new FormData();
  data.set("file", file);
  submitSource("convert", "/api/source/upload/", data);
}

$("file-picker").addEventListener("click", () => $("media-file").click());
$("media-file").addEventListener("change", (event) => {
  importFile(event.target.files[0]);
  event.target.value = "";
});
const drop = $("drop-area");
for (const name of ["dragover", "dragleave", "drop"]) {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.toggle("dragging", name === "dragover");
    if (name === "drop") {
      if (event.dataTransfer.files.length > 1) sourceError("convert", "Importez un seul fichier à la fois.");
      else importFile(event.dataTransfer.files[0]);
    }
  });
}

function prepareYoutube(job) {
  const ready = job?.state === "ready";
  $("youtube-controls").hidden = !ready;
  $("youtube-controls").disabled = !ready;
  $("youtube-launch-error").textContent = "";
  $("yt-launch").hidden = !ready;
  $("yt-launch").disabled = true;
  const info = job?.info || {};
  const mode = $("yt-mode");
  mode.options[0].disabled = ready && !(info.video && info.audio);
  mode.options[1].disabled = ready && !info.video;
  mode.options[2].disabled = ready && !info.audio;
  mode.value = !ready || info.video && info.audio ? "both" : info.video ? "video" : "audio";
  $("yt-profile").value = "max";
  $("yt-audio-format").value = "original";
  $("yt-audio-format").options[1].disabled = ready && !info.mp3;
  $("yt-height").replaceChildren(I18n.option("Meilleure disponible", ""),
    ...(info.qualities || []).map(h => new Option(`${h}p`, h)));
  editors.youtube.bind(job);
  schedulePlan("youtube", 0);
}

function youtubeSettings() {
  return {
    mode: $("yt-mode").value,
    profile: $("yt-profile").value,
    height: Number($("yt-height").value) || null,
    audio_format: $("yt-audio-format").value,
  };
}

function settingsFor(name) {
  return {...(name === "youtube" ? youtubeSettings() : conversionSettings()), ...editors[name].options()};
}

function schedulePlan(name, delay = 140, force = false) {
  const editor = editors[name];
  if (name === "youtube") {
    const mode = $("yt-mode").value;
    const audio = mode === "audio";
    $("profile-field").hidden = audio;
    $("quality-field").hidden = audio;
    $("audio-format-field").hidden = !audio;
    editor.setFormat(editor.output, !audio);
    editor.audioTracks.configure(editor.job?.info.audio_tracks, mode === "both", mode !== "video");
  } else {
    const selected = $("output-format").selectedOptions[0];
    editor.setFormat(selected?.value, selected?.parentNode.dataset.kind === "Vidéo");
    editor.audioTracks.configure(editor.job?.info.audio_tracks, multiAudioFormats.has(selected?.value),
      editor.job?.info.type !== "image");
  }
  if (tab === name) samplePanel.refresh();
  if (tab === name) syncMonitor();
  const settings = settingsFor(name);
  const source = sources[name];
  const fingerprint = JSON.stringify([source?.id, source?.state, settings, editor.coverBusy]);
  if (!force && planFingerprint[name] === fingerprint) return;
  planFingerprint[name] = fingerprint;
  const version = ++planVersion[name];
  clearTimeout(planTimer[name]);
  $(name === "youtube" ? "yt-launch" : "convert-launch").disabled = true;
  if (source?.state !== "ready" || (name === "convert" && !settings.format)) return;
  planTimer[name] = setTimeout(() => updatePlan(name, version), delay);
}

async function updatePlan(name, version) {
  const job = sources[name];
  const editor = editors[name];
  const button = $(name === "youtube" ? "yt-launch" : "convert-launch");
  const value = (key) => editor.summary.querySelector(`[data-summary="${key}"]`);
  const settings = settingsFor(name);
  const fallback = name === "youtube" ? "Préparer le téléchargement" : "Convertir le média";
  if (editor.coverBusy) {
    I18n.set(value("error"), "Attendez la préparation de la pochette.");
    return;
  }
  try {
    const plan = await request(`/api/jobs/${job.id}/plan/`, settings);
    if (version !== planVersion[name]) return;
    if (name === "youtube") editor.setFormat(plan.format, settings.mode !== "audio");
    if (tab === name) syncMonitor();
    const image = job.info.type === "image";
    const renderedDuration = () => plan.duration == null ? t("durée inconnue") : `${I18n.number(plan.duration)} s`;
    const format = plan.format.toUpperCase();
    const properties = {...plan, audio_codec: plan.audio_codec?.toUpperCase() === format ? null : plan.audio_codec};
    const limit = () => I18n.number(settings.target_mb);
    I18n.set(value("source"), () => technicalLine(plan.source) || plan.source.format || t("Propriétés inconnues"));
    I18n.set(value("output"), () => [
      format, technicalLine(properties), !image && renderedDuration(),
      !image && (plan.audio ? audioSummary(plan) || t("avec son") : t("sans son")),
      plan.subtitle_mode && t("sous-titres {mode}", {mode: t(captionModes[plan.subtitle_mode])}),
    ].filter(Boolean).join(" · "));
    I18n.set(value("estimate"), plan.estimated_size
      ? () => t("Environ {size}", {size: sizeText(plan.estimated_size)}) : "Indisponible avant export");
    value("limit").parentElement.hidden = !plan.target_bytes;
    I18n.set(value("limit"), () => plan.target_bytes ? `${limit()} ${t("Mo")}` : "");
    I18n.set(value("operation"), () => [
      t(plan.operation), plan.target_bytes && t("Meilleure qualité possible sous {size} Mo", {size: limit()}),
    ].filter(Boolean).join(" · "));
    const meta = plan.metadata || {};
    const fields = list => list.map(key => t(key)).join(", ");
    I18n.set(value("warning"), () => [
      t(plan.warning),
      meta.incompatible?.length && t("Champs incompatibles · {fields}.", {fields: fields(meta.incompatible)}),
      meta.remove?.length && t("Prévu pour suppression · {fields}.", {fields: fields(meta.remove)}),
      meta.conflicts?.length && t("Le nettoyage a priorité sur les modifications · {fields}.", {fields: fields(meta.conflicts)}),
    ].filter(Boolean).join(" "));
    value("error").textContent = "";
    I18n.set(button, () => plan.target_bytes
      ? t("Compresser {type} à {size} Mo maximum", {type: t(image ? "l’image" : plan.video_codec ? "la vidéo" : "l’audio"), size: limit()})
      : settings.trim ? t("Exporter {duration} en {format}", {duration: renderedDuration(), format}) : t(fallback));
    button.disabled = launching[name];
  } catch (error) {
    if (version !== planVersion[name]) return;
    I18n.set(value("output"), "Réglages à corriger");
    I18n.set(value("estimate"), "—");
    value("limit").parentElement.hidden = true;
    value("operation").textContent = "";
    value("warning").textContent = "";
    I18n.set(value("error"), error.message);
    I18n.set(button, fallback);
  }
}

youtubeOptions.addEventListener("change", event => {
  if (!event.target.closest(".export-controls")) schedulePlan("youtube");
});

function prepareConversion(job) {
  const info = job?.info || {};
  const ready = job?.state === "ready";
  const form = $("convert-options");
  form.reset();
  $("advanced").open = false;
  $("convert-launch-error").textContent = "";
  const available = ready && Boolean(info.outputs.length);
  $("convert-format-field").hidden = $("convert-export-settings").hidden = !available;
  $("convert-settings-hint").hidden = available;
  I18n.set($("convert-settings-hint"), ready ? "Aucun format de sortie disponible avec le moteur installé." : "Importez un média pour afficher ses formats de sortie.");
  const select = $("output-format");
  select.replaceChildren();
  const groups = new Map();
  for (const item of info.outputs || []) {
    if (!groups.has(item.group)) {
      const group = element("optgroup");
      group.dataset.kind = item.group;
      I18n.attr(group, "label", item.group);
      groups.set(item.group, group);
      select.append(group);
    }
    groups.get(item.group).append(I18n.option(item.label, item.id));
  }
  editors.convert.bind(job, select.value);
  updateConversionFields();
}

function updateConversionFields() {
  const info = sources.convert?.info || {};
  const form = $("convert-options");
  const output = $("output-format");
  const image = info.type === "image";
  const video = output.selectedOptions[0]?.parentNode.dataset.kind === "Vidéo";
  const audioRate = ["mp3", "m4a", "ogg", "opus"].includes(output.value);
  const quality = ["jpg", "webp", "avif", "png", "tiff"].includes(output.value);
  const background = output.value === "jpg" && info.alpha;
  const visible = {width: image, height: image || video, fps: video, bitrate: audioRate, ratio: image, background};
  for (const [field, shown] of Object.entries(visible)) {
    $(`${field}-field`).hidden = !shown;
    form.elements[field].disabled = !shown;
  }
  $("quality-number-field").hidden = !quality;
  form.elements.quality.disabled = !quality;
  I18n.set($("quality-label"), ["png", "tiff"].includes(output.value) ? "Compression (1 à 100)" : "Qualité (1 à 100)");
  const label = form.elements.height;
  label.min = video ? 2 : 1;
  label.max = video ? Math.min(info.height || 8192, 8192) : 8192;
  $("advanced").hidden = !(image || video || audioRate);
  if (tab === "convert") renderPreview();
  schedulePlan("convert");
}

$("output-format").addEventListener("change", updateConversionFields);
$("convert-options").elements.background.addEventListener("input", renderPreview);
$("convert-options").addEventListener("input", event => {
  if (!event.target.closest(".export-controls") && event.target.id !== "output-format") schedulePlan("convert");
});
$("advanced").addEventListener("toggle", () => schedulePlan("convert"));

function conversionSettings() {
  const form = $("convert-options");
  const options = {format: $("output-format").value};
  if ($("advanced").open) {
    for (const field of ["width", "height", "fps", "bitrate", "quality"]) {
      const input = form.elements[field];
      if (!input.disabled && input.value) options[field] = Number(input.value);
    }
    if (!form.elements.ratio.disabled) options.ratio = form.elements.ratio.checked;
  }
  if (!form.elements.background.disabled) options.background = form.elements.background.value;
  return options;
}

async function launch(name, settings, button) {
  const job = sources[name];
  if (job?.state !== "ready" || button.disabled || launching[name]) return;
  const errorBox = $(`${name}-launch-error`);
  launching[name] = true;
  button.disabled = true;
  errorBox.textContent = "";
  try {
    await queueExport(name, job, settings);
    announce("Traitement ajouté à la file.");
    $("tasks").focus();
  } catch (error) {
    I18n.set(errorBox, error.message);
  } finally {
    launching[name] = false;
    schedulePlan(name, 0, true);
  }
}

async function queueExport(name, source, settings) {
  const job = await request(`/api/jobs/${source.id}/launch/`, settings);
  trackJob(job, {retry: () => queueExport(name, source, settings), change: () => {
    activate(name);
    (name === "youtube" ? $("yt-mode") : $("output-format")).focus();
  }, source: source.id, tab: name});
}

$("youtube-options").addEventListener("submit", (event) => {
  event.preventDefault();
  launch("youtube", settingsFor("youtube"), $("yt-launch"));
});
$("convert-options").addEventListener("submit", (event) => {
  event.preventDefault();
  launch("convert", settingsFor("convert"), $("convert-launch"));
});

function taskDiagnostic(identity, detail) {
  return [
    detail?.stage && t("Étape : {stage}", {stage: t(stages[detail.stage] || detail.stage)}),
    identity && t("Référence : {id}", {id: identity}),
    detail?.engine,
  ].filter(Boolean).join("\n");
}

function trackJob(job, action) {
  pageJobs.set(job.id, job);
  taskActions.set(job.id, action);
  scheduleRefresh(0);
  renderTasks();
}

function waitForTask(identity) {
  const saved = pageJobs.get(identity);
  if (saved?.state === "done") return Promise.resolve(saved);
  if (saved?.state === "error" || saved?.state === "cancelled") {
    return Promise.reject(new Error(saved.error || "Traitement annulé."));
  }
  return new Promise((resolve, reject) => taskWaiters.set(identity, {resolve, reject}));
}

function progressText(job, stage) {
  const metrics = job.metrics || {};
  return [t(stages[stage] || stage),
    job.progress != null && t("{progress} % de l’étape", {progress: I18n.number(job.progress)}),
    metrics.speed > 0 && `${sizeText(metrics.speed)}/s`,
    metrics.bytes > 0 && (job.progress == null || stage === "archiving") &&
      [sizeText(metrics.bytes), metrics.total_bytes && sizeText(metrics.total_bytes)].filter(Boolean).join(` ${t("sur")} `),
    metrics.elapsed != null && (metrics.duration
      ? t("{time} traitée sur {total}", {time: durationText(metrics.elapsed), total: durationText(metrics.duration)})
      : t("{time} traitée", {time: durationText(metrics.elapsed)})),
    metrics.eta > 0 && t("environ {time} restante", {time: durationText(metrics.eta)}),
    metrics.attempt > 1 && t("essai {attempt} sur 3", {attempt: metrics.attempt}),
  ].filter(Boolean).join(" · ");
}

function cancellationState(identity, state) {
  return cancellingRequests.has(identity) ? "cancelling" : state;
}

function updateCancelButton(button, state, title, status, generated = false) {
  const focused = document.activeElement === button;
  button.hidden = !isActive({state});
  I18n.attr(button, "aria-label", () => t("Annuler {title}", {title: generated ? t(title) : title}));
  button.setAttribute("aria-disabled", state === "cancelling");
  if (button.hidden && focused) status.focus();
}

async function cancelTask(identity, report) {
  const current = pageJobs.get(identity);
  if (!pageJobs.has(identity) || cancellingRequests.has(identity) ||
      (current && (!isActive(current) || current.state === "cancelling"))) return;
  const notify = () => {
    renderTasks();
    document.dispatchEvent(new CustomEvent("mediasmith:cancel", {detail: identity}));
  };
  report("");
  cancellingRequests.add(identity);
  announce(stages.cancelling);
  notify();
  try {
    const job = await request(`/api/jobs/${identity}/cancel/`, {});
    pageJobs.set(identity, job);
    for (const name of sourceTabs) if (sources[name]?.id === identity) setSource(name, job);
  } catch (error) {
    report(error instanceof RequestError ? error.message : "L’annulation n’a pas pu être confirmée. Réessayez.");
  } finally {
    cancellingRequests.delete(identity);
    notify();
    scheduleRefresh(0);
  }
}

function renderTasks() {
  for (const [id, waiter] of taskWaiters) {
    const job = pageJobs.get(id);
    if (job?.state === "done") waiter.resolve(job);
    else if (job?.state === "error" || job?.state === "cancelled") waiter.reject(new Error(job.error || "Traitement annulé."));
    else continue;
    taskWaiters.delete(id);
  }
  const list = $("task-list");
  const shown = [...pageJobs.values()].filter(job => job && job.state !== "ready").reverse();
  $("tasks").hidden = $("queue-link").hidden = pageJobs.size === 0;
  railJobs = shown;
  I18n.set($("task-count"), () => plural(shown.length, "{count} tâche", "{count} tâches"));
  I18n.set($("tasks-empty"), [...pageJobs.values()].includes(null)
    ? "Récupération des traitements…" : "Aucun export lancé.");
  renderRail();
  $("tasks-empty").hidden = shown.length > 0;
  const included = new Set(shown.map(job => job.id));
  for (const [id, task] of tasks) {
    if (!included.has(id)) {
      task.row.remove();
      tasks.delete(id);
    }
  }
  let position = list.firstElementChild;
  for (const job of shown) {
    let task = tasks.get(job.id);
    if (!task) {
      const row = element("li", "", "task");
      row.dataset.job = job.id;
      const summary = element("div", "", "task-summary");
      const title = element("strong");
      const detail = element("span", "", "task-detail");
      const diagnostic = element("details", "", "task-diagnostic");
      const diagnosticText = element("pre");
      diagnostic.append(element("summary", "Détails techniques"), diagnosticText);
      const recovery = element("div", "", "task-side");
      const attachments = element("div", "", "attachment-links");
      const state = element("span", "", "task-state");
      state.tabIndex = -1;
      const progress = element("progress");
      progress.max = 100;
      I18n.attr(progress, "aria-label", "Progression de l’étape");
      const link = element("a", "Télécharger", "primary");
      const arrow = element("span", "↓");
      arrow.setAttribute("aria-hidden", "true");
      link.append(arrow);
      const cancel = element("button", "Annuler", "secondary task-cancel");
      cancel.type = "button";
      const cancelError = element("p", "", "error");
      cancelError.setAttribute("role", "status");
      cancel.addEventListener("click", () => cancelTask(job.id, message => { I18n.set(cancelError, message); }));
      const side = element("div", "", "task-side");
      summary.append(title, detail, attachments, diagnostic, recovery, cancelError);
      side.append(state, progress, cancel, link);
      row.append(summary, side);
      task = {row, title, detail, diagnostic, diagnosticText, recovery, attachments, state, progress, link, cancel, previous: null};
      tasks.set(job.id, task);
    }
    if (position === task.row) position = position.nextElementSibling;
    else list.insertBefore(task.row, position);
    const state = cancellationState(job.id, job.state);
    const stage = state === job.state ? job.stage : state;
    const progress = state === "cancelling" ? null : job.progress;
    const status = progressText(state !== job.state ? {progress: null} : job, stage);
    if (task.previous === stage && task.previousStatus === status && task.previousState === state) continue;
    if (task.previous && task.previous !== stage && ["done", "error", "cancelled"].includes(state)) {
      announce(() => [t(stages[stage]), job.result.name || I18n.message(job.error) || (job.generated_title ? t(job.title) : job.title)].join(". "));
    }
    task.previous = stage;
    task.previousStatus = status;
    task.previousState = state;
    task.row.dataset.state = state;
    I18n.set(task.title, () => job.result.name || (job.generated_title ? t(job.title) : job.title));
    const removed = job.result.verification?.removed || [];
    I18n.set(task.detail, job.error || (() => [
      job.result.size && `${job.result.format} · ${sizeText(job.result.size)}`,
      job.result.target_bytes && t("Limite vérifiée · {size} sur {limit}", {
        size: sizeText(job.result.verified_size), limit: sizeText(job.result.target_bytes),
      }),
      removed.length && t("Suppression vérifiée · {fields}", {fields: removed.map(key => t(key)).join(", ")}),
    ].filter(Boolean).join(" · ")));
    task.diagnostic.hidden = job.state !== "error";
    I18n.set(task.diagnosticText, () => taskDiagnostic(job.id, job.diagnostic));
    task.recovery.replaceChildren();
    if (job.state === "error") renderRecovery(job, task);
    task.attachments.replaceChildren(...(job.result.attachments || []).map(item => {
      const link = element("a", () => t("Sous-titres · {name}", {name: item.name}));
      link.href = item.url;
      link.dataset.outputName = item.name;
      return link;
    }));
    I18n.set(task.state, () => progressText(state !== job.state ? {progress: null} : job, stage));
    updateCancelButton(task.cancel, state, job.title, task.state, job.generated_title);
    task.progress.hidden = state !== "running" || stage === "queued";
    task.progress.value = progress ?? 0;
    if (progress == null) task.progress.removeAttribute("value");
    task.link.hidden = !job.result.url;
    if (job.result.url) {
      task.link.href = job.result.url;
      task.link.dataset.outputName = job.result.name;
    }
  }
}

function renderRecovery(job, task) {
  const action = taskActions.get(job.id);
  if (!action) return;
  const retry = element("button", "Réessayer", "secondary");
  retry.type = "button";
  retry.addEventListener("click", async () => {
    retry.disabled = true;
    try { await action.retry(); }
    catch (error) { I18n.set(task.detail, error.message); }
    finally { retry.disabled = false; }
  });
  task.recovery.append(retry);
  if (action.change && sources[action.tab]?.id === action.source && /format|codec|encodeur|réglage|plafond/i.test(job.error)) {
    const change = element("button", "Changer de format", "secondary");
    change.type = "button";
    change.addEventListener("click", () => {
      if (sources[action.tab]?.id === action.source) action.change();
      else I18n.set(task.detail, "Importez de nouveau le média pour choisir un autre format.");
    });
    task.recovery.append(change);
  }
}

function renderRail() {
  const relevant = tab === "batch" ? railBatch : railJobs;
  const active = relevant.filter(isActive);
  const current = active.find(job => job.state === "running") || active[0];
  const count = active.length;
  $("rail-count").textContent = String(tab === "batch" ? railBatch.length : count).padStart(2, "0");
  $("active-count").hidden = count === 0;
  $("active-count").textContent = count;
  const progress = $("signature-progress");
  const measured = current?.state === "running" && Number.isFinite(current.progress);
  progress.hidden = !measured;
  if (measured) progress.style.setProperty("--progress", `${Math.min(100, Math.max(0, current.progress))}%`);
  const status = $("task-current");
  status.hidden = !current;
  I18n.set(status, () => current ? [t(stages[current.stage] || stages[current.state]), measured && t("{progress} %", {progress: I18n.number(current.progress)})].filter(Boolean).join(" · ") : "");
}

document.addEventListener("mediasmith:batch", event => {
  railBatch = event.detail;
  if (tab === "batch") renderRail();
  const identities = railBatch.flatMap(item => item.jobs || []).filter(identity => !pageJobs.has(identity));
  if (!identities.length) return;
  for (const identity of identities) pageJobs.set(identity, null);
  renderTasks();
  scheduleRefresh(0);
});

function scheduleRefresh(delay) {
  const version = ++refreshVersion;
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => refresh(version), delay);
}

async function refresh(version) {
  const identities = [...pageJobs].filter(([, job]) => !job || isActive(job)).map(([id]) => id);
  if (!identities.length) return;
  try {
    const requests = [];
    for (let offset = 0; offset < identities.length; offset += 40) {
      requests.push(request(`/api/jobs/?ids=${identities.slice(offset, offset + 40).join(",")}`));
    }
    const jobs = (await Promise.all(requests)).flatMap(data => data.jobs);
    if (version !== refreshVersion) return;
    $("poll-error").textContent = "";
    const tracked = new Set(identities);
    for (const job of jobs) {
      if (tracked.delete(job.id)) pageJobs.set(job.id, job);
    }
    for (const id of tracked) {
      const previous = pageJobs.get(id);
      pageJobs.set(id, {...previous, id, progress: null, info: {}, result: {},
        title: previous?.title || "Traitement", state: "error", stage: "error",
        error: "Ce traitement n’est plus disponible. Importez de nouveau le média pour recommencer."});
    }
    for (const name of sourceTabs) {
      if (submitting[name]) continue;
      const latest = pageJobs.get(sources[name]?.id);
      if (latest) setSource(name, latest);
    }
    renderTasks();
    if ([...pageJobs.values()].some(job => !job || isActive(job))) scheduleRefresh(750);
  } catch {
    if (version !== refreshVersion) return;
    I18n.set($("poll-error"), "Le suivi est momentanément interrompu. Nouvelle tentative en cours.");
    scheduleRefresh(3500);
  }
}

for (const id of ["youtube-url", "direct-url", "media-file", "batch-files", "batch-folder", "batch-urls"]) $(id).value = "";
window.addEventListener("pagehide", event => {
  if (event.persisted) document.body.style.visibility = "hidden";
});
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});
activate(tab);
