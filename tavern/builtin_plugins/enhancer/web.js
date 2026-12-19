// Prompt enhancer: compact button right next to Send that sends ONLY the current draft to the configured
// lightweight model (with persistent injection), then automatically submits the chat turn. Stored chat history
// stays untouched; only the outgoing prompt for this single turn receives the improved text.

export default function setup(t) {
  let busy = false;
  let preparedOnce = false;

  const isCommand = (text) => text.trim().startsWith("/");

  const prepare = async (text) => {
    const chatId = t.chatId();
    if (!chatId) {
      t.toast("Сначала откройте чат");
      return false;
    }
    if (!text.trim() || isCommand(text)) return true;
    busy = true;
    t.refresh();
    try {
      t.toast("Улучшаю запрос перед отправкой…");
      await t.call("prepare", { chat_id: chatId, text });
      return true;
    } catch (e) {
      t.toast(`Улучшение промпта: ${e.message || e}`);
      return false;
    } finally {
      busy = false;
      t.refresh();
    }
  };

  t.composerButton({
    place: "send",
    icon: () => (busy ? "…" : "✨"),
    title: () => (busy ? "Улучшение запроса…" : "Улучшить текущий запрос лёгкой моделью и отправить (история чата не меняется)"),
    onClick: async () => {
      if (busy) return;
      const text = t.composer.text();
      if (!text.trim()) return;
      const ok = await prepare(text);
      if (!ok) return;
      preparedOnce = true;
      try {
        await t.composer.submit();
      } finally {
        preparedOnce = false;
      }
    },
  });

  t.composerHelper({
    view: () => null,
    beforeSend: async (text) => {
      if (preparedOnce) return true;
      if (t.settings.mode !== "always") return true;
      if (isCommand(text)) return true;
      return prepare(text);
    },
  });
}
