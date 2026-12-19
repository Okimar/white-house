// The assistant over the chat (stage 8б, engine of 10а): a window that floats over the app, dragged by
// its header (full width on a phone), folded to a strip. Conversations are a list like chats;
// what the assistant changed is shown as action lines with "Отменить" (that one and every later one);
// deleting waits for "Разрешить". Big work comes as cards: questions with ready answers, a plan that
// waits for «Начать» and ticks its items off as they are done, progress lines, the critic's remarks and
// the report. Writing while it works adds to the plan. The «Настройки» item of the header menu holds
// its model, the model of each role, the critic, how much of the work to show, its limits and
// «Что я о вас знаю». The saved position is clamped to the screen whenever it is applied.
import { Select } from "./Select.js";
import { Suggest } from "./Suggest.js";
import { html, useState, useEffect, useLayoutEffect, useRef } from "../vendor/preact-htm.mjs";
import { api, followRun } from "../core/api.js";
import { money } from "../core/spending.js";
import { notify } from "../core/notify.js";
import { copyText } from "../core/clipboard.js";
import { renderMarkdown } from "../core/markdown.js";
import { useDictation } from "../core/stt.js";
import { Icon, IconButton } from "./Icon.js";
import { ask, askText } from "./Dialogs.js";
import { MenuButton, openMenu } from "./Menu.js";
import { Pending, EmptyNote } from "./State.js";
import { OPEN_SKILL_KEY } from "./Skills.js";
import { useEscape } from "../core/keys.js";
import { usePluginUi } from "../core/plugins.js";

const POS_KEY = "tavern.assistant.pos";
const CHAT_KEY = "tavern.assistant.chat";
const WIDE_KEY = "tavern.assistant.wide";
const ROLE_LABELS = [
  ["planner", "Думает и планирует", "вопросы и план"],
  ["writer", "Пишет", "делает пункты плана"],
  ["critic", "Критик", "проверяет результат"],
  ["small", "Мелкая работа", "вносит ваши слова в план, пишет итог"],
];
const SHOWN_STEP = 40; // conversations drawn at once: hundreds stay quick
const TEXT_LIMIT = "200 КБ"; // services/assistant_files.MAX_TEXT_BYTES
const MAX_FILES = 6; // services/assistant_files.MAX_ATTACHMENTS
const PHASES = { questions: "Готовит вопросы…", plan: "Составляет план…", critic: "Критик читает…", report: "Пишет итог…" };

function stored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function store(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private mode: not remembered */ }
}

// "5 мин назад", "вчера", "3 ноя": when the conversation was last touched.
function ago(iso) {
  const then = Date.parse(iso);
  if (!then) return "";
  const minutes = Math.round((Date.now() - then) / 60000);
  if (minutes < 1) return "только что";
  if (minutes < 60) return `${minutes} мин назад`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} ч назад`;
  const days = Math.round(hours / 24);
  if (days === 1) return "вчера";
  if (days < 7) return `${days} дн. назад`;
  return new Date(then).toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
}

// The list of conversations: newest first, a search by name, a row per conversation with its time, the
// «работает» mark, rename and delete. Only the first rows are drawn; «Показать ещё» adds more.
function ConversationList({ chats, current, onPick, onNew, onRename, onDelete, onImport, onBack }) {
  const [query, setQuery] = useState("");
  const [shown, setShown] = useState(SHOWN_STEP);
  const searchInput = useRef(null);
  useEffect(() => { searchInput.current?.focus(); }, []);
  const needle = query.trim().toLowerCase();
  const found = needle ? chats.filter((c) => (c.title || "Без названия").toLowerCase().includes(needle)) : chats;
  const sorted = [...found].sort((a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0));
  return html`<div class="assistant-convs" data-slot="assistant-convs" role="region" aria-label="Список бесед">
    <div class="assistant-subhead">
      <button type="button" class="assistant-back-btn" onClick=${onBack}><${Icon} name="chevron-left" /> К беседе</button>
      <strong>Беседы (${chats.length})</strong>
      <span class="spacer"></span>
      <button type="button" class="primary" onClick=${onNew}><${Icon} name="plus" /> Новая</button>
    </div>
    <div class="assistant-convs-top">
      <input ref=${searchInput} type="search" value=${query} placeholder="Найти беседу…" aria-label="Найти беседу"
        onInput=${(e) => { setQuery(e.target.value); setShown(SHOWN_STEP); }} />
    </div>
    <div class="assistant-conv-rows" role="list" aria-label="Беседы помощника">
      ${sorted.slice(0, shown).map((c) => html`<div key=${c.id} role="listitem"
          class=${"assistant-conv" + (c.id === current ? " current" : "")} data-slot="assistant-conv"
          aria-current=${c.id === current ? "true" : "false"}>
        <button type="button" class="assistant-conv-open" onClick=${() => onPick(c.id)}
          aria-label=${(c.title || "Без названия") + (c.running ? " (работает)" : "")}>
          <span class="assistant-conv-title">${c.running ? html`<span class="assistant-running" title="Работает">● работает: </span>` : ""}${c.title || "Без названия"}</span>
          <small class="muted">${ago(c.updated_at)}${c.imported ? " · из файла" : ""}</small>
        </button>
        <${IconButton} icon="pencil" label="Переименовать беседу" onClick=${() => onRename(c)} />
        <${IconButton} icon="trash-2" label="Удалить беседу" disabled=${c.running} onClick=${() => onDelete(c)} />
      </div>`)}
      ${sorted.length > shown && html`<button type="button" class="link assistant-conv-more" onClick=${() => setShown(shown + SHOWN_STEP)}>Показать ещё (${sorted.length - shown})</button>`}
      ${sorted.length === 0 && html`<div class="assistant-conv-empty muted" role="status">
        <p>${needle ? "По этому запросу ничего не нашлось." : "У вас пока нет бесед с помощником."}</p>
        <p class="hint">${needle ? "Попробуйте другое слово или очистите строку поиска." : "Нажмите «Новая», чтобы начать диалог или дать задачу."}</p>
        ${needle && html`<button type="button" class="link assistant-conv-clear" onClick=${() => { setQuery(""); setShown(SHOWN_STEP); }}>Очистить поиск</button>`}
      </div>`}
    </div>
    <button type="button" class="link assistant-conv-import" onClick=${onImport}><${Icon} name="file-up" /> Загрузить беседу из файла</button>
  </div>`;
}

// Pictures of the image library to attach to a request.
function LibraryPicker({ taken, onPick, onClose, onError }) {
  const [assets, setAssets] = useState(null);
  useEffect(() => { api.get("/assets").then((r) => setAssets(r.assets)).catch((e) => { onError(e.message); onClose(); }); }, []);
  return html`<div class="assistant-library" data-slot="assistant-library" role="dialog" aria-modal="true" aria-label="Картинки из библиотеки">
    <div class="row"><strong>Картинки из библиотеки</strong><span class="spacer"></span>
      <${IconButton} icon="x" label="Закрыть выбор картинок" onClick=${onClose} /></div>
    ${assets === null ? html`<p class="muted" role="status">Загрузка…</p>`
      : assets.length === 0 ? html`<div class="assistant-lib-empty muted" role="status">
          <p>В библиотеке пока нет картинок.</p>
          <p class="hint">Их можно загрузить в Настройки → Картинки, либо прикрепить файл прямо с устройства скрепкой.</p>
        </div>`
      : html`<div class="assistant-library-grid" role="list" aria-label="Картинки">${assets.filter((a) => !a.name.toLowerCase().endsWith(".svg")).map((a) => html`
        <button key=${a.name} type="button" disabled=${taken.includes(a.name)} title=${a.name} aria-label=${"Выбрать картинку " + a.name}
          onClick=${() => onPick(a.name)}><img src=${"/assets/" + encodeURIComponent(a.name)} alt="" loading="lazy" /></button>`)}</div>`}
  </div>`;
}

function Memory({ memory, onChange, onError }) {
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false);
  const add = async (e) => {
    e.preventDefault();
    if (!text.trim() || saving) return;
    setSaving(true);
    try {
      await api.post("/assistant/memory", { text: text.trim() });
      setText("");
      onChange();
      notify("Запись добавлена в память", "info");
    } catch (err) {
      onError(err.message);
    } finally {
      setSaving(false);
    }
  };
  const edit = async (fact, value) => {
    if (value.trim() === fact.text) return;
    try {
      if (!value.trim()) {
        if (!await ask(`Забыть запись «${fact.text}»?`, { ok: "Забыть", danger: true })) return false;
        await api.del(`/assistant/memory/${fact.id}`);
        notify("Запись удалена из памяти", "info");
      } else {
        await api.put(`/assistant/memory/${fact.id}`, { text: value });
        notify("Запись обновлена", "info");
      }
      onChange();
    } catch (err) { onError(err.message); }
    return true;
  };
  const forget = async (fact) => {
    try {
      await api.del(`/assistant/memory/${fact.id}`);
      onChange();
      notify("Запись удалена из памяти", "info");
    } catch (e) {
      onError(e.message);
    }
  };
  return html`<div class="assistant-memory" data-slot="assistant-memory">
    <strong>Что я о вас знаю</strong>
    <p class="hint">Это видит помощник в любой работе. Он сам записывает сюда ваши вкусы и предпочтения; вы можете в любой момент изменить или удалить любую запись.</p>
    ${memory.length === 0 && html`<p class="muted assistant-memory-empty">Записей пока нет. Напишите ниже, о чём помощнику стоит помнить (например: ваши жанровые вкусы или правила стиля).</p>`}
    ${memory.map((fact) => html`<div class="row" key=${fact.id}>
      <input value=${fact.text} aria-label="Запись памяти" onChange=${async (e) => { const input = e.target; if (await edit(fact, input.value) === false) input.value = fact.text; }} />
      <${IconButton} icon="trash-2" label="Забыть эту запись" onClick=${() => forget(fact)} />
    </div>`)}
    <form class="row" onSubmit=${add}>
      <input value=${text} placeholder="Например: люблю мрачное фэнтези" aria-label="Новая запись памяти" onInput=${(e) => setText(e.target.value)} />
      <${IconButton} type="submit" icon=${saving ? "loader-circle" : "plus"} label="Добавить запись в память" disabled=${!text.trim() || saving} />
    </form>
  </div>`;
}

function AssistantSettings({ overview, onSaved, onMemory, onOpenSkills, onBack, onError }) {
  const s = overview.settings;
  const cur = overview.money.currency.code || "$";
  const [models, setModels] = useState([]);
  const [customText, setCustomText] = useState(s.custom_prompt || "");
  const [savingCustom, setSavingCustom] = useState(false);
  useEffect(() => { setCustomText(s.custom_prompt || ""); }, [s.custom_prompt]);
  useEffect(() => {
    // Model names the connections offer, as hints for the roles' model fields.
    const ids = overview.sources.filter((o) => o.id.startsWith("connection:")).map((o) => o.id.slice(11));
    Promise.all(ids.map((id) => api.get(`/connections/${id}/models`).then((r) => r.models).catch(() => [])))
      .then((lists) => setModels([...new Set(lists.flat().map((m) => (typeof m === "string" ? m : m.id)))].sort()));
  }, []);
  const save = async (changes) => {
    try { onSaved(await api.put("/assistant/settings", { ...s, ...changes })); } catch (e) { onError(e.message); }
  };
  const saveCustomPrompt = async () => {
    setSavingCustom(true);
    try {
      onSaved(await api.put("/assistant/settings", { ...s, custom_prompt: customText }));
      notify("Постоянная инъекция сохранена", "ok");
    } catch (e) {
      onError(e.message);
    } finally {
      setSavingCustom(false);
    }
  };
  const customDirty = customText.trim() !== (s.custom_prompt || "").trim();
  const number = (key) => (e) => { const v = Number(e.target.value); if (v !== s[key] && v >= 0) save({ [key]: v }); };
  const role = (name, changes) => save({ roles: { ...s.roles, [name]: { ...s.roles[name], ...changes } } });
  return html`<div class="assistant-settings" data-slot="assistant-settings" role="region" aria-label="Настройки помощника">
    <div class="assistant-subhead">
      <button type="button" class="assistant-back-btn" onClick=${onBack}><${Icon} name="chevron-left" /> К беседе</button>
      <strong>Настройки помощника</strong>
      <span class="spacer"></span>
      <button type="button" class="link assistant-skills-link" onClick=${() => onOpenSkills(null)}>
        <${Icon} name="book-open" /> Инструкции
      </button>
    </div>

    <div class="assistant-settings-scroll">
      <section class="assistant-set-card">
        <h4 class="assistant-set-title">Модель и роли</h4>
        <label class="assistant-field">
          <span>Основная модель помощника</span>
          <${Select} value=${s.source} onChange=${(e) => save({ source: e.target.value })}>
            ${overview.sources.map((o) => html`<option key=${o.id} value=${o.id}>${o.label}</option>`)}
          </${Select}>
        </label>
        <details class="assistant-set-details">
          <summary>Отдельные модели для большой работы</summary>
          <p class="hint">Оставьте пустым — будет использоваться основная модель помощника.</p>
          ${ROLE_LABELS.map(([name, label, hint]) => html`<div class="assistant-role" key=${name}>
            <span><strong>${label}</strong> <small class="muted">— ${hint}</small></span>
            <${Select} aria-label=${label + ": подключение"} value=${s.roles[name].source}
              onChange=${(e) => role(name, { source: e.target.value })}>
              ${overview.sources.map((o) => html`<option key=${o.id} value=${o.id}>${o.id ? o.label : "Как у помощника"}</option>`)}
            </${Select}>
            <${Suggest} options=${models} aria-label=${label + ": модель"} placeholder="как у подключения"
              value=${s.roles[name].model} onChange=${(e) => role(name, { model: e.target.value.trim() })} />
          </div>`)}
        </details>
      </section>

      <section class="assistant-set-card">
        <h4 class="assistant-set-title">Постоянная инъекция</h4>
        <p class="hint">Этот текст автоматически добавляется в конец истории каждого запроса помощника — отдельно от инструкций (скиллов) и памяти предпочтений.</p>
        <textarea class="assistant-custom-prompt" data-slot="assistant-custom-prompt" rows="4"
          aria-label="Постоянный текст для помощника"
          placeholder="Например: Отвечай предельно кратко, без вступлений. Всегда используй русский язык."
          value=${customText} onInput=${(e) => setCustomText(e.target.value)}></textarea>
        <div class="row assistant-set-actions">
          <button type="button" class="primary" disabled=${!customDirty || savingCustom} onClick=${saveCustomPrompt}>
            ${savingCustom ? "Сохранение…" : "Сохранить"}
          </button>
          ${!customDirty && s.custom_prompt && html`<span class="muted">Активно (${s.custom_prompt.length} симв.)</span>`}
        </div>
      </section>

      <section class="assistant-set-card">
        <h4 class="assistant-set-title">Поведение и проверки</h4>
        <div class="assistant-set-grid">
          <label class="assistant-field">
            <span>Ход работы</span>
            <${Select} value=${s.progress} onChange=${(e) => save({ progress: e.target.value })}>
              <option value="full">Показывать всё</option>
              <option value="minimal">Только короткие строки</option>
            </${Select}>
          </label>
          <label class="assistant-field">
            <span>Шагов на просьбу</span>
            <input type="number" min="1" max="50" value=${s.max_steps} onInput=${number("max_steps")} onChange=${number("max_steps")} />
          </label>
          <label class="assistant-field">
            <span>Сообщений читать сразу</span>
            <input type="number" min="0" value=${s.read_messages} onInput=${number("read_messages")} onChange=${number("read_messages")} />
          </label>
          <label class="assistant-field">
            <span>Кругов проверки критиком</span>
            <input type="number" min="1" max="5" value=${s.critic_rounds} disabled=${!s.critic}
              onInput=${number("critic_rounds")} onChange=${number("critic_rounds")} />
          </label>
        </div>
        <p class="hint">0 в поле сообщений — читать весь чат целиком.</p>
        <label class="assistant-check">
          <input type="checkbox" checked=${s.critic} onChange=${(e) => save({ critic: e.target.checked })} />
          <span>Проверять большую работу критиком</span>
        </label>
        <label class="assistant-check assistant-auto">
          <input type="checkbox" checked=${Boolean(s.auto)} onChange=${(e) => save({ auto: e.target.checked })} />
          <span>Режим авто: не спрашивать разрешения перед действиями</span>
        </label>
        <p class="hint">В режиме авто удаление и правки идут без «Разрешить?», но «Отменить» и копии перед рискованными действиями остаются. Ключи, восстановление копий и переключение дополнений закрыты всегда.</p>
      </section>

      <section class="assistant-set-card">
        <h4 class="assistant-set-title">Интернет</h4>
        <label class="assistant-check assistant-web">
          <input type="checkbox" checked=${s.web !== false} onChange=${(e) => save({ web: e.target.checked })} />
          <span>Разрешить поиск и чтение страниц</span>
        </label>
        ${s.web !== false && html`<div class="assistant-set-grid">
          <label class="assistant-field">
            <span>Поисковик</span>
            <${Select} value=${s.web_engine || "duckduckgo"} onChange=${(e) => save({ web_engine: e.target.value })}>
              <option value="duckduckgo">DuckDuckGo (без ключа)</option>
              <option value="searxng">Свой SearXNG</option>
            </${Select}>
          </label>
          ${s.web_engine === "searxng" && html`<label class="assistant-field">
            <span>Адрес SearXNG</span>
            <input defaultValue=${s.web_url || ""} placeholder="http://192.168.1.5:8080"
              onChange=${(e) => save({ web_url: e.target.value.trim() })} />
          </label>`}
        </div>`}
        <p class="hint">Наружу уходят только слова поиска и адреса страниц. Локальная сеть закрыта.</p>
      </section>

      <section class="assistant-set-card">
        <h4 class="assistant-set-title">Бюджет</h4>
        <div class="assistant-set-grid">
          <label class="assistant-field">
            <span>Лимит в день, ${cur}</span>
            <input type="number" min="0" step="any" value=${s.day} onInput=${number("day")} onChange=${number("day")} />
          </label>
          <label class="assistant-field">
            <span>Лимит в месяц, ${cur}</span>
            <input type="number" min="0" step="any" value=${s.month} onInput=${number("month")} onChange=${number("month")} />
          </label>
        </div>
        <p class="hint">${`Сегодня: ${money(overview.spent?.day?.cost || 0, overview.money)} (${overview.spent?.day?.requests || 0} запр.) · ` +
          `Месяц: ${money(overview.spent?.month?.cost || 0, overview.money)}. 0 — без лимита.`}</p>
      </section>

      <section class="assistant-set-card">
        <${Memory} memory=${overview.memory || []} onChange=${onMemory} onError=${onError} />
      </section>
    </div>
  </div>`;
}

const MARKS = { done: "check", undone: "undo-2", denied: "circle-x", failed: "x" };
const AFTER = { undone: " — отменено", denied: " — не разрешено" };

function ActionLine({ action, onUndo, undoing }) {
  return html`<div class=${"assistant-action " + action.status} data-slot="assistant-action" role="status" aria-live="polite">
    <span>${MARKS[action.status] && html`<${Icon} name=${MARKS[action.status]} /> `}${action.what}${AFTER[action.status] || ""}</span>
    ${action.status === "done" && html`<button type="button" class="link assistant-undo-btn" disabled=${undoing}
      title=${"Отменить действие: " + action.what} aria-label=${"Отменить действие: " + action.what}
      onClick=${() => onUndo(action)}>
      ${undoing ? html`<span class="state-spinner" aria-hidden="true"><${Icon} name="loader-circle" /></span> Отменяется…` : "Отменить"}
    </button>`}
  </div>`;
}

// Questions before big work: ready options and a field for your own. Nothing is chosen until you pick it
// (the suggested one is only marked): what you leave alone, the assistant decides itself.
function QuestionsCard({ message, active, onAnswer }) {
  const questions = Array.isArray(message.data?.questions) ? message.data.questions : [];
  const [picks, setPicks] = useState({});
  const [own, setOwn] = useState({});
  const [submitting, setSubmitting] = useState(false);
  const value = (q) => own[q.id]?.trim() || picks[q.id] || "";
  const answered = (q) => Boolean(value(q));
  const chosenOnes = () => Object.fromEntries(questions.filter(answered).map((q) => [q.id, value(q)]));
  const submitAnswers = async (answers) => {
    setSubmitting(true);
    try {
      await onAnswer(answers);
    } finally {
      setSubmitting(false);
    }
  };
  return html`<div class="assistant-card questions" data-slot="assistant-questions" role="region" aria-label="Вопросы перед работой">
    <p>${message.text}</p>
    ${questions.map((q) => html`<fieldset key=${q.id} disabled=${!active || submitting}>
      <legend>${q.text}</legend>
      <div class="assistant-options" role="group" aria-label=${"Варианты: " + q.text}>
        ${(q.options || []).map((option, n) => {
          const isDefault = n === (q.default || 0);
          const chosen = picks[q.id] === option && !own[q.id]?.trim();
          return html`<button type="button" key=${option} class=${(chosen ? "chosen " : "") + (isDefault ? "suggested" : "")} aria-pressed=${chosen}
            disabled=${!active || submitting}
            title=${isDefault ? "Предложено помощником" : ""} aria-label=${option + (isDefault ? " (предложено)" : "") + (chosen ? ", выбрано" : "")}
            onClick=${() => { setPicks({ ...picks, [q.id]: chosen ? "" : option }); setOwn({ ...own, [q.id]: "" }); }}>
            ${chosen ? html`<${Icon} name="check" class="chosen-icon" /> ` : ""}${option}${isDefault && !chosen ? html`<span class="suggested-dot" title="Предложено"></span>` : ""}
          </button>`;
        })}
      </div>
      <input type="text" autocomplete="off" spellcheck="false" placeholder="Свой вариант" value=${own[q.id] || ""} aria-label=${"Свой ответ на вопрос: " + q.text}
        disabled=${!active || submitting}
        onInput=${(e) => setOwn({ ...own, [q.id]: e.target.value })} />
    </fieldset>`)}
    ${active && html`<div class="row assistant-card-actions">
      <button type="button" class="primary" disabled=${!questions.every(answered) || submitting} onClick=${() => submitAnswers(chosenOnes())}>
        ${submitting ? html`<span class="state-spinner" aria-hidden="true"><${Icon} name="loader-circle" /></span> Отправка…` : "Ответить"}
      </button>
      <button type="button" disabled=${submitting} onClick=${() => submitAnswers(chosenOnes())}>
        ${submitting ? "Подождите…" : "На ваш вкус"}
      </button>
    </div>
    <p class="hint">«Ответить» — отправить выбранные варианты. «На ваш вкус» — на оставшиеся вопросы помощник ответит сам.</p>`}
  </div>`;
}

const ITEM_MARKS = { done: "check", partial: "circle-dot-dashed", todo: "circle" };
const ITEM_STATUS_RU = { done: "выполнено", partial: "частично", todo: "в очереди", now: "выполняется" };

// The plan: goal, decisions (folded) and items; the live one ticks items off as they are done.
function PlanCard({ message, task, active, running, onGo, onDrop }) {
  const live = task && task.no === message.data.task && Array.isArray(task.items); // the card may come before the task
  const items = (live ? task.items : message.data.items) || [];
  const now = live && running && task.phase === "work" ? items.find((i) => i.status === "todo")?.id : null;
  const decisions = Array.isArray(message.data.decisions) ? message.data.decisions : [];
  const [starting, setStarting] = useState(false);
  const [dropping, setDropping] = useState(false);
  const handleGo = async () => {
    setStarting(true);
    try {
      await onGo();
    } finally {
      setStarting(false);
    }
  };
  const handleDrop = async () => {
    setDropping(true);
    try {
      await onDrop();
    } finally {
      setDropping(false);
    }
  };
  return html`<div class="assistant-card plan" data-slot="assistant-plan" role="region" aria-label="План работы">
    <p>${message.text}</p>
    ${message.data.goal && html`<p><strong>${message.data.goal}</strong></p>`}
    ${decisions.length > 0 && html`<details><summary>Решения (${decisions.length})</summary>
      <ul>${decisions.map((d, i) => html`<li key=${i}>${d}</li>`)}</ul></details>`}
    <ol class="assistant-items" aria-label="Пункты плана" role="list">
      ${items.map((item) => {
        const isNow = item.id === now;
        const statusKey = isNow ? "now" : (item.status || "todo");
        const statusLabel = ITEM_STATUS_RU[statusKey] || statusKey;
        return html`<li key=${item.id} role="listitem" class=${(item.parent ? "sub " : "") + (isNow ? "now" : item.status)}
          title=${item.detail || ""} aria-label=${`${item.id}. ${item.title} — ${statusLabel}`}>
          <div class="assistant-item-row">
            <span class="mark" aria-hidden="true"><${Icon} name=${isNow ? "play" : ITEM_MARKS[item.status] || "circle"} /></span>
            <span class="assistant-item-title"><strong>${item.id}.</strong> ${item.title}</span>
          </div>
          ${item.detail && html`<div class="assistant-item-detail muted">${item.detail}</div>`}
          ${item.steps?.length > 0 && item.status !== "done" && html`<ol class="assistant-substeps" data-slot="assistant-substeps" role="list">
            ${item.steps.map((st, n) => html`<li key=${n} role="listitem" class=${st.done ? "done" : ""}>
              <${Icon} name=${st.done ? "check" : "circle"} aria-hidden="true" /> ${st.text}</li>`)}</ol>`}
        </li>`;
      })}
    </ol>
    ${active && html`<div class="row assistant-plan-actions">
      <button type="button" class="primary" disabled=${starting || dropping} onClick=${handleGo}>
        ${starting ? html`<span class="state-spinner" aria-hidden="true"><${Icon} name="loader-circle" /></span> Запуск…` : "Начать"}
      </button>
      <button type="button" disabled=${starting || dropping} onClick=${handleDrop}>
        ${dropping ? "Отмена…" : "Отменить задачу"}
      </button>
      <span class="muted">или напишите, что поменять</span>
    </div>
    <p class="hint">Помощник выполнит пункты плана по очереди. Каждое действие можно будет отменить.</p>`}
  </div>`;
}

function Line({ icon, text, detail, open }) {
  if (!detail) return html`<div class="assistant-line" data-slot="assistant-line"><${Icon} name=${icon} /> ${text}</div>`;
  return html`<details class="assistant-line" data-slot="assistant-line" open=${open}>
    <summary><${Icon} name=${icon} /> ${text}</summary><div class="assistant-detail">${detail}</div></details>`;
}

function issuesText(issues) {
  return issues.map((i, n) => `${n + 1}. ${i.where ? i.where + ": " : ""}${i.problem}${i.fix ? " → " + i.fix : ""}`).join("\n");
}

// Messages and journal lines in the order they happened (an action comes after the step that asked for it).
function timeline(messages, actions) {
  const items = [
    ...messages.map((m) => ({ key: "m" + m.id, at: m.created_at, order: m.role === "tool" ? 2 : 0, m })),
    ...actions.map((a) => ({ key: "a" + a.id, at: a.created_at, order: 1, a })),
  ];
  return items.sort((x, y) => (x.at < y.at ? -1 : x.at > y.at ? 1 : x.order - y.order));
}

// startText: {text} from «+ Новый персонаж / лорбук → Попросить помощника»: a new conversation with the request begun.
export function Assistant({ chatId, openConv, openMsg, startText, onClose, onChanged, onOpenSkills, onError }) {
  const pluginUi = usePluginUi();
  const [overview, setOverview] = useState(null);
  const [convId, setConvId] = useState(openConv || stored(CHAT_KEY, ""));
  const [data, setData] = useState(null);
  const [runId, setRunId] = useState(null);
  const [thinking, setThinking] = useState(null);
  const [text, setText] = useState("");
  const [showSettings, setShowSettings] = useState(false);
  const [folded, setFolded] = useState(false);
  const [wide, setWide] = useState(() => Boolean(stored(WIDE_KEY, false)));
  const [pos, setPos] = useState(stored(POS_KEY, null));
  const [loadError, setLoadError] = useState("");
  const [listOpen, setListOpen] = useState(false);
  const [files, setFiles] = useState([]); // attachments of the request being written
  const [uploading, setUploading] = useState(false);
  const [library, setLibrary] = useState(false);
  const [undoingId, setUndoingId] = useState(null);
  const [stopping, setStopping] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const fileInput = useRef(null);
  const importInput = useRef(null);
  const inputRef = useRef(null);
  const inputMeasurer = useRef(null);
  const stickBottom = useRef(true);
  const [, setScreen] = useState(0);
  const box = useRef(null);
  const bottom = useRef(null);
  const { recording, transcribing, toggle: toggleDictation, stop: stopDictation } = useDictation({
    onText: (clean) => setText((prev) => prev + (prev && !/[\s\n]$/.test(prev) ? " " : "") + clean),
    onError,
  });

  useEscape(() => {
    if (library) { setLibrary(false); return; }
    if (showSettings) { setShowSettings(false); return; }
    if (listOpen) { setListOpen(false); return; }
    onClose();
  });

  const loadOverview = () => api.get("/assistant").then((o) => {
    setOverview(o);
    return o;
  }).catch((e) => onError(e.message));
  // attach: follow a run the conversation has going (not when the caller follows the one it started:
  // a quick run could end between the two and the window would wait for it forever).
  const loadChat = (id, attach = true) => {
    setLoadError("");
    if (!id) { setData(null); return Promise.resolve(); }
    return api.get(`/assistant/chats/${id}`).then((d) => {
      setData(d);
      if (attach && d.run_id) setRunId(d.run_id);
      return d;
    }).catch((e) => {
      // Only a conversation that is really gone is forgotten; a dropped connection keeps it and says so.
      if (e.code === "not_found") { setConvId(""); setData(null); } else setLoadError(e.message);
    });
  };
  useEffect(() => {
    loadOverview().then((o) => {
      if (o && convId && !o.chats.some((c) => c.id === convId)) setConvId("");
    });
  }, []);
  useEffect(() => { if (openConv) setConvId(openConv); }, [openConv]);
  useEffect(() => {
    if (!startText) return;
    setListOpen(false);
    setConvId("");
    setText(startText.text);
    setTimeout(() => {
      const el = box.current && box.current.querySelector("textarea");
      if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
    }, 50);
  }, [startText]);
  // Work in another conversation goes on when you leave it (a new conversation, another chat): the list
  // marks it and keeps itself fresh while anything is running.
  const anyRunning = (overview?.chats || []).some((c) => c.running);
  useEffect(() => {
    if (!anyRunning) return undefined;
    const timer = setInterval(() => { loadOverview(); }, 4000);
    return () => clearInterval(timer);
  }, [anyRunning]);
  useEffect(() => {
    store(CHAT_KEY, convId);
    setRunId(null);
    setData(null);
    stickBottom.current = true;
    loadChat(convId);
  }, [convId]);
  useEffect(() => {
    if (!runId) { setElapsed(0); return undefined; }
    const startedAt = Date.now();
    setElapsed(0);
    const timer = setInterval(() => setElapsed(Math.floor((Date.now() - startedAt) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [runId]);
  useEffect(() => {
    if (!stickBottom.current || !box.current) return;
    const el = box.current.querySelector(".assistant-body");
    if (el) el.scrollTop = el.scrollHeight;
  }, [data, thinking]);
  const onBodyScroll = (e) => {
    const el = e.currentTarget;
    stickBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };
  // Auto-grow the assistant textarea without shifting height via "auto" reset.
  useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    if (!text) {
      if (el.style.height) el.style.height = "";
      return;
    }
    if (!inputMeasurer.current) {
      const m = document.createElement("textarea");
      m.setAttribute("aria-hidden", "true");
      m.tabIndex = -1;
      Object.assign(m.style, {
        position: "absolute", left: "-9999px", top: "0", height: "auto",
        visibility: "hidden", overflow: "hidden", pointerEvents: "none",
      });
      document.body.appendChild(m);
      inputMeasurer.current = m;
    }
    const m = inputMeasurer.current;
    const css = getComputedStyle(el);
    for (const k of ["boxSizing", "fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop",
      "paddingBottom", "paddingLeft", "paddingRight", "borderTopWidth", "borderBottomWidth", "borderLeftWidth",
      "borderRightWidth", "whiteSpace", "wordBreak", "overflowWrap", "tabSize"]) m.style[k] = css[k];
    m.style.width = `${el.offsetWidth}px`;
    m.rows = el.rows || 1;
    m.value = text;
    const borders = css.boxSizing === "border-box"
      ? parseFloat(css.borderTopWidth) + parseFloat(css.borderBottomWidth) : 0;
    const next = Math.min(m.scrollHeight + borders, 140);
    const want = next > 0 ? `${next}px` : "";
    if (el.style.height !== want) el.style.height = want;
  }, [text, folded, wide, showSettings, listOpen]);
  useEffect(() => () => inputMeasurer.current?.remove(), []);
  // Opened from the search at a message: scroll to it once its conversation is shown (it is marked for a moment).
  const foundBox = useRef(null);
  const scrolledTo = useRef(null);
  useEffect(() => {
    if (!openMsg || !data || scrolledTo.current === openMsg.stamp) return;
    if (foundBox.current) { scrolledTo.current = openMsg.stamp; foundBox.current.scrollIntoView({ block: "center" }); }
  }, [data, openMsg]);
  useEffect(() => { // a smaller screen may leave the saved position outside it
    const again = () => setScreen((n) => n + 1);
    window.addEventListener("resize", again);
    return () => window.removeEventListener("resize", again);
  }, []);

  // Follow a running request: new messages, journal lines, the task and questions appear as they come.
  useEffect(() => {
    if (!runId) return undefined;
    return followRun(runId, (event) => {
      if (event.type === "thinking") setThinking((prev) => ({ ...(prev || {}), ...event }));
      else if (event.type === "message") {
        setData((d) => d && ({ ...d, messages: [...d.messages.filter((m) => m.id !== event.message.id), event.message] }));
      } else if (event.type === "task") setData((d) => d && ({ ...d, task: event.task }));
      else if (event.type === "action") {
        setData((d) => d && ({ ...d, actions: [...d.actions.filter((a) => a.id !== event.action.id), event.action] }));
        if (event.action.status === "done") onChanged();
      } else if (event.type === "confirm") setData((d) => d && ({ ...d, ask: event.ask }));
      else if (event.type === "confirmed") setData((d) => d && ({ ...d, ask: null }));
      else if (["done", "stopped", "error"].includes(event.type)) {
        setRunId(null);
        setThinking(null);
        // the server may still list this run for a moment: do not follow it again
        loadChat(convId, false);
        loadOverview();
      }
    });
  }, [runId]);

  const newChat = async () => {
    try {
      const made = await api.post("/assistant/chats");
      await loadOverview();
      setConvId(made.id);
      return made.id;
    } catch (e) { onError(e.message); return null; }
  };
  const deleteChat = async (chat) => {
    const id = chat?.id || convId;
    if (!id || !await ask(`Удалить беседу «${chat?.title || data?.chat?.title || "Без названия"}»? Изменения, которые сделал помощник в чате или данных, останутся на месте.`,
      { ok: "Удалить беседу", cancel: "Оставить", danger: true })) return;
    try {
      await api.del(`/assistant/chats/${id}`);
      if (id === convId) setConvId("");
      await loadOverview();
      notify("Беседа удалена", "info");
    } catch (e) { onError(e.message); }
  };
  const renameChat = async (chat) => {
    const title = await askText("Название беседы", { value: chat.title || "" });
    if (title === null || title.trim() === (chat.title || "")) return;
    try {
      await api.put(`/assistant/chats/${chat.id}`, { title });
      await loadOverview();
      notify("Беседа переименована", "info");
    } catch (e) { onError(e.message); }
  };
  const pickChat = (id) => { setConvId(id); setListOpen(false); };
  const importChat = async (file) => {
    try {
      const made = await api.postBinary("/assistant/import", file, "application/json");
      await loadOverview();
      setConvId(made.id);
      setListOpen(false);
      notify("Беседа загружена. Изменения из неё отменить нельзя: они сделаны не здесь.", "info");
    } catch (e) { onError(e.message); }
  };
  // Files from the device: a picture goes to the library, text is read in, the rest is only described.
  const attachFiles = async (list) => {
    const room = MAX_FILES - files.length;
    if (room <= 0) { onError(`К одной просьбе можно приложить не больше ${MAX_FILES} файлов`); return; }
    setUploading(true);
    try {
      for (const file of [...list].slice(0, room)) {
        const att = await api.postBinary(`/assistant/files?name=${encodeURIComponent(file.name || "file")}`, file,
          file.type || "application/octet-stream");
        setFiles((current) => [...current, att]);
      }
    } catch (e) { onError(e.message); } finally { setUploading(false); }
  };
  const attachPicture = (name) => {
    if (files.length >= MAX_FILES) { onError(`К одной просьбе можно приложить не больше ${MAX_FILES} файлов`); return; }
    setFiles((current) => [...current, { kind: "image", name, asset: name }]);
    setLibrary(false);
  };
  const attachMenu = (e) => openMenu(e.currentTarget, [
    { icon: "upload", label: "Файл с устройства", onClick: () => fileInput.current?.click() },
    { label: "Картинка из библиотеки", onClick: () => setLibrary(true) },
  ]);
  const started = async (id, request) => {
    const sent = await request;
    await loadChat(id, false);
    setThinking({ step: 1 });
    setRunId(sent.run_id);
    loadOverview();
  };
  const working = Boolean(runId) && data?.task?.phase === "work";
  const send = async (e) => {
    e?.preventDefault();
    const request = text.trim();
    if (!request && files.length === 0) return;
    if (uploading) { notify("Файл ещё загружается", "info"); return; }
    if (runId && !working) { notify("Помощник ещё работает. Дождитесь конца или нажмите «Стоп»", "info"); return; }
    const id = convId || await newChat();
    if (!id) return;
    stopDictation();
    stickBottom.current = true;
    const sending = files;
    const body = { text: request, chat_id: chatId || null, attachments: sending.length ? sending : undefined };
    setText("");
    setFiles([]);
    try {
      if (working) {  // goes into the plan of the running work
        await api.post(`/assistant/chats/${id}/send`, body);
        return;
      }
      await started(id, api.post(`/assistant/chats/${id}/send`, body));
    } catch (err) { setText(request); setFiles(sending); onError(err.message); }
  };
  const resendPrompt = async (promptText) => {
    const request = String(promptText || "").trim();
    if (!request || runId || !convId) return;
    stickBottom.current = true;
    try {
      await started(convId, api.post(`/assistant/chats/${convId}/send`, { text: request, chat_id: chatId || null }));
    } catch (err) { onError(err.message); }
  };
  const loadToComposer = (promptText) => {
    setText(String(promptText || ""));
    setTimeout(() => {
      const el = inputRef.current;
      if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
    }, 20);
  };
  const copyMessage = async (value) => {
    const ok = await copyText(String(value || ""));
    notify(ok ? "Скопировано" : "Не удалось скопировать", ok ? "ok" : "error");
  };
  const onPaste = (e) => {
    const pasted = [...(e.clipboardData?.files || [])];
    if (pasted.some((f) => f.type.startsWith("image/"))) {
      e.preventDefault();
      attachFiles(pasted.filter((f) => f.type.startsWith("image/")));
    }
  };
  const sendAnswers = (answers) => {
    stickBottom.current = true;
    return started(convId, api.post(`/assistant/chats/${convId}/answers`, { answers, chat_id: chatId || null }))
      .catch((e) => onError(e.message));
  };
  const go = () => {
    stickBottom.current = true;
    return started(convId, api.post(`/assistant/chats/${convId}/go`, { chat_id: chatId || null })).catch((e) => onError(e.message));
  };
  const drop = async () => {
    if (!await ask("Отменить задачу? План будет сброшен, но всё, что помощник уже успел сделать, останется на месте.", { ok: "Отменить задачу", cancel: "Продолжить работу", danger: true })) return;
    api.post(`/assistant/chats/${convId}/drop`).then(() => loadChat(convId)).catch((e) => onError(e.message));
  };
  const stop = async () => {
    setStopping(true);
    try {
      await api.post(`/assistant/chats/${convId}/stop`);
    } catch (e) {
      onError(e.message);
    } finally {
      setStopping(false);
    }
  };
  const answer = (allow) => api.post(`/assistant/chats/${convId}/confirm`, { ask_id: data.ask.id, allow })
    .then(() => setData((d) => ({ ...d, ask: null }))).catch((e) => onError(e.message));
  const forget = (factId) => api.del(`/assistant/memory/${factId}`).then(() => loadOverview()).catch((e) => onError(e.message));
  const undo = async (action) => {
    const later = data.actions.filter((a) => a.id > action.id && a.status === "done").length;
    if (later && !await ask(`Отменить «${action.what}»? Вместе с этим отменятся и последующие действия помощника (ещё ${later}).`,
      { ok: "Отменить всё", cancel: "Не отменять", danger: true })) return;
    setUndoingId(action.id);
    try {
      await api.post(`/assistant/actions/${action.id}/undo`);
      await loadChat(convId);
      onChanged();
      notify("Действие отменено", "info");
    } catch (e) { onError(e.message); } finally { setUndoingId(null); }
  };

  // The window must always keep its header on the screen, whatever was saved before the screen got smaller.
  const clampPos = (p) => {
    const width = box.current?.offsetWidth || Math.min(420, window.innerWidth - 32);
    return { x: Math.max(0, Math.min(window.innerWidth - width, p.x)), y: Math.max(0, Math.min(window.innerHeight - 48, p.y)) };
  };

  // Dragging by the header on desktop; swipe down to fold on mobile.
  const drag = (e) => {
    if (e.target.closest("button, select, input, a")) return;
    if (window.innerWidth < 720) {
      if (folded) return;
      const startY = e.clientY;
      let triggered = false;
      const move = (ev) => {
        if (!triggered && ev.clientY - startY > 44) {
          triggered = true;
          try { navigator.vibrate?.(10); } catch {}
          setFolded(true);
        }
      };
      const up = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
      return;
    }
    const rect = box.current.getBoundingClientRect();
    const dx = e.clientX - rect.left;
    const dy = e.clientY - rect.top;
    let last = null;
    const move = (ev) => {
      last = clampPos({ x: ev.clientX - dx, y: ev.clientY - dy });
      setPos(last);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      if (last) store(POS_KEY, last);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const handleSheetTap = (e) => {
    if (window.innerWidth < 720 && e.target === box.current && !folded) {
      setFolded(true);
    }
  };

  const openSkill = (skillId) => {
    try { if (skillId) localStorage.setItem(OPEN_SKILL_KEY, skillId); } catch { /* opens the tab without it */ }
    onOpenSkills();
  };
  const full = (overview?.settings.progress || "full") === "full";
  const task = data?.task || {};
  const memoryIds = new Set((overview?.memory || []).map((f) => f.id));
  const lastOf = (kind) => (data ? [...data.messages].reverse().find((m) => m.data.kind === kind) : null);
  const answeredAlready = Object.keys(task.answers || {}).length > 0; // answers are in, the plan was not made
  const liveQuestions = !runId && task.phase === "questions" && !answeredAlready ? lastOf("questions") : null;
  const livePlan = !runId && task.phase === "plan" ? lastOf("plan") : null;
  // A stop, a failure, a limit or a restart: the server says the last run did not finish.
  const leftMidway = !runId && Boolean(data?.resumable);
  const midPlan = ["work", "questions"].includes(task.phase);
  const lastReplyId = data ? [...data.messages].reverse().find((m) => m.role === "assistant" && m.text && !["progress", "step", "critic", "remembered", "skill"].includes(m.data?.kind))?.id : null;
  const prevUserTextFor = (msgId) => {
    const msgs = data?.messages || [];
    const idx = msgs.findIndex((x) => x.id === msgId);
    for (let i = idx - 1; i >= 0; i--) {
      if (msgs[i].role === "user" && msgs[i].text) return msgs[i].text;
    }
    return "";
  };
  const renderMessage = (m, key) => {
    const kind = m.data.kind;
    if (m.role === "user") {
      return html`<div key=${key} class=${"assistant-msg user" + (m.data.inbox ? " inbox" : "")} data-slot="assistant-user">
        <div class="assistant-msg-content">${m.data.inbox && html`<small class="muted"><${Icon} name="plus" /> в план · </small>`}${m.text}</div>
        ${m.data.attachments?.length > 0 && html`<div class="assistant-files">${m.data.attachments.map((a, n) => html`
          <span key=${n} class="assistant-file" title=${a.name}><${Icon} name="paperclip" /> ${a.name}${a.gone ? " (картинки нет)" : ""}</span>`)}</div>`}
        ${m.text && html`<div class="assistant-msg-actions">
          <button type="button" class="assistant-msg-act" title="Вставить в поле ввода" aria-label="Изменить и отправить снова"
            onClick=${() => loadToComposer(m.text)}><${Icon} name="pencil" size="12" /> Изменить</button>
        </div>`}
      </div>`;
    }
    if (m.role === "tool") {
      return m.data.undone ? html`<div key=${key} class="assistant-note"><${Icon} name="undo-2" /> Вы отменили: ${m.data.undone.join("; ")}</div>` : null;
    }
    if (kind === "questions") {
      return html`<${QuestionsCard} key=${key} message=${m} active=${liveQuestions?.id === m.id} onAnswer=${sendAnswers} />`;
    }
    if (kind === "plan") {
      return html`<${PlanCard} key=${key} message=${m} task=${task} running=${Boolean(runId)}
        active=${livePlan?.id === m.id} onGo=${go} onDrop=${drop} />`;
    }
    if (kind === "skill") {
      return html`<div key=${key} class="assistant-line" data-slot="assistant-skill">
        <button class="link" onClick=${() => openSkill(m.data.skill_id)}><${Icon} name="book-open" /> ${m.text}</button></div>`;
    }
    if (kind === "progress") return html`<${Line} key=${key} icon="chevron-right" text=${m.text} detail=${full ? m.data.detail : ""} />`;
    if (kind === "step") return full && m.text ? html`<div key=${key} class="assistant-step" data-slot="assistant-step">${m.text}</div>` : null;
    if (kind === "critic") {
      return html`<${Line} key=${key} icon="scan-search" text=${m.text} detail=${m.data.issues?.length ? issuesText(m.data.issues) : ""} open=${full} />`;
    }
    if (kind === "remembered") {
      const kept = memoryIds.has(m.data.fact_id);
      return html`<div key=${key} class=${"assistant-action" + (kept ? "" : " undone")} data-slot="assistant-remembered">
        <span><${Icon} name="brain" /> ${m.text}</span>${kept && html`<button class="link" onClick=${() => forget(m.data.fact_id)}>Отменить</button>`}</div>`;
    }
    if (!m.text) return null;
    const retryText = !runId && (m.data.error || m.id === lastReplyId) ? prevUserTextFor(m.id) : "";
    return html`<div key=${key} class=${"assistant-msg" + (m.data.error ? " error" : "") + (kind === "report" ? " report" : "")}
      data-slot="assistant-reply">
      <div class="assistant-msg-content assistant-md">${m.data.error ? m.text : renderMarkdown(m.text)}</div>
      ${m.data.open_issues?.length > 0 && html`
        <details><summary>Критик не принял (${m.data.open_issues.length})</summary>
          <div class="assistant-detail">${issuesText(m.data.open_issues)}</div></details>`}
      <div class="assistant-msg-actions">
        <button type="button" class="assistant-msg-act" data-slot="assistant-copy" title="Копировать текст" aria-label="Копировать ответ"
          onClick=${() => copyMessage(m.text)}><${Icon} name="copy" size="12" /> Копировать</button>
        ${retryText && html`<button type="button" class="assistant-msg-act" data-slot="assistant-retry" title="Повторить запрос" aria-label="Повторить запрос"
          onClick=${() => resendPrompt(retryText)}><${Icon} name="refresh-cw" size="12" /> Повторить</button>`}
      </div>
    </div>`;
  };
  const thinkingText = () => {
    const suffix = elapsed > 0 ? ` · ${elapsed} с` : "";
    if (!thinking) return `Помощник думает…${suffix}`;
    if (thinking.label) return `${thinking.label}${suffix}`;
    if (thinking.phase === "work") return `Пункт ${thinking.item}… шаг ${thinking.step}${suffix}`;
    return `${PHASES[thinking.phase] || `Думает… шаг ${thinking.step || 1}`}${suffix}`;
  };

  const toggleWide = () => {
    const next = !wide;
    setWide(next);
    store(WIDE_KEY, next);
  };
  const at = !wide && pos && clampPos(pos);
  const style = at ? `left:${at.x}px;top:${at.y}px;right:auto;bottom:auto` : "";
  const chats = overview?.chats || [];
  const currentChat = chats.find((c) => c.id === convId);
  const currentRunning = Boolean(currentChat?.running);
  const currentTitle = convId ? (currentChat?.title || data?.chat?.title || "Без названия") : "Новая беседа";
  const items = data ? timeline(data.messages, data.actions) : [];
  const isLoading = Boolean(convId && !data && !loadError);
  const isEmpty = !isLoading && items.length === 0 && !loadError;
  const subView = showSettings || listOpen;
  return html`<section class=${"assistant" + (folded ? " folded" : "") + (wide && !folded ? " expanded" : "")} ref=${box} style=${style}
      data-slot="assistant" role="dialog" aria-label="Помощник" onClick=${handleSheetTap}>
    <div class="assistant-head" data-slot="assistant-head" onPointerDown=${drag}>
      <strong class="assistant-title"><${Icon} name="wand" /> <span class="assistant-title-text">Помощник</span></strong>
      ${!folded && html`<button type="button" class="assistant-conv-btn" aria-label="Беседы" aria-expanded=${listOpen} data-slot="assistant-conv-btn"
          title=${currentTitle}
          onClick=${() => { setShowSettings(false); setListOpen(!listOpen); }}>
        <span>${anyRunning && !currentRunning ? html`<span class="assistant-running">● </span>` : ""}${currentTitle}</span><${Icon} name="chevron-down" size="14" /></button>
      <div class="assistant-head-actions">
        <${IconButton} icon="plus" label="Новая беседа" onClick=${() => { setShowSettings(false); setListOpen(false); setConvId(""); }} />
        <${IconButton} icon="settings" label=${showSettings ? "Скрыть настройки" : "Настройки помощника"}
          class=${showSettings ? "is-active" : ""}
          onClick=${() => { setListOpen(false); setShowSettings(!showSettings); }} />
        <${MenuButton} label="Ещё" items=${() => [
          convId && { icon: "download", label: "Выгрузить беседу в файл", href: `/api/assistant/chats/${convId}/export` },
          { icon: "file-up", label: "Загрузить беседу из файла", onClick: () => importInput.current?.click() },
          { icon: "trash-2", label: "Удалить беседу", danger: true, disabled: !convId || Boolean(runId), onClick: () => deleteChat() },
        ]} />
        <${IconButton} class="only-wide" icon=${wide ? "minimize-2" : "maximize-2"}
          label=${wide ? "Обычный размер окна" : "Расширить окно"} onClick=${toggleWide} />
        <${IconButton} class="only-wide" icon="minus" label="Свернуть" onClick=${() => setFolded(true)} />
        <${IconButton} icon="x" label="Закрыть" onClick=${onClose} />
      </div>`}
      ${folded && html`<button type="button" class="assistant-folded-chip" aria-label=${"Развернуть: " + currentTitle}
          onClick=${() => setFolded(false)}>
        ${(currentRunning || anyRunning) && html`<span class="assistant-running">● </span>`}
        <span class="assistant-folded-title">${currentTitle}</span>
      </button>
      <div class="assistant-head-actions">
        <${IconButton} icon="maximize-2" label="Развернуть" onClick=${() => setFolded(false)} />
        <${IconButton} icon="x" label="Закрыть" onClick=${onClose} />
      </div>`}
    </div>
    ${!folded && html`
      ${showSettings && overview && html`<${AssistantSettings} overview=${overview} onError=${onError}
        onBack=${() => setShowSettings(false)}
        onSaved=${(s) => setOverview({ ...overview, settings: s })} onMemory=${loadOverview} onOpenSkills=${openSkill} />`}
      ${listOpen && html`<${ConversationList} chats=${chats} current=${convId} onPick=${pickChat}
        onBack=${() => setListOpen(false)}
        onNew=${() => { setListOpen(false); setConvId(""); }} onRename=${renameChat} onDelete=${deleteChat}
        onImport=${() => importInput.current?.click()} />`}
      <input ref=${importInput} type="file" accept=".json,application/json" hidden
        onChange=${(e) => { const f = e.target.files[0]; e.target.value = ""; if (f) importChat(f); }} />
      <input ref=${fileInput} type="file" multiple hidden
        onChange=${(e) => { const list = e.target.files; if (list.length) attachFiles(list); e.target.value = ""; }} />
      <div class="assistant-body" data-slot="assistant-body" hidden=${subView} onScroll=${onBodyScroll}>
        ${loadError && html`<${Pending} error=${loadError} onRetry=${() => loadChat(convId)} />`}
        ${isLoading && html`<div class="assistant-loading-box muted" role="status" aria-live="polite">
          <span class="assistant-pulse-dot" aria-hidden="true"></span> Загрузка беседы…
        </div>`}
        ${isEmpty && html`<div class="assistant-empty-state" data-slot="assistant-empty">
          <${EmptyNote} title="Чем помочь?" icon="wand"
            hint="Помощник знает весь интерфейс White House, напрямую управляет экранами и настройками без скриншотов, редактирует чаты, регексы, персонажей и лорбуки. Любое изменение можно отменить." />
          <div class="assistant-suggestions" role="group" aria-label="Быстрый старт">
            <button type="button" class="assistant-suggest-chip" onClick=${() => setText("Настрой оформление: ")}>
              <${Icon} name="palette" /> Настроить интерфейс
            </button>
            <button type="button" class="assistant-suggest-chip" onClick=${() => setText("Создай персонажа: ")}>
              <${Icon} name="user-plus" /> Создать персонажа
            </button>
            <button type="button" class="assistant-suggest-chip" onClick=${() => setText("Создай лорбук на тему: ")}>
              <${Icon} name="book-open" /> Создать лорбук
            </button>
            <button type="button" class="assistant-suggest-chip" onClick=${() => setText("Объясни последний ответ модели")}>
              <${Icon} name="help-circle" /> Объяснить ответ
            </button>
          </div>
        </div>`}
        ${items.map((item) => {
          if (item.a) return html`<${ActionLine} key=${item.key} action=${item.a} onUndo=${undo} undoing=${undoingId === item.a.id} />`;
          const shown = renderMessage(item.m, item.key);
          return openMsg && shown && item.m.id === openMsg.id && convId === openMsg.conv
            ? html`<div key=${item.key} ref=${foundBox} class="assistant-found" data-slot="assistant-found">${shown}</div>` : shown;
        })}
        ${data?.ask && html`<div class="assistant-ask" data-slot="assistant-ask" role="alert">
          <p>Помощник спрашивает: <strong>${data.ask.text}</strong></p>
          <div class="row">
            <button type="button" class="primary" onClick=${() => answer(true)}>Разрешить</button>
            <button type="button" onClick=${() => answer(false)}>Нет</button>
          </div>
        </div>`}
        ${leftMidway && html`<div class="assistant-ask" data-slot="assistant-resume" role="status">
          <p>${midPlan ? "Работа была прервана. Всё, что помощник уже успел сделать, сохранено." : "Помощник остановился, не завершив просьбу."}</p>
          <div class="row">
            <button type="button" class="primary" onClick=${go}>Продолжить</button>
            ${midPlan && html`<button type="button" onClick=${drop}>Отменить задачу</button>`}
            <span class="muted">или напишите, что поменять</span>
          </div>
        </div>`}
        ${runId && !data?.ask && html`<p class="muted assistant-thinking" data-slot="assistant-thinking" role="status" aria-live="polite">${thinkingText()}</p>`}
        <div ref=${bottom}></div>
      </div>
      ${library && html`<${LibraryPicker} taken=${files.map((f) => f.asset)} onPick=${attachPicture}
        onClose=${() => setLibrary(false)} onError=${onError} />`}
      ${!subView && (files.length > 0 || uploading) && html`<div class="assistant-attached" data-slot="assistant-attached">
        ${files.map((f, n) => html`<span key=${n} class="assistant-file" title=${f.name}>
          <${Icon} name="paperclip" /> <span class="assistant-file-name">${f.name}</span>
          ${f.kind === "binary" && html`<small class="muted"> · прочитать не смогу</small>`}
          <button type="button" aria-label=${"Убрать " + f.name} onClick=${() => setFiles(files.filter((_, i) => i !== n))}><${Icon} name="x" /></button></span>`)}
        ${uploading && html`<span class="muted">Загрузка…</span>`}
        <small class="muted">Текст читаю целиком, до ${TEXT_LIMIT}. Картинки видят не все модели.</small>
      </div>`}
      <form class="assistant-input" data-slot="assistant-input" hidden=${subView} onSubmit=${send}>
        <textarea ref=${inputRef} rows="1" value=${text} aria-label="Просьба помощнику" enterkeyhint="send"
          placeholder=${working ? "Дописать в план…" : liveQuestions ? "Или ответьте своими словами…" : "Что сделать?"}
          onInput=${(e) => setText(e.target.value)}
          onPaste=${onPaste}
          onKeyDown=${(e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) send(e); }}></textarea>
        <div class="assistant-input-bar">
          <div class="assistant-input-tools">
            <${IconButton} type="button" icon="paperclip" label="Приложить файл или картинку" disabled=${uploading} onClick=${attachMenu} />
            <${IconButton} type="button" icon=${transcribing ? "loader-circle" : recording ? "mic-off" : "mic"}
              class=${"assistant-mic" + (recording ? " recording" : "")} data-slot="assistant-mic"
              aria-pressed=${recording}
              label=${transcribing ? "Распознавание речи…" : recording ? "Остановить диктовку" : "Диктовка голосом"}
              title=${transcribing ? "Распознавание речи…" : recording ? "Нажмите, чтобы остановить запись" : "Надиктовать просьбу голосом"}
              disabled=${transcribing}
              onClick=${toggleDictation} />
            ${(pluginUi?.assistantButtons || []).filter((b) => (typeof b.show === "function" ? b.show() : b.show !== false)).map((b, i) => {
              const icon = typeof b.icon === "function" ? b.icon() : b.icon;
              const title = typeof b.title === "function" ? b.title() : b.title;
              return html`<button key=${b.owner ? b.owner + i : i} type="button" class="icon-btn assistant-plugin-btn"
                data-slot="assistant-plugin-button" data-plugin=${b.owner || ""} title=${title} aria-label=${title}
                disabled=${uploading || Boolean(runId && !working)} onClick=${() => b.onClick()}>
                ${typeof icon === "string" && !/[\s\uD800-\uDFFF]/.test(icon) ? html`<${Icon} name=${icon} />` : icon}
              </button>`;
            })}
          </div>
          <div class="assistant-input-send">
            ${working && (text.trim() || files.length > 0) && html`<${IconButton} class="primary" type="submit" icon="send-horizontal" label="Добавить в план" />`}
            ${runId
              ? html`<button type="button" class="assistant-stop-btn" aria-label="Остановить работу помощника" disabled=${stopping} onClick=${stop}>
                  <${Icon} name=${stopping ? "loader-circle" : "square"} class=${stopping ? "state-spinner" : ""} /> ${stopping ? "Останавливаю…" : "Стоп"}
                </button>`
              : html`<${IconButton} class="primary" type="submit" icon="send-horizontal" label="Отправить" disabled=${!text.trim() && files.length === 0} />`}
          </div>
        </div>
      </form>`}
  </section>`;
}
