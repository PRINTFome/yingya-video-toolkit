# -*- coding: utf-8 -*-
"""
影芽字字动画视频生成插件入口。

特点：
- 瘦插件架构：模型列表、阶梯积分价、可用分辨率与画幅/时长规格均由影芽服务端实时下发；
- 统一标准协议：参考素材经 POST /v1/assets 转公网签名直链，视频任务统一走 /v1/videos；
- 防丢单闭环：SQLite 本地记录任务日志，下载中断可在任务日志一键补下，绝不重复扣积分；
- 在线热更新：自动检测 manifest.json + SHA256 强校验 + 原子备份回滚。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_CURRENT_DIR = Path(__file__).resolve().parent
if str(_CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(_CURRENT_DIR))

from yingya_api.client import (  # noqa: E402
    fetch_catalog,
    fetch_site_info,
    recover_and_download_tasks,
    run_video_generation,
    test_connection,
)
from yingya_api.config import (  # noqa: E402
    DEFAULT_API_BASE_URL,
    DEFAULT_SITE_URL,
    GENERATION_MODES,
    PLUGIN_DESCRIPTION,
    PLUGIN_ID,
    PLUGIN_NAME,
    PLUGIN_VERSION,
    get_params as _config_get_params,
    merge_params,
    register_quit_hook,
    reset_stop,
    stop as _config_stop,
)
from yingya_api.db import (  # noqa: E402
    clear_buffered_logs,
    fetch_task_logs,
    get_buffered_logs,
    init_task_log_db,
)
from yingya_api.updater import check_update, execute_update  # noqa: E402

_PLUGIN_FILE = __file__
init_task_log_db()
register_quit_hook()


def get_info() -> dict[str, Any]:
    return {
        "id": PLUGIN_ID,
        "name": PLUGIN_NAME,
        "description": PLUGIN_DESCRIPTION,
        "version": PLUGIN_VERSION,
        "author": "影芽",
        "type": "video",
        "api_version": 2,
    }


def get_params() -> dict[str, Any]:
    return _config_get_params(_PLUGIN_FILE)


def load_params(params: dict[str, Any] | None) -> None:
    merge_params(params)


def stop() -> None:
    _config_stop()


def handle_action(action: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = data if isinstance(data, dict) else {}
    params = get_params()

    if action == "open_live_logs":
        return {"ok": True, "open_page": "live_log.html"}

    if action == "open_task_logs":
        return {"ok": True, "open_page": "task_log.html"}

    if action == "get_plugin_meta":
        return {
            "ok": True,
            "plugin_id": PLUGIN_ID,
            "name": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "generation_modes": [{"value": k, "label": v} for k, v in GENERATION_MODES],
            "defaults": {
                "base_url": DEFAULT_API_BASE_URL,
                "site_url": DEFAULT_SITE_URL,
            },
        }

    if action == "get_logs":
        since = int(payload.get("since_index", 0) or 0)
        return {"ok": True, "entries": get_buffered_logs(since)}

    if action == "clear_logs":
        clear_buffered_logs()
        return {"ok": True}

    if action == "get_task_logs":
        try:
            limit = int(payload.get("limit", 200) or 200)
            status = str(payload.get("status") or "").strip() or None
            return {"ok": True, "logs": fetch_task_logs(limit=limit, status=status)}
        except Exception as err:
            return {"ok": False, "error": str(err)}

    if action == "download_videos":
        task_ids = payload.get("task_ids") or []
        if not task_ids:
            return {"ok": False, "error": "请先勾选至少一条任务记录"}
        try:
            results = recover_and_download_tasks(task_ids)
            return {"ok": True, "results": results}
        except Exception as err:
            return {"ok": False, "error": str(err)}

    if action == "get_announcement":
        site_url = str(payload.get("site_url") or params.get("site_url") or DEFAULT_SITE_URL)
        network_mode = str(payload.get("network_mode") or params.get("network_mode") or "direct")
        return fetch_site_info(site_url=site_url, network_mode=network_mode)

    if action == "refresh_catalog":
        site_url = str(payload.get("site_url") or params.get("site_url") or DEFAULT_SITE_URL)
        base_url = str(payload.get("base_url") or params.get("base_url") or DEFAULT_API_BASE_URL)
        api_key = str(payload.get("api_key") if "api_key" in payload else params.get("api_key") or "")
        network_mode = str(payload.get("network_mode") or params.get("network_mode") or "direct")
        return fetch_catalog(
            site_url=site_url,
            api_base_url=base_url,
            api_key=api_key,
            network_mode=network_mode,
            persist=True,
        )

    if action == "test_connection":
        base_url = str(payload.get("base_url") or params.get("base_url") or DEFAULT_API_BASE_URL)
        api_key = str(payload.get("api_key") if "api_key" in payload else params.get("api_key") or "")
        network_mode = str(payload.get("network_mode") or params.get("network_mode") or "direct")
        return test_connection(api_base_url=base_url, api_key=api_key, network_mode=network_mode)

    if action == "check_update":
        manifest_url = str(payload.get("update_manifest_url") or params.get("update_manifest_url") or "")
        network_mode = str(payload.get("network_mode") or params.get("network_mode") or "direct")
        return check_update(manifest_url=manifest_url, network_mode=network_mode)

    if action == "do_update":
        network_mode = str(payload.get("network_mode") or params.get("network_mode") or "direct")
        return execute_update(
            download_url=str(payload.get("download_url") or ""),
            expected_sha256=str(payload.get("sha256") or ""),
            remote_version=str(payload.get("remote_version") or ""),
            network_mode=network_mode,
        )

    return {"ok": False, "error": f"未知动作：{action}"}


def generate(context: dict[str, Any]) -> list[str]:
    reset_stop()
    return run_video_generation(context or {})
