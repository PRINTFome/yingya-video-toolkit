<p align="center">
  <img src="assets/logo.svg" alt="YingYa AIGC" width="64" height="64" />
</p>

<h1 align="center">YingYa AIGC Video Toolkit & API Examples</h1>

<p align="center">
  OpenAI-compatible asynchronous video generation examples (Python / Node.js / cURL), batch storyboard runner, and the official TypeTale (Zizi) video plugin.
</p>

<p align="center">
  <a href="https://yingyaaigc.com">Website</a> ·
  <a href="https://yingyaaigc.com/pricing">Model Catalog & Pricing</a> ·
  <a href="https://yingyaaigc.com/api-docs">API Docs</a> ·
  <a href="https://yingyaaigc.com/llms.txt">llms.txt</a> ·
  <a href="README.md">中文文档</a>
</p>

---

## Overview

**YingYa AIGC** (`yingyaaigc.com`) provides an infinite-canvas creative workbench and OpenAI/Anthropic-compatible APIs for video, image, and text generation with transparent pay-as-you-go credits (failed jobs incur zero credit charge).

This repository contains public developer utilities and client integrations:

- **Python CLI (`examples/python/generate_video.py`)**: Fetch live models & specs, upload temporary reference files via `/v1/assets`, submit tasks with `Idempotency-Key`, poll status with backoff, and download MP4 outputs.
- **Batch Storyboard Runner (`examples/python/batch_videos.py`)**: Concurrent JSON batch video generation with deterministic idempotency keys and resume support.
- **Zero-Dependency Node.js 18+ Example (`examples/node/generate_video.mjs`)**: Pure ESM using built-in `fetch`.
- **cURL Quickstart (`examples/curl/quickstart.sh`)**: Minimal shell reference.
- **TypeTale (Zizi 9.0+) Video Plugin (`plugins/zizi/video_plugin_yingya`)**: Schema-driven client plugin with real-time catalog sync, task log recovery, and SHA256 self-update.

## Quick Start

### 1. Inspect Live Models & Specs (No Key Required)

```bash
curl -sS https://api.yingyaaigc.com/v1/pricing
```

Or list available video models via CLI:

```bash
# Node.js 18+ (zero dependencies)
node examples/node/generate_video.mjs --list-models

# Python
pip install -r examples/python/requirements.txt
python examples/python/generate_video.py --list-models
```

### 2. Generate a Video

Create an API key at [yingyaaigc.com/keys](https://yingyaaigc.com/keys) and export it:

```bash
export YINGYA_API_BASE="https://api.yingyaaigc.com/v1"
export YINGYA_API_KEY="sk-your-api-key"

python examples/python/generate_video.py \
  --model "<MODEL_ID>" \
  --prompt "Cinematic coastal sunset, slow push-in camera motion, natural golden hour lighting" \
  --ratio "16:9" \
  --output output.mp4
```

## Key Endpoints

Base URL: `https://api.yingyaaigc.com/v1` · Auth: `Authorization: Bearer sk-...`

| Endpoint | Purpose |
| :--- | :--- |
| `GET /v1/pricing` | Live model catalog, resolutions, duration bounds, reference limits & credit pricing |
| `GET /v1/models` | Authorized model IDs for the current API key |
| `GET /v1/models/health` | Read-only 24h historical success rate and latency metrics (zero credit cost) |
| `GET /v1/account` | Verify API key validity and inspect available credits |
| `POST /v1/assets` | Temporary reference asset upload (auto-cleaned upon task completion, max 2h) |
| `POST /v1/videos` | Create an async video generation job (supports `Idempotency-Key`) |
| `GET /v1/videos/{id}` | Poll task status and progress |
| `GET /v1/videos/{id}/content` | Download generated MP4 via 302 redirect (retained for 1 day) |

Machine-readable docs for AI coding agents: [`https://yingyaaigc.com/llms.txt`](https://yingyaaigc.com/llms.txt) · [`https://yingyaaigc.com/openapi.yaml`](https://yingyaaigc.com/openapi.yaml)

## License

[MIT License](LICENSE)
