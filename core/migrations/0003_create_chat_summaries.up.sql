BEGIN;

CREATE TABLE chat_summaries (
    user_id bigint PRIMARY KEY REFERENCES users (user_id),
    summary text NOT NULL,
    through_message_no bigint NOT NULL CHECK (through_message_no > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

COMMIT;
