# AI 双源识别（AgentRecognize）

MoviePilot V3 插件，声明最低宿主版本 `>=3.0.0`。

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
- `mode`：`ai_first`（AI 优先，失败回退 MP 原生）或 `mp_fallback`（先探测 MP 原生模块，失败后才走模型层）
- `language`：`zh` 简体中文 / `en` 英文
- `retry_count`：全局唯一重试次数，0–5，默认 `0`；每个已启用模型最多尝试 `1 + retry_count` 次
- `models`：有序模型数组；每项包含 `name`、`enabled`、`base_url`、`api_key`、`model`
  - 只有 `enabled=true` 且配置完整的模型会被调用
  - 数组顺序即优先级；禁用模型保留当前位置，不影响启用模型相对顺序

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
