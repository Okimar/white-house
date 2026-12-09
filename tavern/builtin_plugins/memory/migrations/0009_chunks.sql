-- Saved per-chapter summary chunks with exact message-range links (Глава -> Чанки -> Сообщения).
CREATE TABLE IF NOT EXISTS p_memory_chunks (
    id         TEXT PRIMARY KEY,
    chat_id    TEXT NOT NULL,
    chapter_id TEXT NOT NULL,
    idx        INTEGER NOT NULL,
    first_id   TEXT NOT NULL,
    last_id    TEXT NOT NULL,
    first_no   INTEGER NOT NULL,
    last_no    INTEGER NOT NULL,
    msg_count  INTEGER NOT NULL DEFAULT 0,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS p_memory_chunks_chap_idx ON p_memory_chunks(chat_id, chapter_id, idx);
