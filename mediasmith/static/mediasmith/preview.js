"use strict";

const multiAudioFormats = new Set(["mkv", "mp4", "mov", "webm", "mka"]);
const audioLanguages = new Intl.DisplayNames(["fr"], {type: "language", fallback: "none"});

function audioLanguage(code) {
  const aliases = {fre: "fr", fra: "fr", ger: "de", deu: "de", eng: "en", spa: "es", ita: "it",
    por: "pt", jpn: "ja", zho: "zh", chi: "zh", rus: "ru", ara: "ar"};
  try {
    return audioLanguages.of(aliases[code] || code)?.replace(/^./u, first => first.toLocaleLowerCase("fr"))
      || (code ? code : "langue inconnue");
  } catch {
    return code || "langue inconnue";
  }
}

function audioLabel(track, detailed = true) {
  const channels = track.channels === 1 ? "mono" : track.channels === 2 ? "stéréo" : track.channels && `${track.channels} canaux`;
  return [detailed && `Piste ${track.number}`, audioLanguage(track.language), track.title,
    detailed && track.codec?.toUpperCase(), channels].filter(Boolean).join(" · ");
}

function audioSummary(data) {
  const tracks = data?.audio_tracks || [];
  const chosen = tracks.find(track => track.id === data.audio_default) || tracks[0];
  if (!chosen) return "";
  return tracks.length > 1 ? `${tracks.length} pistes audio · ${audioLanguage(chosen.language)} par défaut` :
    `Audio : ${audioLabel(chosen, false)}`;
}

class AudioTrackEditor {
  constructor(host, change, listen) {
    this.host = host;
    this.change = change;
    this.listen = listen;
    this.config = {};
  }

  configure(tracks = [], multiple = false, enabled = true, saved = {}) {
    const key = JSON.stringify([tracks, multiple, enabled, saved]);
    if (key === this.key) return;
    this.key = key;
    this.tracks = tracks;
    const initial = tracks.find(track => track.default) || tracks[0];
    this.host.hidden = !enabled || tracks.length < 2;
    if (!initial) {
      this.config = {};
      this.host.replaceChildren();
      return;
    }
    const possible = (saved.audio_tracks || this.config.audio_tracks || []).filter(id => tracks.some(track => track.id === id));
    const chosen = [saved.audio_default, this.config.audio_default, initial.id].find(id => possible.includes(id)) || possible[0] || initial.id;
    this.config = {audio_tracks: multiple && possible.length ? possible : [chosen], audio_default: chosen};
    this.host.replaceChildren();
    if (this.host.hidden) return;
    this.host.append(element("legend", "Pistes audio"));
    const fields = element("div", "", "audio-track-list");
    const defaultLabel = element("label", "Piste audio par défaut", "audio-default");
    const defaultSelect = element("select");
    defaultLabel.append(defaultSelect);
    const controls = [];
    for (const track of tracks) {
      const line = element("div", "", "audio-track");
      const label = element("label", "", "check");
      const control = element("input");
      control.type = multiple ? "checkbox" : "radio";
      if (!multiple) control.name = `audio-${this.host.id}`;
      control.value = track.id;
      control.checked = this.config.audio_tracks.includes(track.id);
      label.append(control, document.createTextNode(audioLabel(track)));
      const listen = element("button", "Écouter", "secondary");
      listen.type = "button";
      listen.setAttribute("aria-label", `Écouter ${audioLabel(track)}`);
      listen.addEventListener("click", () => this.listen(track));
      line.append(label, listen);
      fields.append(line);
      controls.push(control);
      control.addEventListener("change", () => {
        const selected = controls.filter(input => input.checked).map(input => input.value);
        if (!selected.length) {
          control.checked = true;
          return;
        }
        this.config = {audio_tracks: selected, audio_default: selected.includes(this.config.audio_default)
          ? this.config.audio_default : selected[0]};
        updateDefault();
        this.change();
      });
    }
    const updateDefault = () => {
      defaultLabel.hidden = !multiple || this.config.audio_tracks.length < 2;
      defaultSelect.replaceChildren(...tracks.filter(track => this.config.audio_tracks.includes(track.id))
        .map(track => new Option(audioLabel(track, false), track.id)));
      defaultSelect.value = this.config.audio_default;
    };
    defaultSelect.addEventListener("change", () => { this.config.audio_default = defaultSelect.value; this.change(); });
    this.host.append(fields, defaultLabel);
    updateDefault();
  }

  settings() {
    return this.host.hidden ? {} : {...this.config};
  }
}

class SamplePanel {
  constructor(panel) {
    this.panel = panel;
    this.home = panel.parentNode;
    this.records = new Map();
    this.positions = new Map();
    this.fields = Object.fromEntries([...panel.querySelectorAll("[data-sample]")].map(node => [node.dataset.sample, node]));
    const f = this.fields;
    f.generate.addEventListener("click", () => this.generate());
    f.start.addEventListener("input", () => {
      this.positions.set(this.context.id, f.start.value);
      this.refresh();
    });
    f.position.addEventListener("click", () => this.usePosition());
    f.sourceToggle.addEventListener("click", () => this.prepareSource());
    f.split.addEventListener("input", () => {
      f.comparison.style.setProperty("--split", `${f.split.value}%`);
      f.split.setAttribute("aria-valuetext", `${f.split.value} % d’image source`);
    });
    f.zoom.addEventListener("change", () => f.canvas.style.setProperty("--sample-zoom", f.zoom.value));
    for (const player of [f.video, f.audio]) {
      player.addEventListener("error", () => {
        if (!player.getAttribute("src")) return;
        player.hidden = true;
        f.playError.textContent = "Ce format ne peut pas être lu ici. Téléchargez l’aperçu pour l’ouvrir dans un lecteur.";
      });
    }
  }

  show(context, destination = this.home) {
    const previous = this.context?.id;
    this.context = context;
    if (this.panel.parentNode !== destination) destination.append(this.panel);
    this.panel.hidden = !context;
    if (previous !== context?.id) {
      for (const player of [this.fields.source, this.fields.sourceAudio, this.fields.video, this.fields.audio]) {
        player.pause();
        player.hidden = true;
        player.removeAttribute("src");
        player.load();
      }
      this.sourcePlayer = null;
      this.rendered = null;
      this.fields.timing.open = false;
      if (context) this.fields.start.value = this.positions.get(context.id) || "";
    }
    this.refresh();
  }

  settings() {
    return this.context?.settings() || {};
  }

  signature(settings) {
    const keys = ["mode", "format", "profile", "audio_format", "height", "width", "fps", "bitrate",
      "quality", "ratio", "background", "trim", "target_mb", "audio_tracks", "audio_default"];
    return JSON.stringify([this.fields.start.value, ...keys.map(key => settings[key]),
      settings.subtitles?.mode === "burn" ? settings.subtitles : null, settings.target_mb && settings.cover]);
  }

  refresh() {
    if (!this.context) return;
    const f = this.fields;
    const {id, info} = this.context;
    const record = this.records.get(id);
    const hasTime = info.type !== "image";
    f.timing.hidden = !hasTime;
    f.sourceToggle.hidden = !hasTime || !this.context.batch || !info.duration;
    f.position.hidden = !hasTime || !info.duration;
    f.generate.disabled = Boolean(this.pending) || (hasTime && !info.duration);
    let stale = false;
    try { stale = Boolean(record?.job && record.signature !== this.signature(this.settings())); }
    catch { stale = Boolean(record?.job); }
    const status = record?.busy ? "Aperçu en cours de préparation…" : record?.error || (stale ? "Aperçu à actualiser" :
      record?.job ? (record.track ? `Extrait audio · ${audioLabel(record.track)}` : "Aperçu prêt") :
      this.pending ? "Un aperçu est déjà en cours." : hasTime && !info.duration ? "La durée est inconnue." : "");
    if (f.status.textContent !== status) f.status.textContent = status;
    if (this.rendered === record?.job?.id) return;
    this.rendered = record?.job?.id;
    const result = record?.job?.result;
    f.comparison.hidden = !result?.comparison;
    f.details.hidden = f.download.hidden = !result;
    f.playError.textContent = "";
    for (const media of [f.audio, f.video]) {
      media.pause();
      media.hidden = true;
      media.removeAttribute("src");
      media.load();
    }
    if (!result) return;
    f.download.href = result.url;
    f.download.dataset.outputName = result.name;
    f.details.textContent = [result.format, result.width && `${result.width} × ${result.height}`,
      result.duration && `De ${timeText(result.start)} à ${timeText(result.start + result.duration)}`,
      result.reencoded && "Extrait réencodé pour l’aperçu",
      sizeText(result.size)].filter(Boolean).join(" · ");
    if (result.comparison) {
      f.before.src = result.before_url;
      f.after.src = result.after_url;
    } else {
      const media = result.video ? f.video : f.audio;
      media.src = result.play_url;
      media.hidden = false;
      if (record.track) media.play().catch(() => {});
    }
  }

  usePosition() {
    const context = this.context;
    const player = context.player?.() || this.sourcePlayer;
    if (player?.readyState >= 1) {
      this.fields.start.value = timeText(player.currentTime);
      this.positions.set(context.id, this.fields.start.value);
      this.refresh();
    } else if (context.batch) {
      this.prepareSource();
    } else {
      $("monitor-play").click();
      this.fields.status.textContent = "Placez la tête de lecture, puis utilisez sa position.";
    }
  }

  async prepareSource() {
    const context = this.context;
    const f = this.fields;
    if (!context?.info.duration || f.sourceToggle.disabled) return;
    f.sourceToggle.disabled = true;
    try {
      const audio = context.info.type === "audio" || (context.info.type === "youtube" && !context.info.video);
      const player = audio ? f.sourceAudio : f.source;
      let url = context.info.playback_url;
      if (!url || this.sourcePlayer === player && player.error) {
        let job = await request(`/api/jobs/${context.job.id}/playback/prepare/`, {});
        trackJob(job);
        job = await waitForTask(job.id);
        url = job.result.url;
      }
      if (this.context?.id !== context.id) return;
      player.hidden = false;
      if (player.getAttribute("src") !== url) player.src = url;
      this.sourcePlayer = player;
      f.status.textContent = "Placez la tête de lecture, puis utilisez sa position.";
    } catch (error) {
      f.status.textContent = error.message;
    } finally {
      f.sourceToggle.disabled = false;
    }
  }

  async generate(track) {
    const context = this.context;
    if (!context || this.pending) {
      this.fields.status.textContent = "Attendez la fin de l’aperçu en cours.";
      return;
    }
    const {id} = context;
    const record = {track, busy: true};
    this.records.set(id, record);
    this.pending = record;
    this.refresh();
    try {
      const settings = this.settings();
      record.signature = this.signature(settings);
      const start = this.fields.start.value.trim() || settings.trim?.start || "0";
      const job = await context.submit(settings, start, track?.id);
      trackJob(job);
      record.job = await waitForTask(job.id);
    } catch (error) {
      record.error = error.message;
    } finally {
      record.busy = false;
      this.pending = null;
      this.refresh();
    }
  }
}
