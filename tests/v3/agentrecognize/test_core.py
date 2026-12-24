"""核心纯 Python 契约测试：配置、schema、提示词、客户端与识别引擎。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from support import load_module

config_mod = load_module("config")
schemas = load_module("schemas")
prompts = load_module("prompts")
providers = load_module("providers")
llm = load_module("llm")
recognizer = load_module("recognizer")
runtime = load_module("runtime")
state = load_module("state")

ChatCompletion = llm.ChatCompletion
ModelCallError = llm.ModelCallError
OpenAICompatibleClient = llm.OpenAICompatibleClient
ModelProfile = config_mod.ModelProfile
PluginConfig = config_mod.PluginConfig
RecognitionEngine = recognizer.RecognitionEngine


def _valid_payload(**overrides):
    payload = {
        "same_media": True,
        "comparison": "same film",
        "douban": {
            "media_source": "douban",
            "media_id": "1292052",
            "type": "movie",
            "title": "肖申克的救赎",
            "original_title": "The Shawshank Redemption",
            "year": "1994",
        },
        "tmdb": {
            "media_source": "themoviedb",
            "media_id": "278",
            "imdb_id": "tt0111161",
            "type": "movie",
            "title": "The Shawshank Redemption",
            "original_title": "The Shawshank Redemption",
            "year": "1994",
        },
    }
    payload.update(overrides)
    return payload


def _cfg(**overrides):
    raw = {
        "enabled": True,
        "mode": "mp_fallback",
        "language": "zh",
        "retry_count": 1,
        "models": [
            {"name": "A", "enabled": True, "base_url": "https://a.test/v1", "api_key": "ka", "model": "model-a"},
            {"name": "B", "enabled": False, "base_url": "https://b.test/v1", "api_key": "kb", "model": "model-b"},
            {"name": "C", "enabled": True, "base_url": "https://c.test/v1", "api_key": "kc", "model": "model-c"},
        ],
    }
    raw.update(overrides)
    return PluginConfig.from_dict(raw)


def test_config_orders_enabled_models_and_clamps():
    cfg = PluginConfig.from_dict(
        {
            "enabled": True,
            "mode": "bogus",
            "language": "fr",
            "retry_count": 99,
            "models": [
                {"name": "first", "enabled": True, "base_url": "https://a.test/v1/chat/completions", "model": "ma"},
                {"name": "disabled", "enabled": False, "base_url": "https://b.test/v1", "model": "mb"},
                {"name": "third", "enabled": True, "base_url": "https://c.test/v1/", "model": "mc"},
                "bad entry",
            ],
        }
    )
    assert cfg.mode == "mp_fallback"
    assert cfg.language == "zh"
    assert cfg.retry_count == 5
    assert [m.name for m in cfg.models] == ["first", "disabled", "third"]
    assert [m.name for m in cfg.enabled_models()] == ["first", "third"]
    assert cfg.models[0].timeout_seconds == 60
    assert cfg.models[0].base_url == "https://a.test/v1"
    assert cfg.models[2].base_url == "https://c.test/v1"
    assert cfg.is_ready()
    assert ModelProfile.from_dict({"model": "x", "base_url": "https://x.test/v1"}).enabled is True
    assert not PluginConfig.from_dict({"enabled": True, "models": []}).is_ready()
    defaults = PluginConfig().to_dict()
    assert defaults["retry_count"] == 0
    assert defaults["mode"] == "mp_fallback"


def test_schema_requires_real_boolean_and_valid_sources():
    rec = schemas.parse_model_response(_valid_payload())
    assert rec.same_media is True
    assert rec.douban.media_id == "1292052"
    assert rec.tmdb.media_id == "278"
    assert rec.tmdb.imdb_id == "tt0111161"

    for bad in ("true", "false", 1, None):
        payload = _valid_payload()
        payload["same_media"] = bad
        try:
            schemas.parse_model_response(payload)
        except schemas.ResponseValidationError:
            pass
        else:
            raise AssertionError("non-boolean same_media accepted")

    false_payload = {"same_media": False}
    rec = schemas.parse_model_response(false_payload)
    assert rec.same_media is False
    assert rec.douban is None and rec.tmdb is None

    for key in ("douban", "tmdb"):
        payload = _valid_payload()
        payload.pop(key)
        try:
            schemas.parse_model_response(payload)
        except schemas.ResponseValidationError:
            pass
        else:
            raise AssertionError(f"same_media=true accepted without {key}")


def test_schema_normalizes_tv_ranges_and_drops_movie_seasons():
    payload = _valid_payload()
    for key in ("douban", "tmdb"):
        payload[key].update(
            {
                "type": "tv",
                "season": "2",
                "episode_start": 5,
                "episode_end": None,
                "title": "示例剧",
            }
        )
    rec = schemas.parse_model_response(payload)
    assert rec.douban.type == "tv" and rec.douban.season == 2
    assert rec.douban.episode_start == 5 and rec.douban.episode_end == 5

    payload = _valid_payload()
    payload["douban"].update({"season": 2, "episode_start": 1, "episode_end": 2})
    rec = schemas.parse_model_response(payload)
    assert rec.douban.season is None
    assert rec.douban.episode_start is None and rec.douban.episode_end is None


def test_prompt_whitelist_and_language():
    meta = SimpleNamespace(
        org_string="/secret/path/示例.2024.S02E05.mkv",
        title="示例.2024.S02E05.mkv",
        subtitle="极密字幕组",
        cn_name="示例",
        en_name="Example",
        year="2024",
        type=SimpleNamespace(value="电视剧"),
        begin_season=2,
        begin_episode=5,
        end_episode=5,
        total_episode=1,
        isfile=True,
        api_key="do-not-send",
        cookie="do-not-send",
        unknown="do-not-send",
    )
    data = prompts.extract_media_metadata(meta)
    assert data["org_string"] == "示例.2024.S02E05.mkv"
    assert data["type"] == "tv"
    assert data["begin_season"] == 2 and data["begin_episode"] == 5
    assert "api_key" not in data and "cookie" not in data and "unknown" not in data
    assert "secret/path" not in json.dumps(data, ensure_ascii=False)

    zh = prompts.build_messages(data, "zh")
    en = prompts.build_messages(data, "en")
    assert "Simplified Chinese" in zh[0]["content"]
    assert "English" in en[0]["content"]
    assert "same_media" in zh[0]["content"]
    assert "same_work" not in zh[0]["content"]
    assert json.loads(zh[1]["content"].split("\n", 1)[1])["title"] == "示例.2024.S02E05.mkv"


def test_parse_json_object_accepts_fences_and_outer_text():
    text = "说明：\n```json\n" + json.dumps(_valid_payload(), ensure_ascii=False) + "\n```\n完成"
    parsed = prompts.parse_json_object(text)
    assert parsed["same_media"] is True
    parsed = prompts.parse_json_object("prefix " + json.dumps({"same_media": False}) + " suffix")
    assert parsed == {"same_media": False}
    try:
        prompts.parse_json_object("not json")
    except ValueError:
        pass
    else:
        raise AssertionError("invalid json accepted")


class _Transport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __call__(self, url, headers, payload, timeout):
        self.calls.append((url, dict(headers), json.loads(json.dumps(payload)), timeout))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def _http_ok(payload):
    return 200, {}, {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}], "usage": {"total_tokens": 12}}


def test_llm_client_builds_url_payload_and_parses_response():
    transport = _Transport([_http_ok({"same_media": True})])
    client = OpenAICompatibleClient(transport=transport)
    profile = ModelProfile.from_dict(
        {"base_url": "https://host.test/v1/chat/completions", "model": "demo", "api_key": "secret"}
    )
    completion = asyncio.run(client.complete_json(profile, prompts.build_messages({"org_string": "x"}, "zh")))
    assert json.loads(completion.content)["same_media"] is True
    assert completion.usage["total_tokens"] == 12
    url, headers, payload, timeout = transport.calls[0]
    assert url == "https://host.test/v1/chat/completions"
    assert headers["Authorization"] == "Bearer secret"
    assert payload["model"] == "demo" and payload["stream"] is False
    assert payload["response_format"] == {"type": "json_object"}
    assert timeout == 60.0


def test_llm_client_uses_per_model_timeout():
    transport = _Transport([_http_ok({"status": "ok"})])
    client = OpenAICompatibleClient(transport=transport)
    profile = ModelProfile.from_dict(
        {"base_url": "https://host.test/v1", "model": "demo", "timeout_seconds": 12}
    )
    asyncio.run(client.complete_json(profile, [{"role": "user", "content": "ping"}]))
    assert transport.calls[0][3] == 12.0


def test_provider_presets_and_web_search_params():
    assert providers.get_provider("deepseek").base_url == "https://api.deepseek.com/v1"
    assert providers.web_search_extra_params("deepseek", True) == {
        "tools": [
            {"type": "deepseek_web_search"},
            {"type": "deepseek_read_url"},
        ]
    }
    zhipu_tools = providers.web_search_extra_params("zhipu", True)["tools"]
    assert zhipu_tools[0]["type"] == "web_search"
    assert zhipu_tools[0]["web_search"]["enable"] is True
    assert providers.web_search_extra_params("openai", True) == {
        "web_search_options": {"search_context_size": "medium"}
    }
    assert providers.web_search_extra_params("dashscope", True)["enable_search"] is True
    assert providers.web_search_extra_params("moonshot", True)["tools"][0]["function"]["name"] == "$web_search"
    assert providers.web_search_extra_params("deepseek", False) == {}
    assert providers.web_search_extra_params("custom", True) == {}

    profile = config_mod.ModelProfile.from_dict(
        {"provider": "deepseek", "model": "deepseek-flash", "web_search": True}
    )
    assert profile.base_url == "https://api.deepseek.com/v1"
    assert profile.web_search is True
    assert profile.to_dict()["provider"] == "deepseek"


def test_llm_client_merges_web_search_and_skips_response_format():
    transport = _Transport([_http_ok({"same_media": True})])
    client = OpenAICompatibleClient(transport=transport)
    profile = config_mod.ModelProfile.from_dict(
        {"provider": "deepseek", "model": "deepseek-flash", "web_search": True}
    )
    asyncio.run(client.complete_json(profile, [{"role": "user", "content": "ping"}]))
    payload = transport.calls[0][2]
    assert "response_format" not in payload
    assert payload["tools"] == [
        {"type": "deepseek_web_search"},
        {"type": "deepseek_read_url"},
    ]


def test_llm_client_limits_concurrent_requests():
    active = 0
    peak = 0
    lock = asyncio.Lock()

    async def slow_transport(url, headers, payload, timeout):
        nonlocal active, peak
        async with lock:
            active += 1
            peak = max(peak, active)
        await asyncio.sleep(0.05)
        async with lock:
            active -= 1
        return _http_ok({"same_media": True})

    client = OpenAICompatibleClient(transport=slow_transport, max_concurrency=2)
    profile = ModelProfile.from_dict({"base_url": "https://host.test/v1", "model": "demo"})

    async def run_all():
        await asyncio.gather(
            *[client.complete_json(profile, [{"role": "user", "content": str(i)}]) for i in range(4)]
        )

    asyncio.run(run_all())
    assert peak <= 2


def test_llm_client_retries_without_response_format_and_reports_http_errors():
    transport = _Transport(
        [
            (400, {}, {"error": {"message": "response_format is not supported"}}),
            _http_ok({"same_media": True}),
        ]
    )
    client = OpenAICompatibleClient(transport=transport)
    profile = ModelProfile.from_dict({"base_url": "https://host.test/v1", "model": "demo"})
    asyncio.run(client.complete_json(profile, [{"role": "user", "content": "x"}]))
    assert len(transport.calls) == 2
    assert "response_format" in transport.calls[0][2]
    assert "response_format" not in transport.calls[1][2]

    transport = _Transport([(401, {}, {"error": {"message": "bad key"}})])
    client = OpenAICompatibleClient(transport=transport)
    try:
        asyncio.run(client.complete_json(profile, [{"role": "user", "content": "x"}]))
    except ModelCallError as exc:
        assert exc.kind == "auth" and exc.status == 401
    else:
        raise AssertionError("HTTP 401 not raised")


class _FakeModelClient:
    def __init__(self, responses_by_model):
        self._responses = {k: list(v) for k, v in responses_by_model.items()}
        self.calls = []

    def build_request_messages(self, payload, language):
        return [{"role": "user", "content": json.dumps(payload)}]

    async def complete_json(self, profile, messages):
        self.calls.append(profile.model)
        queue = self._responses.get(profile.model, [])
        item = queue.pop(0) if queue else RuntimeError(f"no fake response for {profile.model}")
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            content = item
        else:
            content = json.dumps(item, ensure_ascii=False)
        return ChatCompletion(content=content, usage={"total_tokens": 10})


async def _noop_sleep(_delay):
    return None


def test_engine_retries_current_model_then_moves_to_next_enabled():
    responses = {
        "model-a": [RuntimeError("network down"), json.dumps(_valid_payload(same_media=False))],
        "model-b": [_valid_payload()],  # disabled, must never be used
        "model-c": [_valid_payload()],
    }
    client = _FakeModelClient(responses)
    engine = RecognitionEngine(_cfg(retry_count=1), client, sleep=_noop_sleep)
    called = []

    async def mp_runner(rec, primary):
        called.append(primary.media_id)
        return SimpleNamespace(media_source="douban", media_id="1292052", type="movie", title="ok")

    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=None,
            media_source="douban",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is True
    assert client.calls == ["model-a", "model-a", "model-c"]
    assert called == ["1292052"]
    assert [r["status"] for r in outcome.records] == ["failed", "failed", "success"]
    assert outcome.model_index == 3
    assert outcome.attempt == 1


def test_engine_retry_count_zero_and_disabled_model_skipped():
    client = _FakeModelClient(
        {
            "model-a": [json.dumps(_valid_payload(same_media=False))],
            "model-c": [_valid_payload()],
        }
    )
    engine = RecognitionEngine(_cfg(retry_count=0), client, sleep=_noop_sleep)

    async def mp_runner(rec, primary):
        return SimpleNamespace(ok=True)

    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=None,
            media_source="tmdb",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is True
    assert client.calls == ["model-a", "model-c"]


def test_engine_does_not_retry_or_switch_models_after_mp_failure():
    client = _FakeModelClient({"model-a": [_valid_payload()], "model-c": [_valid_payload()]})
    engine = RecognitionEngine(_cfg(retry_count=3), client, sleep=_noop_sleep)

    async def mp_runner(rec, primary):
        return None

    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=None,
            media_source="douban",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is False
    assert outcome.handed_to_mp is True
    assert outcome.reason == "mp_recognize_failed"
    assert client.calls == ["model-a"]
    assert outcome.records[-1]["status"] == "mp_failed"
    assert outcome.records[-1]["mp_success"] is False


def test_engine_does_not_retry_after_mp_runner_exception():
    client = _FakeModelClient({"model-a": [_valid_payload()]})
    engine = RecognitionEngine(_cfg(retry_count=2), client, sleep=_noop_sleep)

    async def mp_runner(rec, primary):
        raise RuntimeError("mp down")

    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=None,
            media_source="douban",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is False and outcome.handed_to_mp is True
    assert client.calls == ["model-a"]
    assert "mp down" in outcome.records[-1]["message"]


def test_engine_trusts_same_media_true_without_local_metadata_comparison():
    payload = _valid_payload()
    payload["douban"]["title"] = "完全不同的标题"
    payload["douban"]["year"] = "1900"
    payload["tmdb"]["title"] = "Another Title"
    payload["tmdb"]["year"] = "2099"
    client = _FakeModelClient({"model-a": [payload]})
    engine = RecognitionEngine(_cfg(retry_count=0), client, sleep=_noop_sleep)
    seen = []

    async def mp_runner(rec, primary):
        seen.append(primary)
        return SimpleNamespace(ok=True)

    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=None,
            media_source="douban",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is True
    assert len(seen) == 1


def test_engine_mtype_mismatch_and_all_models_failed():
    payload = _valid_payload()
    payload["douban"]["type"] = "movie"
    payload["tmdb"]["type"] = "movie"
    client = _FakeModelClient({"model-a": [payload], "model-c": [payload]})
    engine = RecognitionEngine(_cfg(retry_count=0), client, sleep=_noop_sleep)

    async def mp_runner(rec, primary):
        raise AssertionError("mp should not be called")

    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=SimpleNamespace(value="电视剧"),
            media_source="douban",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is False and outcome.handed_to_mp is False
    assert outcome.reason == "type_mismatch"
    assert client.calls == ["model-a", "model-c"]


def test_engine_unknown_source_and_no_enabled_models():
    client = _FakeModelClient({})
    engine = RecognitionEngine(_cfg(retry_count=0), client, sleep=_noop_sleep)

    async def mp_runner(rec, primary):
        return None

    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=None,
            media_source="imdb",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is False and outcome.reason == "unsupported_source"
    assert not client.calls

    cfg = PluginConfig.from_dict({"enabled": True, "models": [{"enabled": False, "model": "x", "base_url": "https://x.test/v1"}]})
    engine = RecognitionEngine(cfg, client, sleep=_noop_sleep)
    outcome = asyncio.run(
        engine.identify(
            meta=SimpleNamespace(org_string="x.mkv", title="x"),
            mtype=None,
            media_source="douban",
            mp_runner=mp_runner,
        )
    )
    assert outcome.success is False and outcome.reason == "no_enabled_model"


def test_runtime_bypass_token_restores_value():
    assert runtime.is_bypassed() is False
    with runtime.bypass_guard():
        assert runtime.is_bypassed() is True
        with runtime.bypass_guard():
            assert runtime.is_bypassed() is True
        assert runtime.is_bypassed() is True
    assert runtime.is_bypassed() is False

    # 从已有事件循环的线程调用 sync bridge 不应报 “asyncio.run() cannot be called”
    async def outer():
        async def inner():
            return 42
        return runtime.run_coroutine_sync(inner())

    assert asyncio.run(outer()) == 42


class _HistoryPlugin:
    def __init__(self):
        self.data = {}

    def get_data(self, key):
        return self.data.get(key)

    def save_data(self, key, value):
        self.data[key] = value


def test_history_keeps_latest_50_without_secrets():
    store = state.HistoryStore(_HistoryPlugin(), limit=50)
    for i in range(60):
        store.append({"time": f"t{i}", "status": "success" if i == 59 else "failed", "title": f"title-{i}"})
    snap = store.snapshot()
    assert len(snap["items"]) == 50
    assert snap["items"][0]["title"] == "title-59"
    assert snap["items"][-1]["title"] == "title-10"
    assert snap["stats"]["success"] == 1
    assert snap["stats"]["model_failed"] == 49
    # 存储代码不会主动加入密钥；调用方契约是不传密钥。
    assert all("api_key" not in item for item in snap["items"])
