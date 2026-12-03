# Контракт бот ↔ ядро

Транспорт: RabbitMQ. Формат тел сообщений описан в `task.schema.json` и `reply.schema.json`.

## Топология
| Что | Тип | Кто публикует | Кто читает |
|---|---|---|---|
| `agent.tasks` | очередь (durable, DLX → `agent.tasks.dlq`) | бот, веб | ядро |
| `replies` | fanout exchange | ядро, планировщик | — |
| `replies.telegram` | очередь, привязана к `replies` | RabbitMQ | бот |
| `replies.web` | очередь, привязана к `replies` | RabbitMQ | веб-бэкенд |
| `agent.tasks.dlq` | очередь | RabbitMQ | ядро |

Аргументы объявления очередей и exchange должны совпадать во всех сервисах.

## Свойства и заголовки AMQP (не входят в тело)
- `message_id` = `task_id` (для задач), `delivery_mode` = persistent, `content_type` = `application/json`.
- `traceparent` (W3C Trace Context) — обязателен, сквозная трассировка OpenTelemetry.

## Правила получателей
- Бот: `answer`/`error` только при `origin=telegram`; `reminder` всегда; `user_message` игнорирует. Подтверждает сообщение в любом случае.
- Веб: показывает всё.
- Ядро: `user_message` публикует только для задач с `source=telegram`.
- Текст длиннее 4096 символов делит бот.

## Надёжность
- Публикация с publisher confirms, `ack` только после обработки.
- 3 неудачные попытки → `agent.tasks.dlq`, ядро публикует `type=error`.
- `replies.web` желательно ограничить по TTL.
