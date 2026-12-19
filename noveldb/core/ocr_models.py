"""The Chinese OCR models (PP-OCRv4) the map picture checks use, downloaded on first use.

Desktop builds no longer carry them (about 15 MB). The first map check fetches the rapidocr wheel
they ship in from PyPI, checks its hash, and keeps the three model files in the app's data folder
under `ocr-models/`. A Python install that still has them inside the rapidocr package uses those.
"""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
import threading
import zipfile
from pathlib import Path

WHEEL_URL = (
    "https://files.pythonhosted.org/packages/ba/12/1e5497183bdbe782dbb91bad1d0d2297dba4d2831b265265"
    "7f7517bfc6df/rapidocr_onnxruntime-1.4.4-py3-none-any.whl"
)
WHEEL_SHA256 = "971d7d5f223a7a808662229df1ef69893809d8457d834e6373d3854bc1782cbf"
FOLDER = "rapidocr-1.4.4"

# Role -> (file name, size, sha256).
MODELS = {
    "det": ("ch_PP-OCRv4_det_infer.onnx", 4745517,
            "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9"),
    "rec": ("ch_PP-OCRv4_rec_infer.onnx", 10857958,
            "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b"),
    "cls": ("ch_ppocr_mobile_v2.0_cls_infer.onnx", 585532,
            "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c"),
}

_lock = threading.Lock()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _complete(folder: Path) -> bool:
    return all((folder / name).is_file() and (folder / name).stat().st_size == size
               for name, size, _ in MODELS.values())


def _packaged() -> Path | None:
    """The rapidocr package's own models folder, when this install still has them."""
    try:
        import rapidocr_onnxruntime
    except ImportError:
        return None
    folder = Path(rapidocr_onnxruntime.__file__).resolve().parent / "models"
    return folder if _complete(folder) else None


def models_dir(base=None) -> Path:
    from noveldb.core import paths

    return paths.data_dir(base) / "ocr-models" / FOLDER


def _download(timeout: float) -> bytes:
    import requests

    response = requests.get(WHEEL_URL, timeout=timeout)
    response.raise_for_status()
    data = response.content
    if _sha256(data) != WHEEL_SHA256:
        raise RuntimeError("The downloaded OCR models did not match the expected file.")
    return data


def ensure_models(log=None, base=None, timeout: float = 120.0, fetch=None) -> dict:
    """Paths for RapidOCR's det/rec/cls models, downloading them once if needed.

    Returns keyword arguments for RapidOCR: det_model_path, rec_model_path, cls_model_path.
    """
    folder = _packaged()
    if folder is None:
        with _lock:
            folder = models_dir(base)
            if not _complete(folder):
                if log:
                    log("Downloading the OCR models (about 15 MB, first use only)...")
                wheel = (fetch or _download)(timeout)
                folder.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
                    for name, _size, digest in MODELS.values():
                        data = archive.read(f"rapidocr_onnxruntime/models/{name}")
                        if _sha256(data) != digest:
                            raise RuntimeError(f"OCR model {name} did not match the expected file.")
                        handle, temp = tempfile.mkstemp(dir=folder, suffix=".part")
                        with os.fdopen(handle, "wb") as out:
                            out.write(data)
                        os.replace(temp, folder / name)
                if log:
                    log(f"OCR models saved to {folder}")
    return {f"{role}_model_path": str(folder / name) for role, (name, _s, _d) in MODELS.items()}
