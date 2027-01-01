# -*- coding: utf-8 -*-
"""插件配置、常量、线程安全参数读写与网络 Session 管理。"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PLUGIN_FILE = PLUGIN_DIR / "main.py"
INFO_JSON_PATH = PLUGIN_DIR / "info.json"

# 尝试将字字动画 plugins 根目录加入 sys.path，复用宿主 plugin_utils
_PLUGINS_ROOT = PLUGIN_DIR.parent.parent
if _PLUGINS_ROOT.exists() and str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

try:
    from plugin_utils import (
        load_plugin_config as _host_load_plugin_config,
        update_plugin_param as _host_update_plugin_param,
        update_plugin_params as _host_update_plugin_params,
    )
except Exception:
    _host_load_plugin_config = None
    _host_update_plugin_param = None
    _host_update_plugin_params = None


def _load_info_meta() -> dict[str, Any]:
    try:
        if INFO_JSON_PATH.exists():
            data = json.loads(INFO_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


_INFO_META = _load_info_meta()
PLUGIN_ID = "video_plugin_yingya"
PLUGIN_NAME = str(_INFO_META.get("name") or "影芽视频插件")
PLUGIN_VERSION = str(_INFO_META.get("version") or "1.0.0")
PLUGIN_DESCRIPTION = str(
    _INFO_META.get("description")
    or "影芽官方视频生成插件：统一接入影芽在售视频模型，实时同步积分定价与规格。"
)

DEFAULT_API_BASE_URL = "https://api.yingyaaigc.com"
DEFAULT_SITE_URL = "https://yingyaaigc.com"
DEFAULT_UPDATE_MANIFEST_URL = "https://yingyaaigc.com/downloads/zizi/manifest.json"

GENERATION_MODES: list[tuple[str, str]] = [
    ("auto", "自动识别（推荐）"),
    ("text2video", "文生视频"),
    ("first_frame", "首帧生视频"),
    ("frames2video", "首尾帧"),
    ("omni_reference", "全能参考"),
]
GENERATION_MODE_LABELS: dict[str, str] = dict(GENERATION_MODES)
GENERATION_MODE_ALIASES: dict[str, str] = {
    "auto": "auto",
    "自动": "auto",
    "自动识别": "auto",
    "自动识别（推荐）": "auto",
    "text2video": "text2video",
    "text_to_video": "text2video",
    "文生视频": "text2video",
    "first_frame": "first_frame",
    "首帧": "first_frame",
    "首帧生视频": "first_frame",
    "图生视频": "first_frame",
    "frames2video": "frames2video",
    "首尾帧": "frames2video",
    "首尾帧生视频": "frames2video",
    "omni_reference": "omni_reference",
    "image2video": "omni_reference",
    "全能参考": "omni_reference",
    "多图参考": "omni_reference",
}

DEFAULT_PARAMS: dict[str, Any] = {
    "api_key": "",
    "base_url": DEFAULT_API_BASE_URL,
    "site_url": DEFAULT_SITE_URL,
    "group": "",
    "model": "",
    "resolution": "",
    "aspect_ratio": "",
    "duration": "",
    "duration_customized": None,
    "generate_audio": None,
    "generation_mode": "auto",
    "network_mode": "direct",  # direct（推荐，绕过无效本地代理） | system（跟随系统代理）
    "timeout": 900,
    "poll_interval": 5,
    "max_poll_attempts": 180,
    "auto_check_update": True,
    "update_manifest_url": DEFAULT_UPDATE_MANIFEST_URL,
    "cached_catalog": {},
    "cached_catalog_at": "",
}

STOP_EVENT = threading.Event()
_LOCAL_CONFIG_LOCK = threading.RLock()
_LOCAL_FALLBACK_PARAMS: dict[str, Any] = {}
_CACHED_PARAMS: dict[str, Any] = DEFAULT_PARAMS.copy()


def register_quit_hook() -> None:
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(STOP_EVENT.set)
    except Exception:
        pass


def stop() -> None:
    STOP_EVENT.set()


def reset_stop() -> None:
    STOP_EVENT.clear()


def check_stop(stage: str = "") -> None:
    if STOP_EVENT.is_set():
        suffix = f"（{stage}）" if stage else ""
        raise Exception(f"PLUGIN_ERROR:::任务已取消{suffix}")


def normalize_url(raw: str, default: str) -> str:
    text = str(raw or "").strip().rstrip("/")
    if not text:
        return default
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return default
    # 兼容用户误填带 /v1 后缀的 Base URL
    if text.lower().endswith("/v1"):
        text = text[:-3].rstrip("/")
    return text or default


def normalize_generation_mode(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text:
        return "auto"
    return GENERATION_MODE_ALIASES.get(text, GENERATION_MODE_ALIASES.get(text.lower(), "auto"))


def mask_api_key(key: str | None) -> str:
    raw = str(key or "").strip()
    if not raw:
        return "(未填写)"
    if len(raw) <= 10:
        return raw[:3] + "****"
    return f"{raw[:6]}...{raw[-4:]}"


def get_params(plugin_file: str | Path = PLUGIN_FILE) -> dict[str, Any]:
    merged = DEFAULT_PARAMS.copy()
    with _LOCAL_CONFIG_LOCK:
        merged.update(_CACHED_PARAMS)
        if _host_load_plugin_config is not None:
            try:
                disk = _host_load_plugin_config(str(plugin_file))
                if isinstance(disk, dict):
                    merged.update(disk)
            except Exception:
                pass
        elif _LOCAL_FALLBACK_PARAMS:
            merged.update(_LOCAL_FALLBACK_PARAMS)
    merged["base_url"] = normalize_url(merged.get("base_url", ""), DEFAULT_API_BASE_URL)
    merged["site_url"] = normalize_url(merged.get("site_url", ""), DEFAULT_SITE_URL)
    manifest_url = _migrate_legacy_url(str(merged.get("update_manifest_url") or "")).strip()
    merged["update_manifest_url"] = manifest_url or DEFAULT_UPDATE_MANIFEST_URL
    merged["generation_mode"] = normalize_generation_mode(merged.get("generation_mode"))
    merged["plugin_version"] = PLUGIN_VERSION
    return merged


def merge_params(params: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(params, dict):
        with _LOCAL_CONFIG_LOCK:
            _CACHED_PARAMS.update(params)
            if _host_load_plugin_config is None:
                _LOCAL_FALLBACK_PARAMS.update(params)
    return get_params()


def save_param(key: str, value: Any, plugin_file: str | Path = PLUGIN_FILE) -> None:
    with _LOCAL_CONFIG_LOCK:
        _CACHED_PARAMS[key] = value
        if _host_update_plugin_param is not None:
            try:
                _host_update_plugin_param(str(plugin_file), key, value)
                return
            except Exception:
                pass
        _LOCAL_FALLBACK_PARAMS[key] = value


def save_params(updates: dict[str, Any], plugin_file: str | Path = PLUGIN_FILE) -> None:
    if not isinstance(updates, dict) or not updates:
        return
    with _LOCAL_CONFIG_LOCK:
        _CACHED_PARAMS.update(updates)
        if _host_update_plugin_params is not None:
            try:
                _host_update_plugin_params(str(plugin_file), updates)
                return
            except Exception:
                pass
        _LOCAL_FALLBACK_PARAMS.update(updates)


def build_http_session(network_mode: str = "direct") -> requests.Session:
    """构造带连接池的 Session；默认 direct 绕过失效本地代理，可选 system 跟随系统代理。"""
    session = requests.Session()
    mode = str(network_mode or "direct").strip().lower()
    if mode != "system":
        session.trust_env = False
        session.proxies = {"http": None, "https": None}
    else:
        session.trust_env = True
    adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(
        {
            "User-Agent": f"YingYa-Zizi-VideoPlugin/{PLUGIN_VERSION}",
            "Accept": "application/json",
        }
    )
    return session
