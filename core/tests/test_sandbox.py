import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from core.agent import Agent
from core.fs import Workspace
from core.llm import LLMResponse, ToolCall
from core.models import Task
from core.sandbox import ExecResult, LocalShell, SandboxClient, detect_shell
from core.store import Store
from core.tools import ToolError

RUNNER_PATH = Path(__file__).resolve().parents[2] / "sandbox" / "runner.py"


def _load_runner_module():
    spec = importlib.util.spec_from_file_location("sandbox_runner", RUNNER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_detect_shell_cross_platform():
    name, argv = detect_shell(
        system="Windows",
        which=lambda cmd: "/usr/bin/pwsh" if cmd == "pwsh" else None,
    )
    assert name == "pwsh"
    assert argv[:3] == ["/usr/bin/pwsh", "-NoProfile", "-NonInteractive"]

    name, argv = detect_shell(
        system="Windows",
        which=lambda cmd: "C:/powershell.exe" if cmd == "powershell" else None,
    )
    assert name == "powershell"

    name, argv = detect_shell(
        system="Darwin",
        which=lambda cmd: "/bin/zsh" if cmd == "zsh" else None,
    )
    assert name == "zsh"
    assert argv == ["/bin/zsh", "-lc"]

    name, argv = detect_shell(
        system="Linux",
        which=lambda cmd: "/bin/bash" if cmd == "bash" else None,
    )
    assert name == "bash"
    assert argv == ["/bin/bash", "-lc"]


def test_local_shell_runs_commands_and_scrubs_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_SECRET_KEY", "should-not-leak")
    sub = tmp_path / "sub"
    sub.mkdir()
    shell = LocalShell(tmp_path)

    res = asyncio.run(shell.run("pwd && printf '%s' \"$SUPER_SECRET_KEY\"", cwd="sub"))
    assert res.exit_code == 0
    assert res.timed_out is False
    assert str(sub) in res.stdout
    assert "should-not-leak" not in res.stdout


def test_local_shell_blocks_cwd_escape(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    shell = LocalShell(ws)

    with pytest.raises(ToolError, match="escapes workspace"):
        asyncio.run(shell.run("pwd", cwd=".."))
    with pytest.raises(ToolError, match="finite"):
        asyncio.run(shell.run("pwd", timeout=float("nan")))


def test_local_shell_timeout_and_truncation(tmp_path):
    shell = LocalShell(tmp_path, max_output_bytes=32)

    res = asyncio.run(shell.run("sleep 5", timeout=0.5))
    assert res.timed_out is True
    assert res.exit_code == -1

    big = asyncio.run(shell.run("python3 -c \"print('A' * 200)\""))
    assert big.exit_code == 0
    assert "truncated" in big.stdout


def test_sandbox_client_exec_info_and_errors():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["token"] = request.headers.get("X-Sandbox-Token")
        if request.url.path == "/exec":
            body = json.loads(request.content)
            seen["body"] = body
            if body["command"] == "fail":
                return httpx.Response(400, json={"error": "bad command"})
            return httpx.Response(
                200,
                json={"exit_code": 0, "stdout": "ok\n", "stderr": "", "timed_out": False},
            )
        if request.url.path == "/info":
            return httpx.Response(200, json={"os": "linux", "shell": "bash", "mode": "sandbox"})
        return httpx.Response(404)

    async def scenario():
        client = SandboxClient(
            "http://sandbox-runner:8090",
            token="secret-tok",
            transport=httpx.MockTransport(handler),
        )
        try:
            res = await client.run("echo ok", cwd=".", timeout=10)
            assert res == ExecResult(exit_code=0, stdout="ok\n", stderr="", timed_out=False)
            assert seen["token"] == "secret-tok"
            assert seen["body"]["command"] == "echo ok"

            info = await client.info()
            assert info["mode"] == "sandbox"

            with pytest.raises(ToolError, match="bad command"):
                await client.run("fail")
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_sandbox_runner_execute_command(tmp_path, monkeypatch):
    runner = _load_runner_module()
    monkeypatch.setenv("SANDBOX_TOKEN", "top-secret-token")

    res = runner.execute_command(
        "echo hello && printf '%s' \"$SANDBOX_TOKEN\"",
        workspace=tmp_path,
    )
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert "hello" in res["stdout"]
    assert "top-secret-token" not in res["stdout"]

    with pytest.raises(ValueError, match="escapes workspace"):
        runner.execute_command("pwd", cwd="..", workspace=tmp_path)

    timed = runner.execute_command("sleep 5", timeout=0.5, workspace=tmp_path)
    assert timed["timed_out"] is True
    assert timed["exit_code"] == -1

    capped = runner.execute_command(
        "python3 -c \"print('x' * 500)\"", workspace=tmp_path, max_output_bytes=64
    )
    assert "truncated" in capped["stdout"]


def test_agent_executes_shell_and_system_info(tmp_path, history):
    class SequenceGateway:
        def __init__(self, responses):
            self._responses = list(responses)
            self.calls = []

        async def count_input_tokens(self, messages, tools=None):
            return 1

        async def chat(self, messages, tools=None):
            self.calls.append({"messages": list(messages), "tools": tools})
            return self._responses.pop(0)

    from datetime import UTC, datetime

    gateway = SequenceGateway(
        [
            LLMResponse(
                tool_calls=(
                    ToolCall(id="c1", name="system_info", arguments="{}"),
                    ToolCall(
                        id="c2",
                        name="run_shell",
                        arguments=json.dumps({"command": "echo hi > out.txt && cat out.txt"}),
                    ),
                )
            ),
            LLMResponse(content="выполнил команду"),
        ]
    )
    agent = Agent(
        gateway,
        Store(),
        history,
        workspace=Workspace(tmp_path),
        shell=LocalShell(tmp_path),
    )
    task = Task(
        task_id="11111111-1111-1111-1111-111111111111",
        user_id=7,
        source="telegram",
        text="запусти команду",
        created_at=datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC),
    )

    reply = asyncio.run(agent.handle(task))
    assert reply.text == "выполнил команду"
    assert (tmp_path / "out.txt").read_text(encoding="utf-8").strip() == "hi"

    tool_names = {s["function"]["name"] for s in gateway.calls[0]["tools"]}
    assert {"run_shell", "system_info"}.issubset(tool_names)

    tool_outputs = [m["content"] for m in gateway.calls[1]["messages"] if m["role"] == "tool"]
    assert '"mode": "local"' in tool_outputs[0]
    assert "exit_code: 0" in tool_outputs[1]
    assert "hi" in tool_outputs[1]


def test_exec_result_format_variants():
    assert "no output" in ExecResult(0, "", "").format()
    timed = ExecResult(-1, "out", "err", timed_out=True).format()
    assert "(timed out)" in timed
    assert "stdout:\nout" in timed
    assert "stderr:\nerr" in timed


def test_sandbox_client_network_and_plain_error():
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    def plain_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="internal failure")

    async def scenario():
        c1 = SandboxClient("http://sandbox:8090", transport=httpx.MockTransport(broken))
        try:
            with pytest.raises(ToolError, match="unreachable"):
                await c1.run("echo 1")
            with pytest.raises(ToolError, match="unreachable"):
                await c1.info()
        finally:
            await c1.aclose()

        c2 = SandboxClient("http://sandbox:8090", transport=httpx.MockTransport(plain_500))
        try:
            with pytest.raises(ToolError, match="internal failure"):
                await c2.run("echo 1")
            with pytest.raises(ToolError, match="internal failure"):
                await c2.info()
        finally:
            await c2.aclose()

    asyncio.run(scenario())


def test_sandbox_http_server_end_to_end(tmp_path, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer

    runner = _load_runner_module()
    monkeypatch.setattr(runner, "WORKSPACE_DIR", tmp_path.resolve())
    monkeypatch.setattr(runner, "AUTH_TOKEN", "s3cr3t")

    server = ThreadingHTTPServer(("127.0.0.1", 0), runner.SandboxHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    try:
        with httpx.Client(base_url=base) as client:
            health = client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            assert client.get("/info").status_code == 401
            info = client.get("/info", headers={"X-Sandbox-Token": "s3cr3t"})
            assert info.status_code == 200
            assert info.json()["mode"] == "sandbox"

            assert client.get("/unknown").status_code == 404
            assert client.post("/unknown").status_code == 404

            assert client.post("/exec", json={"command": "echo 1"}).status_code == 401

            bad_json = client.post(
                "/exec",
                content=b"{not-json",
                headers={"X-Sandbox-Token": "s3cr3t"},
            )
            assert bad_json.status_code == 400

            non_obj = client.post(
                "/exec",
                content=b"[]",
                headers={"X-Sandbox-Token": "s3cr3t"},
            )
            assert non_obj.status_code == 400

            escape = client.post(
                "/exec",
                json={"command": "pwd", "cwd": ".."},
                headers={"X-Sandbox-Token": "s3cr3t"},
            )
            assert escape.status_code == 400

            nan_timeout = client.post(
                "/exec",
                json={"command": "echo 1", "timeout": "nan"},
                headers={"X-Sandbox-Token": "s3cr3t"},
            )
            assert nan_timeout.status_code == 400

            ok = client.post(
                "/exec",
                json={"command": "echo sandbox_ok"},
                headers={"X-Sandbox-Token": "s3cr3t"},
            )
            assert ok.status_code == 200
            assert ok.json()["exit_code"] == 0
            assert "sandbox_ok" in ok.json()["stdout"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_sandbox_fail_closed_and_concurrency_limit(tmp_path, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer

    runner = _load_runner_module()
    monkeypatch.setattr(runner, "WORKSPACE_DIR", tmp_path.resolve())
    monkeypatch.setattr(runner, "AUTH_TOKEN", "")
    monkeypatch.setattr(runner, "ALLOW_UNAUTHENTICATED", False)

    with pytest.raises(RuntimeError, match="SANDBOX_TOKEN"):
        runner.main()

    server = ThreadingHTTPServer(("127.0.0.1", 0), runner.SandboxHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    try:
        with httpx.Client(base_url=base) as client:
            assert client.get("/info").status_code == 401
            assert client.post("/exec", json={"command": "echo 1"}).status_code == 401

        monkeypatch.setattr(runner, "AUTH_TOKEN", "tok")
        monkeypatch.setattr(runner, "_EXEC_SEMAPHORE", threading.BoundedSemaphore(1))

        started_event = threading.Event()
        release_event = threading.Event()
        orig_execute = runner.execute_command

        def blocking_execute(*args, **kwargs):
            if args and "slow" in args[0] or "slow" in str(kwargs.get("command", "")):
                started_event.set()
                release_event.wait(timeout=3.0)
                return {"exit_code": 0, "stdout": "done\n", "stderr": "", "timed_out": False}
            return orig_execute(*args, **kwargs)

        monkeypatch.setattr(runner, "execute_command", blocking_execute)

        first_result = {}

        def run_slow():
            with httpx.Client(base_url=base, timeout=5.0) as slow_client:
                resp = slow_client.post(
                    "/exec",
                    json={"command": "echo slow", "timeout": 3.0},
                    headers={"X-Sandbox-Token": "tok"},
                )
                first_result["status"] = resp.status_code

        bg = threading.Thread(target=run_slow)
        bg.start()
        assert started_event.wait(timeout=3.0)

        with httpx.Client(base_url=base, timeout=5.0) as client:
            busy = client.post(
                "/exec",
                json={"command": "echo fast"},
                headers={"X-Sandbox-Token": "tok"},
            )
            assert busy.status_code == 429

        release_event.set()
        bg.join(timeout=5.0)
        assert first_result.get("status") == 200

        with httpx.Client(base_url=base, timeout=5.0) as client:
            after = client.post(
                "/exec",
                json={"command": "echo recovered"},
                headers={"X-Sandbox-Token": "tok"},
            )
            assert after.status_code == 200
            assert "recovered" in after.json()["stdout"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_sandbox_harden_process_blocks_proc_environ_leak(tmp_path):
    import os
    import platform
    import subprocess
    import sys

    if platform.system() != "Linux":
        pytest.skip("Linux prctl/procfs check")

    script = (
        "import importlib.util, json, os, resource\n"
        "from pathlib import Path\n"
        f"spec = importlib.util.spec_from_file_location('r', {str(RUNNER_PATH)!r})\n"
        "r = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(r)\n"
        "r._harden_process()\n"
        "pid = os.getpid()\n"
        f"res = r.execute_command(f'cat /proc/{{pid}}/environ 2>&1 || true', workspace=Path({str(tmp_path)!r}))\n"
        "core = resource.getrlimit(resource.RLIMIT_CORE)\n"
        "print(json.dumps({'stdout': res['stdout'], 'core': list(core)}))\n"
    )
    env = dict(os.environ)
    env["SANDBOX_TOKEN"] = "ultra-secret-proc-token"
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout)
    assert "ultra-secret-proc-token" not in data["stdout"]
    assert data["core"] == [0, 0]


def test_seccomp_profile_is_valid_allowlist():
    seccomp_path = RUNNER_PATH.parent / "seccomp.json"
    profile = json.loads(seccomp_path.read_text(encoding="utf-8"))

    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    archs = {entry["architecture"] for entry in profile["archMap"]}
    assert {"SCMP_ARCH_X86_64", "SCMP_ARCH_AARCH64"}.issubset(archs)

    allowed = {
        name
        for rule in profile["syscalls"]
        if rule["action"] == "SCMP_ACT_ALLOW"
        for name in rule["names"]
    }
    forbidden = {
        "ptrace",
        "mount",
        "umount2",
        "bpf",
        "io_uring_setup",
        "io_uring_enter",
        "unshare",
        "setns",
        "kexec_load",
        "reboot",
        "init_module",
        "userfaultfd",
        "keyctl",
        "setuid",
        "setgid",
        "mknod",
    }
    assert allowed.isdisjoint(forbidden)

    clone3_rules = [r for r in profile["syscalls"] if "clone3" in r["names"]]
    assert len(clone3_rules) == 1
    assert clone3_rules[0]["action"] == "SCMP_ACT_ERRNO"
    assert clone3_rules[0]["errnoRet"] == 38

    socket_rules = [r for r in profile["syscalls"] if "socket" in r["names"]]
    assert {r["args"][0]["value"] for r in socket_rules} == {1, 2, 10}


def _pid_is_dead(pid: int) -> bool:
    import os

    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            text = stat_path.read_text(encoding="utf-8")
            state = text[text.rfind(")") + 2]
            return state == "Z"
        except (OSError, IndexError):
            return True
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


def test_sandbox_runner_kills_background_processes_and_keeps_stdout(tmp_path):
    import time

    runner = _load_runner_module()
    started = time.monotonic()
    res = runner.execute_command(
        "sleep 30 & echo $! > bg.pid; echo done",
        timeout=5.0,
        workspace=tmp_path,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 2.0
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert "done" in res["stdout"]

    bg_pid = int((tmp_path / "bg.pid").read_text(encoding="utf-8").strip())
    dead = False
    for _ in range(20):
        if _pid_is_dead(bg_pid):
            dead = True
            break
        time.sleep(0.05)
    assert dead is True


def test_local_shell_kills_background_processes_and_keeps_stdout(tmp_path):
    import time

    shell = LocalShell(tmp_path)
    started = time.monotonic()
    res = asyncio.run(shell.run("sleep 30 & echo $! > bg.pid; echo done", timeout=5.0))
    elapsed = time.monotonic() - started

    assert elapsed < 2.0
    assert res.exit_code == 0
    assert res.timed_out is False
    assert "done" in res.stdout

    bg_pid = int((tmp_path / "bg.pid").read_text(encoding="utf-8").strip())
    dead = False
    for _ in range(20):
        if _pid_is_dead(bg_pid):
            dead = True
            break
        time.sleep(0.05)
    assert dead is True


def test_sandbox_runner_enforces_workspace_quota(tmp_path):
    runner = _load_runner_module()
    res = runner.execute_command(
        "python3 -c \"open('big.bin', 'wb').write(b'0' * 32768)\"",
        workspace=tmp_path,
        max_workspace_bytes=16_384,
    )
    assert res["exit_code"] == -1
    assert "workspace quota exceeded" in res["stderr"]

    cleanup = runner.execute_command(
        "rm -f big.bin",
        workspace=tmp_path,
        max_workspace_bytes=16_384,
    )
    assert cleanup["exit_code"] == 0
    assert not (tmp_path / "big.bin").exists()
