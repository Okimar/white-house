// 🧠 Память++ v2: reusable <MemoryBoard> for both the chat «Память» window AND the Settings summary browser.
// 4 tabs (Главы, Развитие, Слово и нити, Лица — no Документы), per-chat Provider+Model selector, honest vector count,
// «Последний ответ: что ушло модели» diagnostics, free-form Thread kinds with one-tap status buttons, visible run errors.
export default function setup(t) {
  let cache = { chatId: "", view: null, state: null, job: null, activity: null };
  let chaptersTick = 0;
  let layersTick = 0;
  let threadsTick = 0;
  let facesTick = 0;
  let logsTick = 0;
  let focusId = "";
  let loading = false;
  let reloadAgain = false;

  async function copyText(text) {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard && globalThis.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch { /* fallback below */ }
    let field = null;
    try {
      field = document.createElement("textarea");
      field.value = text;
      field.setAttribute("readonly", "");
      field.style.position = "fixed";
      field.style.top = "0";
      field.style.opacity = "0";
      document.body.appendChild(field);
      field.select();
      return Boolean(document.execCommand("copy"));
    } catch {
      return false;
    } finally {
      if (field) field.remove();
    }
  }

  function downloadText(filename, text) {
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename || "memory.log";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const reload = async () => {
    const chatId = t.chatId();
    if (!chatId) {
      cache = { chatId: "", view: null, state: null, job: null };
      t.refresh();
      return;
    }
    if (loading) {
      reloadAgain = true;
      return;
    }
    loading = true;
    try {
      const [view, state] = await Promise.all([t.call("chapters", { chat_id: chatId }), t.call("state", { chat_id: chatId })]);
      if (t.chatId() === chatId) cache = { chatId, view, state, job: state.job };
    } catch (e) {
      cache = { chatId, view: null, state: null, job: null, error: e.message };
    } finally {
      loading = false;
      t.refresh();
      if (reloadAgain) {
        reloadAgain = false;
        reload();
      }
    }
  };

  const mine = () => cache.chatId && cache.chatId === t.chatId();
  const BY = { hand: "вручную", auto: "модель", transfer: "перенесено" };
  const IMPORTANCE = [[1, "мелочь"], [2, "важно"], [3, "ключевое"]];
  const KIND_CHIPS = ["клятва", "обещание", "сделка", "долг", "тайна", "задание", "принцип", "угроза", "факт"];

  function shortModel(model) {
    if (!model) return "";
    const m = /^[a-z]+[-_](\d.*)$/i.exec(model);
    return m ? m[1] : model;
  }

  function MemoryModelChip({ ui, chatId, state, onChanged }) {
    const { html, useEffect, useState } = ui;
    const [connections, setConnections] = useState([]);
    const [info, setInfo] = useState(null);
    useEffect(() => {
      let alive = true;
      ui.apiGet("/connections").then((d) => { if (alive) setConnections(d.connections || []); }).catch(() => {});
      t.call("chat_model_get", { chat_id: chatId }).then((d) => { if (alive) setInfo(d); }).catch(() => {});
      return () => { alive = false; };
    }, [chatId, state && state.chat_model && state.chat_model.connection_id, state && state.chat_model && state.chat_model.model]);

    if (!state || !state.models_allowed) return null;
    const cm = info || state.chat_model || {};
    const gm = state.global_model || {};
    const ownConnId = cm.connection_id || "";
    const ownModel = cm.model || "";
    const effectiveConnId = ownConnId || gm.connection_id || "";
    const connObj = connections.find((c) => c.id === effectiveConnId);
    const effectiveModel = ownModel || (ownConnId && connObj ? connObj.model : gm.model) || (connObj ? connObj.model : "");
    const hasOverride = Boolean(ownConnId || ownModel);
    const labelText = hasOverride
      ? `Модель: ${connObj ? connObj.name : "чат"} · ${shortModel(effectiveModel) || "по умолч."}`
      : `Модель: ${effectiveModel ? shortModel(effectiveModel) : (connObj ? connObj.name : "как в настройках")}`;

    const setModel = async (patch) => {
      try {
        const res = await t.call("chat_model_set", { chat_id: chatId, ...patch });
        setInfo(res);
        if (onChanged) await onChanged();
      } catch (e) {
        ui.toast(e.message, "error");
      }
    };

    const pickModelForConn = async (button, conn) => {
      let ids = [];
      try {
        const d = await ui.apiGet(`/connections/${conn.id}/models`).catch(() => ({ models: [] }));
        const raw = (d.models && d.models.length ? d.models : null)
          || ((await ui.apiGet(`/connections/${conn.id}/model-info`).catch(() => ({ models: [] }))).models || []);
        ids = [...new Set(raw.map((m) => (typeof m === "string" ? m : m.id || m.name)).filter(Boolean))];
      } catch (e) { /* offline */ }
      ui.openMenu(button, [
        {
          icon: !ownModel && ownConnId === conn.id ? "check" : "circle",
          label: `${conn.name}: по умолчанию (${conn.model || "—"})`,
          onClick: () => setModel({ connection_id: conn.id, model: "" }),
        },
        ...ids.map((id) => ({
          icon: ownConnId === conn.id && ownModel === id ? "check" : "circle",
          label: id,
          onClick: () => setModel({ connection_id: conn.id, model: id }),
        })),
        {
          icon: "pencil",
          label: "Другая модель…",
          onClick: async () => {
            const name = await ui.askText(`Модель памяти для «${conn.name}»`, { value: ownModel || conn.model || "" });
            if (name !== null) setModel({ connection_id: conn.id, model: name.trim() });
          },
        },
      ]);
    };

    const open = (button) => {
      const items = [
        {
          icon: hasOverride ? "circle" : "check",
          label: "Как в настройках памяти",
          onClick: () => setModel({ connection_id: "", model: "" }),
        },
        ...connections.map((c) => ({
          icon: ownConnId === c.id ? "check" : "circle",
          label: `${c.name}${c.model ? " · " + shortModel(c.model) : ""} ›`,
          onClick: () => setTimeout(() => pickModelForConn(button, c), 0),
        })),
        {
          icon: "pencil",
          label: "Ввести имя модели вручную…",
          onClick: async () => {
            const name = await ui.askText("Модель памяти для этого чата", { value: effectiveModel });
            if (name !== null) setModel({ model: name.trim() });
          },
        },
      ];
      ui.openMenu(button, items);
    };

    return html`<button type="button" class=${"memory-model-chip" + (hasOverride ? " own" : "")}
      data-slot="memory-model-chip" aria-haspopup="menu"
      title=${hasOverride ? "Своя модель памяти для этого чата. Нажмите, чтобы сменить" : "Модель памяти из глобальных настроек. Нажмите, чтобы задать для этого чата"}
      onClick=${(e) => open(e.currentTarget)}>${labelText}</button>`;
  }

  function LastInjectCard({ ui, diag }) {
    const { html } = ui;
    if (!diag) return null;
    const entries = diag.memory_entries || [];
    const memTokens = entries.reduce((acc, item) => acc + (item.tokens || 0), 0);
    return html`<details class="memory-diag" data-slot="memory-last-inject">
      <summary>Последний ответ: история ${diag.history_sent}/${diag.history_total}, память ${entries.length} блоков (${memTokens} т.)${diag.recall_error ? " · ошибка recall" : ""}</summary>
      <div class="memory-diag-body">
        <p class="muted">Окно модели: ${diag.max_context_tokens || "не задано"}.
          История: ${diag.history_sent} из ${diag.history_total}${diag.history_dropped ? ` (выпало ${diag.history_dropped})` : ""}.
          Лорбук: ${diag.lore_count} (${diag.lore_tokens} т.).
          Активное вспоминание: ${diag.recall_used ? "да" : diag.recall_error ? "ошибка — " + diag.recall_error : "не запрашивалось"}.</p>
        ${diag.recall_trace && diag.recall_trace.length > 0 && html`<p class="muted">Инструменты памяти: ${diag.recall_trace.join(" → ")}</p>`}
        ${entries.length > 0 && html`<ul class="memory-diag-list">
          ${entries.map((e, i) => html`<li key=${e.source + i}><span>${e.label || e.source}</span><span class="muted">~${e.tokens} т.</span></li>`)}
        </ul>`}
        ${diag.extras_dropped && diag.extras_dropped.length > 0 && html`<p class="muted">Не влезли в бюджет: ${diag.extras_dropped.join(", ")}</p>`}
      </div>
    </details>`;
  }

  function describe(state, job) {
    const parts = [];
    if (!state.connected) parts.push("нет подключения для векторов (Настройки → Промпт): поиск только по словам и модели");
    else {
      const tail = state.tail_pieces ? ` (+${state.tail_pieces} в хвосте)` : "";
      parts.push(`векторы: ${state.vectors} из ${state.pieces}${tail}`);
    }
    if (!state.models_allowed) parts.push("доступ к моделям выключен (Настройки → Дополнения → Память++ → Модели)");
    if (job && job.paused) parts.push("пауза: идёт ваш запрос");
    else if (job && job.running) {
      const step = job.note ? `: ${job.note}${job.total ? ` (${job.done}/${job.total})` : ""}` : "";
      parts.push(`работаю в фоне${step}…`);
    } else if (job && job.queued) parts.push("в очереди на запуск…");
    else if (job && job.note) parts.push(job.note);
    if (job && job.error) parts.push(job.error);
    return parts.join(". ");
  }

  function RunErrorsBanner({ ui, failed, label, onRetry, busy }) {
    const { html } = ui;
    if (!failed || failed.length === 0) return null;
    const first = failed[0];
    return html`<div class="memory-error-banner" role="alert">
      <p><strong>${label}: ошибка в ${failed.length} гл.</strong> ${first.error || "сбой запроса"} (попыток: ${first.tries || 1})</p>
      <div class="memory-actions">
        <button type="button" disabled=${busy} onClick=${onRetry}>Повторить для сбойных глав</button>
      </div>
    </div>`;
  }

  function LiveActivityBanner({ ui, activity, job }) {
    const { html, useEffect, useState } = ui;
    const [now, setNow] = useState(Date.now());
    const active = Boolean(activity || (job && (job.running || job.queued)));
    useEffect(() => {
      if (!active) return;
      const id = setInterval(() => setNow(Date.now()), 1000);
      return () => clearInterval(id);
    }, [active]);
    if (!active) return null;
    const reqStart = activity && activity.request_started_at ? Date.parse(activity.request_started_at) : 0;
    const stepStart = activity && activity.started_at ? Date.parse(activity.started_at) : 0;
    const reqSec = reqStart ? Math.max(0, Math.floor((now - reqStart) / 1000)) : 0;
    const stepSec = stepStart ? Math.max(0, Math.floor((now - stepStart) / 1000)) : 0;
    const title = activity
      ? `Сейчас: ${activity.stage_label || activity.stage}${activity.chapter_no ? " · Глава " + activity.chapter_no : ""}${activity.detail ? " — " + activity.detail : ""}`
      : (job && job.queued ? "Задача в очереди на запуск…" : `Работаю в фоне${job && job.note ? ": " + job.note : "…"}`);
    const metaParts = [];
    if (activity && activity.model) metaParts.push(`модель: ${shortModel(activity.model)}`);
    if (activity && activity.est_tokens) metaParts.push(`~${activity.est_tokens} т.`);
    if (reqStart) {
      metaParts.push(`запрос идёт ${reqSec} с${reqSec >= 30 ? " (ждём ответ провайдера…)" : ""}`);
    } else if (stepStart) {
      metaParts.push(`идёт ${stepSec} с`);
    }
    return html`<div class="memory-live" data-slot="memory-live-activity" role="status">
      <div class="memory-live-title"><span class="memory-live-dot" aria-hidden="true"></span><span>${title}</span></div>
      ${metaParts.length > 0 && html`<div class="memory-live-meta">${metaParts.join(" · ")}</div>`}
    </div>`;
  }

  function LogsTab({ ui, chatId, tick, activity, job }) {
    const { html, useState, useEffect, Select } = ui;
    const [data, setData] = useState(null);
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    const [all, setAll] = useState(false);
    const [level, setLevel] = useState("");
    const [testQ, setTestQ] = useState("");
    const [testRes, setTestRes] = useState(null);

    const runRecallTest = async () => {
      if (!testQ.trim()) return;
      setBusy(true);
      try {
        setTestRes(await t.call("recall_test", { chat_id: chatId, query: testQ.trim() }));
      } catch (e) {
        ui.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
    };

    const load = async () => {
      try {
        const got = await t.call("logs", { chat_id: chatId, all, level, limit: 250 });
        setData(got);
        setError("");
      } catch (e) {
        setError(e.message);
      }
    };
    useEffect(() => { load(); }, [chatId, tick, all, level]);

    const copyReport = async () => {
      setBusy(true);
      try {
        const res = await t.call("logs_export", { chat_id: chatId, all, limit: 400 });
        const ok = await copyText(res.text || "");
        ui.toast(ok ? "Лог скопирован — можно вставить в чат" : "Не удалось скопировать, используйте «Скачать .log»", ok ? undefined : "error");
      } catch (e) {
        ui.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
    };

    const downloadReport = async () => {
      setBusy(true);
      try {
        const res = await t.call("logs_export", { chat_id: chatId, all, limit: 400 });
        downloadText(res.filename, res.text || "");
        ui.toast("Файл лога сохранён");
      } catch (e) {
        ui.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
    };

    const clearLogs = async () => {
      const ok = await ui.ask(all ? "Очистить все логи Память++?" : "Очистить логи этого чата?", { ok: "Очистить", danger: true });
      if (!ok) return;
      setBusy(true);
      try {
        await t.call("logs_clear", { chat_id: chatId, all });
        await load();
        ui.toast("Логи очищены");
      } catch (e) {
        ui.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
    };

    if (!data) return html`<p class="muted" role=${error ? "alert" : "status"}>${error || "Загрузка логов…"}</p>`;
    return html`<div class="memory-chapters" data-slot="memory-logs">
      <${LiveActivityBanner} ui=${ui} activity=${activity || data.activity} job=${job} />
      <details class="memory-diag" data-slot="memory-recall-test">
        <summary>Проверить вспоминание (тест без отправки в чат)</summary>
        <div class="memory-diag-body">
          <div class="memory-field">
            <input value=${testQ} placeholder="Например: на каких условиях заключили сделку?"
              aria-label="Тестовый вопрос для памяти" onInput=${(e) => setTestQ(e.target.value)} />
            <button type="button" disabled=${busy || !testQ.trim()} onClick=${runRecallTest}>Проверить</button>
          </div>
          ${testRes && html`<div class="memory-sheet">
            <p class="muted">Умный фильтр: <strong>${testRes.triggered ? "сработал" : "не сработал"}</strong> (${testRes.reason || "—"})${testRes.error ? " · ошибка: " + testRes.error : ""}.</p>
            ${testRes.trace && testRes.trace.length > 0 && html`<p class="muted">Инструменты: ${testRes.trace.join(" → ")}</p>`}
            ${testRes.extras && testRes.extras.length > 0
              ? testRes.extras.map((ex, i) => html`<div key=${i}>
                  <p class="muted"><strong>${ex.label}</strong> · глубина ${ex.depth} · ~${ex.tokens} т.</p>
                  <p class="memory-preview">${ex.text}</p>
                </div>`)
              : html`<p class="muted">Модель решила, что для этого вопроса справка из прошлого не нужна.</p>`}
          </div>`}
        </div>
      </details>
      <div class="memory-toolbar">
        <button type="button" disabled=${busy} onClick=${copyReport}>Копировать лог</button>
        <button type="button" disabled=${busy} onClick=${downloadReport}>Скачать .log</button>
        <button type="button" disabled=${busy} onClick=${load}>Обновить</button>
        <button type="button" class="danger-text" disabled=${busy} onClick=${clearLogs}>Очистить</button>
      </div>
      <div class="memory-filter">
        <${Select} value=${all ? "all" : "chat"} onChange=${(e) => setAll(e.target.value === "all")} aria-label="Область логов">
          <option value="chat">Этот чат</option>
          <option value="all">Все чаты</option>
        <//>
        <${Select} value=${level} onChange=${(e) => setLevel(e.target.value)} aria-label="Уровень логов">
          <option value="">Все события</option>
          <option value="WARN">Ошибки и предупреждения</option>
          <option value="ERROR">Только ошибки</option>
        <//>
      </div>
      ${data.log_path && html`<p class="muted memory-hint">Файл на диске: <code>${data.log_path}</code></p>`}
      ${data.entries.length === 0
        ? html`<p class="muted">Записей пока нет. Они появятся при запуске разбора, пересказа или обращении к модели.</p>`
        : html`<ul class="memory-log-list">
          ${data.entries.map((e, idx) => {
            const tm = String(e.ts || "").slice(11, 19);
            const kv = e.data ? Object.entries(e.data).map(([k, v]) => `${k}=${v}`).join(" · ") : "";
            return html`<li key=${e.ts + ":" + idx} class="memory-log-row">
              <div class="memory-log-head">
                <span class=${"memory-log-lvl " + (e.level || "INFO")}>${e.level || "INFO"}</span>
                <span class="muted">${tm}</span>
                <strong>${e.stage}${e.event ? "/" + e.event : ""}</strong>
              </div>
              <div>${e.msg}</div>
              ${kv && html`<div class="memory-log-meta">${kv}</div>`}
            </li>`;
          })}
        </ul>`}
    </div>`;
  }

  function MemoryBoard({ ui, chatId, embedded = false, onCloseWindow }) {
    const { html, useState, useEffect } = ui;
    const [tab, setTab] = useState("chapters");
    const [open, setOpen] = useState(focusId);
    const [busy, setBusy] = useState(false);
    const [localState, setLocalState] = useState(null);
    const [localView, setLocalView] = useState(null);
    const [localError, setLocalError] = useState("");
    const [tick, setTick] = useState(0);

    const loadBoard = async () => {
      if (!embedded && mine()) {
        setLocalView(cache.view);
        setLocalState(cache.state);
        setLocalError(cache.error || "");
      }
      try {
        const [v, s] = await Promise.all([t.call("chapters", { chat_id: chatId }), t.call("state", { chat_id: chatId })]);
        setLocalView(v);
        setLocalState(s);
        setLocalError("");
        if (!embedded && t.chatId() === chatId) cache = { chatId, view: v, state: s, job: s.job };
      } catch (e) {
        setLocalError(e.message);
      }
    };

    useEffect(() => {
      setOpen(focusId || "");
      if (focusId) focusId = "";
      loadBoard();
    }, [chatId]);

    useEffect(() => {
      if (embedded) loadBoard();
    }, [chaptersTick]);

    useEffect(() => {
      if (!embedded && mine()) {
        setLocalView(cache.view);
        setLocalState(cache.state);
        setLocalError(cache.error || "");
      }
    }, [cache.view, cache.state, cache.error]);

    const view = embedded ? localView : (mine() ? cache.view : localView);
    const state = embedded ? localState : (mine() ? cache.state : localState);
    const call = async (action, payload = {}) => {
      setBusy(true);
      try {
        const got = await t.call(action, { chat_id: chatId, ...payload });
        setLocalView(got);
        if (!embedded && t.chatId() === chatId) {
          cache = { ...cache, view: got };
          t.refresh();
          reload();
        } else {
          loadBoard();
        }
        return got;
      } catch (e) {
        ui.toast(e.message, "error");
        return null;
      } finally {
        setBusy(false);
      }
    };
    const toggle = async () => {
      setBusy(true);
      try {
        await t.call("set_enabled", { chat_id: chatId, enabled: !(state && state.enabled) });
        await loadBoard();
        if (!embedded) reload();
      } catch (e) {
        ui.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
    };
    const refreshBoard = () => { setTick((x) => x + 1); loadBoard(); if (!embedded) reload(); };
    const job = state && state.job;
    const activity = (state && state.activity) || (view && view.activity) || (!embedded && mine() ? cache.activity : null);
    return html`<div class="memory-window" data-slot="memory-window">
      <div class="memory-head-row">
        <label class="memory-switch"><input type="checkbox" checked=${!!(state && state.enabled)} disabled=${busy || !state}
          onChange=${toggle} /> Память в этом чате</label>
        ${state && html`<${MemoryModelChip} ui=${ui} chatId=${chatId} state=${state} onChanged=${refreshBoard} />`}
      </div>
      <p class="muted memory-hint">${!state ? "Загрузка…" : !state.enabled
        ? "Выключена: ничего не считается и в промпт не добавляется."
        : describe(state, job)}</p>
      ${state && state.last_inject && html`<${LastInjectCard} ui=${ui} diag=${state.last_inject} />`}
      ${state && html`<${Bulk} ui=${ui} chatId=${chatId} state=${state} busy=${busy} setBusy=${setBusy} onDone=${refreshBoard} />`}
      <${LiveActivityBanner} ui=${ui} activity=${activity} job=${job} />
      <div class="tabs" role="tablist">
        <button role="tab" aria-selected=${tab === "chapters"} onClick=${() => setTab("chapters")}>Главы</button>
        <button role="tab" aria-selected=${tab === "layers"} onClick=${() => setTab("layers")}>Развитие</button>
        <button role="tab" aria-selected=${tab === "threads"} onClick=${() => setTab("threads")}>Слово и нити</button>
        <button role="tab" aria-selected=${tab === "faces"} onClick=${() => setTab("faces")}>Лица</button>
        <button role="tab" aria-selected=${tab === "logs"} onClick=${() => setTab("logs")}>Логи</button>
      </div>
      ${localError && !view && html`<p class="muted" role="alert">${localError}</p>`}
      ${view && tab === "chapters" && html`<${Chapters} ui=${ui} chatId=${chatId} view=${view} open=${open} setOpen=${setOpen} busy=${busy} call=${call}
        activity=${activity} embedded=${embedded} onCloseWindow=${onCloseWindow} />`}
      ${tab === "layers" && html`<${Layers} ui=${ui} chatId=${chatId} tick=${layersTick + tick} refreshBoard=${refreshBoard} />`}
      ${tab === "threads" && html`<${Threads} ui=${ui} chatId=${chatId} tick=${threadsTick + tick} embedded=${embedded}
        onCloseWindow=${onCloseWindow} refreshBoard=${refreshBoard} />`}
      ${tab === "faces" && html`<${Faces} ui=${ui} chatId=${chatId} tick=${facesTick + tick} embedded=${embedded}
        onCloseWindow=${onCloseWindow} refreshBoard=${refreshBoard} />`}
      ${tab === "logs" && html`<${LogsTab} ui=${ui} chatId=${chatId} tick=${logsTick + tick} activity=${activity} job=${job} />`}
    </div>`;
  }

  const win = t.window({
    icon: "🧠",
    title: "Память",
    button: false,
    render: (ui) => {
      const { html, useEffect } = ui;
      useEffect(() => { reload(); }, []);
      const chatId = t.chatId();
      if (!chatId) return html`<p class="muted">Откройте чат.</p>`;
      return html`<${MemoryBoard} ui=${ui} chatId=${chatId} embedded=${false} onCloseWindow=${() => win.close()} />`;
    },
  });

  // Settings panel: list every chat with memory data and inspect/edit any chat inline without leaving Settings.
  t.settingsPanel({
    title: "Сводки по чатам",
    render: (ui) => {
      const { html, useEffect, useState } = ui;
      const [chats, setChats] = useState(null);
      const [error, setError] = useState("");
      const [query, setQuery] = useState("");
      const [selected, setSelected] = useState(null);

      const load = async () => {
        try {
          const got = await t.call("chats_overview", {});
          setChats(got.chats || []);
          setError("");
        } catch (e) {
          setError(e.message);
        }
      };
      useEffect(() => { load(); }, []);

      if (selected) {
        return html`<div class="memory-overview" data-slot="memory-settings-overview">
          <div class="memory-overview-head">
            <button type="button" onClick=${() => { setSelected(null); load(); }}>← К списку чатов</button>
            <strong>${selected.title}</strong>
          </div>
          <${MemoryBoard} ui=${ui} chatId=${selected.chat_id} embedded=${true} onCloseWindow=${() => setSelected(null)} />
        </div>`;
      }

      if (!chats) return html`<p class="muted" role=${error ? "alert" : "status"}>${error || "Загрузка списка чатов…"}</p>`;
      const q = query.trim().toLowerCase();
      const shown = chats.filter((c) => !q || c.title.toLowerCase().includes(q));
      return html`<div class="memory-overview" data-slot="memory-settings-overview">
        <div class="memory-filter">
          <input type="search" class="memory-search" value=${query} placeholder="Поиск чата по названию"
            aria-label="Поиск чата со сводкой" onInput=${(e) => setQuery(e.target.value)} />
          <button type="button" onClick=${load}>Обновить список</button>
        </div>
        ${shown.length === 0 && html`<p class="muted">${chats.length ? "По запросу ничего не найдено." : "Пока нет ни одного чата со сводками памяти."}</p>`}
        <ul class="memory-list">
          ${shown.map((c) => {
            const parts = [
              c.enabled ? "вкл" : "выкл",
              c.chapters ? `глав: ${c.chapters} (пересказ ${c.summarized})` : "",
              c.failed_chapters ? `ошибок: ${c.failed_chapters}` : "",
              c.has_plot ? "сюжет" : "",
              c.layers ? `развитие: ${c.layers}` : "",
              c.threads ? `нити: ${c.threads}` : "",
              c.faces ? `лица: ${c.faces}` : "",
              c.memory_model_name ? `модель: ${shortModel(c.memory_model_name)}` : "",
            ].filter(Boolean).join(" · ");
            return html`<li key=${c.chat_id} class="memory-chapter">
              <button type="button" class="memory-row" onClick=${() => setSelected(c)}>
                <span class="memory-row-main"><strong>${c.title}</strong>
                  <span class="muted"> · ${parts}</span></span>
                <span class="memory-state">Открыть →</span>
              </button>
            </li>`;
          })}
        </ul>
      </div>`;
    },
  });

  // «Развитие»: layers + «Сейчас:» lines
  function Layers({ ui, chatId, tick, refreshBoard }) {
    const { html, useState, useEffect } = ui;
    const [data, setData] = useState(null);
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    const load = async () => {
      try {
        const got = await t.call("layers", { chat_id: chatId });
        setData(got);
        setError("");
      } catch (e) {
        setError(e.message);
      }
    };
    useEffect(() => { load(); }, [chatId, tick]);
    const call = async (action, payload = {}) => {
      setBusy(true);
      try {
        const got = await t.call(action, { chat_id: chatId, ...payload });
        if (got && got.members && got.now_lines) setData(got);
        return got || {};
      } catch (e) {
        ui.toast(e.message, "error");
        return null;
      } finally {
        setBusy(false);
      }
    };
    const undo = async () => {
      if (await call("undo")) { await load(); if (refreshBoard) refreshBoard(); }
    };
    const refreshLayers = async (all) => {
      if (await call("layers_refresh", { all })) {
        ui.toast(all ? "Полное обновление развития запущено в фоне" : "Повтор сбойных глав развития запущен");
        if (refreshBoard) refreshBoard();
      }
    };
    if (!data) return html`<p class="muted" role=${error ? "alert" : "status"}>${error || "Загрузка…"}</p>`;
    return html`<div class="memory-chapters" data-slot="memory-layers">
      <div class="memory-toolbar">
        <button disabled=${busy || !data.undo} onClick=${undo}
          title="Отменить последнее ручное изменение">↶ ${data.undo ? "Отменить: " + data.undo : "Отменить"}</button>
        <button disabled=${busy} onClick=${() => refreshLayers(!(data.runs_failed && data.runs_failed.length))}>
          ${data.runs_failed && data.runs_failed.length ? "Повторить сбои" : "Обновить развитие"}
        </button>
      </div>
      <${RunErrorsBanner} ui=${ui} failed=${data.runs_failed} label="Развитие" busy=${busy}
        onRetry=${() => refreshLayers(false)} />
      <p class="muted memory-hint">${data.development_on
        ? `Карточка не меняется. После каждой закрытой главы модель обновляет «каким он стал сейчас» для присутствующих и упомянутых персонажей (до ${data.dev_tokens} т.); обработано глав: ${data.runs_done || 0}/${data.runs_total || 0}.`
        : "«Развитие персонажей» выключено в настройках дополнения: слои не обновляются и в промпт не идут."}</p>
      <ul class="memory-list">
        ${data.members.map((m) => html`<${LayerCard} key=${chatId + ":" + m.target} ui=${ui} m=${m} busy=${busy} call=${call}
          chatId=${chatId} reloadLayers=${load} />`)}
      </ul>
      ${(data.now_on || data.now_lines.length > 0) && html`<details class="memory-diag">
        <summary>Строки «Сейчас:» для лорбуков (${data.now_lines.length})</summary>
        <div class="memory-diag-body">
          <p class="muted memory-hint">${data.now_on
            ? "Дописываются к пузырю лорбука только в этом чате и на этой ветке, когда пузырь идёт в ответ."
            : "«Строки «Сейчас:» для лорбуков» выключены в настройках дополнения."}</p>
          ${data.now_lines.length === 0 && html`<p class="muted">Строк «Сейчас:» пока нет.</p>`}
          <ul class="memory-list">
            ${data.now_lines.map((l) => html`<${NowLine} key=${l.block_id} ui=${ui} l=${l} busy=${busy} call=${call} />`)}
          </ul>
        </div>
      </details>`}
    </div>`;
  }

  function LayerCard({ ui, m, busy, call, chatId, reloadLayers }) {
    const { html, useState, Select } = ui;
    const [open, setOpen] = useState(false);
    const [draft, setDraft] = useState(null);
    const [versions, setVersions] = useState(null);
    const [chats, setChats] = useState(null);
    const [to, setTo] = useState("");
    const text = draft ?? m.text;
    const toggleVersions = async () => {
      if (versions) { setVersions(null); return; }
      try { setVersions((await t.call("layer_versions", { chat_id: chatId, target: m.target })).versions); }
      catch (e) { ui.toast(e.message, "error"); }
    };
    const openTransfer = async () => {
      if (chats) { setChats(null); return; }
      try {
        const list = (await t.call("layer_chats", { chat_id: chatId, target: m.target })).chats;
        setChats(list);
        const first = list.find((c) => c.has_messages);
        setTo(first ? first.chat_id : "");
      } catch (e) { ui.toast(e.message, "error"); }
    };
    const send = async () => {
      const got = await call("layer_transfer", { target: m.target, to_chat_id: to });
      if (got && got.done) {
        ui.toast(`Развитие перенесено в «${got.done.title || "чат"}»${got.done.memory ? "" : " (там память выключена)"}`);
        setChats(null);
      }
    };
    const setNoLayer = async (value) => {
      if (await call("member_set", { character_id: m.target, no_layer: value })) reloadLayers();
    };
    return html`<li class="memory-chapter">
      <button class="memory-row" aria-expanded=${open} onClick=${() => setOpen(!open)}>
        <span class="memory-row-main"><strong>${m.is_me ? "Я · " + m.name : m.is_face ? "Лицо · " + m.name : m.name}</strong>
          <span class="muted"> · ${m.no_layer ? "не наслаивать" : m.text ? BY[m.by] || "" : "ещё нет"}</span></span>
        ${m.locked && html`<span class="memory-state">🔒</span>`}
      </button>
      ${open && html`<div class="memory-sheet">
        <label class="memory-switch"><input type="checkbox" checked=${m.no_layer} disabled=${busy}
          onChange=${(e) => setNoLayer(e.target.checked)} /> Не наслаивать (без слоя и без запросов)</label>
        <textarea class="memory-text" rows="6" value=${text} aria-label=${"Развитие: " + m.name}
          placeholder="Слоя пока нет: он появится после закрытой главы или можно написать свой."
          onInput=${(e) => setDraft(e.target.value)}></textarea>
        <p class="muted memory-hint">Свой текст ставит замок: модель его больше не перезапишет.</p>
        <div class="memory-actions">
          <button disabled=${busy || draft === null || !text.trim() || text === m.text}
            onClick=${async () => { if (await call("layer_edit", { target: m.target, text })) setDraft(null); }}>Сохранить</button>
          ${(() => {
            const prevCount = Math.max(0, (m.versions_count || 0) - 1);
            return html`<button disabled=${busy || prevCount === 0} aria-expanded=${!!versions}
              title=${prevCount === 0 ? "Предыдущих версий пока нет" : `Предыдущих версий: ${prevCount}`}
              onClick=${toggleVersions}>Версии (${prevCount})</button>`;
          })()}
          <button disabled=${busy || !m.text} aria-expanded=${!!chats} onClick=${openTransfer}>Перенести в другой чат…</button>
        </div>
        ${m.text && html`<label class="memory-switch"><input type="checkbox" checked=${m.locked} disabled=${busy}
          onChange=${(e) => call("layer_lock", { target: m.target, locked: e.target.checked })} /> 🔒 Под замком</label>`}
        ${chats && html`<div class="memory-transfer">
          ${chats.length === 0 ? html`<p class="muted">Других чатов с этим персонажем пока нет.</p>` : html`
            <${Select} value=${to} onChange=${(e) => setTo(e.target.value)} aria-label="Чат, куда перенести">
              ${chats.map((c) => html`<option value=${c.chat_id} disabled=${!c.has_messages}>${c.title}${c.memory ? "" : " (память выключена)"}${c.has_messages ? "" : " (пусто)"}</option>`)}
            <//>
            <button disabled=${busy || !to} onClick=${send}>Перенести</button>`}
        </div>`}
        ${versions && html`<ul class="memory-versions">
          ${versions.length === 0 && html`<li class="muted">Предыдущих версий пока нет.</li>`}
          ${versions.map((v, i) => html`<li key=${v.id}>
            <p class="muted">${new Date(v.created_at).toLocaleString()} · ${BY[v.by] || v.by}${i === 0 ? " · сейчас" : ""}</p>
            <p class="memory-preview">${v.text}</p>
            ${i > 0 && html`<button disabled=${busy} onClick=${async () => {
              if (await call("layer_restore", { target: m.target, text_id: v.id })) setVersions(null);
            }}>Вернуть эту</button>`}
          </li>`)}
        </ul>`}
      </div>`}
    </li>`;
  }

  function NowLine({ ui, l, busy, call }) {
    const { html, useState } = ui;
    const [open, setOpen] = useState(false);
    const [draft, setDraft] = useState(null);
    const text = draft ?? l.line;
    const write = async () => {
      const sure = await ui.ask(`Дописать «Сейчас: ${l.line}» в пузырь «${l.title}» лорбука навсегда? Лорбук изменится во всех чатах.`,
        { ok: "Записать", danger: true });
      if (sure && await call("now_write", { block_id: l.block_id })) ui.toast("Записано в лорбук");
    };
    return html`<li class="memory-chapter">
      <button class="memory-row" aria-expanded=${open} onClick=${() => setOpen(!open)}>
        <span class="memory-row-main"><strong>${l.title || "Пузырь"}</strong>
          <span class="muted"> · ${l.book ? l.book + " · " : ""}Сейчас: ${l.line}</span></span>
        ${l.locked && html`<span class="memory-state">🔒</span>`}
      </button>
      ${open && html`<div class="memory-sheet">
        <textarea class="memory-text" rows="3" value=${text} aria-label=${"Сейчас: " + l.title}
          onInput=${(e) => setDraft(e.target.value)}></textarea>
        <div class="memory-actions">
          <button disabled=${busy || draft === null || !text.trim() || text === l.line}
            onClick=${async () => { if (await call("now_edit", { block_id: l.block_id, text })) setDraft(null); }}>Сохранить</button>
          <button class="danger-text" disabled=${busy} onClick=${() => call("now_delete", { block_id: l.block_id })}>Удалить</button>
          <button disabled=${busy} onClick=${write}>Записать в лорбук насовсем</button>
        </div>
      </div>`}
    </li>`;
  }

  // «Слово и нити»: free-form kinds, quick status actions, separate pinned & lock_status
  function Threads({ ui, chatId, tick, embedded, onCloseWindow, refreshBoard }) {
    const { html, useState, useEffect, Select } = ui;
    const [data, setData] = useState(null);
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    const [status, setStatus] = useState("open");
    const [search, setSearch] = useState("");
    const [adding, setAdding] = useState(false);

    const load = async () => {
      try {
        const got = await t.call("threads", { chat_id: chatId });
        setData(got);
        setError("");
      } catch (e) {
        setError(e.message);
      }
    };
    useEffect(() => { load(); }, [chatId, tick]);
    const call = async (action, payload = {}) => {
      setBusy(true);
      try {
        const got = await t.call(action, { chat_id: chatId, ...payload });
        if (got && got.groups) setData(got);
        return got || {};
      } catch (e) {
        ui.toast(e.message, "error");
        return null;
      } finally {
        setBusy(false);
      }
    };
    const undo = async () => {
      if (await call("undo")) { await load(); if (refreshBoard) refreshBoard(); }
    };
    const checkStatuses = async () => {
      const got = await call("threads_check", {});
      if (got && got.checked) {
        ui.toast(`Проверено: обновлено статусов — ${got.checked.changed || 0}, новых — ${got.checked.new || 0}`);
      }
    };
    if (!data) return html`<p class="muted" role=${error ? "alert" : "status"}>${error || "Загрузка…"}</p>`;
    const q = search.trim().toLowerCase();
    const shown = (i) => {
      const matchStatus = status === "deleted"
        ? i.deleted
        : !i.deleted && (status === "all"
          || (status === "open" ? i.status === "active"
            : status === "closed" ? i.status !== "active"
              : i.status === status));
      if (!matchStatus) return false;
      if (!q) return true;
      return [i.kind_label, i.kind, i.quote, i.who_name, i.to_name].some((v) => String(v || "").toLowerCase().includes(q));
    };
    const groups = data.groups.map((g) => ({ ...g, items: g.items.filter(shown) })).filter((g) => g.items.length);
    return html`<div class="memory-chapters" data-slot="memory-threads">
      <div class="memory-toolbar">
        <button disabled=${busy || !data.undo} onClick=${undo}
          title="Отменить последнее ручное изменение">↶ ${data.undo ? "Отменить: " + data.undo : "Отменить"}</button>
        <button aria-expanded=${adding} onClick=${() => setAdding(!adding)}>+ Добавить</button>
        <button disabled=${busy} onClick=${checkStatuses}>Проверить статусы</button>
      </div>
      <${RunErrorsBanner} ui=${ui} failed=${data.runs_failed} label="Слово и нити" busy=${busy}
        onRetry=${async () => {
          if (await call("threads_refresh", { all: false })) {
            ui.toast("Повтор сбойных глав «Слово и нити» запущен в фоне");
            if (refreshBoard) refreshBoard();
          }
        }} />
      <p class="muted memory-hint">${data.on
        ? `Свободные типы записей (клятва, обещание, сделка, долг, тайна, задание…). Закрытые (выполнено / снято) автоматически уходят из промпта. Обработано глав: ${data.runs_done || 0}/${data.runs_total || 0}.`
        : "«Слово и нити» выключены в настройках дополнения: новые записи не появляются и в промпт не идут."}</p>
      ${adding && html`<${ThreadAdd} ui=${ui} data=${data} busy=${busy} call=${call} done=${() => setAdding(false)} />`}
      <div class="memory-filter">
        <${Select} value=${status} onChange=${(e) => setStatus(e.target.value)} aria-label="Статус записей">
          <option value="open">В силе</option>
          <option value="closed">Закрытые</option>
          <option value="all">Все</option>
          ${data.statuses.filter(([s]) => s !== "active").map(([s, label]) => html`<option value=${s}>${label}</option>`)}
          <option value="deleted">Удалённые</option>
        <//>
        <input type="search" class="memory-search" value=${search} placeholder="Поиск по типу, имени или цитате"
          aria-label="Поиск записей" onInput=${(e) => setSearch(e.target.value)} />
      </div>
      ${groups.length === 0 && html`<p class="muted">${data.groups.length ? "Под выбранный фильтр записей не нашлось." : "Записей пока нет."}</p>`}
      ${groups.map((g) => html`<section key=${g.who}>
        <h3 class="memory-label">${g.is_me ? "Я · " + g.name : g.name}</h3>
        <ul class="memory-list">
          ${g.items.map((i) => html`<${ThreadItem} key=${i.id} ui=${ui} i=${i} data=${data} busy=${busy} call=${call}
            embedded=${embedded} onCloseWindow=${onCloseWindow} />`)}
        </ul>
      </section>`)}
    </div>`;
  }

  function PersonSelect({ ui, people, value, onChange, label, anyone }) {
    const { html, Select } = ui;
    return html`<${Select} value=${value} onChange=${(e) => onChange(e.target.value)} aria-label=${label}>
      ${anyone && html`<option value="">всем / миру</option>`}
      ${people.map((p) => html`<option value=${p.target}>${p.is_me ? "Я · " + p.name : p.is_face ? "Лицо · " + p.name : p.name}</option>`)}
    <//>`;
  }

  function KindChips({ ui, current, onPick, suggestions }) {
    const { html } = ui;
    const list = (suggestions && suggestions.length ? suggestions : KIND_CHIPS);
    return html`<div class="memory-chips">
      ${list.map((label) => html`<button type="button" key=${label} class="memory-chip"
        aria-pressed=${String(current || "").toLowerCase() === label.toLowerCase()}
        onClick=${() => onPick(label)}>${label}</button>`)}
    </div>`;
  }

  function ThreadItem({ ui, i, data, busy, call, embedded, onCloseWindow }) {
    const { html, useState, Select } = ui;
    const [open, setOpen] = useState(false);
    const [draft, setDraft] = useState({});
    const value = (key) => (key in draft ? draft[key] : i[key]);
    const set = (key, v) => setDraft({ ...draft, [key]: v });
    const differs = (k) => JSON.stringify(draft[k]) !== JSON.stringify(i[k]);
    const changed = Object.keys(draft).some(differs);
    const save = async () => {
      const payload = {};
      for (const k of Object.keys(draft)) if (differs(k)) payload[k] = draft[k];
      if (await call("thread_edit", { thread_id: i.id, ...payload })) setDraft({});
    };
    const knows = value("knows");
    const toggleKnows = (target, on) => set("knows", on ? [...knows, target] : knows.filter((k) => k !== target));
    const show = () => {
      if (onCloseWindow) onCloseWindow();
      t.showMessage({ id: i.message_id, depth: i.message_no - 1 });
    };
    const kindText = String(value("kind_label") || value("kind") || "");
    return html`<li class=${"memory-chapter" + (i.deleted ? " deleted" : "")}>
      <button class="memory-row" aria-expanded=${open} onClick=${() => setOpen(!open)}>
        <span class="memory-row-main"><strong>${i.pinned ? "📌 " : ""}${i.kind_label}</strong>${i.to_name ? " → " + i.to_name : ""}
          <span class="muted"> · «${i.quote}»</span></span>
        <span class="memory-state">${i.locked ? "🔒 " : ""}${i.deleted ? "удалена" : i.status_label}</span>
      </button>
      ${!i.deleted && html`<div class="memory-quick-actions">
        ${i.status === "active"
          ? html`
            <button type="button" disabled=${busy} onClick=${() => call("thread_status", { thread_id: i.id, status: "kept" })}>✓ Выполнено</button>
            <button type="button" disabled=${busy} onClick=${() => call("thread_status", { thread_id: i.id, status: "broken" })}>✗ Нарушено</button>
            <button type="button" disabled=${busy} onClick=${() => call("thread_status", { thread_id: i.id, status: "dropped" })}>⊘ Снять</button>`
          : html`<button type="button" disabled=${busy} onClick=${() => call("thread_status", { thread_id: i.id, status: "active" })}>↺ Вернуть в силу</button>`}
      </div>`}
      ${open && html`<div class="memory-sheet">
        ${!embedded && i.message_no && i.message_id && html`<button class="memory-link" onClick=${show}>→ к сообщению №${i.message_no}</button>`}
        <label class="memory-label" for=${"thr-" + i.id}>Цитата</label>
        <textarea id=${"thr-" + i.id} class="memory-text" rows="3" value=${value("quote")}
          onInput=${(e) => set("quote", e.target.value)}></textarea>
        <div class="memory-grid">
          <label>Тип записи (свободный)<input value=${kindText} placeholder="клятва, обещание, сделка…"
            aria-label="Тип записи" onInput=${(e) => { setDraft({ ...draft, kind: e.target.value, kind_label: e.target.value }); }} /></label>
          <label>Кому<${PersonSelect} ui=${ui} people=${data.people} value=${value("to_whom")} anyone=${true}
            onChange=${(v) => set("to_whom", v)} label="Кому дано слово" /></label>
          <label>Важность<${Select} value=${String(value("importance"))} aria-label="Важность"
            onChange=${(e) => set("importance", Number(e.target.value))}>
            ${IMPORTANCE.map(([n, label]) => html`<option value=${String(n)}>${label}</option>`)}
          <//></label>
        </div>
        <${KindChips} ui=${ui} current=${kindText} suggestions=${data.suggestions}
          onPick=${(label) => setDraft({ ...draft, kind: label, kind_label: label })} />
        <label class="memory-switch"><input type="checkbox" checked=${Boolean(value("pinned"))} disabled=${busy}
          onChange=${(e) => set("pinned", e.target.checked)} /> 📌 Всегда держать в промпте (ключевое правило/клятва)</label>
        ${(i.is_secret || String(kindText).toLowerCase().includes("тайн")) && html`<fieldset class="memory-knows"><legend>Знают тайну</legend>
          ${data.people.map((p) => html`<label key=${p.target} class="memory-switch"><input type="checkbox"
            checked=${knows.includes(p.target)} disabled=${busy} onChange=${(e) => toggleKnows(p.target, e.target.checked)} />
            ${p.is_me ? "Я · " + p.name : p.name}</label>`)}
        </fieldset>`}
        <div class="memory-actions">
          <button disabled=${busy || !changed} onClick=${save}>Сохранить</button>
          ${i.deleted
            ? html`<button disabled=${busy} onClick=${() => call("thread_restore", { thread_id: i.id })}>Вернуть</button>`
            : html`<button class="danger-text" disabled=${busy} onClick=${() => call("thread_delete", { thread_id: i.id })}>Удалить</button>`}
        </div>
        <label class="memory-switch"><input type="checkbox" checked=${i.locked} disabled=${busy}
          onChange=${(e) => call("thread_lock", { thread_id: i.id, locked: e.target.checked })} /> 🔒 Заморозить формулировку</label>
        <label class="memory-switch"><input type="checkbox" checked=${i.lock_status} disabled=${busy}
          onChange=${(e) => call("thread_status_lock", { thread_id: i.id, locked: e.target.checked })} /> Заморозить статус (не обновлять автоматически)</label>
        ${i.history.length > 0 && html`<ul class="memory-versions">
          ${i.history.map((h) => html`<li key=${h.created_at + h.status}><p class="muted">
            ${new Date(h.created_at).toLocaleString()} · ${h.status_label}${h.message_no ? " · №" + h.message_no : ""}
            · ${h.by === "hand" ? "вручную" : "модель"}${h.note ? " · " + h.note : ""}</p></li>`)}
        </ul>`}
      </div>`}
    </li>`;
  }

  function ThreadAdd({ ui, data, busy, call, done }) {
    const { html, useState } = ui;
    const [kind, setKind] = useState("обещание");
    const [who, setWho] = useState(data.people[0] ? data.people[0].target : "");
    const [to, setTo] = useState("");
    const [quote, setQuote] = useState("");
    const [number, setNumber] = useState("");
    const [pinned, setPinned] = useState(false);
    const add = async () => {
      const n = parseInt(number, 10);
      const payload = { kind, who, to_whom: to, quote, pinned, ...(Number.isInteger(n) && n > 0 ? { number: n } : {}) };
      if (await call("thread_add", payload)) done();
    };
    return html`<div class="memory-sheet memory-chapter">
      <div class="memory-grid">
        <label>Тип записи (любой)<input value=${kind} placeholder="клятва, обещание, сделка…"
          aria-label="Тип записи" onInput=${(e) => setKind(e.target.value)} /></label>
        <label>Кто<${PersonSelect} ui=${ui} people=${data.people} value=${who} onChange=${setWho} label="Кто дал слово" /></label>
        <label>Кому<${PersonSelect} ui=${ui} people=${data.people} value=${to} onChange=${setTo} anyone=${true}
          label="Кому дано слово" /></label>
      </div>
      <${KindChips} ui=${ui} current=${kind} suggestions=${data.suggestions} onPick=${setKind} />
      <label class="memory-switch"><input type="checkbox" checked=${pinned}
        onChange=${(e) => setPinned(e.target.checked)} /> 📌 Всегда в промпте</label>
      <textarea class="memory-text" rows="3" value=${quote} aria-label="Цитата" placeholder="Точные слова из чата"
        onInput=${(e) => setQuote(e.target.value)}></textarea>
      <div class="memory-field">
        <input type="text" inputmode="numeric" value=${number} placeholder="№ сообщения (можно пусто)"
          aria-label="Номер сообщения" onInput=${(e) => setNumber(e.target.value.replace(/\D/g, ""))} />
        <button disabled=${busy || !who || !kind.trim() || quote.trim().length < 3} onClick=${add}>Добавить</button>
      </div>
    </div>`;
  }

  // «Лица»: side-character mini-cards
  function Faces({ ui, chatId, tick, embedded, onCloseWindow, refreshBoard }) {
    const { html, useState, useEffect, Select } = ui;
    const [data, setData] = useState(null);
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    const [all, setAll] = useState(false);
    const [query, setQuery] = useState("");
    const [adding, setAdding] = useState(false);

    const load = async () => {
      try {
        const got = await t.call("faces", { chat_id: chatId, all, query });
        setData(got);
        setError("");
      } catch (e) {
        setError(e.message);
      }
    };
    useEffect(() => {
      const timer = setTimeout(load, query ? 250 : 0);
      return () => clearTimeout(timer);
    }, [chatId, tick, all, query]);
    const call = async (action, payload = {}) => {
      setBusy(true);
      try {
        const got = await t.call(action, { chat_id: chatId, all, query, ...payload });
        if (got && got.faces) setData(got);
        return got || {};
      } catch (e) {
        ui.toast(e.message, "error");
        return null;
      } finally {
        setBusy(false);
      }
    };
    const undo = async () => {
      if (await call("undo")) { await load(); if (refreshBoard) refreshBoard(); }
    };
    const refreshFaces = async (all) => {
      if (await call("faces_refresh", { all })) {
        ui.toast(all ? "Поиск и обновление лиц запущены в фоне" : "Повтор сбойных глав лиц запущен");
        if (refreshBoard) refreshBoard();
      }
    };
    if (!data) return html`<p class="muted" role=${error ? "alert" : "status"}>${error || "Загрузка…"}</p>`;
    return html`<div class="memory-chapters" data-slot="memory-faces">
      <div class="memory-toolbar">
        <button disabled=${busy || !data.undo} onClick=${undo}
          title="Отменить последнее ручное изменение">↶ ${data.undo ? "Отменить: " + data.undo : "Отменить"}</button>
        <button aria-expanded=${adding} onClick=${() => setAdding(!adding)}>+ Добавить лицо</button>
        <button disabled=${busy} onClick=${() => refreshFaces(!(data.runs_failed && data.runs_failed.length))}>
          ${data.runs_failed && data.runs_failed.length ? "Повторить сбои" : "Найти / обновить"}
        </button>
      </div>
      <${RunErrorsBanner} ui=${ui} failed=${data.runs_failed} label="Лица" busy=${busy}
        onRetry=${() => refreshFaces(false)} />
      <p class="muted memory-hint">${data.on
        ? `Мини-карточки второстепенных персонажей без отдельной карточки (до ${data.tokens} т.). Обработано глав: ${data.runs_done || 0}/${data.runs_total || 0}.`
        : "«Второстепенные лица» выключены в настройках дополнения: новые мини-карточки не появляются и в промпт не идут."}</p>
      ${adding && html`<${FaceAdd} ui=${ui} busy=${busy} call=${call} done=${() => setAdding(false)} />`}
      <div class="memory-filter">
        <input type="search" class="memory-search" value=${query} placeholder="Поиск по имени и тексту"
          aria-label="Поиск лиц" onInput=${(e) => setQuery(e.target.value)} />
        <${Select} value=${all ? "all" : "chat"} onChange=${(e) => setAll(e.target.value === "all")} aria-label="Какие лица показать">
          <option value="chat">В этом чате</option>
          <option value="all">Все лица (${data.total})</option>
        <//>
      </div>
      ${data.faces.length === 0 && html`<p class="muted">${query ? "По этому запросу ничего не нашлось." : all ? "Лиц пока нет."
        : "В этом чате второстепенных лиц пока нет. Они появляются после закрытых глав или по кнопке «+ Добавить лицо»."}</p>`}
      <ul class="memory-list">
        ${data.faces.map((f) => html`<${FaceItem} key=${f.id} ui=${ui} chatId=${chatId} f=${f} faces=${data.faces}
          busy=${busy} call=${call} embedded=${embedded} onCloseWindow=${onCloseWindow} />`)}
      </ul>
    </div>`;
  }

  function FaceAdd({ ui, busy, call, done }) {
    const { html, useState } = ui;
    const [name, setName] = useState("");
    const [aliases, setAliases] = useState("");
    const [card, setCard] = useState("");
    const submit = async () => {
      const res = await call("face_add", {
        name: name.trim(),
        aliases: aliases.split(",").map((a) => a.trim()).filter(Boolean),
        card: card.trim(),
      });
      if (res) done();
    };
    return html`<div class="memory-sheet memory-chapter">
      <div class="memory-grid">
        <label>Имя / роль<input value=${name} placeholder="Например: Трактирщик Ганс" aria-label="Имя лица"
          onInput=${(e) => setName(e.target.value)} /></label>
        <label>Другие имена<input value=${aliases} placeholder="через запятую" aria-label="Другие имена лица"
          onInput=${(e) => setAliases(e.target.value)} /></label>
      </div>
      <textarea class="memory-text" rows="4" value=${card} aria-label="Описание лица"
        placeholder="Кто это, как выглядит и говорит, как связан с героями."
        onInput=${(e) => setCard(e.target.value)}></textarea>
      <div class="memory-actions">
        <button disabled=${busy || !name.trim() || !card.trim()} onClick=${submit}>Создать мини-карточку</button>
      </div>
    </div>`;
  }

  function FaceItem({ ui, chatId, f, faces, busy, call, embedded, onCloseWindow }) {
    const { html, useState, Select } = ui;
    const [open, setOpen] = useState(false);
    const [draft, setDraft] = useState({});
    const [versions, setVersions] = useState(null);
    const [into, setInto] = useState("");
    const aliasText = (list) => list.join(", ");
    const original = (key) => (key === "aliases" ? aliasText(f.aliases) : f[key]);
    const value = (key) => (key in draft ? draft[key] : original(key));
    const set = (key, v) => setDraft({ ...draft, [key]: v });
    const changed = Object.keys(draft).some((k) => draft[k] !== original(k));
    const others = faces.filter((x) => x.id !== f.id && !x.deleted);
    const save = async () => {
      const payload = {};
      if ("name" in draft) payload.name = draft.name;
      if ("card" in draft) payload.card = draft.card;
      if ("aliases" in draft) payload.aliases = draft.aliases.split(",").map((a) => a.trim()).filter(Boolean);
      if (await call("face_edit", { face_id: f.id, ...payload })) setDraft({});
    };
    const toggleVersions = async () => {
      if (versions) { setVersions(null); return; }
      try { setVersions((await t.call("face_versions", { chat_id: chatId, face_id: f.id })).versions); }
      catch (e) { ui.toast(e.message, "error"); }
    };
    const merge = async () => {
      const target = others.find((x) => x.id === into);
      if (!target) return;
      const sure = await ui.ask(`Объединить «${f.name}» с «${target.name}»? Останется одна мини-карточка «${target.name}».`,
        { ok: "Объединить", danger: true });
      if (sure && await call("face_merge", { face_id: f.id, into_id: target.id })) setInto("");
    };
    const makeReal = async () => {
      const sure = await ui.ask(`Сделать «${f.name}» настоящим персонажем?`, { ok: "Сделать" });
      if (!sure) return;
      const got = await call("face_make_real", { face_id: f.id });
      if (got && got.made) {
        ui.toast(`Персонаж «${got.made.name}» создан`);
        if (!embedded && onCloseWindow) {
          onCloseWindow();
          t.openCharacter(got.made.character_id);
        }
      }
    };
    const chips = [f.favourite && "★", f.locked && "🔒", f.deleted ? "удалено" : !f.in_use && "не в этом чате",
      f.character_name && "персонаж"].filter(Boolean).join(" ");
    return html`<li class=${"memory-chapter" + (f.deleted ? " deleted" : "")}>
      <button class="memory-row" aria-expanded=${open} onClick=${() => setOpen(!open)}>
        <span class="memory-row-main"><strong>${f.name}</strong>
          <span class="muted">${f.aliases.length ? " · " + f.aliases.join(", ") : ""} · ${f.card}</span></span>
        ${chips && html`<span class="memory-state">${chips}</span>`}
      </button>
      ${open && html`<div class="memory-sheet">
        <p class="muted">${f.by === "hand" ? "вручную" : "модель"} · чатов: ${f.chats}${f.first_no ? " · здесь впервые №" + f.first_no : ""}${f.character_name ? " · настоящий персонаж: " + f.character_name : ""}</p>
        <div class="memory-grid">
          <label>Имя<input value=${value("name")} aria-label="Имя" onInput=${(e) => set("name", e.target.value)} /></label>
          <label>Другие имена<input value=${value("aliases")} aria-label="Другие имена через запятую"
            placeholder="через запятую" onInput=${(e) => set("aliases", e.target.value)} /></label>
        </div>
        <textarea class="memory-text" rows="5" value=${value("card")} aria-label=${"Мини-карточка: " + f.name}
          onInput=${(e) => set("card", e.target.value)}></textarea>
        <p class="muted memory-hint">Своя правка ставит замок: модель эту карточку больше не меняет.</p>
        <div class="memory-actions">
          <button disabled=${busy || !changed || !String(value("name")).trim() || !String(value("card")).trim()}
            onClick=${save}>Сохранить</button>
          ${(() => {
            const prevCount = Math.max(0, (f.versions_count || 0) - 1);
            return html`<button disabled=${busy || prevCount === 0} aria-expanded=${!!versions}
              title=${prevCount === 0 ? "Предыдущих версий пока нет" : `Предыдущих версий: ${prevCount}`}
              onClick=${toggleVersions}>Версии (${prevCount})</button>`;
          })()}
          ${f.character_id
            ? (!embedded && html`<button disabled=${busy} onClick=${() => { if (onCloseWindow) onCloseWindow(); t.openCharacter(f.character_id); }}>Открыть персонажа</button>`)
            : html`<button disabled=${busy || f.deleted} onClick=${makeReal}>Сделать настоящим персонажем</button>`}
          ${f.deleted
            ? html`<button disabled=${busy} onClick=${() => call("face_undelete", { face_id: f.id })}>Вернуть</button>`
            : html`<button class="danger-text" disabled=${busy} onClick=${() => call("face_delete", { face_id: f.id })}>Удалить</button>`}
        </div>
        <label class="memory-switch"><input type="checkbox" checked=${f.favourite} disabled=${busy}
          onChange=${(e) => call("face_favourite", { face_id: f.id, favourite: e.target.checked })} /> ★ Любимое: во всех чатах, где его назовут</label>
        <label class="memory-switch"><input type="checkbox" checked=${f.in_use} disabled=${busy}
          onChange=${(e) => call("face_use", { face_id: f.id, in_use: e.target.checked })} /> Использовать в этом чате</label>
        <label class="memory-switch"><input type="checkbox" checked=${f.locked} disabled=${busy}
          onChange=${(e) => call("face_lock", { face_id: f.id, locked: e.target.checked })} /> 🔒 Под замком</label>
        ${others.length > 0 && html`<div class="memory-transfer">
          <${Select} value=${into} onChange=${(e) => setInto(e.target.value)} aria-label="С каким лицом объединить">
            <option value="">Объединить с…</option>
            ${others.map((x) => html`<option value=${x.id}>${x.name}</option>`)}
          <//>
          <button disabled=${busy || !into} onClick=${merge}>Объединить</button>
        </div>`}
        ${versions && html`<ul class="memory-versions">
          ${versions.length === 0 && html`<li class="muted">Предыдущих версий пока нет.</li>`}
          ${versions.map((v, i) => html`<li key=${v.id}>
            <p class="muted">${new Date(v.created_at).toLocaleString()} · ${v.by === "hand" ? "вручную" : "модель"}${i === 0 ? " · сейчас" : ""}</p>
            <p class="memory-preview"><strong>${v.name}</strong>${v.aliases.length ? " (" + v.aliases.join(", ") + ")" : ""}: ${v.card}</p>
            ${i > 0 && html`<button disabled=${busy} onClick=${async () => {
              if (await call("face_restore", { face_id: f.id, version_id: v.id })) setVersions(null);
            }}>Вернуть эту</button>`}
          </li>`)}
        </ul>`}
      </div>`}
    </li>`;
  }

  function priceLines(e) {
    const lines = [];
    if (e.steps) for (const s of e.steps) lines.push(`${s.name}: ${s.count} запр.`);
    if (e.embed_tokens) lines.push(`векторы: ${e.embed_tokens} токенов`);
    return lines;
  }

  function Bulk({ ui, chatId, state, busy, setBusy, onDone }) {
    const { html, useState, useEffect } = ui;
    const [info, setInfo] = useState(null);
    const load = async () => {
      try { const got = await t.call("bulk_state", { chat_id: chatId }); setInfo(got); } catch (e) { /* empty */ }
    };
    const job = state && state.job;
    useEffect(() => { load(); }, [chatId, chaptersTick, job && job.running, job && job.queued, job && job.done, job && job.note]);
    const start = async () => {
      setBusy(true);
      try {
        const e = await t.call("bulk_estimate", { chat_id: chatId });
        if (!e.steps.length && !e.embed_tokens) {
          if (e.off && e.off.length) {
            ui.toast(`Нечего разбирать: выключено в настройках дополнения (${e.off.join(", ")}).`);
          } else {
            ui.toast("Этот чат уже весь разобран.");
          }
          return;
        }
        if (e.requests > 0 && !state.models_allowed) {
          ui.toast("Разрешите дополнению «Память++» доступ к моделям в Настройки → Дополнения.", "error");
          return;
        }
        const hint = [...priceLines(e), e.off.length ? "Выключено: " + e.off.join(", ") : ""].filter(Boolean).join("\n");
        const ok = await ui.ask(`Разобрать весь чат? Запросы: ${e.requests}, оценка: ${e.price_text}`, { ok: "Начать", hint });
        if (!ok) return;
        const started = await t.call("bulk_start", { chat_id: chatId, confirmed: true });
        setInfo(started);
        if (started && started.warning) ui.toast(started.warning, "error");
        else ui.toast("Разбор чата запущен в фоне");
        if (onDone) onDone();
      } catch (e) {
        ui.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
    };
    const stop = async () => {
      setBusy(true);
      try {
        setInfo(await t.call("bulk_stop", { chat_id: chatId }));
        ui.toast("Остановлено, очередь очищена");
        if (onDone) onDone();
      } catch (e) { ui.toast(e.message, "error"); } finally { setBusy(false); }
    };
    const bulkOn = Boolean(info && info.on);
    const jobRunning = Boolean(job && (job.running || job.queued));
    const queuedCount = (state && state.queued_count) || (info && info.queued_count) || 0;
    const canStop = bulkOn || jobRunning || queuedCount > 0;
    const stepsText = info && Array.isArray(info.steps) && info.steps.length
      ? info.steps.map((s) => `${s.name}: ${s.done}/${s.total}`).join(" · ")
      : "";
    const spentText = info && info.spent && info.spent.text ? info.spent.text : "";
    if (!state.enabled && !canStop) return null;
    if (canStop) {
      return html`<div class="memory-bulk" data-slot="memory-bulk">
        <button disabled=${busy} onClick=${stop}>${bulkOn ? "Остановить разбор" : "Остановить и очистить очередь"}</button>
        <p class="muted memory-hint">${stepsText || "Идёт обработка…"}${queuedCount ? ` · в очереди: ${queuedCount}` : ""}${info && info.failed ? ` (с ошибкой: ${info.failed})` : ""}${spentText ? " · " + spentText : ""}.</p>
      </div>`;
    }
    return html`<div class="memory-bulk" data-slot="memory-bulk">
      <button disabled=${busy} onClick=${start}>Разобрать весь чат…</button>
      ${info && !bulkOn && spentText && html`<p class="muted memory-hint">Прошлый разбор: ${stepsText ? stepsText + " · " : ""}${spentText}</p>`}
    </div>`;
  }

  function Chapters({ ui, chatId, view, open, setOpen, busy, call, activity, embedded, onCloseWindow }) {
    const { html, useState } = ui;
    const [number, setNumber] = useState("");
    const [title, setTitle] = useState({});
    const [gist, setGist] = useState({});
    const n = parseInt(number, 10);
    const hasNumber = Number.isInteger(n) && n > 0;
    const ask = async (text, ok) => ui.ask(text, { ok, danger: true });
    const chip = { raw: view.summaries_on ? "без пересказа" : "", summarized: "пересказ", stale: "устарела",
      failed: "ошибка", deleted: "удалена" };
    const canResummarizeAll = view.chapters.some((c) => c.state !== "deleted" && !c.locked);
    const resummarizeAll = async () => {
      const ok = await ui.ask(
        "Пересказать заново все разблокированные главы этого чата? Предыдущие пересказы останутся в «Версиях».",
        { ok: "Пересказать все" },
      );
      if (!ok) return;
      const got = await call("resummarize_all");
      if (got) {
        if (got.warning) ui.toast(got.warning, "error");
        else ui.toast(`В очередь на пересказ поставлено глав: ${got.queued || 0}`);
      }
    };
    return html`<div class="memory-chapters">
      <div class="memory-toolbar">
        <button disabled=${busy || !view.undo} onClick=${() => call("undo")}
          title="Отменить последнее ручное изменение глав">↶ ${view.undo ? "Отменить: " + view.undo : "Отменить"}</button>
        <button disabled=${busy || !canResummarizeAll} onClick=${resummarizeAll}
          title=${canResummarizeAll ? "Поставить все разблокированные главы в очередь на пересказ" : "Нет глав для пересказа"}>Пересказать все главы заново</button>
      </div>
      <${Plot} ui=${ui} chatId=${chatId} view=${view} busy=${busy} call=${call} />
      <${Members} ui=${ui} chatId=${chatId} view=${view} busy=${busy} />
      ${view.chapters.length === 0 && html`<p class="muted">Глав пока нет. Сообщений без главы: ${view.open.count}.</p>`}
      <ul class="memory-list">
        ${view.chapters.map((c) => {
          const isActive = Boolean(c.active || (activity && activity.chapter_id === c.id));
          return html`<li key=${c.id} class=${"memory-chapter " + c.state + (isActive ? " working" : "")} data-state=${c.state}>
          <button class="memory-row" aria-expanded=${open === c.id} onClick=${() => setOpen(open === c.id ? "" : c.id)}>
            <span class="memory-row-main"><strong>${c.number ? "Глава " + c.number : "Глава (удалена)"}</strong>
              <span class="muted"> · №${c.first_no}–№${c.last_no}${c.title ? " · " + c.title : ""}</span></span>
            ${(isActive || c.queued || chip[c.state] || c.locked) && html`<span class=${"memory-state" + (isActive ? " active" : "")}>${c.locked ? "🔒 " : ""}${isActive ? "⏳ в работе…" : c.queued ? `в очереди (#${c.queue_pos || 1})` : (chip[c.state] || "")}</span>`}
          </button>
          ${open === c.id && html`<div class="memory-sheet">
            <p class="muted">${c.count} сообщений. Граница: ${c.reason || "—"}${c.by === "hand" ? " (вручную)" : c.by === "model" ? " (модель)" : ""}.</p>
            <p class="memory-preview">${c.preview}</p>
            <${Summary} ui=${ui} chatId=${chatId} c=${c} busy=${busy} call=${call} />
            ${c.chunks && c.chunks.length > 0 && html`<details class="memory-diag" data-slot="memory-chunks">
              <summary>Чанки (${c.chunks.length})</summary>
              <ul class="memory-chunks-list">
                ${c.chunks.map((ch) => html`<li key=${ch.id || ch.idx} class="memory-chunk-item">
                  <div class="memory-chunk-head">
                    <span><strong>Чанк ${ch.idx}</strong> · №${ch.first_no}–№${ch.last_no} <span class="muted">(${ch.msg_count} сообщ.)</span></span>
                    ${!embedded && ch.first_id && html`<button type="button" class="memory-link"
                      onClick=${() => { if (onCloseWindow) onCloseWindow(); t.showMessage({ id: ch.first_id, depth: ch.first_no - 1 }); }}>→ к №${ch.first_no}</button>`}
                  </div>
                  <p class="memory-preview">${ch.text}</p>
                </li>`)}
              </ul>
            </details>`}
            <div class="memory-field">
              <input value=${title[c.id] ?? c.title} placeholder="Название главы" aria-label="Название главы"
                onInput=${(e) => setTitle({ ...title, [c.id]: e.target.value })} />
              <button disabled=${busy || (title[c.id] ?? c.title) === c.title}
                onClick=${() => call("edit", { chapter_id: c.id, title: title[c.id] })}>Сохранить</button>
            </div>
            <div class="memory-field">
              <input value=${gist[c.id] ?? c.gist ?? ""} placeholder="Строка для оглавления (1-2 предложения)"
                aria-label="Строка для оглавления"
                onInput=${(e) => setGist({ ...gist, [c.id]: e.target.value })} />
              <button disabled=${busy || (gist[c.id] ?? c.gist ?? "") === (c.gist ?? "")}
                onClick=${() => call("edit", { chapter_id: c.id, gist: gist[c.id] })}>Сохранить</button>
            </div>
            <label class="memory-switch"><input type="checkbox" checked=${c.whole} disabled=${busy}
              onChange=${(e) => call("edit", { chapter_id: c.id, whole: e.target.checked })} />
              Вся глава в ответ, когда найдена</label>
            ${c.state === "stale" && html`<button disabled=${busy} onClick=${() => call("accept", { chapter_id: c.id })}>
              Принять изменения текста</button>`}
            <div class="memory-field">
              <input type="text" inputmode="numeric" value=${number} placeholder="№ сообщения" aria-label="Номер сообщения"
                onInput=${(e) => setNumber(e.target.value.replace(/\D/g, ""))} />
            </div>
            <div class="memory-actions">
              <button disabled=${busy || !hasNumber || c.state === "deleted"}
                onClick=${() => call("split", { number: n })}>Разрезать перед №</button>
              <button disabled=${busy || !hasNumber || c.state === "deleted"}
                onClick=${() => call("move_border", { chapter_id: c.id, number: n })}>Начало главы — с №</button>
              <button disabled=${busy || c.state === "deleted"}
                onClick=${() => call("merge", { chapter_id: c.id })}>Склеить со следующей</button>
              ${c.state === "deleted"
                ? html`<button disabled=${busy} onClick=${() => call("restore", { chapter_id: c.id })}>Вернуть</button>`
                : html`<button class="danger-text" disabled=${busy} onClick=${async () => {
                  if (await ask("Удалить главу? Её можно вернуть.", "Удалить")) call("remove", { chapter_id: c.id });
                }}>Удалить</button>`}
            </div>
          </div>`}
        </li>`;
        })}
      </ul>
      ${view.chapters.length > 0 && html`<p class="muted">Без главы: ${view.open.count} сообщений (последние).</p>`}
    </div>`;
  }

  function Summary({ ui, chatId, c, busy, call }) {
    const { html, useState } = ui;
    const [draft, setDraft] = useState(null);
    const [versions, setVersions] = useState(null);
    const text = draft ?? c.summary;
    const loadVersions = async () => {
      try {
        setVersions((await t.call("summary_versions", { chat_id: chatId, chapter_id: c.id })).versions);
      } catch (e) {
        ui.toast(e.message, "error");
      }
    };
    if (c.state === "deleted") return null;
    return html`<div class="memory-summary">
      <label class="memory-label" for=${"sum-" + c.id}>Пересказ${c.summary_by === "hand" ? " (вручную)" : ""}</label>
      ${c.error && html`<div class="memory-error-banner" role="alert"><p>Не вышло (попыток: ${c.tries}): ${c.error}</p></div>`}
      <textarea id=${"sum-" + c.id} class="memory-text" rows="5" value=${text}
        placeholder=${c.summary ? "" : "Пересказа пока нет. Можно написать свой: он будет под замком."}
        onInput=${(e) => setDraft(e.target.value)}></textarea>
      <p class="muted memory-hint">Свой текст ставит замок: модель его больше не перезапишет.</p>
      <div class="memory-actions">
        <button disabled=${busy || draft === null || !text.trim() || text === c.summary}
          onClick=${async () => { await call("summary_edit", { chapter_id: c.id, text }); setDraft(null); }}>Сохранить</button>
        <button disabled=${busy || c.locked || c.queued}
          title=${c.locked ? "Сначала снимите замок" : c.queued ? "Глава уже в очереди на пересказ" : "Пересказать эту главу моделью ещё раз"}
          onClick=${async () => {
            const got = await call("resummarize", { chapter_id: c.id });
            if (got) {
              if (got.warning) ui.toast(got.warning, "error");
              else ui.toast("Глава поставлена в очередь на пересказ");
            }
          }}>${c.queued ? "В очереди…" : "Пересказать заново"}</button>
        ${(() => {
          const prevCount = Math.max(0, (c.versions_count || 0) - 1);
          return html`<button disabled=${busy || prevCount === 0} aria-expanded=${!!versions}
            title=${prevCount === 0 ? "Предыдущих версий пока нет" : `Предыдущих версий: ${prevCount}`}
            onClick=${() => (versions ? setVersions(null) : loadVersions())}>Версии (${prevCount})</button>`;
        })()}
      </div>
      ${c.summary && html`<label class="memory-switch"><input type="checkbox" checked=${c.locked} disabled=${busy}
        onChange=${(e) => call("summary_lock", { chapter_id: c.id, locked: e.target.checked })} />
        🔒 Под замком</label>`}
      ${versions && html`<ul class="memory-versions">
        ${versions.length === 0 && html`<li class="muted">Предыдущих версий пока нет.</li>`}
        ${versions.map((v) => html`<li key=${v.id}>
          <p class="muted">${new Date(v.created_at).toLocaleString()} · ${v.by === "hand" ? "вручную" : "модель"}${v.current ? " · сейчас" : ""}</p>
          <p class="memory-preview">${v.text}</p>
          ${!v.current && html`<button disabled=${busy} onClick=${async () => {
            await call("summary_restore", { text_id: v.id }); setVersions(null);
          }}>Вернуть эту</button>`}
        </li>`)}
      </ul>`}
    </div>`;
  }

  function Plot({ ui, chatId, view, busy, call }) {
    const { html, useState } = ui;
    const [open, setOpen] = useState(false);
    const [draft, setDraft] = useState(null);
    const [versions, setVersions] = useState(null);
    const plot = view.plot;
    const text = draft ?? (plot ? plot.text : "");
    const toggleVersions = async () => {
      if (versions) { setVersions(null); return; }
      try { setVersions((await t.call("plot_versions", { chat_id: chatId })).versions); }
      catch (e) { ui.toast(e.message, "error"); }
    };
    return html`<section class="memory-plot memory-chapter">
      <button class="memory-row" aria-expanded=${open} onClick=${() => setOpen(!open)}>
        <span class="memory-row-main"><strong>Сюжет до сих пор</strong>
          <span class="muted"> · ${plot ? (plot.locked ? "🔒 " : "") + (plot.by === "hand" ? "вручную" : "по пересказам") : "ещё нет"}</span></span>
      </button>
      ${open && html`<div class="memory-sheet">
        <p class="muted">Идёт в промпт, когда что-то не влезло в окно модели; также подставляется в {{summary}}.</p>
        <textarea class="memory-text" rows="6" value=${text} aria-label="Сюжет до сих пор"
          placeholder="Сюжета пока нет: он собирается из пересказов глав."
          onInput=${(e) => setDraft(e.target.value)}></textarea>
        <div class="memory-actions">
          <button disabled=${busy || draft === null || !text.trim()}
            onClick=${async () => { await call("plot_edit", { text }); setDraft(null); }}>Сохранить</button>
          <button disabled=${busy || !!(plot && plot.locked)} onClick=${() => call("plot_rebuild")}
            title=${plot && plot.locked ? "Сначала снимите замок" : "Собрать заново из пересказов глав"}>Пересобрать</button>
          ${(() => {
            const prevCount = plot ? Math.max(0, (plot.versions_count || 0) - 1) : 0;
            return html`<button disabled=${busy || prevCount === 0} aria-expanded=${!!versions}
              title=${prevCount === 0 ? "Предыдущих версий пока нет" : `Предыдущих версий: ${prevCount}`}
              onClick=${toggleVersions}>Версии (${prevCount})</button>`;
          })()}
        </div>
        ${plot && html`<label class="memory-switch"><input type="checkbox" checked=${plot.locked} disabled=${busy}
          onChange=${(e) => call("plot_lock", { locked: e.target.checked })} /> 🔒 Под замком</label>`}
        ${versions && html`<ul class="memory-versions">${versions.map((v) => html`<li key=${v.id}>
          <p class="muted">${new Date(v.created_at).toLocaleString()} · ${v.by === "hand" ? "вручную" : "модель"}</p>
          <p class="memory-preview">${v.text}</p>
          ${plot && v.id !== plot.id && html`<button disabled=${busy} onClick=${async () => {
            await call("plot_restore", { text_id: v.id }); setVersions(null);
          }}>Вернуть эту</button>`}
        </li>`)}</ul>`}
      </div>`}
    </section>`;
  }

  function Members({ ui, chatId, view, busy }) {
    const { html, useState, useEffect } = ui;
    const [open, setOpen] = useState(false);
    const [members, setMembers] = useState(null);
    useEffect(() => { setMembers(null); }, [chatId]);
    const list = members || view.members || [];
    if (list.length === 0) return null;
    const set = async (m, key, value) => {
      try {
        setMembers((await t.call("member_set", { chat_id: chatId, character_id: m.character_id, [key]: value })).members);
      } catch (e) {
        ui.toast(e.message, "error");
      }
    };
    return html`<section class="memory-chapter">
      <button class="memory-row" aria-expanded=${open} onClick=${() => setOpen(!open)}>
        <span class="memory-row-main"><strong>Участники</strong><span class="muted"> · ${list.length}</span></span>
      </button>
      ${open && html`<div class="memory-sheet">
        <p class="muted">В групповом чате персонаж получает только главы, где он был. «Помнит всё»: все главы. «Не наслаивать»: без слоя «Развитие».</p>
        ${list.map((m) => html`<div key=${m.character_id} class="memory-member">
          <strong>${m.name}</strong>
          <label class="memory-switch"><input type="checkbox" checked=${m.remembers_all} disabled=${busy}
            onChange=${(e) => set(m, "remembers_all", e.target.checked)} /> Помнит всё</label>
          <label class="memory-switch"><input type="checkbox" checked=${m.no_layer} disabled=${busy}
            onChange=${(e) => set(m, "no_layer", e.target.checked)} /> Не наслаивать</label>
        </div>`)}
      </div>`}
    </section>`;
  }

  // chapter borders above messages
  t.messageDivider((message) => {
    if (!mine() || !cache.view) return null;
    const c = cache.view.chapters.find((x) => x.first_id === message.id && x.state !== "deleted");
    if (!c) return null;
    return {
      label: `Глава ${c.number}${c.title ? " · " + c.title : ""}`,
      title: `${c.reason || "граница главы"}. Нажмите, чтобы открыть главу`,
      state: c.state === "stale" ? "stale" : "",
      onClick: () => { focusId = c.id; win.open(); },
    };
  });

  t.messageMenu({
    label: "Новая глава отсюда",
    icon: "🧠",
    show: (message) => !!(mine() && cache.state && cache.state.enabled) && message.role !== "system"
      && !(cache.view && cache.view.chapters.some((c) => c.first_id === message.id && c.state !== "deleted")),
    onClick: async (message) => {
      try {
        const view = await t.call("split", { chat_id: t.chatId(), message_id: message.id });
        cache = { ...cache, view };
        t.toast("Новая глава начинается здесь. Отменить: окно «Память» → ↶");
        reload();
      } catch (e) {
        t.toast(e.message);
      }
    },
  });

  t.status(() => {
    const job = mine() && cache.state && cache.state.enabled ? cache.job : null;
    if (!job || !(job.running || job.queued || job.error)) return null;
    const text = job.error ? "Память: ошибка" : job.paused ? "Память: пауза"
      : job.total ? `Память: ${job.done}/${job.total}${job.note ? " · " + job.note : ""}` : "Память: считаю…";
    return { text, title: job.error || "Фоновая работа памяти. Нажмите, чтобы открыть окно", state: job.error ? "error" : "wait",
      onClick: () => win.open() };
  });

  t.on("job", (event) => {
    if (event.owner !== t.id) return;
    chaptersTick += 1;
    if (event.key === "chat:" + t.chatId()) {
      cache = { ...cache, chatId: t.chatId(), job: event };
      if (cache.state) cache = { ...cache, state: { ...cache.state, job: event } };
      t.refresh();
      if (!event.running && !event.queued) reload();
    } else {
      t.refresh();
    }
  });
  t.on("chat", () => { cache = { chatId: "", view: null, state: null, job: null }; reload(); });
  t.on("message", () => { setTimeout(reload, 2500); });
  t.onNotice("chapters", () => { chaptersTick += 1; reload(); });
  t.onNotice("activity", (data) => {
    if (data && data.chat_id === t.chatId()) {
      cache = { ...cache, activity: data.activity || null };
      if (cache.state) cache = { ...cache, state: { ...cache.state, activity: data.activity || null } };
      if (cache.view) cache = { ...cache, view: { ...cache.view, activity: data.activity || null } };
    }
    chaptersTick += 1;
    t.refresh();
  });
  t.onNotice("log", () => { logsTick += 1; t.refresh(); });
  t.onNotice("layers", (data) => {
    if (!data || data.chat_id === t.chatId()) { layersTick += 1; t.refresh(); }
  });
  t.onNotice("threads", (data) => {
    if (!data || data.chat_id === t.chatId()) { threadsTick += 1; t.refresh(); }
  });
  t.onNotice("faces", () => { facesTick += 1; t.refresh(); });

  t.composerButton({
    icon: "🧠",
    title: "Память++: окно памяти этого чата",
    show: () => !!t.chatId(),
    onClick: () => { if (t.chatId()) win.open(); },
  });
  reload();
}
