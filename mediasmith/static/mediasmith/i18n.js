"use strict";

// Bind text nodes, not components. Switching never rebuilds a form, a player or a job.
const I18n = (() => {
  const config = JSON.parse(document.getElementById("station-i18n").textContent);
  const buttons = document.querySelectorAll(".language-switch button");
  const textBindings = new WeakMap();
  const attributes = new WeakMap();
  const sourceKeys = new Set(Object.values(config.catalogs).flatMap(Object.keys));
  const errorPatterns = config.errors.map(key => {
    const pattern = key.split(/(\{\w+\})/).map(piece => piece.startsWith("{")
      ? `(?<${piece.slice(1, -1)}>.+?)` : piece.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("");
    return [key, new RegExp(`^${pattern}$`)];
  });
  const locale = () => document.documentElement.lang;
  const catalog = () => config.catalogs[locale()] || {};
  const formats = new Map();
  function number(value, digits = 1) {
    const key = `${locale()}:${digits}`;
    if (!formats.has(key)) formats.set(key, new Intl.NumberFormat(locale(), {maximumFractionDigits: digits}));
    return formats.get(key).format(value);
  }
  const plural = (count, one, other) =>
    t(new Intl.PluralRules(locale()).select(count) === "one" ? one : other, {count: number(count)});

  function t(key, values) {
    if (!key) return "";
    const text = Object.hasOwn(catalog(), key) ? catalog()[key] : key;
    return values ? text.replace(/\{(\w+)\}/g, (match, name) => values[name] ?? match) : text;
  }

  function message(source) {
    if (!source || locale() === config.default || sourceKeys.has(source)) return t(source);
    for (const [key, pattern] of errorPatterns) {
      const match = pattern.exec(source);
      if (match) {
        const values = match.groups;
        if (values.field) values.field = t(values.field);
        for (const name of ["duration", "limit"]) {
          if (values[name]) values[name] = values[name].replace(",", number(1.1)[1]);
        }
        return t(key, values);
      }
    }
    return source;
  }

  const render = value => typeof value === "function" ? value() : message(value);
  function node(value) {
    const text = document.createTextNode(render(value));
    textBindings.set(text, value);
    return text;
  }
  function set(target, value) {
    if (value === "") {
      target.replaceChildren();
      return;
    }
    const text = node(value);
    // Keep an unchanged live region quiet when polling a long-running job.
    if (target.childNodes.length === 1 && target.firstChild.nodeType === Node.TEXT_NODE &&
        target.firstChild.data === text.data) {
      textBindings.set(target.firstChild, value);
    } else {
      target.replaceChildren(text);
    }
  }
  function attr(target, name, value) {
    if (!attributes.has(target)) attributes.set(target, new Map());
    attributes.get(target).set(name, value);
    target.setAttribute(name, render(value));
  }
  function option(label, value) {
    const item = new Option("", value);
    set(item, label);
    return item;
  }

  function walk(root, visitText, visitElement) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(item) {
        return item.nodeType === Node.ELEMENT_NODE && item.matches('script, style, textarea, [translate="no"]')
          ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
      },
    });
    for (let item = walker.currentNode; item; item = walker.nextNode()) {
      if (item.nodeType === Node.TEXT_NODE) visitText(item);
      else visitElement(item);
    }
  }

  // Register only server-rendered UI and unfilled template clones. User content
  // is never scanned. Dynamic labels use set()/attr() with the original key.
  function bindTemplate(root) {
    const reverse = new Map(Object.entries(catalog()).map(([key, text]) => [text, key]));
    const identify = text => reverse.get(text) ?? (sourceKeys.has(text) ? text : null);
    walk(root, item => {
      const raw = item.data;
      const label = item.parentElement.tagName === "TITLE" ? raw.replace(/ · MediaSmith$/, "").trim() : raw.trim();
      const key = identify(label);
      if (key) textBindings.set(item, () => raw.replace(label, () => t(key)));
    }, item => {
      for (const name of ["aria-label", "aria-valuetext", "alt", "placeholder", "title"]) {
        const key = identify(item.getAttribute(name));
        if (key) attr(item, name, key);
      }
    });
  }

  function select(code) {
    if (code === locale() || !(code === config.default || Object.hasOwn(config.catalogs, code))) return;
    document.documentElement.lang = code;
    const secure = config.secure || location.protocol === "https:" ? "; Secure" : "";
    document.cookie = `${config.cookie}=${code}; Path=/; Max-Age=${config.age}; SameSite=Lax${secure}`;
    for (const button of buttons) button.setAttribute("aria-pressed", String(button.lang === code));
    walk(document.documentElement, item => {
      if (textBindings.has(item)) item.data = render(textBindings.get(item));
    }, item => {
      attributes.get(item)?.forEach((value, name) => item.setAttribute(name, render(value)));
    });
    document.dispatchEvent(new CustomEvent("mediasmith:language", {detail: code}));
  }
  bindTemplate(document.documentElement);
  for (const button of buttons) button.addEventListener("click", () => select(button.lang));
  return {locale, t, number, plural, message, node, set, attr, option, bindTemplate};
})();

const {t, plural} = I18n;
