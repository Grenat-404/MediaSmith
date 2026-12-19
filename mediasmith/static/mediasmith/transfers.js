"use strict";

// Keep File objects and offsets in this document only. Acknowledgements are
// independent of XHR progress (bytes on the wire are not necessarily on disk).
const Transfers = (() => {
  const page = document.body.dataset.page;
  const parallel = Number(document.body.dataset.parallel) || 2;
  const pending = new Set();
  const hex = bytes => Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, "0")).join("");
  const digest = async buffer => new Uint8Array(await crypto.subtle.digest("SHA-256", buffer));
  const interrupted = Symbol("interrupted");
  let running = 0;
  let admission = Promise.resolve();

  function pump() {
    // A paused upload still occupies a server reservation. Do not fill all
    // browser slots with new jobs waiting for a reservation it already holds.
    const paused = [...pending].filter(task => task.id && task.paused && !task.running).length;
    for (const task of pending) {
      if (running >= parallel) return;
      if (!task.id && running + paused >= parallel) continue;
      if (task.running || task.paused || task.cancelled) continue;
      task.running = true;
      running++;
      task.run().finally(() => {
        task.running = false;
        running--;
        pump();
      });
    }
  }

  class Transfer {
    constructor(file, relative, grouped, resolve, reject) {
      Object.assign(this, {file, relative, grouped, resolve, reject, sent: 0, offset: 0, chain: new Uint8Array(32),
        token: hex(crypto.getRandomValues(new Uint8Array(16))), phase: "queued", started: performance.now()});
      this.row = element("div", "", "transfer-row");
      this.row.append(element("strong", () => relative || file.name));
      this.status = element("span", "", "transfer-state");
      this.status.setAttribute("role", "status");
      this.meter = element("progress");
      this.meter.max = file.size || 1;
      I18n.attr(this.meter, "aria-label", () => t("Importation de {name}", {name: file.name}));
      this.detail = element("span", "", "transfer-detail");
      this.pause = element("button", "Suspendre", "secondary");
      this.cancel = element("button", "Annuler", "secondary");
      this.pause.type = this.cancel.type = "button";
      this.pause.onclick = () => {
        if (this.paused) {
          this.paused = false;
          this.update("queued");
          pump();
        } else {
          this.paused = true;
          this.stopRequest();
          this.update("paused");
        }
      };
      this.cancel.onclick = () => {
        this.cancelled = true;
        this.stopRequest();
        if (!this.running) this.close();
        else this.update("cancelling");
      };
      const buttons = element("div", "", "batch-buttons");
      buttons.append(this.pause, this.cancel);
      this.row.append(this.status, this.meter, this.detail, buttons);
      $(grouped ? "batch-transfers" : "upload-status").append(this.row);
      this.update("queued");
    }

    stopRequest() {
      this.sent = this.offset;
      this.speed = null;
      this.xhr?.abort();
      this.wake?.();
    }

    check() {
      if (this.cancelled || this.paused) throw interrupted;
    }

    update(phase) {
      if (this.phase !== phase || !this.status.textContent) {
        this.phase = phase;
        this.row.dataset.phase = phase;
        I18n.set(this.status, stages[phase]);
        I18n.set(this.pause, this.paused ? "Reprendre" : "Suspendre");
        this.pause.disabled = ["cancelling", "finalizing"].includes(phase);
        this.cancel.disabled = phase === "cancelling";
      }
      this.meter.value = this.sent;
      const elapsed = (performance.now() - this.started) / 1000;
      const remaining = this.speed && (this.file.size - this.sent) / this.speed;
      I18n.set(this.detail, () => [
        t("{progress} %", {progress: I18n.number(this.sent * 100 / (this.file.size || 1))}),
        sizeText(this.sent) + " / " + sizeText(this.file.size),
        phase === "uploading" && this.speed && sizeText(this.speed) + "/s",
        t("Écoulé {time}", {time: durationText(elapsed)}),
        phase === "uploading" && remaining > 1 && t("Reste ≈ {time}", {time: durationText(remaining)}),
      ].filter(Boolean).join(" · "));
      if (pending.has(this)) renderRail();
    }

    progress(loaded) {
      this.sent = this.offset + loaded;
      const now = performance.now();
      const elapsed = (now - this.tick) / 1000;
      if (elapsed < 0.15 && this.sent !== this.file.size) return;
      if (elapsed >= 0.15 && this.sent > this.previous) {
        const rate = (this.sent - this.previous) / elapsed;
        this.speed = this.speed ? this.speed * 0.72 + rate * 0.28 : rate;
        this.tick = now;
        this.previous = this.sent;
      }
      this.update("uploading");
    }

    once(path, body, checksum) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        // Let creation return its id even on cancellation so it can be removed.
        this.xhr = checksum ? xhr : null;
        xhr.open("POST", path);
        xhr.responseType = "json";
        xhr.timeout = checksum ? 180000 : 30000;
        xhr.setRequestHeader("X-CSRFToken", document.querySelector('meta[name="csrf-token"]').content);
        xhr.setRequestHeader("X-Transfer-Page", page);
        xhr.setRequestHeader("Content-Type", checksum ? "application/octet-stream" : "application/json");
        if (checksum) {
          xhr.setRequestHeader("X-Offset", String(this.offset));
          xhr.setRequestHeader("X-Checksum", checksum);
          xhr.upload.onprogress = event => this.progress(event.loaded);
        }
        xhr.onabort = () => reject(interrupted);
        xhr.onerror = xhr.ontimeout = () => reject({status: 0});
        xhr.onload = () => {
          const data = xhr.response || {};
          if (xhr.status >= 200 && xhr.status < 300 && xhr.response) resolve(data);
          else reject({status: xhr.status, retry: Number(xhr.getResponseHeader("Retry-After")),
            message: data.error_source || data.error});
        };
        xhr.send(checksum ? body : JSON.stringify(body));
      });
    }

    async post(path, body, checksum) {
      let failures = 0;
      const phase = this.phase;
      for (;;) {
        this.check();
        try {
          return await this.once(path, body, checksum);
        } catch (error) {
          if (error === interrupted) throw error;
          this.check();
          const busy = error.status === 429;
          if (!busy && error.status && error.status < 500 && ![408, 422].includes(error.status)) {
            throw new RequestError(error.message || "Le serveur ne répond pas à cette demande.");
          }
          this.sent = this.offset;
          this.speed = null;
          if (!busy && ++failures > 3) {
            this.paused = true;
            this.update("interrupted");
            throw interrupted;
          }
          this.update(busy ? "capacity" : "retrying");
          const delay = busy ? Math.min(120, error.retry || 2) : 2 ** (failures - 1);
          await new Promise(resolve => {
            const timer = setTimeout(resolve, delay * 1000);
            this.wake = () => { clearTimeout(timer); resolve(); };
          });
          this.wake = null;
          this.check();
          this.update(phase);
        } finally {
          this.xhr = null;
        }
      }
    }

    async run() {
      try {
        this.update("uploading");
        document.dispatchEvent(new Event("mediasmith:transfers"));
        const query = this.grouped ? "?page=" + page : "";
        if (!this.id) {
          const opening = admission.then(() => this.post("/api/transfers/" + query, {
            token: this.token, name: this.file.name, size: this.file.size, relative_path: this.relative,
          }));
          admission = opening.catch(() => {});
          const ack = await opening;
          this.id = ack.id;
          this.block = ack.block;
          if (ack.offset !== 0 || !this.block) throw new RequestError("Position ou taille du morceau invalide.");
        }
        this.tick = performance.now();
        this.previous = this.offset;
        while (this.offset < this.file.size) {
          this.check();
          const bytes = await this.file.slice(this.offset, this.offset + this.block).arrayBuffer();
          const hash = await digest(bytes);
          const chain = await digest(new Uint8Array([...this.chain, ...hash]));
          const ack = await this.post("/api/transfers/" + this.id + "/", bytes, hex(hash));
          if (ack.offset !== this.offset + bytes.byteLength || ack.chain !== hex(chain)) {
            throw new RequestError("Le fichier reçu est incomplet ou altéré. Importez-le à nouveau.");
          }
          this.chain = chain;
          this.offset = this.sent = ack.offset;
          this.update("uploading");
        }
        this.check();
        this.update("finalizing");
        const path = this.grouped ? "/api/batch/upload/" : "/api/source/upload/";
        const result = await this.post(path + query, {transfer: this.id, chain: hex(this.chain)});
        if (this.cancelled) return this.close();
        // The chain is already computed for integrity. Reuse it for local
        // duplicate confirmations without reading a second copy into memory.
        if (this.grouped) result.fingerprint = hex(this.chain);
        this.close(result);
      } catch (error) {
        if (this.cancelled) this.close();
        else if (error !== interrupted) this.close(null, error);
      }
    }

    async close(result, error) {
      pending.delete(this);
      if (!this.running) pump();
      if (!result && this.id) {
        try {
          await this.once("/api/transfers/" + this.id + "/cancel/", {});
        } catch {
          // A disconnected client cannot release the lease. Expiration will.
          if (!error) error = new RequestError("Envoi arrêté localement. Le transfert expirera sur le serveur.");
        }
      }
      this.row.remove();
      document.dispatchEvent(new Event("mediasmith:transfers"));
      renderRail();
      if (error) this.reject(error);
      else this.resolve(result);
    }
  }

  window.addEventListener("pagehide", () => {
    for (const task of pending) {
      if (!task.id) continue;
      fetch("/api/transfers/" + task.id + "/cancel/?abandon=1", {
        method: "POST", keepalive: true,
        headers: {"X-CSRFToken": document.querySelector('meta[name="csrf-token"]').content, "X-Transfer-Page": page},
      }).catch(() => {}); // The worker expires abandoned transfers if offline.
    }
  });

  setInterval(() => {
    for (const task of pending) if (task.running && !task.paused) task.update(task.phase);
  }, 1000);

  function send(file, relative = "", grouped = false) {
    return new Promise((resolve, reject) => {
      if (!crypto.subtle) throw new RequestError("Utilisez HTTPS ou localhost pour vérifier les fichiers.");
      pending.add(new Transfer(file, relative, grouped, resolve, reject));
      pump();
    });
  }

  return {send, pending};
})();
