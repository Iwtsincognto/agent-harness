# sandbox — AGENTS.md

Модуль `sandbox-runner`: изолированный Docker-контейнер для выполнения shell-команд и кода по запросу `agent-core`. Без сторонних зависимостей (чистый Python stdlib).

## Файлы
- `sandbox/runner.py` — многопоточный HTTP-сервер (`GET /health`, `GET /info`, `POST /exec`) и `execute_command()`.
- `sandbox/seccomp.json` — явный allowlist-профиль seccomp (x86_64 и aarch64): запрещает `ptrace`, `mount`, `bpf`, `io_uring_*`, `userfaultfd`, `unshare`, `setns`, `clone` с namespace-флагами, `clone3` (`ENOSYS`), `setuid`/`setgid`, `mknod`, `kexec_load`, `reboot`, `init_module`, `keyctl` и сырые сокеты (разрешены только `AF_UNIX`, `AF_INET`, `AF_INET6`).
- `sandbox/Dockerfile` — `python:3.12-slim`, `bash`, `git`, непривилегированный пользователь `sandbox` (UID 1000), `/workspace` с владельцем `1000:1000`.

## HTTP-контракт
- Авторизация (fail-closed): `SANDBOX_TOKEN` обязателен при старте (кроме явного dev-флага `SANDBOX_ALLOW_UNAUTHENTICATED=1`). Для `/exec` и `/info` обязателен заголовок `X-Sandbox-Token` (`hmac.compare_digest`). `/health` открыт для Docker healthcheck.
- `POST /exec`:
  - запрос: `{"command": "<str>", "cwd": ".", "timeout": 15}` (тело ≤ 64 КБ, `timeout` зажимается в `[0.5, 60.0]`);
  - ограничение параллельности: семафор `SANDBOX_MAX_CONCURRENT` (по умолчанию `4`), при переполнении отвечает `429 Too Many Requests`;
  - ответ `200`: `{"exit_code": int, "stdout": str, "stderr": str, "timed_out": bool}` (stdout и stderr ограничены 64 КБ каждый при потоковом чтении).
- `GET /info`: `{"os", "release", "arch", "shell", "mode": "sandbox", "workspace"}`.

## Инварианты безопасности (не нарушать)
- **Сеть**: не подключать `sandbox-runner` к сети `backend` и не публиковать его порты наружу. Он живёт только в сети `sandbox` с `internal: true` (нет доступа к RabbitMQ, LiteLLM, БД и интернету).
- **Capabilities и Seccomp**: в `docker-compose.yaml` сохранять `init: true` (tini PID 1 подбирает зомби-процессы), `user: "1000:1000"`, `read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true, seccomp=./sandbox/seccomp.json]`, `tmpfs` с `noexec,nosuid,nodev`. AppArmor/SELinux применяются автоматически дефолтным профилем Docker-демона на Linux-хосте (не хардкодить в общем compose, чтобы не ломать macOS/WSL2).
- **cgroups, ulimits и диск**: сохранять `pids_limit: 64`, `mem_limit: 512m`, `memswap_limit: 512m`, `cpus: 1.0`, `ulimits` (`nofile: 256`, `fsize: 50 MiB`, `core: 0`). Контроль суммарного объёма `/workspace` обеспечивается квотой `SANDBOX_MAX_WORKSPACE_BYTES` (по умолчанию `256 MiB`) во время выполнения команды (при превышении группа процессов убивается через `SIGKILL`, удаление файлов остаётся доступным); на проде хост-том дополнительно можно ограничить через XFS `pquota` или loopback-образ. Лимиты `BlkIO` (`device_write_bps`) не хардкодятся в общем compose из-за привязки к имени блочного устройства хоста.
- **Защита секретов процесса**: на старте `runner.py` вызывает `prctl(PR_SET_DUMPABLE, 0)` (блокирует чтение `/proc/<pid>/environ` и `ptrace` из дочернего shell под тем же UID 1000) и выставляет `RLIMIT_CORE=0`, `RLIMIT_FSIZE`; дочернему процессу передаётся очищенный `_clean_env()`.
- **Файлы и процессы**: не снимать проверку `cwd` через `is_relative_to(WORKSPACE_DIR)`. После завершения любой команды (не только по таймауту, но и при нормальном выходе — например `sleep 30 & echo done`) группа процессов всегда принудительно завершается (`start_new_session=True` + `os.killpg(..., SIGKILL)`), чтобы фоновые процессы не оставались висеть и не блокировали закрытие stdout/stderr.
- Совместный том `agent_workspace:/workspace` монтируется и в `agent-core`, и в `sandbox-runner` под UID `1000:1000`.

## Проверка
Тесты раннера и клиента лежат в `core/tests/test_sandbox.py`:
```bash
cd core
.venv/bin/python -m pytest tests/test_sandbox.py -v
.venv/bin/python -m ruff check ../sandbox
```
