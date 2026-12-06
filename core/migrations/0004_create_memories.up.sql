BEGIN;

CREATE TABLE memories (
    memory_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (user_id),
    text text NOT NULL CHECK (text ~ '[^[:space:]]'),
    embedding vector(1024) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX memories_user_id_idx ON memories (user_id);

COMMIT;
