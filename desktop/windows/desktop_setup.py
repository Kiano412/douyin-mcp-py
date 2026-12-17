"""Install and validate the local Windows Codex plugin or open its QR login."""

import argparse
import asyncio
import json
import os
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
    "check_login_status",
    "collect_snapshot",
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


def register_plugin(home: Path, manifest: dict, server: dict) -> str:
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
    return interface.get("displayName", catalog["name"]) if isinstance(interface, dict) else catalog["name"]


def install(root: Path, catalog_home: Path) -> int:
    wheel, = (PACKAGE / "wheels").glob("douyin_mcp_py-*.whl")
    manifest = json.loads((PACKAGE / "plugin.json").read_text(encoding="utf-8"))
    runtime = root / "runtime"
    python = runtime / "Scripts" / "python.exe"
    data_dir = root / "data"
    profile_env = runtime_env(data_dir)
    if not python.exists():
        subprocess.run([sys.executable, "-I", "-m", "venv", str(runtime)], check=True)
    subprocess.run(
        [
            str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check", "--force-reinstall",
            "-c", str(PACKAGE / "constraints.txt"), str(wheel),
        ],
        check=True,
    )
    subprocess.run(
        [str(python), "-I", "-m", "playwright", "install", "chromium"],
        env={**os.environ, **profile_env},
        check=True,
    )
    subprocess.run(
        [str(python), "-I", "-X", "utf8", str(Path(__file__).resolve()), "verify"],
        env={**os.environ, **profile_env},
        check=True,
    )
    catalog_display = register_plugin(catalog_home, manifest, server_definition(python, data_dir))
    print(f"安装完成。退出并重开 Codex，在「{catalog_display}」目录安装「抖音创作者中心（私测）」。")
    print(f"素材目录  {data_dir / 'media'}")
    return 0


async def verify() -> int:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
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
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info < (3, 11):
        parser.error("This installer requires Windows and Python 3.11 or newer.")
    if args.action == "verify":
        return asyncio.run(verify())
    root = (args.install_root or Path(os.environ["LOCALAPPDATA"]) / "DouyinMcpPrivate").resolve()
    if args.action == "login":
        return asyncio.run(login(root))
    return install(root, args.catalog_home.resolve())


if __name__ == "__main__":
    raise SystemExit(main())
