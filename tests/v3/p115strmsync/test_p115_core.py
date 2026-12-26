"""P115StrmSync 纯逻辑/引擎测试（不依赖 MoviePilot 真实存储）。"""
from __future__ import annotations

import importlib
import posixpath
import sys
import tempfile
import time
import types
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = ROOT / "plugins.v3" / "p115strmsync"
PACKAGE = "p115strmsync_pure"


def load_module(name: str):
    if PACKAGE not in sys.modules:
        package = types.ModuleType(PACKAGE)
        package.__path__ = [str(PLUGIN_DIR)]
        sys.modules[PACKAGE] = package
    return importlib.import_module(f"{PACKAGE}.{name}")


config_mod = load_module("config")
fmt = load_module("strm_format")
engine_mod = load_module("sync_engine")
state_mod = load_module("state")
events_mod = load_module("mp_events")
diff_mod = load_module("directory_diff")


def _item(path, size=100, mtime=1000, pickcode="pickcode000000001", fileid="f1", typ="file"):
    return SimpleNamespace(
        path=path,
        name=posixpath.basename(path.rstrip("/")),
        type=typ,
        size=size,
        modify_time=mtime,
        pickcode=pickcode,
        fileid=fileid,
    )


class FakeAdapter:
    def __init__(self):
        self.cloud = {}
        self.bytes = {}
        self.uploads = []
        self.fail_download_paths = set()
        self.commit_upload = True
        self.fail_upload = False
        self._seq = 0
        self.fail_download = False

    def storage(self):
        return "u115"

    def add(self, path, data=b"x", mtime=1000, pickcode=None, fileid=None):
        self._seq += 1
        path = posixpath.normpath(path)
        pc = pickcode or f"pickcode{self._seq:08d}"
        it = _item(path, size=len(data), mtime=mtime, pickcode=pc, fileid=fileid or f"f{self._seq}")
        self.cloud[path] = it
        self.bytes[path] = data
        return it

    def resolve_storage_id(self):
        return "u115"

    def get_cloud_item(self, storage_id, path):
        return self.cloud.get(posixpath.normpath(path))

    def list_cloud_files(self, storage_id, root_path, recursive=True):
        root = posixpath.normpath(root_path)
        items = []
        for path, item in self.cloud.items():
            if path == root or path.startswith(root.rstrip("/") + "/"):
                if not recursive and posixpath.dirname(path) != root:
                    continue
                items.append(item)
        return sorted(items, key=lambda i: i.path)

    def list_cloud_children(self, storage_id, root_path):
        root = posixpath.normpath(root_path)
        result = []
        for path, item in self.cloud.items():
            if posixpath.dirname(path) == root:
                result.append(item)
        return result

    def upload_file(self, storage_id, target_dir_path, local_path, new_name):
        if self.fail_upload:
            raise RuntimeError("upload boom")
        data = Path(local_path).read_bytes()
        target = posixpath.normpath(posixpath.join(target_dir_path, new_name))
        self._seq += 1
        item = _item(target, size=len(data), mtime=2000, pickcode=f"pickcode{self._seq:08d}", fileid=f"f{self._seq}")
        self.uploads.append((str(local_path), target))
        if self.commit_upload:
            self.cloud[target] = item
            self.bytes[target] = data
        return item

    def safe_download_into(self, item, target, *, expected_size=None):
        if self.fail_download or item.path in self.fail_download_paths:
            raise RuntimeError("download boom")
        data = self.bytes.get(item.path)
        if data is None:
            raise RuntimeError("missing fake cloud bytes")
        if expected_size is not None and len(data) != expected_size:
            raise RuntimeError("size mismatch")
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_bytes(data)

    def get_stream_url_by_pickcode(self, storage_id, pickcode):
        return "https://cdn.test/file", {"User-Agent": "x"}


def _cfg(root, *, direction="cloud_to_local", mp_target=False, **overrides):
    data = {
        "enabled": True,
        "notify_enabled": False,
        "storage_id": "u115",
        "scrape_enabled": True,
        "mp_transfer_listen": mp_target,
        "moviepilot_address": "http://mp.test/api/v1/plugin/P115StrmSync/redirect_url",
        "instances": [
            {
                "id": "i1",
                "name": "test",
                "enabled": True,
                "direction": direction,
                "source_path": "/115/Media" if direction == "cloud_to_local" else str(root / "src"),
                "target_path": str(root / "local") if direction == "cloud_to_local" else "/115/Target",
                "start_time": 0,
            }
        ],
    }
    data.update(overrides)
    return config_mod.PluginConfig.from_dict(data)


def _run(engine, config, cursor=0, **kwargs):
    return engine.run_instance(config.instances[0], storage_id="u115", cursor=cursor, **kwargs)


def test_config_defaults_paths_and_direction():
    cfg = config_mod.PluginConfig.from_dict({
        "enabled": True,
        "instances": [
            {"id": "a", "direction": "cloud_to_local", "source_path": "115/Media/", "target_path": "/tmp/local/", "mp_target": True},
            {"id": "b", "direction": "local_to_cloud", "source_path": "/tmp/src/", "target_path": "115/Target", "mp_target": True},
        ],
    })
    a, b = cfg.instances
    assert a.source_path == "/115/Media" and a.target_path == "/tmp/local"
    assert b.source_path == "/tmp/src" and b.target_path == "/115/Target"
    assert cfg.mp_transfer_listen is True  # 旧版任一实例开启时迁移为全局监听
    assert not hasattr(a, "mp_target") and not hasattr(b, "mp_target")
    assert "mkv" in cfg.cloud_extensions
    assert "strm" in cfg.local_extensions and "srt" in cfg.local_extensions
    assert not (set(cfg.cloud_extensions) & set(cfg.local_extensions))
    assert cfg.url_format == "pickcode"
    assert cfg.notify_language == "zh"
    assert "cron" not in config_mod.default_config_dict()


def test_source_scope_cannot_contain_or_duplicate():
    cfg = config_mod.PluginConfig.from_dict({
        "instances": [
            {"id": "a", "direction": "cloud_to_local", "source_path": "/115/Media", "target_path": "/tmp/a"},
            {"id": "b", "direction": "cloud_to_local", "source_path": "/115/Media/Anime", "target_path": "/tmp/b"},
            # 不同方向使用相同字符串不是同一命名空间，不应判冲突
            {"id": "c", "direction": "local_to_cloud", "source_path": "/115/Media", "target_path": "/115/Out"},
        ],
    })
    messages = cfg.validation_messages()
    assert any("实例来源目录不能有包含关系" in message for message in messages)
    sibling = config_mod.PluginConfig.from_dict({
        "instances": [
            {"id": "a", "direction": "cloud_to_local", "source_path": "/115/Media", "target_path": "/tmp/a"},
            {"id": "b", "direction": "cloud_to_local", "source_path": "/115/Media2", "target_path": "/tmp/b"},
        ],
    })
    assert not any("实例来源目录不能有包含关系" in message for message in sibling.validation_messages())


def test_extension_lists_are_mutually_exclusive_and_strm_is_fixed():
    cfg = config_mod.PluginConfig.from_dict({
        "cloud_extensions": "mkv,strm",
        "local_extensions": "srt,ass",
    })
    assert cfg.local_extensions[0] == "strm"
    assert any("同时保留" in message for message in cfg.validation_messages())
    good = config_mod.PluginConfig.from_dict({
        "cloud_extensions": "mkv,mp4",
        "local_extensions": "strm,srt,ass",
    })
    assert not any("同时保留" in message for message in good.validation_messages())
    # 旧版四个扩展名配置迁移到两份新列表
    legacy = config_mod.PluginConfig.from_dict({
        "media_extensions": "mp4,mkv",
        "subtitle_extensions": "srt,ass",
        "audio_extensions": "mka",
        "metadata_extensions": "nfo",
    })
    assert legacy.cloud_extensions == ("mp4", "mkv")
    assert set(legacy.local_extensions) == {"strm", "srt", "ass", "mka", "nfo"}

    disabled_sidecars = config_mod.PluginConfig.from_dict({
        "sync_sidecars": False,
        "media_extensions": "mp4,mkv",
        "subtitle_extensions": "srt,ass",
    })
    assert disabled_sidecars.local_extensions == ("strm",)


def test_strm_url_and_filename_formatting():
    url = fmt.build_strm_url(
        pickcode="abcdefghijk123456", file_name="影片 01.mkv", file_path="/115/影片 01.mkv", file_id="1",
        base_url="http://mp.test/api/v1/plugin/P115StrmSync/redirect_url", url_format="pickcode",
        url_encode=False,
    )
    assert url == "http://mp.test/api/v1/plugin/P115StrmSync/redirect_url?pickcode=abcdefghijk123456"
    url = fmt.build_strm_url(
        pickcode="abcdefghijk123456", file_name="影片 01.mkv", file_path="/115/影片 01.mkv", file_id="1",
        base_url="http://mp.test/redirect", url_format="pickname", url_encode=True,
    )
    assert "file_name=%E5%BD%B1%E7%89%87%2001.mkv" in url
    assert fmt.build_strm_filename(file_name="movie.mkv", file_path="/115/movie.mkv", file_id="1", template_enabled=False, filename_template="", filename_template_custom="") == "movie.strm"
    assert fmt.build_strm_filename(file_name="movie.iso", file_path="/115/movie.iso", file_id="1", template_enabled=False, filename_template="", filename_template_custom="") == "movie.iso.strm"
    assert fmt.build_strm_filename(file_name="movie.mkv", file_path="/115/movie.mkv", file_id="1", template_enabled=True, filename_template="{{ file_stem }}-{{ file_id }}{{ file_suffix }}.strm", filename_template_custom="") == "movie-1.mkv.strm"
    assert fmt.is_temp_cloud_path("/115/Media/mp-transfer-abc/movie.mkv")
    assert not fmt.is_temp_cloud_path("/115/Media/Movie.mkv")


def test_cloud_to_local_generates_strm_sidecars_and_scrapes():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        adapter.add("/115/Media/Film.2024.mkv", b"video-data", 1000, pickcode="abcdefghijklmnopq")
        adapter.add("/115/Media/Whatever.Ass", b"subtitle", 1000)
        adapter.add("/115/Media/poster.jpg", b"image", 1000)
        adapter.add("/115/Nowwhere/not_matching.srt", b"orphan", 1000)
        adapter.add("/115/Media/Old.mkv", b"old", 500)
        cfg = _cfg(root)
        scraped = []
        engine = engine_mod.SyncEngine(
            cfg, adapter, base_url="http://mp.test/api/v1/plugin/P115StrmSync/redirect_url",
            scrape_callback=lambda **kw: scraped.append(kw), now=lambda: 2000.0, sleep=lambda _: None,
        )
        result = _run(engine, cfg, cursor=600)
        assert result.success, result.to_dict()
        assert result.media_written == 1
        assert result.sidecar_written == 2
        strm = root / "local" / "Film.2024.strm"
        assert strm.read_text() == "http://mp.test/api/v1/plugin/P115StrmSync/redirect_url?pickcode=abcdefghijklmnopq"
        assert (root / "local/Film.2024.strm")
        assert (root / "local/Whatever.Ass").read_bytes() == b"subtitle"
        assert (root / "local/poster.jpg").exists()
        assert not (root / "local/not_matching.srt").exists()  # 没有视频的同级目录不下载
        assert not (root / "local/Old.strm").exists()  # 低于游标
        assert result.cursor_after == 2000
        assert len(scraped) == 1
        assert scraped[0]["storage"] == "local" and scraped[0]["extension"] == "strm"


def test_mp_target_age_guard_and_cursor_overlap():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        adapter.add("/115/Media/Old.mkv", b"old", 1000)
        adapter.add("/115/Media/New.mkv", b"new", 1800)
        cfg = _cfg(root, mp_target=True)
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/api/v1/plugin/P115StrmSync/redirect_url", now=lambda: 2000.0, sleep=lambda _: None)
        result = _run(engine, cfg, cursor=500)
        assert result.success
        assert result.media_written == 1
        assert (root / "local/Old.strm").exists() and not (root / "local/New.strm").exists()
        assert result.cursor_after == 1400  # 2000 - 600s 安全回看
        # 30 分钟后，New 已超过宽限，且 utime >= 1400，可以补处理。
        later = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/api/v1/plugin/P115StrmSync/redirect_url", now=lambda: 2600.0, sleep=lambda _: None)
        result2 = _run(later, cfg, cursor=1400)
        assert result2.success and result2.media_written == 1
        assert (root / "local/New.strm").exists()
        # 事件触发忽略游标与宽限
        adapter.add("/115/Media/Event.mkv", b"event", 2500)
        ev = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/api/v1/plugin/P115StrmSync/redirect_url", now=lambda: 2600.0, sleep=lambda _: None)
        adapter.add("/115/Media/Event.ass", b"event-sub", 2500)
        r = _run(
            ev, cfg, cursor=2500, only_paths=["/115/Media/Event.mkv"],
            bypass_cursor=True, bypass_age_guard=True, update_cursor=False,
        )
        assert r.success and (root / "local/Event.strm").exists()
        # MP 事件通常只携带主媒体路径；事件同步必须补齐同目录附件
        assert (root / "local/Event.ass").read_bytes() == b"event-sub"


def test_cloud_sidecar_failure_marks_run_failed_and_no_cursor_advance():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        adapter.add("/115/Media/Movie.mkv", b"v", 1000)
        adapter.add("/115/Media/Sub.srt", b"s", 1000)
        adapter.fail_download_paths.add("/115/Media/Sub.srt")
        cfg = _cfg(root)
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        r = _run(engine, cfg, cursor=0)
        assert r.failed == 1 and not r.success
        assert r.cursor_after == 0
        assert (root / "local/Movie.strm").exists()
        assert not (root / "local/Sub.srt").exists()


def test_local_to_cloud_upload_verifies_then_writes_strm_and_removes_source():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src"
        (src / "Shows").mkdir(parents=True)
        media = src / "Shows" / "Episode.01.mkv"
        media.write_bytes(b"video-content")
        adapter = FakeAdapter()
        cfg = _cfg(root, direction="local_to_cloud")
        scraped = []
        engine = engine_mod.SyncEngine(
            cfg, adapter, base_url="http://mp.test/api/v1/plugin/P115StrmSync/redirect_url",
            scrape_callback=lambda **kw: scraped.append(kw), now=lambda: 2000.0, sleep=lambda _: None,
        )
        r = _run(engine, cfg, cursor=0)
        assert r.success, r.to_dict()
        assert r.uploaded == 1 and r.media_written == 1
        assert not media.exists()
        strm = src / "Shows" / "Episode.01.strm"
        assert strm.exists()
        assert "pickcode" in strm.read_text()
        assert adapter.uploads and adapter.uploads[0][1] == "/115/Target/Shows/Episode.01.mkv"
        assert len(scraped) == 1 and scraped[0]["storage"] == "u115"
        assert r.cursor_after == 0  # 本地→115 不使用更新时间游标


def test_local_upload_failure_keeps_source_file():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src"
        src.mkdir()
        media = src / "Movie.mkv"
        media.write_bytes(b"video")
        adapter = FakeAdapter()
        adapter.commit_upload = False  # 上传"成功"返回但严格查询一直不可见
        cfg = _cfg(root, direction="local_to_cloud")
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        r = _run(engine, cfg)
        assert not r.success and r.failed == 1
        assert media.exists()
        assert not (src / "Movie.strm").exists()


def test_local_upload_remote_conflict_does_not_overwrite_or_delete_source():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src"
        src.mkdir()
        media = src / "Movie.mkv"
        media.write_bytes(b"video")
        adapter = FakeAdapter()
        adapter.add("/115/Target/Movie.mkv", b"different-size", 1)
        cfg = _cfg(root, direction="local_to_cloud")
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        r = _run(engine, cfg)
        assert not r.success and r.failed == 1
        assert media.exists()
        assert not (src / "Movie.strm").exists()
        assert adapter.uploads == []


def test_directory_diff_only_returns_differences():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "local" / "OnlyLocal").mkdir(parents=True)
        (root / "local" / "Both").mkdir()
        adapter = FakeAdapter()
        adapter.cloud["/115/Media/OnlyCloud"] = _item("/115/Media/OnlyCloud", size=0, typ="dir", fileid="d1")
        adapter.cloud["/115/Media/Both"] = _item("/115/Media/Both", size=0, typ="dir", fileid="d2")
        cfg = _cfg(root)
        result = diff_mod.compute_directory_diff(adapter, "u115", cfg.instances[0])
        assert result["source_only"] == ["OnlyCloud"]
        assert result["target_only"] == ["OnlyLocal"]
        assert "Both" not in result["source_only"] + result["target_only"]


def test_transfer_event_extraction():
    data = {
        "transferinfo": {
            "success": True,
            "target_diritem": {"path": "/115/Media/Shows/", "storage": "u115", "type": "dir"},
            "target_item": {"path": "/115/Media/Shows/EP01.mkv", "name": "EP01.mkv", "type": "file", "storage": "u115"},
            "file_list_new": ["/115/Media/Shows/EP01.mkv"],
        }
    }
    parsed = events_mod.extract_transfer_targets(data)
    assert parsed["success"] is True
    assert parsed["storage"] == "u115"
    assert parsed["dir_path"] == "/115/Media/Shows"
    assert "/115/Media/Shows/EP01.mkv" in parsed["paths"]
    failed = events_mod.extract_transfer_targets({"transferinfo": {"success": False}})
    assert failed["success"] is False


def test_state_store_cursor_and_run_history():
    class FakePlugin:
        def __init__(self):
            self.data = {}

        def get_data(self, key):
            return self.data.get(key)

        def save_data(self, key, value):
            self.data[key] = value

    inst = config_mod.SyncInstance.from_dict({"id": "a", "source_path": "/115/a", "target_path": "/tmp/a", "start_time": 50})
    fake = FakePlugin()
    store = state_mod.SyncStateStore(fake)
    store.prepare([inst])
    assert store.cursor_for(inst) == 50
    store.set_cursor(inst, 100)
    assert store.cursor_for(inst) == 100
    # 重新创建 store 后仍保留游标
    store2 = state_mod.SyncStateStore(fake)
    store2.prepare([inst])
    assert store2.cursor_for(inst) == 100
    # 用户修改配置的 start_time 时重置游标
    inst2 = config_mod.SyncInstance.from_dict({"id": "a", "source_path": "/115/a", "target_path": "/tmp/a", "start_time": 80})
    store2.prepare([inst2])
    assert store2.cursor_for(inst2) == 80
    store2.append_run({"instance_id": "a", "success": True})
    assert store2.snapshot()["runs"][0]["success"] is True


def test_state_store_recent_stats_uses_hourly_buckets():
    class FakePlugin:
        def __init__(self):
            self.data = {}

        def get_data(self, key):
            return self.data.get(key)

        def save_data(self, key, value):
            self.data[key] = value

    store = state_mod.SyncStateStore(FakePlugin())
    store.append_run({
        "instance_id": "a", "success": True, "scanned": 3, "media_written": 2,
        "uploaded": 1, "sidecar_written": 4, "failed": 0, "skipped": 1,
    })
    stats = store.recent_stats(24)
    assert stats["scanned"] == 3 and stats["media_written"] == 2
    assert stats["uploaded"] == 1 and stats["sidecar_written"] == 4
    assert stats["runs"] == 1 and stats["failed_runs"] == 0
    # 超过 24 小时的小时桶不计入，但仍在状态里（保留 48 小时）
    state_mod._add_to_hourly(store._state["hourly"], {"success": False, "scanned": 99}, time.time() - 25 * 3600)
    assert store.recent_stats(24)["scanned"] == 3
    # 新的重载状态里仍保留统计
    store2 = state_mod.SyncStateStore(store._plugin)
    assert store2.recent_stats(24)["media_written"] == 2


def test_snapshot_compare_only_added_and_modified():
    snapshot_mod = load_module("snapshot_store")
    old = {
        "/115/Media/a.mkv": {"size": 10, "modify_time": 100, "fileid": "f1"},
        "/115/Media/b.mkv": {"size": 20, "modify_time": 100, "fileid": "f2"},
        "/115/Media/c.mkv": {"size": 30, "modify_time": 100, "fileid": "f3"},
    }
    new = {
        "/115/Media/a.mkv": {"size": 10, "modify_time": 100, "fileid": "f1"},  # 不变
        "/115/Media/b.mkv": {"size": 21, "modify_time": 100, "fileid": "f2"},  # 大小变化
        "/115/Media/c.mkv": {"size": 30, "modify_time": 101, "fileid": "f3"},  # 时间变化
        "/115/Media/new.mkv": {"size": 5, "modify_time": 200, "fileid": "f4"},  # 新增
    }
    changes = snapshot_mod.compare_snapshots(old, new)
    assert changes["added"] == ["/115/Media/new.mkv"]
    assert set(changes["modified"]) == {"/115/Media/b.mkv", "/115/Media/c.mkv"}
    items = [SimpleNamespace(path="/115/Media/a.mkv", size=10, modify_time=100, fileid="f1", type="file")]
    assert snapshot_mod.snapshot_from_items(items)["/115/Media/a.mkv"]["size"] == 10


def test_new_path_with_old_utime_can_bypass_cursor():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        # 旧 utime（早于游标 2000），但通过快照/手动明确把它当成新增路径。
        adapter.add("/115/Media/Moved.mkv", b"moved", 1000)
        cfg = _cfg(root)
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 3000.0, sleep=lambda _: None)
        # 普通增量扫描：被游标跳过
        skipped = _run(engine, cfg, cursor=2000)
        assert skipped.success and skipped.media_written == 0 and skipped.cursor_skipped == 1
        # 快照命中/手动：绕过游标后可以生成
        result = _run(engine, cfg, cursor=2000, only_paths=["/115/Media/Moved.mkv"], bypass_cursor=True, update_cursor=True)
        assert result.success and result.media_written == 1
        assert (root / "local/Moved.strm").exists()
        assert result.cursor_after == 3000


def test_local_to_cloud_ignores_local_keep_extensions():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src"
        src.mkdir()
        (src / "Movie.mkv").write_bytes(b"video")
        (src / "Movie.srt").write_bytes(b"subtitle")
        adapter = FakeAdapter()
        cfg = _cfg(root, direction="local_to_cloud")
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        result = _run(engine, cfg)
        assert result.success and result.uploaded == 1
        assert [target for _, target in adapter.uploads] == ["/115/Target/Movie.mkv"]
        assert (src / "Movie.srt").exists()
        assert not any(path.endswith(".srt") for path in adapter.cloud)


def test_bluray_skip_ignores_bdmv_and_iso():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        adapter.add("/115/Media/奇迹梦之队 (2026)/BDMV/STREAM/00001.m2ts", b"a" * 100, 1000)
        adapter.add("/115/Media/奇迹梦之队 (2026)/BDMV/STREAM/00002.m2ts", b"b" * 200, 1000)
        adapter.add("/115/Media/奇迹梦之队 (2026)/BDMV/PLAYLIST/00000.mpls", b"p", 1000)
        adapter.add("/115/Media/Another.iso", b"iso", 1000)
        adapter.add("/115/Media/Normal.mkv", b"video", 1000)
        cfg = _cfg(root, cloud_extensions="m2ts,iso,mkv")
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        result = _run(engine, cfg)
        assert result.success and result.media_written == 1
        assert (root / "local/Normal.strm").exists()
        assert not list((root / "local").rglob("*.strm"))[0].as_posix().endswith("00001.m2ts.strm")
        assert not (root / "local/Another.strm").exists()


def test_bluray_largest_m2ts_generates_one_strm_per_disc():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        adapter.add("/115/Media/奇迹梦之队 (2026)/BDMV/STREAM/00001.m2ts", b"a" * 100, 1000, pickcode="small00000000001")
        adapter.add("/115/Media/奇迹梦之队 (2026)/BDMV/STREAM/00002.m2ts", b"b" * 200, 1000, pickcode="large00000000001")
        adapter.add("/115/Media/奇迹梦之队 (2026)/poster.jpg", b"jpg", 1000)
        cfg = _cfg(root, cloud_extensions="m2ts", bluray_mode="largest_m2ts")
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        result = _run(engine, cfg)
        assert result.success and result.media_written == 1
        strm = root / "local/奇迹梦之队 (2026).strm"
        assert strm.exists()
        assert "large00000000001" in strm.read_text(encoding="utf-8")


def test_empty_only_paths_is_not_a_full_scan():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        adapter.add("/115/Media/Film.mkv", b"video", 1000)
        cfg = _cfg(root)
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        result = _run(engine, cfg, only_paths=[])
        assert result.success and result.scanned == 0 and result.media_written == 0
        assert not (root / "local/Film.strm").exists()


def test_state_recent_stats_can_filter_instance():
    class FakePlugin:
        def __init__(self):
            self.data = {}
        def get_data(self, key):
            return self.data.get(key)
        def save_data(self, key, value):
            self.data[key] = value
    store = state_mod.SyncStateStore(FakePlugin())
    store.append_run({"instance_id": "a", "success": True, "scanned": 3, "new_files": 1})
    store.append_run({"instance_id": "b", "success": True, "scanned": 5, "new_files": 2})
    assert store.recent_stats(24)["scanned"] == 8
    assert store.recent_stats(24, instance_id="b")["scanned"] == 5
    assert store.recent_stats(24, instance_id="b")["new_files"] == 2


def test_cloud_unsupported_extension_counts_as_skipped():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        adapter = FakeAdapter()
        adapter.add("/115/Media/Film.mkv", b"video", 1000)
        adapter.add("/115/Media/readme.txt", b"unmanaged", 1000)
        cfg = _cfg(root)
        engine = engine_mod.SyncEngine(cfg, adapter, base_url="http://mp.test/x", now=lambda: 2000.0, sleep=lambda _: None)
        result = _run(engine, cfg)
        assert result.success and result.media_written == 1
        assert result.scanned == 2 and result.skipped == 1
