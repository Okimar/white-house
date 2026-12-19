// Message input. Enter sends, Shift+Enter inserts a newline (on a touch screen Enter is a new line). While a reply
// is being written, the send button turns into Stop. Your text is always a user message and the character answers;
// who else may write next (narrator, the model in your place) is the row of buttons under the chat (main.js), not
// a remembered mode here (owner, 2026-11-22).
// 📎 (or pasting a picture) adds pictures to the message: they go to the picture library and the
// model sees them with the message. Plugins add buttons here (core/plugins.js); "/command" text
// is offered to plugins first by the app shell (main.js).
// Plugin helpers may mark ranges of the typed text (spelling): a layer over the textarea draws wavy underlines
// (a textarea cannot style its own text), and a tap that puts the caret in a marked range opens a small menu of
// that mark's options (MarkMenu) above the word, inside the part of the page the keyboard leaves visible.
import { html, useState, useRef, useEffect, useLayoutEffect } from "../vendor/preact-htm.mjs";
import { api } from "../core/api.js";
import { notify } from "../core/notify.js";
import { usePluginUi, setComposerBridge, resolve, pluginSummary } from "../core/plugins.js";
import { applyEdits, markAt, segments, spellingHint } from "../core/textMarks.js";
import { holdTouch, placeList, visibleArea } from "../core/popup.js";
import { Icon, IconButton } from "./Icon.js";

const MAX_IMAGES = 8;
const HINT_KEY = "tavern.spellingHintSeen";
// What the layer copies from the textarea so its lines wrap exactly as the textarea's do.
const MIRRORED = ["fontFamily", "fontSize", "fontWeight", "fontStyle", "fontVariant", "fontStretch", "lineHeight",
  "letterSpacing", "wordSpacing", "textTransform", "textIndent", "tabSize", "textAlign", "direction", "whiteSpace",
  "overflowWrap", "wordBreak", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft"];

const hintSeen = () => { try { return localStorage.getItem(HINT_KEY) === "1"; } catch { return false; } };

// The small menu of one mark: its options (corrections, «Пропустить», «В словарь») as 44px rows. Focus stays in
// the textarea (mousedown is held), so the keyboard stays open; the menu sits above the word when there is room.
function MarkMenu({ mark, layer, onClose }) {
  const panel = useRef(null);
  const side = useRef("up");
  const close = useRef(onClose);
  close.current = onClose;
  const place = () => {
    const el = panel.current;
    const word = layer && layer.querySelector(`[data-mark="${mark.index}"]`);
    if (!el || !word) return;
    const rects = word.getClientRects();
    const r = rects.length ? rects[0] : word.getBoundingClientRect();
    el.style.maxHeight = "none";
    const at = placeList({ box: { top: r.top, bottom: r.bottom, left: r.left }, natural: el.offsetHeight,
      width: el.offsetWidth, view: visibleArea(), pageWidth: window.innerWidth, side: side.current, least: 96 });
    side.current = at.side;
    el.style.maxHeight = `${at.maxHeight}px`;
    el.style.left = `${at.left}px`;
    el.style.top = `${at.top}px`;
  };
  const placeRef = useRef(place);
  placeRef.current = place;
  useLayoutEffect(place);
  useLayoutEffect(() => {
    const again = () => placeRef.current();
    const outside = (e) => { if (panel.current && !panel.current.contains(e.target)) close.current(); };
    const key = (e) => { if (e.key === "Escape") { e.preventDefault(); close.current(); } };
    const unhold = holdTouch(panel.current, panel.current);
    const vv = window.visualViewport;
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", key, true);
    window.addEventListener("resize", again);
    if (vv) { vv.addEventListener("resize", again); vv.addEventListener("scroll", again); }
    return () => {
      unhold();
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", key, true);
      window.removeEventListener("resize", again);
      if (vv) { vv.removeEventListener("resize", again); vv.removeEventListener("scroll", again); }
    };
  }, []);
  const label = mark.title || "Исправление";
  return html`<div ref=${panel} class="mark-menu" data-slot="mark-menu" data-plugin=${mark.owner} role="group"
    aria-label=${`${label}: ${mark.word || ""}`} onMouseDown=${(e) => e.preventDefault()}>
    <div class="mark-menu-title muted">${label}</div>
    ${(mark.options || []).map((o, j) => html`<button key=${j} type="button"
      class=${"mark-menu-option" + (o.quiet ? " quiet" : "")}
      onClick=${() => { onClose(); o.onClick(); }}>${o.label}</button>`)}
  </div>`;
}

export function Composer({ running, disabled, onSend, onStop, onError, rows = 2, disabledHints = [], onEnableHint = null }) {
  const plugins = usePluginUi(); // buttons plugins put beside the message box
  const compHints = onEnableHint ? disabledHints.filter((h) => h.place === "composer") : [];
  const [text, setText] = useState("");
  const [images, setImages] = useState([]); // picture names in the library
  const [uploading, setUploading] = useState(false);
  const [sttSettings, setSttSettings] = useState({ provider: "off", language: "" });
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const recorderRef = useRef(null); // MediaRecorder or SpeechRecognition
  const streamRef = useRef(null);   // MediaStream for cleanup
  const chunksRef = useRef([]);
  const box = useRef(null);
  const picker = useRef(null);
  const textRef = useRef("");
  const submitRef = useRef(null);
  const busySendRef = useRef(false);
  const [sendingPrep, setSendingPrep] = useState(false);
  const wantCaret = useRef(null); // where the caret goes after a plugin edited the text
  const [openChip, setOpenChip] = useState(null);
  const layer = useRef(null); // the marks layer over the textarea
  const layerText = useRef(null);
  const [openMark, setOpenMark] = useState(null); // {owner, start, end} of the mark whose menu is open
  const [hintOff, setHintOff] = useState(hintSeen);
  textRef.current = text;

  // What plugin helpers show: computed once per render (view() is plain and cheap). Marks get their owner and index.
  const views = plugins.composerHelpers.map((h) => ({ owner: h.owner, view: h.view() }));
  const marks = [];
  for (const x of views) {
    for (const m of (x.view && x.view.marks) || []) marks.push({ ...m, owner: x.owner, index: marks.length });
  }
  const shownMark = openMark && marks.find((m) => m.owner === openMark.owner && m.start === openMark.start
    && m.end === openMark.end);
  const spelling = pluginSummary("spelling");
  const hint = spellingHint(spelling, hintOff);
  useEffect(() => { // shown in this visit only: the next page load does not show it again
    if (hint) { try { localStorage.setItem(HINT_KEY, "1"); } catch { /* shown again next time */ } }
  }, [hint]);

  // The layer takes the textarea's place, box and font, so its text wraps line for line; its text is clear and only
  // the underlines show. Runs after every render (the strip above may have moved the textarea) and on resize.
  const syncLayer = () => {
    const el = layer.current;
    const inner = layerText.current;
    const area = box.current;
    if (!el || !inner || !area || !marks.length) return;
    const css = getComputedStyle(area);
    el.style.left = `${area.offsetLeft + area.clientLeft}px`;
    el.style.top = `${area.offsetTop + area.clientTop}px`;
    el.style.width = `${area.clientWidth}px`;
    el.style.height = `${area.clientHeight}px`;
    for (const k of MIRRORED) inner.style[k] = css[k];
    inner.style.width = `${area.clientWidth}px`;
    inner.style.transform = `translate(${-area.scrollLeft}px, ${-area.scrollTop}px)`;
  };
  const sync = useRef(syncLayer);
  sync.current = syncLayer;
  useLayoutEffect(() => { sync.current(); });
  useEffect(() => {
    if (!box.current || typeof ResizeObserver === "undefined") return undefined;
    const watch = new ResizeObserver(() => sync.current());
    watch.observe(box.current);
    return () => watch.disconnect();
  }, []);

  // A tap (or click) that leaves the caret in a mark opens its menu; anywhere else closes it.
  const onTap = () => {
    const area = box.current;
    if (!area || area.selectionStart !== area.selectionEnd) { setOpenMark(null); return; }
    const i = markAt(marks, area.selectionStart);
    setOpenMark(i >= 0 ? { owner: marks[i].owner, start: marks[i].start, end: marks[i].end } : null);
  };

  // Plugin helpers (spelling, enhancer, etc.) read, edit, and optionally submit the typed text through this bridge.
  useEffect(() => {
    setComposerBridge({
      text: () => textRef.current,
      caret: () => (box.current ? box.current.selectionStart : textRef.current.length),
      replace: (edits, caret) => {
        const old = textRef.current;
        const done = applyEdits(old, edits, box.current ? box.current.selectionStart : old.length);
        if (!done) return false;
        wantCaret.current = typeof caret === "number" ? caret : done.caret;
        setText(done.text);
        return true;
      },
      submit: () => { if (submitRef.current) return submitRef.current(); return false; },
    });
    return () => setComposerBridge(null);
  }, []);

  // Load STT config (provider: off | browser | openai) and clean up any active mic on unmount.
  useEffect(() => {
    api.get("/stt/settings").then(setSttSettings).catch(() => {});
    return () => {
      try { recorderRef.current?.stop?.(); } catch {}
      if (streamRef.current) {
        for (const tr of streamRef.current.getTracks()) tr.stop();
        streamRef.current = null;
      }
    };
  }, []);

  const insertDictation = (spoken) => {
    const clean = String(spoken || "").trim();
    if (!clean) return;
    setText((prev) => {
      const sep = prev && !/[\s\n]$/.test(prev) ? " " : "";
      return prev + sep + clean;
    });
  };

  const stopTracks = () => {
    if (streamRef.current) {
      for (const tr of streamRef.current.getTracks()) tr.stop();
      streamRef.current = null;
    }
  };

  const toggleDictation = async () => {
    if (transcribing) return;
    if (recording) {
      try { recorderRef.current?.stop?.(); } catch {}
      setRecording(false);
      return;
    }
    let cfg = sttSettings;
    try { cfg = await api.get("/stt/settings"); setSttSettings(cfg); } catch {}
    if (!cfg || cfg.provider === "off") {
      notify("Настройте голосовой ввод в Настройках → Подключения → Распознавание речи", "info");
      return;
    }
    if (cfg.provider === "browser") {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {
        if (onError) onError("Ваш браузер не поддерживает Web Speech API. Выберите сервис STT в Настройках → Подключения.");
        return;
      }
      const rec = new SR();
      rec.lang = cfg.language || navigator.language || "ru-RU";
      rec.continuous = true;
      rec.interimResults = false;
      rec.onresult = (e) => {
        let finalChunk = "";
        for (let i = e.resultIndex; i < e.results.length; i++) {
          if (e.results[i].isFinal) finalChunk += e.results[i][0].transcript;
        }
        if (finalChunk.trim()) insertDictation(finalChunk);
      };
      rec.onerror = (e) => {
        setRecording(false);
        if (e.error !== "aborted" && onError) onError(`Ошибка диктовки: ${e.error}`);
      };
      rec.onend = () => { setRecording(false); recorderRef.current = null; };
      recorderRef.current = rec;
      setRecording(true);
      try { rec.start(); } catch (err) { setRecording(false); if (onError) onError(err.message); }
      return;
    }
    // OpenAI-compatible STT backend proxy
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      if (onError) onError("Запись с микрофона недоступна в этом браузере (требуется HTTPS или localhost).");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      const rec = new MediaRecorder(stream);
      rec.ondataavailable = (ev) => { if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data); };
      rec.onstop = async () => {
        setRecording(false);
        recorderRef.current = null;
        const mime = rec.mimeType || "audio/webm";
        const ext = mime.includes("ogg") ? "ogg" : mime.includes("mp4") ? "m4a" : mime.includes("wav") ? "wav" : "webm";
        const blob = new Blob(chunksRef.current, { type: mime });
        chunksRef.current = [];
        stopTracks();
        if (!blob.size) return;
        setTranscribing(true);
        try {
          const langQ = cfg.language ? `&language=${encodeURIComponent(cfg.language)}` : "";
          const res = await api.postBinary(`/stt/transcribe?name=recording.${ext}${langQ}`, blob, mime);
          if (res.text) insertDictation(res.text);
          else notify("Речь не распознана", "info");
        } catch (err) {
          if (onError) onError(err.message);
        } finally {
          setTranscribing(false);
        }
      };
      recorderRef.current = rec;
      setRecording(true);
      rec.start();
    } catch (err) {
      stopTracks();
      setRecording(false);
      if (onError) onError(`Нет доступа к микрофону: ${err.message || err}`);
    }
  };
  useEffect(() => {
    if (wantCaret.current !== null && box.current) {
      const at = Math.min(wantCaret.current, text.length);
      if (document.activeElement !== box.current) box.current.focus({ preventScroll: true });
      box.current.setSelectionRange(at, at);
    }
    wantCaret.current = null;
    setOpenMark(null); // the text moved under the menu
    const caret = box.current ? box.current.selectionStart : text.length;
    for (const h of plugins.composerHelpers) h.onText(text, caret);
  }, [text]);

  // Auto-grow textarea with content so typing on phone/desktop is comfortable without inner scroll.
  // Measured on a hidden copy: shrinking the field itself to "auto" for a moment made the chat above taller, the
  // browser clipped its scroll, and the whole chat jumped on every letter (owner's tablet, 2026-11-22).
  const measurer = useRef(null);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    if (!text) {
      if (el.style.height) el.style.height = "";
      return;
    }
    if (!measurer.current) {
      const m = document.createElement("textarea");
      m.setAttribute("aria-hidden", "true");
      m.tabIndex = -1;
      Object.assign(m.style, { position: "absolute", left: "-9999px", top: "0", height: "auto", visibility: "hidden",
        overflow: "hidden", pointerEvents: "none" });
      document.body.appendChild(m);
      measurer.current = m;
    }
    const m = measurer.current;
    const css = getComputedStyle(el);
    for (const k of ["boxSizing", "fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop",
      "paddingBottom", "paddingLeft", "paddingRight", "borderTopWidth", "borderBottomWidth", "borderLeftWidth",
      "borderRightWidth", "whiteSpace", "wordBreak", "overflowWrap", "tabSize"]) m.style[k] = css[k];
    m.style.width = `${el.offsetWidth}px`;
    m.rows = el.rows || 1; // as tall as the empty field at least: the first letter must not change its height
    m.value = text;
    const max = Math.max(90, Math.round(window.innerHeight / 4)); // grows with the text up to a quarter of the screen
    const borders = css.boxSizing === "border-box"
      ? parseFloat(css.borderTopWidth) + parseFloat(css.borderBottomWidth) : 0;
    const next = Math.min(m.scrollHeight + borders, max);
    const want = next > 0 ? `${next}px` : "";
    if (el.style.height !== want) el.style.height = want; // only when the number of lines changed
  }, [text]);
  useEffect(() => () => measurer.current && measurer.current.remove(), []);

  const submit = async () => {
    const value = textRef.current.trim();
    if ((!value && !images.length) || running || disabled || uploading || busySendRef.current) return;
    if (recording) { try { recorderRef.current?.stop?.(); } catch {} setRecording(false); }
    const helpers = plugins.composerHelpers.filter((h) => typeof h.beforeSend === "function");
    if (helpers.length && value) {
      busySendRef.current = true;
      setSendingPrep(true);
      try {
        for (const h of helpers) {
          const ok = await h.beforeSend(value);
          if (ok === false) return;
        }
      } catch (err) {
        if (onError) onError(err.message || String(err));
        return;
      } finally {
        busySendRef.current = false;
        setSendingPrep(false);
      }
    }
    const pictures = images;
    setHintOff(true);
    setText("");
    setImages([]);
    const sent = await onSend(value, pictures);
    // Not sent (network, busy, spending limit, a failed command): nothing typed may be lost.
    if (sent === false) {
      setText((current) => current || value);
      setImages((current) => (current.length ? current : pictures));
    }
    if (box.current) box.current.focus({ preventScroll: true });
  };
  submitRef.current = submit;

  const attach = async (files) => {
    const allImages = [...files].filter((f) => f.type.startsWith("image/"));
    if (!allImages.length) return;
    if (images.length >= MAX_IMAGES) {
      if (onError) onError(`К сообщению можно прикрепить не более ${MAX_IMAGES} изображений.`);
      return;
    }
    const list = allImages.slice(0, MAX_IMAGES - images.length);
    if (allImages.length > list.length && onError) {
      onError(`Прикреплены первые ${list.length} из ${allImages.length} изображений (лимит: ${MAX_IMAGES}).`);
    }
    setUploading(true);
    try {
      for (const file of list) {
        const saved = await api.postBinary(`/assets?name=${encodeURIComponent(file.name || "picture")}`, file,
          file.type || "application/octet-stream");
        setImages((current) => [...current, saved.name]);
      }
    } catch (err) {
      if (onError) onError(err.message);
    } finally {
      setUploading(false);
    }
  };

  const onPaste = (e) => {
    const files = [...(e.clipboardData?.files || [])];
    if (files.some((f) => f.type.startsWith("image/"))) {
      e.preventDefault();
      attach(files);
    }
  };

  const onKeyDown = (e) => {
    // isComposing: do not send while an IME (phone keyboards, CJK) is still confirming a word.
    // On a touch screen without a mouse (a phone, a tablet) Enter is a new line, as in SillyTavern: the Send button
    // sends; Ctrl+Enter sends everywhere.
    const touchOnly = matchMedia("(pointer: coarse)").matches && !matchMedia("(any-pointer: fine)").matches;
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && (!touchOnly || e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      submit();
    }
  };

  return html`
    <form class="composer" data-slot="composer" role="region" aria-label="Ввод сообщения" onSubmit=${(e) => { e.preventDefault(); submit(); }}>
      <div class="sr-only" role="status" aria-live="polite">${running ? "Модель пишет ответ…" : ""}</div>
      ${images.length > 0 && html`<div class="composer-images" data-slot="composer-images">
        ${images.map((name) => html`<span key=${name} class="composer-image">
          <img src=${"/assets/" + encodeURIComponent(name)} alt="Прикреплённое изображение" />
          <${IconButton} icon="x" label="Удалить прикреплённое изображение" onClick=${() => setImages(images.filter((n) => n !== name))} />
        </span>`)}
      </div>`}
      ${hint && html`<div class="composer-hint muted" data-slot="composer-hint" role="note">
        <span>Проверка орфографии выключена. Включается в Настройках → «Дополнения» → «${spelling.name}»: ошибки
          подчёркиваются прямо здесь.</span>
        <button type="button" onClick=${() => setHintOff(true)}>Понятно</button>
      </div>`}
      ${views.filter((x) => x.view && (x.view.note || (x.view.items || []).length || x.view.undo)).map((x) => html`
        <div key=${x.owner} class="composer-helper" data-slot="composer-helper" data-plugin=${x.owner}>
          ${x.view.note && html`<span class="muted composer-helper-note">${x.view.note}</span>`}
          ${(x.view.items || []).map((item, i) => html`<span key=${i} class="composer-helper-item">
            <button type="button" class="composer-helper-chip" title=${item.title || ""}
              onClick=${() => setOpenChip(openChip === x.owner + i ? null : x.owner + i)}>${item.label}</button>
            ${openChip === x.owner + i && (item.options || []).map((o, j) => html`<button key=${j} type="button"
              class="composer-helper-option" onClick=${() => { setOpenChip(null); o.onClick(); }}>${o.label}</button>`)}
          </span>`)}
          ${x.view.undo && html`<button type="button" class="composer-helper-undo"
            onClick=${() => x.view.undo.onClick()}>${x.view.undo.label}</button>`}
        </div>`)}
      ${(() => {
        const sendButtons = plugins.composerButtons.filter((b) => b.place === "send" && resolve(b.show) !== false);
        const toolButtons = plugins.composerButtons.filter((b) => b.place !== "send" && resolve(b.show) !== false);
        return html`
          <div class=${"composer-field" + (sendButtons.length && !running ? " has-send-plugin" : "")} data-slot="composer-field">
            <textarea ref=${box} rows=${rows} value=${text} placeholder="Напишите сообщение…" data-slot="composer-input"
              aria-label="Сообщение" aria-description="Enter — отправить, Shift+Enter — перенос строки (на телефоне Enter — перенос)" disabled=${disabled || sendingPrep} onInput=${(e) => setText(e.target.value)}
              onKeyDown=${onKeyDown} onPaste=${onPaste} onClick=${onTap} onScroll=${() => sync.current()}></textarea>
            <div ref=${layer} class="composer-marks" data-slot="composer-marks" aria-hidden="true"
              hidden=${!marks.length}><div ref=${layerText} class="composer-marks-text">${marks.length > 0
                && segments(text, marks).map((s, i) => (s.mark < 0 ? s.text : html`<span key=${i} class="composer-mark"
                  data-mark=${s.mark} data-kind=${marks[s.mark].kind || "spelling"}>${s.text}</span>`))}</div></div>
            ${!running && sendButtons.map((b, i) => html`<button key=${b.owner + i}
              type="button" class="composer-send-plugin icon-btn" data-slot="composer-send-plugin" data-plugin=${b.owner}
              title=${resolve(b.title)} aria-label=${resolve(b.title)}
              disabled=${disabled || uploading || sendingPrep || !text.trim()} onClick=${() => b.onClick()}>${resolve(b.icon)}</button>`)}
            ${running
              ? html`<button type="button" class="danger" data-slot="stop-button" aria-label="Остановить генерацию ответа" title="Остановить генерацию ответа" onClick=${onStop}>
                  <${Icon} name="square" /> Стоп</button>`
              : html`<button type="submit" class="primary" data-slot="send-button" aria-label="Отправить сообщение" title="Отправить сообщение (Ctrl+Enter; с клавиатурой компьютера и просто Enter)"
                  disabled=${disabled || uploading || sendingPrep || (!text.trim() && !images.length)}>
                  <${Icon} name=${sendingPrep ? "loader-circle" : "send-horizontal"} /> Отправить</button>`}
          </div>
          ${shownMark && html`<${MarkMenu} key=${shownMark.owner + ":" + shownMark.start} mark=${shownMark}
            layer=${layer.current} onClose=${() => setOpenMark(null)} />`}
          <div class="composer-tools">
            <${IconButton} icon=${uploading ? "loader-circle" : "paperclip"} class="attach" data-slot="attach-button"
              label=${uploading ? "Загрузка изображения…" : "Прикрепить изображение"}
              title="Прикрепить изображение (до 8 шт.)"
              disabled=${disabled || uploading || images.length >= MAX_IMAGES}
              onClick=${() => picker.current && picker.current.click()} />
            <${IconButton} icon=${transcribing ? "loader-circle" : recording ? "mic-off" : "mic"}
              class=${"attach composer-mic" + (recording ? " recording" : "")} data-slot="mic-button"
              aria-pressed=${recording}
              label=${transcribing ? "Распознавание речи…" : recording ? "Остановить диктовку" : "Диктовка голосом"}
              title=${transcribing ? "Распознавание речи…" : recording ? "Нажмите, чтобы остановить запись" : "Надиктовать сообщение голосом"}
              disabled=${disabled || transcribing}
              onClick=${toggleDictation} />
            ${toolButtons.map((b, i) => html`<button key=${b.owner + i}
              type="button" class="attach icon-btn" data-slot="composer-plugin-button" data-plugin=${b.owner}
              title=${resolve(b.title)} aria-label=${resolve(b.title)}
              disabled=${disabled || running} onClick=${() => b.onClick()}>${resolve(b.icon)}</button>`)}
            ${compHints.map((h) => html`<button key=${"hint-" + h.id} type="button" class="attach icon-btn plugin-off"
              data-slot="composer-plugin-hint" data-plugin=${h.id}
              title=${h.label + " (выключено — нажмите, чтобы включить)"}
              aria-label=${h.label + " (включить дополнение)"}
              disabled=${disabled || running} onClick=${() => onEnableHint(h)}>${h.icon}</button>`)}
            <input ref=${picker} type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden
              onChange=${(e) => { attach(e.target.files); e.target.value = ""; }} />
          </div>`;
      })()}
    </form>
  `;
}
