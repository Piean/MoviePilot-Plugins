# 115 STRM同步助手（P115StrmSync）

MoviePilot V3 插件，作者 Piean，版本 3.0.0。

## 更新

- v3.0.0：对齐 MP V3 起始版本；默认媒体扩展名移除 `iso`；新增「蓝光原盘 / ISO」策略（`skip` 默认跳过，`largest_m2ts` 实验性每盘取最大分片生成 STRM）；UI 紧凑对齐、标签不换行、交互优化。
- v1.0.4：采用 MP 式自适应扫描间隔（按快照文件数 5/10/15/30 分钟）；扩展名改为「保留在 115 的文件类型」与「保留在本地的文件类型」两份互斥清单，`.strm` 固定本地；保存时校验重复；整体 UI 改为更紧凑的布局并显示下次自动扫描时间。
- v1.0.3：快照识别出的新增/修改路径与手动同步不再被旧 utime 游标过滤（115 移动/复制进来的文件可能保留旧修改时间）；日志补充跳过统计。
- v1.0.2：同步实例的本地 / 115 文件夹改为目录选择器（本地使用文件夹列表，115 使用插件 `/browse_dir` 只列子文件夹），不再手输路径。
- v1.0.1：修复手动同步被 MP整理目标目录保护挡住、目录对比前端转圈；115 源改为快照增量扫描（借鉴 MP 远程目录监控），增加来源目录校验与诊断日志。


绑定 **MP 设置 → 存储** 里的内置 `u115` 实例，不保存 Cookie、不扫码。按同步实例把 115 与本地 STRM 做增量同步。

## 功能

- 多同步实例，每个实例独立方向：
  - `115 → 本地`：115 新增/更新文件 → 本地生成 STRM；
  - `本地 → 115`：通过 MP 内置 u115 上传（SHA1 秒传优先）→ 验证成功后本地原文件变 STRM。
- 115→本地普通源使用 MP 式自适应扫描：按快照文件数动态 5/10/15/30 分钟；手动/MP整理事件/本地监听不等待间隔。
- `MP整理目标目录` 实例开关：仅对 `115 → 本地` 有效；通过 MP `TransferComplete` 成功事件对目标路径近实时同步，定时扫描保留 10 分钟宽限做兜底（避免 MP 暂存文件）。
- 本地→115 实例使用 `watchfiles` 实时监听；上传前做稳定性确认。
- 同目录字幕、音轨、刮削附件同步下载：由「保留在本地的文件类型」控制，不按文件名匹配（只看同目录与扩展名）；`.strm` 固定本地保留，不可移除。
- 自动刮削开关，两个方向都生效：通过 MP 原生 `MetadataScrape` 触发；MP 支持本地和 115 存储。
- 每个实例的目录对比：只显示仅来源有 / 仅目标有 的下一级文件夹。
- Vue 联邦配置页、总览页（状态、快捷入口、运行记录、目录对比）。

## 明确不做

- 不保存/读取 115 Cookie；
- 不做媒体服务器刷新、Emby 媒体信息、媒体库操作；
- 不做删除/改名/移动自动同步（用户可用目录对比人工处理）；
- 不做 115 生活事件、115 轮询监听（内置 u115 没有事件接口；仅 MP整理成功事件 + 定时）；
- 不做 115 签到（内置 u115 无签到接口，开关在 UI 中禁用并说明）；
- 不做独立全量同步（将实例“起始更新时间”留空/0 即可全量）；
- 不做独立“MP整理监控”功能。

## 配置说明

### 全局

- `enabled`、`notify_enabled`、`notify_language`（zh/en）。
- `storage_id`：MP 存储实例 ID；留空自动取第一个 115 类型实例。
- `scrape_enabled`：自动刮削开关。
- `cloud_extensions`：保留在 115 的文件类型（默认媒体；115→本地生成 STRM、本地→115 上传）。
- `local_extensions`：保留在本地的文件类型（固定包含 `strm`；其余为同目录字幕/音轨/刮削附件）。两份列表保存时校验互斥，不能重复配置同一扩展名。
- `blacklist`、`min_file_size`。
- `bluray_mode`：蓝光原盘 / ISO 处理策略。
  - `skip`（默认）：跳过 `BDMV/STREAM/*.m2ts` 与 `.iso`，不生成无法播放的 STRM；
  - `largest_m2ts`（实验）：每个原盘目录只取最大的 `.m2ts` 分片生成一个 STRM，无菜单/章节/多音轨，仅适合能播单片的客户端。
  - 完整蓝光原盘 / ISO 播放请使用 FUSE / CloudDrive2 挂载，让媒体服务器直接读取本地目录树。
- URL：`url_format`（pickcode/pickname）、`url_encode`、`url_template_enabled/url_template/url_template_custom`。
- 文件名：`filename_template_enabled/filename_template/filename_template_custom`。
- `moviepilot_address`：默认自动取 MP 的 `APP_DOMAIN`，也可手工覆盖。

### 同步实例

```json
{
  "id": "实例唯一ID",
  "name": "名称",
  "enabled": true,
  "direction": "cloud_to_local 或 local_to_cloud",
  "source_path": "方向相关的源路径",
  "target_path": "方向相关的目标路径",
  "mp_target": false,
  "start_time": 0
}
```

- `cloud_to_local`：`source_path` 是 115 绝对路径，`target_path` 是本地路径；`mp_target` 可开启。
- `local_to_cloud`：`source_path` 是本地路径，`target_path` 是 115 绝对路径。
- `start_time` 是首次/重置后的更新时间起点（Unix 秒，0 表示全量）。实际游标保存在 plugin data，成功后自动推进；在配置里改变 `start_time` 会重置游标。
- 日期时间在 UI 中使用 `datetime-local`，内部按 Unix 秒保存。

## 行为边界与安全

- **不要假设“文件出现 = MP整理成功”**：内置 u115 整理复制会使用 `mp-transfer-*` 暂存目录，移动后改名会短暂出现旧名字。现在统一用“MP整理目标目录”开关：只有开启的实例会监听 MP `TransferComplete`；普通 115 源按快照文件数自适应（5/10/15/30 分钟）+ 手动 + 稳定检查。
- 115→本地：写 `.strm` 使用临时文件 + `fsync` + `os.replace`；内容相同不重复写。附属文件最多下载同目录（有媒体的目录）中扩展名匹配的文件，原子替换；失败不推进游标。
- 本地→115：使用宿主 `StorageChain.upload_file`，由内置 u115 自动走 SHA1 秒传（miss 再 OSS 分片）；上传后必须严格 `get_file_item_strict` 确认文件存在且大小一致，才写本地 `.strm` 并删除本地源视频。失败/目标冲突时保留源文件。
- 目标已有同名文件但大小不一致：标记冲突、不上传、不覆盖、不删源。
- 插件不删除 115 上的任何文件；不删除本地未由本插件生成的文件。
- 115 源定时扫描成功后推进“更新时间游标”；快照比对命中的新增/修改路径直接视为待同步（不再套 utime 游标）；`mp_target` 实例保留 10 分钟安全回看窗口。事件/监听触发只处理目标路径，不推进完整扫描游标。
- MP 式自适应：快照文件数 <100 为 5 分钟、<500 为 10 分钟、<1000 为 15 分钟、否则 30 分钟；失败后退避到下一周期。

## API

- `GET /overview`：状态、存储、实例、游标、最近运行。
- `GET /storages`：MP 中的 115 存储实例（不含凭据）。
- `POST /run`：`{instance_id?}` 后台立即同步。
- `POST /directory_diff`：`{instance_id}` 返回 `source_only` / `target_only`。
- `POST /reset_cursor`：`{instance_id}` 重置游标为 0。
- `GET /redirect_url?pickcode=...`：302 跳转到 MP 内置 u115 提供的播放直链（匿名）。
