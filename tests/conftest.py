from dataclasses import replace

import pytest

from douyin_mcp import operation_log


@pytest.fixture(autouse=True)
def isolate_operation_log(tmp_path, monkeypatch):
    monkeypatch.setattr(operation_log, "CONFIG", replace(operation_log.CONFIG, media_dir=tmp_path / "media"))
