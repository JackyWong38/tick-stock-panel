"""API uploads read at most the configured limit plus one byte."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api import config_backup as backup_api
from app.api import settings as settings_api
from app.api import strategy as strategy_api
from app.services import config_backup, strategy_bundle

_LIMIT = 8


def _upload(size: int, filename: str = "example.zip"):
    payload = b"x" * size

    async def read(size: int = -1) -> bytes:
        return payload if size < 0 else payload[:size]

    return SimpleNamespace(filename=filename, read=AsyncMock(side_effect=read)), payload


@pytest.mark.parametrize("size", [4, _LIMIT, 64])
async def test_config_backup_reads_at_most_limit_plus_one(monkeypatch, size):
    monkeypatch.setattr(config_backup, "MAX_ARCHIVE_BYTES", _LIMIT)
    upload, payload = _upload(size)

    if size > _LIMIT:
        with pytest.raises(HTTPException) as exc:
            await backup_api._read_upload(upload)
        assert exc.value.status_code == 400
        assert "备份文件超过" in exc.value.detail
    else:
        assert await backup_api._read_upload(upload) == payload
    upload.read.assert_awaited_once_with(_LIMIT + 1)


@pytest.mark.parametrize("size", [4, _LIMIT, 64])
@pytest.mark.parametrize("endpoint", ["inspect", "apply"])
async def test_strategy_bundle_reads_at_most_limit_plus_one(monkeypatch, size, endpoint):
    monkeypatch.setattr(config_backup, "MAX_ARCHIVE_BYTES", _LIMIT)
    upload, payload = _upload(size)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    # Use the real service for rejection; for accepted sizes, check that the
    # complete bytes are passed through without requiring a larger valid ZIP.
    if size <= _LIMIT:
        monkeypatch.setattr(strategy_bundle, f"{endpoint}_bundle", lambda data, **_: {"payload": data})

    async def invoke():
        if endpoint == "inspect":
            return await strategy_api.inspect_strategy_bundle(upload)
        return await strategy_api.apply_strategy_bundle(request, upload, allow_overwrite=False)

    if size > _LIMIT:
        with pytest.raises(HTTPException) as exc:
            await invoke()
        assert exc.value.status_code == 400
        assert "策略包超过" in exc.value.detail
    else:
        assert await invoke() == {"payload": payload}
    upload.read.assert_awaited_once_with(_LIMIT + 1)


@pytest.mark.parametrize("size", [4, _LIMIT, 64])
async def test_sound_pack_reads_at_most_limit_plus_one(monkeypatch, tmp_path, size):
    monkeypatch.setattr(settings_api, "_SOUND_PACK_MAX_BYTES", _LIMIT)
    upload, payload = _upload(size, filename="example.wav")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)),
    )))
    target = tmp_path / "sound_packs" / upload.filename

    if size > _LIMIT:
        with pytest.raises(HTTPException) as exc:
            await settings_api.sound_packs_upload(request, upload)
        assert exc.value.status_code == 400
        assert "文件超过" in exc.value.detail
        assert "当前" not in exc.value.detail
        assert not target.exists()
    else:
        result = await settings_api.sound_packs_upload(request, upload)
        assert result["pack"]["size"] == size
        assert target.read_bytes() == payload
    upload.read.assert_awaited_once_with(_LIMIT + 1)
