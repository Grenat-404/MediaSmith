"use strict";

const tagNames = {
  title: "Titre", artist: "Artiste / auteur", album: "Album", track: "Numéro de piste",
  genre: "Genre", date: "Date", comment: "Commentaire",
};
const captionModes = {sidecar: "fichier séparé", soft: "piste activable", burn: "incrustés"};

function parseTime(value) {
  const clean = value.trim().replace(",", ".");
  if (!/^\d{1,5}(?::\d{1,2}){0,2}(?:\.\d{1,3})?$/.test(clean)) return NaN;
  const parts = clean.split(":").map(Number);
  if (parts.slice(1).some(part => part >= 60)) return NaN;
  return parts.reduce((total, part) => total * 60 + part, 0);
}

function timeText(seconds) {
  const count = Math.round(seconds * 1000);
  const whole = Math.floor(count / 1000);
  const fraction = count % 1000;
  return durationText(whole) + (fraction ? `${I18n.number(1.1)[1]}${String(fraction).padStart(3, "0")}` : "");
}

class ExportEditor {
  constructor(name, change, playerChanged) {
    this.controls = $(`${name}-export-options`);
    this.fields = new Map(Array.from(this.controls.querySelectorAll("[data-field]"), node => [node.dataset.field, node]));
    this.summary = $(`${name}-summary`);
    this.change = change;
    this.playerChanged = playerChanged;
    this.playerHome = this.field("player-box").parentNode;
    this.captionFiles = [];
    this.tagRows = new Map();
    this.job = null;
    this.playerNonce = 0;
    this.audioTracks = new AudioTrackEditor(this.field("audio-tracks"), change, track => listenToTrack(name, track));
    for (const [field, label] of Object.entries(tagNames)) this.createTag(field, label);
    this.controls.addEventListener("change", (event) => {
      if (event.target.closest(".audio-tracks")) return;
      const field = event.target.dataset.field;
      if (!["cover-file", "subtitle-file"].includes(field)
          && !event.target.matches("input[type=text], input[type=number], input[type=range]")) this.update();
    });
    for (const field of ["start", "end", "start-range", "end-range", "custom-size"]) {
      this.field(field).addEventListener("input", (event) => this.editTimeline(field, event.target.value));
    }
    this.field("trim-panel").addEventListener("toggle", () => {
      if (this.field("trim-panel").open) this.showPlayer();
      else this.player?.pause();
      this.playerChanged();
    });
    this.field("cover-panel").addEventListener("toggle", this.playerChanged);
    this.field("prepare-player").addEventListener("click", () => this.preparePlayer());
    this.field("mark-start").addEventListener("click", () => this.mark("start"));
    this.field("mark-end").addEventListener("click", () => this.mark("end"));
    this.field("play-selection").addEventListener("click", () => this.playSelection());
    this.field("cover-file").addEventListener("change", () => this.addCover());
    this.field("subtitle-file").addEventListener("change", () => this.addCaptions());
    this.field("show-captions").addEventListener("click", () => this.previewCaptions());
    for (const name of ["video", "audio"]) {
      const player = this.field(name);
      player.addEventListener("loadedmetadata", () => this.playerButtons());
      player.addEventListener("error", () => {
        this.setPlayStatus("Le navigateur ne peut pas lire cet aperçu. Préparez un lecteur compatible.");
        this.field("prepare-player").hidden = false;
        this.playerButtons();
      });
      player.addEventListener("timeupdate", () => this.stopAtEnd());
      player.addEventListener("ended", () => { this.playTo = null; });
    }
  }

  field(name) { return this.fields.get(name); }

  placePlayer(host) {
    const box = this.field("player-box");
    const destination = host || this.playerHome;
    if (box.parentNode !== destination) {
      destination.insertBefore(box, host ? null : this.field("prepare-player"));
    }
  }

  createTag(field, label) {
    const box = element("div");
    const original = element("p", "", "hint");
    const wrapper = element("label", label);
    const mode = element("select");
    mode.append(I18n.option("Conserver la valeur d’origine", "keep"), I18n.option("Modifier", "set"), I18n.option("Supprimer", "remove"));
    wrapper.append(mode);
    const value = element("input");
    value.type = "text";
    value.maxLength = 500;
    I18n.attr(value, "aria-label", () => t("Nouvelle valeur · {label}", {label: t(label)}));
    value.addEventListener("input", () => this.change());
    const id = `${this.controls.id}-${field}-original`;
    original.id = id;
    mode.setAttribute("aria-describedby", id);
    box.append(wrapper, value, original);
    this.field("tags").append(box);
    this.tagRows.set(field, {mode, original, value});
  }

  bind(job, output) {
    this.job = job?.state === "ready" ? job : null;
    this.output = output;
    this.audioTracks.config = {};
    this.audioTracks.key = null;
    this.coverAsset = null;
    this.coverBusy = false;
    this.captionFiles = [];
    this.playerNonce++;
    this.clearTrack();
    for (const player of [this.field("video"), this.field("audio")]) {
      player.pause();
      player.removeAttribute("src");
      player.hidden = true;
    }
    this.player = null;
    this.generatedPlayer = "";
    this.playTo = null;
    this.field("player-box").hidden = true;
    for (const panel of this.controls.querySelectorAll("details")) panel.open = false;
    this.field("target-enabled").checked = false;
    const sizes = [...this.field("size").options];
    for (const option of sizes) option.disabled = Number(option.value) > Number(document.body.dataset.maxMb);
    this.field("size").value = sizes.find(option => !option.disabled).value;
    for (const name of ["custom-size", "cover-file", "subtitle-file", "subtitle-mode"]) this.field(name).value = "";
    for (const name of ["privacy", "cover-action"]) this.field(name).value = "keep";
    this.field("trim-enabled").checked = false;
    this.setPlayStatus("");
    const info = this.job?.info || {};
    I18n.set(this.field("cover-status"), info.cover ? "Pochette d’origine détectée." : "Aucune pochette d’origine détectée.");
    for (const [name, {mode, value, original}] of this.tagRows) {
      mode.value = "keep";
      value.value = info.tags?.[name] || "";
      I18n.set(original, info.tags?.[name] ? () => t("Origine · {value}", {value: info.tags[name]}) : "Origine · vide");
    }
    this.controls.hidden = !this.job;
    this.summary.hidden = !this.job;
    this.field("trim-panel").hidden = info.type === "image";
    this.field("trim-fields").hidden = !info.duration;
    this.field("trim-enabled").disabled = !info.duration;
    this.field("trim-unavailable").hidden = Boolean(info.duration);
    this.duration = info.duration ? Math.ceil(info.duration * 1000) / 1000 : 0;
    if (!info.duration) this.setPlayStatus("La durée du média est inconnue.");
    this.field("start").value = timeText(0);
    this.field("end").value = timeText(this.duration);
    for (const side of ["start", "end"]) this.field(`${side}-range`).max = this.duration;
    const tracks = this.field("subtitle-tracks");
    tracks.replaceChildren(element("legend", "Pistes détectées", "sr-only"));
    for (const track of info.subtitles || []) {
      const input = element("input");
      input.type = "checkbox";
      input.value = track.id;
      input.disabled = track.supported === false;
      const label = element("label", "", "check");
      const origin = {creator: "créateur", automatic: "automatique", source: "dans le fichier"}[track.origin];
      label.append(input, I18n.node(() => [
        track.default_label ? t("Piste {number}", {number: track.index}) : (track.display_name || track.label),
        track.language, t(origin), input.disabled && t("format non pris en charge"),
      ].filter(Boolean).join(" · ")));
      tracks.append(label);
    }
    tracks.hidden = !(info.subtitles || []).length;
    this.field("subtitle-status").hidden = !tracks.hidden;
    this.field("subtitle-imports").replaceChildren();
    this.update(false);
    this.playerChanged();
  }

  setFormat(format, video) {
    this.output = format;
    this.field("subtitle-panel").hidden = !video;
    this.update(false);
  }

  update(notify = true) {
    const info = this.job?.info || {};
    const capacity = info.tag_formats?.[this.output];
    this.field("target-fields").hidden = !this.field("target-enabled").checked;
    this.field("custom-size-label").hidden = this.field("size").value !== "custom";
    this.field("subtitle-format-label").hidden = this.field("subtitle-mode").value !== "sidecar";
    const burn = this.field("subtitle-mode").value === "burn";
    this.field("show-captions").hidden = !burn;
    I18n.set(this.field("subtitle-help"), burn ? "L’incrustation est définitive et nécessite un réencodage de l’image." : "");
    const unsupported = [];
    for (const [name, {mode, value, original}] of this.tagRows) {
      mode.disabled = Boolean(capacity && !capacity.fields.includes(name));
      value.hidden = mode.value !== "set" || mode.disabled;
      value.disabled = value.hidden;
      if (mode.disabled && (mode.value !== "keep" || info.tags?.[name])) unsupported.push(tagNames[name]);
      original.hidden = mode.disabled && !info.tags?.[name];
    }
    I18n.set(this.field("tag-limit"), unsupported.length
      ? () => t("Champs incompatibles avec la sortie · {fields}", {fields: unsupported.map(key => t(key)).join(", ")})
      : "");
    this.field("cover-action").disabled = Boolean(capacity && !capacity.cover);
    this.field("cover-picker").hidden = this.field("cover-action").disabled || this.field("cover-action").value !== "set";
    const privacy = this.field("privacy").value;
    const personal = info.personal || [];
    this.field("personal").replaceChildren(...personal.map(item => {
      const removed = privacy === "personal" || (privacy === "location" && item.id === "location");
      return element("li", () => {
        const markers = ["Coordonnées GPS EXIF", "Identification EXIF", "Bloc XMP"];
        const value = item.value.split(", ").map(key => markers.includes(key) ? t(key) : key).join(", ");
        return `${t(item.label)} · ${value}${removed ? ` ${t("· à retirer")}` : ""}`;
      });
    }));
    I18n.set(this.field("privacy-empty"), personal.length ? "" : "Aucune métadonnée personnelle reconnue.");
    I18n.set(this.field("trim-length"), this.refreshTimeline());
    if (notify) this.change();
  }

  bounds() {
    return [parseTime(this.field("start").value), parseTime(this.field("end").value)];
  }

  refreshTimeline() {
    const [start, end] = this.bounds();
    const startValid = Number.isFinite(start) && start < this.duration;
    const endValid = Number.isFinite(end) && end <= this.duration;
    const ordered = !startValid || !endValid || start < end;
    for (const [field, valid] of [["start", startValid && ordered], ["end", endValid && ordered]]) {
      if (valid) this.field(field).removeAttribute("aria-invalid");
      else this.field(field).setAttribute("aria-invalid", "true");
    }
    if (!(this.duration > 0)) return "";
    if (!startValid || !endValid || !ordered) return "Choisissez une fin après le début, dans la durée du média.";
    const rail = this.field("start-range").parentElement;
    this.field("start-range").value = start;
    this.field("end-range").value = end;
    I18n.attr(this.field("start-range"), "aria-valuetext", () => timeText(start));
    I18n.attr(this.field("end-range"), "aria-valuetext", () => timeText(end));
    rail.style.setProperty("--clip-start", `${Math.min(start / this.duration, 1) * 100}%`);
    rail.style.setProperty("--clip-end", `${Math.max(0, 1 - end / this.duration) * 100}%`);
    return () => t("Durée de l’extrait · {time}", {time: timeText(end - start)});
  }

  editTimeline(field, value) {
    if (field.endsWith("-range")) {
      this.field(field.split("-")[0]).value = timeText(Number(value));
      this.field("trim-enabled").checked = true;
    }
    if (field === "start" || field === "end") this.field("trim-enabled").checked = true;
    this.update();
  }

  mark(side) {
    if (!this.player) return;
    this.field(side).value = timeText(this.player.currentTime);
    this.field("trim-enabled").checked = true;
    this.update();
  }

  playSelection() {
    const [start, end] = this.bounds();
    if (!this.player || !(start < end && end <= this.duration)) return;
    this.playTo = end;
    this.player.currentTime = start;
    this.player.play().then(() => this.followSelection()).catch(() => {
      this.playTo = null;
      this.setPlayStatus("Le lecteur n’a pas pu démarrer.");
    });
  }

  followSelection() {
    if (this.playTo === null || !this.player || this.player.paused) return;
    this.stopAtEnd();
    if (this.playTo !== null) requestAnimationFrame(() => this.followSelection());
  }

  stopAtEnd() {
    if (this.playTo !== null && this.player?.currentTime >= this.playTo) {
      const end = this.playTo;
      this.playTo = null;
      this.player.pause();
      this.player.currentTime = Math.min(end, this.player.duration);
    }
  }

  setPlayStatus(text) { I18n.set(this.field("play-status"), text); }

  playerButtons() {
    for (const name of ["mark-start", "mark-end", "play-selection"]) this.field(name).disabled = !(this.player?.readyState >= 1);
  }

  showPlayer(url = this.generatedPlayer || this.job?.info.playback_url) {
    if (!this.job || !this.duration) return;
    this.playerButtons();
    if (!url) {
      this.field("prepare-player").hidden = false;
      return;
    }
    const info = this.job.info;
    this.player = this.field(info.type === "video" || (info.type === "youtube" && info.video) ? "video" : "audio");
    this.player.hidden = false;
    this.field("player-box").hidden = false;
    this.field("prepare-player").hidden = true;
    if (this.player.getAttribute("src") !== url) this.player.src = url;
    this.playerChanged();
  }

  async preparePlayer() {
    if (!this.job) return;
    const version = ++this.playerNonce;
    const button = this.field("prepare-player");
    button.disabled = true;
    try {
      let job = await request(`/api/jobs/${this.job.id}/playback/prepare/`, {});
      while (version === this.playerNonce && isActive(job)) {
        const stage = stages[job.stage];
        this.setPlayStatus(() => t("Préparation du lecteur · {stage}", {stage: t(stage)}));
        await new Promise(resolve => setTimeout(resolve, 750));
        if (version !== this.playerNonce) return;
        job = await request(`/api/jobs/${job.id}/`);
      }
      if (version !== this.playerNonce) return;
      if (job.state !== "done") throw new Error(job.error || "Aperçu indisponible.");
      this.setPlayStatus("");
      this.generatedPlayer = job.result.url;
      this.showPlayer();
    } catch (error) {
      if (version === this.playerNonce) this.setPlayStatus(error.message);
    } finally {
      button.disabled = false;
    }
  }

  async addCover() {
    const job = this.job;
    const file = this.field("cover-file").files[0];
    if (!job || !file) return;
    this.coverBusy = true;
    this.coverAsset = null;
    I18n.set(this.field("cover-status"), "Préparation de la pochette…");
    this.change();
    const data = new FormData();
    data.set("file", file);
    try {
      if (file.size > 5 * 1048576) throw new Error("Choisissez une pochette de 5 Mio maximum.");
      const task = await request(`/api/jobs/${job.id}/cover/`, data);
      trackJob(task);
      const completed = await waitForTask(task.id);
      if (this.job !== job) return;
      this.coverAsset = completed.result.asset;
      I18n.set(this.field("cover-status"), () => t("{name} · prête", {name: file.name}));
    } catch (error) {
      if (this.job === job) I18n.set(this.field("cover-status"), error.message);
    } finally {
      if (this.job === job) {
        this.coverBusy = false;
        this.change();
      }
    }
  }

  async addCaptions() {
    const job = this.job;
    const input = this.field("subtitle-file");
    const files = Array.from(input.files);
    input.value = "";
    const status = this.field("subtitle-help");
    if (files.some(file => file.size > 256 * 1024) || this.captionFiles.length + files.length > 4) {
      I18n.set(status, "Ajoutez jusqu’à quatre fichiers de sous-titres de 256 Kio chacun.");
      return;
    }
    const selected = await Promise.all(files.map(async file => ({name: file.name, language: "fra", text: await file.text()})));
    if (this.job !== job) return;
    for (const file of selected) {
      this.captionFiles.push(file);
      const row = element("div", "", "caption-item");
      const label = element("label", "Langue");
      const lang = element("input");
      lang.type = "text";
      lang.maxLength = 12;
      lang.value = file.language;
      I18n.attr(lang, "aria-label", () => t("Langue de {name}", {name: file.name}));
      lang.addEventListener("input", () => { file.language = lang.value; this.change(); });
      label.append(lang);
      const remove = element("button", "Retirer", "secondary");
      remove.type = "button";
      I18n.attr(remove, "aria-label", () => t("Retirer {name}", {name: file.name}));
      remove.addEventListener("click", () => {
        this.captionFiles = this.captionFiles.filter(item => file !== item);
        row.remove();
        input.focus();
        this.change();
      });
      row.append(element("strong", () => file.name), label, remove);
      this.field("subtitle-imports").append(row);
    }
    if (selected.length && !this.field("subtitle-mode").value) this.field("subtitle-mode").value = "sidecar";
    this.update();
  }

  selectedTracks() {
    return Array.from(this.field("subtitle-tracks").querySelectorAll("input:checked"), input => input.value);
  }

  clearTrack() {
    this.captionVersion = (this.captionVersion || 0) + 1;
    this.field("video").querySelector("track")?.remove();
    if (this.trackBlob) URL.revokeObjectURL(this.trackBlob);
    this.trackBlob = null;
  }

  async previewCaptions() {
    this.field("trim-panel").open = true;
    this.showPlayer();
    this.field("trim-panel").scrollIntoView({block: "nearest"});
    this.clearTrack();
    if (!this.player) {
      this.field("prepare-player").focus();
      this.setPlayStatus("Préparez le lecteur, puis relancez l’aperçu des sous-titres.");
      return;
    }
    const selected = this.selectedTracks()[0];
    const file = this.captionFiles[0];
    if (!selected && !file) {
      this.setPlayStatus("Choisissez une piste ou importez des sous-titres.");
      return;
    }
    const track = element("track");
    track.kind = "subtitles";
    I18n.attr(track, "label", "Aperçu des sous-titres");
    track.srclang = (selected
      ? this.job.info.subtitles.find(item => item.id === selected)?.language
      : file.language) || "und";
    track.default = true;
    if (selected) {
      const endpoint = `/api/jobs/${this.job.id}/caption/`;
      const version = this.captionVersion;
      this.setPlayStatus("Préparation des sous-titres…");
      try {
        const task = await request(endpoint, {track: selected});
        if (task.state !== "done") {
          trackJob(task);
          await waitForTask(task.id);
        }
        if (version !== this.captionVersion) return;
        track.src = `${endpoint}?track=${encodeURIComponent(selected)}`;
      } catch (error) {
        if (version === this.captionVersion) this.setPlayStatus(error.message);
        return;
      }
    } else {
      const text = file.text.replace(/^\uFEFF/, "");
      this.trackBlob = URL.createObjectURL(new Blob([text.startsWith("WEBVTT") ? text : `WEBVTT\n\n${text.replace(/,(\d{3})/g, ".$1")}`], {type: "text/vtt"}));
      track.src = this.trackBlob;
    }
    track.addEventListener("error", () => this.setPlayStatus("Impossible de charger cette piste pour l’aperçu."));
    this.player.append(track);
    track.track.mode = "showing";
    this.setPlayStatus("Lancez le lecteur pour voir le texte de la piste.");
  }

  options() {
    const preset = this.field("size").value;
    const target = preset === "custom" ? Number(this.field("custom-size").value) : Number(preset);
    const caption = this.field("subtitle-mode").value;
    const cover = this.field("cover-action");
    return {
      ...this.audioTracks.settings(),
      trim: this.field("trim-enabled").checked ? {start: this.field("start").value, end: this.field("end").value} : null,
      target_mb: this.field("target-enabled").checked ? target : null,
      subtitles: !this.field("subtitle-panel").hidden && caption ? {mode: caption, format: this.field("subtitle-format").value,
        tracks: this.selectedTracks(), files: this.captionFiles} : null,
      tags: Object.fromEntries([...this.tagRows].filter(([, row]) => !row.mode.disabled && row.mode.value !== "keep")
        .map(([field, row]) => [field, {action: row.mode.value, value: row.value.value}])),
      cover: !cover.disabled && cover.value === "set" ? {action: "set", asset: this.coverAsset}
        : {action: cover.disabled ? "keep" : cover.value},
      privacy: this.field("privacy").value,
    };
  }
}

function technicalLine(data) {
  const resolution = data.height ? data.width ? `${data.width} × ${data.height}` : `${data.height}p` : "";
  const audio = [data.sample_rate && `${data.sample_rate} Hz`, data.channels && `${data.channels} ${t(data.channels === 1 ? "canal" : "canaux")}`,
    data.audio_rate && rateText(data.audio_rate)].filter(Boolean).join(" · ");
  return [resolution, data.fps && `${I18n.number(data.fps)} ${t("i/s")}`, data.video_codec, data.audio_codec, audio].filter(Boolean).join(" · ");
}
