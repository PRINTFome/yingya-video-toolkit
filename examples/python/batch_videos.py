#!/usr/bin/env python3
"""
影芽（YingYa AIGC）批量分镜视频生成脚本示例

从 JSON 文件读取多条分镜提示词与参考素材，按受控并发依次提交、轮询并自动落盘 MP4。
支持基于稳定任务键生成确定性 Idempotency-Key，避免中断重跑时重复扣费。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from generate_video import (
    DEFAULT_API_BASE,
    create_video_task,
    download_video,
    poll_video_task,
    upload_reference_file,
)


def stable_idempotency_key(batch_tag: str, index: int, item: dict[str, Any]) -> str:
    raw = json.dumps(
        {"batch": batch_tag, "index": index, "model": item.get("model"), "prompt": item.get("prompt")},
        ensure_ascii=False,
        sort_keys=True,
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"batch-{digest}"


def run_one(
    api_base: str,
    api_key: str,
    default_model: str,
    output_dir: Path,
    batch_tag: str,
    index: int,
    item: dict[str, Any],
) -> dict[str, Any]:
    name = str(item.get("name") or f"shot_{index:03d}").strip()
    out_file = output_dir / f"{name}.mp4"
    if out_file.exists() and out_file.stat().st_size > 0:
        print(f"[跳过已完成] {out_file.name}")
        return {"name": name, "status": "skipped", "output": str(out_file)}

    model = str(item.get("model") or default_model).strip()
    prompt = str(item.get("prompt") or "").strip()
    if not model or not prompt:
        raise ValueError(f"第 {index} 条任务缺少 model 或 prompt")

    ref_urls: list[str] = list(item.get("ref_urls") or [])
    for local_path in item.get("ref_files") or []:
        ref_urls.append(upload_reference_file(api_base, api_key, Path(local_path)))

    idem = stable_idempotency_key(batch_tag, index, item)
    task_id = create_video_task(
        api_base=api_base,
        api_key=api_key,
        model=model,
        prompt=prompt,
        resolution=item.get("resolution"),
        seconds=item.get("seconds"),
        ratio=item.get("ratio"),
        file_urls=ref_urls or None,
        idempotency_key=idem,
    )
    task_data = poll_video_task(api_base, api_key, task_id)
    download_video(api_base, api_key, task_id, task_data, out_file)
    return {"name": name, "status": "completed", "task_id": task_id, "output": str(out_file)}


def main() -> int:
    parser = argparse.ArgumentParser(description="影芽批量分镜视频生成脚本")
    parser.add_argument("--input", required=True, help="分镜任务 JSON 文件路径（参考 tasks.example.json）")
    parser.add_argument("--output-dir", default="outputs", help="成片输出目录")
    parser.add_argument("--concurrency", type=int, default=2, help="并发任务数（建议 1~4）")
    parser.add_argument("--batch-tag", default="default", help="批次标识（用于生成稳定幂等键）")
    parser.add_argument("--model", default=os.getenv("YINGYA_VIDEO_MODEL", ""), help="默认视频模型 ID")
    parser.add_argument("--api-base", default=os.getenv("YINGYA_API_BASE", DEFAULT_API_BASE))
    parser.add_argument("--api-key", default=os.getenv("YINGYA_API_KEY", ""))
    args = parser.parse_args()

    api_key = args.api_key.strip()
    if not api_key:
        print("错误：请通过 --api-key 或环境变量 YINGYA_API_KEY 提供影芽 API Key。", file=sys.stderr)
        return 2

    tasks = json.loads(Path(args.input).read_text(encoding="utf-8"))
    if not isinstance(tasks, list) or not tasks:
        print("错误：输入 JSON 必须为非空数组。", file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    max_workers = max(1, min(args.concurrency, 8))

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {
            pool.submit(
                run_one,
                args.api_base.rstrip("/"),
                api_key,
                args.model,
                output_dir,
                args.batch_tag,
                idx + 1,
                item,
            ): idx + 1
            for idx, item in enumerate(tasks)
        }
        for fut in concurrent.futures.as_completed(future_map):
            idx = future_map[fut]
            try:
                results.append(fut.result())
            except Exception as err:
                print(f"[失败] 任务 #{idx}: {err}", file=sys.stderr)
                results.append({"index": idx, "status": "failed", "error": str(err)})

    summary_path = output_dir / "batch_summary.json"
    summary_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n批量执行结束，汇总已写入：{summary_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
