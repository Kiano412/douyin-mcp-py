import json
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = spec_from_file_location(
    "desktop_setup", Path(__file__).resolve().parents[1] / "desktop/windows/desktop_setup.py"
)
setup = module_from_spec(spec)
spec.loader.exec_module(setup)


def test_upgrade_replaces_the_plugin_and_prunes_only_its_old_cache(tmp_path, monkeypatch):
    marketplace = "test-market"
    cache = tmp_path / ".codex/plugins/cache" / marketplace / setup.PLUGIN_NAME
    old = cache / "0.1.0"
    current = cache / "0.3.0"
    unrelated = cache / "notes"
    data = tmp_path / "data"
    for path in (old, current, unrelated, data):
        path.mkdir(parents=True)
    setup.write_json(old / ".codex-plugin/plugin.json", {"name": setup.PLUGIN_NAME, "version": "0.1.0"})
    setup.write_json(current / ".codex-plugin/plugin.json", {"name": setup.PLUGIN_NAME, "version": "0.3.0"})
    saved = data / "keep.txt"
    saved.write_text("keep", encoding="utf-8")

    plugin_id = f"{setup.PLUGIN_NAME}@{marketplace}"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(setup, "find_codex", lambda: "codex.exe")

    def run(args, **kwargs):
        if args[2] == "list":
            return SimpleNamespace(stdout=json.dumps({"installed": [{"pluginId": plugin_id}]}))
        assert args[2:4] == ["add", plugin_id]
        assert old.exists()
        return SimpleNamespace(stdout=json.dumps({"version": "0.3.0", "installedPath": str(current)}))

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert setup.upgrade_installed_plugin(tmp_path.resolve(), marketplace, "0.3.0")
    assert not old.exists()
    assert current.is_dir() and unrelated.is_dir() and saved.read_text(encoding="utf-8") == "keep"


def test_failed_upgrade_leaves_the_old_plugin_cache(tmp_path, monkeypatch):
    old = tmp_path / ".codex/plugins/cache/test-market" / setup.PLUGIN_NAME / "0.1.0"
    setup.write_json(old / ".codex-plugin/plugin.json", {"name": setup.PLUGIN_NAME, "version": "0.1.0"})
    plugin_id = f"{setup.PLUGIN_NAME}@test-market"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(setup, "find_codex", lambda: "codex.exe")

    def run(args, **kwargs):
        if args[2] == "list":
            return SimpleNamespace(stdout=json.dumps({"installed": [{"pluginId": plugin_id}]}))
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert not setup.upgrade_installed_plugin(tmp_path.resolve(), "test-market", "0.3.0")
    assert old.is_dir()


def test_same_codex_plugin_is_not_added_again(tmp_path, monkeypatch):
    source = tmp_path / ".codex/plugins" / setup.PLUGIN_NAME
    current = tmp_path / ".codex/plugins/cache/test-market" / setup.PLUGIN_NAME / "0.3.0"
    for path in (source, current):
        setup.write_json(path / ".codex-plugin/plugin.json", {"name": setup.PLUGIN_NAME, "version": "0.3.0"})
        setup.write_json(path / ".mcp.json", {"mcpServers": {}})
    plugin_id = f"{setup.PLUGIN_NAME}@test-market"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(setup, "find_codex", lambda: "codex.exe")

    def run(args, **kwargs):
        assert args[2:] == ["list", "--marketplace", "test-market", "--json"]
        installed = [{"pluginId": plugin_id, "version": "0.3.0"}]
        return SimpleNamespace(stdout=json.dumps({"installed": installed}))

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert setup.upgrade_installed_plugin(tmp_path.resolve(), "test-market", "0.3.0")


def test_workbuddy_configuration_reuses_profile_and_preserves_other_servers(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    data_dir = tmp_path / "data"
    python = tmp_path / "runtime" / "Scripts" / "python.exe"
    server = setup.server_definition(python, data_dir)
    workbuddy_config = tmp_path / ".workbuddy" / "mcp.json"
    setup.write_json(workbuddy_config, {
        "mcpServers": {"other-service": {"type": "stdio", "command": "example"}},
        "otherSetting": True,
    })
    assert setup.register_workbuddy(tmp_path, server) == workbuddy_config
    content = json.loads(workbuddy_config.read_text(encoding="utf-8"))
    entries = content["mcpServers"]
    assert entries["other-service"]["command"] == "example"
    assert content["otherSetting"] is True
    douyin = entries[setup.PLUGIN_NAME]
    assert douyin["env"]["DOUYIN_PROFILE_DIR"] == str(data_dir / "browser-profile")
    assert douyin["command"] == str(python)
    assert douyin["timeout"] == 1_800_000
    assert "tool_timeout_sec" not in douyin

    def unexpected_rewrite(*_args):
        pytest.fail("unchanged configuration was rewritten")

    monkeypatch.setattr(setup, "write_json", unexpected_rewrite)
    assert setup.register_workbuddy(tmp_path, server) == workbuddy_config


def test_workbuddy_name_conflict_preserves_existing_config(tmp_path):
    path = tmp_path / ".workbuddy" / "mcp.json"
    setup.write_json(path, {"mcpServers": {setup.PLUGIN_NAME: {"url": "https://example.test/mcp"}}})
    before = path.read_bytes()
    with pytest.raises(ValueError, match="different server"):
        setup.register_workbuddy(tmp_path, {})
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", ["none", "failed_self_check", "new_wheel", "new_constraints"])
def test_repeat_install_reuses_only_a_healthy_identical_runtime(tmp_path, monkeypatch, change):
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("playwright==1.0", encoding="utf-8")
    wheel = tmp_path / "test.whl"
    wheel.write_bytes(b"first build")
    root = tmp_path / "runtime-root"
    python = root / "runtime/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setattr(setup, "PACKAGE", tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    commands = []

    def run(args, **kwargs):
        commands.append(args)
        if change == "failed_self_check" and args[-1] == "verify" and len(commands) == 1:
            raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert setup.ensure_runtime(root, wheel, "0.3.0") == python
    commands.clear()
    if change == "new_wheel":
        wheel.write_bytes(b"rebuilt at the same version")
    elif change == "new_constraints":
        constraints.write_text("playwright==1.1", encoding="utf-8")

    assert setup.ensure_runtime(root, wheel, "0.3.0") == python
    if change == "none":
        assert len(commands) == 1 and commands[0][-1] == "verify"
    else:
        assert any("pip" in args for args in commands) and commands[-1][-1] == "verify"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installer lock")
def test_second_installer_stops_while_lock_is_held(tmp_path, monkeypatch):
    import msvcrt

    monkeypatch.setattr(setup, "_install", lambda *args: pytest.fail("second installation was started"))
    with (tmp_path / ".install.lock").open("a+b") as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        assert setup.install(tmp_path, tmp_path) == 1
