-- Memory++ v2: chapter gist (compact index), free-form thread pinning and separate status lock.
ALTER TABLE p_memory_chapters ADD COLUMN gist TEXT NOT NULL DEFAULT '';
ALTER TABLE p_memory_threads ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0;
ALTER TABLE p_memory_threads ADD COLUMN lock_status INTEGER NOT NULL DEFAULT 0;
UPDATE p_memory_threads SET pinned = 1 WHERE kind = 'vow';
