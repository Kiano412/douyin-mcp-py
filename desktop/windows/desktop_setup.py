"""Install the local Windows MCP runtime for Codex or WorkBuddy."""

import argparse
import asyncio
import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
PLUGIN_NAME = "douyin-mcp-private"
SERVER_NAME = "douyin_mcp_private"
CATALOG_NAME = "douyin-private-test"
CATALOG_DISPLAY = "抖音 MCP 私测"
PROTOCOL_TOOLS = {
    "capture_video_audio",
    "check_login_status",
    "get_login_qrcode",
    "collect_snapshot",
    "get_own_work_insights",
    "prepare_publish_image_text",
    "prepare_publish_video",
    "prepare_publish_article",
    "confirm_publish",
    "check_publish_status",
}


def runtime_env(data_dir: Path) -> dict[str, str]:
    return {
        "DOUYIN_HEADLESS": "0",
        "DOUYIN_PROFILE_DIR": str(data_dir / "browser-profile"),
        "DOUYIN_MEDIA_DIR": str(data_dir / "media"),
        "DOUYIN_SCREENSHOT_DIR": str(data_dir / "screenshots"),
        "PLAYWRIGHT_BROWSERS_PATH": str(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"),
    }


def server_definition(python: Path, data_dir: Path) -> dict:
    return {
        "type": "stdio",
        "command": str(python),
        "args": ["-I", "-X", "utf8", "-m", "douyin_mcp"],
        "tool_timeout_sec": 1800,
        "env": runtime_env(data_dir),
    }


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        temp_path = Path(file.name)
        try:
            json.dump(value, file, ensure_ascii=False, indent=2)
            file.write("\n")
        except BaseException:
            file.close()
            temp_path.unlink()
            raise
    try:
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def read_catalog(path: Path) -> dict:
    if not path.exists():
        return {
            "name": CATALOG_NAME,
            "interface": {"displayName": CATALOG_DISPLAY},
            "plugins": [],
        }
    catalog = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(catalog, dict) or not isinstance(catalog.get("name"), str):
        raise ValueError(f"Invalid marketplace name in {path}")
    plugins = catalog.setdefault("plugins", [])
    if not isinstance(plugins, list) or any(not isinstance(entry, dict) for entry in plugins):
        raise ValueError(f"Invalid marketplace plugin list in {path}")
    return catalog


def register_plugin(home: Path, manifest: dict, server: dict) -> tuple[str, str]:
    catalog_path = home / ".agents" / "plugins" / "marketplace.json"
    catalog = read_catalog(catalog_path)
    relative_plugin_dir = Path(".codex") / "plugins" / PLUGIN_NAME
    plugin_dir = home / relative_plugin_dir
    write_json(plugin_dir / ".codex-plugin" / "plugin.json", manifest)
    write_json(plugin_dir / ".mcp.json", {"mcpServers": {SERVER_NAME: server}})
    entry = {
        "name": PLUGIN_NAME,
        "source": {"source": "local", "path": f"./{relative_plugin_dir.as_posix()}"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": "Productivity",
    }
    plugins = [item for item in catalog["plugins"] if item.get("name") != PLUGIN_NAME]
    catalog["plugins"] = [*plugins, entry]
    write_json(catalog_path, catalog)
    interface = catalog.get("interface") or {}
    display_name = interface.get("displayName", catalog["name"]) if isinstance(interface, dict) else catalog["name"]
    return catalog["name"], display_name


def register_workbuddy(home: Path, server: dict) -> Path:
    config_path = home / ".workbuddy" / "mcp.json"
    config = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.exists() else {}
    if not isinstance(config, dict):
        raise ValueError(f"Invalid WorkBuddy configuration in {config_path}")
    servers = config.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"Invalid mcpServers in {config_path}")
    existing = servers.get(PLUGIN_NAME)
    if existing is not None:
        args = existing.get("args") if isinstance(existing, dict) else None
        if not isinstance(args, list) or args[-2:] != ["-m", "douyin_mcp"]:
            raise ValueError(f"WorkBuddy already uses the name {PLUGIN_NAME} for a different server.")
    definition = {**(existing or {}), **{key: server[key] for key in ("type", "command", "args", "env")}}
    definition["timeout"] = server["tool_timeout_sec"] * 1000
    if existing != definition:
        servers[PLUGIN_NAME] = definition
        write_json(config_path, config)
    return config_path


def find_codex() -> str | None:
    if command := shutil.which("codex.exe"):
        return command
    powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command",
             "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"],
            check=True, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for location in result.stdout.splitlines():
        command_path = Path(location.strip()) / "app" / "resources" / "codex.exe"
        if command_path.is_absolute() and command_path.is_file():
            return str(command_path)
    return None


def upgrade_installed_plugin(home: Path, marketplace: str, version: str) -> bool:
    """Replace an existing Codex install after the new MCP runtime is verified."""
    if home != Path.home().resolve():
        return False
    if not (codex := find_codex()):
        return False
    plugin_id = f"{PLUGIN_NAME}@{marketplace}"

    def run(*args):
        result = subprocess.run(
            [codex, "plugin", *args, "--json"],
            check=True, capture_output=True, encoding="utf-8", timeout=30,
        )
        return json.loads(result.stdout)

    try:
        plugins = run("list", "--marketplace", marketplace)
        current = next((item for item in plugins["installed"] if item["pluginId"] == plugin_id), None)
        if current is None:
            return False
        source = home / ".codex" / "plugins" / PLUGIN_NAME
        cached = home / ".codex" / "plugins" / "cache" / marketplace / PLUGIN_NAME / version
        files = (Path(".codex-plugin/plugin.json"), Path(".mcp.json"))
        same_plugin = current.get("version") == version and all(
            (cached / file).is_file() and (cached / file).read_bytes() == (source / file).read_bytes()
            for file in files
        )
        if same_plugin:
            installed_path = cached
        else:
            installed = run("add", plugin_id)
            if installed["version"] != version:
                raise ValueError("Codex did not install the expected version")
            installed_path = Path(installed["installedPath"])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"Codex 自动更新未完成，请在插件页重新安装。{exc}")
        return False
    try:
        prune_plugin_cache(home, marketplace, version, installed_path)
    except (OSError, ValueError, KeyError) as exc:
        print(f"新版已安装，部分旧缓存清理失败。关闭 Codex 后可重跑安装器。{exc}")
    return True


def prune_plugin_cache(home: Path, marketplace: str, version: str, installed_path: Path) -> None:
    """Remove superseded copies of this plugin from the verified Codex cache."""
    if Path(marketplace).name != marketplace or marketplace in {".", ".."}:
        return
    plugin_cache = home / ".codex" / "plugins" / "cache" / marketplace / PLUGIN_NAME
    current = installed_path.resolve(strict=True)
    if current.parent != plugin_cache or plugin_cache.resolve() != plugin_cache:
        return
    manifest_path = Path(".codex-plugin") / "plugin.json"
    active_manifest = json.loads((current / manifest_path).read_text(encoding="utf-8"))
    if (not isinstance(active_manifest, dict) or active_manifest.get("name") != PLUGIN_NAME
            or active_manifest.get("version") != version):
        raise ValueError("The new plugin manifest was not found in the Codex cache")
    for old in plugin_cache.iterdir():
        if old == current or not old.is_dir() or old.resolve() != old:
            continue
        try:
            manifest = json.loads((old / manifest_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(manifest, dict) and manifest.get("name") == PLUGIN_NAME
                and old.name in (manifest.get("version"), "local")):
            shutil.rmtree(old)
            print(f"已清理旧版 Codex 插件缓存 {old.name}")


def ensure_runtime(root: Path, wheel: Path, version: str) -> Path:
    runtime = root / "runtime"
    python = runtime / "Scripts" / "python.exe"
    env = {**os.environ, **runtime_env(root / "data")}
    verify_args = [str(python), "-I", "-X", "utf8", str(Path(__file__).resolve()), "verify"]
    constraints = PACKAGE / "constraints.txt"
    state_path = root / "install-state.json"
    expected = {"version": version}
    for key, path in (("wheel_sha256", wheel), ("constraints_sha256", constraints)):
        with path.open("rb") as file:
            expected[key] = hashlib.file_digest(file, "sha256").hexdigest()
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        state = None
    if state == expected and python.is_file():
        try:
            subprocess.run(verify_args, env=env, check=True)
        except (OSError, subprocess.CalledProcessError):
            print("现有安装自检失败，开始修复。", flush=True)
        else:
            print(f"已安装同一份 {version}，继续使用现有运行环境。", flush=True)
            return python

    state_path.unlink(missing_ok=True)
    if not python.exists():
        subprocess.run([sys.executable, "-I", "-m", "venv", str(runtime)], check=True)
    subprocess.run(
        [
            str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check", "--force-reinstall",
            "-c", str(constraints), str(wheel),
        ],
        check=True,
    )
    subprocess.run(
        [str(python), "-I", "-m", "playwright", "install", "chromium"],
        env=env,
        check=True,
    )
    subprocess.run(verify_args, env=env, check=True)
    write_json(state_path, expected)
    return python


def install(root: Path, catalog_home: Path, client: str = "codex") -> int:
    import msvcrt

    root.mkdir(parents=True, exist_ok=True)
    with (root / ".install.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                raise
            print("安装器已经在运行，请等待当前安装完成。")
            return 1
        return _install(root, catalog_home, client)


def _install(root: Path, catalog_home: Path, client: str) -> int:
    wheel, = (PACKAGE / "wheels").glob("douyin_mcp_py-*.whl")
    manifest = json.loads((PACKAGE / "plugin.json").read_text(encoding="utf-8"))
    python = ensure_runtime(root, wheel, manifest["version"])
    data_dir = root / "data"
    definition = server_definition(python, data_dir)
    if client == "workbuddy":
        config_path = register_workbuddy(catalog_home, definition)
        print(f"WorkBuddy 本机配置已写入 {config_path}")
        print(f"安装完成。重开 WorkBuddy 即可连接抖音 MCP {manifest['version']}。")
        print(f"素材目录  {data_dir / 'media'}")
        return 0
    catalog_name, catalog_display = register_plugin(catalog_home, manifest, definition)
    if upgrade_installed_plugin(catalog_home, catalog_name, manifest["version"]):
        print(f"安装完成。重开 Codex 即可使用「抖音创作者中心（私测）」{manifest['version']}。")
    else:
        print(f"安装完成。退出并重开 Codex，在「{catalog_display}」目录安装「抖音创作者中心（私测）」。")
    print(f"素材目录  {data_dir / 'media'}")
    return 0


async def verify() -> int:
    from douyin_mcp.tools.audio_capture import EXTENSION
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from playwright.async_api import async_playwright

    for name in ("manifest.json", "worker.js", "recorder.html", "recorder.js"):
        if not (EXTENSION / name).is_file():
            raise RuntimeError(f"Missing tab audio extension file: {name}")
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            raise RuntimeError("Chromium executable not found")
        browser = await playwright.chromium.launch(headless=True, timeout=30_000)
        await browser.close()
    definition = server_definition(Path(sys.executable), Path(os.environ["DOUYIN_MEDIA_DIR"]).parent)
    params = StdioServerParameters(
        command=definition["command"], args=definition["args"], env=definition["env"]
    )
    async with asyncio.timeout(30), stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            if missing := PROTOCOL_TOOLS - names:
                raise RuntimeError(f"Missing MCP tools: {', '.join(sorted(missing))}")
            print(f"Chromium 启动正常，MCP 工具已加载（{len(names)} 个）。")
    return 0


async def login(root: Path) -> int:
    os.environ.update(runtime_env(root / "data"))
    from douyin_mcp.browser import BROWSER, bring_page_to_front, goto
    from douyin_mcp.selectors import CREATOR_HOME
    from douyin_mcp.tools.login import check_login_status

    try:
        page = await BROWSER.new_page(foreground=True)
        await goto(page, CREATOR_HOME)
        await bring_page_to_front(page, "QR login")
        await asyncio.to_thread(input, "请用测试账号的抖音 App 扫码，手机确认后回到此窗口按 Enter。")
        result = await check_login_status("creator")
        logged_in = bool(result["logged_in"])
        print(json.dumps({"logged_in": logged_in, "nickname": result.get("nickname")}, ensure_ascii=False))
        if error := result.get("error"):
            print(error, file=sys.stderr)
        return 0 if logged_in else 1
    finally:
        await BROWSER.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "login", "verify"))
    parser.add_argument("--install-root", type=Path)
    parser.add_argument("--catalog-home", type=Path, default=Path.home())
    parser.add_argument("--client", choices=("codex", "workbuddy"), default="codex")
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info < (3, 11):
        parser.error("This installer requires Windows and Python 3.11 or newer.")
    if args.action == "verify":
        return asyncio.run(verify())
    root = (args.install_root or Path(os.environ["LOCALAPPDATA"]) / "DouyinMcpPrivate").resolve()
    if args.action == "login":
        return asyncio.run(login(root))
    return install(root, args.catalog_home.resolve(), args.client)


if __name__ == "__main__":
    raise SystemExit(main())
