"""Desktop launcher: plan, health wait, lifecycle, ready file, stop fallback.

All subprocess/HTTP interactions are mocked (no real server/executor starts in
this suite); the real-core smoke is recorded separately in the evidence dir.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += float(seconds)


class FakeHandle:
    def __init__(self, pid: int, exit_code=None):
        self.pid = int(pid)
        self.exit_code = exit_code
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True
        if self.exit_code is None:
            self.exit_code = 0

    def kill(self):
        self.killed = True
        self.exit_code = -9

    def wait(self, timeout=None):
        return self.exit_code

    def close(self):
        pass


class Spawner:
    def __init__(self, on_spawn=None):
        self.calls: list[dict] = []
        self._pid = 1000
        self.on_spawn = on_spawn

    def __call__(self, spec, env, log_file):
        self._pid += 1
        entry = {"spec": spec, "env": dict(env), "log_file": log_file,
                 "handle": FakeHandle(self._pid)}
        self.calls.append(entry)
        if self.on_spawn is not None:
            self.on_spawn(spec, env, log_file, entry["handle"])
        return entry["handle"]

    def by_name(self, name):
        return [call for call in self.calls if call["spec"].name == name]


class Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls: list[str] = []
        self.calls = 0

    def __call__(self, url):
        self.urls.append(url)
        self.calls += 1
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


def _workspace(home: Path) -> Path:
    return home / "workspace"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "desktop-home"
    monkeypatch.setenv("PARTNER_DESKTOP_HOME", str(h))
    monkeypatch.setenv("PARTNER_WORKSPACE", str(_workspace(h)))
    return h


def _write_api_config(workspace: Path, key: str = "real-secret-key") -> None:
    config_dir = workspace / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "api.json").write_text(json.dumps({
        "default_provider": "p",
        "apis": {"p": {"model": "m", "base_url": "https://x/v1", "api_key": key}},
    }), encoding="utf-8")


def _make_app(tmp_path: Path) -> Path:
    app = tmp_path / "PartnerApp.exe"
    app.write_bytes(b"MZ fake")
    return app


# ---------------------------------------------------------------------------
# launch plan (side-effect free)
# ---------------------------------------------------------------------------


def test_plan_local_direct_reuses_existing_entrypoints(home, tmp_path):
    from partner.desktop.launcher import plan_launch

    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home),
                       port=18765, environ={})
    assert plan.mode == "local"
    assert plan.engine == "direct"
    assert plan.url == "http://127.0.0.1:18765/"
    assert plan.health_url == "http://127.0.0.1:18765/healthz"
    assert plan.equivalent_start_script == str(ROOT / "scripts/runtime/partner_start.sh")
    assert [spec.name for spec in plan.commands] == ["web", "executor"]
    web, executor = plan.commands
    assert "scripts/runtime/run_partner_web.py" in " ".join(web.argv)
    assert "scripts/runtime/run_executor.py" in " ".join(executor.argv)
    assert "--workspace" in web.argv and str(_workspace(home)) in web.argv
    assert web.env_overrides["PARTNER_WORKSPACE"] == str(_workspace(home))
    assert web.env_overrides["PARTNER_WEB_PORT"] == "18765"
    assert web.env_overrides["PARTNER_DESKTOP_HOME"] == str(home)
    assert web.env_overrides["PYTHONPATH"] == str(ROOT)
    assert web.log_file == str(_workspace(home) / "logs" / "web_console.log")
    assert executor.log_file == str(_workspace(home) / "logs" / "executor.log")
    assert "PARTNER_OLLAMA_BASE_URL" in plan.env_policy["cleared_keys"]
    # Planning is side-effect free: no dirs, no ready file.
    assert not home.exists()
    # First-run is reported, not faked.
    assert plan.first_run["complete"] is False
    assert "model_config" in plan.first_run["blockers"]
    payload = plan.to_dict()
    assert payload["schema"] == "partner.desktop.launch_plan/v1"
    assert payload["commands"][0]["name"] == "web"
    assert "api_key" not in json.dumps(payload).lower().replace("api_key_configured", "")


def test_plan_rejects_remote_only_and_non_loopback(home):
    from partner.desktop.launcher import (
        DesktopLaunchError,
        UnsupportedModeError,
        plan_launch,
    )

    with pytest.raises(UnsupportedModeError) as excinfo:
        plan_launch(root=ROOT, home=home, port=18765, mode="remote", environ={})
    assert "local-first" in str(excinfo.value)
    with pytest.raises(UnsupportedModeError):
        plan_launch(root=ROOT, home=home, port=18765, mode="cloud", environ={})
    with pytest.raises(DesktopLaunchError):
        plan_launch(root=ROOT, home=home, port=18765, host="0.0.0.0", environ={})
    with pytest.raises(DesktopLaunchError):
        plan_launch(root=ROOT, home=home, port=70000, environ={})
    with pytest.raises(DesktopLaunchError):
        plan_launch(root=home, home=home, port=18765, environ={})  # no entrypoints


def test_plan_app_protocol_env_and_args(home, tmp_path):
    from partner.desktop.launcher import AppLaunchError, DesktopLaunchError, plan_launch

    app = _make_app(tmp_path)
    env_plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home),
                           port=8765, app_exe=str(app), app_protocol="env", environ={})
    assert env_plan.app_command is not None
    assert env_plan.app_command.argv == (str(app),)
    env = env_plan.app_command.env_overrides
    assert env["PARTNER_DESKTOP_URL"] == "http://127.0.0.1:8765/"
    assert env["PARTNER_DESKTOP_READY_FILE"] == str(home / "run" / "ready.json")
    assert env["PARTNER_DESKTOP_WORKSPACE"] == str(_workspace(home))
    assert env["PARTNER_DESKTOP_MODE"] == "local"
    assert env["PARTNER_DESKTOP_PROTOCOL"] == "1"
    assert env["PARTNER_DESKTOP_APP_PROTOCOL"] == "env"

    # Existing PartnerApp hard-codes 8765 in env protocol; non-default port is explicit error.
    with pytest.raises(DesktopLaunchError) as excinfo:
        plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=9999,
                    app_exe=str(app), app_protocol="env", environ={})
    assert "8765" in str(excinfo.value)

    args_plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home),
                            port=9999, app_exe=str(app), app_protocol="args", environ={})
    argv = args_plan.app_command.argv
    assert argv[0] == str(app)
    assert "--url" in argv and "http://127.0.0.1:9999/" in argv
    assert "--ready-file" in argv and str(home / "run" / "ready.json") in argv
    assert "--workspace" in argv and str(_workspace(home)) in argv
    assert "--mode" in argv and "local" in argv

    with pytest.raises(AppLaunchError):
        plan_launch(root=ROOT, home=home, app_exe=str(tmp_path / "missing.exe"), environ={})
    with pytest.raises(DesktopLaunchError):
        plan_launch(root=ROOT, home=home, app_exe=str(app), app_protocol="bogus", environ={})


def test_plan_contract_and_status_helpers(home, monkeypatch, tmp_path):
    from partner.desktop.launcher import (
        desktop_launch_contract,
        launcher_status,
        ready_summary,
    )

    contract = desktop_launch_contract()
    assert contract["schema"] == "partner.desktop.launch_contract/v1"
    assert contract["local_first"] is True
    assert contract["ready_file"]["schema"] == "partner.desktop.ready/v1"
    assert contract["ready_file"]["no_secrets"] is True
    assert "PARTNER_DESKTOP_URL" in contract["env"]
    assert "--url" in contract["args"]["protocol_args"]
    assert contract["exit_codes"]["0"]
    assert "launch_contract" not in contract  # no recursion

    status = launcher_status(home=home, workspace=_workspace(home), environ={},
                             opener=lambda url: (200, {"ok": True, "workspace": str(_workspace(home))}))
    assert status["ready"]["present"] is False
    assert status["ready"]["status"] == "absent"
    assert status["launcher_alive"] is False
    assert status["health"]["reachable"] is True
    assert ready_summary(home / "run" / "ready.json")["present"] is False


# ---------------------------------------------------------------------------
# health wait
# ---------------------------------------------------------------------------


def test_wait_for_health_success_after_transient_failure():
    from partner.desktop.launcher import wait_for_health

    clock = FakeClock()
    opener = Opener([
        ConnectionError("connection refused"),
        (503, {"ok": False}),
        (200, {"ok": True, "workspace": "/tmp/ws"}),
    ])
    result = wait_for_health("http://127.0.0.1:8765/healthz", timeout=10, interval=0.5,
                             opener=opener, clock=clock, sleep=clock.sleep)
    assert result["ok"] is True
    assert result["payload"]["workspace"] == "/tmp/ws"
    assert opener.calls == 3
    assert result["waited_seconds"] == pytest.approx(1.0)


def test_wait_for_health_timeout_is_explicit():
    from partner.desktop.launcher import CoreStartError, wait_for_health

    clock = FakeClock()
    opener = Opener([ConnectionError("connection refused")])
    with pytest.raises(CoreStartError) as excinfo:
        wait_for_health("http://127.0.0.1:8765/healthz", timeout=2.0, interval=0.5,
                        opener=opener, clock=clock, sleep=clock.sleep)
    message = str(excinfo.value)
    assert "health check failed after 2.0s" in message
    assert "connection refused" in message
    assert clock.now >= 2.0


# ---------------------------------------------------------------------------
# launcher lifecycle
# ---------------------------------------------------------------------------


def _launcher(plan, spawner, opener, *, clock=None, stop_timeout=1.0, port_probe=None):
    from partner.desktop.launcher import DesktopLauncher

    clock = clock or FakeClock()
    return DesktopLauncher(
        plan,
        spawn=spawner,
        opener=opener,
        port_probe=port_probe or (lambda host, port: False),
        sleep=clock.sleep,
        clock=clock,
        poll_interval=0.5,
        executor_grace=0.0,
        stop_timeout=stop_timeout,
        environ=None,
    )


def test_launcher_happy_path_ready_file_and_clean_stop(home, tmp_path, monkeypatch):
    from partner.desktop.launcher import EXIT_OK, plan_launch

    _write_api_config(_workspace(home), key="secret-api-key-123")
    monkeypatch.setenv("PARTNER_OLLAMA_BASE_URL", "http://stale:11434")
    monkeypatch.setenv("PARTNER_OPENAI_API_KEY", "sk-env-secret-456")
    app = _make_app(tmp_path)
    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=18765,
                       app_exe=str(app), app_protocol="args", environ={})
    ready_snapshot: dict = {}

    spawner = Spawner()
    opener = Opener([
        ConnectionError("refused"),  # existing-core probe
        (200, {"ok": True, "workspace": str(_workspace(home))}),  # health wait
    ])
    clock = FakeClock()

    def sleep_then_stop(seconds):
        # First supervise sleep happens after the core + PartnerApp are ready.
        if not ready_snapshot:
            ready_snapshot.update(json.loads((home / "run" / "ready.json").read_text(encoding="utf-8")))
        clock.sleep(seconds)
        stop_event.set()

    import threading
    stop_event = threading.Event()
    launcher = _launcher(plan, spawner, opener, clock=clock)
    launcher._sleep = sleep_then_stop

    code = launcher.run(stop_event=stop_event, exit_with_app=False)
    assert code == EXIT_OK

    # Spawn order: existing web, existing executor, then PartnerApp.
    assert [call["spec"].name for call in spawner.calls] == ["web", "executor", "app"]
    web_env = spawner.by_name("web")[0]["env"]
    assert web_env["PARTNER_WORKSPACE"] == str(_workspace(home))
    assert web_env["PARTNER_WEB_PORT"] == "18765"
    assert web_env["PYTHONPATH"] == str(ROOT)
    assert "PARTNER_OLLAMA_BASE_URL" not in web_env  # stale override cleared like partner_start.sh
    assert web_env["PARTNER_OPENAI_API_KEY"] == "sk-env-secret-456"  # model env inherited
    assert web_env["PARTNER_DESKTOP_HOME"] == str(home)
    exec_env = spawner.by_name("executor")[0]["env"]
    assert exec_env["PARTNER_WORKSPACE"] == str(_workspace(home))
    app_env = spawner.by_name("app")[0]["env"]
    assert app_env["PARTNER_DESKTOP_URL"] == "http://127.0.0.1:18765/"
    assert app_env["PARTNER_DESKTOP_READY_FILE"] == str(home / "run" / "ready.json")

    # Snapshot at app launch: ready + explicit first-run state.
    assert ready_snapshot["status"] == "ready"
    assert ready_snapshot["schema"] == "partner.desktop.ready/v1"
    assert ready_snapshot["url"] == "http://127.0.0.1:18765/"
    assert ready_snapshot["owned"] is True
    assert ready_snapshot["reused_core"] is False
    assert ready_snapshot["web_pid"] > 0 and ready_snapshot["executor_pid"] > 0
    assert ready_snapshot["app_pid"] > 0
    assert ready_snapshot["first_run"]["complete"] is True
    assert ready_snapshot["first_run"]["model"]["api_key_configured"] is True

    # First-run init was non-destructive: config preserved, examples + marker created.
    cfg = json.loads((_workspace(home) / "config" / "api.json").read_text(encoding="utf-8"))
    assert cfg["apis"]["p"]["api_key"] == "secret-api-key-123"
    assert (_workspace(home) / "config" / "api.json.example").is_file()
    assert (_workspace(home) / "state" / "desktop" / "first_run.json").is_file()

    # Final ready file: stopped, children + app terminated, no secret leakage.
    final = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert final["status"] == "stopped"
    assert final["stopped_at"]
    assert all(call["handle"].terminated for call in spawner.calls)
    log_text = (_workspace(home) / "logs" / "launcher.log").read_text(encoding="utf-8")
    assert "spawned web" in log_text and "stopped executor" in log_text
    for secret in ("secret-api-key-123", "sk-env-secret-456"):
        assert secret not in json.dumps(final)
        assert secret not in log_text


def test_launcher_first_run_init_is_non_destructive(home):
    from partner.desktop.launcher import EXIT_OK, plan_launch

    ws = _workspace(home)
    config_dir = ws / "config"
    config_dir.mkdir(parents=True)
    existing = '{"default_provider": "keep", "apis": {}}'
    (config_dir / "api.json").write_text(existing, encoding="utf-8")
    plan = plan_launch(root=ROOT, home=home, workspace=ws, port=18766, environ={})
    spawner = Spawner()
    opener = Opener([ConnectionError("refused"),
                     (200, {"ok": True, "workspace": str(ws)})])
    clock = FakeClock()
    launcher = _launcher(plan, spawner, opener, clock=clock)

    import threading
    stop_event = threading.Event()

    def sleep_then_stop(seconds):
        clock.sleep(seconds)
        stop_event.set()

    launcher._sleep = sleep_then_stop
    assert launcher.run(stop_event=stop_event) == EXIT_OK
    assert (config_dir / "api.json").read_text(encoding="utf-8") == existing
    assert (config_dir / "api.json.example").is_file()
    final = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert final["first_run"]["complete"] is False
    assert "model_config" in final["first_run"]["blockers"]


@pytest.mark.parametrize("case", ["other_workspace", "not_partner", "non_http_listener"])
def test_launcher_port_in_use_is_explicit(home, case):
    from partner.desktop.launcher import EXIT_PORT_IN_USE, plan_launch

    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=18767, environ={})
    if case == "other_workspace":
        opener = Opener([(200, {"ok": True, "workspace": "/some/other/ws"})])
        probe = lambda host, port: False
    elif case == "not_partner":
        opener = Opener([(500, {})])
        probe = lambda host, port: False
    else:
        opener = Opener([ConnectionError("refused")])
        probe = lambda host, port: True
    spawner = Spawner()
    launcher = _launcher(plan, spawner, opener, port_probe=probe)
    code = launcher.run(stop_event=None)
    assert code == EXIT_PORT_IN_USE
    assert spawner.calls == []
    ready = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert ready["status"] == "failed"
    assert "port 18767" in ready["error"]


def test_launcher_health_timeout_fails_explicitly_and_cleans_up(home):
    from partner.desktop.launcher import EXIT_CORE_FAILED, plan_launch

    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=18768,
                       health_timeout=2.0, environ={})
    spawner = Spawner()
    opener = Opener([ConnectionError("refused")])  # probe + every health attempt fail
    clock = FakeClock()
    launcher = _launcher(plan, spawner, opener, clock=clock)
    code = launcher.run(stop_event=None)
    assert code == EXIT_CORE_FAILED
    assert [call["spec"].name for call in spawner.calls] == ["web"]
    assert spawner.calls[0]["handle"].terminated is True
    ready = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert ready["status"] == "failed"
    assert "health check failed" in ready["error"]
    assert "logs" in ready["error"] or "web_console.log" in ready["error"]
    assert clock.now >= 2.0


def test_launcher_executor_exit_during_startup_fails(home):
    from partner.desktop.launcher import EXIT_CORE_FAILED, plan_launch

    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=18769, environ={})
    spawner = Spawner()

    def on_spawn(spec, env, log_file, handle):
        if spec.name == "executor":
            handle.exit_code = 2

    spawner.on_spawn = on_spawn
    opener = Opener([ConnectionError("refused"),
                     (200, {"ok": True, "workspace": str(_workspace(home))})])
    launcher = _launcher(plan, spawner, opener, clock=FakeClock())
    code = launcher.run(stop_event=None)
    assert code == EXIT_CORE_FAILED
    assert spawner.by_name("web")[0]["handle"].terminated is True
    ready = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert ready["status"] == "failed"
    assert "executor exited during startup" in ready["error"]


def test_launcher_reuses_existing_healthy_core(home, tmp_path):
    from partner.desktop.launcher import EXIT_OK, plan_launch

    app = _make_app(tmp_path)
    ws = _workspace(home)
    plan = plan_launch(root=ROOT, home=home, workspace=ws, port=8765,
                       app_exe=str(app), app_protocol="env", environ={})
    ready_at_app: dict = {}

    def on_spawn(spec, env, log_file, handle):
        if spec.name == "app":
            ready_at_app.update(json.loads((home / "run" / "ready.json").read_text(encoding="utf-8")))
            handle.exit_code = 0  # PartnerApp closes right away

    spawner = Spawner(on_spawn=on_spawn)
    opener = Opener([(200, {"ok": True, "workspace": str(ws)})])
    launcher = _launcher(plan, spawner, opener, clock=FakeClock())
    code = launcher.run(stop_event=None, exit_with_app=True)
    assert code == EXIT_OK
    # Existing core reused: only PartnerApp was spawned; no external PIDs touched.
    assert [call["spec"].name for call in spawner.calls] == ["app"]
    assert ready_at_app["reused_core"] is True
    assert ready_at_app["owned"] is False
    assert ready_at_app["web_pid"] == 0 and ready_at_app["executor_pid"] == 0
    final = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert final["status"] == "stopped"
    assert final["reused_core"] is True
    assert not any(call["handle"].terminated for call in spawner.calls if call["spec"].name != "app")


def test_launcher_exit_with_app_stops_core(home, tmp_path):
    from partner.desktop.launcher import EXIT_OK, plan_launch

    app = _make_app(tmp_path)
    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=18770,
                       app_exe=str(app), app_protocol="args", environ={})
    spawner = Spawner()

    def on_spawn(spec, env, log_file, handle):
        if spec.name == "app":
            handle.exit_code = 0

    spawner.on_spawn = on_spawn
    opener = Opener([ConnectionError("refused"),
                     (200, {"ok": True, "workspace": str(_workspace(home))})])
    launcher = _launcher(plan, spawner, opener, clock=FakeClock())
    assert launcher.run(stop_event=None, exit_with_app=True) == EXIT_OK
    assert spawner.by_name("web")[0]["handle"].terminated is True
    assert spawner.by_name("executor")[0]["handle"].terminated is True
    assert spawner.by_name("app")[0]["handle"].exit_code == 0
    final = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert final["status"] == "stopped"


def test_launcher_app_spawn_failure_stops_core(home, tmp_path):
    from partner.desktop.launcher import EXIT_APP_FAILED, plan_launch

    app = _make_app(tmp_path)
    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=18771,
                       app_exe=str(app), app_protocol="args", environ={})

    def spawn(spec, env, log_file):
        if spec.name == "app":
            raise OSError("cannot execute PartnerApp")
        return Spawner.__call__(base_spawner, spec, env, log_file)

    base_spawner = Spawner()
    opener = Opener([ConnectionError("refused"),
                     (200, {"ok": True, "workspace": str(_workspace(home))})])
    from partner.desktop.launcher import DesktopLauncher

    launcher = DesktopLauncher(
        plan, spawn=spawn, opener=opener, port_probe=lambda h, p: False,
        sleep=FakeClock().sleep, clock=FakeClock(), poll_interval=0.5,
        executor_grace=0.0, stop_timeout=1.0, environ={},
    )
    assert launcher.run(stop_event=None, exit_with_app=True) == EXIT_APP_FAILED
    assert all(call["handle"].terminated for call in base_spawner.calls)
    ready = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert ready["status"] == "failed"
    assert "failed to launch PartnerApp" in ready["error"]


def test_launcher_unexpected_web_exit_is_explicit(home):
    from partner.desktop.launcher import EXIT_CORE_FAILED, plan_launch

    plan = plan_launch(root=ROOT, home=home, workspace=_workspace(home), port=18772, environ={})
    spawner = Spawner()
    opener = Opener([ConnectionError("refused"),
                     (200, {"ok": True, "workspace": str(_workspace(home))})])
    clock = FakeClock()
    launcher = _launcher(plan, spawner, opener, clock=clock)

    def sleep_and_kill_web(seconds):
        clock.sleep(seconds)
        spawner.by_name("web")[0]["handle"].exit_code = 7

    launcher._sleep = sleep_and_kill_web
    assert launcher.run(stop_event=None) == EXIT_CORE_FAILED
    assert spawner.by_name("web")[0]["handle"].exit_code == 7
    assert spawner.by_name("executor")[0]["handle"].terminated is True
    ready = json.loads((home / "run" / "ready.json").read_text(encoding="utf-8"))
    assert ready["status"] == "failed"
    assert "web exited unexpectedly (exit code 7)" in ready["error"]


# ---------------------------------------------------------------------------
# stop_running / CLI helpers
# ---------------------------------------------------------------------------


def _write_ready(home: Path, **fields) -> dict:
    base = {
        "schema": "partner.desktop.ready/v1",
        "status": "ready",
        "pid": 4242,
        "web_pid": 5001,
        "executor_pid": 5002,
        "app_pid": 0,
        "owned": True,
        "workspace": str(_workspace(home)),
    }
    base.update(fields)
    (home / "run").mkdir(parents=True, exist_ok=True)
    payload = json.dumps(base)
    (home / "run" / "ready.json").write_text(payload, encoding="utf-8")
    return base


def test_stop_running_graceful_via_stop_request(home):
    from partner.desktop.launcher import stop_running

    _write_ready(home)
    clock = FakeClock()
    alive = {4242: True, 5001: True, 5002: True}
    signals: list[tuple[int, int]] = []

    def fake_sleep(seconds):
        clock.sleep(seconds)
        if (home / "run" / "stop.request").exists():
            alive[4242] = False
            alive[5001] = False
            alive[5002] = False
            _write_ready(home, status="stopped", stopped_at="2026-12-17T00:00:00+00:00")

    result = stop_running(home=home, workspace=_workspace(home), environ={},
                          timeout=2.0, alive=lambda pid: alive.get(pid, False),
                          signal_fn=lambda pid, sig: signals.append((pid, sig)) or True,
                          sleep=fake_sleep, clock=clock)
    assert result["stopped"] is True
    assert result["launcher_pid"] == 4242
    assert result["state"] == "stopped"
    assert signals == []  # graceful path: no signals sent
    assert not (home / "run" / "stop.request").exists()


def test_stop_running_fallback_signals_owned_children(home):
    from partner.desktop.launcher import stop_running

    _write_ready(home, pid=4242)
    clock = FakeClock()
    alive = {4242: False, 5001: True, 5002: True}
    signals: list[tuple[int, int]] = []

    def fake_signal(pid, sig):
        signals.append((pid, sig))
        alive[pid] = False
        return True

    result = stop_running(home=home, workspace=_workspace(home), environ={},
                          timeout=2.0, alive=lambda pid: alive.get(pid, False),
                          signal_fn=fake_signal, looks_like=lambda pid, markers: True,
                          sleep=clock.sleep, clock=clock)
    assert result["stopped"] is True
    assert result["state"] == "stopped"
    assert {entry["pid"] for entry in result["signalled"]} == {5001, 5002}
    assert "launcher was gone" in result["message"]


def test_stop_running_skips_unrecognised_pids_and_reports_failure(home):
    from partner.desktop.launcher import stop_running

    _write_ready(home, pid=4242)
    clock = FakeClock()
    alive = {4242: False, 5001: True, 5002: True}
    signals: list[tuple[int, int]] = []

    def fake_signal(pid, sig):
        signals.append((pid, sig))
        if pid == 5002:
            alive[pid] = False
        return True

    result = stop_running(home=home, workspace=_workspace(home), environ={},
                          timeout=0.5, alive=lambda pid: alive.get(pid, False),
                          signal_fn=fake_signal,
                          looks_like=lambda pid, markers: pid != 5001,
                          sleep=clock.sleep, clock=clock)
    # 5001 was not recognised (not signalled; skipped), 5002 was signalled and stopped.
    assert result["stopped"] is True
    assert (5001, 15) not in signals
    assert (5002, 15) in signals
    assert any(item["pid"] == 5001 for item in result["skipped"])

    # owned=False => external core pids are never signalled.
    alive2 = {4242: False, 5001: True, 5002: True}
    signals.clear()
    _write_ready(home, pid=4242, owned=False)
    result2 = stop_running(home=home, workspace=_workspace(home), environ={},
                           timeout=0.5, alive=lambda pid: alive2.get(pid, False),
                           signal_fn=lambda pid, sig: signals.append((pid, sig)) or True,
                           looks_like=lambda pid, markers: True,
                           sleep=FakeClock().sleep, clock=FakeClock())
    assert result2["stopped"] is True
    assert signals == []


def test_stop_running_nothing_to_stop(home):
    from partner.desktop.launcher import stop_running

    result = stop_running(home=home, workspace=_workspace(home), environ={})
    assert result["stopped"] is False
    assert result["already_stopped"] is True
    assert "no desktop ready file" in result["message"]


def test_cli_plan_status_stop_paths(home, capsys):
    from partner.desktop.launcher import EXIT_OK, main

    assert main(["--home", str(home), "--port", "18780", "--plan"]) == EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    assert plan["schema"] == "partner.desktop.launch_plan/v1"
    assert plan["port"] == 18780
    assert plan["app_command"] is None

    assert main(["--home", str(home), "--status"]) == EXIT_OK
    status = json.loads(capsys.readouterr().out)
    assert status["schema"] == "partner.desktop.launcher_status/v1"
    assert status["ready"]["present"] is False

    assert main(["--home", str(home), "--stop"]) == EXIT_OK
    stop = json.loads(capsys.readouterr().out)
    assert stop["already_stopped"] is True

    # Remote-only and non-loopback are explicit usage errors (exit 64).
    assert main(["--home", str(home), "--mode", "remote"]) == 64
    err = json.loads(capsys.readouterr().out)
    assert "local-first" in err["error"]
    assert main(["--home", str(home), "--host", "0.0.0.0"]) == 64
    assert "loopback" in json.loads(capsys.readouterr().out)["error"]
