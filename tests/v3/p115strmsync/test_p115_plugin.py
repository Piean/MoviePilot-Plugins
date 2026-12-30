"""P115StrmSync 插件入口测试（最小 MoviePilot 宿主桩）。"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import time
import types
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = ROOT / "plugins.v3" / "p115strmsync"


class EventType(Enum):
    TransferComplete = "TransferComplete"
    MetadataScrape = "MetadataScrape"


class MessageType(Enum):
    Plugin = "Plugin"


class EventManager:
    def __init__(self):
        self.registered = []
        self.sent = []
        self.removed = []

    def remove_event_listener(self, event_type, handler):
        self.removed.append((event_type, handler))
        self.registered = [
            (events, fn) for events, fn in self.registered
            if not (event_type in events and fn.__name__ == handler.__name__)
        ]

    def register(self, events):
        def deco(fn):
            self.registered.append((events, fn))
            return fn
        return deco

    def send_event(self, event_type, data):
        self.sent.append((event_type, data))


class StubPluginBase:
    def __init__(self):
        self._data = {}
        self.posted = []
        self._data_path = None

    def get_data_path(self):
        import tempfile
        if self._data_path is None:
            self._data_path = tempfile.mkdtemp(prefix="p115strm-test-")
        return self._data_path

    def get_data(self, key):
        return self._data.get(key)

    def save_data(self, key, value):
        self._data[key] = value

    def post_message(self, **kwargs):
        self.posted.append(kwargs)


def install_stubs():
    for name in [
        "app", "app.sdk", "app.sdk.plugin", "app.sdk.logging", "app.sdk.events",
        "app.schemas", "app.schemas.types", "app.plugins",
    ]:
        sys.modules.pop(name, None)
    app = types.ModuleType("app"); app.__path__ = []
    schemas = types.ModuleType("app.schemas"); schemas.__path__ = []
    schema_types = types.ModuleType("app.schemas.types")
    schema_types.EventType = EventType
    schema_types.MessageType = MessageType
    sdk = types.ModuleType("app.sdk"); sdk.__path__ = []
    sdk_plugin = types.ModuleType("app.sdk.plugin")
    sdk_plugin._PluginBase = StubPluginBase
    sdk_logging = types.ModuleType("app.sdk.logging")
    sdk_logging.logger = SimpleNamespace(
        info=lambda m: None, warning=lambda m: None, error=lambda m: None, debug=lambda m: None
    )
    sdk_events = types.ModuleType("app.sdk.events")
    em = EventManager()
    sdk_events.eventmanager = em
    plugins = types.ModuleType("app.plugins")
    plugins._PluginBase = StubPluginBase
    for name, mod in {
        "app": app, "app.sdk": sdk, "app.sdk.plugin": sdk_plugin,
        "app.sdk.logging": sdk_logging, "app.sdk.events": sdk_events,
        "app.schemas": schemas, "app.schemas.types": schema_types,
        "app.plugins": plugins,
    }.items():
        sys.modules[name] = mod
    app.schemas = schemas
    app.sdk = sdk
    app.plugins = plugins
    sdk.plugin = sdk_plugin
    sdk.logging = sdk_logging
    sdk.events = sdk_events
    schemas.types = schema_types
    return em


def load_plugin(module_name="p115strm_plugin_under_test"):
    spec = importlib.util.spec_from_file_location(module_name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def make_plugin(config):
    em = install_stubs()
    module = load_plugin()
    plugin = module.P115StrmSync()
    plugin.init_plugin(config)
    return module, plugin, em


def test_plugin_metadata_matches_package_index():
    package = json.loads((ROOT / "package.v3.json").read_text(encoding="utf-8"))["P115StrmSync"]
    module, plugin, _ = make_plugin({"enabled": False})
    cls = module.P115StrmSync
    assert cls.plugin_name == package["name"] == "115 STRM同步助手"
    assert cls.plugin_version == package["version"] == "3.2.18"
    assert cls.plugin_author == package["author"] == "Piean"
    assert cls.plugin_desc == package["description"]
    assert (ROOT / "icons" / package["icon"]).is_file()






def test_adaptive_tick_runs_only_due_cloud_instances():
    module, plugin, _ = make_plugin({
        "enabled": True,
        "storage_id": "u115",
        "instances": [{
            "id": "i1", "name": "测试", "enabled": True, "direction": "cloud_to_local",
            "source_path": "/115/Media", "target_path": "/tmp/strm",
        }],
    })
    calls = []
    plugin._spawn_run = lambda instance_id, **kwargs: calls.append((instance_id, kwargs.get("trigger")))
    plugin._state_store.set_next_due("i1", time.time() + 3600)
    plugin._adaptive_tick()
    assert calls == []
    plugin._state_store.set_next_due("i1", time.time() - 1)
    plugin._adaptive_tick()
    assert calls == [("i1", "scheduled")]
    # 到期的实例被推后 1 分钟占位，避免下一分钟 tick 重复触发同一个实例。
    assert plugin._state_store.next_due("i1") > time.time() + 30


def test_adaptive_interval_follows_mp_thresholds():
    module, plugin, _ = make_plugin({"enabled": False})
    assert module.adaptive_interval_minutes(0) == 5
    assert module.adaptive_interval_minutes(99) == 5
    assert module.adaptive_interval_minutes(100) == 10
    assert module.adaptive_interval_minutes(499) == 10
    assert module.adaptive_interval_minutes(500) == 15
    assert module.adaptive_interval_minutes(999) == 15
    assert module.adaptive_interval_minutes(1000) == 30


def test_plugin_metadata_and_api_surface():
    module, plugin, _ = make_plugin({"enabled": False})
    assert plugin.get_state() is False
    assert module.P115StrmSync.plugin_name == "115 STRM同步助手"
    assert module.P115StrmSync.plugin_version == "3.2.18"
    assert module.P115StrmSync.plugin_config_prefix == "p115strmsync_"
    paths = {item["path"] for item in plugin.get_api()}
    assert {"/overview", "/storages", "/run", "/directory_diff", "/clear_snapshot", "/reset_cursor", "/redirect_url"} <= paths
    assert module.P115StrmSync.get_render_mode() == ("vue", "dist/assets")


def test_event_handler_matches_global_listen_longest_source():
    install_stubs()
    module = load_plugin("p115strm_plugin_event_test")
    plugin = module.P115StrmSync()
    plugin.init_plugin({
        "enabled": True,
        "storage_id": "",
        "mp_transfer_listen": True,
        "instances": [
            {"id": "root", "name": "根目录", "enabled": True, "direction": "cloud_to_local",
             "source_path": "/115/Media", "target_path": "/tmp/root"},
            {"id": "deep", "name": "Show", "enabled": True, "direction": "cloud_to_local",
             "source_path": "/115/Media/Show", "target_path": "/tmp/deep"},
        ],
    })
    spawned = []
    plugin._spawn_run = lambda instance_id, **kwargs: spawned.append((instance_id, kwargs))
    event = SimpleNamespace(event_data={
        "transferinfo": {
            "success": True,
            "target_item": {"storage": "u115", "path": "/115/Media/Show/EP01.mkv", "name": "EP01.mkv", "type": "file"},
            "target_diritem": {"storage": "u115", "path": "/115/Media/Show", "type": "dir"},
            "file_list_new": ["/115/Media/Show/EP01.mkv"],
        }
    })
    plugin._on_transfer_complete(event)
    assert spawned and spawned[0][0] == "deep"
    assert spawned[0][1]["trigger"] == "mp_event"
    assert "/115/Media/Show/EP01.mkv" in spawned[0][1]["only_paths"]

    # 禁用的更深实例不参与，回退到包含该整理目录的更高层实例。
    plugin.init_plugin({
        "enabled": True,
        "storage_id": "",
        "mp_transfer_listen": True,
        "instances": [
            {"id": "root", "name": "根目录", "enabled": True, "direction": "cloud_to_local",
             "source_path": "/115/Media", "target_path": "/tmp/root"},
            {"id": "deep", "name": "Show", "enabled": False, "direction": "cloud_to_local",
             "source_path": "/115/Media/Show", "target_path": "/tmp/deep"},
        ],
    })
    spawned.clear()
    plugin._spawn_run = lambda instance_id, **kwargs: spawned.append((instance_id, kwargs))
    plugin._on_transfer_complete(event)
    assert spawned and spawned[0][0] == "root"

    # 开关关闭或失败事件都不触发。
    plugin._config.mp_transfer_listen = False
    spawned.clear()
    plugin._on_transfer_complete(event)
    assert not spawned
    plugin._config.mp_transfer_listen = True
    plugin._on_transfer_complete(SimpleNamespace(event_data={"transferinfo": {"success": False}}))
    assert not spawned


def test_transfer_complete_register_binds_single_event_argument_handler():
    em = install_stubs()
    module = load_plugin("p115strm_plugin_event_registration_test")
    plugin = module.P115StrmSync()
    plugin.init_plugin({
        "enabled": True,
        "storage_id": "",
        "mp_transfer_listen": True,
        "instances": [{
            "id": "deep", "name": "Show", "enabled": True, "direction": "cloud_to_local",
            "source_path": "/115/Media/Show", "target_path": "/tmp/deep",
        }],
    })
    handlers = [fn for events, fn in em.registered if EventType.TransferComplete in events]
    assert [fn.__name__ for fn in handlers] == ["_on_transfer_complete"]
    assert handlers[0].__code__.co_argcount == 2  # self + event，不能把辅助方法注册成事件入口

    spawned = []
    plugin._spawn_run = lambda instance_id, **kwargs: spawned.append((instance_id, kwargs))
    event = SimpleNamespace(event_data={
        "transferinfo": {
            "success": True,
            "target_item": {"storage": "u115", "path": "/115/Media/Show/EP01.mkv", "name": "EP01.mkv", "type": "file"},
            "target_diritem": {"storage": "u115", "path": "/115/Media/Show", "type": "dir"},
            "file_list_new": ["/115/Media/Show/EP01.mkv"],
        }
    })
    handlers[0](plugin, event)
    assert spawned and spawned[0][0] == "deep"
    assert spawned[0][1]["trigger"] == "mp_event"


def test_base_url_auto_appends_redirect_route():
    module, plugin, _ = make_plugin({"enabled": False, "moviepilot_address": "http://mp.example.com/"})
    assert plugin._base_url() == "http://mp.example.com/api/v1/plugin/P115StrmSync/redirect_url"
    # 已填写完整插件路由时原样使用
    plugin._config.moviepilot_address = "http://mp.example.com/api/v1/plugin/P115StrmSync/redirect_url"
    assert plugin._base_url() == "http://mp.example.com/api/v1/plugin/P115StrmSync/redirect_url"




def test_run_instance_updates_cursor_after_success_and_reset():
    module, plugin, _ = make_plugin({
        "enabled": True,
        "storage_id": "u115",
        "instances": [{
            "id": "i1", "name": "测试", "enabled": True, "direction": "cloud_to_local",
            "source_path": "/115/Media", "target_path": "/tmp/strm", "start_time": 0,
        }],
    })

    class FakeAdapter:
        def resolve_storage_id(self):
            return "u115"

    module.MPStorageAdapter = lambda storage_id: FakeAdapter()

    class FakeEngine:
        def run_instance(self, instance, **kwargs):
            return module.SyncRunResult(
                instance_id=instance.id, instance_name=instance.name,
                direction=instance.direction, trigger=kwargs.get("trigger", "manual"),
                success=True, cursor_before=0, cursor_after=2000, media_written=1,
            )

    plugin._build_engine = lambda adapter, config: FakeEngine()
    result = plugin._run_instance_by_id("i1", "manual")
    assert result.success
    state = plugin._state_store.snapshot()
    assert state["cursors"]["i1"]["cursor"] == 2000
    assert state["runs"][-1]["media_written"] == 1
    plugin._snapshot_store.save("i1", {"/115/Media/a.mkv": {"size": 1, "modify_time": 1, "fileid": "f"}})
    assert plugin._snapshot_store.load("i1")
    reset = plugin.api_clear_snapshot({"instance_id": "i1"})
    assert reset["success"]
    assert plugin._snapshot_store.load("i1") is None
    assert plugin._state_store.cursor_for(plugin._config.instances[0]) == 0
    # 旧接口同样走清除快照，避免旧前端只重置游标而继续使用旧快照
    plugin._snapshot_store.save("i1", {"/115/Media/a.mkv": {"size": 1, "modify_time": 1, "fileid": "f"}})
    old_reset = plugin.api_reset_cursor({"instance_id": "i1"})
    assert old_reset["success"] and plugin._snapshot_store.load("i1") is None


def test_overview_reports_builtin_checkin_disabled_reason():
    module, plugin, _ = make_plugin({
        "enabled": True,
        "notify_enabled": False,
        "instances": [{
            "id": "i1", "name": "测试", "enabled": True, "direction": "cloud_to_local",
            "source_path": "/115/Media", "target_path": "/tmp/strm",
        }],
    })
    overview = plugin.api_overview()
    assert overview["capabilities"]["checkin"] is False
    assert "签到" in overview["capabilities"]["checkin_reason"]
    assert overview["instances"][0]["cursor"] == 0
    assert overview["instances"][0]["stats_24h"]["scanned"] == 0
    assert overview["instances"][0]["snapshot_count"] is None
    assert overview["stats_24h"]["scanned"] == 0 and overview["stats_24h"]["hours"] == 24
    # 存储缺失时会明确报错但仍返回实例状态
    assert overview["storage"]["available"] is False
    assert overview["storage"]["message"]




def test_snapshot_incremental_passes_only_changed_paths_and_manual_bypasses_age():
    module, plugin, _ = make_plugin({
        "enabled": True,
        "storage_id": "u115",
        "mp_transfer_listen": True,
        "instances": [{
            "id": "i1", "name": "测试", "enabled": True, "direction": "cloud_to_local",
            "source_path": "/115/Media", "target_path": "/tmp/strm", "start_time": 0,
        }],
    })

    class FakeAdapter:
        def __init__(self):
            self.calls = 0

        def resolve_storage_id(self):
            return "u115"

        def snapshot_cloud_files(self, storage_id, source_path, previous_snapshot=None):
            self.calls += 1
            return {
                "/115/Media/a.mkv": {"size": 10, "modify_time": 100, "fileid": "f1"},
                "/115/Media/b.mkv": {"size": 20, "modify_time": 200, "fileid": "f2"},
            }

    class FakeEngine:
        def __init__(self):
            self.calls = []

        def run_instance(self, instance, **kwargs):
            self.calls.append(kwargs)
            return module.SyncRunResult(
                instance_id=instance.id, instance_name=instance.name,
                direction=instance.direction, trigger=kwargs.get("trigger", "manual"),
                success=True, cursor_before=params_cursor, cursor_after=2200, media_written=1,
            )

    from importlib import import_module
    snap_mod = import_module("p115strm_plugin_under_test.snapshot_store")
    plugin._snapshot_store = snap_mod.SnapshotStore(plugin, base=Path(tempfile.mkdtemp()))
    inst = plugin._config.instances[0]
    plugin._snapshot_store.save(inst.id, {
        "/115/Media/a.mkv": {"size": 10, "modify_time": 100, "fileid": "f1"},
        "/115/Media/old.mkv": {"size": 30, "modify_time": 50, "fileid": "f3"},
    })
    plugin._state_store.set_cursor(inst, 100)
    params_cursor = 100
    adapter = FakeAdapter()
    module.MPStorageAdapter = lambda storage_id: adapter
    fake_engine = FakeEngine()
    plugin._build_engine = lambda a, c: fake_engine
    result = plugin._run_instance_by_id("i1", "manual")
    assert result.success
    call = fake_engine.calls[0]
    assert call["only_paths"] == ["/115/Media/b.mkv"]
    assert call["bypass_age_guard"] is True
    assert call["bypass_cursor"] is True
    assert call["update_cursor"] is True
    assert plugin._state_store.cursor_for(inst) == 2200
    assert "/115/Media/b.mkv" in plugin._snapshot_store.load(inst.id)
    assert "/115/Media/old.mkv" not in plugin._snapshot_store.load(inst.id)
    assert plugin._state_store.snapshot_meta(inst.id)["count"] == 2




def test_browse_dir_lists_local_and_115_subdirectories():
    module, plugin, _ = make_plugin({"enabled": False})
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "电影").mkdir()
        (root / "电视剧").mkdir()
        (root / "not-a-dir.txt").write_text("x")
        result = plugin.api_browse_dir({"path": tmp, "is_local": True})
        assert result["success"]
        assert [item["name"] for item in result["items"]] == ["电影", "电视剧"]
        assert all(item["is_dir"] for item in result["items"])

    class FakeAdapter:
        def resolve_storage_id(self):
            return "u115"

        def list_cloud_children(self, storage_id, path):
            return [
                SimpleNamespace(type="dir", path="/115/Media/电影/", name="电影"),
                SimpleNamespace(type="file", path="/115/Media/电影.mkv", name="电影.mkv"),
            ]

    module.MPStorageAdapter = lambda storage_id: FakeAdapter()
    result = plugin.api_browse_dir({"path": "/115/Media", "is_local": False})
    assert result["success"]
    assert result["path"] == "/115/Media"
    assert result["items"] == [{"name": "电影", "path": "/115/Media/电影", "is_dir": True}]


def test_notification_uses_official_post_message_when_enabled():
    module, plugin, _ = make_plugin({"enabled": True, "notify_enabled": True, "notify_language": "zh"})
    # 绕过真实引擎，仅验证通知出口
    from importlib import import_module
    result_mod = import_module("p115strm_plugin_under_test.sync_engine")
    inst = plugin._config.instances[0] if plugin._config.instances else None
    if inst is None:
        from importlib import import_module as im
        cfg_mod = im("p115strm_plugin_under_test.config")
        inst = cfg_mod.SyncInstance.from_dict({"id": "i1", "source_path": "/115/a", "target_path": "/tmp/a"})
    result = result_mod.SyncRunResult(instance_id=inst.id, instance_name="测试", success=True, media_written=1)
    plugin._notify_result(inst, result)
    assert plugin.posted
    assert plugin.posted[0]["title"].startswith("115 STRM 同步完成")


def test_service_uses_one_minute_adaptive_dispatch():
    module, plugin, _ = make_plugin({
        "enabled": True,
        "storage_id": "u115",
        "instances": [{
            "id": "i1", "name": "测试", "enabled": True, "direction": "cloud_to_local",
            "source_path": "/115/Media", "target_path": "/tmp/strm",
        }],
    })
    aps = types.ModuleType("apscheduler")
    aps.__path__ = []
    triggers = types.ModuleType("apscheduler.triggers")
    triggers.__path__ = []
    cron = types.ModuleType("apscheduler.triggers.cron")

    class CronTrigger:
        @classmethod
        def from_crontab(cls, expression):
            return ("cron", expression)

    cron.CronTrigger = CronTrigger
    sys.modules["apscheduler"] = aps
    sys.modules["apscheduler.triggers"] = triggers
    sys.modules["apscheduler.triggers.cron"] = cron
    try:
        services = plugin.get_service()
        assert services and services[0]["id"] == "P115StrmSync_adaptive_dispatch"
        assert services[0]["trigger"] == ("cron", "* * * * *")
        assert services[0]["func"] == plugin._adaptive_tick
    finally:
        for key in ["apscheduler.triggers.cron", "apscheduler.triggers", "apscheduler"]:
            sys.modules.pop(key, None)


def test_overview_includes_115_account_info():
    module, plugin, _ = make_plugin({
        "enabled": True,
        "storage_id": "u115",
        "instances": [{
            "id": "i1", "name": "测试", "enabled": True, "direction": "cloud_to_local",
            "source_path": "/115/Media", "target_path": "/tmp/strm",
        }],
    })

    class FakeAdapter:
        def resolve_storage_id(self):
            return "u115"

    module.MPStorageAdapter = lambda storage_id: FakeAdapter()

    class FakeU115Pan:
        def __init__(self, storage_id=None):
            self.storage_id = storage_id

        def _request_api(self, method, endpoint, result_key=None, **kwargs):
            assert method == "GET" and endpoint == "/open/user/info"
            return {
                "user_id": 123456,
                "user_name": "piean",
                "rt_space_info": {
                    "all_total": {"size": 40 * 1024 ** 4, "size_format": "40TB"},
                    "all_use": {"size": 10 * 1024 ** 4, "size_format": "10TB"},
                    "all_remain": {"size": 30 * 1024 ** 4, "size_format": "30TB"},
                },
                "vip_info": {"level_name": "超级会员", "expire": 1893456000},
            }

    injected = ["app.modules", "app.modules.filemanager",
                "app.modules.filemanager.storages", "app.modules.filemanager.storages.u115"]
    for name in injected:
        sys.modules[name] = types.ModuleType(name)
    sys.modules["app.modules.filemanager.storages.u115"].U115Pan = FakeU115Pan
    try:
        account = plugin.api_overview()["account"]
        assert account["available"] is True
        assert account["user_name"] == "piean"
        assert account["user_id"] == "123456"
        assert account["vip"]["level_name"] == "超级会员"
        assert account["space"]["total"] == 40 * 1024 ** 4
        assert account["space"]["used_text"] == "10TB"
        assert account["checkin"]["supported"] is False
        assert "签到" in account["checkin"]["label"]

        class FailingPan:
            def __init__(self, storage_id=None):
                raise RuntimeError("no account")

        sys.modules["app.modules.filemanager.storages.u115"].U115Pan = FailingPan
        plugin._account_cache = None
        failed = plugin.api_overview()["account"]
        assert failed["available"] is False
        assert "读取 115 账号信息失败" in failed["message"]
    finally:
        for name in injected:
            sys.modules.pop(name, None)


def test_cloud_children_at_root_does_not_use_get_info():
    module, plugin, _ = make_plugin({"enabled": False})
    from importlib import import_module
    mp_storage = import_module("p115strm_plugin_under_test.mp_storage")
    adapter = mp_storage.MPStorageAdapter()
    adapter._file_item = staticmethod(
        lambda storage, path, typ, name="": SimpleNamespace(storage=storage, path=path, type=typ, name=name, fileid=None)
    )
    calls = {}

    class Chain:
        def list_files(self, fileitem, recursion=False):
            calls["path"] = fileitem.path
            calls["fileid"] = fileitem.fileid
            calls["recursion"] = recursion
            return [SimpleNamespace(type="dir", path="/Media/", name="Media")]

    adapter._chain = lambda: Chain()
    adapter.get_cloud_item = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("root must not call get_info"))
    items = adapter.list_cloud_children("u115", "/")
    assert calls == {"path": "/", "fileid": None, "recursion": False}
    assert [item.name for item in items] == ["Media"]


def test_redirect_url_binds_client_user_agent_and_caches():
    # 提供最小 FastAPI responses stub
    fastapi = types.ModuleType("fastapi")
    fastapi.__path__ = []
    responses = types.ModuleType("fastapi.responses")

    class Response:
        def __init__(self, status_code=200, content=""):
            self.status_code = status_code
            self.content = content
            self.headers = {}

    class RedirectResponse(Response):
        def __init__(self, url="", status_code=302):
            super().__init__(status_code=status_code)
            self.url = url

    responses.Response = Response
    responses.RedirectResponse = RedirectResponse
    fastapi.responses = responses
    sys.modules["fastapi"] = fastapi
    sys.modules["fastapi.responses"] = responses
    try:
        module, plugin, _ = make_plugin({"enabled": False, "storage_id": "u115"})
        seen = []

        class FakeAdapter:
            def resolve_storage_id(self):
                return "u115"

            def get_stream_url_by_pickcode(self, storage_id, pickcode, user_agent=""):
                seen.append((storage_id, pickcode, user_agent))
                return (
                    f"https://cdn.test/{pickcode}?t={int(time.time()) + 900}",
                    {"User-Agent": user_agent},
                )

        module.MPStorageAdapter = lambda storage_id: FakeAdapter()
        request = SimpleNamespace(headers={"user-agent": "Emby/4.8.0.0"})
        resp = plugin.api_redirect_url(request, pickcode="d0zq7zjb3gnnexlzk")
        assert resp.status_code == 302
        assert seen == [("u115", "d0zq7zjb3gnnexlzk", "Emby/4.8.0.0")]
        # 同一 UA 命中缓存，不重复请求 115 downurl
        plugin.api_redirect_url(request, pickcode="d0zq7zjb3gnnexlzk")
        assert len(seen) == 1
        # 不同 UA 必须重新按新 UA 签发
        plugin.api_redirect_url(
            SimpleNamespace(headers={"user-agent": "Jellyfin/10.9"}),
            pickcode="d0zq7zjb3gnnexlzk",
        )
        assert seen[-1][2] == "Jellyfin/10.9"
    finally:
        sys.modules.pop("fastapi.responses", None)
        sys.modules.pop("fastapi", None)


def test_adapter_downurl_uses_client_user_agent_header():
    module, plugin, _ = make_plugin({"enabled": False})
    from importlib import import_module

    mp_storage = import_module("p115strm_plugin_under_test.mp_storage")
    adapter = mp_storage.MPStorageAdapter("u115")
    calls = []

    class FakePan:
        def __init__(self, storage_id):
            calls.append(("init", storage_id))
            self._request_utils = SimpleNamespace(_headers={"Authorization": "Bearer token", "User-Agent": "W115Storage/2.0"})

        @property
        def access_token(self):
            return "token"

        def _request_api(self, method, endpoint, result_key, **kwargs):
            calls.append((method, endpoint, result_key, kwargs))
            return {"pc": {"url": {"url": "https://cdn.test/video?t=1798351982"}}}

    u115_mod = types.ModuleType("app.modules.filemanager.storages.u115")
    u115_mod.U115Pan = FakePan
    app_mod = sys.modules["app"]
    fm_mod = sys.modules.get("app.modules.filemanager")
    if fm_mod is None:
        fm_mod = types.ModuleType("app.modules.filemanager")
        fm_mod.__path__ = []
        sys.modules["app.modules.filemanager"] = fm_mod
        app_mod.modules = SimpleNamespace(filemanager=fm_mod) if not hasattr(app_mod, "modules") else app_mod.modules
    storages_mod = sys.modules.get("app.modules.filemanager.storages")
    if storages_mod is None:
        storages_mod = types.ModuleType("app.modules.filemanager.storages")
        storages_mod.__path__ = []
        sys.modules["app.modules.filemanager.storages"] = storages_mod
        fm_mod.storages = storages_mod
    sys.modules["app.modules.filemanager.storages.u115"] = u115_mod
    storages_mod.u115 = u115_mod
    try:
        result = adapter.get_stream_url_by_pickcode("u115", "pc", user_agent="Emby/4.8")
        assert result == ("https://cdn.test/video?t=1798351982", {"User-Agent": "Emby/4.8"})
        assert calls[-1][0] == "POST" and calls[-1][1] == "/open/ufile/downurl"
        assert calls[-1][3]["headers"] == {"Authorization": "Bearer token", "User-Agent": "Emby/4.8"}
        assert calls[-1][3]["data"] == {"pick_code": "pc"}
    finally:
        sys.modules.pop("app.modules.filemanager.storages.u115", None)


def test_init_removes_stale_match_transfer_subscription():
    em = install_stubs()
    module = load_plugin("p115strm_plugin_stale_subscription_test")
    # 模拟旧版本把事件订阅留在辅助方法上的 Registry 残留
    em.registered.append(([EventType.TransferComplete], module.P115StrmSync._match_transfer_instance))
    plugin = module.P115StrmSync()
    plugin.init_plugin({"enabled": False})
    transfer_handlers = [fn for events, fn in em.registered if EventType.TransferComplete in events]
    assert [fn.__name__ for fn in transfer_handlers] == ["_on_transfer_complete"]
    assert any(event is EventType.TransferComplete and fn.__name__ == "_match_transfer_instance" for event, fn in em.removed)
    # 旧订阅即使仍在窗口内被调用也不能再抛缺少 dir_path 的异常
    assert plugin._match_transfer_instance(SimpleNamespace(event_data={})) == (None, [])


def test_overview_reports_server_timezone_for_display():
    from datetime import datetime as _datetime
    module, plugin, _ = make_plugin({"enabled": True, "storage_id": "", "instances": []})
    overview = plugin.api_overview()
    expected = int(_datetime.now().astimezone().utcoffset().total_seconds())
    assert overview["timezone_offset_seconds"] == expected
    assert overview["server_time"]


def test_init_registers_transfer_handler_and_declares_storage_instance_support():
    install_stubs()
    module = load_plugin("p115strm_plugin_explicit_subscription_test")
    assert module.P115StrmSync.supports_storage_instances is True
    plugin = module.P115StrmSync()
    calls = []

    class FakeEventManager:
        def remove_event_listener(self, etype, handler):
            calls.append(("remove", handler.__name__))

        def add_event_listener(self, etype, handler):
            calls.append(("add", handler.__name__))

        def enable_event_handler(self, target):
            calls.append(("enable", target.__name__))

    module.eventmanager = FakeEventManager()
    plugin.init_plugin({"enabled": True, "mp_transfer_listen": True, "storage_id": "", "instances": []})
    assert ("remove", "_match_transfer_instance") in calls
    assert ("add", "_on_transfer_complete") in calls
    assert ("enable", "P115StrmSync") in calls


def test_storage_matches_uses_resolved_instance_id():
    module, plugin, _ = make_plugin({"enabled": True, "storage_id": "", "instances": []})

    class FakeAdapter:
        def __init__(self, storage_id):
            self.storage_id = storage_id

        def resolve_storage_id(self):
            return "u115-primary"

    module.MPStorageAdapter = FakeAdapter
    assert plugin._storage_matches("u115-primary") is True
    assert plugin._storage_matches("u115") is True
    assert plugin._storage_matches("alipan") is False
