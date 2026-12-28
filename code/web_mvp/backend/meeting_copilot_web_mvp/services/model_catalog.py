"""Public, pinned release metadata and optional exclusive test mirror."""
from __future__ import annotations

import os
from urllib.parse import urlsplit

from ..asr import model_verification
from ..asr.engine_registry import SHERPA_XASR_VERSION
from ..runtime_paths import SHERPA_MODEL_FOLDER


MODEL_ID = "xasr_960"
DIRECTORY = SHERPA_MODEL_FOLDER
_ARCHIVE = "sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2"
_MIRROR_ENV = "MEETING_COPILOT_MODEL_MIRROR_BASE_URL"
SITE_URL = f"https://talktrace.codexai.club/models/{_ARCHIVE}"
GITHUB_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{_ARCHIVE}"
ASSET_URL = "https://api.github.com/repos/k2-fsa/sherpa-onnx/releases/assets/460927089"


def catalog_entry() -> dict:
    """Sizes refer to the upstream asset and its four installed runtime files."""
    return {
        "model_id": MODEL_ID,
        "display_name": "轻量中文实时语音模型 · X-ASR 960ms INT8",
        "version": SHERPA_XASR_VERSION,
        "download_bytes": 133_895_831,
        "installed_bytes": 169_225_888,
        "files": model_verification.SHERPA_XASR_FILES,
        "archive_name": _ARCHIVE,
        "sources": [
            {"id": "site_mirror", "name": "主站加速源", "url": SITE_URL},
            {"id": "official_github", "name": "GitHub 官方源", "url": GITHUB_URL},
        ],
        "urls": [SITE_URL, GITHUB_URL, ASSET_URL],
    }


def _private_url(mirror: str) -> str:
    try:
        url = urlsplit(mirror)
        if (url.scheme not in ("https", "http") or not url.hostname or url.username is not None
                or url.query or url.fragment or url.port == 0 or "\\" in mirror):
            raise ValueError
    except ValueError:
        raise ValueError(f"模型镜像地址无效，请检查 {_MIRROR_ENV}，使用不含凭据和参数的 HTTP 或 HTTPS 地址。") from None
    if url.path.lower().endswith((".zip", ".tar.gz", ".tar.bz2")):
        return mirror
    return mirror.rstrip("/") + "/" + _ARCHIVE


def download_sources(source: str = "auto") -> list[tuple[str, str]]:
    """Never expose private URLs, or reach public servers during isolated tests."""
    if source not in ("auto", "site_mirror", "official_github"):
        raise ValueError("请选择自动、主站加速源或 GitHub 官方源。")
    mirror = os.environ.get(_MIRROR_ENV, "").strip()
    if mirror:
        return [("configured_mirror", _private_url(mirror))]
    options = [(item["id"], item["url"]) for item in catalog_entry()["sources"]]
    options.append(("official_github", ASSET_URL))
    return [(key, url) for key, url in options if source in ("auto", key)]


def download_urls(source: str = "auto") -> list[str]:
    return [url for _, url in download_sources(source)]
