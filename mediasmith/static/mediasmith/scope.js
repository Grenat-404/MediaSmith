"use strict";

// Only sample the small server-generated monitor assets. Never decode a full
// uploaded track in the page or draw instrumentation on the actual picture.
const MonitorScope = (() => {
  const panel = document.getElementById("scope");
  const waveform = document.getElementById("waveform");
  const plot = panel.querySelector("canvas");
  const title = panel.querySelector("span");
  const legend = panel.querySelector("output");
  const photo = document.getElementById("media-preview");
  let current, controller;

  function bars(canvas, values, mirrored = false) {
    const ctx = canvas.getContext("2d");
    const {width, height} = canvas;
    const step = width / values.length;
    const peak = Math.max(0.001, ...values);
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = getComputedStyle(panel).getPropertyValue("--wire").trim();
    values.forEach((value, i) => {
      const h = Math.round(height * value / peak);
      ctx.fillRect(i * step, mirrored ? (height - h) / 2 : height - h, Math.max(1, step - 1), h);
    });
  }

  function histogram() {
    const sample = document.createElement("canvas");
    sample.width = Math.min(256, photo.naturalWidth);
    sample.height = Math.min(256, photo.naturalHeight);
    const ctx = sample.getContext("2d");
    ctx.drawImage(photo, 0, 0, sample.width, sample.height);
    const pixels = ctx.getImageData(0, 0, sample.width, sample.height).data;
    const bins = Array(64).fill(0);
    for (let i = 0; i < pixels.length; i += 4) {
      const luminance = 0.2126 * pixels[i] + 0.7152 * pixels[i+1] + 0.0722 * pixels[i+2];
      bins[Math.floor(luminance / 4)] += pixels[i+3] / 255;
    }
    bars(plot, bins.map(Math.sqrt));
    I18n.set(title, "Luminance de l’aperçu");
    I18n.set(legend, "0 — 255");
    panel.hidden = false;
  }

  async function audio(url, signal) {
    const response = await fetch(url, {signal});
    if (!response.ok) return;
    const context = new OfflineAudioContext(1, 1, 22050);
    const sample = await context.decodeAudioData(await response.arrayBuffer());
    if (signal.aborted) return;
    const values = sample.getChannelData(0);
    const peaks = Array(320).fill(0);
    for (let i = 0; i < values.length; i++) {
      const bin = Math.floor(i * peaks.length / values.length);
      peaks[bin] = Math.max(peaks[bin], Math.abs(values[i]));
    }
    // Magnitude of 48 logarithmically spaced frequencies in a window
    // centred on the loudest part of the preview.
    const length = Math.min(2048, values.length);
    const offset = Math.min(values.length - length, Math.max(0,
      Math.floor(peaks.indexOf(Math.max(...peaks)) * values.length / peaks.length - length / 2)));
    const bands = Array.from({length: 48}, (_, i) => {
      const frequency = 40 * 250 ** (i / 47);
      const step = 2 * Math.PI * frequency / sample.sampleRate;
      let real = 0, imaginary = 0;
      for (let j = 0; j < length; j++) {
        const value = values[offset + j] * (1 - Math.cos(2 * Math.PI * j / length));
        real += value * Math.cos(j * step);
        imaginary += value * Math.sin(j * step);
      }
      return Math.log1p(Math.hypot(real, imaginary));
    });
    bars(waveform, peaks, true);
    bars(plot, bands);
    waveform.hidden = panel.hidden = false;
    I18n.set(title, "Spectre de l’extrait");
    I18n.set(legend, () => "00:00:00 — " + timeText(sample.duration));
  }

  return function show(info) {
    const url = info.preview_url || info.thumbnail;
    document.getElementById("monitor").dataset.kind = info.type || "empty";
    if (current === url) return;
    current = url;
    controller?.abort();
    photo.onload = null;
    waveform.hidden = panel.hidden = true;
    if (!url) return;
    if (info.type === "audio") {
      controller = new AbortController();
      audio(url, controller.signal).catch(() => {}); // The native player remains available.
    } else if (info.type === "image") {
      if (photo.complete && photo.naturalWidth) histogram();
      else photo.onload = histogram;
    }
  };
})();
