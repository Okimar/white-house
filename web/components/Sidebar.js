// Menu: chats, characters (import a card from a JSON or PNG file) and lorebooks. `mode` "side" = the left
// panel; "top" = a drop-down under the menu bar (main.js), one section at a time like on a phone.
// On a phone it is a sheet under the top bar showing one section (`section`), chosen by the small icons
// in the bar. A tap on a character opens its latest chat (as in SillyTavern); its «⋯» has the other actions.
// One rule for all three lists: a worded «+ Новый …» on top; a chat asks «с кем» (NewChatPicker, in main.js),
// a character or a book asks where it comes from (by hand, a file, the assistant).
// The chat import picker has no `accept`: Android greys out .jsonl (no MIME type there); the server checks the file.
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.mjs";
import { LorebookShelf } from "./Lorebooks.js";
import { GroupedItems } from "./Groups.js";
import { Icon, IconButton } from "./Icon.js";
import { MenuButton, openMenu } from "./Menu.js";
import { ask, askText } from "./Dialogs.js";
import { EmptyNote } from "./State.js";
import { NewButton, chatFacts, lastText } from "./NewChat.js";

const SIDE_OPEN_KEY = "tavern.sideOpen";
const DEFAULT_SIDE_OPEN = { chats: false, characters: false, lorebooks: false };

function loadSideOpen() {
  try {
    const raw = localStorage.getItem(SIDE_OPEN_KEY);
    if (!raw) return { ...DEFAULT_SIDE_OPEN };
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object"
      ? { ...DEFAULT_SIDE_OPEN, ...parsed }
      : { ...DEFAULT_SIDE_OPEN };
  } catch (e) {
    return { ...DEFAULT_SIDE_OPEN };
  }
}

export function Sidebar({ characters, chats, chatId, onOpenChat, onNewChat, onPickNewChat, onImport, onImportChat,
  onRenameChat, onExportCharacter, onEditCharacter, onDeleteChat, onDeleteCharacter, onSettings, onAssistant, onAskAssistant,
  onSearch, onHome, section, settings, onError, mode, onFold }) {
  const asideRef = useRef(null);
  const fileInput = useRef(null);
  const chatFileInput = useRef(null);
  const [sideOpen, setSideOpen] = useState(loadSideOpen);
  const sideMode = mode === "side";

  const toggleSide = (name) => setSideOpen((prev) => {
    const next = { ...prev, [name]: !prev[name] };
    try { localStorage.setItem(SIDE_OPEN_KEY, JSON.stringify(next)); } catch (e) { /* storage off */ }
    return next;
  });

  useEffect(() => {
    const onOpenSection = (e) => {
      const name = e.detail;
      if (!["chats", "characters", "lorebooks"].includes(name)) return;
      setSideOpen((prev) => {
        if (prev[name]) return prev;
        const next = { ...prev, [name]: true };
        try { localStorage.setItem(SIDE_OPEN_KEY, JSON.stringify(next)); } catch (err) { /* storage off */ }
        return next;
      });
    };
    window.addEventListener("tavern:side-open", onOpenSection);
    return () => window.removeEventListener("tavern:side-open", onOpenSection);
  }, []);

  const chatsOpen = !sideMode || Boolean(sideOpen.chats);
  const charsOpen = !sideMode || Boolean(sideOpen.characters);
  const booksOpen = !sideMode || Boolean(sideOpen.lorebooks);

  useEffect(() => {
    if (mode === "top" && section && asideRef.current) asideRef.current.scrollTop = 0;
  }, [section, mode]);

  const pickFile = async (e) => {
    const file = e.target.files[0];
    e.target.value = "";
    if (file) await onImport(file);
  };

  // A tap on a character opens the latest chat with them, as in SillyTavern (a new one when there is none).
  const latestChat = (c) => chats.filter((x) => x.character_id === c.id)
    .sort((a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0))[0];
  const openCharacter = (c) => {
    const last = latestChat(c);
    if (last) onOpenChat(last.id); else onNewChat(c.id);
  };
  const characterActions = (c, tools) => {
    const charName = (c?.name || "").trim() || "Без имени";
    return [
      ...(latestChat(c) ? [{ icon: "message-square", label: "Последний чат", onClick: () => openCharacter(c) }] : []),
      { icon: "message-square-plus", label: "Новый чат", onClick: () => onNewChat(c.id) },
      { icon: "pencil", label: "Карточка персонажа", onClick: () => onEditCharacter(c.id) },
      { icon: "download", label: "Скачать (PNG)", onClick: () => onExportCharacter(c.id) },
      { icon: "library", label: "В группу…", onClick: tools.move },
      { icon: "trash-2", label: "Удалить", danger: true, onClick: async () => {
        if (await ask(`Удалить персонажа «${charName}»?`, {
          ok: "Удалить", danger: true,
          hint: "Карточка будет удалена. Все уже начатые чаты с этим персонажем останутся в сохранности.",
        })) onDeleteCharacter(c.id);
      } },
    ];
  };

  const chatActions = (c, tools) => {
    const chatTitle = (c?.title || "").trim() || "Без названия";
    return [
      { icon: "pencil", label: "Переименовать", onClick: async () => {
        const title = ((await askText("Название чата", { value: c.title || "" })) || "").trim();
        if (title && title !== c.title) onRenameChat(c.id, title);
      } },
      { icon: "download", label: "Скачать", href: `/api/chats/${c.id}/export.jsonl` },
      { icon: "library", label: "В группу…", onClick: tools.move },
      { icon: "trash-2", label: "Удалить", danger: true, onClick: async () => {
        if (await ask(`Удалить чат «${chatTitle}»?`, {
          ok: "Удалить", danger: true,
          hint: "Все сообщения этой беседы и её веток будут удалены без возможности восстановления.",
        })) onDeleteChat(c.id);
      } },
    ];
  };

  return html`
    <aside ref=${asideRef} class="sidebar" data-slot="sidebar" data-section=${section || ""} data-mode=${mode || "side"}>
      <div class="side-head only-wide">
        ${onFold && html`<${IconButton} icon="chevron-left" label="Свернуть меню" class="fold-menu" data-slot="fold-menu"
          onClick=${onFold} />`}
        <${IconButton} icon="home" label="На главную" class="brand-home" data-slot="home-button"
          title="На главную: чат останется в списке" onClick=${onHome} />
        <span class="spacer"></span>
        <${IconButton} icon="search" label="Поиск: в этом чате или во всех" data-slot="search-button" onClick=${onSearch} />
        <${IconButton} icon="wand" label="Помощник" data-slot="assistant-button" onClick=${onAssistant} />
        <${IconButton} icon="settings" label="Настройки" onClick=${onSettings} />
      </div>

      <section class=${"side-section" + (sideMode && !chatsOpen ? " is-folded" : "")} data-name="chats" data-slot="chats">
        <div class="section-head">
          ${sideMode
            ? html`<button type="button" class="section-toggle" aria-expanded=${chatsOpen ? "true" : "false"} onClick=${() => toggleSide("chats")}>
                <${Icon} name="chevron-down" size="14" class="section-chevron" />
                <span>Чаты</span>
                <span class="muted section-count">${chats.length}</span>
              </button>`
            : html`<h2>Чаты</h2>`}
          <span class="spacer"></span>
          <${NewButton} label="Новый чат" slot="new-chat-button" onClick=${onPickNewChat} />
        </div>
        <input ref=${chatFileInput} type="file" hidden
          onChange=${async (e) => { const file = e.target.files[0]; e.target.value = ""; if (file) await onImportChat(file); }} />
        ${chatsOpen && chats.length === 0 && html`<${EmptyNote} icon="message-square" title="Чатов пока нет"
          hint="Выберите персонажа или начните свободную беседу.">
          <div class="empty-actions">
            <button type="button" class="primary empty-btn" onClick=${onPickNewChat}>Новый чат</button>
            <button type="button" class="empty-btn" onClick=${() => chatFileInput.current.click()}>Импорт чата</button>
          </div>
        <//>`}
        ${chatsOpen && html`<${GroupedItems} kind="chat" items=${chats} idOf=${(c) => c.id}
          labelOf=${(c) => (c?.title || "").trim() || "Без названия"}
          subOf=${(c) => chatFacts(c) + (lastText(c) ? " · " + lastText(c) : "")}
          activeId=${chatId}
          onError=${onError}
          onPress=${(c, el, tools) => openMenu(el, [
            { icon: "message-square", label: "Открыть", onClick: () => onOpenChat(c.id) }, ...chatActions(c, tools)])}
          renderRow=${(c, tools) => {
            const chatTitle = (c?.title || "").trim() || "Без названия";
            return html`
            <li key=${c.id} class=${c.id === chatId ? "active" : ""}>
              <button class="item" aria-current=${c.id === chatId ? "true" : null} onClick=${() => onOpenChat(c.id)}
                title=${chatTitle + (c?.updated_at ? "\nИзменён: " + new Date(c.updated_at).toLocaleString("ru-RU") : "")}>
                <span class="item-title">${chatTitle}</span>
                <span class="item-sub muted">${chatFacts(c)}${lastText(c) ? " · " + lastText(c) : ""}</span></button>
              <${MenuButton} label=${"Действия с чатом " + chatTitle} data-slot="chat-rename" items=${() => chatActions(c, tools)} />
            </li>`;
          }} />`}
      </section>

      <section class=${"side-section" + (sideMode && !charsOpen ? " is-folded" : "")} data-name="characters" data-slot="characters">
        <div class="section-head">
          ${sideMode
            ? html`<button type="button" class="section-toggle" aria-expanded=${charsOpen ? "true" : "false"} onClick=${() => toggleSide("characters")}>
                <${Icon} name="chevron-down" class="section-chevron" />
                <span>Персонажи</span>
                <span class="muted section-count">${characters.length}</span>
              </button>`
            : html`<h2>Персонажи</h2>`}
          <span class="spacer"></span>
          <${NewButton} label="Новый персонаж" slot="new-character-button" onClick=${(e) => openMenu(e.currentTarget, [
            { icon: "pencil", label: "Заполнить самому", onClick: () => onEditCharacter(null) },
            { icon: "upload", label: "Загрузить карточку (PNG или JSON)", onClick: () => fileInput.current.click() },
            ...(onAskAssistant ? [{ icon: "wand", label: "Попросить помощника",
              onClick: () => onAskAssistant("Создай персонажа: ") }] : []),
          ])} />
        </div>
        <input ref=${fileInput} type="file" accept=".json,.png,application/json,image/png" hidden onChange=${pickFile} />
        ${charsOpen && characters.length === 0 && html`<${EmptyNote} icon="users" title="Персонажей пока нет"
          hint="Создайте персонажа или загрузите готовую карточку (PNG или JSON).">
          <div class="empty-actions">
            <button type="button" class="primary empty-btn" onClick=${() => onEditCharacter(null)}>Создать</button>
            <button type="button" class="empty-btn" onClick=${() => fileInput.current.click()}>Импорт карточки</button>
          </div>
        <//>`}
        ${charsOpen && html`<${GroupedItems} kind="character" items=${characters} idOf=${(c) => c.id}
          labelOf=${(c) => (c?.name || "").trim() || "Без имени"}
          onError=${onError} onPress=${(c, el, tools) => openMenu(el, characterActions(c, tools))}
          renderRow=${(c, tools) => {
            const charName = (c?.name || "").trim() || "Без имени";
            return html`
            <li key=${c.id}>
              <button class="item" title=${charName + (latestChat(c) ? " — открыть последний чат" : " — начать чат")}
                onClick=${() => openCharacter(c)}>${charName}</button>
              <${MenuButton} label=${"Действия с персонажем " + charName} items=${() => characterActions(c, tools)} />
            </li>`;
          }} />`}
      </section>

      <section class="side-section" data-name="lorebooks">
        <${LorebookShelf} settings=${settings} onError=${onError} onAskAssistant=${onAskAssistant} chatId=${chatId}
          collapsible=${sideMode} open=${booksOpen} onToggle=${() => toggleSide("lorebooks")} />
      </section>
    </aside>
  `;
}
