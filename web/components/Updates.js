// Settings → Основное → «Обновление программы»: shows the installed version, «Проверить обновления» asks the
// server to look (one fetch; nothing changes) and lists what is new in plain words, «Обновить» makes a copy of
// the data, brings the new version in and restarts the app. The server refuses with a plain reason when it
// cannot (not a git install, own edits in the program's files, diverged, no network, a reply being written).
// After the update this component waits for the app to come back (a different `boot` id from GET /updates)
// and reloads the page by itself. When the app was not started by start.sh / start.bat it cannot restart
// itself: it says so and what to do, and still reloads the page once the person has started it.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.mjs";
import { api } from "../core/api.js";
import { ask } from "./Dialogs.js";
import { Icon } from "./Icon.js";
import { Select } from "./Select.js";

const WAIT_MS = 5 * 60 * 1000;

function formatVersionLabel(v) {
  const tags = v.tags?.length ? ` [${v.tags.join(", ")}]` : "";
  const cur = v.current ? " · текущая" : "";
  const subj = v.subject ? ` — ${v.subject}` : "";
  return `${v.date} · ${v.commit}${tags}${subj}${cur}`;
}

export function Updates({ onError }) {
  const [info, setInfo] = useState(null);
  const [found, setFound] = useState(null);
  const [busy, setBusy] = useState("");
  const [loadingVersions, setLoadingVersions] = useState(false);
  const [after, setAfter] = useState(null); // { kind: "update"|"rollback", restart, from, to, detached, gaveUp }
  const [versionsData, setVersionsData] = useState(null);
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [selectedRef, setSelectedRef] = useState("");
  const timer = useRef(null);

  useEffect(() => { api.get("/updates").then(setInfo).catch(() => {}); return () => clearInterval(timer.current); }, []);

  const loadVersions = async () => {
    setLoadingVersions(true);
    try {
      const res = await api.get("/updates/versions");
      setVersionsData(res);
      const fallback = res.versions?.find((v) => !v.current)?.hash || res.current || "";
      setSelectedRef((prev) => (res.versions?.some((v) => v.hash === prev) ? prev : fallback));
    } catch (e) {
      onError(e.message);
    }
    setLoadingVersions(false);
  };

  const toggleVersions = (e) => {
    const open = e.currentTarget.open;
    setVersionsOpen(open);
    if (open && !versionsData) loadVersions();
  };

  const check = async () => {
    setBusy("check");
    try { setFound(await api.post("/updates/check")); } catch (e) { onError(e.message); }
    setBusy("");
  };

  const waitForReturn = (bootBefore) => {
    const started = Date.now();
    clearInterval(timer.current);
    timer.current = setInterval(async () => {
      try {
        const now = await api.get("/updates");
        if (now.boot && now.boot !== bootBefore) { clearInterval(timer.current); location.reload(); }
      } catch (e) { /* the app is restarting: no answer is expected */ }
      if (Date.now() - started > WAIT_MS) {
        clearInterval(timer.current);
        setAfter((a) => ({ ...a, gaveUp: true }));
      }
    }, 1500);
  };

  const apply = async () => {
    const ok = await ask("Обновить программу до последней версии?", {
      ok: "Обновить",
      hint: "Перед обновлением будет автоматически создана резервная копия данных. После установки программа перезапустится.",
    });
    if (!ok) return;
    setBusy("apply");
    try {
      const boot = (info && info.boot) || "";
      const done = await api.post("/updates/apply");
      setAfter({ kind: "update", restart: done.restart, from: done.from, to: done.to });
      waitForReturn(boot);
    } catch (e) {
      onError(e.message);
      setBusy("");
    }
  };

  const rollback = async () => {
    const picked = versionsData?.versions?.find((v) => v.hash === selectedRef);
    if (!picked || picked.current) return;
    const label = `${picked.commit}${picked.date ? ` от ${picked.date}` : ""}${picked.subject ? ` («${picked.subject}»)` : ""}`;
    const ok = await ask(`Переключиться на версию ${label}?`, {
      ok: "Откатиться",
      danger: true,
      hint: "Перед переключением будет автоматически создана резервная копия данных. Папка data не затрагивается. Вернуться к свежей версии можно здесь же.",
    });
    if (!ok) return;
    setBusy("rollback");
    try {
      const boot = (info && info.boot) || "";
      const done = await api.post("/updates/rollback", { ref: picked.hash });
      setAfter({ kind: "rollback", restart: done.restart, from: done.from, to: done.to, detached: done.detached });
      waitForReturn(boot);
    } catch (e) {
      onError(e.message);
      setBusy("");
    }
  };

  if (after) {
    const isRollback = after.kind === "rollback";
    return html`<div data-slot="updates">
      <h2>${isRollback ? "Откат версии" : "Обновление программы"}</h2>
      <p>${isRollback ? "Переключено" : "Обновлено"}: ${after.from.commit} → ${after.to.commit}${after.to.subject ? ` («${after.to.subject}»)` : ""}. Копия данных сделана.</p>
      ${after.restart === "auto"
        ? html`<p>Программа перезапускается. Эта страница обновится сама, когда она вернётся.</p>`
        : html`<p><strong>Сама программа не перезапустится</strong>: она запущена не через start.sh или start.bat, поэтому остановилась.
          Запустите её снова так же, как обычно, эта страница обновится сама, как только она заработает.</p>`}
      ${after.gaveUp && html`<p class="hint">Программа пока не вернулась. Проверьте окно, где она запущена, и запустите её заново.
        Страницу можно просто обновить вручную.</p>`}
    </div>`;
  }

  const current = found ? found.current : info;
  const picked = versionsData?.versions?.find((v) => v.hash === selectedRef);
  return html`<div data-slot="updates">
    <h2>Обновление программы</h2>
    ${current && html`<p class="muted">Сейчас: версия ${current.version}${current.commit ? `, сборка ${current.commit}` : ""}${current.date ? ` от ${current.date}` : ""}${current.subject ? `, «${current.subject}»` : ""}.</p>`}
    <div class="row">
      <button disabled=${Boolean(busy)} onClick=${check}>
        ${busy === "check" && html`<span class="state-spinner" aria-hidden="true"><${Icon} name="loader-circle" size="14" /></span> `}
        ${busy === "check" ? "Проверяю…" : "Проверить обновления"}
      </button>
      ${found && found.can_update && html`<button class="primary" disabled=${Boolean(busy)} onClick=${apply}>
        ${busy === "apply" && html`<span class="state-spinner" aria-hidden="true"><${Icon} name="loader-circle" size="14" /></span> `}
        ${busy === "apply" ? "Обновляю…" : "Обновить"}
      </button>`}
    </div>
    ${found && found.state === "up_to_date" && html`<p>У вас последняя версия.${found.ahead ? " В вашей копии есть свои правки кода, которых нет на сервере." : ""}</p>`}
    ${found && found.state === "available" && html`<p>Есть новая версия${found.latest ? `: ${found.latest.commit}${found.latest.date ? ` от ${found.latest.date}` : ""}` : ""}. Новых изменений: ${found.behind}.</p>`}
    ${found && found.changes.length > 0 && html`<ul class="updates-changes">
      ${found.changes.map((c) => html`<li key=${c.commit}>${c.subject}</li>`)}
      ${found.behind > found.changes.length && html`<li class="muted">…и ещё ${found.behind - found.changes.length}</li>`}
    </ul>`}
    ${found && found.reason && html`<p class="updates-reason"><strong>Обновить сейчас нельзя.</strong> ${found.reason}${found.how ? ` ${found.how}` : ""}</p>`}
    <details class="settings-details updates-rollback" data-slot="updates-rollback" open=${versionsOpen} onToggle=${toggleVersions}>
      <summary>Откат до версии</summary>
      <div class="stack" style="margin-top: 8px;">
        ${loadingVersions && html`<p class="muted" role="status">Загружаю список версий…</p>`}
        ${versionsData && !versionsData.git && html`<p class="hint">${versionsData.reason || "Выбор версии доступен только при установке через git."}</p>`}
        ${versionsData && versionsData.git && versionsData.versions.length > 0 && html`
          <label class="stack">Выберите версию
            <${Select} value=${selectedRef} aria-label="Версия для отката" data-slot="rollback-select"
              onChange=${(e) => setSelectedRef(e.target.value)}>
              ${versionsData.versions.map((v) => html`<option key=${v.hash} value=${v.hash}>${formatVersionLabel(v)}</option>`)}
            </${Select}>
          </label>
          ${versionsData.detached && html`<p class="hint">Сейчас открыта отдельная версия (не ветка). Выберите самую свежую версию, чтобы вернуться на ветку.</p>`}
          <div class="row">
            <button type="button" class="danger" data-slot="rollback-btn"
              disabled=${Boolean(busy) || loadingVersions || !picked || picked.current} onClick=${rollback}>
              ${busy === "rollback" && html`<span class="state-spinner" aria-hidden="true"><${Icon} name="loader-circle" size="14" /></span> `}
              ${busy === "rollback" ? "Откатываю…" : "Откатиться к выбранной версии"}
            </button>
            <button type="button" disabled=${Boolean(busy) || loadingVersions} onClick=${loadVersions}>Обновить список</button>
          </div>
          <p class="hint">Перед откатом создаётся резервная копия папки data. Код переключается безопасно без удаления истории.</p>
        `}
      </div>
    </details>
    ${info && !info.supervised && html`<p class="hint">Программа запущена не через start.sh или start.bat: после обновления или отката она остановится, и её нужно будет запустить снова.</p>`}
  </div>`;
}
