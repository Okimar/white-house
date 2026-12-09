// Disabled built-in plugins stay discoverable as quiet grey items where they would live
// (owner's decision 2026-11-22, docs/UI_MAP.md §9а-16). Tapping one explains it, offers «Включить»,
// and runs it at once. Users can hide unwanted grey items in Настройки → Дополнения (setting `hidden_plugin_hints`).
import { SAFE_MODE } from "./theme.js";

export const PLUGIN_HINTS = [
  {
    id: "translate",
    place: "message",
    icon: "🌐",
    label: "Перевести",
    title: "Включить «🌐 Перевод»?",
    hint: "Переводит сообщения через Google Переводчик (бесплатно, без ключа и без модели). Перевод появится под сообщением.",
  },
  {
    id: "memory",
    place: "composer",
    alsoChatMenu: true,
    icon: "🧠",
    label: "Память чата",
    title: "Включить «🧠 Память++»?",
    hint: "Главы, краткий пересказ сюжета, развитие персонажей и важные нити для длинных чатов. Включается отдельно для каждого чата.",
  },
  {
    id: "dice",
    place: "composer",
    icon: "🎲",
    label: "Кубики",
    title: "Включить «🎲 Кубики»?",
    hint: "Бросок кубиков в чате (/roll 2d6+1). Результат появляется сообщением, моделей не тратит.",
  },
  {
    id: "thoughts",
    place: "chat_menu",
    icon: "🌳",
    label: "Думать перед ответом",
    title: "Включить «🌳 Дерево мыслей»?",
    hint: "Перед ответом несколько думателей обсуждают сцену и передают итог модели чата (тратит дополнительные запросы).",
  },
];

export function hasPluginHint(pluginId) {
  return PLUGIN_HINTS.some((h) => h.id === pluginId);
}

export function disabledPluginHints(pluginsState, settings) {
  if (SAFE_MODE || !pluginsState || pluginsState.server_off) return [];
  const hidden = new Set(Array.isArray(settings?.hidden_plugin_hints) ? settings.hidden_plugin_hints : []);
  const byId = new Map((pluginsState.plugins || []).map((p) => [p.id, p]));
  return PLUGIN_HINTS.filter((h) => {
    const p = byId.get(h.id);
    return p && !p.active && !hidden.has(h.id);
  });
}
