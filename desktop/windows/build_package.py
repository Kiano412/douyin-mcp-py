"""Build the Windows private-test ZIP with an allowlist of files."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

DESKTOP = Path(__file__).resolve().parent
REPO = DESKTOP.parents[1]
ZIP_FILES = ("Install.cmd", "Install.ps1", "Login.cmd", "INSTALL.md", "desktop_setup.py", "plugin.json", "constraints.txt")
EXTENSION_FILES = ("manifest.json", "worker.js", "recorder.html", "recorder.js")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=REPO / "data" / "exports")
    output_dir = parser.parse_args().output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    version = json.loads((DESKTOP / "plugin.json").read_text(encoding="utf-8"))["version"]
    archive = output_dir / f"douyin-mcp-codex-windows-{version}.zip"
    with tempfile.TemporaryDirectory(prefix="douyin-desktop-") as directory:
        stage = Path(directory)
        source = stage / "source"
        source.mkdir()
        shutil.copy2(REPO / "pyproject.toml", source)
        package_dir = REPO / "src" / "douyin_mcp"
        files = [*package_dir.rglob("*.py"), *(package_dir / "tab_capture" / name for name in EXTENSION_FILES)]
        for file in files:
            destination = source / file.relative_to(REPO)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, destination)
        wheels = stage / "wheels"
        subprocess.run(
            [sys.executable, "-I", "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(wheels), str(source)],
            check=True,
        )
        wheel, = wheels.glob("douyin_mcp_py-*.whl")
        pending = stage / archive.name
        with ZipFile(pending, "w", ZIP_DEFLATED) as package:
            for name in ZIP_FILES:
                package.write(DESKTOP / name, name)
            package.write(wheel, f"wheels/{wheel.name}")
        shutil.copy2(pending, archive)
    print(archive)


if __name__ == "__main__":
    main()
