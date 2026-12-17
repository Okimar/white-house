// One chat message: number, role, text, swipe arrows and its actions. Text is rendered as plain text
// (never as HTML), so a model or a card cannot inject markup.
// The role icon shows who the model takes the message from; pressing it opens a role menu.
// «Копировать» copies the shown version's text (no thinking). «Другой вариант» is on the last message: a new
// version of a reply, or a new reply to the user's own message.
// Actions: by default in a "…" list at the side; the setting message_actions = "always" keeps them all on the
// panel, and message_pinned lists those kept on the panel in any mode (core/messageActions.js).
// Author's notes kept after the message hang beside it: visible ones on the right (folded once
// AUTO_FOLD messages came after it), hidden ones on the left only when asked for. With the setting
// notes_display = "few" a column shows its last notes_shown notes (default 2, edited on the line under them)
// and the line «Видны последние [2] из 5 · Все заметки»; the notes button and that button open the
// drop-down with every note of the message.
// With spending shown under messages (`spend` = the spending settings), a small line says what this
// version cost ("≈" = the service gave no counts, or the reply was stopped).
// Regex rules (stage 11): `shown` is how the rules make the text look on screen (core/regex.js); the saved text is untouched.
// A message just sent and not yet confirmed by the server (`message.pending`, core/pending.js) shows the text only: its
// buttons keep their place but are hidden and inert (the row does not change height), no role menu, no plugin parts;
// they work when the server's message takes its place.
// Plugins add buttons to the header and plain-text lines under the text (core/plugins.js).
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.mjs";
import { MAX_SHOWN, setNotesShown, useNotesShown } from "../core/notesShown.js";
import { ROLES, roleOf } from "./roles.js";
import { usageLine } from "../core/spending.js";
import { messageDividers, messageExtras, messageMenuItems, messageTrees, usePluginUi } from "../core/plugins.js";
import { DEFAULT_PINNED, MESSAGE_ACTIONS, splitActions } from "../core/messageActions.js";
import { MessageTree } from "./PluginTree.js";
import { Icon, IconButton } from "./Icon.js";
import { MenuButton, closeMenu, openMenu } from "./Menu.js";
import { ask } from "./Dialogs.js";
import { copyText } from "../core/clipboard.js";
import { notify } from "../core/notify.js";
import { RegexNodes } from "./Regex.js";
import { renderMarkdown } from "../core/markdown.js";

function usageTitle(u) {
  return `Запрос: ${u.prompt_tokens} токенов, ответ: ${u.completion_tokens}` +
    (u.requests > 1 ? `, запросов: ${u.requests}` : "") + (u.estimated ? ". Примерно: сервис не прислал счёт" : "") +
    (u.unpriced ? ". Цена модели неизвестна — укажите свою в настройках «Расход»" : "");
}

const AUTO_FOLD = 3;

// «Видны последние [2] из 5 · Все заметки»: the number is edited right here (and in Settings), it is the same
// setting for every message.
function NotesShownInput({ value }) {
  const [draft, setDraft] = useState(String(value));
  useEffect(() => setDraft(String(value)), [value]);
  const commit = () => {
    const n = Number(draft);
    if (Number.isInteger(n) && n >= 1 && n <= MAX_SHOWN) { if (n !== value) setNotesShown(n).catch(() => {}); }
    else setDraft(String(value));
  };
  return html`<input class="num" type="number" min="1" max=${MAX_SHOWN} inputmode="numeric" value=${draft}
    aria-label="Сколько последних заметок показывать" onInput=${(e) => setDraft(e.target.value)}
    onBlur=${commit} onKeyDown=${(e) => e.key === "Enter" && e.target.blur()} />`;
}

function NoteColumn({ notes, side, few, onHide, onMore }) {
  const limit = useNotesShown();
  const shown = few && notes.length > limit ? notes.slice(-limit) : notes;
  return html`<aside class=${"msg-notes " + side}
    data-slot=${side === "left" ? "message-notes-hidden" : "message-notes-visible"}>
    ${shown.map((n) => html`<${NoteCard} key=${n.id} note=${n} onHide=${onHide} />`)}
    ${shown.length < notes.length && html`<div class="notes-line" data-slot="notes-more">
      <span>Видны последние</span><${NotesShownInput} value=${limit} /><span>из ${notes.length}.</span>
      <button type="button" class="notes-more" onClick=${onMore}>Все заметки</button></div>`}
  </aside>`;
}

function NoteCard({ note, onHide }) {
  return html`<div class=${"msg-note " + note.kind} data-slot="message-note" data-kind=${note.kind}
    title=${note.kind === "hidden" ? "Скрытая заметка: модель видит её, в чате она скрыта"
      : "Видимая заметка: модель видит её после этого сообщения"}>
    <span class="msg-note-head"><${Icon} name=${note.kind === "hidden" ? "eye-off" : "notebook-pen"} />
      ${note.title && html`<strong>${note.title}</strong>`}
      <span class="spacer"></span>
      ${onHide && html`<${IconButton} icon="chevron-down" label="Свернуть заметки сообщения" onClick=${onHide} />`}</span>
    ${note.text}</div>`;
}

export function Message({ message, notes = [], showHidden, notesOpen, notesDisplay = "few", age = 0, avatar,
  streamText, streamThinking, busy, isLast, nextMessageId = null, found, selecting, selected, onSelect, onRole, onEdit, onSwipe, onRemove, onRegenerate, onContinueMessage,
  onBranchFrom, onOpenBranchMenu, onPrompt, onExclude, onNotesOpen, onOpenNotes, spend, thinkingDisplay = "folded",
  actionsMode = "menu", pinned = DEFAULT_PINNED, shown = null, shownThinking = null, textColors = null, reading = false,
  onExitReading = null, onRegexUndo, onRemoveSwipe, disabledHints = [], onEnableHint = null }) {
  const plugins = usePluginUi(); // buttons and lines added by plugins (core/plugins.js)
  const [avatarFailed, setAvatarFailed] = useState(false);
  const [editing, setEditing] = useState(null); // draft text while editing
  const [saving, setSaving] = useState(false);
  const pending = Boolean(message.pending);
  const streaming = streamText !== null && streamText !== undefined;
  const text = streaming ? streamText : message.content;
  const meta = message.swipe_meta || {};
  // the thinking as the regex rules of its place show it (SillyTavern's «reasoning»), else as stored
  const thinking = shownThinking ?? (streaming ? streamThinking : meta.reasoning);
  const role = roleOf(message.role);
  // On the last reply a new version of it; on the user's own last message a new reply to it (main.js).
  const canRegenerate = isLast && !busy && !pending;
  const fallbackName = { user: "Вы", assistant: "Персонаж", system: "Система" }[message.role];

  // The draft stays open until the server has it: a failed save must not lose the text.
  const save = async () => {
    if (editing === message.content) { setEditing(null); return; }
    setSaving(true);
    const ok = await onEdit(message.id, editing);
    setSaving(false);
    if (ok !== false) setEditing(null);
  };

  // Leaving with unsaved changes asks once.
  const cancel = async () => {
    if (saving) return;
    if (editing !== message.content && !(await ask("Отменить редактирование? Несохранённые изменения будут потеряны.", { ok: "Сбросить изменения", danger: true }))) return;
    setEditing(null);
  };
  // Measure edited text on an off-screen textarea instead of resetting height to "auto" on every keystroke
  // (which momentarily collapsed the field, triggered VirtualList's ResizeObserver, and shook the screen).
  const editRef = useRef(null);
  const editWrapRef = useRef(null);
  const editMeasurer = useRef(null);
  const isEditing = editing !== null;

  const syncEditHeight = (el, value) => {
    if (!el) return false;
    if (!editMeasurer.current) {
      const m = document.createElement("textarea");
      m.setAttribute("aria-hidden", "true");
      m.tabIndex = -1;
      Object.assign(m.style, {
        position: "absolute", left: "-9999px", top: "0", height: "auto",
        visibility: "hidden", overflow: "hidden", pointerEvents: "none",
      });
      document.body.appendChild(m);
      editMeasurer.current = m;
    }
    const m = editMeasurer.current;
    const css = getComputedStyle(el);
    for (const k of ["boxSizing", "fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop",
      "paddingBottom", "paddingLeft", "paddingRight", "borderTopWidth", "borderBottomWidth", "borderLeftWidth",
      "borderRightWidth", "whiteSpace", "wordBreak", "overflowWrap", "tabSize"]) m.style[k] = css[k];
    m.style.width = `${el.offsetWidth}px`;
    m.rows = el.rows || 1;
    m.value = value || "";
    const borders = css.boxSizing === "border-box"
      ? parseFloat(css.borderTopWidth) + parseFloat(css.borderBottomWidth) : 0;
    const next = Math.max(24, Math.ceil(m.scrollHeight + borders));
    const want = `${next}px`;
    if (el.style.height !== want) {
      el.style.height = want;
      return true;
    }
    return false;
  };

  const keepEditorVisible = () => {
    const wrap = editWrapRef.current;
    if (!wrap) return;
    const list = wrap.closest(".vlist");
    if (!list) return;
    const vv = window.visualViewport;
    const kbInset = vv ? Math.max(0, Math.round(window.innerHeight - (vv.offsetTop + vv.height))) : 0;
    const wantPad = kbInset > 0 ? `${kbInset + 24}px` : "";
    if (list.style.paddingBottom !== wantPad) list.style.paddingBottom = wantPad;
    const listRect = list.getBoundingClientRect();
    const visibleBottom = vv ? Math.min(listRect.bottom, vv.offsetTop + vv.height) : listRect.bottom;
    const visibleTop = vv ? Math.max(listRect.top, vv.offsetTop) : listRect.top;
    const wrapRect = wrap.getBoundingClientRect();
    const margin = 16;
    if (wrapRect.bottom > visibleBottom - margin) {
      list.scrollTop += Math.ceil(wrapRect.bottom - (visibleBottom - margin));
    } else if (wrapRect.top < visibleTop + 8 && wrapRect.height <= (visibleBottom - visibleTop - margin)) {
      list.scrollTop -= Math.ceil((visibleTop + 8) - wrapRect.top);
    }
  };

  useLayoutEffect(() => {
    const el = editRef.current;
    if (!isEditing || !el) return;
    const grew = syncEditHeight(el, editing);
    if (grew) keepEditorVisible();
  }, [isEditing, editing]);

  useEffect(() => {
    if (!isEditing) {
      if (editMeasurer.current) { editMeasurer.current.remove(); editMeasurer.current = null; }
      return undefined;
    }
    const el = editRef.current;
    const wrap = editWrapRef.current;
    const list = wrap ? wrap.closest(".vlist") : null;
    if (el) {
      syncEditHeight(el, el.value);
      el.focus({ preventScroll: true });
      el.setSelectionRange(el.value.length, el.value.length);
    }
    let raf = 0;
    const scheduleVisible = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(keepEditorVisible);
    };
    scheduleVisible();
    const t1 = setTimeout(scheduleVisible, 120);
    const t2 = setTimeout(scheduleVisible, 320);
    const vv = window.visualViewport;
    if (vv) {
      vv.addEventListener("resize", scheduleVisible);
      vv.addEventListener("scroll", scheduleVisible);
    }
    window.addEventListener("resize", scheduleVisible);
    return () => {
      cancelAnimationFrame(raf);
      clearTimeout(t1);
      clearTimeout(t2);
      if (vv) {
        vv.removeEventListener("resize", scheduleVisible);
        vv.removeEventListener("scroll", scheduleVisible);
      }
      window.removeEventListener("resize", scheduleVisible);
      if (list) list.style.paddingBottom = "";
      if (editMeasurer.current) { editMeasurer.current.remove(); editMeasurer.current = null; }
    };
  }, [isEditing]);

  const pickRole = (button) => {
    if (button.getAttribute("aria-expanded") === "true") { closeMenu(); return; }
    openMenu(button, ROLES.map((r) => ({
      icon: r.icon, label: r.label + (r.id === message.role ? " (сейчас)" : ""), disabled: r.id === message.role,
      onClick: () => onRole(r.id, { ids: [message.id] }),
    })));
  };

  // notesOpen: true / false once the user pressed the notes button or fold here; undefined = automatic.
  const hidden = notes.filter((n) => n.kind === "hidden");
  const visible = notes.filter((n) => n.kind === "visible");
  const showVisible = notesOpen === true || (notesOpen === undefined && age < AUTO_FOLD);
  const showHiddenHere = notesOpen === true || (notesOpen !== false && showHidden);
  const anyShown = (showVisible && visible.length > 0) || (showHiddenHere && hidden.length > 0);
  const hide = () => onNotesOpen(message.id, false);
  const more = () => onOpenNotes(message, notesOpen === true);
  const few = notesDisplay !== "all";

  // Reading tools (what the model saw, notes) work during a reply; those that change the chat wait for it.
  const excluded = Boolean(message.exclude_from_prompt);
  const actions = {
    edit: { disabled: busy, onClick: () => setEditing(message.content) },
    copy: {
      onClick: async () => {
        if (await copyText(message.content || "")) notify("Скопировано", "ok");
        else notify("Не удалось скопировать", "error");
      },
    },
    regenerate: { onClick: () => onRegenerate(message) },
    continue_message: { onClick: () => onContinueMessage && onContinueMessage() },
    branches: { disabled: busy, onClick: () => onBranchFrom && onBranchFrom(message.id) },
    prompt: { onClick: () => onPrompt(message) },
    exclude: {
      disabled: busy, label: excluded ? "Вернуть модели" : "Скрыть от модели", pressed: excluded,
      onClick: () => onExclude(message.id, !excluded),
    },
    notes: { label: notes.length ? `Заметки: ${notes.length}` : "Написать заметку", pressed: anyShown, count: notes.length, onClick: more },
    // Two deletes when there are versions (owner, 2026-11-22): one version, or the message with all of them.
    delete_swipe: {
      disabled: busy, danger: true,
      onClick: async () => {
        if (await ask(`Удалить вариант ${message.active_swipe + 1} из ${message.swipe_count}?`, { ok: "Удалить вариант",
          danger: true, skip: "swipe", hint: "Остальные варианты и само сообщение останутся. Будет показан предыдущий вариант." })) {
          onRemoveSwipe(message.id, message.active_swipe);
        }
      },
    },
    delete: {
      disabled: busy, danger: true, label: message.swipe_count > 1 ? "Удалить сообщение" : "Удалить",
      onClick: async () => {
        const all = message.swipe_count > 1 ? ` вместе со всеми вариантами (${message.swipe_count})` : "";
        if (await ask(`Удалить это сообщение${all} безвозвратно? Следующие реплики останутся в диалоге.`, { ok: "Удалить", danger: true, skip: "message" })) onRemove(message.id);
      },
    },
  };
  const available = MESSAGE_ACTIONS.map((a) => a.id).filter((id) => (id !== "regenerate" || canRegenerate)
    && (id !== "continue_message" || (canRegenerate && Boolean(message.content)))
    && (id !== "branches" || !isLast)
    && (id !== "delete_swipe" || (message.swipe_count > 1 && Boolean(onRemoveSwipe))));
  const status = [excluded && "exclude", notes.length > 0 && "notes"].filter(Boolean);
  const { bar, menu } = splitActions(available, { mode: actionsMode, pinned, status });
  const describe = (id) => ({ ...MESSAGE_ACTIONS.find((a) => a.id === id), ...actions[id] });
  const pluginButtons = streaming || pending ? [] : plugins.messageButtons;
  const msgHints = streaming || pending || !onEnableHint ? [] : disabledHints.filter((h) => h.place === "message");
  const titleOf = (b) => (typeof b.title === "function" ? b.title(message) : b.title);
  const pluginMenu = streaming || pending ? [] : messageMenuItems(message);
  const menuItems = () => [
    ...menu.map(describe),
    ...pluginMenu.map((m) => ({ icon: m.icon || "", emoji: true, label: m.label, onClick: () => m.onClick(message) })),
    ...(actionsMode === "always" ? [] : pluginButtons.map((b) => ({
      icon: b.icon, emoji: true, label: titleOf(b), onClick: () => b.onClick(message),
    }))),
    ...(actionsMode === "always" ? [] : msgHints.map((h) => ({
      icon: h.icon, emoji: true, label: h.label, muted: true, onClick: () => onEnableHint(h, { message }),
    }))),
    // reading mode has no bars: its way out is here, on the last message
    ...(reading && isLast && onExitReading ? [{ icon: "book-open", label: "Выйти из режима чтения", onClick: onExitReading }] : []),
  ];

  const dividers = streaming || pending ? [] : messageDividers(message);
  // No long-press menu on a message: a finger resting on the text before a scroll opened it, and it took away
  // text selection. The «…» button is the way to the menu.
  const row = html`<div class="msg-row" data-slot="message-row">
    ${showHiddenHere && hidden.length > 0 && html`<${NoteColumn} notes=${hidden} side="left" few=${few}
      onHide=${hide} onMore=${more} />`}
    <article class=${"msg msg-" + message.role + (selected ? " msg-selected" : "") + (found ? " msg-found" : "") + (excluded ? " msg-excluded" : "")}
      data-slot="message" data-role=${message.role} data-streaming=${streaming ? "true" : "false"}
      data-excluded=${excluded ? "true" : "false"} data-pending=${pending ? "true" : "false"}
      aria-busy=${streaming ? "true" : "false"} aria-label=${reading && !isLast ? (message.name || fallbackName) : null}>
      ${(!reading || isLast || selecting) && html`<header data-slot="message-header">
        ${selecting && html`<input type="checkbox" checked=${selected} disabled=${busy || pending}
          aria-label=${"Выбрать сообщение " + (message.depth + 1)} onChange=${() => onSelect(message.id)} />`}
        <span class="msg-num" data-slot="message-number" title="Номер сообщения">${message.depth + 1}</span>
        ${avatar && !avatarFailed && html`<img class="msg-avatar" data-slot="message-avatar" src=${avatar}
          alt="" loading="lazy" onError=${() => setAvatarFailed(true)} />`}
        <${IconButton} icon=${role.icon} class="role-icon" disabled=${busy || pending} aria-haspopup="menu"
          label=${"Роль для модели: " + role.label + ". Нажмите, чтобы сменить"}
          onClick=${(e) => pickRole(e.currentTarget)} />
        <strong class="msg-name" data-slot="message-name" title=${message.name || fallbackName}>${message.name || fallbackName}</strong>
        ${/* the last reply always has ‹ n/m ›: → on its last version asks for a new one (owner, 2026-11-22) */ ""}
        ${(message.swipe_count > 1 || (isLast && !pending && message.role === "assistant")) && html`
          <span class="swipes" data-slot="message-swipes" role="group"
            tabindex="0" aria-label=${`Варианты ответа: вариант ${message.active_swipe + 1} из ${message.swipe_count}`}
            title="Листайте варианты стрелками ← и → на клавиатуре"
            onKeyDown=${(e) => {
              if (busy) return;
              if (e.key === "ArrowLeft" && message.active_swipe > 0) {
                e.preventDefault(); onSwipe(message.id, message.active_swipe - 1);
              } else if (e.key === "ArrowRight" && message.active_swipe < message.swipe_count - 1) {
                e.preventDefault(); onSwipe(message.id, message.active_swipe + 1);
              }
            }}>
            <${IconButton} icon="chevron-left" label="Предыдущий вариант" disabled=${busy || message.active_swipe === 0}
              onClick=${() => onSwipe(message.id, message.active_swipe - 1)} />
            <span class="swipe-count" aria-live="polite" aria-atomic="true">${message.active_swipe + 1} / ${message.swipe_count}</span>
            ${(() => {
              // As in SillyTavern: on the last reply, «next» after its last version asks the model for a new one.
              const atEnd = message.active_swipe >= message.swipe_count - 1;
              const makesNew = atEnd && canRegenerate && message.role === "assistant";
              return html`<${IconButton} icon="chevron-right" label=${makesNew ? "Новый вариант" : "Следующий вариант"}
                disabled=${busy || (atEnd && !makesNew)}
                onClick=${() => (makesNew ? onRegenerate(message) : onSwipe(message.id, message.active_swipe + 1))} />`;
            })()}
          </span>`}
        ${(() => {
          const bc = message.branch_count || 0;
          const showBranchBadge = !pending && !streaming && (bc > 1 || (isLast && bc >= 1));
          return showBranchBadge && html`<button type="button" class="branch-badge" data-slot="message-branches"
            disabled=${busy} aria-haspopup="menu" aria-label=${`Ветки после этого сообщения: ${bc}`}
            title="Выбрать ветку" onClick=${(e) => onOpenBranchMenu && onOpenBranchMenu(message, e.currentTarget, nextMessageId)}>
            <${Icon} name="git-branch" /><span>${bc}</span></button>`;
        })()}
        <span class="spacer"></span>
        ${editing === null && !streaming && html`<span class="msg-actions" data-slot="message-actions"
          role="toolbar" aria-label="Действия с сообщением"
          style=${pending ? { visibility: "hidden" } : null} inert=${pending ? true : null} aria-hidden=${pending ? "true" : null}>
          ${bar.map((id) => {
            const a = describe(id);
            return html`<${IconButton} key=${id} icon=${a.icon} label=${a.label} disabled=${a.disabled}
              class=${id === "notes" ? "notes-toggle" + (notes.length ? " has" : "") : ""}
              data-slot=${id === "exclude" ? "message-exclude" : null} aria-pressed=${a.pressed}
              onClick=${a.onClick}>${a.count ? html`<small>${a.count}</small>` : null}<//>`;
          })}
          ${actionsMode === "always" && pluginButtons.map((b, i) => html`<button key=${b.owner + i} type="button"
            class="icon-btn" data-slot="message-plugin-button" data-plugin=${b.owner} title=${titleOf(b)}
            aria-label=${titleOf(b)} onClick=${() => b.onClick(message)}>${b.icon}</button>`)}
          ${actionsMode === "always" && msgHints.map((h) => html`<button key=${"hint-" + h.id} type="button"
            class="icon-btn plugin-off" data-slot="message-plugin-hint" data-plugin=${h.id}
            title=${h.label + " (выключено)"} aria-label=${h.label + " (включить дополнение)"}
            onClick=${() => onEnableHint(h, { message })}>${h.icon}</button>`)}
          ${(menu.length > 0 || pluginMenu.length > 0 || (actionsMode !== "always" && (pluginButtons.length > 0 || msgHints.length > 0))
            || (reading && isLast && onExitReading)) && html`<${MenuButton}
            label="Действия с сообщением" data-slot="message-menu" items=${menuItems} />`}
        </span>`}
      </header>`}
      ${editing !== null
        ? html`
          <div class="msg-edit-wrap" ref=${editWrapRef} data-slot="message-edit-wrap">
            <textarea class="body edit-inline" ref=${editRef} value=${editing} rows="1" spellcheck="false"
              aria-label="Текст сообщения" disabled=${saving}
              onFocus=${() => requestAnimationFrame(keepEditorVisible)}
              onInput=${(e) => setEditing(e.target.value)}
              onKeyDown=${(e) => {
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); }
                else if (e.key === "Escape") { e.preventDefault(); cancel(); }
              }}></textarea>
            <div class="edit-bar" data-slot="message-edit-bar">
              <button type="button" class="primary" disabled=${saving} onClick=${save}>Сохранить</button>
              <button type="button" disabled=${saving} onClick=${cancel}>Отмена</button>
              <span class="muted edit-hint">Ctrl+Enter — сохранить, Esc — отменить</span>
            </div>
          </div>`
        : html`${thinking && thinkingDisplay !== "hidden" && html`<details class=${"thinking" + (streaming && !text ? " thinking-streaming" : "")} data-slot="message-thinking"
            open=${thinkingDisplay === "open" || !text}>
            <summary title="Ход мыслей модели перед ответом"><${Icon} name="brain" class="thinking-brain" /> <span>Размышления${streaming && !text ? "…" : ""}</span><span class="spacer"></span><${Icon} name="chevron-down" class="thinking-chevron" /></summary><div class="thinking-text" role="region" aria-label="Текст размышлений">${renderMarkdown(thinking, textColors)}</div>
          </details>`}
          ${(pending ? [] : messageTrees(message)).map((t, i) => html`<${MessageTree} key=${t.owner + i} owner=${t.owner} tree=${t.tree} />`)}
          ${(meta.images || []).length > 0 && html`<div class="msg-images" data-slot="message-images">
            ${meta.images.map((name) => html`<a key=${name} href=${"/assets/" + encodeURIComponent(name)} target="_blank"
              rel="noopener"><img src=${"/assets/" + encodeURIComponent(name)} alt="картинка" loading="lazy" /></a>`)}
          </div>`}
          ${meta.via && !streaming && html`<div class="msg-via muted" data-slot="message-via"
            title="Ответил запасной маршрут, так как основное подключение не ответило"><${Icon} name="corner-down-right" /> через ${String(meta.via).replaceAll("↪", "→")}</div>`}
          ${excluded && html`<div class="msg-excluded-note muted" data-slot="message-excluded"
            title="Сообщение исключено из контекста модели, но остаётся в истории чата"><${Icon} name="eye-off" /> Скрыто от модели</div>`}
          ${(!streaming && !text && thinking)
            ? html`<div class="body body-thinking-only muted" data-slot="message-body">Генерация прервана на этапе размышлений</div>`
            : html`<div class=${"body" + (shown && shown.pending ? " regex-pending" : "")} data-slot="message-body"
                aria-live=${streaming ? "polite" : null}>${shown && shown.nodes
                ? html`<${RegexNodes} nodes=${shown.nodes} />` : renderMarkdown(shown && !shown.pending ? shown.text : text, textColors)}${streaming && html`<span class="caret" aria-hidden="true"></span>`}</div>`}
          ${typeof meta.regex_before === "string" && !streaming && !pending && onRegexUndo && html`<div class="msg-regex-note muted" data-slot="message-regex-note">
            Текст изменён регекс-правилом. <button type="button" class="link" onClick=${() => onRegexUndo(message.id)}>Вернуть как было</button></div>`}
          ${!streaming && !pending && messageExtras(message).map((line, i) => html`<div key=${line.owner + i} class="msg-plugin"
            data-slot="message-plugin" data-plugin=${line.owner}>${line.text}</div>`)}
          ${spend && spend.show.message && meta.usage && !streaming && html`<div class="msg-usage muted"
            data-slot="message-usage" title=${usageTitle(meta.usage)}>${usageLine(meta.usage, spend)}</div>`}`}
    </article>
    ${showVisible && visible.length > 0 && html`<${NoteColumn} notes=${visible} side="right" few=${few}
      onHide=${hide} onMore=${more} />`}
  </div>`;
  if (dividers.length === 0) return row;
  return html`<div class="msg-block" data-slot="message-block">
    ${dividers.map((d, i) => html`<button key=${d.owner + i} type="button" class=${"msg-divider" + (d.state ? " " + d.state : "")}
      data-slot="message-divider" data-plugin=${d.owner} title=${d.title || ""} onClick=${d.onClick || null}>
      <span class="msg-divider-label">${d.label}</span></button>`)}
    ${row}</div>`;
}
