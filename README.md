<p align="center">
  <img src="assets/logo.svg" alt="影芽 YingYa AIGC" width="64" height="64" />
</p>

<h1 align="center">影芽（YingYa AIGC）视频工具包与 API 接入示例</h1>

<p align="center">
  OpenAI 兼容视频生成接口示例（Python / Node.js / cURL）· 批量分镜脚本 · 字字动画（TypeTale 9.0+）官方视频插件
</p>

<p align="center">
  <a href="https://yingyaaigc.com"><img src="https://img.shields.io/badge/%E5%BD%B1%E8%8A%BD%E5%AE%98%E7%BD%91-yingyaaigc.com-121215?style=for-the-badge" alt="影芽官网" /></a>
  <a href="https://yingyaaigc.com/pricing"><img src="https://img.shields.io/badge/%E6%A8%A1%E5%9E%8B%E5%B9%BF%E5%9C%BA-%E5%AE%9E%E6%97%B6%E8%A7%84%E6%A0%BC-2563EB?style=for-the-badge" alt="模型广场" /></a>
  <a href="https://yingyaaigc.com/api-docs"><img src="https://img.shields.io/badge/API%20%E6%96%87%E6%A1%A3-%E6%8E%A5%E5%85%A5%E6%8C%87%E5%8D%97-0F766E?style=for-the-badge" alt="API 文档" /></a>
  <a href="https://yingyaaigc.com/keys"><img src="https://img.shields.io/badge/%E8%8E%B7%E5%8F%96%20API%20Key-%E6%8E%A7%E5%88%B6%E5%8F%B0-475569?style=for-the-badge" alt="获取 API Key" /></a>
  <a href="README_EN.md"><img src="https://img.shields.io/badge/Docs-English-64748B?style=for-the-badge" alt="English Docs" /></a>
</p>

> [!TIP]
> **快速入口**：[**影芽官网 → yingyaaigc.com**](https://yingyaaigc.com) ｜ [**无限画布工作台 → /create**](https://yingyaaigc.com/create) ｜ [**实时模型广场 → /pricing**](https://yingyaaigc.com/pricing) ｜ [**完整 API 文档 → /api-docs**](https://yingyaaigc.com/api-docs) ｜ [**AI 代理文档 → /llms.txt**](https://yingyaaigc.com/llms.txt)

---

## 简介

本仓库是 **影芽（YingYa AIGC）** 的公开客户端工具包，包含可直接运行的异步视频生成示例代码、分镜批处理脚本，以及字字动画（TypeTale 9.0+）官方视频生成插件源码。

影芽提供无限画布创作工作台与标准 OpenAI / Anthropic 兼容模型接口（覆盖主流视频、图片与文本模型），采用 **1:1 透明积分计价**，画布创作与外部 API 共用同一账户与积分，任务参数校验失败或上游生成失败不扣积分。

## 支持的模型系列与规格

当前网关兼容多模态生成与对话模型（以下按模型系列归类，具体可用调用 ID 与实时规格以 [模型广场](https://yingyaaigc.com/pricing) 或 `GET /v1/pricing` 返回为准）：

| 模态 | 模型系列 | 常见规格 / 协议 | 典型能力 |
| :--- | :--- | :--- | :--- |
| **视频** | **Seedance 2.0 / 2.0 Fast / Mini** | 480P–4K · `POST /v1/videos` | 文生视频、图生视频、多模态参考（图/视/音） |
| **视频** | **Seedance 2.5 / 2.5 Flash** | 480P–4K / 1080P 原生 · `POST /v1/videos` | 长时长生成、多参考素材输入、首尾帧 |
| **视频** | **Seedance 2.6 / 2.6 Flash** | 480P–4K / 1080P 原生 · `POST /v1/videos` | 高清视频生成、多画幅适配 |
| **视频** | **Kling 4.5 / 4.5 Pro** | 480P / 1080P · `POST /v1/videos` | 多图参考、首尾帧控制 |
| **视频** | **HappyWan** | 480P–1080P 原生 · `POST /v1/videos` | 多图/视频/音频参考生成 |
| **视频** | **MiniMax H3 / H3 Max** | 768P / 2K · `POST /v1/videos` | 高清视频生成 |
| **视频** | **MAGI 2 / 2.5** | 1080P · `POST /v1/videos` | 1080P 视频生成 |
| **视频** | **Muse Video** | 720P · `POST /v1/videos` | 轻量视频生成 |
| **图片** | **GPT Image 2 / 2.5 / 2.6** | 1K / 2K · `/v1/images/*` | 文生图、参考图编辑 |
| **图片** | **Gemini Image / Nano Banana 3** | 1K / 2K · `/v1/images/*` | 多参考图生成与编辑 |
| **文本** | **GPT-6.1 / 6.2 / 6.3 · DeepSeek V4.1** | `/v1/chat/completions` · `/v1/messages` | OpenAI / Anthropic 双协议兼容、多模态理解 |

> 运行 `python examples/python/generate_video.py --list-models` 或 `node examples/node/generate_video.mjs --list-models` 可免密钥拉取实时目录与完整参数约束。

## 仓库目录

```text
.
├── examples/
│   ├── curl/quickstart.sh           # cURL 快速调用（目录查询 / 账户校验 / 创建任务）
│   ├── python/
│   │   ├── generate_video.py        # Python CLI（查询实时模型 / 上传参考图 / 幂等提交 / 轮询 / 下载 MP4）
│   │   ├── batch_videos.py          # JSON 批量分镜并发生成脚本（支持断点续跑与防重扣）
│   │   └── tasks.example.json       # 批量分镜配置模板
│   └── node/
│       └── generate_video.mjs       # Node.js 18+ 零依赖 ESM 示例
└── plugins/
    └── zizi/
        ├── README.md                # 字字动画插件安装与配置说明
        └── video_plugin_yingya/     # 官方字字动画视频插件 v1.1.2 源码
```

---

## 快速开始

### 1. 免密钥查看当前在售视频模型与规格

所有公开在售模型、分辨率、时长、画幅及实时积分价均可通过公开目录查询：

```bash
curl -sS https://api.yingyaaigc.com/v1/pricing
```

或直接运行本仓库脚本列出全部视频模型：

```bash
# Python
cd examples/python
pip install -r requirements.txt
python generate_video.py --list-models

# Node.js 18+（无需安装依赖）
cd examples/node
node generate_video.mjs --list-models
```

### 2. 配置 API Key 并生成第一条视频

在 [影芽 API 密钥页](https://yingyaaigc.com/keys) 创建密钥（`sk-` 开头），参考 `.env.example` 配置环境变量：

```bash
export YINGYA_API_BASE="https://api.yingyaaigc.com/v1"
export YINGYA_API_KEY="sk-your-api-key"
```

提交任务并自动轮询下载 MP4（将 `<MODEL_ID>` 替换为上一步查到的 `modelName`）：

```bash
# Python（支持本地参考图自动经 /v1/assets 中转）
python examples/python/generate_video.py \
  --model "<MODEL_ID>" \
  --prompt "海边日落，镜头缓慢推近，电影质感自然光" \
  --ratio "16:9" \
  --output output.mp4

# 携带本地参考图
python examples/python/generate_video.py \
  --model "<MODEL_ID>" \
  --prompt "保持主体外观一致，镜头缓慢右移" \
  --ref-file ./reference.png \
  --output output_ref.mp4

# Node.js 18+
node examples/node/generate_video.mjs \
  --model "<MODEL_ID>" \
  --prompt "海边日落，镜头缓慢推近，电影质感自然光" \
  --ratio "16:9" \
  --output output.mp4
```

### 3. 批量分镜并发生成

适合短剧分镜或批量素材制作，内置基于任务内容的稳定 `Idempotency-Key`，中断重跑时自动跳过已完成文件并避免重复扣费：

```bash
python examples/python/batch_videos.py \
  --input examples/python/tasks.example.json \
  --model "<MODEL_ID>" \
  --concurrency 2 \
  --output-dir outputs
```

---

## 核心 API 接口速览

Base URL：`https://api.yingyaaigc.com/v1` ｜ 鉴权请求头：`Authorization: Bearer sk-...`

| 接口 | 说明 |
| :--- | :--- |
| `GET /v1/pricing` | 实时查询模型、分辨率/时长/参考素材规格与积分价（公开模型免鉴权；携带密钥含专属分组） |
| `GET /v1/models` | 返回当前 API Key 有权调用的模型 ID 列表 |
| `GET /v1/models/health` | 返回近 24 小时历史调用成功率与平均耗时（只读观测，不消耗积分） |
| `GET /v1/account` | 验证密钥有效性并查询账户可用积分与分组信息 |
| `POST /v1/assets` | 上传本地参考素材并返回临时公网签名 URL（任务结束后自动清理，最长 2 小时） |
| `POST /v1/videos` | 创建异步视频生成任务，建议携带 `Idempotency-Key` 防止超时重试重复扣费 |
| `GET /v1/videos/{id}` | 查询异步视频任务状态与进度 |
| `GET /v1/videos/{id}/content` | 下载成片 MP4（302 跳转直下，云端保留 1 天，请及时落盘） |

> 完整接口规范（含图片生成/编辑与文本对话协议）请查阅 [在线 API 文档](https://yingyaaigc.com/api-docs)、[`llms.txt`](https://yingyaaigc.com/llms.txt) 或 [`openapi.yaml`](https://yingyaaigc.com/openapi.yaml)。

---

## 字字动画（TypeTale 9.0+）视频插件

本仓库 [`plugins/zizi/video_plugin_yingya`](plugins/zizi/video_plugin_yingya) 提供完整的官方客户端源码（`v1.1.2`）：

- 全 Schema 驱动实时同步影芽在售模型、分辨率/画幅/时长、音频开关与多模态参考上限
- 内置任务日志与断网补下，不重复触发扣费
- 支持 SHA256 校验一键在线热更新

详细安装与使用说明见 [`plugins/zizi/README.md`](plugins/zizi/README.md)。

---

## 开源协议

本仓库中的所有示例脚本与客户端插件代码均基于 [MIT License](LICENSE) 开源。
