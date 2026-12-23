# MP V3 媒体识别调用参数与扩展点分析

分析对象：`MoviePilot` v3 分支快照 `9009f92f7de2fbf0f7797054eced5a6c2232b791`（`v3.3.9`），并对照了 `v3.0.0` 的同名实现。以下路径均指快照 `~/Documents/Projects/MoviePilot`。

## 一、结论速览

| 需求 | 是否可行 | 推荐方式 |
| --- | --- | --- |
| 按豆瓣原生 ID 精确识别 | 可行 | `MediaChain.recognize_media(media_source=MediaSource.Douban, media_id="1292052", ...)` |
| 按 TMDB 原生 ID 精确识别 | 可行 | `MediaChain.recognize_media(media_source=MediaSource.TMDB, media_id="278", mtype=MediaType.MOVIE, ...)` |
| 按 IMDb ID 精确识别 | 可行，但需区分路径 | V3 自带 `MediaSource.IMDb` 模块：`media_source=MediaSource.IMDb, media_id="tt0111161"`；也可使用 MP 现有的 `match_doubaninfo(imdbid=...)` / `match_tmdbinfo(imdbid=...)` 做桥接查询 |
| 识别结果直接回填精确身份 | 可行 | 插件通过 `get_module()` 覆盖 `recognize_media`，返回完整的 `MediaInfo`（含 `media_source + media_id`）并短路宿主原生模块 |
| 在识别发生之前取得完整文件元数据 | 可行 | 在模块层的 `recognize_media` 入参中取得 `meta: MetaBase`，而不是只依赖 `NameRecognize` 事件的标题字符串 |

**核心结论：不要只做 `NameRecognize` 事件插件。** 当前 V3 的 `NameRecognize` 返回合同只接收 `name / year / season / episode`，不接收也不回传 `media_source + media_id`；而模块层的 `recognize_media` 覆盖点同时具备「进入识别前」「拿到完整 `MetaBase`」「可返回完整 `MediaInfo`」三项能力，能覆盖自动整理、手动识别、手动整理等全部走媒体识别链的入口。

## 二、统一识别入口与参数

### 2.1 `MediaChain.recognize_media` / `async_recognize_media`

同步入口位于 `app/chain/_recognition.py` 的 `L802-L839`，异步入口位于 `L841-L878`。签名（当前 v3.3.9，v3.0.0 同样存在）：

```python
def recognize_media(
    meta: Optional[MetaBase] = None,
    mtype: Optional[MediaType] = None,
    media_source: Optional[MediaSource] = None,
    media_id: Optional[str] = None,
    episode_group: Optional[str] = None,
    cache: bool = True,
    share_meta: Optional[MetaBase] = None,
    music_type: Optional[str] = None,
) -> Optional[MediaInfo]:
```

| 参数 | 语义 | 精确 ID 调用时怎么传 |
| --- | --- | --- |
| `media_source` | 请求级来源，必须是规范 `MediaSource` 或可被 `normalize_media_source` 识别的值 | 必传，且必须与 `media_id` 成对 |
| `media_id` | 该来源的原生 ID，非空、非 `"0"` 的字符串 | 豆瓣传数字串；TMDB 必须为纯数字串；IMDb 必须为 `tt` + 数字 |
| `mtype` | 电影 / 电视剧 / 音乐等媒体类型 | **强烈建议必传**。TMDB 的同一整数在不同类型下可能是两个条目，显式 `mtype` 可避免错误查询和额外消歧 |
| `meta` | 解析后的片名、年份、季集、资源信息；来源模块可读取它补充季集和消歧 | 可以省略，但本插件会传 `copy.deepcopy(meta)`，避免来源模块回写原始对象的主身份 |
| `episode_group` | TMDB 剧集组；用于把文件季集映射到另一套分组编号 | 原样传递；为空时不传或传 `None` |
| `cache` | 是否允许来源模块使用/写入其识别缓存 | 精确 ID 查询建议为 `True`，命中缓存仍会校验来源格式；需要强制刷新时传 `False` |
| `share_meta` | 共享识别用的原始线索元数据 | 精确 ID 查询不使用；有 `media_source/media_id` 时共享识别不会启用 |
| `music_type` | 音乐实体类型（单曲/专辑等） | 本插件只处理影视，不涉及 |

当 `media_source` 与 `media_id` 同时提供时，`_build_recognition_plan` 会把它们解析成规范身份；`identity_valid` 要求二者同时有效。若只传 `media_source` 或只传 `media_id`，会返回 `None` 并记录「需要同时提供有效的 media_source 和 media_id」。

一旦给出完整身份：

- `_can_use_media_recognize_share` 返回 `False`（见 `app/chain/_recognition.py` 的 `L545-L559`），不会发起共享识别查询/上报；
- `_recognize_with_fallback_by_meta` 会跳过名称辅助识别，直接调用 `recognize_media`（见 `app/chain/media/recognition.py` 的 `L417-L432`）。

### 2.2 `recognize_by_meta` 与 v3 最低版本差异

`app/chain/media/recognition.py`：

- 当前 v3.3.9：`recognize_by_meta(..., *, media_id=None)`（`L318-L352`）支持精确 ID，并在内部转到 `recognize_media`；
- `v3.0.0`：`recognize_by_meta` **没有 `media_id` 参数**，只有 `recognize_media` 接受 `media_source + media_id`。

因此，为了兼容到 v3.0.0，本插件应统一使用 `recognize_media` / `async_recognize_media` 进行精确 ID 查询，不要依赖 `recognize_by_meta(..., media_id=...)`。

### 2.3 名称识别与自动链路的关系

自整理 / 手动识别一般会走：

1. `recognize_by_meta` / `async_recognize_by_meta` 构造识别计划；
2. `select_recognize_source` 按系统开关决定「原生来源」与「名称辅助识别」的顺序（`app/chain/media/plugin.py` 的 `L63-L83`、`L215-L227`）；
3. 原生分支调用 `recognize_media` → `run_module("recognize_media", ...)` → 各来源模块（`app/chain/_recognition.py` 的 `L626-L654`）；
4. 只有当原生/辅助结果都没有有效远端身份时，才发送 `ChainEventType.MediaRecognize` 让插件做结果补充（`L667-L724`、`L1024-L1057`）。

`app/chain/media/plugin.py` 的 `L361-L412` 可以看到 `NameRecognize` 的返回合同：只读取 `name / year / season / episode`，并且当模型返回的名称和年份与原解析完全一致时，`_prepare_video_help_meta` 会认为「无需重新识别」而返回 `None`。这会造成两个问题：

- 模型识别出的豆瓣/TMDB ID 无从传给宿主；
- 如果 MP 原解析片名正确但原生来源仍失败，模型返回同名同年的正确结果反而不会触发重新识别。

所以 `NameRecognize` 适合校名类插件（例如官方的 ChatGPT 插件只做这个），不适合本插件的「模型双源判定 + 精确 ID 回填」。

## 三、豆瓣 / TMDB / IMDb 的具体识别能力

### 3.1 豆瓣模块

`app/modules/douban/__init__.py`：

- 入口 `recognize_media` 在 `L1184-L1222`，异步入口在 `L1224-L1262`；
- 非音乐请求、且传入了 `media_source != MediaSource.Douban` 时直接返回 `None`；
- `media_id` 直接作为 `doubanid` 传给详情查询；
- 只传 `media_id` 时也可用 `mtype` 确定电影/电视剧；不传 `mtype` 且 `meta.type` 未知时，会按「电影优先、失败再电视剧」尝试（`_douban_detail_order`，`L1264` 附近）；
- 返回 `MediaInfo` 的 `media_source=MediaSource.Douban`、`media_id=<豆瓣ID>`，同时带 `douban_info` 原始详情、`douban_id` 标题、年份、别名、季集等投影字段。

**调用示例（同步）：**

```python
mediainfo = self.chain.recognize_media(
    meta=copy.deepcopy(meta),
    mtype=MediaType.MOVIE,
    media_source=MediaSource.Douban,
    media_id="1292052",
    episode_group=episode_group,
    cache=True,
)
```

### 3.2 TMDB 模块

`app/modules/themoviedb/__init__.py`：

- 识别计划校验在 `_build_recognize_plan`（`L366-L394`）：显式 `media_id` 必须是纯数字，且 `media_source` 必须是 `MediaSource.TMDB`（否则该模块不响应）；
- 同步 `recognize_media` 在 `L1172-L1200`，异步在 `L1202-L1232`；
- 有显式 `mtype` 时直接按对应类型查详情；无 `mtype` 且无法从 `meta` 判断时，会同时查询电影和电视剧并通过元数据消歧（`L545` 附近）；
- `media_id` 会写入 `meta.media_source/meta.media_id`（`_load_recognize_cache`，`L396-L405`），所以调用方**应传元数据副本**，不要让它污染外层请求的原始 `meta`；
- 返回的 TMDB `MediaInfo` 通常带 `tmdb_id`，并在详情有 `external_ids.imdb_id` 时投影出 `imdb_id`（`app/domain/projection/tmdb.py` 的 `L164-L170`）。这可用于状态记录或后续扩展，但按用户纠正后的流程，插件不再用 IMDb 做额外的本地双源一致性判断；
- `episode_group` 会被透传到剧集组查询逻辑（`L860-L937` 附近）。

**调用示例（异步）：**

```python
mediainfo = await self.chain.async_recognize_media(
    meta=copy.deepcopy(meta),
    mtype=MediaType.TV,
    media_source=MediaSource.TMDB,
    media_id="108545",
    episode_group=episode_group,
    cache=True,
)
```

### 3.3 IMDb：两种可用方式

**方式 A：直接作为内置影视来源识别。** V3 自带 `app/modules/imdb/__init__.py`，v3.0.0 也存在。其 `_recognition_plan`（当前版本 `L243-L270`，v3.0.0 同名函数存在于文件中）在显式 ID 时要求：

- `media_source == MediaSource.IMDb`；
- `media_id` 符合 `tt` + 数字格式；
- `mtype` 非音乐；`meta` 可以省略。

因此可用：

```python
await self.chain.async_recognize_media(
    mtype=MediaType.MOVIE,
    media_source=MediaSource.IMDb,
    media_id="tt0111161",
    cache=True,
)
```

**方式 B：把 IMDb ID 桥接到豆瓣 / TMDB。**

- `ChainBase.match_doubaninfo(name, imdbid=..., mtype=..., year=..., season=...)` 在当前版本存在（`app/chain/base.py` 的 `L397-L453`），v3.0.0 的对应封装也已经带有 `imdbid` 参数（v3.0.0 `app/chain/base.py` 的 `L272-L326`）；豆瓣模块在 `imdbid` 非空时优先走 `豆瓣 API /movie/imdb/<imdbid>` 查询并返回匹配信息（`app/modules/douban/__init__.py` 的 `L1836-L1890`）。
- `ChainBase.match_tmdbinfo(..., imdbid=...)` 在当前版本存在（`L455-L511`），用于 TMDB 的 IMDb 精确查找。
- **v3.0.0 的 `match_tmdbinfo` 没有 `imdbid` 参数**（已核对 v3.0.0 的 `app/chain/base.py` `L328-L350` 和 `app/modules/themoviedb/__init__.py` 中的函数签名），所以兼容到最低版本时，必须对 `match_tmdbinfo` 做签名/能力探测，不能直接依赖它一定支持 `imdbid`。豆瓣侧则可以直接使用 `match_doubaninfo(imdbid=...)`。

**本插件最终方案：** 两个模型输出来源固定为豆瓣 + TMDB；模型负责判断两者是否为同一影视，插件信任模型返回的 `same_media` 后才按当前原生识别源调用 MP。IMDb 参数与桥接能力在这份分析中保留供参考，但不是当前流程的必需步骤，也不要求第三源验证。

## 四、为什么选 `get_module()` 覆盖模块方法

### 4.1 插件模块分发规则

`app/runtime/extensions/module/contracts.py` 的 `L134-L145`：

```python
"recognize_media": ModuleMethodContract(
    family="media-recognition",
    input_contract="MediaRecognitionRequest",
    result_contract="MediaInfo | None",
    aggregation=ModuleResultAggregation.FIRST_NON_EMPTY,
    required_parameters=("meta", "mtype", "media_source", "media_id", "episode_group", "cache"),
    # public_to_plugins=True, plugin_short_circuit=True 为默认值
)
```

`app/runtime/extensions/module/dispatcher.py` 的 `_dispatch`（`L276-L318`）：

1. 先调用 `execute_plugin_modules("recognize_media", ...)`；
2. 插件返回非空有效结果时，因 `plugin_short_circuit` 为真，直接返回该 `MediaInfo`，**不再调用宿主系统模块**（`L306-L313`）；
3. 如果插件返回 `None` 或空结果，再调用 `execute_system_modules`，即内置 Douban / TMDB / IMDb 等模块。

这套合同在当前 v3.3.9 与 v3.0.0 中都已存在（已核对两边 `contracts.py`、`dispatcher.py`）。

### 4.2 插件写法

```python
def get_module(self) -> dict[str, Any]:
    if not self.get_state():
        return {}
    return {
        "recognize_media": self.recognize_media,
        "async_recognize_media": self.async_recognize_media,
    }
```

`get_module()` 本身自 V3 早期就存在；当前 v3.3.9 的插件管理器只对 `get_state()==True` 的插件收集模块方法（`app/runtime/extensions/plugin/projection.py` 的 `L129-L151`）。插件返回的 `MediaInfo` 应具备有效 `media_source + media_id`，否则外层 `_RecognitionOutcome.decide` 不会把它当完整命中。

### 4.3 与其他识别插件的优先级

- 多个插件都声明 `recognize_media` 时，按插件装载顺序执行；插件 `plugin_order` 较小的先加载（`app/runtime/extensions/plugin/catalog.py` 的 `L114`、`L224`）；
- `FIRST_NON_EMPTY` 使先返回有效结果者胜出。官方 ChatGPT 插件 `plugin_order=15`，官方 IMDb Source 插件 `plugin_order=22`；本项目应设更小的值（建议 `plugin_order=10`）；
- 仍需提醒用户：**不要与已开启的 ChatGPT 识别增强 / IMDb 来源识别等其他 AI 识别插件同时抢同一请求**；至少它们的优先级低于本插件或停用。特别是 `RECOGNIZE_PLUGIN_FIRST` 打开时，ChatGPT 的 `NameRecognize` 处理器可能在原生识别前先跑，造成重复调用模型。

## 五、按用户纠正后的调用流程（参数层面）

> 2026-12-23 用户纠正：同一个模型一次返回豆瓣与 TMDB 两份 mediainfo，并由模型输出 `same_media`（是否同一影视）。只有模型判定为同一影视后，插件才按**当前原生识别源**的精确 ID 调用 MP；插件不在本地再对两个来源做二次比对，也不要求两个来源都调用 MP。

例如当前原生识别源是豆瓣时，使用模型返回的 `douban.media_id`；当前原生识别源是 TMDB 时，使用 `tmdb.media_id`：

```python
primary = response.douban if target_source == MediaSource.Douban else response.tmdb
self.chain.run_module(
    "recognize_media",
    meta=prepared_meta_copy,          # 用主来源候选的类型/季集准备，不污染外层
    mtype=primary_type,               # 主来源候选的 movie / tv
    media_source=target_source,       # 当前原生识别源：Douban 或 TMDB
    media_id=primary.media_id,        # 主来源候选的精确 ID
    episode_group=episode_group,
    cache=True,
)
```

异步入口对应 `await self.chain.async_run_module("async_recognize_media", ...)`。

> 本插件声明了 `recognize_media`，从插件内部调用 MP 来源模块时必须带进程内重入旁路令牌，否则会再次进入本插件并无限递归。带旁路令牌时本插件的 `recognize_media` 立即返回 `None`，让分发器继续走到 MP 系统模块；调用返回后再恢复令牌。
>
> 内部使用参数完全相同的 `run_module("recognize_media", ...)` / `async_run_module("async_recognize_media", ...)`，而不是 `MediaChain.recognize_media`，可以避免在插件内部额外触发一次共享识别查询/上报和分类收尾；外层进入插件的那次识别链会在插件返回结果后统一收尾。

## 六、不能直接用于本需求的扩展点

| 扩展点 | 能力 | 局限 |
| --- | --- | --- |
| `NameRecognize` + `NameRecognizeResult` | 在原生识别失败或系统开启插件优先时被调用，可修正标题/年份/季集 | 只回传标题要素；无来源 ID 回传；同名同年时宿主视为无需重识别；只拿得到 `title` 字符串，拿不到完整 `MetaBase`；有 15 秒响应约束的旧 FAQ 说明 |
| `MediaRecognize` 链式事件 | 原生模块没有有效身份时，可把标准 `mediainfo` 返回给宿主 | 只在原生失败后触发；事件载荷只有 title/year/season/type/source/id，没有文件元数据全量；直接给结果，不会按要求以精确 ID 再触发 MP 模块查询 |
| `match_tmdbinfo` / `match_doubaninfo` | 可按标题、IMDb 等做匹配，返回匹配信息字典 | 返回的是匹配信息而非完整标准 `MediaInfo`；仍是「搜索」，不是按来源原生 ID 直接取详情；v3.0.0 的 TMDB 版本没有 `imdbid` 入参 |
| `get_module` 覆盖 `recognize_media` | 进入全部识别前拿到完整 `meta`；可调用 MP 精确 ID 查询；可返回完整 `MediaInfo`；返回非空可短路原生模块 | 需要重入保护，且与其它覆盖 plugins 存在优先级竞争；仍以 `meta` 中解析出的元数据为输入（没有额外文件路径/文件大小上下文） |

## 七、v3 最低版本兼容结论

已核对 v3.0.0：

- `MediaChain.recognize_media` 已含 `media_source`、`media_id`、`episode_group` 参数（`app/chain/_recognition.py` 的 `L595-L664`）；
- `app/runtime/extensions/module/contracts.py` 已登记 `recognize_media` 并默认允许插件覆盖；
- `get_module()` 已存在于 `_PluginBase`（v3.0.0 的 `app/plugins/__init__.py` 的 `L194`）；
- 异步宿主会调用 `async_run_module("async_recognize_media")`，插件应同时提供同步和异步入口；
- 但 v3.0.0 没有 `app.sdk.plugin` 包，`_PluginBase` 在 `app.plugins`；v3.3.9 则相反（`app.sdk.plugin._PluginBase` 已迁移）。因此需要兼容导入：

```python
try:
    from app.sdk.plugin import _PluginBase
except ImportError:  # MoviePilot 3.0.x
    from app.plugins import _PluginBase
```

- v3.0.0 的 `recognize_by_meta` 没有 `media_id` 关键字参数；不要依赖它。
- `get_render_mode` 与 Vue 联邦配置页的扩展点在 v3.0.0 的 `_PluginBase` 已存在；官方 `MediaOverviewEnhancer` 也声明最低 `>=3.0.0` 并以 Vue 模式渲染，可作为可行性的旁证。

综上，**实现目标可定在 `system_version: ">=3.0.0"`**；但实施前需用兼容导入与主机能力探测锁定这两端的差异。

## 八、源码依据索引

- 识别统一入口与参数：`MoviePilot/app/chain/_recognition.py` L595-L1091
- 识别顺序与名称辅助：`MoviePilot/app/chain/media/plugin.py` L63-L83、L215-L460
- 豆瓣模块：`MoviePilot/app/modules/douban/__init__.py` L995-L1270、L1836-L1890
- TMDB 模块：`MoviePilot/app/modules/themoviedb/__init__.py` L340-L430、L1172-L1232
- IMDb 模块：`MoviePilot/app/modules/imdb/__init__.py` L243-L270、L692-L785
- 模块合同：`MoviePilot/app/runtime/extensions/module/contracts.py` L134-L145
- 模块调度：`MoviePilot/app/runtime/extensions/module/dispatcher.py` L264-L352
- 手动识别 API：`MoviePilot/app/api/endpoints/media.py` L365-L441
- 手动整理入口：`MoviePilot/app/api/endpoints/transfer.py` L1156-L1184、L1430-L1530
- 官方 V3 开发指南：`MoviePilot-Plugins/docs/Plugin_Development.md`
- 官方识别人口 FAQ（旧说明，需以源码为准）：`MoviePilot-Plugins/docs/faq/05-enhance-recognition.md`
