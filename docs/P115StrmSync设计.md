# 115 STRM同步助手（P115StrmSync）设计 v4

## 目标

参考原 `P115StrmHelper` 的同步语义，重新做一个小而清晰的插件：

1. 115 接入只绑定 **MP 设置 → 存储** 里已授权内置 `u115` 实例，不向用户额外要 Cookie。
2. 多同步实例，各自配置方向、来源文件夹、目标文件夹。
3. 统一一个同步概念：
   - 115→本地：对 115 新增/更新文件生成 STRM。
   - 本地→115：上传并严格验证后，本地源媒体变成 STRM。
4. 用 **更新时间 `utime`** 作为增量游标，初始 0 = 全量；每次完整扫描成功推进（mp_target 保留 10 分钟回看）。
5. 本地源 `watchfiles` 实时监听；115 源近实时仅通过 `MP整理目标目录` 开关的 `TransferComplete` 成功事件，另有默认 30 分钟定时兜底。不做 115 轮询监听，避免性能和风控问题。
6. 同目录的字幕/音轨/刮削附件同步下载；自动刮削开关对两个方向都生效，调用 MP 原生刮削。
7. 删除/改名/移动不做；用户用目录对比人工处理（只显示差异）。
8. 总览展示功能状态和快捷入口，UI 用 MP 的 Vuetify 风格。

## 明确不做

- 独立全量同步入口（将实例起始更新时间留空/0 即可）
- 独立“MP整理监控”模块（只有同步实例上的 `MP整理目标目录` 开关）
- 115 签到（内置 u115 无签到接口；UI 开关禁用并显示原因）
- 115 生活事件、115 高频轮询
- 媒体服务器刷新、Emby 媒体信息、媒体库操作
- 删除/改名/移动的自动同步
- 分享、离线下载、FUSE、CloudDrive2、清理、备份
- 自己保存或读取 115 Cookie
- 实时监听之外的 FUSE/挂载等

## 为什么“MP整理目录”需要事件兼容

查阅 MP 3.3.9：

- 内置 u115 的 `copy_item` 在目标目录下使用 `mp-transfer-<随机>` 暂存目录，复制/改名后再移动到最终位置；
- `move_item` 移动到目标目录后，若名字不同还会再改名；短暂会有旧名字在目标目录；
- 上传是 OSS 分片，最终文件名在完成回调后才登记；MP 后续结算与 `TransferComplete` 事件晚于文件出现。

所以“目标目录出现文件”不代表 MP 整理成功。 `MP整理目标目录` 开关开启时：

- 忽略 `mp-transfer-*` 临时路径、`.part`/`.tmp` 等；
- 新文件主要通过 MP 成功 `TransferComplete` 事件触发，事件只触发对应路径列表的同步；
- 30 分钟定时扫描兜底：对“过新”的文件留 10 分钟宽限，并保留安全回看游标；
- 事件丢失/延迟时，过了宽限期后由下一轮定时扫描处理。

`MP整理目标目录` 开关关闭的 115→本地实例：无事件，只靠定时 + 手动 + 稳定检查。本地源实时监听只监听本地文件系统，不消耗 115 API。

## 同步方向细节

### 115→本地

- 来源：MP 内置 u115 实例的 StorageChain 列目录（递归文件）。
- 过滤：媒体扩展名、黑名单、最小大小、更新时间游标；同目录附件仅在其目录含视频时下载（扩展名匹配，不按文件名匹配）。
- 媒体写 `strm_path = local_root / relative.parent / strm_filename`，内容为 URL（默认本插件 `/redirect_url?pickcode=...`，可选 pickname/URL 编码/自定义 URL 模板）。
- 写 STRM 原子（临时文件+fsync+os.replace），相同内容跳过不重写。
- 附属文件原子下载，相同大小已存在则跳过。
- 全部文件处理成功才推进游标；任一文件失败则不推进；失败列表进入运行记录。
- 自动刮削时通过 MP 原生 `MetadataScrape` 事件对本地 `.strm` 文件项触发刮削。

### 本地→115

- 本地源监听 `watchfiles` 的 added/modified；每次触发扫描当前实例全部媒体文件。定时/手动也可触发。
- 候选文件先做两次 stat（间隔 2 秒）稳定性检查；没有变化才处理。
- 目标存在且大小一致：视为已上传，仅补本地 STRM；若大小不一致：冲突，不覆盖、不删源。
- 目标不存在：调用 MP `StorageChain.upload_file`（内置 u115 内 SHA1 秒传优先，否则 OSS 分片）；随后 `get_file_item_strict` 轮询验证目标存在且大小等于本地大小。
- 验证成功后：原子写本地 `.strm`（同源目录，按文件名规则），成功后删除本地源媒体。
- 任一步失败：本地源文件保留；已上传的远端文件保留给下次幂等校验。
- 自动刮削：对 115 目标文件项提交 MP `MetadataScrape`。

## 数据与状态

- 插件数据 `p115strmsync_state`：各实例游标、最近 50 条运行记录。
- 配置里的 `start_time` 是“用户设置的起始更新时间”；改变时重置游标。成功后实际游标在 plugin data 中自动更新。
- 不保存 115 Cookie、密钥或完整下载链接。
- 所有同步在一个全局锁内串行；同一实例或不同实例不会并发写。
- 目前没有持久任务表；失败依靠下一轮定时/事件重新扫描，已成功文件通过内容比较/远端大小检查幂等跳过。

## API / UI

- `GET /overview`、`GET /storages`、`POST /run`、`POST /directory_diff`、`POST /reset_cursor`、匿名 `GET /redirect_url`。
- 配置页：基础设置、115 存储、STRM 全局设置、同步实例列表（含目录对比结果）。
- 总览页：插件/存储/实例状态卡片，一键全部同步、单实例同步、目录对比、重置游标，最近运行表。
- 不做媒体服务器相关入口。

## 测试覆盖

- 配置解析、路径归一化、URL/文件名模板、过滤/黑名单、临时路径识别；
- 115→本地：STRM 写入、同目录附件、游标、MP整理宽限/回看、事件路径绕过、失败不推进游标；
- 本地→115：上传验证、失败保留源、目标大小冲突、成功后源删除/STRM 生成；
- 状态持久化（游标、start_time 变更、运行历史）；
- 目录差异、TransferComplete 提取、插件入口/API/签到禁用原因/通知。


## v1.0.1 修复与性能借鉴

- MP 的本地目录监控有 fast/compatibility 模式，但远程（115）目录监控不使用该本地 inotify 模式；它使用 `SnapshotStore` 保存文件快照，RemotePoller 以 `snapshot_storage(previous_snapshot=...)` 对比新增/修改文件，并按文件数动态调整轮询间隔（5/10/15/30 分钟）。本插件借鉴其“快照 + 变更比对”而不是每轮重新构建完整处理列表。
- 115→本地的定时/手动同步：保存每个实例的完整文件快照（插件数据目录 `snapshots`）；首轮或游标为 0 时完整扫描并保存快照；后续使用 `StorageChain.snapshot_storage(previous_snapshot=...)`，只对新增/修改路径读取详情并生成 STRM。事件/监听触发仍只处理事件路径。
- MP整理目标目录实例因年龄宽限被跳过的“新文件”会记入 `deferred`，不会写入快照，下一轮仍会被视为新增；游标保留 10 分钟安全回看窗口。
- 手动同步手工触发时绕过年龄宽限（仍过滤 `mp-transfer-*` 和临时文件），因此“手动点也没反应”不再发生；定时扫描和事件行为不变。
- 来源目录在列举/快照/目录对比前都做严格存在性校验；目录不存在/不是目录/快照失败会明确报错，不再被当作空目录成功。
- 目录对比前端的加载态/结果状态改用整对象替换，修复 Vue 对原始对象变更不响应导致的永久转圈；后端对比只返回仅来源有/仅目标有。
- 启动、快照比对、完整扫描、目录对比均增加诊断日志；运行失败会进入最近运行记录。


## v1.0.2

- 同步实例的“来源文件夹 / 目标文件夹”不再直接输入路径，改为只读字段 + 目录选择器。
- 新增 `POST /browse_dir`：本地目录用 `os.scandir` 只列文件夹；115 目录用 MP 的 `StorageChain.list_files` 只列子目录，返回 `name/path/is_dir` 与 `parent` 用于“上一级”。
- 目录选择器为新建 Vuetify 对话框，支持进入子文件夹、返回上一级、回根目录、选择当前文件夹；不复制原插件的 Finder/Apple 主题。


## v1.0.3

- 现象：00:00 定时扫描成功后游标为 2026-12-26 00:00:00；00:15 新增文件夹中的 mp4 `utime` 早于游标，完整扫描被游标过滤，`扫描=1 / 生成 STRM=0`。
- MP 远程目录监控的“新增路径”语义比 utime 游标可靠：115 中移动/复制进来的旧文件可能保留旧 `utime`。因此：
  - 快照比对得到 `added` / `modified` 的路径，直接视为待同步路径，不再套 utime 游标；
  - 手动同步绕过游标与 10 分钟年龄宽限（临时路径仍过滤），用于补齐旧文件/升级前未建立快照的情况；
  - 完整增量扫描仍使用更新时间游标；快照仍写入所有文件（包括被游标跳过的旧文件），以后这些旧文件发生变化会被快照捕获。
- 运行日志增加 `跳过（游标跳过 / 年龄保护）` 统计，便于判断“扫描=1 但没有生成 STRM”的原因。


## v1.0.4

- 采用 MP 远程目录监控的自适应间隔：快照文件数 <100 → 5 分钟，<500 → 10 分钟，<1000 → 15 分钟，其他 30 分钟；插件注册一分钟一次的调度检查，只在实例到期时执行扫描（不产生 115 请求）；扫描失败自动把下次时间延后到 2 倍间隔（最大 120 分钟）；手动/MP 成功事件/本地 watchfiles 不等待间隔。`next_due` 按实例存在 plugin data，overview 显示 `next_run_at`。
- 扩展名配置改为 MP 对接的双清单：
  - `cloud_extensions`：保留在 115 的文件类型（默认媒体；115→本地生成 STRM；本地→115 上传对象）。
  - `local_extensions`：保留在本地的文件类型；`strm` 固定在内、不可移除；其余默认字幕/音轨/刮削附件，作为 115 同目录附件下载，不参与上传。
  - 后端与 UI 保存时都校验互斥：同一个扩展名不能同时出现在两份列表。UI 同时校验 cloud 列表不能为空、strm 不能进 cloud。
  - 旧版 `media_extensions/subtitle_extensions/audio_extensions/metadata_extensions` 自动迁移到这两份清单；旧的 `sync_sidecars` 开关移除（由本地清单决定）。
- 后端本地→115 只上传 `cloud_extensions`，并动态跳过 `local_extensions`（包括 strm）的类型，避免双向实例回环；未新增写死类型。
- UI：配置页整体改用 compact density；两份扩展名用 VCombobox chips，strm 固定 chip；无 cron 输入，显示自适应规则；模板/格式选项放入折叠面板；目录选择继续使用只读字段 + 对话框；总览 4 状态卡包含下次自动扫描，实例卡片显示下次时间；运行表增加跳过列。


## v1.0.5

- 配置页进一步排版：基础设置合并为一行；最小媒体大小收窄为 2 列（最大 180px），黑名单占其余宽度；实例路径、方向、时间使用固定网格；对比目录按钮显式居中且固定最小宽度；整页使用 compact density。
- 总览实例信息恢复 12 列布局（来源/目标 3+3，游标/下次/最近运行合在余下 6 列的两行内），避免加“下次扫描”后单行超过 12 列换行。
- 配置页与总览页标题旁显示版本号，便于确认已加载新前端。


## v3.2.1

- 近 24h 统计：state 按小时聚合保存（保留约 48 小时），记录 scanned、media_written、sidecar_written、uploaded、failed、skipped、runs、failed_runs 等；overview 返回 `stats_24h`，总览顶部第三张卡展示；旧状态仅能在首次升级时从保留的最近 50 条运行记录回填，之后逐次累计。
- 清除快照：新增 `/clear_snapshot`（旧 `/reset_cursor` 兼容代理到同一行为）；清快照文件并把旧游标归零；下次同步完整扫描并重建快照。快照成为增量权威：有快照即比对；无快照时完整扫描不再受旧 utime 游标过滤。
- 总览：115 账号卡从 8 列缩为 4 列，新增 4 列的 24h 统计卡；实例详情不再重复显示 tab 已展示的实例名，移除游标列；最近运行状态放到标题行；清除快照按钮取代重置游标。
- 配置：模板区不再每项套一张大 VCard；使用统一的紧凑密度；默认模板用单行 VTextField、规则用 rows=1 可增长 VTextarea；实例名称与开关分离到网格列，MP整理开关与启用开关放在来源列上方。
- 115 根目录：MP 内置 u115 的 `get_info(path="/")` 会返回无法确认文件状态；目录选择器对根目录改为直接 `list_files`（其内部 `cid=0`），不再先做 `get_item` 严格校验。
- 目录选择器：弹窗窄高布局；上一级/根目录为图标按钮；路径后对号按钮应用选择；去掉底部选择/取消按钮，右上角 X 关闭；顶部工具栏固定，列表自适应滚动。


## v3.2.2

- 移除自定义 URL 模板：删除 UI、配置字段与运行时分支，统一使用内置 302 redirect_url；保留 URL 格式 pickcode/pickname 与 URL 编码，以及可选的本地文件名模板。
- MP整理监听全局化：新增 `mp_transfer_listen`（基础设置），移除实例级 `mp_target`；旧配置任一实例 `mp_target=true` 时迁移为全局开启。TransferComplete 解析 `dir_path`（target_diritem 或目标文件父目录），按“实例来源目录包含整理目录”匹配启用实例，多个匹配取来源路径最长者；只同步事件路径。
- 保存校验：同方向来源目录不得相同/互为包含；UI 与后端 validation_messages 一致。事件匹配仍按最长来源路径处理旧的重叠配置。
- 运行记录：`new_files` 字段（快照 added / 首次全量 scanned / 本地上传 uploaded）；跳过计数补上不管理扩展名等静默跳过；修复快照比对无变化时 due to only_paths=[] 被当作完整扫描的问题。
- 总览顶部恢复插件状态+115账号两张卡，统一卡片头；实例卡第一行来源/目标/下次扫描（或本地实时监听），第二行按实例 24h 统计（快照文件、扫描、新增、同步、跳过、失败）。按实例持久化小时统计与快照计数元数据。
- 运行表按方向切换列：115→本地（扫描/新增/STRM/附件/跳过/失败）；本地→115（扫描/上传/已存在/跳过/失败）；去掉重复实例列。
- 实例配置行：实例名/方向/启用开关/操作按钮一行；来源/目标一行。


## v3.2.3

- 实例信息卡精简为单行：来源 | 目标 | 下次自动扫描（本地→115 显示触发方式）| 24H 同步统计。
- 24H 统计单元格内联显示：快照文件、新增、同步、失败；不再单独占用第二行。


## v3.2.4

- 实例单行统计按方向精简：115→本地 `快照 / 新增 / 同步 / 跳过 / 失败`；本地→115 `上传 / STRM / 跳过 / 失败`；来源/目标/下次扫描/统计仍同排一行，统计列加宽为 4 列并允许在单元格内轻微换行。
- 运行记录两方向列一致为六列：本地→115 `扫描 / 新增 / STRM / 上传 / 跳过 / 失败`；115→本地 `扫描 / 新增 / STRM / 下载 / 跳过 / 失败`（下载 = sidecar_written）。两个方向表头总列数一致，实例标题行的最近运行摘要缩短为关键结果。


## v3.2.5

- 插件状态卡：运行实例 + MP整理监听 第一行，运行方式 + 下次自动扫描 第二行，左右两端对齐；卡片与 115 账号等高。
- 清除快照按钮从 text 改成 tonal，与其他实例按钮样式一致。
- 目录选择器工具栏：主页图标放前，上一级图标放后。
- 实例来源/目标/下次扫描/24H 统计四列左右分布；统计块右对齐。
- 总览内容限制 max-width 1200px 居中；目录对比弹窗 max-width 620px。


## v3.2.6

- 完全移除自定义文件名模板：删除 UI、配置字段、formatter 模板分支与运行时调用；文件名统一默认 `file_stem + .strm`（ISO 保留 `.iso.strm`）。本次也同步移除此前删除 URL 模板后遗留的模板 UI 文档引用。
- 配置页：基础设置四列改用正常 gutter，MP整理监听不再贴住通知语言下拉；URL 编码 / 自动刮削间距改为 24px，整行对齐。
- 实例启用从普通 VSwitch 改为带状态颜色的胶囊 VBtn（已启用绿色/未启用灰色，带勾图标）。
- 查看数据页 max-width 从 1200 收窄到 1040；状态卡缩写“运行实例/运行方式/下次自动扫描”确保 1040 下两行不换行，左右两端对齐。


## v3.2.7

- 宿主 PluginDataDialog 默认 max-width 80rem；之前只改了插件页内部 max-width=60rem，导致外层仍留白。现 Page.vue 在 setup 阶段 emit('layout', { maxWidth: '65rem' })，宿主列表接收并把 VDialog max-width 改为 65rem，与内容宽度一致（旧宿主不支持时仍保留内部 1040px 限制）。
- 实例信息四列改宽：来源 md2、目标 md4、下次自动扫描 md2、24H 同步统计 md4；解决来源与目标距离过远、目标与下次自动扫描过近。
- 实例启用控件从胶囊按钮改成和右侧排序/删除同风格的小图标 VBtn（勾选框/未勾选框，启用绿色/禁用灰）。


## v3.2.8

- 总览页“同步实例”与“最近运行”两张卡片加 `mx-n3`，抵消外层 VRow 的负边距差，使左右边缘与顶部两张状态卡对齐，宽度一致。
- 配置页实例行：启用复选框从方向字段后移到删除图标后；第一行网格调整为实例名称 md3 / 方向 md5 / 上移·下移·删除·启用 md4。


## v3.2.9

- 实测发现：旧版 `/redirect_url` 用 MP 内置 `U115Pan.get_stream_url`（固定 UA `W115Storage/2.0`）拿直链，但 302 未把 UA 传给播放器。用 curl 请求用户生成的实际 STRM URL：
  - 302 正常，返回 `https://cdnfhnfile.115cdn.net/...?t=...&k=...`；
  - 不带绑定 UA 访问 CDN：`403 {"status":403,"message":"invalid signature"}`；
  - 带 `User-Agent: W115Storage/2.0` 访问同一 CDN：`206 Partial Content`，返回真实 MKV 数据（`matroska` 文件头）。
- 结论：115 OpenAPI `/open/ufile/downurl` 返回的 CDN 签名与请求时的 User-Agent 绑定。旧插件 `P115StrmHelper` 也是按 `request.headers["User-Agent"]` 请求 downurl，并按 `(pickcode, UA)` 缓存。
- 修复：`MPStorageAdapter.get_stream_url_by_pickcode(storage_id, pickcode, user_agent)` 在传入客户端 UA 时，通过内置 `U115Pan` 调 `/open/ufile/downurl`，复制会话头保留 OAuth `Authorization` 并只替换 `User-Agent`；`api_redirect_url` 注入 FastAPI `Request`，按 `(storage_id, pickcode, UA)` 做内存缓存（TTL 由直链 `t` 参数减 5 分钟，60~900 秒），减少 downurl 1 QPS 限制与风控风险。
- 兼容性：STRM 内容不变，旧 STRM 文件在升级后即可正常播放，无需重新同步。


## v3.2.10

- 实例信息行统计列从 md4 扩到 md5（目标列 md4→md3），统计容器强制 `flex-nowrap` + `white-space: nowrap`，避免 5 项统计在 1040px 弹窗内换行。
- `formatDuration(ms)` 人性化耗时：不足 1 秒显示 `x 毫秒`；不足 1 分钟显示 `x 秒 [x 毫秒]`；更长时间显示 `x 分 [x 秒] [x 毫秒]`，值为 0 的组成部分省略。


## v3.2.12

- 现象：升级到 3.2.11 后仍报 `_match_transfer_instance() missing 1 required positional argument: 'dir_path'`。
- MP EventManager 按 `模块名.P115StrmSync.方法名` 保存广播订阅，插件热重载不会自动移除旧键；旧 `_match_transfer_instance` 订阅仍存在，重载后 resolver 按方法名取到新实例上的同名辅助方法并只传 event。
- init_plugin 调用 `eventmanager.remove_event_listener(EventType.TransferComplete, P115StrmSync._match_transfer_instance)` 主动清理旧订阅；`_match_transfer_instance(paths=None, dir_path="")` 对旧单参数事件调用返回空匹配而不抛异常。新增回归测试模拟旧订阅残留。


## v3.2.13

- 偶发“【115】请先扫码登录”分析：MP 内置 `U115Pan.access_token` 在 access_token 过期时调用 `https://passportapi.115.com/open/refreshToken`；若本次刷新因网络/115 接口抖动失败，`_check_session()` 抛 `NoCheckInException("【115】请先扫码登录！")`，实际含义是“令牌刷新失败”，并非真的掉登录，下一次刷新成功就恢复正常。
- 缓解：同步前调用 `MPStorageAdapter.ensure_u115_token(storage_id)` 预热（最多 2 次间隔重试）；若本轮运行仍以该消息失败，等待 3 秒预热后重试一次；302 取直链前同样预热。持续失败仍如实展示错误，不掩盖真实掉登录。
- 运行记录 UI：失败原因与“失败”标签同一行，单行省略；悬停 VTooltip 以 `<pre>` 保留原始换行/排版展示完整错误，并提供复制图标一键复制。


## v3.2.14

- 按用户确认“开销极小才保留，否则失败下次重试即可”：撤掉 v3.2.13 的 `ensure_u115_token` 预热（同步前、302 取直链前）与“请先扫码登录”后等待 3 秒重跑整轮同步的逻辑；避免失败时额外消耗 MP 资源与 115 API 额度。
- 保留 v3.2.13 的 UI 改动：失败原因单行省略、悬停展示完整排版、悬浮窗一键复制。


## v3.2.15

- 交互式 Tooltip 关闭问题是常见坑：WAI-ARIA Tooltip 只用于只读描述，不应包含链接/按钮；需要交互的内容应使用 Popover/Menu/Dialog。项目宿主为 Vuetify 3.7.3，VTooltip `interactive` 的 hover 桥接在表格内不可靠。
- 运行记录失败原因改为点击触发 `VMenu`：`close-on-content-click=false`，鼠标可移入菜单，点击外部或 Esc 关闭；菜单内完整错误以 `<pre>` 保留换行排版，复制按钮可一键复制。


## v3.2.16

- 交互式错误浮层使用受控 VMenu 实现 hover card：定义 `errorMenuKey` 单例打开状态与 300ms 关闭定时器。
  - 错误文字 mouseenter/focus 打开菜单；mouseleave/blur 启动 300ms 关闭计时；
  - 浮层内容 mouseenter 再次 `openErrorMenu` 取消计时；mouseleave 启动计时；
  - 离开文字/浮层 300ms 后自动关闭；点击外部由 VMenu `update:modelValue(false)` 关闭；Esc 由 VMenu 原生处理；
  - 复制按钮点击时 `close-on-content-click=false` 保持浮层。
- 这是 WCAG 1.4.13 hoverable 模式的实现：指针可从触发器移入悬浮内容，并在移出双方后关闭。


## v3.2.17

- 错误浮层内容容器使用 `background-color: rgb(var(--v-theme-surface))`、`color: rgb(var(--v-theme-on-surface))`、`opacity:1` 和实体边框/阴影，解决 VMenu 内容 div 无背景导致透明看不清的问题。
- 尺寸约束：容器 max-width `min(560px, calc(100vw - 24px))`；pre 的 max-width `min(470px, calc(100vw - 110px))`，max-height `min(50vh, 420px)`，overflow:auto；复制按钮 `flex-shrink:0` 保持可见。超长/超高错误只在浮层内部滚动。
