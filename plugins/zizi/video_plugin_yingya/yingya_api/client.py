# -*- coding: utf-8 -*-
"""影芽统一 API 客户端：动态模型/定价同步、账号积分查询、素材上传、视频生成轮询与断点补下。"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

from .config import (
    DEFAULT_API_BASE_URL,
    DEFAULT_SITE_URL,
    GENERATION_MODE_LABELS,
    PLUGIN_DIR,
    build_http_session,
    check_stop,
    get_params,
    normalize_url,
    save_params,
)
from .db import (
    get_task_logs_by_ids,
    insert_task_log,
    log,
    redact_secrets,
    update_task_log,
)
from .media import (
    build_output_video_path,
    collect_materials_for_mode,
    is_http_url,
    resolve_materials_to_urls,
)


def _format_credits(val: Any) -> str:
    try:
        num = float(val)
    except Exception:
        return "0"
    if abs(num - round(num)) < 1e-6:
        return str(int(round(num)))
    return f"{num:.4f}".rstrip("0").rstrip(".")


def _extract_api_error(resp: requests.Response) -> tuple[str, str]:
    """从影芽标准错误 JSON 提取 (code, message)。"""
    code = ""
    msg = ""
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                code = str(err.get("code") or err.get("type") or "").strip()
                msg = str(err.get("message") or "").strip()
            elif isinstance(err, str):
                msg = err.strip()
            if not code:
                code = str(payload.get("code") or "").strip()
            if not msg:
                msg = str(payload.get("message") or payload.get("msg") or "").strip()
    except Exception:
        msg = (resp.text or "").strip()[:240]
    return code, redact_secrets(msg)


def _friendly_http_error(status_code: int, code: str, message: str, stage: str) -> str:
    lower_code = code.lower()
    lower_msg = message.lower()

    if status_code == 401 or lower_code in ("invalid_api_key", "token_expired"):
        return f"影芽 API Key 无效或已过期，请前往影芽「API 密钥」核对（{message or status_code}）"
    if lower_code == "insufficient_user_quota" or "insufficient_user_quota" in lower_msg:
        return "影芽账户可用积分不足，请先前往影芽钱包充值后再试"
    if lower_code == "pre_consume_token_quota_failed":
        return "当前 API Key 额度已用完，请前往影芽「API 密钥」调整令牌限额"
    if lower_code == "ip_not_allowed":
        return "当前本机出口 IP 不在该 API Key 的白名单内，请检查影芽密钥配置"
    if status_code == 503 or lower_code == "service_unavailable":
        return "影芽算力通道暂时繁忙，本次未扣积分，请稍后重试"
    if status_code == 429:
        return "请求频率过高（HTTP 429），请稍等几秒后重试"
    if status_code == 413:
        return message or "请求体或参考素材体积超出上限，请压缩或减少素材后重试"
    if message:
        return f"{stage}失败（HTTP {status_code}）：{message}"
    return f"{stage}失败（HTTP {status_code}）"


def parse_user_groups(raw: Any) -> list[str]:
    """解析单分组或逗号/分号分隔的多分组列表（过滤 auto 并保序去重）。"""
    parts: list[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            parts.extend(re.split(r"[,，;；\n\r|]+", str(item or "")))
    else:
        parts.extend(re.split(r"[,，;；\n\r|]+", str(raw or "")))
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        g = part.strip()
        if not g or g.lower() == "auto" or g in seen:
            continue
        seen.add(g)
        out.append(g)
    return out


def _canonical_resolution(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    lower = text.lower()
    if lower in ("480", "480p"):
        return "480P"
    if lower in ("720", "720p"):
        return "720P"
    if lower in ("1080", "1080p"):
        return "1080P"
    if lower in ("2k", "1440", "1440p"):
        return "2K"
    if lower in ("4k", "2160", "2160p"):
        return "4K"
    return text.upper()


def _parse_bool_or_none(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if raw in (1, "1"):
        return True
    if raw in (0, "0"):
        return False
    text = str(raw or "").strip().lower()
    if text == "true":
        return True
    if text == "false":
        return False
    return None


def _non_neg_int_or_none(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(raw)
        return val if val >= 0 else None
    except Exception:
        return None


def _pos_int_or_none(raw: Any) -> int | None:
    val = _non_neg_int_or_none(raw)
    return val if (val is not None and val > 0) else None


def _pos_float(raw: Any) -> float:
    if raw is None or isinstance(raw, bool):
        return 0.0
    try:
        val = float(raw)
        return val if val > 0 else 0.0
    except Exception:
        return 0.0


def _normalize_ref_video_surcharge(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    per_second = _pos_float(raw.get("perSecond"))
    per_video = _pos_float(raw.get("perVideo"))
    per_call = _pos_float(raw.get("perCall"))
    summary = str(raw.get("summary") or "").strip()
    if per_second <= 0 and per_video <= 0 and per_call <= 0 and not summary:
        return None
    out: dict[str, Any] = {}
    if per_second > 0:
        out["perSecond"] = per_second
    if per_video > 0:
        out["perVideo"] = per_video
    if per_call > 0:
        out["perCall"] = per_call
    if summary:
        out["summary"] = summary
    return out


def _normalize_reference_limits(specs: dict[str, Any]) -> dict[str, Any]:
    """
    提取模型参考素材上限：
    - 当服务端提供 specs.referenceLimits 时，严格保留显式 0（明确不支持该模态）；
    - 当老接口未下发 referenceLimits 时，仅读取 specs 中显式声明的键，避免误拦截。
    """
    raw_rl = specs.get("referenceLimits")
    has_rl = isinstance(raw_rl, dict)
    src = raw_rl if has_rl else specs

    def _pick_count(key: str) -> int | None:
        if has_rl:
            if key in raw_rl:
                return _non_neg_int_or_none(raw_rl.get(key))
            if key in specs:
                return _non_neg_int_or_none(specs.get(key))
            return None
        if key in specs:
            return _non_neg_int_or_none(specs.get(key))
        return None

    def _pick_pos(key: str) -> int | None:
        val = _pos_int_or_none(src.get(key))
        if val is None and has_rl:
            val = _pos_int_or_none(specs.get(key))
        return val

    return {
        "promptMaxChars": _pick_pos("promptMaxChars"),
        "minImages": _pos_int_or_none(src.get("minImages")) or (_pos_int_or_none(specs.get("minImages")) or 0),
        "maxImages": _pick_count("maxImages"),
        "maxImageBytes": _pick_pos("maxImageBytes"),
        "maxVideos": _pick_count("maxVideos"),
        "maxVideoBytes": _pick_pos("maxVideoBytes"),
        "maxTotalVideoDurationSeconds": _pick_pos("maxTotalVideoDurationSeconds"),
        "maxAudios": _pick_count("maxAudios"),
        "maxAudioBytes": _pick_pos("maxAudioBytes"),
        "maxTotalAudioDurationSeconds": _pick_pos("maxTotalAudioDurationSeconds"),
    }


def _auth_headers(api_key: str) -> dict[str, str]:
    key = str(api_key or "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def fetch_site_info(
    site_url: str = DEFAULT_SITE_URL, network_mode: str = "direct"
) -> dict[str, Any]:
    site = normalize_url(site_url, DEFAULT_SITE_URL)
    session = build_http_session(network_mode)
    try:
        resp = session.get(f"{site}/api/newapi/site-info", timeout=10)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return {"ok": False, "error": "站点信息格式异常"}
        raw_contacts = data.get("supportContacts")
        contacts: list[dict[str, str]] = []
        if isinstance(raw_contacts, list):
            for item in raw_contacts:
                if isinstance(item, dict) and str(item.get("value") or "").strip():
                    contacts.append(
                        {
                            "label": str(item.get("label") or "").strip(),
                            "value": str(item.get("value") or "").strip(),
                        }
                    )
        return {
            "ok": True,
            "base_url": normalize_url(data.get("baseUrl") or "", DEFAULT_API_BASE_URL),
            "notice": str(data.get("notice") or "").strip(),
            "support_guide": str(data.get("supportGuide") or "").strip(),
            "support_intro": str(data.get("supportIntro") or "").strip(),
            "support_contact": str(data.get("supportContact") or "").strip(),
            "support_contacts": contacts,
            "support_link": str(data.get("supportLink") or "").strip(),
        }
    except Exception as err:
        return {"ok": False, "error": f"拉取影芽公告失败：{err}"}
    finally:
        session.close()


def fetch_account_info(
    api_base_url: str, api_key: str, network_mode: str = "direct"
) -> dict[str, Any]:
    key = str(api_key or "").strip()
    if not key:
        return {"ok": False, "error": "请先填写影芽 API Key（sk- 开头）"}
    base = normalize_url(api_base_url, DEFAULT_API_BASE_URL)
    session = build_http_session(network_mode)
    try:
        resp = session.get(f"{base}/v1/account", headers=_auth_headers(key), timeout=12)
        if resp.status_code != 200:
            code, msg = _extract_api_error(resp)
            return {
                "ok": False,
                "status": resp.status_code,
                "code": code,
                "error": _friendly_http_error(resp.status_code, code, msg, "验证密钥"),
            }
        data = resp.json()
        if not isinstance(data, dict) or not data.get("valid"):
            return {"ok": False, "error": "账号接口返回格式异常"}
        return {"ok": True, "account": data}
    except Exception as err:
        return {"ok": False, "error": f"连接影芽网关失败：{err}"}
    finally:
        session.close()


def _fetch_permitted_model_ids(
    session: requests.Session, api_base_url: str, api_key: str
) -> list[str] | None:
    key = str(api_key or "").strip()
    if not key:
        return None
    try:
        resp = session.get(f"{api_base_url}/v1/models", headers=_auth_headers(key), timeout=12)
        if resp.status_code != 200:
            return None
        payload = resp.json()
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        ids = []
        for item in items:
            if isinstance(item, dict):
                mid = str(item.get("id") or "").strip()
                if mid:
                    ids.append(mid)
        return ids
    except Exception:
        return None


def infer_model_series(model_name: str, display_name: str = "") -> str:
    """按模型 ID / 展示名自动归类系列，用于模型下拉框 <optgroup> 分组展示。"""
    text = f"{model_name} {display_name}".lower()
    rules = (
        (("seedance", "思蛋", "doubao", "豆包", "jimeng", "即梦"), "Seedance / 思蛋系列"),
        (("sora",), "Sora 系列"),
        (("veo",), "Veo 系列"),
        (("kling", "可灵"), "可灵 Kling 系列"),
        (("wan", "万相", "万象"), "通义万相 Wan 系列"),
        (("grok", "蛤肉"), "Grok 系列"),
        (("vidu",), "Vidu 系列"),
        (("hailuo", "minimax", "海螺"), "海螺 MiniMax 系列"),
        (("runway", "gen-3", "gen-4", "gen3", "gen4"), "Runway 系列"),
        (("pixverse",), "PixVerse 系列"),
        (("luma", "ray-"), "Luma 系列"),
        (("muse",), "Muse 系列"),
    )
    for keywords, label in rules:
        if any(kw in text for kw in keywords):
            return label
    return "其他视频模型"


def _normalize_video_model(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    model_name = str(raw.get("modelName") or "").strip()
    if not model_name:
        return None
    modality = str(raw.get("modality") or "").strip().lower()
    endpoints = [str(e).strip().lower() for e in (raw.get("endpoints") or []) if str(e).strip()]
    if modality and modality != "video" and "openai-video" not in endpoints:
        return None

    display_name = str(raw.get("displayName") or model_name).strip()
    description = str(raw.get("description") or "").strip()
    try:
        sort_order = int(raw.get("sortOrder") or 0)
    except Exception:
        sort_order = 0

    raw_cat = raw.get("category") if isinstance(raw.get("category"), dict) else None
    cat_name = str(raw_cat.get("name") or "").strip() if raw_cat else ""
    try:
        cat_sort = int(raw_cat.get("sortOrder")) if (raw_cat and raw_cat.get("sortOrder") is not None) else 9999
    except Exception:
        cat_sort = 9999
    series = cat_name or infer_model_series(model_name, display_name)

    specs = raw.get("specs") if isinstance(raw.get("specs"), dict) else {}
    tiers = raw.get("tiers") if isinstance(raw.get("tiers"), list) else []

    def _dedupe_res(values: Any) -> list[str]:
        out: list[str] = []
        for v in (values or []):
            r = _canonical_resolution(v)
            if r and r not in out:
                out.append(r)
        return out

    top_resolutions = _dedupe_res(raw.get("supportedResolutions"))
    spec_resolutions = _dedupe_res(specs.get("resolutions"))
    if spec_resolutions and top_resolutions:
        spec_set = set(spec_resolutions)
        inter = [r for r in top_resolutions if r in spec_set]
        raw_resolutions = inter if inter else spec_resolutions
    elif spec_resolutions:
        raw_resolutions = spec_resolutions
    elif top_resolutions:
        raw_resolutions = top_resolutions
    else:
        raw_resolutions = []
        for tier in tiers:
            if isinstance(tier, dict):
                res = _canonical_resolution(tier.get("resolution") or tier.get("label"))
                if res and res not in raw_resolutions:
                    raw_resolutions.append(res)
    if not raw_resolutions:
        raw_resolutions = ["720P"]

    raw_default_res = _canonical_resolution(specs.get("defaultResolution"))
    if raw_default_res and raw_default_res in raw_resolutions:
        default_resolution = raw_default_res
    elif "720P" in raw_resolutions:
        default_resolution = "720P"
    else:
        default_resolution = raw_resolutions[0]

    ratios: list[str] = []
    seen_ratios: set[str] = set()
    for r in (specs.get("ratios") or []):
        clean_r = str(r).strip()
        if clean_r and clean_r.lower() not in seen_ratios:
            seen_ratios.add(clean_r.lower())
            ratios.append(clean_r)
    if not ratios:
        ratios = ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]
        seen_ratios = {r.lower() for r in ratios}
    # 服务端已提供 adaptive 或 auto 时不再重复插入 auto，避免下拉框出现双自动项
    if "auto" not in seen_ratios and "adaptive" not in seen_ratios:
        ratios = ["auto", *ratios]
        seen_ratios.add("auto")
    raw_default_ratio = str(specs.get("defaultRatio") or "16:9").strip()
    matched_def_ratio = next((r for r in ratios if r.lower() == raw_default_ratio.lower()), "")
    if matched_def_ratio:
        default_ratio = matched_def_ratio
    elif "16:9" in ratios:
        default_ratio = "16:9"
    else:
        default_ratio = ratios[0]

    duration_selection = str(specs.get("durationSelection") or "").strip().lower()
    raw_duration_values = (
        specs.get("durationValues") if isinstance(specs.get("durationValues"), list) else []
    )
    duration_values: list[int] = []
    for raw_v in raw_duration_values:
        try:
            iv = int(raw_v)
            if iv > 0 and iv not in duration_values:
                duration_values.append(iv)
        except Exception:
            continue
    duration_values.sort()

    if duration_selection == "enum" or (not duration_selection and duration_values):
        duration_selection = "enum"
        if not duration_values:
            duration_values = [5, 10]
        dur_min = duration_values[0]
        dur_max = duration_values[-1]
        dur_step = 1
        try:
            raw_default_dur = int(specs.get("defaultDuration") or 0)
        except Exception:
            raw_default_dur = 0
        if raw_default_dur in duration_values:
            default_dur = raw_default_dur
        elif raw_default_dur > 0:
            default_dur = min(duration_values, key=lambda x: (abs(x - raw_default_dur), -x))
        else:
            default_dur = duration_values[0]
    else:
        duration_selection = "range"
        try:
            dur_min = max(1, int(specs.get("durationMin") or 4))
        except Exception:
            dur_min = 4
        try:
            dur_max = max(dur_min, int(specs.get("durationMax") or 15))
        except Exception:
            dur_max = max(dur_min, 15)
        try:
            dur_step = max(1, int(specs.get("durationStep") or 1))
        except Exception:
            dur_step = 1
        valid_steps = list(range(dur_min, dur_max + 1, dur_step)) or [dur_min]
        try:
            raw_default_dur = int(specs.get("defaultDuration") or 0)
        except Exception:
            raw_default_dur = 0
        if raw_default_dur > 0:
            default_dur = (
                raw_default_dur
                if raw_default_dur in valid_steps
                else min(valid_steps, key=lambda x: (abs(x - raw_default_dur), -x))
            )
        else:
            fallback_dur = min(max(6, dur_min), dur_max)
            default_dur = min(valid_steps, key=lambda x: (abs(x - fallback_dur), -x))

    ref_limits = _normalize_reference_limits(specs)
    max_images = ref_limits["maxImages"]
    max_image_bytes = ref_limits["maxImageBytes"] or (30 * 1024 * 1024)

    raw_vga = specs.get("videoGenerateAudio") if isinstance(specs.get("videoGenerateAudio"), dict) else {}
    video_generate_audio = {
        "supported": bool(raw_vga.get("supported")),
        "default": bool(raw_vga.get("default")) if raw_vga.get("supported") else False,
    }

    model_surcharge = _normalize_ref_video_surcharge(raw.get("refVideoSurcharge"))
    allowed_res_set = set(raw_resolutions)
    clean_tiers: list[dict[str, Any]] = []
    for tier in tiers:
        if not isinstance(tier, dict):
            continue
        tier_res = _canonical_resolution(tier.get("resolution") or tier.get("label"))
        if tier_res and allowed_res_set and tier_res not in allowed_res_set:
            continue
        tier_item: dict[str, Any] = {
            "label": str(tier.get("label") or tier_res or "").strip(),
            "resolution": tier_res,
            "unit": str(tier.get("unit") or "次").strip(),
            "price": tier.get("price"),
            "priceText": str(tier.get("priceText") or "").strip(),
        }
        tier_surcharge = _normalize_ref_video_surcharge(tier.get("refVideoSurcharge"))
        if tier_surcharge:
            tier_item["refVideoSurcharge"] = tier_surcharge
        clean_tiers.append(tier_item)

    enable_groups = [str(g).strip() for g in (raw.get("enableGroups") or []) if str(g).strip()]
    if not enable_groups:
        enable_groups = ["default"]

    normalized_model: dict[str, Any] = {
        "modelName": model_name,
        "displayName": display_name,
        "description": description,
        "sortOrder": sort_order,
        "categorySortOrder": cat_sort,
        "series": series,
        "exclusive": bool(raw.get("exclusive")),
        "priceText": str(raw.get("priceText") or "").strip(),
        "enableGroups": enable_groups,
        "supportedResolutions": raw_resolutions,
        "tiers": clean_tiers,
        "specs": {
            "ratios": ratios,
            "defaultRatio": default_ratio,
            "resolutions": raw_resolutions,
            "defaultResolution": default_resolution,
            "videoGenerateAudio": video_generate_audio,
            "durationSelection": duration_selection,
            "durationMin": dur_min,
            "durationMax": dur_max,
            "durationStep": dur_step,
            "durationValues": duration_values,
            "defaultDuration": default_dur,
            "minImages": ref_limits["minImages"],
            "maxImages": max_images if max_images is not None else 9,
            "maxImageBytes": max_image_bytes,
            "maxVideos": ref_limits["maxVideos"],
            "maxVideoBytes": ref_limits["maxVideoBytes"],
            "maxAudios": ref_limits["maxAudios"],
            "maxAudioBytes": ref_limits["maxAudioBytes"],
            "promptMaxChars": ref_limits["promptMaxChars"],
            "referenceLimits": ref_limits,
            "operations": [str(op) for op in (specs.get("operations") or [])],
        },
    }
    if model_surcharge:
        normalized_model["refVideoSurcharge"] = model_surcharge
    return normalized_model


def _fetch_pricing_payload(
    session: requests.Session, api_base_url: str, site_url: str, api_key: str
) -> tuple[list[Any], list[Any], str]:
    """
    拉取影芽定价目录：
    1. 优先请求网关 GET /v1/pricing（填了 API Key 时带鉴权自动返回专属分组模型；若 Key 无效被 401/403 则自动匿名重试公开目录）；
    2. 网关不可用时自动回退主站 GET /api/newapi/pricing。
    """
    key = str(api_key or "").strip()
    gateway_url = f"{api_base_url}/v1/pricing"
    last_err: Exception | None = None

    attempts: list[dict[str, str]] = [_auth_headers(key), {}] if key else [{}]
    for idx, hdrs in enumerate(attempts):
        try:
            resp = session.get(gateway_url, headers=hdrs, timeout=15)
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    return (
                        payload.get("data") or [],
                        payload.get("groups") if isinstance(payload.get("groups"), list) else [],
                        "gateway",
                    )
            if resp.status_code in (401, 403) and idx == 0 and len(attempts) > 1:
                continue
            break
        except Exception as err:
            last_err = err
            break

    try:
        resp = session.get(f"{site_url}/api/newapi/pricing", timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise Exception("影芽定价接口返回格式异常")
        return (
            data.get("models") if isinstance(data.get("models"), list) else [],
            data.get("groups") if isinstance(data.get("groups"), list) else [],
            "site",
        )
    except Exception as err:
        raise Exception(str(err or last_err or "影芽定价目录拉取失败")) from err


def fetch_catalog(
    site_url: str = DEFAULT_SITE_URL,
    api_base_url: str = DEFAULT_API_BASE_URL,
    api_key: str = "",
    network_mode: str = "direct",
    persist: bool = True,
) -> dict[str, Any]:
    """从影芽实时同步视频模型目录（含专属分组）、阶梯积分价、参考视频加收与完整规格，并按需叠加密钥账号信息。"""
    site = normalize_url(site_url, DEFAULT_SITE_URL)
    base = normalize_url(api_base_url, DEFAULT_API_BASE_URL)
    session = build_http_session(network_mode)
    try:
        raw_models, raw_groups, catalog_source = _fetch_pricing_payload(
            session, base, site, api_key
        )
        models: list[dict[str, Any]] = []
        for item in raw_models:
            norm = _normalize_video_model(item)
            if norm:
                models.append(norm)

        # 若服务端带排序权重则按权重稳定排序；否则保持服务端返回顺序
        if any(m.get("categorySortOrder", 9999) != 9999 or m.get("sortOrder", 0) != 0 for m in models):
            models.sort(key=lambda m: (int(m.get("categorySortOrder", 9999)), int(m.get("sortOrder", 0))))

        group_map: dict[str, dict[str, Any]] = {}
        group_order: list[str] = []
        for grp in raw_groups:
            if not isinstance(grp, dict):
                continue
            gid = str(grp.get("id") or "").strip()
            if not gid or gid in group_map:
                continue
            try:
                ratio = float(grp.get("ratio") if grp.get("ratio") is not None else 1.0)
            except Exception:
                ratio = 1.0
            label = str(grp.get("label") or ("默认分组" if gid == "default" else gid)).strip()
            group_map[gid] = {
                "id": gid,
                "label": label,
                "ratio": ratio,
                "isDefault": bool(grp.get("isDefault") or gid == "default"),
                "exclusive": bool(grp.get("exclusive")),
                "modelCount": 0,
            }
            group_order.append(gid)

        # 统计每个分组下的视频模型数量，并补齐模型引用但未在 groups 列表显式声明的分组
        for m in models:
            for gid in m.get("enableGroups") or ["default"]:
                if gid not in group_map:
                    group_map[gid] = {
                        "id": gid,
                        "label": "默认分组" if gid == "default" else gid,
                        "ratio": 1.0,
                        "isDefault": gid == "default",
                        "exclusive": bool(m.get("exclusive")),
                        "modelCount": 0,
                    }
                    group_order.append(gid)
                group_map[gid]["modelCount"] += 1

        # 仅保留包含视频模型的分组，过滤 deepseek / gpt-image 等纯文本或纯图片空分组
        groups = [group_map[gid] for gid in group_order if group_map[gid]["modelCount"] > 0]
        if not groups and group_order:
            groups = [group_map[gid] for gid in group_order if group_map[gid]["isDefault"]][:1] or [
                group_map[group_order[0]]
            ]
        group_ratios: dict[str, float] = {g["id"]: float(g["ratio"]) for g in groups}

        account = None
        account_error = ""
        permitted_ids: list[str] | None = None
        if str(api_key or "").strip():
            acct_res = fetch_account_info(base, api_key, network_mode)
            if acct_res.get("ok"):
                account = acct_res.get("account")
            else:
                account_error = str(acct_res.get("error") or "")
            permitted_ids = _fetch_permitted_model_ids(session, base, api_key)

        # 保留全部分组的视频模型用于浏览与切换分组，同时用 permitted 标记当前 API Key 是否有权调用
        permitted_set = set(permitted_ids) if permitted_ids else None
        for m in models:
            m["permitted"] = (m["modelName"] in permitted_set) if permitted_set is not None else None

        catalog = {
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": catalog_source,
            "site_url": site,
            "api_base_url": base,
            "models": models,
            "groups": groups,
            "group_ratios": group_ratios,
            "permitted_model_ids": permitted_ids if permitted_ids is not None else [],
            "site_info": {},
        }
        if persist:
            save_params(
                {
                    "cached_catalog": catalog,
                    "cached_catalog_at": catalog["fetched_at"],
                }
            )
        log(f"已同步影芽模型目录（{catalog_source}）：共 {len(models)} 个视频模型，{len(groups)} 个可用分组")
        return {
            "ok": True,
            "catalog": catalog,
            "account": account,
            "account_error": account_error,
        }
    except Exception as err:
        log(f"同步影芽模型目录失败：{err}", "WARNING")
        return {"ok": False, "error": f"同步影芽模型目录失败：{err}"}
    finally:
        session.close()


def test_connection(
    api_base_url: str, api_key: str, network_mode: str = "direct"
) -> dict[str, Any]:
    """测试连接并返回账号可用积分、分组与模型数。"""
    key = str(api_key or "").strip()
    if not key:
        return {"ok": False, "error": "请先填写影芽 API Key（sk- 开头）"}
    base = normalize_url(api_base_url, DEFAULT_API_BASE_URL)
    acct_res = fetch_account_info(base, key, network_mode)
    if not acct_res.get("ok"):
        return acct_res

    account = acct_res["account"]
    session = build_http_session(network_mode)
    try:
        model_ids = _fetch_permitted_model_ids(session, base, key) or []
    finally:
        session.close()

    credits_text = _format_credits(account.get("credits", 0))
    raw_group = str(account.get("group") or "").strip()
    parsed_groups = parse_user_groups(account.get("user_groups") or raw_group)
    if raw_group.lower() == "auto":
        group_name = "auto（自动）"
    elif parsed_groups:
        group_name = " / ".join(parsed_groups)
    else:
        group_name = raw_group or "default"
    token_name = str(account.get("token_name") or "").strip()
    has_credits = bool(account.get("has_credits", False))

    parts = [f"连接成功 · 可用积分 {credits_text}", f"分组 {group_name}"]
    if token_name:
        parts.append(f"密钥「{token_name}」")
    if model_ids:
        parts.append(f"可调用 {len(model_ids)} 个模型")
    if not has_credits:
        parts.append("（当前积分为 0，请前往钱包充值）")

    summary = " · ".join(parts)
    log(summary)
    return {
        "ok": True,
        "message": summary,
        "account": account,
        "model_count": len(model_ids),
        "model_ids": model_ids,
    }


def upload_asset(
    session: requests.Session,
    api_base_url: str,
    api_key: str,
    file_bytes: bytes,
    content_type: str,
    filename: str,
) -> str:
    """上传本地参考素材到影芽 POST /v1/assets，返回 2 小时有效公网签名 URL。"""
    url = f"{api_base_url}/v1/assets"
    headers = _auth_headers(api_key)
    last_err: Exception | None = None

    for attempt in range(1, 3):
        check_stop("上传参考素材")
        try:
            resp = session.post(
                url,
                headers=headers,
                files={"file": (filename, file_bytes, content_type)},
                timeout=(15, 180),
            )
            if resp.status_code != 200:
                code, msg = _extract_api_error(resp)
                err_text = _friendly_http_error(resp.status_code, code, msg, "上传参考素材")
                if resp.status_code >= 500 and attempt < 2:
                    log(f"上传参考素材临时失败，准备重试 ({filename}): {err_text}", "WARNING")
                    time.sleep(2)
                    continue
                raise Exception(f"PLUGIN_ERROR:::{err_text}")
            data = resp.json()
            asset_url = str((data or {}).get("url") or "").strip()
            if not asset_url:
                raise Exception("PLUGIN_ERROR:::素材上传成功但未返回公网地址")
            log(f"参考素材上传成功：{filename} ({len(file_bytes) / 1024:.1f} KB)")
            return asset_url
        except requests.RequestException as err:
            last_err = err
            if attempt < 2:
                log(f"上传参考素材网络波动，正在重试 ({filename}): {err}", "WARNING")
                time.sleep(2)
                continue
            raise Exception(f"PLUGIN_ERROR:::上传参考素材网络失败（{filename}）：{err}") from err

    raise Exception(f"PLUGIN_ERROR:::上传参考素材失败：{last_err}")


def create_video_task(
    session: requests.Session,
    api_base_url: str,
    api_key: str,
    payload: dict[str, Any],
    idempotency_key: str,
) -> str:
    """调用影芽 POST /v1/videos 创建异步视频任务。"""
    headers = {
        **_auth_headers(api_key),
        "Content-Type": "application/json",
        "Idempotency-Key": idempotency_key,
    }
    resp = session.post(
        f"{api_base_url}/v1/videos",
        headers=headers,
        json=payload,
        timeout=(15, 90),
    )
    if resp.status_code not in (200, 201, 202):
        code, msg = _extract_api_error(resp)
        raise Exception(f"PLUGIN_ERROR:::{_friendly_http_error(resp.status_code, code, msg, '提交视频任务')}")

    body = resp.json()
    task_id = ""
    if isinstance(body, dict):
        task_id = str(body.get("id") or body.get("task_id") or "").strip()
        if not task_id and isinstance(body.get("data"), dict):
            task_id = str(body["data"].get("id") or body["data"].get("task_id") or "").strip()
    if not task_id:
        raise Exception("PLUGIN_ERROR:::影芽未返回任务 ID，请稍后在任务日志核查")
    return task_id


def _extract_poll_fields(body: dict[str, Any]) -> tuple[str, int | None, str, str]:
    """从 GET /v1/videos/{id} 响应中解析 (status, progress, video_url, error_message)。"""
    source = body
    if isinstance(body.get("data"), dict) and not body.get("status"):
        source = body["data"]

    status = str(source.get("status") or "").strip().lower()
    raw_progress = source.get("progress")
    progress: int | None = None
    if raw_progress is not None:
        if isinstance(raw_progress, (int, float)):
            progress = max(0, min(100, int(raw_progress)))
        elif isinstance(raw_progress, str):
            m = re.search(r"(\d+)", raw_progress)
            if m:
                progress = max(0, min(100, int(m.group(1))))

    video_url = ""
    for key in ("content_url", "download_url", "video_url", "url"):
        val = source.get(key)
        if isinstance(val, str) and val.strip().startswith(("http://", "https://")):
            video_url = val.strip()
            break
    if not video_url and isinstance(source.get("output"), dict):
        for key in ("url", "video_url", "content_url"):
            val = source["output"].get(key)
            if isinstance(val, str) and val.strip().startswith(("http://", "https://")):
                video_url = val.strip()
                break

    error_msg = ""
    err_obj = source.get("error")
    if isinstance(err_obj, dict):
        error_msg = str(err_obj.get("message") or err_obj.get("code") or "").strip()
    elif isinstance(err_obj, str):
        error_msg = err_obj.strip()
    if not error_msg:
        error_msg = str(source.get("fail_reason") or source.get("message") or "").strip()

    return status, progress, video_url, redact_secrets(error_msg)


def query_video_task_once(
    session: requests.Session, api_base_url: str, api_key: str, task_id: str
) -> dict[str, Any]:
    resp = session.get(
        f"{api_base_url}/v1/videos/{task_id}",
        headers=_auth_headers(api_key),
        timeout=(15, 30),
    )
    if resp.status_code != 200:
        code, msg = _extract_api_error(resp)
        return {
            "ok": False,
            "http_status": resp.status_code,
            "transient": resp.status_code in (429, 500, 502, 503, 504),
            "error": _friendly_http_error(resp.status_code, code, msg, "查询任务状态"),
        }
    body = resp.json()
    if not isinstance(body, dict):
        return {"ok": False, "transient": True, "error": "任务状态响应格式异常"}
    status, progress, video_url, error_msg = _extract_poll_fields(body)
    return {
        "ok": True,
        "status": status,
        "progress": progress,
        "video_url": video_url,
        "error": error_msg,
        "raw": body,
    }


def poll_video_task(
    session: requests.Session,
    api_base_url: str,
    api_key: str,
    task_id: str,
    timeout_seconds: int = 900,
    poll_interval: int = 5,
    max_attempts: int = 180,
    progress_cb: Callable[[str, int | None], None] | None = None,
) -> dict[str, Any]:
    """弹性轮询 GET /v1/videos/{id}，容忍偶发 SSL/5xx 抖动，实时推送进度。"""
    started = time.monotonic()
    deadline = started + max(60, int(timeout_seconds or 900))
    base_interval = max(2, min(int(poll_interval or 5), 30))
    limit_attempts = max(10, int(max_attempts or 180))
    transient_failures = 0

    for attempt in range(1, limit_attempts + 1):
        check_stop("轮询视频进度")
        if time.monotonic() > deadline:
            raise Exception(
                f"PLUGIN_ERROR:::视频生成等待超时（任务 ID：{task_id}），可稍后在「任务日志」点刷新并直接补下成品（不重复扣积分）"
            )

        try:
            res = query_video_task_once(session, api_base_url, api_key, task_id)
        except requests.RequestException as err:
            transient_failures += 1
            log(f"查询任务 {task_id} 网络抖动 ({transient_failures}/6): {err}", "WARNING")
            if transient_failures >= 6:
                raise Exception(
                    f"PLUGIN_ERROR:::连续 6 次查询任务状态网络异常（任务 ID：{task_id}），请检查网络后在「任务日志」拉取成品"
                ) from err
            time.sleep(base_interval)
            continue

        if not res.get("ok"):
            if res.get("transient"):
                transient_failures += 1
                log(
                    f"查询任务 {task_id} 遇临时状态 ({transient_failures}/6): {res.get('error')}",
                    "WARNING",
                )
                if transient_failures >= 6:
                    raise Exception(
                        f"PLUGIN_ERROR:::查询任务多次超时或服务繁忙（任务 ID：{task_id}），请稍后在「任务日志」补下"
                    )
                time.sleep(base_interval)
                continue
            raise Exception(f"PLUGIN_ERROR:::{res.get('error') or '查询任务失败'}")

        transient_failures = 0
        status = str(res.get("status") or "")
        progress = res.get("progress")
        video_url = str(res.get("video_url") or "")
        err_msg = str(res.get("error") or "")

        if status in ("completed", "succeeded", "success"):
            if progress_cb:
                try:
                    progress_cb("生成完成，准备下载", 95)
                except Exception:
                    pass
            return {
                "status": "completed",
                "video_url": video_url,
                "raw": res.get("raw") or {},
            }

        if status in ("failed", "error", "cancelled", "canceled"):
            detail = err_msg or "上游生成失败（本次未扣积分）"
            raise Exception(f"PLUGIN_ERROR:::视频生成失败：{detail}")

        elapsed = time.monotonic() - started
        display_pct = progress if progress is not None else min(90, 18 + int(elapsed / 3.5))
        stage_label = "排队中" if status in ("queued", "pending", "submitted") else "生成中"
        if progress_cb:
            try:
                progress_cb(stage_label, display_pct)
            except Exception:
                pass
        if attempt == 1 or attempt % 4 == 0:
            log(f"任务 {task_id} {stage_label}（进度 {display_pct}%，已耗时 {int(elapsed)}s）")

        wait_sec = base_interval if elapsed < 180 else max(base_interval, 8)
        for _ in range(wait_sec):
            check_stop("等待下次轮询")
            time.sleep(1)

    raise Exception(
        f"PLUGIN_ERROR:::达到最大轮询次数（任务 ID：{task_id}），请稍后在「任务日志」查询并补下成品"
    )


def _stream_to_file(
    session: requests.Session,
    url: str,
    dest_path: Path,
    headers: dict[str, str] | None = None,
) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    try:
        with session.get(url, headers=headers or {}, stream=True, timeout=(20, 300)) as resp:
            if resp.status_code != 200:
                raise Exception(f"HTTP {resp.status_code}")
            ctype = str(resp.headers.get("content-type") or "").lower()
            if "application/json" in ctype or "text/html" in ctype:
                snippet = resp.text[:200]
                raise Exception(f"返回非视频内容 ({ctype}): {snippet}")
            total_bytes = 0
            with open(tmp_path, "wb") as fp:
                for chunk in resp.iter_content(chunk_size=128 * 1024):
                    if chunk:
                        check_stop("下载视频成品")
                        fp.write(chunk)
                        total_bytes += len(chunk)
            if total_bytes < 1024:
                raise Exception(f"下载文件异常过小 ({total_bytes} bytes)")
        os.replace(tmp_path, dest_path)
        return dest_path
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise


def download_video_file(
    session: requests.Session,
    api_base_url: str,
    api_key: str,
    task_id: str,
    video_url: str,
    dest_path: Path,
) -> Path:
    """优先直下 content_url/download_url（不向外链泄露 Key），失败自动回退 /v1/videos/{id}/content。"""
    errors: list[str] = []
    if video_url and video_url.startswith(("http://", "https://")):
        for attempt in range(1, 3):
            try:
                path = _stream_to_file(session, video_url, dest_path, headers={})
                log(f"视频直下成功：{path.name}")
                return path
            except Exception as err:
                errors.append(f"直下第{attempt}次失败: {err}")
                log(f"视频直下失败（第 {attempt} 次），准备回退：{err}", "WARNING")
                if attempt == 1:
                    time.sleep(1.5)

    if task_id and api_key:
        fallback_url = f"{api_base_url}/v1/videos/{task_id}/content"
        try:
            path = _stream_to_file(
                session,
                fallback_url,
                dest_path,
                headers=_auth_headers(api_key),
            )
            log(f"通过影芽 /content 回退下载成功：{path.name}")
            return path
        except Exception as err:
            errors.append(f"影芽回退下载失败: {err}")

    raise Exception("; ".join(errors) or "未获取到有效视频下载地址")


def _allowed_duration_values(model_spec: dict[str, Any]) -> list[int]:
    dur_selection = str(model_spec.get("durationSelection") or "").strip().lower()
    raw_vals = (
        model_spec.get("durationValues") if isinstance(model_spec.get("durationValues"), list) else []
    )
    enum_vals: list[int] = []
    for raw_v in raw_vals:
        try:
            iv = int(raw_v)
            if iv > 0 and iv not in enum_vals:
                enum_vals.append(iv)
        except Exception:
            continue
    enum_vals.sort()
    if dur_selection == "enum" or (not dur_selection and enum_vals):
        return enum_vals or [5, 10]
    try:
        dur_min = max(1, int(model_spec.get("durationMin") or 4))
    except Exception:
        dur_min = 4
    try:
        dur_max = max(dur_min, int(model_spec.get("durationMax") or 15))
    except Exception:
        dur_max = max(dur_min, 15)
    try:
        dur_step = max(1, int(model_spec.get("durationStep") or 1))
    except Exception:
        dur_step = 1
    return list(range(dur_min, dur_max + 1, dur_step)) or [dur_min]


def _snap_duration(target: int, allowed: list[int]) -> int:
    if target in allowed:
        return target
    return min(allowed, key=lambda x: (abs(x - target), -x))


def _resolve_duration_seconds(
    raw_duration: Any, context: dict[str, Any], model_spec: dict[str, Any]
) -> int:
    allowed = _allowed_duration_values(model_spec)
    try:
        raw_default = int(model_spec.get("defaultDuration") or 0)
    except Exception:
        raw_default = 0
    if raw_default > 0:
        default_dur = _snap_duration(raw_default, allowed)
    else:
        default_dur = _snap_duration(6, allowed)

    text = str(raw_duration or "").strip().lower()
    if text == "":
        return default_dur
    if text in ("auto", "跟随分镜", "跟随分镜时长"):
        cand = context.get("scene_duration") or context.get("audio_duration")
        try:
            if cand is not None and float(cand) > 0:
                return _snap_duration(int(round(float(cand))), allowed)
        except Exception:
            pass
        return default_dur

    m = re.search(r"(\d+)", text)
    if m:
        return _snap_duration(int(m.group(1)), allowed)
    return default_dur


def _find_cached_model_meta(params: dict[str, Any], model_name: str) -> dict[str, Any]:
    cached = params.get("cached_catalog")
    if isinstance(cached, dict):
        for item in cached.get("models") or []:
            if isinstance(item, dict) and str(item.get("modelName") or "") == model_name:
                return item
    return {}


def _resolve_model_tier_surcharge(
    model_meta: dict[str, Any], resolution: str
) -> dict[str, Any] | None:
    target = _canonical_resolution(resolution)
    for tier in model_meta.get("tiers") or []:
        if not isinstance(tier, dict):
            continue
        tier_res = _canonical_resolution(tier.get("resolution") or tier.get("label"))
        if tier_res == target and isinstance(tier.get("refVideoSurcharge"), dict):
            return tier["refVideoSurcharge"]
    if isinstance(model_meta.get("refVideoSurcharge"), dict):
        return model_meta["refVideoSurcharge"]
    return None


def _format_bytes_mb(byte_count: int) -> str:
    if byte_count < 1024 * 1024:
        kb = max(0.1, byte_count / 1024.0)
        return f"{int(round(kb))}KB" if abs(kb - round(kb)) < 0.05 else f"{kb:.1f}KB"
    mb = byte_count / (1024.0 * 1024.0)
    if abs(mb - round(mb)) < 0.05:
        return f"{int(round(mb))}MB"
    return f"{mb:.1f}MB"


def validate_generation_inputs(
    prompt: str,
    materials: list[tuple[str, str]],
    model_meta: dict[str, Any],
    resolved_mode: str = "auto",
) -> None:
    """
    上传素材与提交任务前，按服务端下发的 specs.referenceLimits 做严格本地前置校验：
    遇到当前模型不支持的模态（如 maxVideos == 0）或超限，直接抛 PLUGIN_ERROR 阻断，
    防止静默丢素材或白传大文件到 OSS 后才被网关拒单。
    """
    if not isinstance(model_meta, dict) or not model_meta:
        return
    specs = model_meta.get("specs") if isinstance(model_meta.get("specs"), dict) else {}
    raw_rl = specs.get("referenceLimits")
    limits = raw_rl if isinstance(raw_rl, dict) else _normalize_reference_limits(specs)
    model_display = str(model_meta.get("displayName") or model_meta.get("modelName") or "当前模型")

    prompt_max = _pos_int_or_none(limits.get("promptMaxChars"))
    if prompt_max and len(prompt) > prompt_max:
        raise Exception(
            f"PLUGIN_ERROR:::提示词长度（{len(prompt)} 字）超过模型「{model_display}」上限（最多 {prompt_max} 字），请精简后重试"
        )

    images = [p for kind, p in materials if kind == "image"]
    videos = [p for kind, p in materials if kind == "video"]
    audios = [p for kind, p in materials if kind == "audio"]

    min_images = _pos_int_or_none(limits.get("minImages")) or 0
    if min_images > 0 and len(images) < min_images:
        raise Exception(
            f"PLUGIN_ERROR:::模型「{model_display}」至少需要 {min_images} 张参考图片，当前仅有 {len(images)} 张，请补充参考图或更换支持文生视频的模型"
        )

    max_images = _non_neg_int_or_none(limits.get("maxImages"))
    if max_images is not None:
        if max_images == 0 and len(images) > 0:
            raise Exception(
                f"PLUGIN_ERROR:::模型「{model_display}」不支持参考图片（当前传入 {len(images)} 张），请更换模型或将生成模式切换为「文生视频」"
            )
        if max_images > 0 and len(images) > max_images:
            raise Exception(
                f"PLUGIN_ERROR:::模型「{model_display}」最多支持 {max_images} 张参考图片，当前已传入 {len(images)} 张，请减少素材或更换模型"
            )

    max_videos = _non_neg_int_or_none(limits.get("maxVideos"))
    if max_videos is not None:
        if max_videos == 0 and len(videos) > 0:
            raise Exception(
                f"PLUGIN_ERROR:::模型「{model_display}」不支持参考视频（当前传入 {len(videos)} 个），请更换支持参考视频的模型，或将生成模式切换为首帧/首尾帧/文生视频"
            )
        if max_videos > 0 and len(videos) > max_videos:
            raise Exception(
                f"PLUGIN_ERROR:::模型「{model_display}」最多支持 {max_videos} 个参考视频，当前已传入 {len(videos)} 个，请减少参考视频后重试"
            )

    max_audios = _non_neg_int_or_none(limits.get("maxAudios"))
    if max_audios is not None:
        if max_audios == 0 and len(audios) > 0:
            raise Exception(
                f"PLUGIN_ERROR:::模型「{model_display}」不支持参考音频（当前传入 {len(audios)} 个），请更换支持参考音频的模型，或移除参考音频后重试"
            )
        if max_audios > 0 and len(audios) > max_audios:
            raise Exception(
                f"PLUGIN_ERROR:::模型「{model_display}」最多支持 {max_audios} 个参考音频，当前已传入 {len(audios)} 个，请减少参考音频后重试"
            )

    max_video_bytes = _pos_int_or_none(limits.get("maxVideoBytes"))
    if max_video_bytes:
        for path in videos:
            if not is_http_url(path) and Path(path).is_file():
                fsize = Path(path).stat().st_size
                if fsize > max_video_bytes:
                    raise Exception(
                        f"PLUGIN_ERROR:::参考视频 {Path(path).name}（{_format_bytes_mb(fsize)}）超过模型「{model_display}」单文件上限（最大 {_format_bytes_mb(max_video_bytes)}）"
                    )

    max_audio_bytes = _pos_int_or_none(limits.get("maxAudioBytes"))
    if max_audio_bytes:
        for path in audios:
            if not is_http_url(path) and Path(path).is_file():
                fsize = Path(path).stat().st_size
                if fsize > max_audio_bytes:
                    raise Exception(
                        f"PLUGIN_ERROR:::参考音频 {Path(path).name}（{_format_bytes_mb(fsize)}）超过模型「{model_display}」单文件上限（最大 {_format_bytes_mb(max_audio_bytes)}）"
                    )


def run_video_generation(context: dict[str, Any]) -> list[str]:
    """字字动画 generate(context) 完整执行管线。"""
    params = get_params()
    if isinstance(context.get("plugin_params"), dict):
        params.update(context["plugin_params"])

    api_key = str(params.get("api_key") or "").strip()
    if not api_key:
        raise Exception("PLUGIN_ERROR:::请先在插件面板填写影芽 API Key（sk- 开头）")

    api_base_url = normalize_url(params.get("base_url", ""), DEFAULT_API_BASE_URL)
    site_url = normalize_url(params.get("site_url", ""), DEFAULT_SITE_URL)
    network_mode = str(params.get("network_mode") or "direct")
    progress_cb = context.get("progress_callback")

    prompt = str(context.get("prompt") or "").strip()
    if not prompt:
        raise Exception("PLUGIN_ERROR:::分镜提示词为空，无法生成视频")

    model_name = str(params.get("model") or "").strip()
    model_meta = _find_cached_model_meta(params, model_name) if model_name else {}
    if not model_name or not model_meta:
        # 自动拉一次最新目录获取新上架模型规格，或为新手自动选择默认视频模型
        refreshed = fetch_catalog(site_url, api_base_url, api_key, network_mode, persist=True)
        models = (refreshed.get("catalog") or {}).get("models") or []
        if not model_name:
            if not models:
                raise Exception("PLUGIN_ERROR:::未选择模型且无法获取影芽在售视频模型，请点击「刷新模型」")
            model_meta = models[0]
            model_name = str(model_meta.get("modelName") or "")
        elif models:
            for item in models:
                if str(item.get("modelName") or "") == model_name:
                    model_meta = item
                    break

    model_display = str(model_meta.get("displayName") or model_name)
    specs = model_meta.get("specs") if isinstance(model_meta.get("specs"), dict) else {}
    supported_resolutions = [
        _canonical_resolution(r)
        for r in (model_meta.get("supportedResolutions") or specs.get("resolutions") or [])
        if str(r).strip()
    ]

    resolution = _canonical_resolution(params.get("resolution"))
    if supported_resolutions and resolution not in supported_resolutions:
        def_res = _canonical_resolution(specs.get("defaultResolution"))
        if def_res and def_res in supported_resolutions:
            resolution = def_res
        elif "720P" in supported_resolutions:
            resolution = "720P"
        else:
            resolution = supported_resolutions[0]
    if not resolution:
        resolution = _canonical_resolution(specs.get("defaultResolution")) or "720P"

    ratio = str(params.get("aspect_ratio") or specs.get("defaultRatio") or "16:9").strip()
    seconds = _resolve_duration_seconds(params.get("duration"), context, specs)
    requested_mode = str(params.get("generation_mode") or "auto")
    resolved_mode, materials = collect_materials_for_mode(context, requested_mode)

    if requested_mode in ("first_frame", "frames2video") and not materials:
        log(f"所选模式「{GENERATION_MODE_LABELS.get(requested_mode, requested_mode)}」未检测到参考图，自动降级为文生视频", "WARNING")
        resolved_mode = "text2video"

    # 上传前严格校验当前模型支持的参考模态、数量、文件大小与提示词长度（直接报错提醒）
    try:
        validate_generation_inputs(prompt, materials, model_meta, resolved_mode)
    except Exception as val_err:
        log(str(val_err).replace("PLUGIN_ERROR:::", "").strip(), "ERROR")
        raise

    vga = specs.get("videoGenerateAudio") if isinstance(specs.get("videoGenerateAudio"), dict) else {}
    audio_supported = bool(vga.get("supported"))
    generate_audio_val: bool | None = None
    if audio_supported:
        explicit_audio = _parse_bool_or_none(params.get("generate_audio"))
        generate_audio_val = explicit_audio if explicit_audio is not None else bool(vga.get("default"))

    ref_video_count = sum(1 for kind, _ in materials if kind == "video")
    if ref_video_count > 0:
        tier_surcharge = _resolve_model_tier_surcharge(model_meta, resolution)
        if tier_surcharge:
            summary = str(tier_surcharge.get("summary") or "").strip()
            if not summary:
                sparts: list[str] = []
                if tier_surcharge.get("perSecond"):
                    sparts.append(f"+{_format_credits(tier_surcharge['perSecond'])} 积分/秒")
                if tier_surcharge.get("perVideo"):
                    sparts.append(f"+{_format_credits(tier_surcharge['perVideo'])} 积分/个")
                if tier_surcharge.get("perCall"):
                    sparts.append(f"+{_format_credits(tier_surcharge['perCall'])} 积分/次")
                summary = "参考视频 " + " ".join(sparts)
            log(f"提示：本次含 {ref_video_count} 个参考视频，{resolution} 档将触发额外加收（{summary}）")

    output_path = build_output_video_path(context)
    mode_label = GENERATION_MODE_LABELS.get(resolved_mode, resolved_mode)

    if progress_cb:
        try:
            progress_cb("准备提交任务", 2)
        except Exception:
            pass

    log_id = insert_task_log(
        {
            "status": "running",
            "model_name": model_name,
            "model_display": model_display,
            "resolution": resolution,
            "aspect_ratio": ratio,
            "duration": str(seconds),
            "generation_mode": mode_label,
            "prompt": prompt,
            "output_dir": str(output_path.parent),
            "base_url": api_base_url,
            "metadata": {
                "requested_mode": requested_mode,
                "resolved_mode": resolved_mode,
                "material_count": len(materials),
                "target_filename": output_path.name,
                **({"generate_audio": generate_audio_val} if generate_audio_val is not None else {}),
            },
        }
    )

    session = build_http_session(network_mode)
    task_id = ""
    try:
        ref_limits = specs.get("referenceLimits") if isinstance(specs.get("referenceLimits"), dict) else {}
        max_img_bytes = int(ref_limits.get("maxImageBytes") or specs.get("maxImageBytes") or (12 * 1024 * 1024))
        max_bytes_by_type: dict[str, int] = {}
        if ref_limits.get("maxImageBytes"):
            max_bytes_by_type["image"] = int(ref_limits["maxImageBytes"])
        elif specs.get("maxImageBytes"):
            max_bytes_by_type["image"] = int(specs["maxImageBytes"])
        if ref_limits.get("maxVideoBytes"):
            max_bytes_by_type["video"] = int(ref_limits["maxVideoBytes"])
        if ref_limits.get("maxAudioBytes"):
            max_bytes_by_type["audio"] = int(ref_limits["maxAudioBytes"])

        files_payload = resolve_materials_to_urls(
            materials,
            uploader=lambda data, ctype, fname: upload_asset(
                session, api_base_url, api_key, data, ctype, fname
            ),
            max_image_bytes=min(max_img_bytes, 12 * 1024 * 1024),
            progress_cb=progress_cb,
            max_bytes_by_type=max_bytes_by_type,
        )

        payload: dict[str, Any] = {
            "model": model_name,
            "prompt": prompt,
            "seconds": seconds,
            "ratio": ratio,
            "resolution": resolution,
        }
        if generate_audio_val is not None:
            payload["generate_audio"] = generate_audio_val
        if files_payload:
            payload["files"] = files_payload

        idempotency_key = f"yy-zizi-{uuid.uuid4().hex}"
        if progress_cb:
            try:
                progress_cb("正在提交影芽任务", 16)
            except Exception:
                pass

        audio_log = f" | 音频={'开' if generate_audio_val else '关'}" if generate_audio_val is not None else ""
        log(
            f"提交视频任务：模型={model_display}({model_name}) | {resolution} | {ratio} | {seconds}s{audio_log} | 模式={mode_label} | 素材={len(files_payload)}"
        )
        task_id = create_video_task(session, api_base_url, api_key, payload, idempotency_key)
        update_task_log(
            log_id,
            {
                "api_task_id": task_id,
                "metadata": {
                    "requested_mode": requested_mode,
                    "resolved_mode": resolved_mode,
                    "material_count": len(files_payload),
                    "target_filename": output_path.name,
                    "idempotency_key": idempotency_key,
                },
            },
        )
        log(f"影芽任务已入队：{task_id}")

        poll_res = poll_video_task(
            session,
            api_base_url,
            api_key,
            task_id,
            timeout_seconds=int(params.get("timeout") or 900),
            poll_interval=int(params.get("poll_interval") or 5),
            max_attempts=int(params.get("max_poll_attempts") or 180),
            progress_cb=progress_cb,
        )
        video_url = str(poll_res.get("video_url") or "")
        update_task_log(log_id, {"video_url": video_url})

        if progress_cb:
            try:
                progress_cb("正在下载成品视频", 96)
            except Exception:
                pass

        try:
            saved_path = download_video_file(
                session, api_base_url, api_key, task_id, video_url, output_path
            )
        except Exception as dl_err:
            update_task_log(
                log_id,
                {
                    "status": "download_failed",
                    "video_url": video_url,
                    "error": f"成品下载失败：{dl_err}",
                },
            )
            raise Exception(
                f"PLUGIN_ERROR:::视频已生成完成但本地下载失败（任务 ID：{task_id}），请打开「任务日志」一键补下，无需重新扣积分：{dl_err}"
            ) from dl_err

        update_task_log(
            log_id,
            {
                "status": "success",
                "completed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "video_url": video_url,
                "local_path": str(saved_path),
                "error": "",
            },
        )
        if progress_cb:
            try:
                progress_cb("生成完成", 100)
            except Exception:
                pass
        log(f"视频生成并入库完成：{saved_path}")
        return [str(saved_path)]
    except Exception as err:
        err_str = str(err).replace("PLUGIN_ERROR:::", "").strip()
        if "download_failed" not in err_str:
            # 下载失败已在上面标为 download_failed；其余按是否已产生 task_id 更新状态
            existing_rows = get_task_logs_by_ids([log_id])
            cur_status = existing_rows[0].get("status") if existing_rows else "running"
            if cur_status != "download_failed":
                update_task_log(
                    log_id,
                    {
                        "status": "failed",
                        "api_task_id": task_id or (existing_rows[0].get("api_task_id", "") if existing_rows else ""),
                        "error": err_str,
                    },
                )
        log(f"视频生成中止：{err_str}", "ERROR")
        if not str(err).startswith("PLUGIN_ERROR:::"):
            raise Exception(f"PLUGIN_ERROR:::{err_str}") from err
        raise
    finally:
        session.close()


def recover_and_download_tasks(task_log_ids: list[int]) -> list[dict[str, Any]]:
    """
    从任务日志批量重新拉取/补下视频成品（支持 running / download_failed / success），
    全程只查询原 api_task_id 并下载，绝不重新提交扣积分。
    """
    params = get_params()
    api_key = str(params.get("api_key") or "").strip()
    default_base = normalize_url(params.get("base_url", ""), DEFAULT_API_BASE_URL)
    network_mode = str(params.get("network_mode") or "direct")
    rows = get_task_logs_by_ids(task_log_ids)
    results: list[dict[str, Any]] = []

    session = build_http_session(network_mode)
    try:
        for row in rows:
            row_id = int(row["id"])
            task_id = str(row.get("api_task_id") or "").strip()
            video_url = str(row.get("video_url") or "").strip()
            base_url = normalize_url(row.get("base_url") or "", default_base)

            # 若缺少直链或处于 running/download_failed，先用原 task_id 刷新最新状态（免费查询）
            if task_id and api_key and (not video_url or row.get("status") in ("running", "download_failed")):
                try:
                    polled = query_video_task_once(session, base_url, api_key, task_id)
                    if polled.get("ok"):
                        st = str(polled.get("status") or "")
                        if st in ("queued", "in_progress", "processing", "pending"):
                            results.append(
                                {
                                    "id": row_id,
                                    "status": "running",
                                    "message": f"任务仍在生成中（{st}，进度 {polled.get('progress') or 0}%）",
                                }
                            )
                            continue
                        if st in ("failed", "error", "cancelled", "canceled"):
                            err_msg = str(polled.get("error") or "任务已失败（不扣积分）")
                            update_task_log(row_id, {"status": "failed", "error": err_msg})
                            results.append({"id": row_id, "status": "failed", "error": err_msg})
                            continue
                        if polled.get("video_url"):
                            video_url = str(polled["video_url"])
                            update_task_log(row_id, {"video_url": video_url})
                except Exception as err:
                    log(f"补下前刷新任务 {task_id} 失败，尝试用已存地址下载：{err}", "WARNING")

            if not video_url and not (task_id and api_key):
                results.append({"id": row_id, "status": "failed", "error": "该记录无任务 ID 或视频地址"})
                continue

            meta = {}
            try:
                meta = json.loads(row.get("metadata") or "{}")
            except Exception:
                meta = {}
            out_dir = Path(str(row.get("output_dir") or "").strip() or str(PLUGIN_DIR / "downloads"))
            filename = str(meta.get("target_filename") or f"yingya_task_{row_id}_{task_id or 'video'}.mp4")
            dest_path = out_dir / filename

            try:
                saved = download_video_file(session, base_url, api_key, task_id, video_url, dest_path)
                update_task_log(
                    row_id,
                    {
                        "status": "manual_success",
                        "completed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "video_url": video_url,
                        "local_path": str(saved),
                        "error": "",
                    },
                )
                results.append({"id": row_id, "status": "manual_success", "path": str(saved)})
            except Exception as err:
                update_task_log(row_id, {"status": "download_failed", "error": str(err)})
                results.append({"id": row_id, "status": "download_failed", "error": str(err)})
    finally:
        session.close()

    return results
