import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from zipfile import ZipFile

import pytest

spec = spec_from_file_location(
    "build_package", Path(__file__).resolve().parents[1] / "desktop/windows/build_package.py"
)
builder = module_from_spec(spec)
spec.loader.exec_module(builder)


@pytest.fixture
def package_workspace(tmp_path, monkeypatch):
    desktop = tmp_path / "desktop/windows"
    desktop.mkdir(parents=True)
    project = tmp_path / "pyproject.toml"
    project.write_text('[project]\nversion = "9.8.7"\n', encoding="utf-8")
    for name in (*builder.ZIP_FILES, "Install.WorkBuddy.cmd", "WORKBUDDY.md"):
        (desktop / name).write_text(name, encoding="utf-8")
    manifest = desktop / "plugin.json"
    manifest.write_text(json.dumps({"version": "9.8.7"}), encoding="utf-8")
    monkeypatch.setattr(builder, "REPO", tmp_path)
    monkeypatch.setattr(builder, "DESKTOP", desktop)
    output = tmp_path / "exports"
    monkeypatch.setattr(sys, "argv", ["build_package.py", "--output-dir", str(output)])
    return project, manifest, output


def make_wheel(stage, version="9.8.7", metadata_version=None):
    wheel = stage / f"douyin_mcp_py-{version}-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"douyin_mcp_py-{version}.dist-info/METADATA",
            f"Name: douyin-mcp-py\nVersion: {metadata_version or version}\n",
        )
    return wheel


@pytest.mark.parametrize("client", ["codex", "workbuddy"])
def test_matching_versions_build_zip(package_workspace, monkeypatch, client):
    _, _, output = package_workspace
    monkeypatch.setattr(builder, "build_wheel", make_wheel)
    sys.argv.extend(["--client", client])
    builder.main()

    [package] = output.iterdir()
    assert package.name == f"douyin-mcp-{client}-windows-9.8.7.zip"
    with ZipFile(package) as archive:
        assert json.loads(archive.read("plugin.json"))["version"] == "9.8.7"
        assert "wheels/douyin_mcp_py-9.8.7-py3-none-any.whl" in archive.namelist()
        assert archive.read("INSTALL.md").decode() == (
            "WORKBUDDY.md" if client == "workbuddy" else "INSTALL.md"
        )


def test_source_version_mismatch_fails_before_build(package_workspace, monkeypatch, capsys):
    project, manifest, output = package_workspace
    manifest.write_text(json.dumps({"version": "9.8.6"}), encoding="utf-8")
    monkeypatch.setattr(builder, "build_wheel", lambda _: pytest.fail("wheel build started"))

    with pytest.raises(SystemExit) as exc:
        builder.main()
    assert exc.value.code != 0
    error = capsys.readouterr().err
    assert all(value in error for value in (str(project), str(manifest), "9.8.7", "9.8.6"))
    assert not output.exists()


@pytest.mark.parametrize("version,metadata_version", [("9.8.6", None), ("9.8.7", "9.8.6")])
def test_built_wheel_mismatch_cleans_stage(package_workspace, monkeypatch, capsys, version, metadata_version):
    _, _, output = package_workspace
    stages = []

    def build(stage):
        stages.append(stage)
        return make_wheel(stage, version, metadata_version)

    monkeypatch.setattr(builder, "build_wheel", build)
    output.mkdir()
    previous = output / "previous.zip"
    previous.write_bytes(b"previous good package")

    with pytest.raises(SystemExit) as exc:
        builder.main()
    assert exc.value.code != 0
    error = capsys.readouterr().err
    assert "9.8.6" in error and "9.8.7" in error and "Wheel" in error
    assert stages and not stages[0].exists()
    assert list(output.iterdir()) == [previous]
    assert previous.read_bytes() == b"previous good package"


def test_reused_wheel_metadata_is_checked(package_workspace, tmp_path, capsys):
    _, _, output = package_workspace
    wheel = make_wheel(tmp_path, metadata_version="9.8.6")
    base = tmp_path / "base.zip"
    with ZipFile(base, "w") as archive:
        archive.writestr("plugin.json", json.dumps({"version": "9.8.7"}))
        archive.write(wheel, f"wheels/{wheel.name}")
    sys.argv.extend(["--base-archive", str(base)])

    with pytest.raises(SystemExit) as exc:
        builder.main()
    assert exc.value.code != 0
    assert "METADATA version mismatch" in capsys.readouterr().err
    assert not output.exists()
