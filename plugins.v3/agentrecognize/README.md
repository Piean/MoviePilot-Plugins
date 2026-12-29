# AI智能识别（AgentRecognize）

MoviePilot V3 插件，声明最低宿主版本 `>=3.0.0`。当前版本 3.1.2。

## 工作方式

1. 按数组顺序遍历**已启用**的 OpenAI 兼容模型。
2. 每个模型一次请求返回：
   - `douban`：豆瓣 mediainfo；
   - `tmdb`：TMDB mediainfo；
   - `same_media`：模型对两份 mediainfo 是否指向同一影视的判断。
3. 模型阶段失败（网络/响应格式错误、必要字段缺失、`same_media=false` 等）时，当前模型按全局 `retry_count` 重试；重试耗尽后使用下一个已启用模型。
4. 模型阶段成功后，只按当前请求的原生识别源（豆瓣或 TMDB）取其精确 `media_id` 调用 MP 模块识别一次。
5. **MP 精确识别失败时不再重试/切换模型**，直接交回 MP 自己的识别/兜底规则。
6. `language` 同时控制模型候选和最终结果的展示标题/简介语言：MP 精确识别成功后，用模型主来源候选的目标语言 `title`、`overview` 覆盖 MP 返回结果的这两个展示字段；身份、ID、类型、季集、图片等核心字段仍来自 MP。`mp_fallback` 模式下若 MP 原生直接成功、未调用模型，则原样返回 MP 结果，不改变其文字语言。

本插件不实现自己的结果缓存；MP 的精确 ID 来源查询使用 `cache=True`，由 MP 自身管理缓存。插件只保存最近 50 条模型尝试摘要用于状态页。

## 配置

- `enabled`：插件总开关
- `mode`：
  - `ai_first`：AI 优先，失败回退 MP 原生
  - `mp_fallback`：先探测 MP 原生模块，失败后才走模型层
  - `mp_title_mismatch`（MP识别不符合时优化）：先由 MP 原生识别；仅当 MP 返回的主标题语言与插件 `language` 不符时，才触发 AI 双源识别并用精确 ID 再次调用 MP；AI 未成功时保留 MP 原生结果
- `language`：`zh` 简体中文 / `en` 英文
- `trigger_scope`：
  - `manual`（默认）：接管用户手动识别 / 手动整理的手动入口；
  - `manual_recognize`：只接管 MP 文件管理手动「识别」按钮触发的文件识别（`app.api.endpoints.media.recognize_file` / `recognize_file2`）；手动整理、标题识别、订阅和后台自动化都不触发。复用 MP 原有识别按钮，不新增独立菜单；
  - `all`：对所有影视识别生效（含订阅自动化）。
- `scope_paths`：媒体库 / 存储目录白名单（每行一个）；留空不限制路径，填写后只处理位于这些目录下的文件
- `retry_count`：全局唯一重试次数，0–5，默认 `0`；每个已启用模型最多尝试 `1 + retry_count` 次
- `models`：有序模型数组；每项包含 `name`、`enabled`、`base_url`、`api_key`、`model`
  - 只有 `enabled=true` 且配置完整的模型会被调用
  - 数组顺序即优先级；禁用模型保留当前位置，不影响启用模型相对顺序

### 模型提供商与联网搜索

每个模型选择提供商后自动带入 Base URL 和该提供商的联网搜索参数，可单独开关「联网搜索」：

| 提供商 | Base URL | 联网搜索请求参数 |
| --- | --- | --- |
| DeepSeek | `https://api.deepseek.com/v1` | `tools: [{"type":"deepseek_web_search"},{"type":"deepseek_read_url"}]` |
| 智谱 BigModel | `https://open.bigmodel.cn/api/paas/v4` | `tools: [{"type":"web_search","web_search":{"enable":true,"search_engine":"search_pro","search_result":true,"count":5}}]` |
| OpenAI | `https://api.openai.com/v1` | `web_search_options: {"search_context_size":"medium"}`（仅搜索模型支持） |
| 阿里云百炼 / 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `enable_search: true` + `search_options: {"search_strategy":"agent"}` |
| Kimi / Moonshot | `https://api.moonshot.cn/v1` | `tools: [{"type":"builtin_function","function":{"name":"$web_search"}}]` |
| 自定义 | 手动填写 | 不附加联网搜索参数 |

开启联网搜索时不再发送 `response_format`，避免 DeepSeek 等服务商返回 400；模型返回仍由提示词约束为 JSON。以 DeepSeek 联网工具为例，需使用支持该工具的模型（如 `deepseek-flash`）。

参考文档：[DeepSeek 联网工具](https://api-docs.deepseek.com/zh-cn/guides/web_tools/)、[智谱联网搜索](https://docs.bigmodel.cn/cn/guide/tools/web-search.md)、[OpenAI Web search](https://developers.openai.com/api/docs/guides/tools-web-search)、[阿里云百炼 Web search](https://www.alibabacloud.com/help/en/model-studio/web-search)、[Kimi $web_search](https://platform.kimi.ai/docs/guide/use-web-search)。

## 行为边界

- 只处理影视（电影、电视剧）；音乐请求直接放行给 MP。
- 请求已带显式 `media_id`，或 `meta` 已带完整 `media_source + media_id` 时直接放行，不用 AI 覆盖已有身份。
- 当前 `media_source` 不是豆瓣或 TMDB（例如 Bangumi、IMDb）时直接放行。
- 不使用 `NameRecognize` 事件；通过 `get_module()` 提供 `recognize_media` / `async_recognize_media` 模块入口。
- 与其它识别增强插件共用 `recognize_media` 模块时，先返回有效结果者优先。请避免同时启用多个会竞争同一请求的 AI 识别插件。

## 安装/开发

插件目录：`plugins.v3/agentrecognize/`。

- 后端：复制到 MoviePilot 插件目录的 `agentrecognize/`。
- 前端：`dist/assets/remoteEntry.js` 是预构建联邦组件，同时暴露 `Config` 与 `Page`。修改 `src/` 后重新构建：

```bash
cd plugins.v3/agentrecognize
pnpm install
pnpm build
```

测试：

```bash
python tests/run_local.py
```

需要 Python 3.12+；宿主实际运行要求与 MoviePilot v3 一致（当前 v3 要求 Python >=3.14）。


## v3.1.2 trigger_scope=manual_recognize

MP 的文件管理弹出菜单目前是宿主前端写死的（文件列表代码直接硬编码了识别/刮削/重命名/整理/删除），没有插件扩展点，因此不能由插件单独新增一个“AI识别”菜单项。本版本复用 MP 文件管理原有的「识别」按钮：

- 触发范围选择「手动识别（仅 MP 文件管理「识别」按钮）」；
- 点击 MP 文件管理的「识别」时，调用栈为 `app.api.endpoints.media.recognize_file`（或 API_TOKEN 入口 `recognize_file2`）；只有这个调用栈会被放行进入 AI 识别流程；
- AI 识别成功后，仍按现有逻辑调用 MP 精确识别（`cache=True`），由 MP 形成/更新识别缓存，之后 MP 原生识别再识别同一文件也能命中；
- 订阅、下载监控、手动整理、手动的标题识别/识别测试等其他入口不触发 AI 识别；
- 选择 `all` 时行为与之前相同；选择 `manual` 时仍是原来的全部手动入口。
