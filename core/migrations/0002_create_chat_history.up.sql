BEGIN;

CREATE TABLE users (
    user_id bigint PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
    message_no bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (user_id),
    task_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    text text NOT NULL,
    source text NOT NULL CHECK (source IN ('telegram', 'web')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (task_id, role)
);

CREATE INDEX messages_user_id_message_no_idx ON messages (user_id, message_no);

COMMIT;
