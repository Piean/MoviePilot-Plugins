"""插件入口、模块路径、重入旁路与 MP 精确调用的契约测试（用最小宿主桩）。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sys
import types
from enum import Enum
from types import SimpleNamespace

from support import PLUGIN_DIR


class _StubMediaType(Enum):
    MOVIE = "电影"
    TV = "电视剧"
    MUSIC = "音乐"
    UNKNOWN = "未知"


class _StubMediaSource(str, Enum):
    Douban = "douban"
    TMDB = "themoviedb"
    IMDb = "imdb"

    def __str__(self):
        return self.value


class _StubPluginBase:
    def __init__(self):
        self._data = {}

    def get_data(self, key):
        return self._data.get(key)

    def save_data(self, key, value):
        self._data[key] = value

    def update_config(self, *args, **kwargs):
        return True


class _StubMediaInfo:
    pass


class _StubMetaBase:
    pass


class _StubLogger:
    def __init__(self):
        self.messages = []

    def info(self, message):
        self.messages.append(("info", str(message)))

    def warning(self, message):
        self.messages.append(("warning", str(message)))

    def error(self, message):
        self.messages.append(("error", str(message)))

    def debug(self, message):
        self.messages.append(("debug", str(message)))


def _install_stubs():
    app = types.ModuleType("app")
    app.__path__ = []
    schemas = types.ModuleType("app.schemas")
    schemas.__path__ = []
    schema_types = types.ModuleType("app.schemas.types")
    schema_types.MediaType = _StubMediaType
    schema_types.MediaSource = _StubMediaSource
    sdk = types.ModuleType("app.sdk")
    sdk.__path__ = []
    sdk_plugin = types.ModuleType("app.sdk.plugin")
    sdk_plugin._PluginBase = _StubPluginBase
    sdk_media = types.ModuleType("app.sdk.media")
    sdk_media.MediaInfo = _StubMediaInfo
    sdk_media.MetaBase = _StubMetaBase
    sdk_logging = types.ModuleType("app.sdk.logging")
    sdk_logging.logger = _StubLogger()
    plugins = types.ModuleType("app.plugins")
    plugins.__path__ = []
    plugins._PluginBase = _StubPluginBase
    for name, module in {
        "app": app,
        "app.schemas": schemas,
        "app.schemas.types": schema_types,
        "app.sdk": sdk,
        "app.sdk.plugin": sdk_plugin,
        "app.sdk.media": sdk_media,
        "app.sdk.logging": sdk_logging,
        "app.plugins": plugins,
    }.items():
        sys.modules[name] = module
    app.schemas = schemas
    app.sdk = sdk
    app.plugins = plugins
    schemas.types = schema_types
    sdk.plugin = sdk_plugin
    sdk.media = sdk_media
    sdk.logging = sdk_logging
    return sdk_plugin


def _load_plugin(module_name="agent_plugin_under_test"):
    spec = importlib.util.spec_from_file_location(
        module_name,
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _payload(title="模型标题", overview="模型简介"):
    return {
        "same_media": True,
        "comparison": "same",
        "douban": {
            "media_source": "douban",
            "media_id": "1292052",
            "type": "movie",
            "title": title,
            "original_title": "The Shawshank Redemption",
            "year": "1994",
            "overview": overview,
        },
        "tmdb": {
            "media_source": "themoviedb",
            "media_id": "278",
            "type": "movie",
            "title": title,
            "original_title": "The Shawshank Redemption",
            "year": "1994",
            "overview": overview,
        },
    }


class _FakeClient:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = []

    def build_request_messages(self, payload, language):
        return [{"role": "user", "content": json.dumps(payload)}]

    async def complete_json(self, profile, messages):
        from agent_plugin_under_test.llm import ChatCompletion

        self.calls.append(profile.model)
        if not self.contents:
            raise RuntimeError("no fake content left")
        content = self.contents.pop(0)
        if isinstance(content, BaseException):
            raise content
        return ChatCompletion(
            content=content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
            usage={"total_tokens": 10},
        )


class _FakeChain:
    def __init__(self, native_results=None, exact_results=None):
        self.native_results = list(native_results or [])
        self.exact_results = list(exact_results or [])
        self.calls = []

    async def async_run_module(self, method, **kwargs):
        runtime = importlib.import_module("agent_plugin_under_test.runtime")
        self.calls.append(
            {
                "method": method,
                "kwargs": kwargs,
                "bypassed": runtime.is_bypassed(),
                "call_id": len(self.calls),
            }
        )
        if kwargs.get("media_id") is None:
            return self.native_results.pop(0) if self.native_results else None
        return self.exact_results.pop(0) if self.exact_results else None


def _native_result():
    return SimpleNamespace(
        media_source=_StubMediaSource.Douban,
        media_id="native-9",
        type=_StubMediaType.MOVIE,
        title="原生标题",
        overview="原生简介",
        season=None,
    )


def _exact_result():
    return SimpleNamespace(
        media_source=_StubMediaSource.Douban,
        media_id="1292052",
        type=_StubMediaType.MOVIE,
        title="MP 原标题",
        overview="MP 原简介",
        season=None,
        imdb_id="tt0111161",
    )


def _meta():
    return SimpleNamespace(
        org_string="The.Shawshank.Redemption.1994.mkv",
        title="The.Shawshank.Redemption",
        subtitle=None,
        cn_name=None,
        en_name="The Shawshank Redemption",
        original_name=None,
        year="1994",
        type=_StubMediaType.MOVIE,
        begin_season=None,
        end_season=None,
        total_season=0,
        begin_episode=None,
        end_episode=None,
        total_episode=0,
        isfile=True,
    )


def _torrent_meta():
    meta = _meta()
    meta.isfile = False
    return meta


def _make_plugin(monkeypatchless_config=None):
    _install_stubs()
    module = _load_plugin()
    plugin = module.AgentRecognize()
    cfg = {
        "enabled": True,
        "mode": "mp_fallback",
        "language": "zh",
        "trigger_scope": "all",  # 测试直接调用插件入口，不经过 MP Web API 栈
        "retry_count": 0,
        "models": [
            {
                "name": "测试模型",
                "enabled": True,
                "base_url": "https://provider.test/v1",
                "api_key": "secret",
                "model": "demo-model",
            }
        ],
    }
    if monkeypatchless_config:
        cfg.update(monkeypatchless_config)
    plugin.init_plugin(cfg)
    return module, plugin


def test_plugin_imports_and_module_surface():
    module, plugin = _make_plugin()
    assert plugin.get_state() is True
    assert plugin.get_render_mode() == ("vue", "dist/assets")
    modules = plugin.get_module()
    assert set(modules) == {"recognize_media", "async_recognize_media"}
    assert callable(modules["recognize_media"]) and callable(modules["async_recognize_media"])
    config = plugin.get_form()[1]
    assert config["language"] == "zh" and config["retry_count"] == 0
    assert config["models"][0]["enabled"] is True
    assert plugin.get_page() == []
    assert plugin.get_command() == []

    disabled_module, disabled = _make_plugin({"enabled": False})
    assert disabled.get_state() is False
    assert disabled.get_module() == {}
    # 没有启用完整模型时 get_state 仍可反映总开关，但模块入口为空
    invalid_module, invalid = _make_plugin({"models": []})
    assert invalid.get_state() is True
    assert invalid.get_module() == {}


def test_plugin_bypass_and_explicit_identity_do_not_enter_engine():
    module, plugin = _make_plugin()
    plugin.chain = _FakeChain()
    runtime = importlib.import_module("agent_plugin_under_test.runtime")

    class _MustNotRun:
        async def identify(self, **kwargs):
            raise AssertionError("engine should not run")

    plugin._engine = _MustNotRun()
    meta = _meta()
    # 显式 media_id：放行
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=meta,
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
            media_id="123",
        )
    )
    assert result is None and not plugin.chain.calls
    # 旁路令牌：立即返回
    with runtime.bypass_guard():
        result = asyncio.run(
            plugin.async_recognize_media(
                meta=meta,
                mtype=_StubMediaType.MOVIE,
                media_source=_StubMediaSource.Douban,
            )
        )
    assert result is None and not plugin.chain.calls
    # 音乐、非支持来源：放行
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=meta,
            mtype=_StubMediaType.MUSIC,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result is None and not plugin.chain.calls
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=meta,
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.IMDb,
        )
    )
    assert result is None and not plugin.chain.calls


def test_manual_scope_blocks_background_and_allows_manual_api_stack():
    module, plugin = _make_plugin({"mode": "ai_first", "trigger_scope": "manual"})
    plugin.chain = _FakeChain()

    class _MustNotRun:
        async def identify(self, **kwargs):
            raise AssertionError("engine should not run for background recognition")

    plugin._engine = _MustNotRun()
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.TMDB,
        )
    )
    assert result is None
    assert not plugin.chain.calls

    # 模拟 MP Web 手动识别端点调用栈：应放行进入引擎
    plugin.chain = _FakeChain(exact_results=[SimpleNamespace(
        media_source=_StubMediaSource.TMDB,
        media_id="278",
        type=_StubMediaType.MOVIE,
        title="MP 原标题",
        overview="MP 原简介",
        season=None,
    )])
    engine_module = importlib.import_module("agent_plugin_under_test.recognizer")
    plugin._engine = engine_module.RecognitionEngine(
        plugin._config,
        _FakeClient([_payload()]),
        logger=None,
        record_sink=plugin._history.append,
        sleep=lambda _: asyncio.sleep(0),
    )
    namespace = {
        "__name__": "app.api.endpoints.media",
        "asyncio": asyncio,
        "plugin": plugin,
        "meta": _meta(),
        "mtype": _StubMediaType.MOVIE,
        "source": _StubMediaSource.TMDB,
        "result": None,
    }
    exec(
        "async def recognize_file():\n"
        "    global result\n"
        "    result = await plugin.async_recognize_media(meta=meta, mtype=mtype, media_source=source)\n",
        namespace,
    )
    asyncio.run(namespace["recognize_file"]())
    assert namespace["result"] is not None
    assert plugin.chain.calls


def test_scope_paths_limits_to_configured_media_library():
    module, plugin = _make_plugin({
        "mode": "ai_first",
        "trigger_scope": "all",
        "scope_paths": ["/share/CACHEDEV3_DATA/Movie", "/share/CACHEDEV3_DATA/Drama"],
    })
    plugin.chain = _FakeChain()
    assert plugin._config.scope_paths == (
        "/share/CACHEDEV3_DATA/Movie",
        "/share/CACHEDEV3_DATA/Drama",
    )

    class _MustNotRun:
        async def identify(self, **kwargs):
            raise AssertionError("engine should not run outside media library")

    plugin._engine = _MustNotRun()
    outside = SimpleNamespace(
        org_string="/share/CACHEDEV2_DATA/Download/Goat.2026.mkv",
        isfile=True,
        title="Goat",
        year=2026,
        type=_StubMediaType.MOVIE,
    )
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=outside,
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.TMDB,
        )
    )
    assert result is None
    assert not plugin.chain.calls
    assert module._path_in_scope(
        SimpleNamespace(org_string="/share/CACHEDEV3_DATA/Movie/奇迹梦之队 (2026)/Goat.mkv"),
        plugin._config.scope_paths,
    ) is True
    assert module._path_in_scope(outside, plugin._config.scope_paths) is False


def test_mp_fallback_native_success_skips_all_models():
    module, plugin = _make_plugin({"mode": "mp_fallback"})
    plugin.chain = _FakeChain(native_results=[_native_result()])

    class _MustNotRun:
        def __init__(self):
            self.calls = 0

        async def identify(self, **kwargs):
            self.calls += 1
            raise AssertionError("engine must not run when native succeeds")

    must_not_run = _MustNotRun()
    plugin._engine = must_not_run
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result.media_id == "native-9"
    assert must_not_run.calls == 0
    assert len(plugin.chain.calls) == 1
    assert plugin.chain.calls[0]["bypassed"] is True
    assert plugin.chain.calls[0]["kwargs"]["media_id"] is None


def test_mp_fallback_model_success_calls_exact_id_once_and_applies_language():
    module, plugin = _make_plugin({"mode": "mp_fallback", "language": "zh"})
    runtime = importlib.import_module("agent_plugin_under_test.runtime")
    exact_obj = _exact_result()
    plugin.chain = _FakeChain(native_results=[None], exact_results=[exact_obj])
    client = _FakeClient([_payload("模型中文标题", "模型中文简介")])
    engine_module = importlib.import_module("agent_plugin_under_test.recognizer")
    plugin._engine = engine_module.RecognitionEngine(
        plugin._config,
        client,
        logger=None,
        record_sink=plugin._history.append,
        sleep=lambda _: asyncio.sleep(0),
    )
    meta = _meta()
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=meta,
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result.media_id == "1292052"
    assert result.title == "模型中文标题"
    assert result.overview == "模型中文简介"
    latest = plugin._history.snapshot()["items"][0]
    assert latest["douban"]["title"] == "模型中文标题"
    assert latest["douban"]["year"] == "1994"
    assert latest["tmdb"]["title"] == "模型中文标题"
    # 结果对象是 MP 结果的副本，不污染 MP 返回对象
    assert result is not exact_obj
    assert exact_obj.title == "MP 原标题" and exact_obj.overview == "MP 原简介"
    # 调用链：先 native 探测（无 media_id），再一次精确识别
    assert [call["kwargs"].get("media_id") for call in plugin.chain.calls] == [None, "1292052"]
    exact_kwargs = plugin.chain.calls[1]["kwargs"]
    assert exact_kwargs["media_source"] is _StubMediaSource.Douban
    assert exact_kwargs["mtype"] is _StubMediaType.MOVIE
    assert exact_kwargs["cache"] is True
    assert plugin.chain.calls[1]["bypassed"] is True
    assert runtime.is_bypassed() is False
    # 原 meta 在成功后写回类型（模型 type）
    assert meta.type is _StubMediaType.MOVIE
    assert client.calls == ["demo-model"]


def test_ai_first_success_only_calls_exact_mp_and_model_failure_returns_none():
    module, plugin = _make_plugin({"mode": "ai_first", "retry_count": 0})
    plugin.chain = _FakeChain(exact_results=[_exact_result()])
    client = _FakeClient([_payload()])
    engine_module = importlib.import_module("agent_plugin_under_test.recognizer")
    plugin._engine = engine_module.RecognitionEngine(
        plugin._config, client, logger=None, sleep=lambda _: asyncio.sleep(0)
    )
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result.media_id == "1292052"
    assert len(plugin.chain.calls) == 1
    assert plugin.chain.calls[0]["kwargs"]["media_id"] == "1292052"

    module2, plugin2 = _make_plugin({"mode": "ai_first", "retry_count": 0})
    plugin2.chain = _FakeChain()
    bad = _payload()
    bad["same_media"] = False
    client2 = _FakeClient([bad])
    plugin2._engine = engine_module.RecognitionEngine(
        plugin2._config, client2, logger=None, sleep=lambda _: asyncio.sleep(0)
    )
    result = asyncio.run(
        plugin2.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result is None
    assert not plugin2.chain.calls  # 不主动调用 MP；交给宿主自己的规则


def test_mp_exact_failure_does_not_retry_or_switch_models():
    module, plugin = _make_plugin(
        {
            "mode": "mp_fallback",
            "retry_count": 2,
            "models": [
                {"name": "A", "enabled": True, "base_url": "https://a.test/v1", "model": "ma"},
                {"name": "C", "enabled": True, "base_url": "https://c.test/v1", "model": "mc"},
            ],
        }
    )
    plugin.chain = _FakeChain(native_results=[None], exact_results=[None])
    client = _FakeClient([_payload(), _payload()])
    engine_module = importlib.import_module("agent_plugin_under_test.recognizer")
    plugin._engine = engine_module.RecognitionEngine(
        plugin._config,
        client,
        logger=None,
        record_sink=plugin._history.append,
        sleep=lambda _: asyncio.sleep(0),
    )
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result is None
    assert client.calls == ["ma"]  # MP 失败后不再调用模型 A/C
    assert [c["kwargs"].get("media_id") for c in plugin.chain.calls] == [None, "1292052"]
    assert plugin._history.snapshot()["items"][0]["status"] == "mp_failed"


def test_tv_candidate_fields_are_passed_to_mp_and_written_after_success():
    module, plugin = _make_plugin({"mode": "ai_first"})
    schemas = importlib.import_module("agent_plugin_under_test.schemas")
    primary = schemas.SourceMediaInfo(
        media_source="douban",
        media_id="26647087",
        type="tv",
        title="三体",
        season=1,
        episode_start=5,
        episode_end=6,
        overview="模型简介",
    )
    meta = _meta()
    meta.type = _StubMediaType.UNKNOWN
    meta.begin_season = None
    meta.begin_episode = None
    meta.end_episode = None
    meta.total_episode = 0
    result = SimpleNamespace(
        media_source=_StubMediaSource.Douban,
        media_id="26647087",
        type=_StubMediaType.TV,
        title="MP 标题",
        overview="MP 简介",
        season=None,
    )
    plugin.chain = _FakeChain(exact_results=[result])
    returned = asyncio.run(
        plugin._mp_recognize_once(
            meta=meta,
            target="douban",
            primary=primary,
            episode_group=None,
        )
    )
    assert returned is not None and returned.title == "三体"
    assert returned.season == 1
    copied_meta = plugin.chain.calls[0]["kwargs"]["meta"]
    assert copied_meta is not meta
    assert copied_meta.begin_season == 1
    assert copied_meta.begin_episode == 5 and copied_meta.end_episode == 6
    # _mp_recognize_once 不写原 meta；成功后的写回由 _apply_meta_fields 完成
    assert meta.begin_season is None

    plugin._apply_meta_fields(meta, primary)
    assert meta.type is _StubMediaType.TV
    assert meta.begin_season == 1 and meta.begin_episode == 5
    assert meta.end_episode == 6 and meta.total_episode == 2


def test_model_test_api_validates_and_reports_success():
    module, plugin = _make_plugin({"enabled": False})

    invalid = asyncio.run(plugin.api_test_model({"base_url": "bad", "model": ""}))
    assert invalid["success"] is False

    captured = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def complete_json(self, profile, messages):
            captured["profile"] = profile
            captured["messages"] = messages
            return SimpleNamespace(
                content='{"status":"ok"}',
                usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            )

    original = module.OpenAICompatibleClient
    module.OpenAICompatibleClient = FakeClient
    try:
        result = asyncio.run(
            plugin.api_test_model(
                {
                    "name": "测试",
                    "base_url": "https://provider.test/v1/",
                    "api_key": "secret",
                    "model": "demo-model",
                    "timeout_seconds": 17,
                    "provider": "deepseek",
                    "web_search": True,
                }
            )
        )
    finally:
        module.OpenAICompatibleClient = original
    assert result["success"] is True
    assert result["data"]["usage"]["total_tokens"] == 8
    assert "测试成功" in result["message"]
    assert captured["profile"].model == "demo-model"
    assert captured["profile"].base_url == "https://api.deepseek.com/v1"
    assert captured["profile"].timeout_seconds == 17
    assert captured["profile"].provider == "deepseek"
    assert captured["profile"].web_search is True
    assert captured["profile"].base_url == "https://api.deepseek.com/v1"
    assert "status" in captured["messages"][0]["content"]
    routes = {item["path"]: item for item in plugin.get_api()}
    assert routes["/test_model"]["methods"] == ["POST"]
    assert routes["/test_model"]["auth"] == "bear"


def test_title_mismatch_mode_triggers_ai_only_when_language_differs():
    module, plugin = _make_plugin({"mode": "mp_title_mismatch", "language": "zh"})
    engine_module = importlib.import_module("agent_plugin_under_test.recognizer")
    client = _FakeClient([_payload("模型中文标题", "模型中文简介")])
    plugin._engine = engine_module.RecognitionEngine(
        plugin._config,
        client,
        logger=None,
        record_sink=plugin._history.append,
        sleep=lambda _: asyncio.sleep(0),
    )

    # 原生已识别且标题是中文 → 不触发 AI
    zh_native = _exact_result()
    zh_native.title = "肖申克的救赎"
    plugin.chain = _FakeChain(native_results=[zh_native], exact_results=[_exact_result()])
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result.title == "肖申克的救赎"
    assert client.calls == []

    # 原生识别成功但标题是英文 → 触发 AI，并用精确 ID 再次调用 MP
    en_native = _exact_result()
    en_native.title = "The Shawshank Redemption"
    exact = _exact_result()
    plugin.chain = _FakeChain(native_results=[en_native], exact_results=[exact])
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result.title == "模型中文标题"
    assert client.calls == ["demo-model"]
    assert [c["kwargs"].get("media_id") for c in plugin.chain.calls] == [None, "1292052"]


def test_title_mismatch_mode_keeps_native_result_when_ai_fails():
    module, plugin = _make_plugin({"mode": "mp_title_mismatch", "language": "zh"})
    engine_module = importlib.import_module("agent_plugin_under_test.recognizer")
    bad = _payload()
    bad["same_media"] = False
    client = _FakeClient([bad])
    plugin._engine = engine_module.RecognitionEngine(
        plugin._config,
        client,
        logger=None,
        record_sink=plugin._history.append,
        sleep=lambda _: asyncio.sleep(0),
    )
    en_native = _exact_result()
    en_native.title = "The Shawshank Redemption"
    plugin.chain = _FakeChain(native_results=[en_native])
    result = asyncio.run(
        plugin.async_recognize_media(
            meta=_meta(),
            mtype=_StubMediaType.MOVIE,
            media_source=_StubMediaSource.Douban,
        )
    )
    assert result is en_native
    assert client.calls == ["demo-model"]


def test_plugin_300_import_fallback_to_app_plugins():
    _install_stubs()
    app_sdk = sys.modules["app.sdk"]
    original_sdk_plugin = sys.modules["app.sdk.plugin"]
    original_attr = getattr(app_sdk, "plugin", None)
    try:
        sys.modules["app.sdk.plugin"] = None  # 使 from app.sdk.plugin import 失败
        if hasattr(app_sdk, "plugin"):
            delattr(app_sdk, "plugin")
        module = _load_plugin("agent_plugin_300_fallback")
        assert module._PluginBase is _StubPluginBase
    finally:
        sys.modules["app.sdk.plugin"] = original_sdk_plugin
        if original_attr is not None:
            app_sdk.plugin = original_attr


def test_manual_recognize_scope_only_allows_mp_recognize_file_stack():
    module, plugin = _make_plugin({"mode": "ai_first", "trigger_scope": "manual_recognize"})
    plugin.chain = _FakeChain()

    class _FakeEngine:
        def __init__(self):
            self.calls = 0

        async def identify(self, *, meta, mtype, media_source, mp_runner):
            self.calls += 1
            primary = module.SourceMediaInfo(
                media_source="themoviedb", media_id="278", type="movie", title="模型标题",
            )
            return module.RecognitionOutcome(
                success=True, primary=primary,
                mediainfo=SimpleNamespace(
                    media_source=_StubMediaSource.TMDB, media_id="278",
                    type=_StubMediaType.MOVIE, title="模型标题",
                ),
            )

    engine = _FakeEngine()
    plugin._engine = engine

    def _call_under(module_name, function_name):
        namespace = {
            "__name__": module_name,
            "plugin": plugin,
            "meta": _meta(),
            "mtype": _StubMediaType.MOVIE,
            "source": _StubMediaSource.TMDB,
        }
        exec(
            f"async def {function_name}():\n"
            "    return await plugin.async_recognize_media(meta=meta, mtype=mtype, media_source=source)\n",
            namespace,
        )
        return asyncio.run(namespace[function_name]())

    # 直接后台调用不触发
    assert asyncio.run(plugin.async_recognize_media(meta=_meta(), mtype=_StubMediaType.MOVIE, media_source=_StubMediaSource.TMDB)) is None
    assert engine.calls == 0
    # 手动整理、标题识别同样不触发
    assert _call_under("app.api.endpoints.transfer", "manual_transfer") is None
    assert _call_under("app.api.endpoints.media", "recognize") is None
    assert _call_under("app.api.endpoints.media", "recognize2") is None
    assert engine.calls == 0
    # 只有 MP 文件管理“识别”按钮的 API 栈允许进入 AI 识别
    result = _call_under("app.api.endpoints.media", "recognize_file")
    assert result is not None and engine.calls == 1
    result2 = _call_under("app.api.endpoints.media", "recognize_file2")
    assert result2 is not None and engine.calls == 2
