// Settings tab «Инструкции» (stage 10б): skills the assistant reads for a kind of work, and the
// programmer's guides. Built-in, plugin and programmer ones are read-only: «Дублировать» makes your own,
// and a duplicate of a built-in one replaces it for the assistant. Each can be switched off. The text is
// English (models follow it best). A skill opened from the assistant's «Инструкция» line is remembered in
// localStorage "tavern.skill" and shown here first. The programmer's guides are folded (closed by default).
import { Select } from "./Select.js";
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.mjs";
import { api } from "../core/api.js";
import { notify } from "../core/notify.js";
import { getChoice, setChoice } from "../core/choice.js";
import { Icon, IconButton } from "./Icon.js";
import { ask } from "./Dialogs.js";
import { Pending, EmptyNote, useLoad } from "./State.js";

export const OPEN_SKILL_KEY = "tavern.skill";
const GROUPS = [["builtin", "Встроенные"], ["own", "Ваши"], ["imported", "Загруженные"], ["plugin", "Из дополнений"],
  ["dev", "Для программиста"]];
// Imported ones (a file or a link) are someone else's text: they get their own group and show their source.
const groupOf = (s) => (s.source === "own" && /^(url|file):/.test(s.origin || "") ? "imported" : s.source);
const originLabel = (o) => (o === "assistant" ? "Написана помощником" : o.startsWith("url:") ? `Загружена по ссылке: ${o.slice(4)}`
  : o.startsWith("file:") ? `Загружена из файла: ${o.slice(5)}` : "");
const AUDIENCE = { assistant: "помощник", programmer: "программист", both: "помощник и программист" };
const BUILTIN_HINTS = {
  characters: "Создаёт карточку персонажа, дорабатывает готовую или делит её на пузыри.",
  "lorebook-work": "Разбирает готовый лорбук по записям: правит, связывает и выделяет персонажей.",
  lorebooks: "Создаёт с нуля новый лорбук — мир, город или правила для ролевой игры.",
  regex: "Пишет, проверяет и объясняет правила очистки и оформления текста ответов.",
  "theme-scripts": "Помогает писать эффекты для тем: кнопки, анимации и реакции на сообщения.",
  unslop: "Улучшает внешний вид интерфейса: убирает визуальный шум и выравнивает цвета.",
};

function wanted() {
  try { const id = localStorage.getItem(OPEN_SKILL_KEY); localStorage.removeItem(OPEN_SKILL_KEY); return id; } catch { return null; }
}

export function Skills({ onError }) {
  const loaded = useLoad(() => api.get("/skills").then((d) => d.skills), []);
  const list = loaded.data || [];
  const [openId, setOpenIdRaw] = useState(() => wanted() || getChoice("skill"));
  const setOpenId = (id) => { setOpenIdRaw(id); setChoice("skill", id); };
  const [skill, setSkill] = useState(null);
  const [draft, setDraft] = useState(null);
  const [link, setLink] = useState("");
  const [notes, setNotes] = useState([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const fileInput = useRef(null);
  const viewRef = useRef(null);

  const reload = () => loaded.reload();
  const remembered = useRef(getChoice("skill")); // a remembered skill may be gone: then no error, just no selection
  useEffect(() => {
    if (!openId) { setSkill(null); setDraft(null); return; }
    api.get(`/skills/${encodeURIComponent(openId)}`).then((s) => {
      setSkill(s);
      setDraft(s.readonly ? null : { ...s });
      if (viewRef.current) viewRef.current.scrollTop = 0;
    })
      .catch((e) => { if (remembered.current !== openId) onError(e.message); setOpenId(null); });
  }, [openId]);

  const changed = Boolean(draft && skill && ["name", "title", "description", "body", "audience"].some((k) => draft[k] !== skill[k]));
  // Leaving a skill with unsaved edits asks first.
  const discardOk = async () => !changed || ask("Выбросить несохранённые правки?", { ok: "Выбросить", danger: true });
  const pick = async (id) => {
    if (id === openId) return;
    if (await discardOk()) setOpenId(id);
  };

  const act = async (fn) => { try { await fn(); } catch (e) { onError(e.message); } };
  const copy = () => act(async () => {
    if (!(await discardOk())) return;
    const made = await api.post("/skills", { from: skill.id });
    await reload();
    setOpenId(made.id);
  });
  const create = () => act(async () => {
    if (!(await discardOk())) return;
    const taken = new Set(list.map((s) => s.name));
    let name = "my-skill";
    for (let n = 2; taken.has(name); n += 1) name = `my-skill-${n}`;
    const made = await api.post("/skills", { name, title: "Новая инструкция", body: "" });
    await reload();
    setOpenId(made.id);
  });
  // A SKILL.md from a file or a link (the same kind Claude Code uses). Text only: nothing in it runs; files it
  // mentions are not carried over, and the notes say what could not be.
  const imported = async (body) => {
    setBusy(true);
    try {
      const made = await api.post("/skills/import", body);
      setNotes(made.notes || []);
      await reload();
      setOpenId(made.skill.id);
      notify("Инструкция добавлена", "ok");
    } finally { setBusy(false); }
  };
  const fromLink = () => act(async () => {
    if (!link.trim() || !(await discardOk())) return;
    await imported({ url: link.trim() });
    setLink("");
  });
  const fromFile = (e) => act(async () => {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file || !(await discardOk())) return;
    const text = await file.text();
    // No `accept` on the picker (Android greys out .md), so a wrong file is caught here.
    if (text.includes("\u0000")) throw new Error("Это не текстовый файл: нужна инструкция в формате .md (SKILL.md)");
    await imported({ text, filename: file.name });
  });
  const save = () => act(async () => {
    const { name, title, description, body, audience } = draft;
    const saved = await api.put(`/skills/${skill.id}`, { name, title, description, body, audience });
    setSkill({ ...skill, ...saved });
    await reload();
    notify("Сохранено", "ok");
  });
  const toggle = (s) => act(async () => {
    await api.put(`/skills/${encodeURIComponent(s.id)}`, { enabled: !s.enabled });
    await reload();
    if (skill && skill.id === s.id) setSkill({ ...skill, enabled: !s.enabled });
  });
  const remove = () => act(async () => {
    if (!(await ask(`Удалить инструкцию «${skill.title}»? ${skill.based_on ? "Помощник снова будет использовать встроенную версию." : "Помощник больше не сможет выбирать эту инструкцию при решении задач."}`, { ok: "Удалить", danger: true, skip: "skill" }))) return;
    await api.del(`/skills/${skill.id}`);
    setOpenId(null);
    await reload();
  });

  const status = (s) => (s.replaced ? "заменена вашим дубликатом" : !s.enabled ? "выключена"
    : !s.used ? "только для программиста" : "");

  const q = searchQuery.trim().toLowerCase();
  const filteredList = list.filter((s) => !q || s.title.toLowerCase().includes(q) || s.name.toLowerCase().includes(q) || (s.description && s.description.toLowerCase().includes(q)));

  const item = (s) => {
    const desc = BUILTIN_HINTS[s.name] || (s.source === "builtin" || s.source === "dev" ? "" : s.description);
    const badge = status(s);
    return html`<div key=${s.id} class=${"skills-item" + (s.id === openId ? " open" : "") + (s.used ? "" : " off")}>
      <label class="check-tap"><input type="checkbox" checked=${s.enabled} aria-label=${"Включить: " + s.title}
        onChange=${() => toggle(s)} /></label>
      <button type="button" class="skills-item-btn" aria-current=${s.id === openId ? "true" : undefined}
        aria-label=${"Выбрать инструкцию " + s.title}
        onClick=${() => pick(s.id)}>
        <span class="skills-item-title">${s.title}</span>
        ${desc && html`<span class="skills-item-desc">${desc}</span>`}
        ${badge && html`<small class="muted">${badge}</small>`}
      </button>
    </div>`;
  };

  return html`<div class=${"skills" + (!skill ? " skills-empty" : "")} data-slot="skills">
    <div class="skills-list" data-slot="skills-list">
      <p class="hint">Подсказки, по которым помощник решает задачи. Галочка слева включает инструкцию; нажмите на название, чтобы прочитать или отредактировать.</p>
      ${list.length >= 4 && html`
        <div class="settings-filter-bar" role="search">
          <input type="search" placeholder="Быстрый поиск инструкции..." value=${searchQuery}
            onInput=${(e) => setSearchQuery(e.target.value)} aria-label="Поиск по инструкциям" />
        </div>`}
      <button type="button" onClick=${create}><${Icon} name="plus" /> Новая инструкция</button>
      <div class="skills-import" data-slot="skills-import">
        <input value=${link} placeholder="Ссылка на файл инструкции" aria-label="Ссылка на файл инструкции"
          onInput=${(e) => setLink(e.target.value)} onKeyDown=${(e) => { if (e.key === "Enter") fromLink(); }} />
        <div class="row">
          <button type="button" disabled=${busy || !link.trim()} onClick=${fromLink}><${Icon} name="download" /> Загрузить по ссылке</button>
          <button type="button" onClick=${() => fileInput.current && fileInput.current.click()} disabled=${busy}><${Icon} name="upload" /> Загрузить из файла</button>
        </div>
        <input ref=${fileInput} type="file" hidden onChange=${fromFile} />
        <p class="hint">Можно добавить готовую инструкцию текстом по ссылке или с устройства. Загружается только текст — никакие программы и скрипты из файла не запускаются.</p>
        ${notes.length > 0 && html`<ul class="skills-notes" role="status" aria-live="polite">${notes.map((n, i) => html`<li key=${i}>${n}</li>`)}</ul>`}
      </div>
      ${!loaded.data && html`<${Pending} error=${loaded.error} onRetry=${loaded.reload} />`}
      ${loaded.data && list.length === 0 && html`<${EmptyNote} icon="book-open" title="Инструкций пока нет"
        hint="Создайте свою или выберите встроенную."><//>`}
      ${loaded.data && list.length > 0 && filteredList.length === 0 && html`<${EmptyNote} icon="search" title="Ничего не найдено"
        hint="Попробуйте изменить поисковый запрос.">
        <div class="empty-actions">
          <button class="empty-btn" onClick=${() => setSearchQuery("")}>Сбросить поиск</button>
        </div>
      </${EmptyNote}>`}
      ${GROUPS.map(([source, label]) => {
        const items = filteredList.filter((s) => groupOf(s) === source);
        if (!items.length) return null;
        if (source === "dev") {
          return html`<details key=${source} class="skills-group skills-dev" open=${skill?.source === "dev" || undefined}>
            <summary>${label} (${items.length})</summary>
            ${items.map(item)}
          </details>`;
        }
        return html`<div key=${source} class="skills-group">
          <strong>${label}</strong>
          ${items.map(item)}
        </div>`;
      })}
    </div>
    ${skill && html`<div class="skills-view" data-slot="skills-view" ref=${viewRef}>
      <div class="row">
        <h3>${skill.title}</h3>
        <span class="muted">${skill.name} · для: ${AUDIENCE[skill.audience] || skill.audience}${skill.plugin ? ` · дополнение ${skill.plugin}` : ""}</span>
        <span class="spacer"></span>
        <${IconButton} icon="x" label="Закрыть инструкцию" onClick=${async () => { if (await discardOk()) setOpenId(null); }} />
      </div>
      ${originLabel(skill.origin || "") && html`<p class="muted">${originLabel(skill.origin)}</p>`}
      ${/^(url|file):/.test(skill.origin || "") && html`<p class="hint">Это чужой текст: он подсказывает помощнику, как работать, но не
        даёт ему новых инструментов и не открывает закрытое (ключи, установка дополнений, разрешение скриптов остаются за вами).
        Не доверяете источнику — выключите галочкой слева.</p>`}
      ${skill.readonly ? html`
        <p>${skill.description}</p>
        <div class="row">
          <button onClick=${copy}><${Icon} name="copy" /> Дублировать</button>
          <span class="muted">${skill.source === "builtin"
            ? "Дубликат заменит встроенную для помощника; править можно только дубликат."
            : "Только для чтения; дубликат станет вашей инструкцией."}</span>
        </div>
        <pre class="skills-text">${skill.body}</pre>` : html`
        <label class="stack">Название<input value=${draft.title} onInput=${(e) => setDraft({ ...draft, title: e.target.value })} /></label>
        <label class="stack">Имя (латиницей)<input value=${draft.name} onInput=${(e) => setDraft({ ...draft, name: e.target.value })} /></label>
        <label class="stack">Когда брать
          <input value=${draft.description} onInput=${(e) => setDraft({ ...draft, description: e.target.value })} />
          <span class="hint">По этой строке помощник выбирает инструкцию; лучше по-английски.</span></label>
        <label class="stack">Для кого<${Select} value=${draft.audience} onChange=${(e) => setDraft({ ...draft, audience: e.target.value })}>
          ${Object.entries(AUDIENCE).map(([id, label]) => html`<option key=${id} value=${id}>${label}</option>`)}
        </${Select}></label>
        ${skill.based_on && html`<p class="muted">Дубликат встроенной «${skill.based_on}»: пока включена, помощник читает её вместо встроенной.</p>`}
        <label class="stack">Текст
          <textarea class="skills-text" rows="18" value=${draft.body} onInput=${(e) => setDraft({ ...draft, body: e.target.value })}></textarea>
          <span class="hint">Разделы «## Plan» и «## Write» читают только планировщик и писатель; строки «- …» под «## Check» — проверки для критика.</span></label>
        <div class="row">
          <button type="button" class="primary" disabled=${!changed} onClick=${save}>Сохранить</button>
          <button type="button" onClick=${copy}><${Icon} name="copy" /> Дублировать</button>
          <button type="button" class="danger-text" onClick=${remove}><${Icon} name="trash-2" /> Удалить</button>
          ${changed && html`<span class="muted">Есть несохранённые изменения</span>`}
        </div>`}
    </div>`}
  </div>`;
}
