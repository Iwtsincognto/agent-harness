# mcp-server — AGENTS.md

Python-сервис с инструментами интеграций для `agent-core`. У сервиса собственные
`pyproject.toml` и `uv.lock`. Проект поддерживает Python 3.11+, контейнер использует Python 3.12.

## Структура

- `mcp_server.py` собирает FastMCP, создаёт общий `httpx.AsyncClient`, пул PostgreSQL, публикатор RabbitMQ, фоновый `SchedulerWorker` и регистрирует провайдеры.
- `providers/__init__.py` задаёт протокол `ToolProvider` с методом `register_tools(server)`.
- `providers/ical.py` реализует `ICalProvider`. Новый провайдер добавляется отдельным модулем и подключается в `run()`.
- `providers/scheduler/` реализует планировщик напоминаний (`SchedulerProvider`, `PostgresReminderStore`, `RabbitReminderPublisher`, `SchedulerWorker`).
- `migrations/` содержит SQL-миграции golang-migrate для базы `mcp_server` (таблица `reminders`). Сервис `mcp-migrate` применяет их до старта `mcp-server`.
- `tests/test_ical.py` и `tests/test_scheduler.py` проверяют инструменты календаря и планировщика без Docker и сети.

## Транспорт и настройки

- Сервис слушает `0.0.0.0:8080` и принимает MCP по Streamable HTTP на `/mcp` в режиме `stateless_http=True` с JSON-ответами. FastMCP обрабатывает `tools/list` и `tools/call`.
- Compose подключает контейнер к сети `backend`. Адрес для ядра — `http://mcp-server:8080/mcp`. При смене адреса учитывайте `allowed_hosts` в `TransportSecuritySettings`.
- Compose передаёт `MCP_ICS_URL` как `ICS_URL`, `MCP_ICS_TIMEZONE` как `ICS_TIMEZONE`, `MCP_DATABASE_URL`, `RABBITMQ_URL`, `SCHEDULER_TIMEZONE` и `SCHEDULER_POLL_INTERVAL`. При пустом `ICS_URL` инструмент календаря пропускается; при пустых `MCP_DATABASE_URL` или `RABBITMQ_URL` инструменты планировщика и фоновый воркер отключаются.
- Ядро обнаруживает инструменты при старте. После изменения состава инструментов перезапустите ядро. К облачному MCP Tavily ядро подключается напрямую по собственным настройкам.

## Контракт планировщика

- MCP-инструменты: `get_current_time`, `create_reminder`, `list_reminders`, `cancel_reminder` (в ядре получают префикс `mcp_`).
- `user_id` не входит в JSON-схему инструментов: ядро подставляет его через MCP `_meta.user_id` только для локального `mcp-server`, а провайдер извлекает его из `Context.request_context.meta`.
- `create_reminder` принимает ровно один режим расписания: `delay_seconds` (1 с .. 1 год), `fire_at` (ISO UTC с суффиксом `Z` в будущем) или 5-польный `cron` (шаг не чаще минуты, вычисляется в IANA `timezone`). На пользователя действует лимит в 100 активных напоминаний.
- Фоновый `SchedulerWorker` выбирает просроченные напоминания через `SELECT ... FOR UPDATE SKIP LOCKED`, публикует в fanout exchange `replies` JSON по `bot/contract/reply.schema.json` (`origin="scheduler"`, `type="reminder"`, `task_id=null`, заголовок `traceparent`) и затем помечает разовое напоминание как `sent` или пересчитывает `next_fire_at` для `cron`. Текст напоминаний в логи не пишется.

## Контракт календаря

- MCP-инструмент называется `list_external_events`. В запросах к модели ядро даёт ему псевдоним `mcp_list_external_events`.
- `start` и `end` принимают ISO-время в UTC с суффиксом `Z`. Начало диапазона включено, конец исключён. Допустим положительный диапазон до 90 дней.
- Ответ содержит `timezone`, до 50 событий в `events` и признак `truncated`. События со временем возвращаются в UTC, а события на весь день сохраняют календарные даты с исключительной датой окончания.
- URL ленты берётся из конфигурации сервиса. В логах загрузки ленты оставляйте HTTP-метод, хост, статус и время ответа. Путь, параметры URL и данные событий могут содержать приватную информацию.

## Проверка

Тесты работают без Docker и доступа к календарю. Из корня репозитория:

```bash
cd mcp_server
uv sync --locked --extra dev
uv run --locked --extra dev pytest
uv run --locked --extra dev ruff check .
```
