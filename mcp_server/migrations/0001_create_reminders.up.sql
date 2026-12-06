BEGIN;

CREATE TABLE reminders (
    reminder_id uuid PRIMARY KEY,
    user_id bigint NOT NULL,
    text text NOT NULL CHECK (char_length(text) > 0 AND char_length(text) <= 1000),
    cron_expr text,
    timezone text NOT NULL DEFAULT 'UTC',
    next_fire_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'cancelled')),
    fire_count integer NOT NULL DEFAULT 0 CHECK (fire_count >= 0),
    last_fired_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX reminders_due_idx
    ON reminders (next_fire_at)
    WHERE status = 'pending';

CREATE INDEX reminders_user_status_idx
    ON reminders (user_id, status, next_fire_at);

COMMIT;
