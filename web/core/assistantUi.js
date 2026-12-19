// Direct structured UI bridge for the assistant (no screenshots, no canvas).
// main.js registers its live controller via setAssistantUiBridge(bridge); SSE events
// `assistant_ui {id, action, payload}` execute directly against Preact state / DOM and
// POST a tiny JSON result back to /api/assistant/ui/{id}.
import { api } from "./api.js";

let bridge = null;

export function setAssistantUiBridge(controller) {
  bridge = controller;
}

const SENSITIVE_TEXT = /разрешить эффекты|восстановить копию|api[\s_-]?key|ключ доступа|пароль приложения/i;
const MAX_CONTROLS = 120;

const nextFrame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));

function isVisible(el) {
  if (!el || !el.isConnected) return false;
  if (el.closest(".assistant, [hidden], [aria-hidden='true']")) return false;
  const style = getComputedStyle(el);
  if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
}

function isSensitive(el) {
  if (!el) return true;
  if (el.closest(".assistant")) return true;
  if (el.tagName === "INPUT" && String(el.type).toLowerCase() === "password") return true;
  const text = `${el.getAttribute("aria-label") || ""} ${el.getAttribute("title") || ""} ${el.textContent || ""}`.trim();
  if (SENSITIVE_TEXT.test(text)) return true;
  if (el.closest("[data-slot='backups-tab']") && /восстанов/i.test(text)) return true;
  return false;
}

function describeControl(el) {
  const tag = el.tagName.toLowerCase();
  const out = { tag };
  const slot = el.getAttribute("data-slot");
  if (slot) out.slot = slot;
  const tab = el.getAttribute("data-tab");
  if (tab) out.tab = tab;
  const role = el.getAttribute("role");
  if (role) out.role = role;
  const label = (el.getAttribute("aria-label") || "").trim();
  const text = (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 80);
  if (label) out.aria_label = label;
  if (text && text !== label) out.text = text;
  if (el.disabled) out.disabled = true;
  if (el.getAttribute("aria-selected") === "true") out.selected = true;
  if (el.getAttribute("aria-expanded") === "true") out.expanded = true;
  if (el.getAttribute("aria-pressed") === "true") out.pressed = true;
  if (tag === "input") {
    out.type = el.type || "text";
    if (el.type === "checkbox" || el.type === "radio") out.checked = Boolean(el.checked);
    else out.value = String(el.value || "").slice(0, 120);
  } else if (tag === "textarea" || tag === "select") {
    out.value = String(el.value || "").slice(0, 120);
  }
  return out;
}

function collectVisibleControls() {
  const dialogs = [...document.querySelectorAll(".overlay [role='dialog'], .menu[role='menu'], .select-list")].filter(isVisible);
  const scope = dialogs.length ? dialogs[dialogs.length - 1] : document.body;
  const nodes = scope.querySelectorAll("button, a[href], input, select, textarea, summary, [role='tab'], [role='menuitem'], [role='option'], [role='switch'], [role='checkbox'], [role='button']");
  const controls = [];
  for (const el of nodes) {
    if (controls.length >= MAX_CONTROLS) break;
    if (!isVisible(el) || isSensitive(el)) continue;
    controls.push(describeControl(el));
  }
  return controls;
}

function findTarget(payload) {
  const { slot, aria_label: ariaLabel, text, selector } = payload || {};
  const candidates = [];
  if (selector && typeof selector === "string") {
    try {
      candidates.push(...document.querySelectorAll(selector));
    } catch {
      throw new Error(`Некорректный CSS-селектор: ${selector}`);
    }
  } else if (slot && typeof slot === "string") {
    candidates.push(...document.querySelectorAll(`[data-slot="${CSS.escape(slot)}"]`));
  } else {
    candidates.push(...document.querySelectorAll("button, a[href], input, select, textarea, summary, [role='tab'], [role='menuitem'], [role='option'], [role='switch'], [role='checkbox'], [role='button']"));
  }
  const visible = candidates.filter((el) => isVisible(el) && !isSensitive(el));
  if (ariaLabel) {
    const needle = String(ariaLabel).trim().toLowerCase();
    const exact = visible.find((el) => (el.getAttribute("aria-label") || "").trim().toLowerCase() === needle);
    if (exact) return exact;
    const partial = visible.find((el) => (el.getAttribute("aria-label") || "").trim().toLowerCase().includes(needle));
    if (partial) return partial;
  }
  if (text) {
    const needle = String(text).trim().toLowerCase();
    const exact = visible.find((el) => (el.textContent || "").replace(/\s+/g, " ").trim().toLowerCase() === needle);
    if (exact) return exact;
    const partial = visible.find((el) => (el.textContent || "").replace(/\s+/g, " ").trim().toLowerCase().includes(needle));
    if (partial) return partial;
  }
  if ((slot || selector) && visible.length) return visible[0];
  return null;
}

function buildState() {
  const w = window.innerWidth;
  const h = window.innerHeight;
  const device = w <= 720 ? "phone" : w < 1100 ? "tablet" : "desktop";
  const base = bridge ? bridge.getState() : {};
  return {
    ok: true,
    viewport: { width: w, height: h, device, touch: matchMedia("(pointer: coarse)").matches },
    ...base,
    visible_controls: collectVisibleControls(),
  };
}

async function runAction(action, payload) {
  if (action === "state") return buildState();
  if (!bridge) throw new Error("Контроллер интерфейса не готов");

  if (action === "click") {
    const el = findTarget(payload);
    if (!el) throw new Error("Не найден видимый элемент для нажатия (проверьте ui_state)");
    if (el.disabled) throw new Error("Элемент сейчас отключён (disabled)");
    el.click();
    await nextFrame();
    return { ok: true, clicked: describeControl(el), state: buildState() };
  }

  if (action === "set_input") {
    const el = findTarget(payload);
    if (!el) throw new Error("Не найдено поле ввода (проверьте ui_state)");
    const tag = el.tagName.toLowerCase();
    if (!["input", "textarea", "select"].includes(tag)) {
      throw new Error(`Элемент <${tag}> не является полем ввода`);
    }
    const val = payload?.value;
    if (tag === "input" && (el.type === "checkbox" || el.type === "radio")) {
      const want = Boolean(val);
      if (el.checked !== want) el.click();
    } else {
      const proto = tag === "textarea" ? HTMLTextAreaElement.prototype : tag === "select" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(el, String(val ?? ""));
      else el.value = String(val ?? "");
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }
    await nextFrame();
    return { ok: true, updated: describeControl(el), state: buildState() };
  }

  const info = await bridge.act(action, payload || {});
  await nextFrame();
  return { ok: true, ...(info && typeof info === "object" ? info : {}), state: buildState() };
}

export async function handleAssistantUi(event) {
  if (window.top !== window) return;
  const { id, action, payload } = event || {};
  if (!id || !action) return;
  let reply;
  try {
    reply = await runAction(action, payload);
  } catch (e) {
    reply = { error: (e && e.message) || "не удалось выполнить действие интерфейса" };
  }
  try {
    await api.post(`/assistant/ui/${encodeURIComponent(id)}`, reply);
  } catch { /* request timed out */ }
}
