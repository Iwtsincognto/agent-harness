# sandbox-runner

Изолированный контейнер для выполнения shell-команд и кода из `agent-core`.

## Изоляция

- Подключён только к внутренней Docker-сети `sandbox` (`internal: true`): нет
  доступа ни в интернет, ни в сеть `backend` (RabbitMQ, LiteLLM, БД, ключи).
- Работает от непривилегированного пользователя `sandbox` (UID 1000).
- `init: true` (tini подбирает осиротевшие/зомби-процессы), `cap_drop: [ALL]`,
  `security_opt: [no-new-privileges:true, seccomp=./sandbox/seccomp.json]`,
  `read_only: true`, `tmpfs` на `/tmp` (`noexec,nosuid,nodev`), cgroups-лимиты
  (`pids_limit`, `mem_limit`, `memswap_limit`, `cpus`), `ulimits` (`nofile`, `fsize`, `core=0`)
  и контроль дисковой квоты `/workspace` (`SANDBOX_MAX_WORKSPACE_BYTES`, по умолчанию 256 МБ).
- Fail-closed авторизация по `X-Sandbox-Token` (`SANDBOX_TOKEN` обязателен),
  семафор на параллельные `/exec` (`429` при перегрузке).
- `prctl(PR_SET_DUMPABLE, 0)` закрывает чтение `/proc/<pid>/environ` и `ptrace` из
  дочернего shell; в подпроцесс передаётся очищенное окружение (`PATH`, `HOME`,
  `LANG`, `TERM`) без `SANDBOX_TOKEN` и системных секретов.
- Каждая команда запускается в отдельной группе процессов (`start_new_session`),
  а после её завершения (как нормального, так и по таймауту) вся группа
  принудительно убивается (`SIGKILL`), чтобы фоновые процессы не оставались жить
  и не задерживали вывод.
- Рабочий каталог ограничен `/workspace`, размер stdout/stderr ограничен 64 КБ.

## API

- `GET /health` — проверка готовности (`{"status": "ok"}`).
- `GET /info` — информация об ОС и оболочке контейнера.
- `POST /exec` — выполнить команду:
  `{"command": "ls -la", "cwd": ".", "timeout": 15}`
  → `{"exit_code": 0, "stdout": "...", "stderr": "...", "timed_out": false}`.
