# AI智能识别（AgentRecognize）

> **状态：v3.0.0 已实现，待你在真实 MoviePilot 环境验收。**
>
> 本仓库是独立插件项目；三个上游源码快照位于同级的 `~/Documents/Projects/`。

`AI智能识别`（项目代号 AgentRecognize）是面向 **MoviePilot V3** 的影视识别增强插件，作者 Piean，声明最低宿主版本 `>=3.0.0`。

- GitHub 插件源：<https://github.com/Piean/MoviePilot-Plugins/>
- 在 MP 中把 `PLUGIN_MARKET` 加入 `https://github.com/Piean/MoviePilot-Plugins/` 后，可在插件市场在线搜索并安装；也可把仓库目录配置为 `PLUGIN_LOCAL_REPO_PATHS` 离线安装。

## 已实现的行为

- 多个 OpenAI 兼容模型按数组顺序排列；每个模型有独立启用开关，只调用已启用且配置完整的模型。
- 全局只有一个失败重试次数（默认 0）；每个启用模型最多尝试 `1 + retry_count` 次，当前模型耗尽才换下一个。
- 一次模型请求同时返回豆瓣 mediainfo、TMDB mediainfo 及 `same_media`（是否同一影视）。
- 模型判定 `same_media=true` 后，只按当前 MP 原生识别源（豆瓣或 TMDB）的精确 ID 调用 MP 模块识别一次；**MP 识别失败不重试或切换模型，交回 MP 自己的规则**。
- `language` 对经过 AI 双源流程的结果生效：用主来源候选的目标语言文字覆盖 MP 结果中的 `title`、`overview`。
- 不做插件级结果缓存；使用 MP 的 `cache=True` 由 MP 管理精确 ID 来源缓存。
- 默认 `trigger_scope=manual` 仅接管用户手动识别 / 手动整理，订阅下载与后台自动化不调用模型；可选 `scope_paths` 限定只处理媒体库 / 存储目录内文件。
- 保存最近 50 条模型尝试摘要并提供状态页；不保存 API Key/完整提示词。
- Vue 联邦配置页 + 状态页，复用宿主 Vuetify，已构建到插件目录 `dist/assets/`。

## 文件入口

- 插件后端：[plugins.v3/agentrecognize/__init__.py](plugins.v3/agentrecognize/__init__.py)
- 插件说明：[plugins.v3/agentrecognize/README.md](plugins.v3/agentrecognize/README.md)
- 插件元数据：[package.v3.json](package.v3.json)
- 配置页：[Config.vue](plugins.v3/agentrecognize/src/components/Config.vue)
- 状态页：[Page.vue](plugins.v3/agentrecognize/src/components/Page.vue)
- 本地测试：[tests/run_local.py](tests/run_local.py)

## 设计与分析

- [MP V3 识别调用参数与扩展点分析](docs/MP-识别调用参数分析.md)
- [AgentRecognize 详细设计方案](docs/详细设计方案.md)
- [源码快照与依据](docs/源码快照与依据.md)

## 本地验证

环境要求：Python 3.12+（宿主 MoviePilot v3 的要求随宿主版本）。后端只使用 Python 标准库与宿主已有的 `httpx2`，没有额外 Python 依赖。

```bash
python tests/run_local.py
```

测试覆盖配置顺序、启用开关、全局限重试、单请求双源 JSON、`same_media`、不重试 MP 失败、旁路防递归、v3.0.0 导入路径、最近记录和前端产物静态检查。

前端重新构建（开发时需要 Node/pnpm）：

```bash
cd plugins.v3/agentrecognize
pnpm install
pnpm build
```

## 安装

将 `plugins.v3/agentrecognize/` 目录复制为 MoviePilot 插件目录下的 `agentrecognize/`，让宿主扫描插件。仓库根目录另有 `package.v3.json` 与 `icons/AgentRecognize.png`，可按官方插件源格式使用。

> 如果同时启用其它会覆盖 `recognize_media` 的插件（例如 ChatGPT 识别增强、IMDb Source），请留意识别竞争；本插件 `plugin_order=10`，会在它们之前尝试并可能先返回结果。

---

## 第二个插件：115 STRM同步助手（P115StrmSync）

绑定 MP 设置 → 存储里的内置 `u115`（不保存 Cookie），提供多实例 115↔本地 STRM 增量同步。支持 115→本地生成 STRM、本地→115 上传后本地变 STRM、更新时间游标、MP整理目标目录事件近实时、本地 watchfiles、同目录附件下载、自动刮削、目录差异对比和总览。

- 插件目录：[plugins.v3/p115strmsync](plugins.v3/p115strmsync)
- 说明：[P115StrmSync README](plugins.v3/p115strmsync/README.md)
- 设计：[P115StrmSync 设计](docs/P115StrmSync设计.md)
