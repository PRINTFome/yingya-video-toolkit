# -*- coding: utf-8 -*-
"""解析字字动画多模态参考素材、大图压缩与去重上传（POST /v1/assets）。"""

from __future__ import annotations

import io
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .config import normalize_generation_mode
from .db import log

# 单文件软阈值：超过该大小的图片用 Pillow 高质量压缩后再上传，减小香港跨境传输延迟
IMAGE_COMPRESS_THRESHOLD_BYTES = 12 * 1024 * 1024
MAX_UPLOAD_BYTES = 256 * 1024 * 1024


def is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def coerce_material_path(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Path):
        text = str(value).strip()
        return text or None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        path_keys = (
            "path",
            "file",
            "file_path",
            "filePath",
            "image_path",
            "imagePath",
            "video_path",
            "videoPath",
            "audio_path",
            "audioPath",
            "local_path",
            "localPath",
            "abs_path",
            "absolute_path",
            "full_path",
            "original_path",
            "src",
            "uri",
            "url",
        )
        for key in path_keys:
            if key in value:
                resolved = coerce_material_path(value.get(key))
                if resolved:
                    return resolved
        lower_map = {str(k).lower(): k for k in value.keys()}
        for key in path_keys:
            actual = lower_map.get(key.lower())
            if actual is not None:
                resolved = coerce_material_path(value.get(actual))
                if resolved:
                    return resolved
    return None


def normalize_material_path(value: Any) -> str | None:
    text = coerce_material_path(value)
    if not text:
        return None
    text = os.path.expandvars(text.strip())
    if text.lower().startswith("file://"):
        parsed = urlparse(text)
        text = parsed.path or text[7:]
        if re.match(r"^/[a-zA-Z]:/", text):
            text = text[1:]
        text = text.replace("/", os.sep)
    if is_http_url(text):
        return text
    return str(Path(text).expanduser().resolve(strict=False))


def _dedupe_key(path: str) -> str:
    if is_http_url(path):
        return path.strip().lower()
    try:
        return str(Path(path).expanduser().resolve(strict=False)).lower()
    except Exception:
        return path.strip().lower()


def _append_unique(items: list[tuple[str, str]], seen: set[str], value: Any, media_type: str) -> bool:
    path = normalize_material_path(value)
    if not path:
        return False
    if not is_http_url(path) and not Path(path).is_file():
        log(f"跳过不存在的本地参考素材({media_type}): {path}", "WARNING")
        return False
    key = f"{media_type}:{_dedupe_key(path)}"
    if key in seen:
        return False
    seen.add(key)
    items.append((media_type, path))
    return True


def _sort_key(key: Any) -> tuple[int, str]:
    if isinstance(key, int):
        return (key, "")
    text = str(key).strip()
    if text.isdigit():
        return (int(text), "")
    m = re.search(r"\d+", text)
    if m:
        return (int(m.group(0)), text)
    return (999999, text)


def _normalize_ref_dict(raw: Any) -> dict[Any, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        if raw and all(isinstance(k, int) or (isinstance(k, str) and k.isdigit()) for k in raw.keys()):
            return {"参考图片MAP": dict(raw)}
        out = dict(raw)
        numeric = {
            k: v
            for k, v in raw.items()
            if isinstance(k, int) or (isinstance(k, str) and k.isdigit())
        }
        if numeric and "参考图片MAP" not in out:
            out["参考图片MAP"] = numeric
        return out
    if isinstance(raw, (list, tuple)):
        return {"参考图片MAP": {idx: val for idx, val in enumerate(raw)}}
    single = coerce_material_path(raw)
    return {"参考图片MAP": {0: single}} if single else {}


def _iter_ordered_media_values(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return list(raw)
    if isinstance(raw, dict):
        return [val for _, val in sorted(raw.items(), key=lambda pair: _sort_key(pair[0]))]
    return [raw]


def _first_present(mapping: dict[Any, Any], keys: tuple[Any, ...]) -> Any:
    for key in keys:
        if key in mapping and mapping.get(key):
            return mapping.get(key)
    return None


def _extract_image_slots(context: dict[str, Any]) -> tuple[Any, Any, list[Any]]:
    """提取首帧、尾帧及参考图片序列。"""
    raw_refs = _first_present(
        context,
        ("reference_images", "referenceImages", "reference_image", "referenceImage", "input_images"),
    )
    ref_dict = _normalize_ref_dict(raw_refs)

    first_value = _first_present(
        ref_dict, ("首帧", "首帧图片", "first_frame", "first_image", "start_frame")
    )
    last_value = _first_present(
        ref_dict, ("尾帧", "尾帧图片", "last_frame", "end_frame", "end_image")
    )

    for key in (
        "first_frame_path",
        "first_frame",
        "first_image",
        "first_image_path",
        "start_frame",
        "start_frame_path",
        "init_image_path",
        "image_path",
    ):
        if context.get(key):
            first_value = context.get(key)
            break

    for key in (
        "end_frame_path",
        "end_frame",
        "end_image",
        "end_image_path",
        "last_frame_path",
        "last_frame",
        "last_image",
        "last_image_path",
    ):
        if context.get(key):
            last_value = context.get(key)
            break

    ref_items: list[tuple[Any, Any]] = []
    ref_map = ref_dict.get("参考图片MAP")
    if isinstance(ref_map, dict):
        ref_items.extend(ref_map.items())
    elif isinstance(ref_map, (list, tuple)):
        ref_items.extend(enumerate(ref_map))
    for k, v in ref_dict.items():
        if isinstance(k, str):
            m = re.fullmatch(r"参考(?:图|图片)\s*(\d+)", k.strip())
            if m:
                ref_items.append((int(m.group(1)) - 1, v))
    ref_items.sort(key=lambda item: _sort_key(item[0]))
    ref_list = [val for _, val in ref_items]

    extra_paths = context.get("reference_image_paths")
    if isinstance(extra_paths, (list, tuple)):
        ref_list.extend(extra_paths)
    elif extra_paths:
        ref_list.append(extra_paths)

    ref_objects = context.get("reference_items")
    if isinstance(ref_objects, (list, tuple)):
        for obj in ref_objects:
            if isinstance(obj, dict):
                mtype = str(obj.get("media_type") or obj.get("type") or "image").lower()
                if mtype not in ("image", "img", "photo", "picture"):
                    continue
            ref_list.append(obj)

    return first_value, last_value, ref_list


def _extract_video_and_audio_slots(context: dict[str, Any]) -> tuple[list[Any], list[Any]]:
    videos: list[Any] = []
    audios: list[Any] = []

    raw_videos = _first_present(context, ("reference_videos", "referenceVideos", "input_videos"))
    videos.extend(_iter_ordered_media_values(raw_videos))

    # 注意：不把分镜配音 context["audio_path"] 误当参考音频，仅收集显式参考音频字段
    raw_audios = _first_present(context, ("reference_audios", "referenceAudios", "input_audios"))
    audios.extend(_iter_ordered_media_values(raw_audios))

    ref_objects = context.get("reference_items")
    if isinstance(ref_objects, (list, tuple)):
        for obj in ref_objects:
            if not isinstance(obj, dict):
                continue
            mtype = str(obj.get("media_type") or obj.get("type") or "").lower()
            if mtype in ("video", "vid"):
                videos.append(obj)
            elif mtype in ("audio", "sound", "music"):
                audios.append(obj)

    return videos, audios


def collect_materials_for_mode(
    context: dict[str, Any], requested_mode: str = "auto"
) -> tuple[str, list[tuple[str, str]]]:
    """
    根据用户所选生成模式，严格筛选要提交给影芽的参考素材列表。
    返回: (resolved_mode, [(media_type, path_or_url), ...])
    """
    mode = normalize_generation_mode(requested_mode)
    if mode == "text2video":
        return "text2video", []

    first_val, last_val, ref_images = _extract_image_slots(context)
    ref_videos, ref_audios = _extract_video_and_audio_slots(context)

    if mode == "first_frame":
        items: list[tuple[str, str]] = []
        seen: set[str] = set()
        if not _append_unique(items, seen, first_val, "image"):
            for cand in ref_images:
                if _append_unique(items, seen, cand, "image"):
                    break
        return "first_frame", items

    if mode == "frames2video":
        items = []
        seen = set()
        _append_unique(items, seen, first_val, "image")
        _append_unique(items, seen, last_val, "image")
        if not items and ref_images:
            _append_unique(items, seen, ref_images[0], "image")
            if len(ref_images) > 1:
                _append_unique(items, seen, ref_images[-1], "image")
        elif len(items) == 1 and not last_val and len(ref_images) > 1:
            for cand in reversed(ref_images):
                if _append_unique(items, seen, cand, "image"):
                    break
        return "frames2video", items

    # auto 与 omni_reference：按 图 -> 视 -> 音 顺序聚合
    items = []
    seen = set()
    _append_unique(items, seen, first_val, "image")
    if mode == "auto" and not ref_images and not ref_videos and not ref_audios:
        # 仅有首尾帧时按首尾帧处理
        _append_unique(items, seen, last_val, "image")
        if not items:
            return "text2video", []
        return ("frames2video" if len(items) >= 2 else "first_frame"), items

    for img in ref_images:
        _append_unique(items, seen, img, "image")
    if last_val:
        _append_unique(items, seen, last_val, "image")
    for vid in ref_videos:
        _append_unique(items, seen, vid, "video")
    for aud in ref_audios:
        _append_unique(items, seen, aud, "audio")

    if not items:
        return ("text2video" if mode == "auto" else "omni_reference"), []
    return ("omni_reference" if mode == "auto" else mode), items


def guess_content_type(path: str, media_type: str) -> str:
    guessed = mimetypes.guess_type(path)[0]
    if guessed:
        return guessed
    if media_type == "image":
        return "image/jpeg"
    if media_type == "video":
        return "video/mp4"
    if media_type == "audio":
        return "audio/mpeg"
    return "application/octet-stream"


def prepare_file_bytes(
    path: str,
    media_type: str,
    max_image_bytes: int = IMAGE_COMPRESS_THRESHOLD_BYTES,
    hard_max_bytes: int | None = None,
) -> tuple[bytes, str, str]:
    """读取本地素材；超大图片使用 Pillow 高质量压缩以降低上传耗时并避开体积上限。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise Exception(f"PLUGIN_ERROR:::参考素材不存在：{path}")

    size = file_path.stat().st_size
    if size <= 0:
        raise Exception(f"PLUGIN_ERROR:::参考素材为空文件：{file_path.name}")
    effective_hard_max = min(MAX_UPLOAD_BYTES, hard_max_bytes) if (hard_max_bytes and hard_max_bytes > 0) else MAX_UPLOAD_BYTES
    if size > effective_hard_max and media_type != "image":
        limit_mb = effective_hard_max / (1024 * 1024)
        size_mb = size / (1024 * 1024)
        raise Exception(
            f"PLUGIN_ERROR:::参考素材 {file_path.name} 体积 {size_mb:.1f}MB 超过当前模型上限（最大 {limit_mb:.1f}MB）"
        )

    raw = file_path.read_bytes()
    content_type = guess_content_type(str(file_path), media_type)
    filename = file_path.name

    img_hard_limit = (
        min(MAX_UPLOAD_BYTES, hard_max_bytes)
        if (hard_max_bytes and hard_max_bytes > 0)
        else MAX_UPLOAD_BYTES
    )
    threshold = min(
        max_image_bytes or IMAGE_COMPRESS_THRESHOLD_BYTES,
        img_hard_limit,
        28 * 1024 * 1024,
    )
    if media_type == "image" and len(raw) > threshold:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as img:
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                max_edge = max(img.size)
                if max_edge > 2048:
                    scale = 2048 / float(max_edge)
                    img = img.resize(
                        (max(1, int(img.size[0] * scale)), max(1, int(img.size[1] * scale))),
                        Image.LANCZOS,
                    )
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=90, optimize=True)
                compressed = buf.getvalue()
                if compressed and len(compressed) < len(raw):
                    log(
                        f"已压缩参考图 {filename}: {len(raw) / 1048576:.2f}MB → {len(compressed) / 1048576:.2f}MB"
                    )
                    if len(compressed) > img_hard_limit:
                        raise Exception(
                            f"PLUGIN_ERROR:::参考图 {filename} 压缩后仍为 {len(compressed) / 1048576:.1f}MB，超过当前模型上限（最大 {img_hard_limit / 1048576:.1f}MB）"
                        )
                    return compressed, "image/jpeg", file_path.stem + ".jpg"
        except Exception as err:
            if str(err).startswith("PLUGIN_ERROR:::"):
                raise
            log(f"压缩参考图失败，改用原图上传 ({filename}): {err}", "WARNING")
            if len(raw) > img_hard_limit:
                raise Exception(
                    f"PLUGIN_ERROR:::参考图 {filename} 超过体积上限（最大 {img_hard_limit / 1048576:.1f}MB）且压缩失败"
                ) from err

    if media_type == "image" and len(raw) > img_hard_limit:
        raise Exception(
            f"PLUGIN_ERROR:::参考图 {filename} 体积 {len(raw) / 1048576:.1f}MB 超过当前模型上限（最大 {img_hard_limit / 1048576:.1f}MB）"
        )

    return raw, content_type, filename


def resolve_materials_to_urls(
    materials: list[tuple[str, str]],
    uploader: Callable[[bytes, str, str], str],
    max_image_bytes: int = IMAGE_COMPRESS_THRESHOLD_BYTES,
    progress_cb: Callable[[str, int | None], None] | None = None,
    max_bytes_by_type: dict[str, int] | None = None,
) -> list[dict[str, str]]:
    """将参考素材列表转为影芽 /v1/videos 所需的 files=[{url}]；同任务内按路径缓存去重。"""
    if not materials:
        return []

    cache: dict[str, str] = {}
    files_payload: list[dict[str, str]] = []
    total = len(materials)
    limits_map = max_bytes_by_type if isinstance(max_bytes_by_type, dict) else {}

    for idx, (media_type, path_or_url) in enumerate(materials, start=1):
        if is_http_url(path_or_url):
            files_payload.append({"url": path_or_url})
            continue

        cache_key = _dedupe_key(path_or_url)
        if cache_key in cache:
            files_payload.append({"url": cache[cache_key]})
            continue

        if progress_cb:
            try:
                progress_cb(f"上传参考素材 {idx}/{total}", min(15, 2 + int(idx * 12 / max(total, 1))))
            except Exception:
                pass

        hard_max = limits_map.get(media_type)
        data, content_type, filename = prepare_file_bytes(
            path_or_url,
            media_type,
            max_image_bytes=max_image_bytes,
            hard_max_bytes=hard_max,
        )
        uploaded_url = uploader(data, content_type, filename)
        cache[cache_key] = uploaded_url
        files_payload.append({"url": uploaded_url})

    return files_payload


def build_output_video_path(context: dict[str, Any]) -> Path:
    """遵循字字动画命名规范：{viewer_index:04d}_{unique_name}_{generation_round}_{pos}.mp4"""
    output_dir = str(context.get("output_dir") or context.get("project_path") or "").strip()
    if not output_dir:
        output_dir = str(Path.cwd())
    out_folder = Path(output_dir)
    out_folder.mkdir(parents=True, exist_ok=True)

    try:
        viewer_index = int(context.get("viewer_index", 0) or 0)
    except Exception:
        viewer_index = 0

    unique_name = str(context.get("unique_name") or "").strip() or f"yingya_{int(time.time())}"
    safe_unique = re.sub(r'[<>:"/\\|?*]+', "_", unique_name)

    try:
        gen_round = int(context.get("generation_round", 0) or 0)
    except Exception:
        gen_round = 0

    raw_pos = context.get("output_position", 0)
    if isinstance(raw_pos, (list, tuple)) and raw_pos:
        pos = raw_pos[0]
    elif raw_pos is not None and str(raw_pos).strip() != "":
        pos = raw_pos
    else:
        pos = 0

    filename = f"{viewer_index:04d}_{safe_unique}_{gen_round}_{pos}.mp4"
    return out_folder / filename
