// Lorebooks (stage 5): sets of bubbles that belong to no character.
// - LorebookShelf: the "Лорбуки" part of the left panel (list, new, import, open, download, delete);
//   it opens LorebookEditor itself. Props: settings, onError, showHeading (default true: the «Лорбуки»
//   title with the buttons; false: the buttons alone, for a panel that has its own title).
// - LorebookEditor: name, description, undo / history, and the book's bubble map (the
//   same CharacterTree as a character's, rooted at the book).
// - BookPicker: which books are switched on for one place (global, a chat, a character); saves at once.
// - LorebookSettings: Settings → "Лорбуки": global books, budget, chain steps.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.mjs";
import { api } from "../core/api.js";
import { CharacterTree } from "./CharacterTree.js";
import { HistoryPanel } from "./CharacterEditor.js";
import { Icon, IconButton } from "./Icon.js";
import { MenuButton, openMenu } from "./Menu.js";
import { Select } from "./Select.js";
import { GroupedItems } from "./Groups.js";
import { EmptyNote, Pending, useLoad } from "./State.js";
import { ask, askText } from "./Dialogs.js";
import { notify } from "../core/notify.js";
import { backdrop, useEscape } from "../core/keys.js";
import { NewButton } from "./NewChat.js";

// Where a book is switched on, for the shelf row and the book window.
const whereOf = (b) => [b.global ? "везде" : "", b.chats ? `чатов: ${b.chats}` : "", b.characters ? `персонажей: ${b.characters}` : ""]
  .filter(Boolean).join(", ") || "не подключён";

export function BookPicker({ scope, target = null, title, hint, onError }) {
  const query = `/lorebook-uses?scope=${scope}` + (target ? `&target=${encodeURIComponent(target)}` : "");
  const { data, error, reload } = useLoad(() => Promise.all([api.get("/lorebooks"), api.get(query)]), [scope, target]);
  const [on, setOn] = useState([]);
  useEffect(() => { if (data) setOn(data[1].lorebook_ids); }, [data]);
  const books = data ? data[0].lorebooks : null;
  const toggle = async (id, wanted) => {
    const before = on;
    const next = wanted ? [...on, id] : on.filter((x) => x !== id);
    setOn(next);
    try {
      const saved = (await api.put("/lorebook-uses", { scope, target, lorebook_ids: next })).lorebook_ids;
      const same = saved.length === next.length && saved.every((v, i) => v === next[i]);
      if (!same) setOn(saved);
    } catch (e) { setOn(before); onError(e.message); }
  };
  return html`<fieldset class="book-picker" data-slot="book-picker">
    <legend>${title}</legend>
    ${books === null && html`<${Pending} error=${error} onRetry=${reload} />`}
    ${books && books.length === 0 && html`<p class="muted book-picker-empty">Лорбуков пока нет. Создайте первый лорбук на боковой панели в разделе «Лорбуки», чтобы подключить его здесь.</p>`}
    ${books && books.map((b) => html`<label key=${b.id} title=${b.name}>
      <input type="checkbox" checked=${on.includes(b.id)} onChange=${(e) => toggle(b.id, e.target.checked)} />
      <span class="pick-name">${b.name} <span class="muted">(${b.blocks})</span></span></label>`)}
    ${hint && html`<span class="hint">${hint}</span>`}
  </fieldset>`;
}

// «Очерёдность лора» of one chat: the entries of the books on here, by the place they go to in the prompt, top to
// bottom as the text goes; arrows swap an entry with its neighbour (the server deals the numbers out again).
// Loads when opened; folded by default (a chat can have hundreds of entries).
export function LoreOrder({ chatId, onError }) {
  const [open, setOpen] = useState(false);
  const [groups, setGroups] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const load = () => {
    setError("");
    api.get(`/chats/${chatId}/lore-order`).then((d) => setGroups(d.groups)).catch((e) => setError(e.message));
  };
  useEffect(() => { if (open) load(); }, [open, chatId]);
  const move = async (id, step) => {
    setBusy(id);
    try {
      setGroups((await api.post(`/chats/${chatId}/lore-order`, { block_id: id, step })).groups);
    } catch (e) { onError(e.message); } finally { setBusy(""); }
  };
  return html`<details class="lore-order" data-slot="lore-order" open=${open} onToggle=${(e) => setOpen(e.target.open)}>
    <summary>Очерёдность лора</summary>
    <span class="hint">Записи, которые попадают в одно место промпта, идут сверху вниз. Стрелками поменяйте порядок.
      Из какого лорбука запись — неважно.</span>
    ${open && groups === null && html`<${Pending} error=${error} onRetry=${load} />`}
    ${groups && groups.length === 0 && html`<p class="muted">В этом чате нет записей лорбуков.</p>`}
    ${groups && groups.map((g) => html`<details key=${g.key} class="lore-order-group" data-slot="lore-order-group"
        open=${g.entries.length > 1 && g.entries.length <= 12}>
      <summary><span class="lore-order-place">${g.label}</span> <span class="muted">${g.entries.length}</span></summary>
      <ol class="lore-order-list">
        ${g.entries.map((e, i) => html`<li key=${e.id} class="lore-order-row">
          <span class="lore-order-text"><span class="lore-order-title">${e.title}</span>
            <span class="muted">${e.book} · №${e.number}${e.mode === "search" ? " · по теме" : ""}</span></span>
          <${IconButton} icon="arrow-up" label=${"Выше: «" + e.title + "»"} disabled=${i === 0 || busy !== ""}
            onClick=${() => move(e.id, -1)} />
          <${IconButton} icon="arrow-down" label=${"Ниже: «" + e.title + "»"}
            disabled=${i === g.entries.length - 1 || busy !== ""} onClick=${() => move(e.id, 1)} />
        </li>`)}
      </ol>
    </details>`)}
  </details>`;
}

// «Подключён: …» opened (owner, 2026-11-22, UI_MAP §9а-7): every place this book works, in one spot — everywhere,
// the open chat, other chats it is on, characters. A tick changes that place's list of books (`/lorebook-uses`).
function BookPlaces({ bookId, chatId, onChanged, onError }) {
  const { data, error, reload } = useLoad(() => Promise.all([api.get(`/lorebooks/${bookId}`), api.get("/characters"),
    api.get("/chats")]), [bookId]);
  const [busy, setBusy] = useState("");
  const [query, setQuery] = useState("");
  if (!data) return html`<${Pending} error=${error} onRetry=${reload} />`;
  const [book, chars, chatList] = data;
  const places = book.places || [];
  const isOn = (scope, target) => places.some((p) => p.scope === scope
    && (scope === "global" || (scope === "chat" ? p.chat_id === target : p.character_id === target)));
  const set = async (scope, target, wanted) => {
    const key = scope + (target || "");
    setBusy(key);
    try {
      const q = `/lorebook-uses?scope=${scope}` + (target ? `&target=${encodeURIComponent(target)}` : "");
      const ids = (await api.get(q)).lorebook_ids;
      const next = wanted ? [...ids.filter((x) => x !== bookId), bookId] : ids.filter((x) => x !== bookId);
      await api.put("/lorebook-uses", { scope, target, lorebook_ids: next });
      await reload();
      onChanged();
    } catch (e) { onError(e.message); } finally { setBusy(""); }
  };
  const chats = (chatList.chats || []).filter((c) => c.id === chatId || isOn("chat", c.id));
  const characters = chars.characters || chars;
  const q = query.trim().toLowerCase();
  const shownChars = characters.filter((c) => !q || (c.name || "").toLowerCase().includes(q))
    .sort((a, b) => Number(isOn("character", b.id)) - Number(isOn("character", a.id)));
  const box = (scope, target, label, sub) => html`<label class="book-place" key=${scope + (target || "")}>
    <input type="checkbox" checked=${isOn(scope, target)} disabled=${busy !== ""}
      onChange=${(e) => set(scope, target, e.target.checked)} />
    <span class="book-place-name">${label}${sub && html` <span class="muted">${sub}</span>`}</span></label>`;
  return html`<div class="book-places" data-slot="book-places">
    ${box("global", null, "Везде", "во всех чатах")}
    ${chats.length > 0 && html`<span class="book-places-head">Чаты</span>`}
    ${chats.map((c) => box("chat", c.id, (c.title || "").trim() || "Без названия", c.id === chatId ? "открытый сейчас" : ""))}
    ${characters.length > 0 && html`<span class="book-places-head">Персонажи <span class="muted">— во всех их чатах</span></span>`}
    ${characters.length > 8 && html`<input type="search" class="group-picker-search" placeholder="Поиск по имени"
      aria-label="Поиск персонажа" value=${query} onInput=${(e) => setQuery(e.target.value)} />`}
    <div class="book-places-list">${shownChars.map((c) => box("character", c.id, c.name, ""))}</div>
  </div>`;
}

export function LorebookEditor({ bookId, settings, chatId = null, connected = "", onClose, onChanged, onError }) {
  const [placesOpen, setPlacesOpen] = useState(false);
  const [book, setBook] = useState(null);
  const [revision, setRevision] = useState(0); // bumps after undo / restore: everything reloads
  const [showHistory, setShowHistory] = useState(false);
  const [fieldSaving, setFieldSaving] = useState(false);
  const [fieldSavedRecently, setFieldSavedRecently] = useState(false);
  const base = `/lorebooks/${bookId}`;

  useEffect(() => {
    api.get(base).then(setBook).catch((e) => { onError(e.message); onClose(); });
  }, [bookId, revision]);
  const undo = async () => {
    try {
      const { undone } = await api.post(`${base}/undo`);
      if (undone) notify(`Отменено: ${undone.what}`, "ok"); else notify("Отменять больше нечего", "info");
      setRevision((r) => r + 1);
      onChanged();
    } catch (e) { onError(e.message); }
  };
  const close = () => {
    // a best-effort note that the version ends; closing must not fail because of it
    api.post(`${base}/history/close`).catch(() => {});
    onClose();
  };
  useEscape(close);
  useEffect(() => {
    const key = (e) => {
      const typing = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z" && !typing) {
        e.preventDefault();
        undo();
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [bookId]);
  // Name and description save when the field is left (like the bubbles, no "Сохранить" button).
  const saveField = async (key, value) => {
    if (!book || book[key] === value) return;
    if (key === "name" && !value.trim()) { onError("У лорбука должно быть название"); return; }
    setFieldSaving(true);
    try {
      setBook(await api.put(base, { [key]: value }));
      setFieldSavedRecently(true);
      setTimeout(() => setFieldSavedRecently(false), 2200);
      notify("Сохранено", "ok");
      onChanged();
    } catch (e) { onError(e.message); } finally { setFieldSaving(false); }
  };

  return html`
    <div class="overlay" ...${backdrop(close)}>
      <div class="dialog stack tree-dialog" data-slot="dialog" role="dialog" aria-modal="true"
        aria-label=${book ? book.name : "Лорбук"}>
        <div class="side-head"><${Icon} name="book-open" /><strong class="dialog-name" title=${book ? book.name : ""}>${book ? book.name : "Лорбук"}</strong>
          <span class="spacer"></span>
          <${IconButton} icon="undo-2" label="Отменить последнее изменение"
            title="Отменить последнее изменение лорбука или его пузырей (Ctrl+Z)" onClick=${undo} />
          <${IconButton} icon="history" label="История версий" aria-pressed=${showHistory}
            onClick=${() => setShowHistory(!showHistory)} />
          <a class="button icon-btn" href=${`/api${base}/export.json`} aria-label="Скачать лорбук"
            title="Скачать файл лорбука (подходит и для SillyTavern)"><${Icon} name="download" /></a>
          <${IconButton} icon="x" label="Закрыть" onClick=${close} /></div>
        ${showHistory && html`<${HistoryPanel} base=${base} revision=${revision}
          onRestored=${(text) => { notify(text, "ok"); setRevision((r) => r + 1); onChanged(); }} onError=${onError} />`}
        ${book === null && html`<${Pending} />`}
        ${book && html`<div class="book-head-card" data-slot="book-head-card">
          <div class="row book-head" data-slot="book-head">
            <label class="grow">Название
              <input key=${"n" + revision} value=${book.name} onBlur=${(e) => saveField("name", e.target.value.trim())} /></label>
            <label class="grow">Описание
              <span class="hint">Для себя, модели не передаётся</span>
              <input key=${"d" + revision} value=${book.description} onBlur=${(e) => saveField("description", e.target.value)} /></label>
          </div>
          <div class="row book-head-sub">
            <button type="button" class="book-connected-pill" data-slot="book-connected" aria-expanded=${placesOpen}
              title="Где работает эта книга: везде, в чатах, у персонажей" onClick=${() => setPlacesOpen(!placesOpen)}>
              <${Icon} name="link" size=${13} /> <span>${connected && connected !== "не подключён"
                ? html`Подключён: <strong>${connected}</strong>` : html`<strong>Не подключён</strong> — подключить`}</span>
              <${Icon} name="chevron-down" size=${14} class="book-connected-chevron" /></button>
            <span class="spacer"></span>
            <span class="save-state-pill saved book-auto-save-pill"><${Icon} name="check" size=${13} /> <span>Сохраняется при выходе из поля</span></span>
          </div>
          ${placesOpen && html`<${BookPlaces} bookId=${bookId} chatId=${chatId} onChanged=${onChanged} onError=${onError} />`}
        </div>`}
        ${book && html`<${CharacterTree} character=${{ id: bookId, name: book.name, book: true }}
          settings=${settings} revision=${revision} onError=${onError} />`}
      </div>
    </div>`;
}

export function LorebookShelf({ settings, onError, onAskAssistant, chatId = null, showHeading = true,
  collapsible = false, open = true, onToggle = null }) {
  const { data, error, reload } = useLoad(() => api.get("/lorebooks"), []);
  const [editing, setEditing] = useState(null);
  const fileInput = useRef(null);
  useEffect(() => {
    window.addEventListener("tavern:lorebooks", reload); // the assistant changed books
    return () => window.removeEventListener("tavern:lorebooks", reload);
  }, [reload]);
  const books = data ? data.lorebooks : null;

  const create = async () => {
    const name = await askText("Название лорбука", { value: "Новый лорбук", ok: "Создать" });
    if (!name || !name.trim()) return;
    try {
      const book = await api.post("/lorebooks", { name: name.trim() });
      await reload();
      setEditing(book.id);
    } catch (e) { onError(e.message); }
  };
  const pick = async (e) => {
    const file = e.target.files[0];
    e.target.value = "";
    if (!file) return;
    try {
      const book = await api.postBinary(`/lorebooks/import?name=${encodeURIComponent(file.name)}`, file, "application/json");
      await reload();
      notify("Лорбук импортирован", "ok");
      setEditing(book.id);
    } catch (err) { onError(err.message); }
  };
  const remove = async (book) => {
    if (!await ask(`Удалить лорбук «${book.name}» со всеми записями?`, { ok: "Удалить", danger: true,
      hint: "Лорбук будет удалён безвозвратно. Его записи больше не будут отправляться модели." })) return;
    try { await api.del(`/lorebooks/${book.id}`); await reload(); } catch (e) { onError(e.message); }
  };
  const bookActions = (b, tools) => [
    { icon: "download", label: "Скачать", href: `/api/lorebooks/${b.id}/export.json`, download: true },
    { icon: "library", label: "В группу…", onClick: tools.move },
    { icon: "trash-2", label: "Удалить", danger: true, onClick: () => remove(b) },
  ];
  const editingBook = books && books.find((b) => b.id === editing);

  return html`<section class=${"lorebook-shelf" + (collapsible && !open ? " is-folded" : "")} data-slot="lorebooks">
    <div class="section-head">
      ${showHeading && (collapsible
        ? html`<button type="button" class="section-toggle" aria-expanded=${open ? "true" : "false"} onClick=${onToggle}>
            <${Icon} name="chevron-down" class="section-chevron" />
            <span>Лорбуки</span>
            ${books !== null && html`<span class="muted section-count">${books.length}</span>`}
          </button>`
        : html`<h2>Лорбуки</h2>`)}
      <span class="spacer"></span>
      <${NewButton} label="Новый лорбук" slot="new-lorebook-button" onClick=${(e) => openMenu(e.currentTarget, [
        { icon: "pencil", label: "Заполнить самому", onClick: create },
        { icon: "file-up", label: "Загрузить файл (JSON, мир SillyTavern)", onClick: () => fileInput.current.click() },
        ...(onAskAssistant ? [{ icon: "wand", label: "Попросить помощника",
          onClick: () => onAskAssistant("Создай лорбук на тему: ") }] : []),
      ])} />
    </div>
    <input ref=${fileInput} type="file" accept=".json,application/json" hidden onChange=${pick} />
    ${open && books === null && html`<${Pending} error=${error} onRetry=${reload} />`}
    ${open && books && books.length === 0 && html`<${EmptyNote}
      icon="book-open"
      title="Лорбуков пока нет"
      hint="Лорбук — это база знаний о вашем мире: места, фракции, предметы, правила и факты. Нужные записи автоматически отправляются модели, когда в чате упоминается их тема.">
      <div class="row empty-actions" style="margin-top: 12px; gap: 8px">
        <button class="primary" onClick=${create}><${Icon} name="plus" /> Создать лорбук</button>
        <button onClick=${() => fileInput.current.click()}><${Icon} name="file-up" /> Импортировать</button>
      </div>
    </${EmptyNote}>`}
    ${open && books && books.length > 0 && html`<${GroupedItems} kind="lorebook" items=${books} idOf=${(b) => b.id}
      labelOf=${(b) => b.name} onError=${onError}
      onPress=${(b, el, tools) => openMenu(el, [{ icon: "book-open", label: "Открыть", onClick: () => setEditing(b.id) }, ...bookActions(b, tools)])}
      renderRow=${(b, tools) => html`<li key=${b.id}>
        <button class="item book-item" title=${b.name} onClick=${() => setEditing(b.id)}>
          <span class="book-line"><span class="book-name">${b.name}</span><span class="muted count">${b.blocks}</span></span>
          <span class="muted book-where">${whereOf(b)}</span></button>
        <${MenuButton} label=${"Действия с лорбуком " + b.name} items=${() => bookActions(b, tools)} />
      </li>`} />`}
    ${editing && html`<${LorebookEditor} bookId=${editing} settings=${settings} chatId=${chatId} onChanged=${reload}
      connected=${editingBook ? whereOf(editingBook) : ""}
      onClose=${() => { setEditing(null); reload(); }} onError=${onError} />`}
  </section>`;
}

export function LorebookSettings({ settings = {}, onChanged, onError }) {
  const [values, setValues] = useState(null);
  const [fieldRev, setFieldRev] = useState(0); // bumps when the server refuses: the fields show the real numbers again
  // Depth and sensitivity of the search are shared with the character bubbles (settings "retrieval").
  const retrieval = { scan_messages: 3, budget_tokens: 2000, threshold: 0.55, ...(settings.retrieval || {}) };
  const [search, setSearch] = useState(retrieval);
  // Every save sends the whole set, so it starts from the newest values, not from this render's: two quick changes
  // (a switch, then a field) must not undo each other.
  const latest = useRef(null);
  useEffect(() => {
    api.get("/lorebooks").then((d) => { latest.current = d.settings; setValues(d.settings); })
      .catch((e) => onError(e.message));
  }, []);
  const save = async (key, raw) => {
    // numbers come from the text fields; switches and the book order are saved as they are
    const value = typeof raw === "string" && key !== "strategy" ? (raw === "" ? 0 : Number(raw)) : raw;
    const before = latest.current[key];
    latest.current = { ...latest.current, [key]: value };
    setValues(latest.current);
    try {
      await api.put("/settings", { lorebooks: latest.current });
      notify("Сохранено", "ok");
      onChanged();
    } catch (e) {
      latest.current = { ...latest.current, [key]: before };
      setValues(latest.current);
      setFieldRev((r) => r + 1);
      onError(e.message);
    }
  };
  const saveSearch = async (key, value) => {
    try {
      const saved = await api.put("/settings", { retrieval: { ...search, [key]: value } });
      setSearch({ ...search, ...saved.retrieval });
      notify("Сохранено", "ok");
      onChanged();
    } catch (e) { setFieldRev((r) => r + 1); onError(e.message); }
  };
  const clamp = (raw, max) => {
    const digits = raw.replace(/\D+/g, "").slice(0, String(max).length);
    return digits === "" ? "" : String(Math.min(max, Number(digits)));
  };
  const field = (key, label, hint, max) => html`<label class="stack">${label}
    <input key=${key + fieldRev} class="num" inputmode="numeric" pattern="[0-9]*" value=${String(values[key])}
      onChange=${(e) => save(key, clamp(e.target.value, max))} />
    <span class="hint">${hint}</span></label>`;
  return html`<div class="stack lore-settings" data-slot="lorebook-settings">
    <section class="settings-section stack">
      <h2>Общие лорбуки</h2>
      <${BookPicker} scope="global" title="Включены во всех чатах" onError=${onError}
        hint="Отмеченные книги будут работать в любом чате. Лорбуки для одного чата включаются в его окне «Участники», а для одного персонажа — в его карточке." />
    </section>

    ${values && html`
    <section class="settings-section stack">
      <h2>Сколько памяти можно потратить на лорбуки</h2>
      <p class="hint">Во вкладке «Подключения» задаётся общий размер памяти чата (размер контекста). Здесь вы задаёте, какую часть этой памяти могут занимать лорбуки, чтобы они не вытеснили саму переписку.</p>
      <div class="param-grid">
        ${field("budget_tokens", "Лимит в токенах", "Сколько максимум слов-токенов можно отдать под лорбуки. Работает, если доля ниже равна 0 или общий размер памяти модели не указан.", 1000000)}
        ${field("budget_percent", "Или доля от общей памяти модели, %", "Какую часть общего контекста из вкладки «Подключения» выделить под лорбуки (обычно 20–25%). Если 0 — действует фиксированный лимит в токенах.", 100)}
      </div>
      <p class="hint">Если сработавших записей слишком много и все не помещаются в этот лимит, первыми убираются менее важные записи из нижней части книги. Записи с отметкой «не считать в лимите» добавляются всегда. Посмотреть, что именно попало в запрос, можно кнопкой 👁 у ответа.</p>
    </section>

    <section class="settings-section stack">
      <h2>Как программа находит нужные записи</h2>
      <div class="param-grid">
        ${field("scan_messages", "Сколько последних сообщений проверять", "В скольких последних репликах чата искать ключевые слова. Например, 2–4 — проверяет только недавнее, 0 — включает только постоянные записи.", 1000)}
        <label class="stack">Насколько точно должен совпадать смысл
          <input key=${"thr" + fieldRev} class="num" type="number" min="0" max="1" step="0.05" value=${search.threshold}
            onChange=${(e) => saveSearch("threshold", Math.min(1, Math.max(0, Number(e.target.value) || 0)))} />
          <span class="hint">Число от 0 до 1 для умного поиска по смыслу: чем оно больше, тем точнее запись должна подходить к теме разговора. Эта настройка общая с карточками персонажей.</span></label>
        ${field("recursion", "Глубина цепочки связей", "Если одна запись упоминает тему из другой записи, программа может подтянуть и её — это число задаёт, сколько таких шагов подряд разрешено. 0 — не искать по цепочке.", 10)}
      </div>

      <label class="check" data-slot="lorebook-names">
        <input type="checkbox" checked=${values.include_names} onChange=${(e) => save("include_names", e.target.checked)} />
        <span>Учитывать имена говорящих при поиске</span></label>
      <p class="hint">Программа проверяет и имя автора сообщения. Если в книге есть ключ «Аня», он сработает, как только Аня заговорит — даже если её имя не написано внутри реплики.</p>

      <label class="check" data-slot="lorebook-scan-notes">
        <input type="checkbox" checked=${values.scan_notes} onChange=${(e) => save("scan_notes", e.target.checked)} />
        <span>Искать ключевые слова также в заметках автора</span></label>
      <p class="hint">Включает нужные записи из лорбука не только по тексту сообщений, но и по словам, встреченным в активных заметках автора.</p>

      <label class="check" data-slot="lorebook-whole-words">
        <input type="checkbox" checked=${values.whole_words} onChange=${(e) => save("whole_words", e.target.checked)} />
        <span>Искать английские ключевые слова только целиком</span></label>
      <p class="hint">Полезно для импортных книг на английском: ключ «cat» не сработает случайно внутри слова «catch». Для русских слов поиск по корню сохраняется.</p>

      <h3>В каком порядке добавлять записи</h3>
      <ol class="hint lore-order">
        <li>Лорбуки этого чата.</li>
        <li>Лорбуки вашего персонажа.</li>
        <li>${STRATEGY_LINES[values.strategy] || STRATEGY_LINES.character_first}</li>
      </ol>
      <label class="stack" data-slot="lorebook-strategy">Какие лорбуки важнее при нехватке места
        <${Select} value=${values.strategy} onChange=${(e) => save("strategy", e.target.value)}>
          <option value="character_first">Сначала лорбуки персонажей</option>
          <option value="global_first">Сначала общие лорбуки</option>
          <option value="evenly">Поровну: решает важность каждой записи</option>
        </${Select}>
        <span class="hint">Когда память под лорбуки заканчивается, первыми не помещаются записи из книг в конце очереди.</span></label>
    </section>

    <details class="settings-details lore-fold" data-slot="lorebook-more">
      <summary>Дополнительные правила отбора</summary>
      <div class="stack" style="margin-top: 8px;">
        <div class="param-grid">
          ${field("budget_cap", "Жёсткий потолок памяти, токенов", "Даже если задана доля в процентах и модель с очень большим окном памяти, лорбуки не займут больше этого числа токенов. 0 — без ограничения.", 1000000)}
          ${field("min_activations", "Минимум записей за ход", "Если в последних сообщениях почти ничего не нашлось, программа посмотрит чуть дальше вглубь переписки, пока не наберёт столько записей. 0 — отключено.", 100)}
          ${field("min_depth_max", "Насколько глубоко искать недостающие записи", "Сколько старых сообщений можно просмотреть, пытаясь набрать минимум записей выше. 0 — проверять до самого начала чата.", 1000)}
        </div>
        <label class="check" data-slot="lorebook-scoring">
          <input type="checkbox" checked=${values.group_scoring} onChange=${(e) => save("group_scoring", e.target.checked)} />
          <span>Выбирать самую подходящую запись из группы по числу совпадений</span></label>
        <p class="hint">Если несколько записей объединены в одну группу выбора, в чат попадёт та, у которой в переписке встретилось больше ключевых слов, а не случайная.</p>
      </div>
    </details>`}
  </div>`;
}

const STRATEGY_LINES = {
  character_first: "Лорбуки персонажей чата, затем общие (включённые везде).",
  global_first: "Общие лорбуки (включённые везде), затем лорбуки персонажей чата.",
  evenly: "Лорбуки персонажей и общие вместе: выбираются самые важные записи.",
};
