"""Compatibility helpers for the sealed FunASR offline command line."""
from __future__ import annotations

import json
import os
from pathlib import Path

from ..local_runtime_paths import packaged_funasr_environment, read_runtime_manifest
from .batch_runtime import _COMPONENT_ENV, _CONVERTER_ENV


def worker_command(runtime: dict, wav_path: Path) -> tuple[list[str], dict[str, str]]:
    resolved = {
        name: item["path"]
        for name, item in runtime["components"].items()
    }
    child_env = os.environ.copy()
    for key in list(child_env):
        upper = key.upper()
        if upper.endswith("_API_KEY") or upper in {
            "AUTHORIZATION",
            "MEETING_COPILOT_LOCAL_API_TOKEN",
        }:
            child_env.pop(key, None)
    child_env.pop("PYTHONHOME", None)
    child_env.pop("PYTHONPATH", None)
    if runtime["packaged_mode"]:
        for env_name in (*_COMPONENT_ENV.values(), *_CONVERTER_ENV):
            child_env.pop(env_name, None)
        packaged_environment = packaged_funasr_environment(
            read_runtime_manifest(),
            worker_path=resolved["worker"],
            include_realtime_runtime=False,
        )
        if packaged_environment.errors:
            raise RuntimeError(
                "packaged FunASR environment is invalid: "
                + ",".join(packaged_environment.errors)
            )
        child_env.update(packaged_environment.values)
    child_env.update({
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
    })
    command = [
        str(resolved["funasr_python"]),
        str(resolved["worker"]),
        str(wav_path),
        "--offline-batch",
        "--model",
        str(resolved["offline_model"]),
        "--vad-model",
        str(resolved["vad_model"]),
        "--punc-model",
        str(resolved["punc_model"]),
    ]
    return command, child_env


def parse_result(stdout: str) -> dict:
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("本地文件转写组件返回了无效结果") from exc
    items = list(payload.get("items") or [])
    if not items:
        raise RuntimeError("本地文件转写未返回文字结果")
    item = dict(items[0])
    batch = {key: value for key, value in payload.items() if key not in {"items"}}
    item["batch"] = batch
    return item
