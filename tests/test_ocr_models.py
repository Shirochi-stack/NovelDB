import hashlib
import io
import zipfile

import pytest

from noveldb.core import ocr_models


def _fake_models(monkeypatch):
    blobs = {role: f"{role}-model".encode() for role in ocr_models.MODELS}
    monkeypatch.setattr(ocr_models, "MODELS", {
        role: (name, len(blobs[role]), hashlib.sha256(blobs[role]).hexdigest())
        for role, (name, _size, _digest) in ocr_models.MODELS.items()
    })
    monkeypatch.setattr(ocr_models, "_packaged", lambda: None)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for role, (name, _size, _digest) in ocr_models.MODELS.items():
            archive.writestr(f"rapidocr_onnxruntime/models/{name}", blobs[role])
    return buffer.getvalue()


def test_downloads_once_into_data_folder(tmp_path, monkeypatch):
    wheel = _fake_models(monkeypatch)
    monkeypatch.setattr("noveldb.core.paths.data_dir", lambda base=None: tmp_path)
    calls = []

    def fetch(timeout):
        calls.append(timeout)
        return wheel

    found = ocr_models.ensure_models(fetch=fetch)
    assert set(found) == {"det_model_path", "rec_model_path", "cls_model_path"}
    for path in found.values():
        assert str(tmp_path / "ocr-models") in path
        assert open(path, "rb").read().endswith(b"-model")
    assert ocr_models.ensure_models(fetch=fetch) == found
    assert len(calls) == 1


def test_rejects_altered_model(tmp_path, monkeypatch):
    wheel = _fake_models(monkeypatch)
    name, size, _digest = ocr_models.MODELS["rec"]
    monkeypatch.setitem(ocr_models.MODELS, "rec", (name, size, "0" * 64))
    monkeypatch.setattr("noveldb.core.paths.data_dir", lambda base=None: tmp_path)
    with pytest.raises(RuntimeError):
        ocr_models.ensure_models(fetch=lambda timeout: wheel)
