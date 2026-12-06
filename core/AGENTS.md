# core — AGENTS.md

Модуль `agent-core`: Python 3.11+, ядро персонального ИИ-ассистента без агентских фреймворков.

## Структура модуля
- `core/main.py` — точка входа, чтение env, сборка `Workspace`, `ShellExecutor`, `Gateway`, `Agent`, `Bus`.
- `core/bus.py` — клиент RabbitMQ (`aio-pika`): консьюм `agent.tasks` и `agent.tasks.dlq`, публикация в fanout `replies` (для задач с `source=telegram` перед `answer` публикуется `user_message`), 3 попытки (заголовок `x-attempts`) → DLQ, проброс W3C `traceparent`.
- `core/models.py` — `Task` и `Reply` (`answer`, `user_message`, `error`, `reminder`; строго по `bot/contract/task.schema.json` и `bot/contract/reply.schema.json`, `CONTRACT_VERSION = 1`).
- `core/llm.py` — `Gateway`, `LLMResponse`, `ToolCall`, `Usage`; все вызовы LLM идут только через LiteLLM Proxy (`/chat/completions`).
- `core/agent.py` — самописный цикл нативного tool calling (`max_steps` + финальный проход без тулов при исчерпании лимита).
- `core/tools.py` — `Tool`, `ToolError`, `ToolRegistry` (JSON-схемы, парсинг аргументов, обрезка длинного вывода, возврат ошибок модели строкой).
- `core/fs.py` — `Workspace` (изоляция путей внутри `AGENT_WORKSPACE`, блокировка `..` и симлинков наружу, лимит размера файла `2 MiB` и общая квота каталога `AGENT_MAX_WORKSPACE_BYTES = 256 MiB`) и инструменты `read_file`, `write_file`, `edit_file`, `list_dir`, `read_skill`.
- `core/standards.py` — иерархический поиск `AGENTS.md` (от корня к подпапке) и парсинг `SKILL.md` (YAML frontmatter, поиск в `skills/`, `.agents/skills/`, `AGENT_SKILLS_DIR`).
- `core/sandbox.py` — протокол `ShellExecutor`, HTTP-клиент `SandboxClient` к `sandbox-runner`, кроссплатформенный `LocalShell` (Linux/macOS/PowerShell 7+, гарантированное убийство группы процессов после завершения команды) и инструменты `run_shell`, `system_info`.
- `core/store.py` — ограниченный по размеру in-memory FIFO-дедуп по `task_id` (`DEFAULT_MAX_DONE = 10_000`, в M4 переезжает в Postgres с уникальным ключом `task_id`) и in-memory лок по `user_id` (согласно корневому `AGENT.md`).
- `core/trace.py` — генерация дочернего W3C `traceparent` с сохранением `trace_id`.

## Инварианты и контракты
- **Шина RabbitMQ**: источник истины — `bot/contract/CONTRACT.md`. Аргументы очередей (`agent.tasks` с DLX `""` → `agent.tasks.dlq`, fanout `replies`, `replies.telegram`, `replies.web`) должны совпадать во всех сервисах. Если `replies.web` получит TTL со стороны веб-бэкенда, обновить `REPLIES_QUEUES` в `core/bus.py` синхронно.
- **LLM-шлюз**: прямые вызовы провайдеров запрещены. Все модели настраиваются в `core/litellm.config.yaml`, код общается только с `LLM_BASE_URL`.
- **Без агентских библиотек**: зависимости в `core/pyproject.toml` ограничены транспортом (`aio-pika`, `httpx`, позже клиенты БД/Redis/OTel).
- **Безопасность**: не логировать текст пользовательских сообщений и секреты; контейнер `agent-core` запускается с `init: true`, `user: "1000:1000"`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, cgroups-лимитами и `ulimits`; файловые операции не выходят за `AGENT_WORKSPACE` и ограничены по размеру файла и общей квоте workspace; shell по умолчанию выключен без `SANDBOX_URL` или явного `SANDBOX_MODE=local`.

## Переменные окружения
- `RABBITMQ_URL`, `LLM_BASE_URL`, `LLM_API_KEY`, `CHAT_MODEL` (обязательна)
- `EMBEDDING_MODEL` передаётся через Compose для подключения долговременной памяти. Compose требует `CORE_CHAT_MODEL` и `CORE_EMBEDDING_MODEL`.
- `AGENT_WORKSPACE` (в Docker `/workspace`), `AGENT_MAX_WORKSPACE_BYTES` (`268435456`), `AGENT_SKILLS_DIR`, `AGENT_MAX_STEPS` (`12`), `AGENT_SYSTEM_PROMPT`, `LOG_LEVEL`
- `SANDBOX_URL` (в Docker `http://sandbox-runner:8090`), `SANDBOX_TOKEN`, `SANDBOX_MODE` (`local` только для dev)

## Точки расширения (M4–M5)
- **M4 (память и compaction)**: дедуп `task_id` переезжает в Postgres (таблица обработанных задач с уникальным ключом `task_id`), история и долгая память с `pgvector` — в Postgres, Redis используется **только** для кэша краткосрочного контекста (`ctx:user:{id}`), блокировка по `user_id` остаётся в памяти ядра (при масштабировании — `pg_advisory_lock`); добавить compaction в `agent.py`.
- **M5 (MCP, скиллы, наблюдаемость)**: регистрировать новые тулы через `ToolRegistry` в `agent.py`/`main.py`; подключить OTel SDK поверх `traceparent`.

## Проверка
```bash
cd core
.venv/bin/python -m pytest -v
.venv/bin/python -m ruff check . ../sandbox
```
