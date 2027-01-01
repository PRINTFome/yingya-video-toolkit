#!/usr/bin/env node
/**
 * 影芽（YingYa AIGC）视频生成 API Node.js (18+) 零依赖示例
 *
 * 用法：
 *   node generate_video.mjs --list-models
 *   YINGYA_API_KEY=sk-xxx node generate_video.mjs --model <MODEL_ID> --prompt "海边日落，电影感推镜" --output out.mp4
 */

import { randomUUID } from "node:crypto";
import { writeFile } from "node:fs/promises";
import { resolve } from "node:path";

const DEFAULT_API_BASE = "https://api.yingyaaigc.com/v1";

function parseArgs(argv) {
  const args = {
    apiBase: process.env.YINGYA_API_BASE || DEFAULT_API_BASE,
    apiKey: process.env.YINGYA_API_KEY || "",
    model: process.env.YINGYA_VIDEO_MODEL || "",
    prompt: "",
    resolution: "",
    seconds: undefined,
    ratio: "16:9",
    output: "output.mp4",
    listModels: false,
    refUrls: [],
  };

  for (let i = 2; i < argv.length; i += 1) {
    const flag = argv[i];
    const next = argv[i + 1];
    if (flag === "--list-models") {
      args.listModels = true;
    } else if (flag === "--api-base" && next) {
      args.apiBase = next;
      i += 1;
    } else if (flag === "--api-key" && next) {
      args.apiKey = next;
      i += 1;
    } else if (flag === "--model" && next) {
      args.model = next;
      i += 1;
    } else if (flag === "--prompt" && next) {
      args.prompt = next;
      i += 1;
    } else if (flag === "--resolution" && next) {
      args.resolution = next;
      i += 1;
    } else if (flag === "--seconds" && next) {
      args.seconds = Number(next);
      i += 1;
    } else if (flag === "--ratio" && next) {
      args.ratio = next;
      i += 1;
    } else if (flag === "--ref-url" && next) {
      args.refUrls.push(next);
      i += 1;
    } else if (flag === "--output" && next) {
      args.output = next;
      i += 1;
    }
  }
  return args;
}

function authHeaders(apiKey) {
  const headers = { Accept: "application/json" };
  if (apiKey) headers.Authorization = `Bearer ${apiKey}`;
  return headers;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function listVideoModels(apiBase, apiKey) {
  const res = await fetch(`${apiBase}/pricing`, { headers: authHeaders(apiKey) });
  if (!res.ok) throw new Error(`GET /pricing failed: HTTP ${res.status}`);
  const payload = await res.json();
  const items = payload.data || payload.models || [];
  const videos = items.filter((m) => String(m.modality || "").toLowerCase() === "video");

  console.log(`共查询到 ${videos.length} 个视频模型（数据源：${apiBase}/pricing）：\n`);
  for (const m of videos) {
    const id = m.modelName || m.id || "";
    const price = m.priceText || "-";
    const resolutions = (m.supportedResolutions || []).join("/") || "-";
    console.log(`- ${id}`);
    console.log(`  价格: ${price} | 分辨率: ${resolutions}`);
    if (m.description) console.log(`  说明: ${String(m.description).trim()}`);
  }
}

async function main() {
  const args = parseArgs(process.argv);
  const apiBase = args.apiBase.replace(/\/+$/, "");
  const apiKey = args.apiKey.trim();

  if (args.listModels) {
    await listVideoModels(apiBase, apiKey);
    return;
  }

  if (!apiKey) {
    console.error("错误：请通过 --api-key 或 YINGYA_API_KEY 提供影芽 API Key。");
    process.exit(2);
  }
  if (!args.model || !args.prompt) {
    console.error("错误：请同时指定 --model 与 --prompt（可先运行 --list-models 查看可用模型）。");
    process.exit(2);
  }

  const idempotencyKey = `yingya-${randomUUID()}`;
  const body = { model: args.model, prompt: args.prompt };
  if (args.resolution) body.resolution = args.resolution;
  if (Number.isFinite(args.seconds)) body.seconds = args.seconds;
  if (args.ratio) body.ratio = args.ratio;
  if (args.refUrls.length > 0) body.files = args.refUrls.map((url) => ({ url }));

  const createRes = await fetch(`${apiBase}/videos`, {
    method: "POST",
    headers: {
      ...authHeaders(apiKey),
      "Content-Type": "application/json",
      "Idempotency-Key": idempotencyKey,
    },
    body: JSON.stringify(body),
  });
  if (!createRes.ok) {
    throw new Error(`创建任务失败 HTTP ${createRes.status}: ${await createRes.text()}`);
  }
  const created = await createRes.json();
  const taskId = created.id || created.task_id || created.data?.id;
  if (!taskId) throw new Error(`未返回任务 ID: ${JSON.stringify(created)}`);
  console.log(`[任务已提交] task_id=${taskId} (Idempotency-Key=${idempotencyKey})`);

  const startedAt = Date.now();
  let finalData = null;
  while (Date.now() - startedAt < 15 * 60 * 1000) {
    const statusRes = await fetch(`${apiBase}/videos/${encodeURIComponent(taskId)}`, {
      headers: authHeaders(apiKey),
    });
    if (statusRes.status >= 500) {
      await sleep(5000);
      continue;
    }
    if (!statusRes.ok) {
      throw new Error(`查询状态失败 HTTP ${statusRes.status}: ${await statusRes.text()}`);
    }
    const data = await statusRes.json();
    const status = String(data.status || "").toLowerCase();
    const elapsed = Math.floor((Date.now() - startedAt) / 1000);
    console.log(`[轮询 ${elapsed}s] status=${status} progress=${data.progress ?? "-"}`);

    if (["completed", "succeeded", "success"].includes(status)) {
      finalData = data;
      break;
    }
    if (["failed", "error", "cancelled", "canceled"].includes(status)) {
      throw new Error(`视频生成失败（不扣积分）: ${JSON.stringify(data.error || data)}`);
    }
    await sleep(elapsed < 180 ? 4000 : 10000);
  }

  if (!finalData) {
    throw new Error(`等待超时，可稍后凭 task_id=${taskId} 继续查询下载`);
  }

  const directUrl = [finalData.content_url, finalData.download_url, finalData.video_url, finalData.url].find(
    (u) => typeof u === "string" && /^https?:\/\//i.test(u.trim()),
  );
  const downloadUrl = directUrl ? directUrl.trim() : `${apiBase}/videos/${encodeURIComponent(taskId)}/content`;
  const downloadRes = await fetch(downloadUrl, {
    headers: directUrl ? {} : authHeaders(apiKey),
    redirect: "follow",
  });
  if (!downloadRes.ok) {
    throw new Error(`下载成片失败 HTTP ${downloadRes.status}`);
  }
  const buffer = Buffer.from(await downloadRes.arrayBuffer());
  const outPath = resolve(args.output);
  await writeFile(outPath, buffer);
  console.log(`[成片已保存] ${outPath} (${(buffer.length / 1024 / 1024).toFixed(2)} MB)`);
}

main().catch((err) => {
  console.error(err.message || err);
  process.exit(1);
});
