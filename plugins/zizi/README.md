# 影芽视频插件（字字动画 / TypeTale 9.0+）

本目录为 **影芽（YingYa AIGC）** 官方开源的字字动画（TypeTale 9.0+）视频生成插件源码（当前版本 `v1.1.2`）。

## 主要特性

- **全 Schema 驱动实时同步**：自动拉取 `GET /v1/pricing` 与分组权限，实时适配最新在售视频模型、阶梯积分价、分辨率、画幅比例、时长区间、音频开关及多模态参考素材上限。
- **防重复扣费与断网补下**：创建任务自动携带 `Idempotency-Key`；内置 SQLite 任务日志与补下能力，断网或软件重启后可按原任务 ID 继续查询和下载成片，不重复发起扣费任务。
- **连接测试与积分可视化**：通过 `GET /v1/account` 校验 API Key 状态并实时显示可用积分。
- **SHA256 校验一键在线更新**：支持在插件设置面板内直接检测并更新到最新版本。

## 安装方式

### 方式一：直接下载安装包（推荐）

1. 从本仓库 [Releases](https://github.com/PRINTFome/yingya-video-toolkit/releases) 或影芽文档页（`https://yingyaaigc.com/api-docs`）下载 `video_plugin_yingya.zip`。
2. 解压后得到 `video_plugin_yingya/` 文件夹，放入字字动画的插件目录：
   `<字字动画安装目录>/_internal/plugins/video_plugins/video_plugin_yingya`
3. 重启字字动画，在视频插件列表中选择 **「影芽视频插件」**。

### 方式二：从源码安装

将本目录下的 `video_plugin_yingya/` 完整复制到 `<字字动画安装目录>/_internal/plugins/video_plugins/` 下并重启软件。

## 配置步骤

1. 在影芽控制台获取 API Key：`https://yingyaaigc.com/keys`
2. 在插件配置面板粘贴 API Key（`sk-` 开头），默认网关地址保持 `https://api.yingyaaigc.com`。
3. 点击 **测试连接 / 刷新模型**，即可选择模型、分辨率、画幅与时长开始生成。

## 相关链接

- 影芽官网：`https://yingyaaigc.com`
- 模型广场与公开定价：`https://yingyaaigc.com/pricing`
- 完整 API 文档：`https://yingyaaigc.com/api-docs`
