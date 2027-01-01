#!/usr/bin/env python3
"""
影芽（YingYa AIGC）视频生成 API Python CLI 示例

功能：
- --list-models     免鉴权（或携带密钥含专属分组）拉取实时在售视频模型与规格
- --check-account   验证 API Key 并查看账户可用积分
- --prompt          发起异步视频生成（支持公网参考 URL 或本地参考素材自动中转上传）
- 自动携带 Idempotency-Key 防重试重复扣费，轮询直至完成并自动下载成片 MP4
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import requests

DEFAULT_API_BASE = "https://api.yingyaaigc.com/v1"


def auth_headers(api_key: str) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def fetch_pricing(api_base: str, api_key: str = "") -> list[dict[str, Any]]:
    resp = requests.get(
        f"{api_base}/pricing",
        headers=auth_headers(api_key),
        timeout=20,
    )
    resp.raise_for_status()
    payload = resp.json()
    return payload.get("data") or payload.get("models") or []


def print_video_models(api_base: str, api_key: str = "") -> None:
    items = fetch_pricing(api_base, api_key)
    videos = [m for m in items if str(m.get("modality", "")).lower() == "video"]
    if not videos:
        print("当前未查询到公开视频模型。")
        return
    print(f"共查询到 {len(videos)} 个视频模型（数据源：{api_base}/pricing）：\n")
    for m in videos:
        model_id = m.get("modelName") or m.get("id") or ""
        price = m.get("priceText") or "-"
        res = "/".join(m.get("supportedResolutions") or []) or "-"
        desc = (m.get("description") or "").strip()
        print(f"- {model_id}")
        print(f"  价格: {price} | 分辨率: {res}")
        if desc:
            print(f"  说明: {desc}")


def check_account(api_base: str, api_key: str) -> None:
    resp = requests.get(
        f"{api_base}/account",
        headers=auth_headers(api_key),
        timeout=15,
    )
    resp.raise_for_status()
    print("账户校验通过：", resp.json())


def upload_reference_file(api_base: str, api_key: str, file_path: Path) -> str:
    if not file_path.is_file():
        raise FileNotFoundError(f"找不到参考素材文件：{file_path}")
    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    with file_path.open("rb") as f:
        resp = requests.post(
            f"{api_base}/assets",
            headers=auth_headers(api_key),
            files={"file": (file_path.name, f, mime_type)},
            timeout=(15, 180),
        )
    resp.raise_for_status()
    data = resp.json()
    asset_url = str(data.get("url") or "").strip()
    if not asset_url:
        raise RuntimeError(f"参考素材上传未返回 url：{data}")
    print(f"[素材已上传] {file_path.name} -> {asset_url[:72]}...")
    return asset_url


def create_video_task(
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
    resolution: str | None = None,
    seconds: int | None = None,
    ratio: str | None = None,
    file_urls: list[str] | None = None,
    generate_audio: bool | None = None,
    idempotency_key: str | None = None,
) -> str:
    idem = idempotency_key or f"yingya-{uuid.uuid4().hex}"
    body: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
    }
    if resolution:
        body["resolution"] = resolution
    if seconds is not None:
        body["seconds"] = seconds
    if ratio:
        body["ratio"] = ratio
    if file_urls:
        body["files"] = [{"url": u} for u in file_urls]
    if generate_audio is not None:
        body["generate_audio"] = generate_audio

    headers = {
        **auth_headers(api_key),
        "Content-Type": "application/json",
        "Idempotency-Key": idem,
    }
    resp = requests.post(
        f"{api_base}/videos",
        headers=headers,
        json=body,
        timeout=(15, 90),
    )
    if resp.status_code not in (200, 201, 202):
        raise RuntimeError(f"创建任务失败 HTTP {resp.status_code}: {resp.text}")

    data = resp.json()
    task_id = str(data.get("id") or data.get("task_id") or "").strip()
    if not task_id and isinstance(data.get("data"), dict):
        task_id = str(data["data"].get("id") or "").strip()
    if not task_id:
        raise RuntimeError(f"响应中未包含任务 ID：{data}")
    print(f"[任务已提交] task_id={task_id} (Idempotency-Key={idem})")
    return task_id


def poll_video_task(
    api_base: str,
    api_key: str,
    task_id: str,
    timeout_seconds: int = 900,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    started = time.monotonic()

    while time.monotonic() < deadline:
        resp = requests.get(
            f"{api_base}/videos/{task_id}",
            headers=auth_headers(api_key),
            timeout=20,
        )
        if resp.status_code >= 500:
            time.sleep(5)
            continue
        resp.raise_for_status()
        data = resp.json()
        status = str(data.get("status") or "").lower()
        progress = data.get("progress")
        elapsed = int(time.monotonic() - started)
        print(f"[轮询 {elapsed:>3d}s] status={status} progress={progress}")

        if status in ("completed", "succeeded", "success"):
            return data
        if status in ("failed", "error", "cancelled", "canceled"):
            raise RuntimeError(f"视频生成失败（不扣积分）：{data.get('error') or data}")

        interval = 4 if elapsed < 180 else 10
        time.sleep(interval)

    raise TimeoutError(f"等待任务超时（>{timeout_seconds}s），可稍后凭 task_id={task_id} 继续查询下载")


def download_video(
    api_base: str,
    api_key: str,
    task_id: str,
    task_data: dict[str, Any],
    output_path: Path,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    direct_url = ""
    for key in ("content_url", "download_url", "video_url", "url"):
        val = str(task_data.get(key) or "").strip()
        if val.startswith(("http://", "https://")):
            direct_url = val
            break

    # 若为第三方/签名直链，不携带 API Key；回退走 /v1/videos/{id}/content 时携带鉴权
    use_auth = not bool(direct_url)
    target_url = direct_url or f"{api_base}/videos/{task_id}/content"
    headers = auth_headers(api_key) if use_auth else {}

    with requests.get(target_url, headers=headers, stream=True, timeout=(15, 300), allow_redirects=True) as resp:
        resp.raise_for_status()
        with output_path.open("wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)

    print(f"[成片已保存] {output_path.resolve()} ({output_path.stat().st_size / 1024 / 1024:.2f} MB)")
    return output_path


def main() -> int:
    parser = argparse.ArgumentParser(description="影芽（YingYa AIGC）视频生成 API CLI 示例")
    parser.add_argument("--api-base", default=os.getenv("YINGYA_API_BASE", DEFAULT_API_BASE))
    parser.add_argument("--api-key", default=os.getenv("YINGYA_API_KEY", ""))
    parser.add_argument("--list-models", action="store_true", help="拉取并打印当前在售视频模型与规格")
    parser.add_argument("--check-account", action="store_true", help="验证 API Key 并查询可用积分")
    parser.add_argument("--model", default=os.getenv("YINGYA_VIDEO_MODEL", ""), help="API 模型 ID")
    parser.add_argument("--prompt", default="", help="视频生成提示词")
    parser.add_argument("--resolution", default="", help="输出分辨率（如 480P / 720P / 1080P）")
    parser.add_argument("--seconds", type=int, default=None, help="视频时长（秒）")
    parser.add_argument("--ratio", default="16:9", help="画幅比例（如 16:9 / 9:16 / 1:1）")
    parser.add_argument("--ref-url", action="append", default=[], help="公网参考素材 URL（可多次传入）")
    parser.add_argument("--ref-file", action="append", default=[], help="本地参考素材路径（将自动经 /v1/assets 中转）")
    parser.add_argument("--output", default="output.mp4", help="成片输出路径")
    parser.add_argument("--timeout", type=int, default=900, help="轮询超时秒数")
    args = parser.parse_args()

    api_base = args.api_base.rstrip("/")
    api_key = args.api_key.strip()

    if args.list_models:
        print_video_models(api_base, api_key)
        return 0

    if not api_key:
        print("错误：请通过 --api-key 或环境变量 YINGYA_API_KEY 提供影芽 API Key。", file=sys.stderr)
        return 2

    if args.check_account:
        check_account(api_base, api_key)
        return 0

    if not args.model or not args.prompt:
        print("错误：生成视频时必须同时指定 --model 与 --prompt（可先运行 --list-models 查看可用模型）。", file=sys.stderr)
        return 2

    ref_urls = list(args.ref_url)
    for local_file in args.ref_file:
        ref_urls.append(upload_reference_file(api_base, api_key, Path(local_file)))

    task_id = create_video_task(
        api_base=api_base,
        api_key=api_key,
        model=args.model,
        prompt=args.prompt,
        resolution=args.resolution or None,
        seconds=args.seconds,
        ratio=args.ratio or None,
        file_urls=ref_urls or None,
    )
    task_data = poll_video_task(api_base, api_key, task_id, timeout_seconds=args.timeout)
    download_video(api_base, api_key, task_id, task_data, Path(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
