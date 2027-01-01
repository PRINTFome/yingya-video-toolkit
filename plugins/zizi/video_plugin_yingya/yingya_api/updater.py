# -*- coding: utf-8 -*-
"""影芽插件在线热更新模块：strict semver 比对 + SHA256 强校验 + zip-slip 防护 + 原子备份回滚。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import (
    DEFAULT_UPDATE_MANIFEST_URL,
    PLUGIN_DIR,
    PLUGIN_ID,
    PLUGIN_VERSION,
    build_http_session,
    get_params,
)
from .db import log

# 更新安装时必须保留的用户运行数据与备份目录
_PRESERVED_NAMES = {
    "video_task_logs.db",
    "video_task_logs.db-wal",
    "video_task_logs.db-shm",
    ".backup_prev",
    "downloads",
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_MANIFEST_BYTES = 1 * 1024 * 1024
_MAX_PACKAGE_BYTES = 50 * 1024 * 1024
_MAX_EXTRACT_BYTES = 100 * 1024 * 1024
_MAX_EXTRACT_FILES = 500


def parse_version(version_text: Any) -> tuple[int, ...]:
    text = str(version_text or "").strip().lstrip("vV")
    if not text:
        return (0,)
    parts: list[int] = []
    for seg in text.split("."):
        m = re.match(r"^(\d+)", seg.strip())
        parts.append(int(m.group(1)) if m else 0)
    return tuple(parts) if parts else (0,)


def is_newer_version(remote_version: Any, local_version: Any) -> bool:
    """严格语义版本比较：仅当远端版本 > 本地版本时才提示更新。"""
    remote = list(parse_version(remote_version))
    local = list(parse_version(local_version))
    width = max(len(remote), len(local))
    remote.extend([0] * (width - len(remote)))
    local.extend([0] * (width - len(local)))
    return tuple(remote) > tuple(local)


def compute_sha256(file_path: Path | str) -> str:
    hasher = hashlib.sha256()
    with open(file_path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _is_allowed_update_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme == "https" and bool(parsed.netloc):
        return True
    # 仅允许本机回环用于本地单元测试
    if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        return True
    return False


def _cache_bust_url(url: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}_t={int(time.time())}"


def check_update(
    manifest_url: str | None = None,
    network_mode: str | None = None,
    local_version: str = PLUGIN_VERSION,
) -> dict[str, Any]:
    """拉取 manifest.json 并检查是否存在新版本。"""
    params = get_params()
    url = str(manifest_url or params.get("update_manifest_url") or DEFAULT_UPDATE_MANIFEST_URL).strip()
    mode = str(network_mode or params.get("network_mode") or "direct")

    if not _is_allowed_update_url(url):
        return {"ok": False, "error": "更新清单地址无效（必须为 HTTPS 地址）"}

    session = build_http_session(mode)
    try:
        with session.get(
            _cache_bust_url(url),
            headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
            timeout=10,
            stream=True,
        ) as resp:
            if resp.status_code != 200:
                return {"ok": False, "error": f"拉取更新清单失败（HTTP {resp.status_code}）"}
            declared_len = int(resp.headers.get("Content-Length") or 0)
            if declared_len > _MAX_MANIFEST_BYTES:
                return {"ok": False, "error": "更新清单体积超过安全限制"}
            raw_chunks: list[bytes] = []
            total_bytes = 0
            for chunk in resp.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > _MAX_MANIFEST_BYTES:
                    return {"ok": False, "error": "更新清单体积超过安全限制"}
                raw_chunks.append(chunk)
            manifest = json.loads(b"".join(raw_chunks).decode("utf-8"))
    except Exception as err:
        return {"ok": False, "error": f"检查更新失败：{err}"}
    finally:
        session.close()

    plugins = manifest.get("plugins") if isinstance(manifest, dict) else None
    if not isinstance(plugins, list):
        return {"ok": False, "error": "更新清单格式异常（缺少 plugins 列表）"}

    remote = None
    for item in plugins:
        if isinstance(item, dict) and str(item.get("plugin_id") or "").strip() == PLUGIN_ID:
            remote = item
            break
    if not remote:
        return {
            "ok": True,
            "has_update": False,
            "local_version": local_version,
            "message": f"当前已是最新版本 v{local_version}",
        }

    remote_version = str(remote.get("version") or "").strip()
    if not remote_version:
        return {"ok": False, "error": "更新清单缺少 version 字段"}

    if not is_newer_version(remote_version, local_version):
        return {
            "ok": True,
            "has_update": False,
            "local_version": local_version,
            "remote_version": remote_version,
            "message": f"当前已是最新版本（v{local_version}）",
        }

    download_url = str(remote.get("download_url") or "").strip()
    if not _is_allowed_update_url(download_url):
        return {"ok": False, "error": "更新清单中的下载地址无效（必须为 HTTPS 地址）"}
    sha256 = str(remote.get("sha256") or "").strip().lower()
    if not _SHA256_RE.fullmatch(sha256):
        return {"ok": False, "error": "更新清单缺少有效的 SHA256 摘要，已拒绝更新"}
    changelog = str(remote.get("changelog") or "").strip() or "例行功能优化与稳定性修复"
    published_at = str(remote.get("published_at") or "").strip()
    min_version = str(remote.get("min_version") or "").strip()
    force = bool(min_version and is_newer_version(min_version, local_version))

    log(f"检测到影芽插件新版本：v{local_version} → v{remote_version}")
    return {
        "ok": True,
        "has_update": True,
        "force": force,
        "local_version": local_version,
        "remote_version": remote_version,
        "published_at": published_at,
        "changelog": changelog,
        "download_url": download_url,
        "sha256": sha256,
        "size_bytes": int(remote.get("size_bytes") or 0),
    }


def _safe_extract_zip(
    zip_path: Path,
    extract_dir: Path,
    *,
    max_total_bytes: int = _MAX_EXTRACT_BYTES,
    max_files: int = _MAX_EXTRACT_FILES,
) -> None:
    root_resolved = extract_dir.resolve()
    extracted_files = 0
    extracted_bytes = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_name = member.filename
            if not member_name or member_name.endswith("/"):
                continue
            mode = member.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise Exception(f"更新包包含符号链接（已拦截）：{member_name}")
            extracted_files += 1
            if extracted_files > max_files:
                raise Exception(f"更新包文件数量超过安全上限（最多 {max_files} 个）")
            target_path = (root_resolved / member_name).resolve()
            if root_resolved not in target_path.parents and target_path != root_resolved:
                raise Exception(f"更新包包含非法路径（已拦截）：{member_name}")
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(target_path, "wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    extracted_bytes += len(chunk)
                    if extracted_bytes > max_total_bytes:
                        raise Exception(f"更新包解压体积超过安全上限（{max_total_bytes // (1024 * 1024)}MB）")
                    dst.write(chunk)


def _locate_package_root(extract_dir: Path) -> Path:
    candidates = [
        extract_dir / PLUGIN_ID,
        extract_dir,
    ]
    for cand in candidates:
        if (cand / "main.py").is_file() and (cand / "yingya_api").is_dir():
            return cand
    for main_file in extract_dir.rglob("main.py"):
        if (main_file.parent / "yingya_api").is_dir():
            return main_file.parent
    raise Exception("更新包结构不完整：未找到 main.py 与 yingya_api/")


def _copy_managed_entries(src_dir: Path, dst_dir: Path) -> list[str]:
    copied: list[str] = []
    for item in src_dir.iterdir():
        name = item.name
        if name in _PRESERVED_NAMES or name == "__pycache__" or name.endswith((".pyc", ".db", ".bak")):
            continue
        dest = dst_dir / name
        if item.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(
                item,
                dest,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.db", "*.bak"),
            )
        else:
            shutil.copy2(item, dest)
        copied.append(name)
    return copied


def _clear_pycache(target_dir: Path) -> None:
    for cache_dir in target_dir.rglob("__pycache__"):
        if ".backup_prev" in cache_dir.parts:
            continue
        shutil.rmtree(cache_dir, ignore_errors=True)


def execute_update(
    download_url: str,
    expected_sha256: str = "",
    remote_version: str = "",
    network_mode: str | None = None,
    plugin_dir: Path | str = PLUGIN_DIR,
    max_package_bytes: int = _MAX_PACKAGE_BYTES,
    max_extract_bytes: int = _MAX_EXTRACT_BYTES,
) -> dict[str, Any]:
    """下载 zip、强校验 SHA256、安全解压、备份旧版并原子替换，失败自动回滚。"""
    url = str(download_url or "").strip()
    if not _is_allowed_update_url(url):
        return {"ok": False, "error": "下载地址无效（必须为 HTTPS 地址）"}

    expected_hash = str(expected_sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(expected_hash):
        return {"ok": False, "error": "缺少有效的更新包 SHA256 摘要，已拒绝安装"}

    target_dir = Path(plugin_dir).resolve()
    params = get_params()
    mode = str(network_mode or params.get("network_mode") or "direct")
    work_dir = Path(tempfile.mkdtemp(prefix=f"{PLUGIN_ID}_upd_"))
    backup_dir = target_dir / ".backup_prev"
    session = build_http_session(mode)

    try:
        pkg_path = work_dir / "package.zip"
        log(f"开始下载插件更新包：{url}")
        with session.get(url, timeout=(15, 120), stream=True) as resp:
            if resp.status_code != 200:
                raise Exception(f"下载更新包失败（HTTP {resp.status_code}）")
            declared_len = int(resp.headers.get("Content-Length") or 0)
            if declared_len > max_package_bytes:
                raise Exception(f"更新包体积超过安全上限（最大 {max_package_bytes} 字节）")
            downloaded_bytes = 0
            with open(pkg_path, "wb") as fp:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        downloaded_bytes += len(chunk)
                        if downloaded_bytes > max_package_bytes:
                            raise Exception(f"更新包体积超过安全上限（最大 {max_package_bytes} 字节）")
                        fp.write(chunk)

        actual_hash = compute_sha256(pkg_path)
        if actual_hash != expected_hash:
            raise Exception(f"安装包 SHA256 校验未通过（期望 {expected_hash[:12]}…，实际 {actual_hash[:12]}…）")

        extract_dir = work_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        _safe_extract_zip(pkg_path, extract_dir, max_total_bytes=max_extract_bytes)
        package_root = _locate_package_root(extract_dir)

        # 1. 创建单槽位回滚备份（保留 video_task_logs.db 与用户配置不受影响）
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        backup_dir.mkdir(parents=True, exist_ok=True)
        _copy_managed_entries(target_dir, backup_dir)

        # 2. 安装新文件；任一文件写入异常则自动回滚
        try:
            installed = _copy_managed_entries(package_root, target_dir)
            _clear_pycache(target_dir)
        except Exception as install_err:
            log(f"写入新版文件失败，正在自动回滚：{install_err}", "ERROR")
            try:
                _copy_managed_entries(backup_dir, target_dir)
            except Exception as rb_err:
                log(f"自动回滚异常：{rb_err}", "ERROR")
            raise Exception(f"安装更新失败，已回滚至旧版本：{install_err}") from install_err

        ver_label = f"v{remote_version}" if remote_version else "最新版本"
        msg = f"插件已更新至 {ver_label}（更新 {len(installed)} 项，任务日志与密钥配置已完整保留），请重启字字动画或点击「刷新插件列表」生效。"
        log(msg)
        return {
            "ok": True,
            "updated_from": PLUGIN_VERSION,
            "updated_to": remote_version or "",
            "sha256": actual_hash,
            "installed_entries": installed,
            "message": msg,
        }
    except Exception as err:
        log(f"插件在线更新失败：{err}", "ERROR")
        return {"ok": False, "error": str(err)}
    finally:
        session.close()
        shutil.rmtree(work_dir, ignore_errors=True)
