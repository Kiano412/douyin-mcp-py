"""Build the Windows private-test ZIP with an allowlist of files."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

DESKTOP = Path(__file__).resolve().parent
REPO = DESKTOP.parents[1]
ZIP_FILES = ("Install.cmd", "Install.ps1", "Login.cmd", "INSTALL.md", "desktop_setup.py", "plugin.json", "constraints.txt")
EXTENSION_FILES = ("manifest.json", "worker.js", "recorder.html", "recorder.js")


def checked_version() -> str:
    project_path = REPO / "pyproject.toml"
    manifest_path = DESKTOP / "plugin.json"
    with project_path.open("rb") as project:
        project_version = tomllib.load(project)["project"]["version"]
    manifest_version = json.loads(manifest_path.read_text(encoding="utf-8"))["version"]
    if project_version != manifest_version:
        raise ValueError(
            f"Version mismatch: {project_path} = {project_version!r}; "
            f"{manifest_path} = {manifest_version!r}"
        )
    return project_version


def check_wheel_version(wheel: Path, version: str) -> None:
    # Wheel filenames use the normalized distribution name and version
    # before the optional build tag and the three compatibility tags.
    parts = wheel.stem.split("-")
    actual = parts[1] if len(parts) in (5, 6) and parts[0] == "douyin_mcp_py" else None
    if wheel.suffix != ".whl" or actual != version:
        raise ValueError(
            f"Wheel version mismatch: {wheel} = {actual!r}; expected {version!r} "
            f"from {REPO / 'pyproject.toml'} and {DESKTOP / 'plugin.json'}"
        )
    # Also check the embedded version so a renamed/reused wheel cannot pass.
    with ZipFile(wheel) as archive:
        metadata_path = f"douyin_mcp_py-{version}.dist-info/METADATA"
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
    actual_metadata = metadata.get("Version")
    if actual_metadata != version:
        raise ValueError(
            f"Wheel METADATA version mismatch: {wheel} ({metadata_path}) "
            f"= {actual_metadata!r}; expected {version!r}"
        )


def build_wheel(stage: Path) -> Path:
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
    return wheel


def released_wheel(archive: Path, stage: Path, version: str) -> Path:
    wheel = stage / f"douyin_mcp_py-{version}-py3-none-any.whl"
    with ZipFile(archive) as release:
        manifest = json.loads(release.read("plugin.json"))
        if manifest["version"] != version:
            raise ValueError("The release archive has a different version.")
        wheel.write_bytes(release.read(f"wheels/{wheel.name}"))
    return wheel


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=REPO / "data" / "exports")
    parser.add_argument("--client", choices=("codex", "workbuddy"), default="codex")
    parser.add_argument("--base-archive", type=Path, help="Reuse the wheel from a ZIP of the same release.")
    args = parser.parse_args()
    output_dir = args.output_dir.resolve()
    try:
        version = checked_version()
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    archive = output_dir / f"douyin-mcp-{args.client}-windows-{version}.zip"
    replacements = (
        {"Install.cmd": "Install.WorkBuddy.cmd", "INSTALL.md": "WORKBUDDY.md"}
        if args.client == "workbuddy" else {}
    )
    try:
        with tempfile.TemporaryDirectory(prefix="douyin-desktop-") as directory:
            stage = Path(directory)
            wheel = released_wheel(args.base_archive, stage, version) if args.base_archive else build_wheel(stage)
            check_wheel_version(wheel, version)
            pending = stage / archive.name
            with ZipFile(pending, "w", ZIP_DEFLATED) as package:
                for name in ZIP_FILES:
                    package.write(DESKTOP / replacements.get(name, name), name)
                package.write(wheel, f"wheels/{wheel.name}")
            output_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pending, archive)
    except (OSError, ValueError, KeyError, BadZipFile) as error:
        parser.error(str(error))
    print(archive)


if __name__ == "__main__":
    main()
