// Spending (stage 6е).
// - SpendingBar: the top-bar line "чат · сегодня · месяц" (each part only when its checkbox is on);
//   red when a limit is reached.
// - SpendingSettings: the "Расход" tab of Settings: where it is shown, currency and rate, limits and
//   what happens at a limit, own prices per model, and the last month by model and by day.
import { Select } from "./Select.js";
import { html, useState, useEffect } from "../vendor/preact-htm.mjs";
import { api } from "../core/api.js";
import { money, sumLine, tokens, spendingChanged } from "../core/spending.js";
import { Icon, IconButton } from "./Icon.js";
import { Pending } from "./State.js";
import { notify } from "../core/notify.js";

const PLACES = [["message", "под каждым сообщением"], ["chat", "за чат"], ["day", "за сегодня"], ["month", "за месяц"]];

function requestWord(n) {
  const last = n % 10;
  const two = n % 100;
  if (last === 1 && two !== 11) return "запрос";
  if (last >= 2 && last <= 4 && (two < 12 || two > 14)) return "запроса";
  return "запросов";
}

function limitText(limit, settings) {
  return `${limit} ${settings.currency.code || "$"}`;
}

export function SpendingBar({ summary }) {
  if (!summary) return null;
  const s = summary.settings;
  const parts = [];
  if (s.show.chat && summary.chat) parts.push(["chat", "чат", summary.chat, 0]);
  if (s.show.day) parts.push(["day", "сегодня", summary.day, s.limits.day]);
  if (s.show.month) parts.push(["month", "месяц", summary.month, s.limits.month]);
  if (!parts.length) return null;
  return html`<span class="spending-bar muted" data-slot="spending-bar">
    ${parts.map(([id, label, sum, limit]) => html`<span key=${id}
      class=${"spend-part" + (summary.over === id ? " over" : "")}
      title=${`${label}: запросов ${sum.requests}, токенов ${sum.prompt_tokens} + ${sum.completion_tokens}` +
        (sum.unpriced ? `; без цены: ${sum.unpriced}` : "")}>
      ${label} ${sumLine(sum, s)}${limit ? html` <span class="spend-limit">/ ${limitText(limit, s)}</span>` : ""}
    </span>`)}
  </span>`;
}

function priceText(price) {
  if (price.in === null && price.out === null) return "неизвестна";
  const who = price.source === "own" ? "своя" : "от сервиса";
  return `$${price.in ?? 0} / $${price.out ?? 0} · ${who}`;
}

export function SpendingSettings({ onError }) {
  const [settings, setSettings] = useState(null);
  const [prices, setPrices] = useState([]);
  const [report, setReport] = useState(null);
  const [dirty, setDirty] = useState(false);
  const [raw, setRaw] = useState({}); // the text of a number field while it is typed: «0.» and «0,5» must survive
  const [loadError, setLoadError] = useState("");

  const load = () => {
    setLoadError("");
    api.get("/spending/settings").then((s) => {
      setSettings(s);
      setPrices(Object.entries(s.prices).map(([model, p]) => ({ model, in: p.in, out: p.out })));
      setRaw({});
      setDirty(false);
    }).catch((e) => setLoadError(e.message));
    api.get("/spending/report").then(setReport).catch((e) => onError(e.message));
  };
  useEffect(load, []);
  if (!settings) return html`<${Pending} error=${loadError} onRetry=${load} />`;

  const change = (patch) => { setSettings({ ...settings, ...patch }); setDirty(true); };
  const setPrice = (i, patch) => { setPrices(prices.map((p, j) => (j === i ? { ...p, ...patch } : p))); setDirty(true); };
  const ownPrice = (row) => {
    if (prices.some((p) => p.model === row.model)) return;
    setPrices([...prices, { model: row.model, in: row.price.in ?? 0, out: row.price.out ?? 0 }]);
    setDirty(true);
  };
  const num = (value) => Math.max(0, parseFloat(String(value).replace(",", ".")) || 0);
  // A decimal field that keeps what was typed; `apply` gets the number.
  const decimal = (key, current, label, apply, extra = {}) => html`<input class="num" type="text" inputmode="decimal"
    aria-label=${label} value=${raw[key] ?? (current || "")} ...${extra}
    onInput=${(e) => { setRaw({ ...raw, [key]: e.target.value }); apply(num(e.target.value)); }} />`;
  const save = async () => {
    const own = {};
    for (const p of prices) if (p.model.trim()) own[p.model.trim()] = { in: num(p.in), out: num(p.out) };
    try {
      await api.put("/spending/settings", { ...settings, prices: own });
      load();
      spendingChanged();
      notify("Сохранено", "ok");
    } catch (err) { onError(err.message); }
  };
  const cur = settings.currency.code || "$";

  return html`
    <section class="spending stack" data-slot="spending-settings">
      <div class="settings-section stack">
        <h3>Где показывать</h3>
        <p class="hint">Расход считается всегда для всех запросов. Отметьте, где показывать суммы.</p>
        <div class="check-grid spend-checks">
          ${PLACES.map(([id, label]) => html`<label key=${id} class="check"><input type="checkbox" checked=${settings.show[id]}
            onChange=${(e) => change({ show: { ...settings.show, [id]: e.target.checked } })} /><span>${label}</span></label>`)}
          <label class="check"><input type="checkbox" checked=${settings.tokens}
            onChange=${(e) => change({ tokens: e.target.checked })} /><span>и токены</span></label>
        </div>
      </div>

      <div class="settings-section stack">
        <h3>Валюта</h3>
        <div class="spend-currency-grid">
          <label class="stack">Символ валюты
            <input class="num" value=${settings.currency.code} placeholder="$" aria-label="Символ валюты" maxlength="8"
              onInput=${(e) => change({ currency: { ...settings.currency, code: e.target.value } })} />
          </label>
          <label class="stack">Курс за 1 $
            ${decimal("rate", settings.currency.rate, "Курс за 1 $",
              (rate) => change({ currency: { ...settings.currency, rate } }), {
                disabled: !settings.currency.code,
                placeholder: "напр. 95",
              })}
          </label>
        </div>
        <p class="hint">Сервисы считают расход в долларах. Чтобы видеть суммы в своей валюте (например, в рублях), укажите её символ и курс. Если оставить символ пустым — всё останется в долларах.</p>
      </div>

      <div class="settings-section stack">
        <h3>Лимит расходов</h3>
        <p class="hint">Помогает не потратить лишнего за день или за месяц. Оставьте поле пустым, если лимит не нужен.</p>
        <div class="row spend-limits-grid">
          <label class="stack">В день, ${cur} ${decimal("day", settings.limits.day, "Лимит в день",
            (day) => change({ limits: { ...settings.limits, day } }), { placeholder: "нет" })}</label>
          <label class="stack">В месяц, ${cur} ${decimal("month", settings.limits.month, "Лимит в месяц",
            (month) => change({ limits: { ...settings.limits, month } }), { placeholder: "нет" })}</label>
          <label class="stack">Что делать при превышении
            <${Select} value=${settings.on_limit} aria-label="Что делать у лимита"
              onChange=${(e) => change({ on_limit: e.target.value })}>
              <option value="warn">Только предупреждать</option>
              <option value="stop">Останавливать новые запросы</option>
            </${Select}>
          </label>
        </div>
      </div>

      <div class="settings-section stack">
        <h3>Свои цены моделей</h3>
        <p class="hint">Укажите цену в долларах за 1 миллион токенов, если сервис не присылает цену сам или вы хотите задать свою. Своя цена всегда важнее цены сервиса.</p>
        ${prices.length > 0 && html`<ul class="list">
          ${prices.map((p, i) => html`<li key=${i} class="spend-price-row">
            <input class="grow" value=${p.model} placeholder="модель" aria-label="Модель" onInput=${(e) => setPrice(i, { model: e.target.value })} />
            <div class="spend-price-inputs">
              <label>Запрос, $ <input class="num" type="text" inputmode="decimal" value=${p.in}
                onInput=${(e) => setPrice(i, { in: e.target.value })} /></label>
              <label>Ответ, $ <input class="num" type="text" inputmode="decimal" value=${p.out}
                onInput=${(e) => setPrice(i, { out: e.target.value })} /></label>
              <${IconButton} icon="trash-2" label=${"Убрать цену для модели " + (p.model || ("№" + (i + 1)))}
                onClick=${() => { setPrices(prices.filter((_, j) => j !== i)); setDirty(true); }} />
            </div>
          </li>`)}
        </ul>`}
        <div class="row">
          <button type="button" onClick=${() => { setPrices([...prices, { model: "", in: 0, out: 0 }]); setDirty(true); }}><${Icon} name="plus" /> Добавить цену</button>
        </div>
      </div>

      <div class="spend-save-bar">
        <span class="muted">${dirty ? "Есть несохранённые изменения" : "Все настройки сохранены"}</span>
        <span class="spacer"></span>
        <button type="button" class="primary" disabled=${!dirty} onClick=${save}>Сохранить настройки</button>
      </div>

      ${report && html`<div class="settings-section stack">
        <h3>За последний месяц</h3>
        <p class="hint">С ${report.since}</p>
        ${!report.models.length && html`<p class="muted">Запросов пока не было.</p>`}
        ${report.models.length > 0 && html`<div class="table-wrap"><table class="spend-table" data-slot="spending-report" aria-label="Отчёт о расходах по моделям">
          <thead><tr><th>Модель</th><th>Запросов</th><th>Токены (запрос / ответ)</th><th>Стоимость</th><th>Цена за 1M</th><th></th></tr></thead>
          <tbody>${report.models.map((r) => html`<tr key=${r.connection_id + r.model}>
            <td>${r.model || "—"}<div class="muted">${r.connection_name}</div></td>
            <td class="tabular-nums">${r.requests}</td>
            <td class="tabular-nums">${tokens(r.prompt_tokens)} / ${tokens(r.completion_tokens)}</td>
            <td class="tabular-nums">${money(r.cost, settings)}${r.unpriced ? html`<div class="muted">без цены: ${r.unpriced} ${requestWord(r.unpriced)}</div>` : ""}</td>
            <td>${priceText(r.price)}</td>
            <td>${r.price.source !== "own" && html`<button type="button" aria-label=${"Установить свою цену для модели " + (r.model || r.connection_name)} onClick=${() => ownPrice(r)}>Своя цена</button>`}</td>
          </tr>`)}</tbody>
        </table></div>`}
        ${(report.plugins || []).length > 0 && html`<h3>Дополнения</h3>
        <ul class="list spend-plugins" data-slot="spending-plugins">
          ${report.plugins.map((p) => html`<li key=${p.plugin} class="row"><span>${p.name}</span>
            <span class="muted">запросов: ${p.requests}</span><span class="spacer"></span>
            <span class="muted">${sumLine(p, settings)}</span></li>`)}
        </ul>`}
        ${report.assistant && html`<h3>Помощник</h3>
        <ul class="list spend-plugins" data-slot="spending-assistant">
          <li class="row"><span>Помощник</span>
            <span class="muted">запросов: ${report.assistant.requests}</span><span class="spacer"></span>
            <span class="muted">${sumLine(report.assistant, settings)}</span></li>
        </ul>`}
        ${report.days.length > 0 && html`<ul class="list spend-days">
          ${report.days.map((d) => html`<li key=${d.day} class="row"><span>${d.day}</span><span class="spacer"></span>
            <span class="muted">${sumLine(d, settings)}</span></li>`)}
        </ul>`}
      </div>`}
    </section>`;
}
