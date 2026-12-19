// App shell: wires the sidebar, the chat view, the settings dialog and the active theme together.
// Elements carry data-slot names so themes can style them; keep those names stable.
import { Select } from "./components/Select.js";
import { html, render, useState, useEffect, useCallback, useRef } from "./vendor/preact-htm.mjs";
import { api } from "./core/api.js";
import { useChat } from "./core/chat.js";
import { applyCachedLook, applyTheme, emit, syncLookNotice } from "./core/theme.js";
import { scriptAllowed } from "./components/Themes.js";
import { VirtualList } from "./components/VirtualList.js";
import { Message } from "./components/Message.js";
import { useRegexDisplay } from "./core/regex.js";
import { textColorRules } from "./core/textColors.js";
import { ModelChip } from "./components/ModelChip.js";
import { Composer } from "./components/Composer.js";
import { ProfileSwitch, PickVariants } from "./components/Profiles.js";
import { SpendingBar } from "./components/Spending.js";
import { useSpending } from "./core/spending.js";
import { Sidebar } from "./components/Sidebar.js";
import { NewChatPicker, CharacterChats, RecentChats } from "./components/NewChat.js";
import { Settings } from "./components/Settings.js";
import { Members } from "./components/Members.js";
import { CharacterEditor } from "./components/CharacterEditor.js";
import { LorebookEditor } from "./components/Lorebooks.js";
import { PromptView } from "./components/PromptView.js";
import { MessageNotes, Notes, NotesByNumbers } from "./components/Notes.js";
import { ROLES } from "./components/roles.js";
import { pluginNotice, runPluginComposerButton, runPluginMessageButton, setPluginEnv, statusChips, syncPlugins, usePluginUi, getComposerBridge } from "./core/plugins.js";
import { disabledPluginHints } from "./core/pluginHints.js";
import { PanelButtons, Panels } from "./components/PluginTree.js";
import { PluginWindows, StatusChips, WindowButtons } from "./components/PluginWindow.js";
import { PluginAsks } from "./components/Plugins.js";
import { Assistant } from "./components/Assistant.js";
import { Search } from "./components/Search.js";
import { BackupWarning } from "./components/Backups.js";
import { Icon, IconButton } from "./components/Icon.js";
import { MenuButton, openMenu, closeMenu } from "./components/Menu.js";
import { DialogHost, ask, askText } from "./components/Dialogs.js";
import { EmptyNote, Pending } from "./components/State.js";
import { dismiss, notify, subscribe } from "./core/notify.js";
import { handleCapture } from "./core/capture.js";
import { handleAssistantUi, setAssistantUiBridge } from "./core/assistantUi.js";
import { useEscape } from "./core/keys.js";
import { useLayout, setMenuFolded, setMenuMode } from "./core/layout.js";

// The page must open with the browser's storage blocked (private window, site data off): every access is guarded.
const store = {
  get(key) { try { return localStorage.getItem(key); } catch (e) { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* storage off */ } },
  del(key) { try { localStorage.removeItem(key); } catch (e) { /* storage off */ } },
};

const FOUND_MS = 2500; // how long a found message stays marked

// The icons of the top bar (a phone's, or the menu bar of the top menu): each opens one section of the
// menu as a sheet / drop-down under the bar.
const SECTIONS = [
  ["chats", "message-square", "Чаты"],
  ["characters", "users", "Персонажи"],
  ["lorebooks", "book-open", "Лорбуки"],
];

// A sheet closes on Esc too (a component, because the hook must live only while the sheet is open).
function SheetKeys({ onClose }) {
  useEscape(onClose);
  return null;
}

function App() {
  const [characters, setCharacters] = useState([]);
  const [chats, setChats] = useState([]);
  const [chatId, setChatId] = useState(() => store.get("tavern.chat") || null);
  const [settings, setSettings] = useState({});
  const [themes, setThemes] = useState({ themes: [], deleted: [] });
  const [showSettings, setShowSettings] = useState(false); // true, or the tab to open
  const [backupStatus, setBackupStatus] = useState(null);
  const [backupWarningHidden, setBackupWarningHidden] = useState(false);
  const [loaded, setLoaded] = useState(false); // the first load of the lists and settings finished
  const [chatsLoaded, setChatsLoaded] = useState(false); // the chat list really came from the server
  // Reading mode (this device): only the text. Bars, the chat's buttons and the old messages' headers are gone; the
  // last message keeps its «…» and pinned buttons; the message box hides under an arrow and slides out on a tap.
  const READING_HINT_KEY = "tavern.readingHintSeen";
  const [reading, setReading] = useState(() => store.get("tavern.reading") === "1");
  const [writeOpen, setWriteOpen] = useState(false);
  // The way out, shown like a reader's bar: for a few seconds when the mode starts and after a tap on the text.
  const [exitHint, setExitHint] = useState(false);
  const exitTimer = useRef(null);
  const [readingHint, setReadingHint] = useState(false);
  const readingHintTimer = useRef(null);
  const dismissReadingHint = () => { clearTimeout(readingHintTimer.current); setReadingHint(false); };
  const maybeShowReadingHint = () => {
    if (store.get(READING_HINT_KEY) === "1") return;
    store.set(READING_HINT_KEY, "1");
    clearTimeout(readingHintTimer.current);
    setReadingHint(true);
    readingHintTimer.current = setTimeout(() => setReadingHint(false), 8000);
  };
  const flashExit = (ms = 3000) => {
    clearTimeout(exitTimer.current);
    setExitHint(true);
    exitTimer.current = setTimeout(() => setExitHint(false), ms);
  };
  const setReadingMode = (on) => {
    const apply = () => {
      setReading(on);
      setWriteOpen(false);
      if (on) { store.set("tavern.reading", "1"); flashExit(4000); maybeShowReadingHint(); }
      else { store.del("tavern.reading"); setExitHint(false); dismissReadingHint(); }
    };
    // The two looks blend into each other (the browser's view transition) instead of jumping; where the browser has
    // none, or motion is reduced, the switch is immediate.
    const calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (document.startViewTransition && !calm) {
      document.startViewTransition(() => { apply(); return new Promise((done) => setTimeout(done, 0)); });
    } else apply();
  };
  // The top edge: the chat's bar follows the finger down (1:1); let go past a third of it and reading mode ends,
  // else it slides back up.
  const pullTop = useRef(null);
  const topStart = (e) => {
    dismissReadingHint();
    const bar = document.querySelector(".main .topbar");
    if (!bar) return;
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch (err) { /* moves still come */ }
    const h = bar.offsetHeight || 52;
    pullTop.current = { y: e.clientY, h, bar, off: 0 };
    bar.style.transition = "none";
    bar.style.visibility = "visible";
    bar.style.transform = `translateY(${-h}px)`;
  };
  const topMove = (e) => {
    const d = pullTop.current;
    if (!d) return;
    d.off = rubber(e.clientY - d.y, d.h);
    d.bar.style.transform = `translateY(${d.off - d.h}px)`;
  };
  const topEnd = (cancelled) => {
    const d = pullTop.current;
    pullTop.current = null;
    if (!d) return;
    const leave = !cancelled && d.off > d.h / 3;
    d.bar.style.transition = "";
    d.bar.style.transform = leave ? "translateY(0)" : `translateY(${-d.h}px)`;
    setTimeout(() => {
      d.bar.style.transform = ""; d.bar.style.visibility = ""; d.bar.style.transition = "";
      if (leave) setReadingMode(false);
    }, 220);
  };
  // The strip follows the finger from the bottom edge (1:1); let go past a third of its height and it slides the rest
  // of the way up, else back down. A plain tap opens it too.
  const drag = useRef(null);
  const noBrowserGesture = (e) => { if (e.cancelable) e.preventDefault(); }; // no page scroll / pull-to-refresh
  const dragStart = (e) => {
    dismissReadingHint();
    const box = document.querySelector(".composer");
    if (!box) return;
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch (err) { /* no capture: moves still come */ }
    const h = box.offsetHeight || 56;
    drag.current = { y: e.clientY, h, box, off: 0, moved: false };
    box.style.transition = "none";
    box.style.visibility = "visible";
    box.style.transform = `translateY(${h}px)`;
  };
  // Past its full height the strip still follows a little (rubber band), so the end never feels stuck.
  const rubber = (raw, h) => (raw <= h ? Math.max(0, raw) : h + Math.min(24, (raw - h) * 0.25));
  const dragMove = (e) => {
    const d = drag.current;
    if (!d) return;
    d.off = rubber(d.y - e.clientY, d.h);
    if (Math.abs(d.y - e.clientY) > 6) d.moved = true;
    d.box.style.transform = `translateY(${d.h - d.off}px)`;
  };
  const dragEnd = (cancelled) => {
    const d = drag.current;
    drag.current = null;
    if (!d) return;
    const open = !cancelled && (!d.moved || d.off > d.h / 3);
    d.box.style.transition = "";
    d.box.style.transform = open ? "translateY(0)" : `translateY(${d.h}px)`;
    setTimeout(() => { d.box.style.transform = ""; d.box.style.visibility = ""; }, 260);
    if (open) setWriteOpen(true);
  };
  useEffect(() => { if (reading) { flashExit(4000); maybeShowReadingHint(); } }, []); // opened in reading mode: show once how to leave it
  // In reading mode with the strip away, a tap on the text shows the way out for a moment.
  useEffect(() => {
    if (!reading || writeOpen) return undefined;
    let down = null;
    const start = (e) => { down = { x: e.clientX, y: e.clientY }; };
    const end = (e) => {
      if (down && Math.abs(e.clientX - down.x) < 8 && Math.abs(e.clientY - down.y) < 8 && e.target.closest
        && e.target.closest(".vlist") && !e.target.closest("button, a, summary, input, textarea, [role=menu]")) flashExit();
      down = null;
    };
    document.addEventListener("pointerdown", start, true);
    document.addEventListener("pointerup", end, true);
    return () => { document.removeEventListener("pointerdown", start, true); document.removeEventListener("pointerup", end, true); };
  }, [reading, writeOpen]);
  useEffect(() => { // the box slid out: the keyboard comes with it
    if (writeOpen) setTimeout(() => { const t = document.querySelector(".composer textarea"); if (t) t.focus(); }, 30);
  }, [writeOpen]);
  // While the box is out: a tap on the chat text or a swipe down on the box puts it away (the draft stays).
  useEffect(() => {
    if (!reading || !writeOpen) return undefined;
    let down = null;
    const start = (e) => { down = { y: e.clientY, x: e.clientX, inBox: Boolean(e.target.closest && e.target.closest(".composer")) }; };
    const move = (e) => {
      if (down && down.inBox && e.clientY - down.y > 40 && Math.abs(e.clientX - down.x) < 40) { down = null; setWriteOpen(false); }
    };
    const end = (e) => {
      // a tap anywhere outside the strip (not a scroll) puts it away
      if (down && !down.inBox && Math.abs(e.clientY - down.y) < 8 && Math.abs(e.clientX - down.x) < 8) setWriteOpen(false);
      down = null;
    };
    // By itself after N seconds (setting reading_hide_seconds, default 4; 0 = never) while nothing is written in it.
    const seconds = settings.reading_hide_seconds ?? 4;
    let timer = null;
    const arm = () => {
      clearTimeout(timer);
      if (!seconds) return;
      timer = setTimeout(() => {
        const t = document.querySelector(".composer textarea");
        if (!t || !t.value.trim()) setWriteOpen(false); else arm();
      }, seconds * 1000);
    };
    arm();
    document.addEventListener("pointerdown", start, true);
    document.addEventListener("pointermove", move, true);
    document.addEventListener("pointerup", end, true);
    document.addEventListener("input", arm, true);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("pointerdown", start, true);
      document.removeEventListener("pointermove", move, true);
      document.removeEventListener("pointerup", end, true);
      document.removeEventListener("input", arm, true);
    };
  }, [reading, writeOpen, settings.reading_hide_seconds]);
  const chatsLoadedRef = useRef(false);
  chatsLoadedRef.current = chatsLoaded;
  const [sheet, setSheet] = useState(null); // phone: the section of the left panel shown under the bar
  const [searching, setSearching] = useState(false); // phone: the search line is open
  const [showAssistant, setShowAssistant] = useState(false);
  const [assistantStart, setAssistantStart] = useState(null); // {text}: «Попросить помощника» begins a request
  const [pickingNewChat, setPickingNewChat] = useState(false); // «Новый чат с…»
  const [showCharacterChats, setShowCharacterChats] = useState(false); // «Все чаты с <имя>» from the chat menu
  const [showSearch, setShowSearch] = useState(false); // the search across all chats
  const [searchSeed, setSearchSeed] = useState(null); // { query, place } when opened programmatically
  const [pendingFound, setPendingFound] = useState(null); // a result in another chat, shown once that chat is loaded
  const [assistantMsg, setAssistantMsg] = useState(null); // a conversation message to scroll to
  const [assistantConv, setAssistantConv] = useState(""); // a conversation to open (from the 🪄 mark)
  const [assistantState, setAssistantState] = useState({ running: [], waiting: [] });
  const { mode: menuMode, folded: menuFolded } = useLayout(); // menu on top / at the side, folded or not
  const pluginUi = usePluginUi(); // side panels of plugins
  const assistantRef = useRef({ changed() {}, show() {} }); // the event stream outlives renders: it calls the newest
  const [toast, setToast] = useState(null); // { text, kind } from core/notify.js
  const [toastClosing, setToastClosing] = useState(false);
  const toastExitTimer = useRef(null);
  const [searchResults, setSearchResults] = useState(null);
  const [jumpTo, setJumpTo] = useState(null); // { id } of the found message being shown
  const foundTimer = useRef(null);
  const [branchNotice, setBranchNotice] = useState(null); // { prevLeafId } after starting a new branch
  const [selecting, setSelecting] = useState(false); // checkbox mode for changing roles in bulk
  const [selected, setSelected] = useState(() => new Set());
  const [bulkRole, setBulkRole] = useState("user");
  const [numbers, setNumbers] = useState("");
  const [showMembers, setShowMembers] = useState(false);
  const [members, setMembers] = useState([]); // of the open chat: avatars by reply, "ответь ты" buttons
  const [editingCharacter, setEditingCharacter] = useState(undefined); // id, null = new, undefined = closed
  const [editingLorebook, setEditingLorebook] = useState(null); // lorebook id opened by assistant ui_action
  const [promptOf, setPromptOf] = useState(null); // message whose prompt is shown
  const [showNotes, setShowNotes] = useState(false);
  const [notesNumbers, setNotesNumbers] = useState(null); // "1-52 68-72" open in the window over the chat
  const [attached, setAttached] = useState([]); // notes kept after messages: hidden and visible
  const [showHidden, setShowHidden] = useState(() => store.get("tavern.showHiddenNotes") === "1");
  const [notesOpen, setNotesOpen] = useState({}); // message id -> true/false after 📝 or ✕ there
  const [notesFor, setNotesFor] = useState(null); // {message, shown}: the drop-down with one message's notes
  const [plugins, setPlugins] = useState({ plugins: [], commands: [], generators: [] }); // GET /plugins
  const [asks, setAsks] = useState([]); // plugins asking to call a model (access setting "ask")

  const onError = useCallback((message, promptId = null) => {
    if (promptId) {
      notify(message, {
        kind: "error",
        timeout: 12000,
        action: { label: "Что видела модель", onClick: () => setPromptOf({ promptId, error: message }) },
      });
    } else {
      notify(message, "error");
    }
  }, []);
  useEffect(() => subscribe((next) => {
    clearTimeout(toastExitTimer.current);
    if (next) {
      setToast(next);
      setToastClosing(false);
    } else {
      setToastClosing(true);
      toastExitTimer.current = setTimeout(() => {
        setToast(null);
        setToastClosing(false);
      }, 140);
    }
  }), []);

  const chat = useChat(chatId, onError);
  const regexShown = useRegexDisplay(chatId, chat.messages, chat.streams); // regex rules for the screen (stage 11)

  // Plugins: the list (their web parts load from it) and the app-wide event stream for their questions.
  const loadPlugins = () => api.get("/plugins").then(async (d) => {
    setPlugins(d);
    setAsks(d.asks);
    await syncPlugins(d.plugins);
  }).catch((e) => onError(e.message));
  const loadBackupStatus = () => api.get("/backups/status").then(setBackupStatus).catch(() => {});
  useEffect(() => {
    loadPlugins();
    loadBackupStatus();
    const loadAssistantState = () => api.get("/assistant/state").then(setAssistantState).catch(() => {});
    loadAssistantState();
    const source = new EventSource("/api/events");
    source.onmessage = (message) => {
      const event = JSON.parse(message.data);
      if (event.type === "regex") window.dispatchEvent(new Event("tavern:regex"));
      else if (event.type === "regex_skipped") {
        onError(`Регекс-правило «${event.rules.map((r) => r.name).join("», «")}» ${event.rules[0].why}, поэтому пропущено. ` +
          "Исправьте шаблон: Настройки → Регекс.");
      } else if (event.type === "plugins") loadPlugins();
      else if (event.type === "plugin_ask") setAsks((a) => [...a.filter((x) => x.id !== event.ask.id), event.ask]);
      else if (event.type === "plugin_asked") setAsks((a) => a.filter((x) => x.id !== event.id));
      else if (event.type === "plugin") pluginNotice(event);
      else if (event.type === "job") emit("job", event);
      else if (event.type === "assistant_changed") assistantRef.current.changed();
      else if (event.type === "assistant_show") assistantRef.current.show(event);
      else if (event.type === "assistant_capture") handleCapture(event);
      else if (event.type === "assistant_ui") handleAssistantUi(event);
      else if (event.type === "assistant_state") loadAssistantState();
      else if (event.type === "backups") { loadBackupStatus(); window.dispatchEvent(new Event("tavern:backups")); }
      else if (event.type === "restored") location.reload();
    };
    return () => source.close();
  }, []);
  // Google sends the browser back here after «Войти через Google» (stage 9б): hand the address to the
  // server, clean it from the address bar and show the «Копии» tab.
  useEffect(() => {
    const q = new URLSearchParams(location.search);
    if (!q.get("state") || !(q.get("code") || q.get("error"))) return;
    const address = location.href;
    history.replaceState(null, "", location.pathname);
    setShowSettings("backups");
    api.post("/backups/gdrive/finish", { address })
      .then(() => notify("Google Диск подключён", "ok"))
      .catch((e) => onError(e.message));
  }, []);
  // "/roll 2d6": a plugin's command. Unknown commands are sent as ordinary text.
  const runCommand = async (text) => {
    if (!chatId) { onError("Сначала откройте чат"); return false; }
    try {
      const result = await api.post("/plugins/command", { chat_id: chatId, text });
      if (!result.handled) { onError(`Нет такой команды: ${text.split(" ")[0]}`); return false; }
      chat.reload();
      return result;
    } catch (e) {
      onError(e.message);
      return false;
    }
  };
  setPluginEnv({ toast: (text) => notify(text, "info"), chatId: () => chatId, reloadChat: () => chat.reload(), command: runCommand,
    showMessage: (message) => showFound(message),
    openCharacter: (id) => { refresh(); setEditingCharacter(id); } });
  const isCommand = (text) => text.startsWith("/") &&
    plugins.commands.some((c) => c.name === text.slice(1).split(/\s/)[0].toLowerCase());
  const { summary: spend, reload: reloadSpending } = useSpending(chatId);

  const retry = useRef(null);
  const refresh = async () => {
    clearTimeout(retry.current);
    try {
      const [c, l, s, t] = await Promise.all([
        api.get("/characters"), api.get("/chats"), api.get("/settings"), api.get("/themes"),
      ]);
      setCharacters(c.characters);
      setChats(l.chats);
      setChatsLoaded(true);
      setSettings(s);
      setThemes(t);
    } catch (e) {
      // The server is starting or the network blinked (a phone waking up): try again by itself, and never take
      // the remembered chat away because the list did not come.
      if (!chatsLoadedRef.current) retry.current = setTimeout(refresh, 3000);
      onError(e.message);
    } finally {
      setLoaded(true);
    }
  };
  useEffect(() => { refresh(); }, []);
  useEffect(() => { window.addEventListener("tavern:settings-changed", refresh); return () => window.removeEventListener("tavern:settings-changed", refresh); }, []);
  // The assistant changed something (or undid it): lists, books, the open chat and its members reload
  // (the settings reload brings a new theme too). "show": it opens a chat or a character for the user.
  const assistantChanged = () => {
    refresh();
    window.dispatchEvent(new Event("tavern:lorebooks"));
    window.dispatchEvent(new Event("tavern:groups"));
    if (chatId) { chat.reload(); chat.refreshInfo(); loadMembers(); }
  };
  assistantRef.current = {
    changed: assistantChanged,
    show: (event) => {
      if (event.chat_id) open(event.chat_id);
      else if (event.character_id) setEditingCharacter(event.character_id);
    },
  };
  setAssistantUiBridge({
    getState: () => {
      const dialogs = [];
      if (showSettings) dialogs.push({ kind: "settings", tab: typeof showSettings === "string" ? showSettings : "main" });
      if (showMembers) dialogs.push({ kind: "members" });
      if (showNotes) dialogs.push({ kind: "notes" });
      if (editingCharacter !== undefined) dialogs.push({ kind: "character_editor", character_id: editingCharacter });
      if (editingLorebook) dialogs.push({ kind: "lorebook_editor", lorebook_id: editingLorebook });
      if (showSearch) dialogs.push({ kind: "search" });
      if (promptOf) dialogs.push({ kind: "prompt_view", message_id: promptOf.id });
      if (pickingNewChat) dialogs.push({ kind: "new_chat_picker" });
      if (showCharacterChats) dialogs.push({ kind: "character_chats" });
      const cb = getComposerBridge();
      return {
        screen: chat.chat ? "chat" : "home",
        layout: { menu_mode: menuMode, menu_folded: menuFolded, sheet, reading_mode: reading },
        open_chat: chat.chat ? {
          id: chat.chat.id,
          title: chat.chat.title || "",
          running: Boolean(chat.running),
          chat_view: (chat.chat.meta && chat.chat.meta.chat_view) || settings.chat_view || "bubbles",
          messages_loaded: chat.messages.length,
        } : null,
        open_dialogs: dialogs,
        composer: cb ? { text_length: (cb.text() || "").length } : null,
      };
    },
    act: async (action, payload) => {
      if (action === "go_home") { goHome(); return { did: "go_home" }; }
      if (action === "open_chat") {
        const cid = payload.chat_id;
        if (!cid) throw new Error("Укажите chat_id");
        if (cid !== chatId) open(cid);
        if (payload.message_id) {
          const hit = {
            chat_id: cid,
            id: payload.message_id,
            depth: typeof payload.depth === "number" ? payload.depth : 0,
            on_path: payload.on_path !== undefined ? Boolean(payload.on_path) : true,
          };
          if (cid === chatId && chat.chat) showFound(hit).catch((e) => onError(e.message));
          else setPendingFound(hit);
        }
        return { did: "open_chat", chat_id: cid, message_id: payload.message_id || null };
      }
      if (action === "create_new_chat") {
        await newChat(payload.character_id || null);
        return { did: "create_new_chat", character_id: payload.character_id || null };
      }
      if (action === "open_settings") {
        setShowSettings(payload.tab || "main");
        return { did: "open_settings", tab: payload.tab || "main" };
      }
      if (action === "close_dialogs") {
        setShowSettings(false);
        setShowMembers(false);
        setShowNotes(false);
        setEditingCharacter(undefined);
        setEditingLorebook(null);
        setShowSearch(false);
        setSearchSeed(null);
        setPromptOf(null);
        setPickingNewChat(false);
        setShowCharacterChats(false);
        setSheet(null);
        closeMenu();
        return { did: "close_dialogs" };
      }
      if (action === "open_character") {
        setEditingCharacter(payload.character_id === undefined ? null : payload.character_id);
        return { did: "open_character", character_id: payload.character_id ?? null };
      }
      if (action === "open_character_chats") {
        if (!chat.chat && !payload.character_id) throw new Error("Откройте чат с персонажем или укажите character_id");
        setShowCharacterChats(true);
        return { did: "open_character_chats" };
      }
      if (action === "open_lorebook") {
        if (!payload.lorebook_id) throw new Error("Укажите lorebook_id");
        setEditingLorebook(payload.lorebook_id);
        return { did: "open_lorebook", lorebook_id: payload.lorebook_id };
      }
      if (action === "open_members") {
        if (!chat.chat) throw new Error("Сначала откройте чат");
        setShowMembers(true);
        return { did: "open_members" };
      }
      if (action === "open_notes") {
        if (!chat.chat) throw new Error("Сначала откройте чат");
        setShowNotes(true);
        return { did: "open_notes" };
      }
      if (action === "open_search") {
        const seedPlace = payload.scope === "assistant" ? "assistant" : (payload.scope === "chats" ? "chats" : "");
        setSearchSeed({ query: String(payload.query || ""), place: seedPlace });
        openSearch();
        return { did: "open_search", query: String(payload.query || "") };
      }
      if (action === "open_search_in_chat") {
        if (!chat.chat) throw new Error("Сначала откройте чат");
        const q = String(payload.query || "").trim();
        if (!q) throw new Error("Укажите query для поиска по чату");
        setSearchSeed({ query: q, place: "this" });
        openSearch();
        return { did: "open_search_in_chat", query: q };
      }
      if (action === "open_prompt") {
        const mid = payload.message_id;
        const msg = mid ? chat.messages.find((m) => m.id === mid) : [...chat.messages].reverse().find((m) => m.role === "assistant");
        if (!msg) throw new Error("Сообщение не найдено в открытом чате");
        setPromptOf(msg);
        return { did: "open_prompt", message_id: msg.id };
      }
      if (action === "open_branches") {
        const mid = payload.message_id;
        if (!mid) throw new Error("Укажите message_id");
        const res = await api.get(`/messages/${mid}/branches`);
        return { did: "open_branches", message_id: mid, branches: res.branches || [] };
      }
      if (action === "open_sheet") {
        const sec = payload.section || null;
        if (sec && !["chats", "characters", "lorebooks"].includes(sec)) throw new Error("section: chats | characters | lorebooks | null");
        if (menuMode === "side" && sec) {
          setMenuFolded(false);
          window.dispatchEvent(new CustomEvent("tavern:side-open", { detail: sec }));
        }
        setSheet(sec);
        return { did: "open_sheet", section: sec };
      }
      if (action === "open_new_chat_picker") { setPickingNewChat(true); return { did: "open_new_chat_picker" }; }
      if (action === "open_plugin_window") {
        const pid = String(payload.plugin_id || "").trim();
        const win = pluginUi.windows.find((w) => w.owner === pid);
        if (!win) throw new Error(`Окно дополнения «${pid}» не найдено или выключено`);
        win.open();
        return { did: "open_plugin_window", plugin_id: pid };
      }
      if (action === "set_menu_mode") {
        const mode = payload.mode === "side" ? "side" : "top";
        setMenuMode(mode);
        return { did: "set_menu_mode", mode };
      }
      if (action === "set_menu_folded") {
        const folded = Boolean(payload.folded);
        setMenuFolded(folded);
        return { did: "set_menu_folded", folded };
      }
      if (action === "set_reading_mode") {
        if (!chat.chat && payload.enabled) throw new Error("Режим чтения включается в открытом чате");
        setReadingMode(Boolean(payload.enabled));
        return { did: "set_reading_mode", enabled: Boolean(payload.enabled) };
      }
      if (action === "set_show_hidden_notes") {
        chooseShowHidden(Boolean(payload.enabled));
        return { did: "set_show_hidden_notes", enabled: Boolean(payload.enabled) };
      }
      if (action === "set_chat_view") {
        const view = String(payload.view || "");
        if (!["", "bubbles", "document"].includes(view)) throw new Error("view: bubbles | document | ''");
        if (chatId) await setChatView(view);
        else await api.put("/settings", { chat_view: view || "bubbles" }).then(refresh);
        return { did: "set_chat_view", view };
      }
      if (action === "set_chat_density") {
        const density = payload.density === "roomy" ? "roomy" : "compact";
        await api.put("/settings", { chat_density: density });
        await refresh();
        return { did: "set_chat_density", density };
      }
      if (action === "set_chat_font_size") {
        const sz = payload.size;
        await api.put("/settings", { chat_font_size: sz === null || sz === "" ? "" : Math.max(12, Math.min(28, Number(sz))) });
        await refresh();
        return { did: "set_chat_font_size", size: sz };
      }
      if (action === "set_thinking_display") {
        const mode = String(payload.mode || "");
        if (!["folded", "open", "hidden"].includes(mode)) throw new Error("mode: folded | open | hidden");
        await api.put("/settings", { thinking_display: mode });
        await refresh();
        return { did: "set_thinking_display", mode };
      }
      if (action === "set_message_actions") {
        const mode = payload.mode === "always" ? "always" : "menu";
        await api.put("/settings", { message_actions: mode });
        await refresh();
        return { did: "set_message_actions", mode };
      }
      if (action === "set_composer_text") {
        const cb = getComposerBridge();
        if (!cb) throw new Error("Поле ввода сейчас не открыто (сначала откройте чат)");
        const prev = cb.text() || "";
        const next = String(payload.text ?? "");
        cb.replace([{ start: 0, end: prev.length, text: next }], next.length);
        return { did: "set_composer_text", length: next.length };
      }
      if (action === "scroll_to_message") {
        const mid = payload.message_id;
        if (!mid) throw new Error("Укажите message_id");
        const hit = {
          id: mid,
          depth: typeof payload.depth === "number" ? payload.depth : 0,
          on_path: payload.on_path !== undefined ? Boolean(payload.on_path) : true,
        };
        await showFound(hit);
        return { did: "scroll_to_message", message_id: mid };
      }
      if (action === "scroll_to_bottom") {
        const list = document.querySelector(".vlist");
        if (!list) throw new Error("Чат не открыт");
        list.scrollTop = list.scrollHeight;
        return { did: "scroll_to_bottom" };
      }
      if (action === "scroll_to_top") {
        const list = document.querySelector(".vlist");
        if (!list) throw new Error("Чат не открыт");
        list.scrollTop = 0;
        return { did: "scroll_to_top" };
      }
      throw new Error(`Неизвестное действие интерфейса: ${action}`);
    },
  });
  const loadMembers = () => chatId
    ? api.get(`/chats/${chatId}/members`).then((d) => setMembers(d.members.filter((m) => m.character_id))) // empty places have no card and never speak
      .catch((e) => { if (e.status !== 404) onError(e.message); })
    : setMembers([]);
  // After each reply too: a plugin or an agent may have brought a character into the scene.
  useEffect(() => { if (!chat.running) loadMembers(); }, [chatId, chat.running]);
  useEffect(() => {
    if (chatId) store.set("tavern.chat", chatId);
    else store.del("tavern.chat");
  }, [chatId]);
  // A chat that no longer exists (deleted, other data dir): fall back to the empty screen. Only once the list
  // really came from the server: a failed first load must not forget the chat that was open.
  useEffect(() => {
    if (chatsLoaded && chatId && !chats.some((c) => c.id === chatId)) setChatId(null);
  }, [chatsLoaded, chats, chatId]);
  // Refresh the chat list (titles, order) after each finished generation.
  useEffect(() => { if (!chat.running) refresh(); }, [chat.running]);
  // Notes on messages: after opening a chat and after each reply (it may have placed notes).
  const loadAttached = () => {
    if (!chatId) { setAttached([]); return; }
    api.get(`/chats/${chatId}/message-notes`).then((d) => setAttached(d.notes)).catch((e) => { if (e.status !== 404) onError(e.message); }); // 404: a remembered chat that is gone
  };
  useEffect(() => { if (!chat.running) loadAttached(); }, [chatId, chat.running]);
  useEffect(() => setNotesOpen({}), [chatId]);
  const chooseShowHidden = (on) => {
    setShowHidden(on);
    // "Show all" wins over notes hidden one by one; notes opened one by one stay open.
    setNotesOpen((o) => Object.fromEntries(Object.entries(o).filter(([, open]) => open)));
    store.set("tavern.showHiddenNotes", on ? "1" : "0");
  };
  const clearHidden = () => api.del(`/chats/${chatId}/message-notes?kind=hidden`).then(loadAttached)
    .catch((e) => onError(e.message));

  // Theme: the open character's own theme, else the general one. Effects run only if allowed.
  const characterId = chatId && chat.chat ? chat.chat.character_id : null;
  const character = characters.find((c) => c.id === characterId) || null;
  const themeId = (characterId && (settings.character_themes || {})[characterId]) || settings.theme || "default";
  const theme = themes.themes.find((t) => t.id === themeId) || themes.themes.find((t) => t.id === "default");
  const runScript = scriptAllowed(theme, settings);
  useEffect(() => {
    if (theme) applyTheme(theme, { runScript, onScriptError: onError });
  }, [theme && theme.id, theme && theme.script_sha256, theme && theme.base, runScript]);
  // The notice «оформление отключено» follows the choice: a theme picked again by hand is on, so the notice goes.
  const themeChoice = JSON.stringify([settings.theme || "", settings.character_themes || {}]);
  const firstChoice = useRef(null);
  useEffect(() => {
    if (!loaded) return;
    if (firstChoice.current === null) { firstChoice.current = themeChoice; return; } // the notice was drawn for this one
    if (themeChoice !== firstChoice.current) { firstChoice.current = themeChoice; syncLookNotice().catch(() => {}); }
  }, [loaded, themeChoice]);

  // Events for theme effects. They are fired after the theme applied, so a fresh script sees them.
  useEffect(() => {
    emit("chat", { chatId, characterId, characterName: character ? character.name : null });
  }, [chatId, characterId, theme && theme.id]);
  const wasRunning = useRef(false);
  useEffect(() => {
    emit("generation", { running: chat.running });
    const last = chat.messages[chat.messages.length - 1];
    if (wasRunning.current && !chat.running && last) emit("message", { role: last.role, text: last.content, id: last.id, characterId: last.character_id || null });
    wasRunning.current = chat.running;
  }, [chat.running]);

  // Leaving a chat for the home page keeps the chat; the browser's Back does the same, and Forward returns.
  const isTabletSide = () => menuMode === "side"
    && window.matchMedia && window.matchMedia("(min-width: 721px) and (max-width: 1099px)").matches;
  const open = (id) => {
    if (id && !chatId) { try { history.pushState({ chat: id }, ""); } catch (e) { /* no history */ } }
    else if (id) { try { history.replaceState({ chat: id }, ""); } catch (e) { /* no history */ } }
    setChatId(id);
    setSheet(null);
    if (isTabletSide()) setMenuFolded(true);
  };
  // A tap or a press outside the open drop-down (and outside the bar that opened it) closes it.
  useEffect(() => {
    if (!sheet) return undefined;
    const outside = (e) => {
      const t = e.target;
      const el = t && (t.closest ? t : t.parentElement);
      if (el && el.closest(".sidebar, .menubar, .topbar-menu, .topbar-menu-right, .phone-nav, .menu, .overlay, .toast, .dialog")) return;
      setSheet(null);
    };
    document.addEventListener("pointerdown", outside, true);
    return () => document.removeEventListener("pointerdown", outside, true);
  }, [sheet]);
  // Tablet side drawer closes on Escape.
  useEffect(() => {
    if (menuMode !== "side" || menuFolded) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape" && isTabletSide()) setMenuFolded(true);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [menuMode, menuFolded]);
  const goHome = () => {
    setSheet(null);
    if (isTabletSide()) setMenuFolded(true);
    if (history.state && history.state.chat) history.back(); // popstate closes the chat
    else setChatId(null);
  };
  useEffect(() => {
    // A chat restored from the last visit gets a "home" entry below it, so Back leads home, not away.
    try { if (chatId) { history.replaceState({ home: true }, ""); history.pushState({ chat: chatId }, ""); } } catch (e) { /* no history */ }
    const onPop = (e) => { setSheet(null); setChatId(e.state && e.state.chat ? e.state.chat : null); };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const newChat = async (characterId) => {
    try {
      const created = await api.post("/chats", { character_id: characterId });
      await refresh();
      open(created.chat.id);
    } catch (e) {
      onError(e.message);
    }
  };

  const importCard = async (file) => {
    try {
      if (file.type === "image/png" || file.name.toLowerCase().endsWith(".png")) {
        await api.postBinary("/characters/import/png", file, "image/png");
      } else {
        const card = JSON.parse(await file.text());
        await api.post("/characters", card);
      }
      await refresh();
    } catch (e) {
      onError(e instanceof SyntaxError ? "Файл не является корректным JSON" : e.message);
    }
  };

  const exportCharacter = (id) => {
    window.location.href = `/api/characters/${id}/export.png`;
  };

  const exportChat = () => {
    if (chatId) window.location.href = `/api/chats/${chatId}/export.jsonl`;
  };

  const importChat = async (file) => {
    try {
      const created = await fetch("/api/chats/import.jsonl", {
        method: "POST", body: await file.text(),
        headers: { "Content-Type": "application/x-ndjson", "X-Filename": encodeURIComponent(file.name || "") },
      });
      if (!created.ok) {
        const error = await created.json().catch(() => null); // a proxy's error page is not JSON
        throw new Error(error?.error?.message || `Не удалось импортировать чат (ошибка ${created.status})`);
      }
      const data = await created.json();
      await refresh();
      open(data.chat.id);
      if (data.empty_members?.length) {
        const names = data.empty_members.map((n) => `«${n}»`).join(", ");
        const toMembers = await ask(`В чате были персонажи, которых нет или имя совпадает: ${names}. Они оставлены пустыми `
          + "местами. Нажмите «Заменить» в участниках чата и выберите своего персонажа: тогда прежние реплики станут его репликами.",
        { ok: "Открыть участников", cancel: "Позже" });
        if (toMembers) setShowMembers(true);
      }
    } catch (e) {
      onError(e.message);
    }
  };

  const deleteChat = async (id) => {
    try {
      await api.del(`/chats/${id}`);
      if (id === chatId) setChatId(null);
    } catch (e) {
      onError(e.message); // it still exists: stays open
    }
    refresh();
  };

  const deleteCharacter = async (id) => {
    await api.del(`/characters/${id}`).catch((e) => onError(e.message));
    refresh();
  };

  // Search, branch and selection panels belong to one chat; the reply role is remembered per chat.
  useEffect(() => {
    setSearchResults(null);
    setBranchNotice(null);
    setSelecting(false);
    setSelected(new Set());
    setNumbers("");
    setSearching(false);
  }, [chatId]);

  const toggleSelected = (id) => setSelected((s) => {
    const next = new Set(s);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  // Picked checkboxes and typed numbers are combined; "Все" covers the whole active branch on the server.
  const applyRoles = async (everything) => {
    const target = everything ? { all: true } : { ids: [...selected], numbers };
    if (!everything && !selected.size && !numbers.trim()) {
      onError("Отметьте сообщения или введите номера, например 1-5, 8");
      return;
    }
    await chat.setRoles(bulkRole, target);
    setSelected(new Set());
    setNumbers("");
  };

  const openBranchMenu = async (message, anchor, currentNextId) => {
    if (anchor.getAttribute("aria-expanded") === "true") { closeMenu(); return; }
    try {
      const { branches } = await chat.branches(message.id);
      if (!branches || !branches.length) {
        chat.clearBranchCount(message.id);
        return;
      }
      openMenu(anchor, branches.map((b, i) => {
        const active = b.id === currentNextId;
        const preview = (b.content || "").replace(/\s+/g, " ").trim().slice(0, 60) || "Пустое сообщение";
        return {
          icon: active ? "check" : "git-branch",
          label: `${active ? "Текущая: " : `Ветка ${i + 1}: `}${preview}`,
          disabled: active,
          onClick: () => selectBranch(b.id),
        };
      }));
    } catch (e) {
      onError(e.message);
    }
  };

  // Switches to the branch through this message (and its newest continuation).
  const selectBranch = async (messageId) => {
    setBranchNotice(null);
    setSearchResults(null);
    await chat.selectBranch(messageId);
  };

  // A found message: bring it into the view and mark it for a moment. Another branch closes the
  // list (its marks of "this branch" are stale); on the same branch the list stays for the next find.
  const showFound = async (message) => {
    if (!message.on_path) setSearchResults(null);
    await chat.reveal(message);
    setJumpTo({ id: message.id });
    clearTimeout(foundTimer.current);
    foundTimer.current = setTimeout(() => setJumpTo(null), FOUND_MS);
  };

  // A result of the search across all chats: this chat at that message, or the assistant's conversation.
  const openFound = (hit) => {
    setShowSearch(false);
    if (hit.scope === "assistant") {
      setAssistantConv(hit.chat_id);
      setAssistantMsg({ conv: hit.chat_id, id: hit.id, stamp: Date.now() });
      openAssistant();
      return;
    }
    if (hit.chat_id !== chatId) open(hit.chat_id);
    setPendingFound(hit);
  };
  useEffect(() => {
    if (!pendingFound || !chat.chat || chat.chat.id !== pendingFound.chat_id) return;
    const hit = pendingFound;
    setPendingFound(null);
    showFound(hit).catch((e) => onError(e.message));
  }, [pendingFound, chat.chat && chat.chat.id]);

  const branchFrom = async (messageId) => {
    const prevLeafId = lastId && lastId !== messageId ? lastId : null;
    await chat.branchFrom(messageId);
    setBranchNotice(prevLeafId ? { prevLeafId } : null);
  };

  const renameChat = async (id, title) => {
    try {
      await api.put(`/chats/${id}`, { title });
      await refresh();
      if (id === chatId) chat.refreshInfo();
    } catch (e) {
      onError(e.message);
    }
  };

  const lastId = chat.messages.length ? chat.messages[chat.messages.length - 1].id : null;
  const visibleMessages = chat.messages.filter((m) => !m.hidden);
  const nextIdById = new Map();
  for (let i = 0; i < visibleMessages.length - 1; i += 1) nextIdById.set(visibleMessages[i].id, visibleMessages[i + 1].id);
  const avatar = character && character.avatar ? `/api/characters/${character.id}/avatar` : null;
  // Each reply shows the avatar of the character who wrote it (a chat may have many).
  const avatarOf = (m) => {
    if (m.role !== "assistant") return null;
    if (!m.character_id) return avatar;
    const who = characters.find((c) => c.id === m.character_id);
    return who && who.avatar ? `/api/characters/${who.id}/avatar` : null;
  };
  const cast = members.filter((m) => !m.is_me);
  const notesOf = {};
  for (const n of attached) (notesOf[n.message_id] ||= []).push(n);
  const lastDepth = chat.messages.length ? chat.messages[chat.messages.length - 1].depth : 0;
  const textColors = textColorRules(settings); // «Цветной текст»: "quotes" and the person's own marks
  const disabledHints = disabledPluginHints(plugins, settings);
  const enablePluginHint = async (hint, { message } = {}) => {
    if (!(await ask(hint.title, { ok: "Включить", hint: hint.hint }))) return;
    try {
      await api.post(`/plugins/${hint.id}/enable`, {});
      await loadPlugins();
      if (hint.id === "translate" && message) {
        await runPluginMessageButton("translate", message);
      } else if (hint.id === "memory" || hint.id === "dice") {
        await runPluginComposerButton(hint.id);
      } else if (hint.id === "thoughts" && chatId) {
        await api.put(`/chats/${chatId}/meta`, { generator: "thoughts" });
        await chat.refreshInfo();
        notify("«Дерево мыслей» включено для этого чата", "ok");
      }
    } catch (e) {
      onError(e.message);
    }
  };
  const renderItem = (m) => html`<${Message} message=${m} notes=${notesOf[m.id]} showHidden=${showHidden}
    notesOpen=${notesOpen[m.id]} age=${lastDepth - m.depth}
    onNotesOpen=${(id, open) => setNotesOpen((o) => ({ ...o, [id]: open }))}
    notesDisplay=${settings.notes_display || "few"} thinkingDisplay=${settings.thinking_display || "folded"}
    actionsMode=${settings.message_actions || "menu"} pinned=${settings.message_pinned}
    onOpenNotes=${(message, shownNow) => setNotesFor({ message, shown: shownNow })}
    avatar=${avatarOf(m)} spend=${spend && spend.settings}
    streamText=${chat.streams[m.id] ? chat.streams[m.id].text : null}
    streamThinking=${chat.streams[m.id] ? chat.streams[m.id].thinking : null}
    shown=${regexShown(m, chat.streams[m.id] ? chat.streams[m.id].text : null)}
    textColors=${textColors} reading=${reading} onExitReading=${() => setReadingMode(false)}
    shownThinking=${regexShown.thinking ? regexShown.thinking(m, chat.streams[m.id] ? chat.streams[m.id].thinking : null) : null}
    onRegexUndo=${(id) => api.post(`/regex/messages/${id}/original`).then(() => chat.reload()).catch((e) => onError(e.message))}
    busy=${chat.running} isLast=${m.id === lastId} nextMessageId=${nextIdById.get(m.id) || null} found=${jumpTo && jumpTo.id === m.id}
    selecting=${selecting} selected=${selected.has(m.id)} onSelect=${toggleSelected} onRole=${chat.setRoles}
    onEdit=${chat.edit} onSwipe=${chat.swipe} onRemove=${chat.remove} onRemoveSwipe=${chat.removeSwipe} onRegenerate=${(m) => (m.role === "user" ? chat.continue("assistant") : chat.regenerate())} onContinueMessage=${chat.continueMessage}
    onBranchFrom=${branchFrom} onOpenBranchMenu=${openBranchMenu} onPrompt=${setPromptOf}
    disabledHints=${disabledHints} onEnableHint=${enablePluginHint}
    onExclude=${(id, on) => api.put(`/messages/${id}`, { exclude_from_prompt: on }).then(() => chat.reload())
      .catch((e) => onError(e.message))} />`;

  const shown = chatId && chat.chat;
  const openAssistant = () => { setSheet(null); if (isTabletSide()) setMenuFolded(true); setShowAssistant(true); };
  const askAssistant = (text) => { setAssistantStart({ text }); openAssistant(); };
  const pickNewChat = () => { setSheet(null); if (isTabletSide()) setMenuFolded(true); setPickingNewChat(true); };
  const openSearch = () => { setSheet(null); if (isTabletSide()) setMenuFolded(true); setShowSearch(true); };
  const openSettings = (tab = true) => { setSheet(null); if (isTabletSide()) setMenuFolded(true); setShowSettings(tab); };
  const assistantBusy = assistantState.waiting.length > 0 || assistantState.running.length > 0;
  const openAssistantMark = () => {
    setAssistantConv(assistantState.waiting[0] || assistantState.running[0]);
    openAssistant();
  };
  const toggleSelecting = () => { setSelecting(!selecting); setSelected(new Set()); };
  // How messages look: this chat's own choice (chat meta) or the app setting; «Пузыри» when neither is set.
  const chatView = [chat.chat && chat.chat.meta && chat.chat.meta.chat_view, settings.chat_view].find((v) => v === "document" || v === "bubbles") || "bubbles";
  const setChatView = (view) => api.put(`/chats/${chatId}/meta`, { chat_view: view })
    .then(() => chat.refreshInfo()).catch((e) => onError(e.message));
  const ownChats = character ? chats.filter((c) => c.character_id === character.id).length : 0;
  const chatMenu = () => [
    // As SillyTavern's «Start new chat»: a fresh chat with the same character, and the others with them.
    character
      ? { icon: "message-square-plus", label: `Новый чат: ${character.name}`, onClick: () => newChat(character.id) }
      : { icon: "message-square-plus", label: "Новый чат…", onClick: pickNewChat },
    ...(character && ownChats > 1 ? [{ icon: "message-square", label: `Все чаты: ${character.name} (${ownChats})`,
      onClick: () => setShowCharacterChats(true) }] : []),
    { icon: "book-open", label: "Режим чтения", onClick: () => setReadingMode(true) },
    { icon: "users", label: "Участники, пресет, лорбуки", onClick: () => setShowMembers(true), phone: true },
    { icon: "notebook-pen", label: "Заметки автора", onClick: () => setShowNotes(true), phone: true },
    { icon: "user", label: selecting ? "Закончить смену ролей" : "Сменить роли", onClick: toggleSelecting },
    // One switch (owner, 2026-11-22): the other look for this chat; choosing the general one drops the chat's own.
    (() => {
      const next = chatView === "document" ? "bubbles" : "document";
      const general = settings.chat_view === "document" ? "document" : "bubbles";
      return { icon: next === "document" ? "book-open" : "message-square",
        label: `Вид: ${chatView === "document" ? "Документ" : "Пузыри"} → ${next === "document" ? "Документ" : "Пузыри"}`,
        onClick: () => setChatView(next === general ? "" : next) };
    })(),
    { icon: "download", label: "Скачать чат", href: `/api/chats/${chatId}/export.jsonl` },
    ...disabledHints.filter((h) => h.place === "chat_menu" || h.alsoChatMenu).map((h) => ({
      icon: h.icon, emoji: true, label: h.label, muted: true, onClick: () => enablePluginHint(h),
    })),
  ].filter((item) => !item.phone || window.matchMedia("(max-width: 720px)").matches);
  const onTitleClick = async () => {
    if (!shown || !chat.chat) return;
    const current = (chat.chat.title || "").trim();
    const next = ((await askText("Название чата", {
      value: current,
      placeholder: "Без названия",
      ok: "Сохранить",
      hint: current ? `Текущее название: «${current}»` : "Введите название чата",
    })) || "").trim();
    if (next && next !== current) renameChat(chatId, next);
  };
  const topFolded = menuMode === "side" ? menuFolded : (menuFolded && Boolean(shown));
  return html`
    <div class="app" data-slot="app" data-chat-open=${shown ? "true" : "false"} data-sheet=${sheet ? "open" : "closed"}
      data-menu=${menuMode} data-menu-folded=${topFolded ? "true" : "false"}>
      ${!backupWarningHidden && !showSettings && html`<${BackupWarning} status=${backupStatus}
        onOpen=${() => openSettings("backups")} onClose=${() => setBackupWarningHidden(true)} />`}
      <${Sidebar} characters=${characters} chats=${chats} chatId=${chatId} section=${sheet}
        onOpenChat=${open} onHome=${goHome} onNewChat=${newChat} onPickNewChat=${pickNewChat} onAskAssistant=${askAssistant}
        onImport=${importCard} onImportChat=${importChat}
        onExportCharacter=${exportCharacter} onDeleteChat=${deleteChat} onRenameChat=${renameChat}
        onEditCharacter=${(id) => { setEditingCharacter(id); setSheet(null); }}
        onDeleteCharacter=${deleteCharacter} onSettings=${() => openSettings()}
        onAssistant=${openAssistant} onSearch=${openSearch} settings=${settings} onError=${onError}
        mode=${menuMode} onFold=${menuMode === "side" ? () => { setSheet(null); setMenuFolded(true); } : null} />
      ${menuMode === "side" && !menuFolded && html`<div class="sidebar-backdrop" aria-hidden="true"
        onClick=${() => setMenuFolded(true)} />`}
      ${sheet && html`<${SheetKeys} onClose=${() => setSheet(null)} />`}
      <main class="main" data-slot="chat" data-view=${chatView} data-running=${chat.running ? "true" : "false"}
        data-density=${settings.chat_density === "roomy" ? "roomy" : "compact"}
        data-reading=${reading && shown ? "true" : "false"} data-write=${writeOpen ? "open" : "closed"}
        style=${settings.chat_font_size ? { "--text-reading": `${settings.chat_font_size}px` } : null}>
        <div class="scene" data-slot="scene" aria-hidden="true"></div>
        <div class="topbar" data-slot="topbar" data-folded=${(menuFolded && Boolean(shown)) ? "true" : "false"}
          data-home=${shown ? "false" : "true"} data-assistant-busy=${assistantBusy ? "true" : "false"}>
          ${menuMode === "top" && !topFolded && html`<nav class="topbar-menu only-wide" data-slot="menubar" aria-label="Меню">
            ${shown && html`<${IconButton} icon="chevron-down" label="Свернуть меню" class="fold-menu" data-slot="fold-menu"
              onClick=${() => { setSheet(null); setMenuFolded(true); }} />`}
            <span class="menubar-sections">
              ${SECTIONS.map(([id, icon, label]) => html`<${IconButton} key=${id} icon=${icon} label=${label}
                data-slot=${"menubar-" + id} aria-pressed=${sheet === id} aria-haspopup="true" aria-expanded=${sheet === id}
                onClick=${() => setSheet(sheet === id ? null : id)} />`)}
            </span>
          </nav>`}
          ${menuFolded && Boolean(shown) && html`<span class="phone-folded" data-slot="phone-folded">
            <${IconButton} icon="menu" label="Развернуть верхнюю панель" data-slot="phone-unfold" onClick=${() => setMenuFolded(false)} />
            <button class="brand brand-home icon-btn" data-slot="phone-folded-home" title="На главную: чат останется в списке"
              aria-label="На главную" onClick=${goHome}><${Icon} name="home" /></button>
            <${IconButton} icon="search" label="Поиск: в этом чате или во всех" data-slot="phone-folded-search" onClick=${openSearch} />
            <${IconButton} icon="settings" label="Настройки" data-slot="phone-folded-settings" onClick=${() => openSettings()} />
          </span>`}
          ${(topFolded || menuMode === "side") && html`<span class="menu-folded only-wide" data-slot="menu-folded">
            <${IconButton} icon="menu" label=${menuMode === "side" && !menuFolded ? "Скрыть панель" : "Развернуть меню"}
              data-slot="unfold-menu" onClick=${() => setMenuFolded(menuMode === "side" ? !menuFolded : false)} />
            <button class="brand brand-home icon-btn" data-slot="folded-home" title="На главную: чат останется в списке"
              aria-label="На главную" onClick=${goHome}><${Icon} name="home" /></button>
            <${IconButton} icon="search" label="Поиск: в этом чате или во всех" data-slot="folded-search" onClick=${openSearch} />
            <${IconButton} icon="settings" label="Настройки" data-slot="folded-settings" onClick=${() => openSettings()} />
          </span>`}
          ${shown && html`<${IconButton} icon="chevron-left" label="На главную (чат останется в списке)" class="home-back"
            data-slot="home-back" onClick=${goHome} />`}
          <strong class=${"title" + (shown ? " title-interactive" : "")} data-slot="title"
            role=${shown ? "button" : null} tabindex=${shown ? "0" : null}
            aria-label=${shown ? `Чат: ${((chat.chat.title || "").trim() || "Без названия")}. Нажмите, чтобы переименовать` : null}
            title=${shown ? `${((chat.chat.title || "").trim() || "Без названия")} (нажмите, чтобы изменить)` : ""}
            onClick=${shown ? onTitleClick : null}
            onKeyDown=${shown ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onTitleClick(); } } : null}>
            ${shown ? ((chat.chat.title || "").trim() || "Без названия") : ""}
          </strong>
          <span class="spacer"></span>
          <nav class="phone-nav only-mobile" data-slot="phone-nav" aria-label="Разделы">
            <${IconButton} icon="chevron-down" label="Свернуть верхнюю панель" class="fold-top" data-slot="phone-fold"
              onClick=${() => { setSheet(null); setMenuFolded(true); }} />
            ${SECTIONS.map(([id, icon, label]) => html`<${IconButton} key=${id} icon=${icon} label=${label}
              aria-pressed=${sheet === id} aria-haspopup="true" aria-expanded=${sheet === id}
              onClick=${() => setSheet(sheet === id ? null : id)} />`)}
            <${IconButton} icon="search" label="Поиск: в этом чате или во всех" data-slot="phone-search" onClick=${openSearch} />
            <${IconButton} icon="wand" label=${assistantBusy ? "Помощник: есть работа" : "Помощник"}
              class=${assistantBusy ? "has-mark" : ""}
              onClick=${assistantBusy ? openAssistantMark : openAssistant} />
            <${IconButton} icon="settings" label="Настройки" onClick=${() => openSettings()} />
          </nav>
          ${assistantBusy && html`<button class=${"assistant-mark only-wide" + (assistantState.waiting.length ? " waiting" : "")}
            data-slot="assistant-mark" title="Открыть помощника" onClick=${openAssistantMark}>
            <${Icon} name="wand" /> ${assistantState.waiting.length ? "Ждёт вас" : "Работает"}</button>`}
          ${shown && html`<${SpendingBar} summary=${spend} />`}
          ${shown && html`<${ProfileSwitch} chat=${chat.chat} refreshKey=${String(showSettings)} onChanged=${refresh} onError=${onError} />`}
          ${shown && html`<${ModelChip} chat=${chat.chat} settings=${settings} onChanged=${chat.refreshInfo} onError=${onError} />`}
          ${shown && regexShown.waiting > 0 && html`<button type="button" class="plugin-chip error" data-slot="regex-waiting"
            title=${`Регекс-правила этого чата пришли с карточкой или пресетом и не работают, пока вы их не разрешите (${regexShown.waiting}). Открыть «Регекс»`}
            onClick=${() => openSettings("regex")}>Регекс ждёт: ${regexShown.waiting}</button>`}
          ${shown && html`<${StatusChips} chips=${statusChips()} />`}
          ${shown && html`<${WindowButtons} windows=${pluginUi.windows} />`}
          ${shown && html`<${PanelButtons} panels=${pluginUi.panels} />`}
          ${shown && html`<${IconButton} icon="users" label="Чат: участники, кто говорит, пресет и лорбуки" class="only-wide"
            data-slot="members-button" onClick=${() => setShowMembers(true)} />`}
          ${shown && html`<${IconButton} icon="notebook-pen" label="Заметки автора" class="only-wide"
            data-slot="notes-button" onClick=${() => setShowNotes(true)} />`}
          ${shown && html`<${MenuButton} label="Действия с чатом" class="export-chat" items=${chatMenu} />`}
          ${menuMode === "top" && !topFolded && html`<span class="topbar-menu-right only-wide">
            <${IconButton} icon="search" label="Поиск: в этом чате или во всех" data-slot="menubar-search" onClick=${openSearch} />
            <${IconButton} icon="wand" label=${assistantBusy ? "Помощник: есть работа" : "Помощник"}
              class=${assistantBusy ? "has-mark" : ""} data-slot="menubar-assistant"
              onClick=${assistantBusy ? openAssistantMark : openAssistant} />
            <${IconButton} icon="settings" label="Настройки" data-slot="menubar-settings" onClick=${() => openSettings()} />
          </span>`}
        </div>
        ${shown
          ? html`
            ${chat.messages.filter((m) => !m.hidden).length === 0 && html`<div class="empty" data-slot="empty">
              <${EmptyNote} icon="message-square-text"
                title=${character ? `Беседа с «${character.name}»` : "Сообщений пока нет"}
                hint=${character
                  ? "Напишите реплику в поле ввода или нажмите «Начать беседу», чтобы персонаж заговорил первым."
                  : "Напишите первое сообщение в поле ввода внизу."}>
                ${character && html`<div class="empty-actions">
                  <button type="button" class="primary empty-btn" disabled=${chat.running}
                    onClick=${() => chat.continue("assistant")}>Начать беседу</button>
                </div>`}
              <//></div>`}
            <${VirtualList} items=${visibleMessages} renderItem=${renderItem}
              onReachTop=${chat.loadOlder} resetKey=${chatId} jumpTo=${jumpTo}
              layoutKey=${`${chatView}|${reading ? "read" : ""}|${settings.chat_density || ""}|${settings.chat_font_size || ""}`}
              stickTo=${(chat.messages.find((m) => m.pending) || {}).vkey || null}
              status=${chat.starting ? "Собираю запрос…" : ""} />
            ${chat.lastError && html`<div class="error-banner" data-slot="error-banner" role="alert">
              <${Icon} name="triangle-alert" />
              <span class="error-banner-text">${chat.lastError.message}</span>
              ${chat.lastError.promptId && html`<button type="button" class="error-banner-action"
                data-slot="error-banner-prompt"
                onClick=${() => setPromptOf({ promptId: chat.lastError.promptId, error: chat.lastError.message })}>
                Что видела модель
              </button>`}
              <${IconButton} icon="x" label="Закрыть ошибку" onClick=${chat.clearError} />
            </div>`}
            <div class="chat-actions" data-slot="chat-actions">
              ${(() => {
                // Who writes now: one row of one-shot buttons, no remembered mode (owner, 2026-11-22, UI_MAP §9а-13).
                // «Дописать» = SillyTavern's Continue: the model goes on with its last reply (the same message).
                // «Ответить» (anyone, by the chat's order) is shown when no single name would do the same.
                const last = chat.messages.filter((m) => !m.hidden && !m.pending).slice(-1)[0];
                const extend = last && last.role === "assistant";
                return (extend || cast.length !== 1) && html`<button class="chat-action-main" data-slot="continue-button"
                  disabled=${chat.running}
                  onClick=${() => { setBranchNotice(null); return extend ? chat.continueMessage() : chat.continue("assistant"); }}
                  title=${extend ? "Модель допишет свой последний ответ с того места, где он оборвался (Continue в SillyTavern)"
                    : "Модель ответит на ваше сообщение"}>${extend ? "Дописать" : "Ответить"}</button>`;
              })()}
              ${cast.length > 1 && html`<button data-slot="talk-button" disabled=${chat.running} onClick=${() => { setBranchNotice(null); chat.talk(); }}
                title="Персонажи отвечают друг другу сами, пока не наберётся предел из «Кто говорит» или пока вы не нажмёте «Стоп»">Пусть поговорят</button>`}
              <button type="button" class="speakers-toggle" data-slot="speakers"
                aria-haspopup="menu" aria-label="Кто напишет следующее сообщение"
                disabled=${chat.running}
                title="Выбрать, кто напишет следующее сообщение (персонаж, рассказчик или за вас)"
                onClick=${(e) => {
                  const button = e.currentTarget;
                  if (button.getAttribute("aria-expanded") === "true") { closeMenu(); return; }
                  openMenu(button, [
                    ...cast.map((m) => ({
                      avatar: m.has_avatar ? `/api/characters/${m.character_id}/avatar` : null,
                      icon: m.has_avatar ? null : "bot",
                      label: m.name + (m.muted ? " (молчит)" : ""),
                      muted: m.muted,
                      title: `Пусть ответит ${m.name}` + (m.muted ? " (молчит, но ответит, раз просите)" : ""),
                      onClick: () => { setBranchNotice(null); chat.continue("assistant", m.character_id); },
                    })),
                    cast.length > 0 && { divider: true },
                    {
                      icon: "book-open",
                      label: "Рассказчик",
                      slot: "narrator-button",
                      title: "Модель напишет сообщение от рассказчика (роль «Система»), не от персонажа",
                      onClick: () => { setBranchNotice(null); chat.continue("system"); },
                    },
                    {
                      icon: "user",
                      label: "За меня",
                      slot: "impersonate-button",
                      title: "Модель напишет следующую реплику за вас (impersonate в SillyTavern)",
                      onClick: () => { setBranchNotice(null); chat.continue("user"); },
                    },
                  ]);
                }}>
                <span>Ответит</span>
                <${Icon} name="chevron-down" size="14" />
              </button>
              ${selecting && html`<div class="bulk-roles" role="group" aria-label="Смена ролей у нескольких сообщений">
                <span>Отмечено: ${selected.size}</span>
                <input value=${numbers} placeholder="Номера: 1-5, 8" aria-label="Номера сообщений"
                  onInput=${(e) => setNumbers(e.target.value)} />
                <${Select} value=${bulkRole} aria-label="Новая роль" onChange=${(e) => setBulkRole(e.target.value)}>
                  ${ROLES.map((r) => html`<option key=${r.id} value=${r.id}>${r.label}</option>`)}
                </${Select}>
                <button class="primary" disabled=${chat.running} onClick=${() => applyRoles(false)}>Применить</button>
                <button disabled=${chat.running}
                  onClick=${async () => {
                    const roleLabel = ROLES.find((r) => r.id === bulkRole)?.label || bulkRole;
                    if (await ask("Сменить роль у всех сообщений текущей ветки?", {
                      ok: "Сменить",
                      hint: `Все реплики активной ветки получат роль «${roleLabel}». Прежние роли будут заменены.`,
                    })) applyRoles(true);
                  }}>Всем сообщениям</button>
                <button onClick=${toggleSelecting}>Готово</button>
              </div>`}
              ${searchResults && html`<div class="search-results" data-slot="search-results">
                <div class="panel-head"><strong>${searchResults.length ? `Найдено: ${searchResults.length}` : "Ничего не найдено"}</strong>
                  <span class="spacer"></span>
                  <${IconButton} icon="x" label="Закрыть" onClick=${() => { setSearchResults(null); setSearching(false); }} /></div>
                ${searchResults.map((m) => html`<button key=${m.id} class="result-line" disabled=${chat.running} data-slot="search-result"
                  title=${m.on_path ? "Показать это сообщение" : "Сообщение в другой ветке: откроется она"}
                  onClick=${() => showFound(m)}><span class="msg-num">${m.depth + 1}</span>
                  ${!m.on_path && html`<${Icon} name="git-branch" />`} <span class="result-text">${m.content.slice(0, 80)}</span></button>`)}
              </div>`}
              ${branchNotice && html`<div class="branch-banner" data-slot="branch-banner" role="status">
                <span>Новая ветка. Прежняя сохранена</span>
                <button type="button" class="branch-banner-action" disabled=${chat.running}
                  onClick=${() => selectBranch(branchNotice.prevLeafId)}>Вернуться</button>
                <span class="spacer"></span>
                <${IconButton} icon="x" label="Закрыть подсказку" onClick=${() => setBranchNotice(null)} />
              </div>`}
            </div>
            <div class="reading-dock" data-slot="reading-dock">
            ${reading && html`<div class=${"reading-exit" + (exitHint ? " shown" : "")} data-slot="reading-exit"
              role="status" aria-hidden=${exitHint ? null : "true"}>
              <${Icon} name="book-open" /><span>Режим чтения</span>
              <button type="button" tabindex=${exitHint ? null : "-1"} onClick=${() => setReadingMode(false)}>Выйти</button>
            </div>`}
            ${reading && html`<div class="reading-top" data-slot="reading-top" aria-hidden="true"
              onPointerDown=${topStart} onPointerMove=${topMove} onTouchMove=${noBrowserGesture}
              onPointerUp=${() => topEnd(false)} onPointerCancel=${() => topEnd(true)}>
              <span class="reading-handle" aria-hidden="true"></span></div>`}
            ${reading && !writeOpen && html`<button type="button" class="reading-pull" data-slot="reading-pull"
              aria-label="Написать сообщение" title="Потяните вверх или нажмите — поле ввода"
              onPointerDown=${dragStart} onPointerMove=${dragMove} onTouchMove=${noBrowserGesture}
              onPointerUp=${() => dragEnd(false)} onPointerCancel=${() => dragEnd(true)}
              onClick=${(e) => { if (e.detail === 0) setWriteOpen(true); /* keyboard: Enter / Space */ }}>
              <span class="reading-handle" aria-hidden="true"></span></button>`}
            ${reading && readingHint && html`<div class="reading-hint" data-slot="reading-hint" role="status">
              <span>Сверху вниз — выйти. Снизу вверх — написать</span>
              <button type="button" onClick=${dismissReadingHint}>Понятно</button>
            </div>`}
            <${Composer} running=${chat.running}
              rows=${settings.chat_density === "roomy" ? 2 : 1}
              disabledHints=${disabledHints} onEnableHint=${enablePluginHint}
              onSend=${(text, images) => {
                setBranchNotice(null);
                if (reading) setWriteOpen(false); // in reading mode the box slides away after sending
                if (isCommand(text) && !images.length) return runCommand(text);
                emit("send", { text });
                // The name the server will give the message (the chat's «me» character, else the setting), so the
                // temporary message is replaced without a visible change.
                const me = members.find((m) => m.is_me);
                return chat.send(text, "assistant", images, (me && me.name) || settings.user_name || "User");
              }}
              onStop=${chat.stop} onError=${onError} />
            </div>`
          : html`<div class="empty" data-slot="empty">
              ${chatId && !chat.failed && html`<${Pending} />`}
              ${chatId && chat.failed && html`<${Pending} error=${chat.failed} onRetry=${() => location.reload()} />`}
              ${!chatId && !loaded && html`<${Pending} />`}
              ${!chatId && loaded && !settings.active_connection && html`<${EmptyNote} icon="settings" title="Подключите модель"
                hint="White House общается через вашу модель. Укажите адрес и ключ доступа в настройках подключений.">
                <div class="empty-actions">
                  <button class="primary empty-btn" onClick=${() => openSettings("connections")}>Добавить подключение</button>
                </div><//>`}
              ${!chatId && loaded && settings.active_connection && chats.length === 0 && characters.length === 0 && html`<${EmptyNote}
                icon="sparkles" title="Добро пожаловать в White House"
                hint="Создайте первого персонажа или загрузите готовую карточку (PNG или JSON), чтобы начать ролевую беседу.">
                <div class="empty-actions">
                  <button class="primary empty-btn" onClick=${() => setEditingCharacter(null)}>Создать персонажа</button>
                  <button class="empty-btn" onClick=${() => {
                    const input = document.createElement("input");
                    input.type = "file";
                    input.accept = ".json,.png,application/json,image/png";
                    input.onchange = (e) => { const f = e.target.files[0]; if (f) importCard(f); };
                    input.click();
                  }}>Импорт карточки</button>
                  <button class="empty-btn" onClick=${() => newChat(null)}>Чат без персонажа</button>
                </div><//>`}
              ${!chatId && loaded && settings.active_connection && chats.length === 0 && characters.length > 0 && html`<${EmptyNote}
                icon="message-square" title="Начните первую беседу"
                hint="Персонажи уже созданы. Начните диалог с любым из них или создайте свободный чат.">
                <div class="empty-actions">
                  <button class="primary empty-btn" onClick=${pickNewChat}>Новый чат</button>
                </div><//>`}
              ${!chatId && loaded && settings.active_connection && chats.length > 0 && html`<${RecentChats}
                chats=${chats} characters=${characters} onOpen=${open} onNew=${pickNewChat} />`}
            </div>`}
        <div class="overlay-layer" data-slot="overlay"></div>
      </main>
      ${shown && html`<${Panels} panels=${pluginUi.panels} />`}
      ${shown && html`<${PluginWindows} windows=${pluginUi.windows} />`}
      ${showSettings && html`<${Settings} settings=${settings} themes=${themes.themes}
        initialTab=${typeof showSettings === "string" ? showSettings : undefined}
        deletedThemes=${themes.deleted} characters=${characters} onClose=${() => { setShowSettings(false); reloadSpending(); loadPlugins(); }}
        onChanged=${refresh} onError=${onError}
        onOpenAssistant=${(id) => { setAssistantConv(id); setShowSettings(false); openAssistant(); }} />`}
      ${showMembers && shown && html`<${Members} chat=${chat.chat} characters=${characters} settings=${settings} generators=${plugins.generators}
        onClose=${() => setShowMembers(false)} onError=${onError}
        onChanged=${() => { refresh(); chat.refreshInfo(); loadMembers(); }}
        onAnswer=${(id) => { setShowMembers(false); chat.continue("assistant", id); }}
        onEditCharacter=${setEditingCharacter} />`}
      ${editingCharacter !== undefined && html`<${CharacterEditor} characterId=${editingCharacter}
        settings=${settings} onClose=${() => setEditingCharacter(undefined)} onError=${onError}
        onSaved=${() => refresh()} />`}
      ${editingLorebook && html`<${LorebookEditor} bookId=${editingLorebook} settings=${settings}
        chatId=${shown ? chatId : null} onClose=${() => setEditingLorebook(null)}
        onChanged=${() => { refresh(); window.dispatchEvent(new Event("tavern:lorebooks")); }} onError=${onError} />`}
      ${chat.pick && shown && html`<${PickVariants} messageId=${chat.pick} onError=${onError} onClose=${chat.closePick}
        onPick=${async (index) => { await chat.swipe(chat.pick, index); chat.closePick(); }} />`}
      ${showNotes && shown && html`<${Notes} chat=${chat.chat} showHidden=${showHidden}
        onShowHidden=${chooseShowHidden} onClearHidden=${clearHidden} onChanged=${loadAttached}
        onEditNumbers=${(numbers) => { setShowNotes(false); setNotesNumbers(numbers); }}
        onClose=${() => setShowNotes(false)} onError=${onError} />`}
      ${notesNumbers && shown && html`<${NotesByNumbers} chatId=${chatId} numbers=${notesNumbers}
        onChanged=${loadAttached} onClose=${() => setNotesNumbers(null)} onError=${onError} />`}
      ${notesFor && shown && html`<${MessageNotes} chatId=${chatId} message=${notesFor.message}
        shown=${notesFor.shown} onChanged=${loadAttached} onClose=${() => setNotesFor(null)} onError=${onError}
        onShown=${(on) => {
          setNotesFor({ ...notesFor, shown: on });
          setNotesOpen((o) => ({ ...o, [notesFor.message.id]: on }));
        }} />`}
      ${promptOf && html`<${PromptView} message=${promptOf} onClose=${() => setPromptOf(null)} onError=${onError} />`}
      ${showSearch && html`<${Search} characters=${characters} chatId=${shown ? chatId : null}
        chatTitle=${shown ? (chat.chat.title || "").trim() : ""}
        initialQuery=${searchSeed?.query || ""} initialPlace=${searchSeed?.place || ""}
        onOpen=${openFound} onError=${onError}
        onClose=${() => { setShowSearch(false); setSearchSeed(null); }} />`}
      ${pickingNewChat && html`<${NewChatPicker} characters=${characters} chats=${chats}
        onPick=${(id) => { setPickingNewChat(false); newChat(id); }}
        onImportFile=${(file) => { setPickingNewChat(false); importChat(file); }}
        onClose=${() => setPickingNewChat(false)} />`}
      ${showCharacterChats && character && html`<${CharacterChats} character=${character} chats=${chats} currentId=${chatId}
        onOpen=${(id) => { setShowCharacterChats(false); open(id); }}
        onNew=${() => { setShowCharacterChats(false); newChat(character.id); }}
        onClose=${() => setShowCharacterChats(false)} />`}
      ${showAssistant && html`<${Assistant} chatId=${shown ? chatId : null} openConv=${assistantConv} openMsg=${assistantMsg}
        startText=${assistantStart} onError=${onError}
        onOpenSkills=${() => setShowSettings("skills")}
        onChanged=${assistantChanged} onClose=${() => { setShowAssistant(false); setAssistantStart(null); }} />`}
      ${asks.length > 0 && html`<${PluginAsks} asks=${asks} onError=${onError} />`}
      <${DialogHost} />
      ${toast && html`<div class=${"toast" + (toastClosing ? " closing" : "")} data-slot="toast" data-kind=${toast.kind}
        role=${toast.kind === "error" ? "alert" : "status"} tabindex="0"
        onKeyDown=${(e) => { if (e.key === "Enter" || e.key === " " || e.key === "Escape") { e.preventDefault(); dismiss(); } }}
        onClick=${(e) => { if (!e.target.closest(".toast-action")) dismiss(); }}>
        ${toast.kind === "ok" && html`<${Icon} name="check" />`}
        ${toast.kind === "error" && html`<${Icon} name="triangle-alert" />`}
        ${toast.kind === "info" && html`<${Icon} name="info" />`}
        <span class="toast-text">${toast.text}</span>
        ${toast.action && html`<button type="button" class="toast-action"
          onClick=${(e) => { e.stopPropagation(); toast.action.onClick(); dismiss(); }}>${toast.action.label}</button>`}
        <button type="button" class="toast-close" aria-label="Закрыть"
          onClick=${(e) => { e.stopPropagation(); dismiss(); }}><${Icon} name="x" size="16" /></button></div>`}
    </div>
  `;
}

applyCachedLook();
render(html`<${App} />`, document.getElementById("root"));
