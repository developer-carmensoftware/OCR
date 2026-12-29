"""
Unit tests for llm/client.py
Mocks AsyncOpenAI — no real API calls made.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _single_key_pool(mock_client):
    """Build a one-key capacity pool whose only key wraps the given mock client.

    Used to redirect call_vision_llm / call_text_llm (which route through the
    per-key pool) onto the test's mock.
    """
    from app.llm.client import _KeyState

    return [
        _KeyState(
            label="key1",
            client=mock_client,
            vision_sem=asyncio.Semaphore(6),
            text_sem=asyncio.Semaphore(6),
            vision_limit=6,
            text_limit=6,
        )
    ]


def _make_response(content, prompt_tokens=10, completion_tokens=5, provider="Google"):
    """Build a minimal mock OpenAI response object.

    `provider` mimics OpenRouter's non-standard top-level field (retained by the SDK's
    extra="allow" config). Default "Google" is in the expected-providers set → no alert.
    """
    choice = MagicMock()
    choice.message.content = content

    usage = MagicMock()
    usage.prompt_tokens = prompt_tokens
    usage.completion_tokens = completion_tokens
    usage.total_tokens = prompt_tokens + completion_tokens

    resp = MagicMock()
    resp.choices = [choice]
    resp.usage = usage
    resp.provider = provider
    return resp


class TestStripCodeFences:
    def test_plain_json_unchanged(self):
        from app.llm.client import _strip_code_fences

        text = '{"key": "value"}'
        assert _strip_code_fences(text) == text

    def test_json_fence_stripped(self):
        from app.llm.client import _strip_code_fences

        text = '```json\n{"key": "value"}\n```'
        result = _strip_code_fences(text)
        assert result == '{"key": "value"}'

    def test_generic_fence_stripped(self):
        from app.llm.client import _strip_code_fences

        text = '```\n{"a": 1}\n```'
        result = _strip_code_fences(text)
        assert result == '{"a": 1}'

    def test_fence_without_closing_handled(self):
        from app.llm.client import _strip_code_fences

        text = '```json\n{"x": 1}'
        result = _strip_code_fences(text)
        # Should not crash; inner content extracted
        assert "{" in result


class TestCallTextLlm:
    @pytest.fixture(autouse=True)
    def patch_deps(self):
        self.mock_client = AsyncMock()
        with (
            patch(
                "app.llm.client._get_pool",
                return_value=_single_key_pool(self.mock_client),
            ),
            patch("app.services.shared.llm_usage_logger.log_llm_usage", new_callable=AsyncMock),
            patch("app.services.shared.outbound_log.log_outbound", new_callable=AsyncMock),
        ):
            yield

    async def test_B5_1_valid_json_parsed(self):
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response('{"result": 42}')

        result = await call_text_llm("test prompt")

        assert result == {"result": 42}

    async def test_B5_2_json_with_markdown_fence_parsed(self):
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response(
            '```json\n{"dept": "ACC", "acc": "1100"}\n```'
        )

        result = await call_text_llm("test prompt")

        assert result == {"dept": "ACC", "acc": "1100"}

    async def test_B5_3_api_error_returns_none(self):
        # call_text_llm swallows API errors and returns None (soft failure for suggestions)
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.side_effect = Exception("network error")

        result = await call_text_llm("test prompt")
        assert result is None

    async def test_B5_4_invalid_json_returns_none(self):
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response(
            "This is not JSON at all"
        )

        result = await call_text_llm("test prompt")

        assert result is None

    async def test_B5_5_an_object_missing_only_its_last_brace_is_parsed(self):
        """The suggestion model ended whole answers without their `}`."""
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response(
            '```json\n{"L1": {"dept": "101", "acc": "4010001"}, '
            '"L2": {"dept": "GEN", "acc": "1010001"}\n```'
        )

        result = await call_text_llm("test prompt")

        assert result == {
            "L1": {"dept": "101", "acc": "4010001"},
            "L2": {"dept": "GEN", "acc": "1010001"},
        }

    async def test_B5_6_an_object_cut_mid_entry_is_still_refused(self):
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response(
            '{"L1": {"dept": "101", "acc": "4010001"}, "L2": {"dept": "GE'
        )

        assert await call_text_llm("test prompt") is None

    async def test_empty_content_returns_none(self):
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response(None)

        result = await call_text_llm("test prompt")

        assert result is None

    async def test_uses_default_suggestion_model_when_none_passed(self):
        from app.config import settings
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response("{}")

        await call_text_llm("test prompt", model=None)

        call_args = self.mock_client.chat.completions.create.call_args
        assert call_args.kwargs["model"] == settings.openrouter_suggestion_model

    async def test_text_sends_provider_privacy_prefs(self):
        """Text (suggestion) requests must carry provider.data_collection=deny."""
        from app.llm.client import call_text_llm

        self.mock_client.chat.completions.create.return_value = _make_response("{}")
        await call_text_llm("test prompt")
        provider = self.mock_client.chat.completions.create.call_args.kwargs["extra_body"][
            "provider"
        ]
        assert provider["data_collection"] == "deny"


class TestCallVisionLlm:
    @pytest.fixture(autouse=True)
    def patch_deps(self):
        self.mock_client = AsyncMock()
        with (
            patch(
                "app.llm.client._get_pool",
                return_value=_single_key_pool(self.mock_client),
            ),
            patch("app.services.shared.llm_usage_logger.log_llm_usage", new_callable=AsyncMock),
            patch("app.services.shared.outbound_log.log_outbound", new_callable=AsyncMock),
        ):
            yield

    async def test_B5_5_api_error_raises_runtime_error(self):
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.side_effect = Exception("timeout")

        with pytest.raises(RuntimeError, match="LLM API call failed"):
            await call_vision_llm(
                system_prompt="sys",
                user_content=[{"type": "text", "text": "hi"}],
                model="test-model",
            )

    @pytest.mark.parametrize(
        ("status", "unavailable"), [(404, True), (402, True), (502, True), (400, False)]
    )
    async def test_provider_refusal_is_service_error_but_a_bad_request_is_not(
        self, status, unavailable
    ):
        """404 is a retired model (AP Invoice, 2026-12-29); a 400 may be the document's fault."""
        from app.exceptions import LLMServiceError
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.side_effect = _status_error(status)

        with pytest.raises(RuntimeError) as raised:
            await call_vision_llm(system_prompt="sys", user_content=[], model="gone")
        assert isinstance(raised.value, LLMServiceError) is unavailable

    async def test_B5_6_empty_content_raises_runtime_error(self):
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.return_value = _make_response(None)

        with pytest.raises(RuntimeError, match="empty content"):
            await call_vision_llm(
                system_prompt="sys",
                user_content=[{"type": "text", "text": "hi"}],
                model="test-model",
            )

    async def test_success_returns_stripped_content(self):
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.return_value = _make_response("  hello  ")

        result = await call_vision_llm(
            system_prompt="sys", user_content=[{"type": "text", "text": "hi"}], model="test-model"
        )

        assert result == "hello"

    async def test_log_llm_usage_called_when_usage_present(self):
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.return_value = _make_response("ok")

        with patch(
            "app.services.shared.llm_usage_logger.log_llm_usage", new_callable=AsyncMock
        ) as mock_log:
            with patch("app.services.shared.outbound_log.log_outbound", new_callable=AsyncMock):
                await call_vision_llm(
                    system_prompt="sys",
                    user_content=[],
                    model="test-model",
                    task_id="task-1",
                    module_id="credit_card_ocr",
                )
            mock_log.assert_called_once()
            kwargs = mock_log.call_args.kwargs
            assert kwargs["module_id"] == "credit_card_ocr"

    async def test_vision_sends_data_collection_deny(self):
        """Vision requests must carry provider.data_collection=deny (no-train enforcement)."""
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.return_value = _make_response("ok")
        await call_vision_llm(system_prompt="sys", user_content=[], model="test-model")
        provider = self.mock_client.chat.completions.create.call_args.kwargs["extra_body"][
            "provider"
        ]
        assert provider["data_collection"] == "deny"
        # Vision models are Google-only → no provider allowlist by default.
        assert "only" not in provider

    async def test_routing_evidence_logged(self):
        """Resolved provider + privacy directive must be recorded on the outbound log."""
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.return_value = _make_response(
            "ok", provider="Google"
        )
        with patch(
            "app.services.shared.outbound_log.log_outbound", new_callable=AsyncMock
        ) as mock_out:
            await call_vision_llm(system_prompt="sys", user_content=[], model="test-model")
        kwargs = mock_out.call_args.kwargs
        assert kwargs["provider"] == "Google"
        assert kwargs["data_policy"].startswith("deny")

    async def test_no_alert_for_expected_provider(self):
        """A provider in the expected set must NOT raise a routing alert."""
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.return_value = _make_response(
            "ok", provider="Google"
        )
        with patch(
            "app.services.shared.anomaly.open_alert_if_absent", new_callable=AsyncMock
        ) as mock_alert:
            await call_vision_llm(system_prompt="sys", user_content=[], model="test-model")
        mock_alert.assert_not_called()

    async def test_alert_for_unexpected_provider(self):
        """A provider outside the expected set must raise a routing alert."""
        from app.llm.client import call_vision_llm

        self.mock_client.chat.completions.create.return_value = _make_response(
            "ok", provider="Baidu"
        )
        with patch(
            "app.services.shared.anomaly.open_alert_if_absent", new_callable=AsyncMock
        ) as mock_alert:
            await call_vision_llm(system_prompt="sys", user_content=[], model="test-model")
        mock_alert.assert_called_once()
        assert mock_alert.call_args.kwargs["metric"] == "llm_provider_out_of_policy"


class TestProviderPrefs:
    """_provider_prefs — the per-request OpenRouter privacy routing preferences."""

    def test_default_denies_data_collection(self):
        from app.llm.client import _provider_prefs

        assert _provider_prefs("vision")["data_collection"] == "deny"
        assert _provider_prefs("text")["data_collection"] == "deny"

    def test_zdr_absent_by_default_present_when_enabled(self):
        from app.config import settings
        from app.llm.client import _provider_prefs

        assert "zdr" not in _provider_prefs("text")
        with patch.object(settings, "llm_require_zdr", True):
            assert _provider_prefs("text")["zdr"] is True

    def test_text_allowlist_applied_vision_unrestricted(self):
        from app.config import settings
        from app.llm.client import _provider_prefs

        with (
            patch.object(settings, "llm_text_provider_allowlist", "fireworks,deepinfra"),
            patch.object(settings, "llm_vision_provider_allowlist", ""),
        ):
            assert _provider_prefs("text")["only"] == ["fireworks", "deepinfra"]
            assert "only" not in _provider_prefs("vision")

    @pytest.mark.parametrize(
        ("model", "allowlist", "unroutable"),
        [
            # A Google model behind the US-host allowlist is unroutable.
            ("google/gemini-2.5-flash-lite", ["fireworks", "deepinfra", "digitalocean"], True),
            # The intended pairing: a non-Google model behind the US-host allowlist.
            ("deepseek/deepseek-v4-flash", ["fireworks", "deepinfra", "digitalocean"], False),
            # No allowlist, or one that names Google, routes fine.
            ("google/gemini-2.5-flash-lite", [], False),
            ("google/gemini-2.5-flash-lite", ["google-vertex"], False),
            # The other way round: a Google-only allowlist serves no DeepSeek.
            ("deepseek/deepseek-v4-flash", ["google-ai-studio", "google-vertex"], True),
        ],
    )
    def test_a_text_model_its_allowlist_cannot_serve_is_unroutable(
        self, model, allowlist, unroutable
    ):
        from app.config import text_model_unroutable

        assert text_model_unroutable(model, allowlist) is unroutable

    def test_the_shipped_defaults_route(self):
        """The default model and the default allowlist must agree — they did not."""
        from app.config import Settings, text_model_unroutable

        fields = Settings.model_fields
        assert not text_model_unroutable(
            fields["openrouter_suggestion_model"].default,
            [p for p in fields["llm_text_provider_allowlist"].default.split(",") if p],
        )


# Capacity pool: acquire / distribution / failover


def _multi_key_pool(n, vision_limit=5, text_limit=5, clients=None):
    from app.llm.client import _KeyState

    pool = []
    for i in range(1, n + 1):
        pool.append(
            _KeyState(
                label=f"key{i}",
                client=(clients[i - 1] if clients else AsyncMock()),
                vision_sem=asyncio.Semaphore(vision_limit),
                text_sem=asyncio.Semaphore(text_limit),
                vision_limit=vision_limit,
                text_limit=text_limit,
            )
        )
    return pool


def _rate_limit_error():
    import httpx
    from openai import RateLimitError

    req = httpx.Request("POST", "http://x")
    return RateLimitError("throttled", response=httpx.Response(429, request=req), body=None)


def _status_error(status):
    import httpx
    from openai import APIStatusError

    req = httpx.Request("POST", "http://x")
    return APIStatusError(f"HTTP {status}", response=httpx.Response(status, request=req), body=None)


class TestCapacityPool:
    async def test_acquire_raises_capacity_error_when_saturated(self):
        from app.exceptions import LLMCapacityError
        from app.llm import client

        pool = _multi_key_pool(1, vision_limit=1)
        with (
            patch.object(client, "_get_pool", return_value=pool),
            patch.object(client.settings, "llm_max_queue_wait_seconds", 0.2),
        ):
            held = await client._acquire("vision")  # take the only slot
            try:
                with pytest.raises(LLMCapacityError):
                    await client._acquire("vision")
            finally:
                client._release(held, "vision")

    async def test_acquire_spreads_across_keys_least_loaded(self):
        from app.llm import client

        pool = _multi_key_pool(3, vision_limit=5)
        with patch.object(client, "_get_pool", return_value=pool):
            labels = []
            held = []
            for _ in range(6):
                ks = await client._acquire("vision")
                held.append(ks)
                labels.append(ks.label)
            for ks in held:
                client._release(ks, "vision")
        # Round-robin-ish: each of 3 keys used twice, none starved.
        assert sorted(labels) == ["key1", "key1", "key2", "key2", "key3", "key3"]

    async def test_vision_and_text_pools_are_independent(self):
        from app.llm import client

        pool = _multi_key_pool(1, vision_limit=1, text_limit=1)
        with patch.object(client, "_get_pool", return_value=pool):
            v = await client._acquire("vision")  # saturate vision
            t = await client._acquire("text")  # text still free → must succeed
            assert v.label == t.label == "key1"
            client._release(v, "vision")
            client._release(t, "text")

    async def test_call_with_pool_fails_over_on_rate_limit(self):
        from app.llm import client

        c1, c2 = AsyncMock(), AsyncMock()
        c1.chat.completions.create.side_effect = _rate_limit_error()
        c2.chat.completions.create.return_value = _make_response("ok")
        pool = _multi_key_pool(2, clients=[c1, c2])
        with patch.object(client, "_get_pool", return_value=pool):
            resp, used = await client._call_with_pool(
                "vision", lambda cl: cl.chat.completions.create(), "vision"
            )
        assert used == "key2"

    async def test_call_with_pool_all_throttled_raises_rate_limit(self):
        from openai import RateLimitError

        from app.llm import client

        c1, c2 = AsyncMock(), AsyncMock()
        c1.chat.completions.create.side_effect = _rate_limit_error()
        c2.chat.completions.create.side_effect = _rate_limit_error()
        pool = _multi_key_pool(2, clients=[c1, c2])
        with (
            patch.object(client, "_get_pool", return_value=pool),
            patch.object(client.asyncio, "sleep", new_callable=AsyncMock),
        ):
            with pytest.raises(RateLimitError):
                await client._call_with_pool(
                    "vision", lambda cl: cl.chat.completions.create(), "vision"
                )

    async def test_call_with_pool_fails_over_a_key_out_of_credit(self):
        """A spent key in the pool (402) took every overlapping call down."""
        from app.llm import client

        c1, c2 = AsyncMock(), AsyncMock()
        c1.chat.completions.create.side_effect = _status_error(402)
        c2.chat.completions.create.return_value = _make_response("ok")
        pool = _multi_key_pool(2, clients=[c1, c2])
        with patch.object(client, "_get_pool", return_value=pool):
            _, used = await client._call_with_pool(
                "text", lambda cl: cl.chat.completions.create(), "text"
            )
        assert used == "key2"

    async def test_call_with_pool_every_key_dead_raises_at_once(self):
        from openai import APIStatusError

        from app.llm import client

        c1, c2 = AsyncMock(), AsyncMock()
        c1.chat.completions.create.side_effect = _status_error(401)
        c2.chat.completions.create.side_effect = _status_error(402)
        pool = _multi_key_pool(2, clients=[c1, c2])
        sleep = AsyncMock()
        with (
            patch.object(client, "_get_pool", return_value=pool),
            patch.object(client.asyncio, "sleep", sleep),
        ):
            with pytest.raises(APIStatusError) as raised:
                await client._call_with_pool(
                    "text", lambda cl: cl.chat.completions.create(), "text"
                )
        assert raised.value.status_code == 402
        sleep.assert_not_awaited()  # no backoff: waiting revives no dead key
        assert c1.chat.completions.create.await_count == 1  # each dead key tried once
        assert c2.chat.completions.create.await_count == 1

    async def test_call_with_pool_does_not_fail_over_a_bad_request(self):
        """A 400 is the request's fault: every key would refuse it the same way."""
        from openai import APIStatusError

        from app.llm import client

        c1, c2 = AsyncMock(), AsyncMock()
        c1.chat.completions.create.side_effect = _status_error(400)
        pool = _multi_key_pool(2, clients=[c1, c2])
        with patch.object(client, "_get_pool", return_value=pool):
            with pytest.raises(APIStatusError):
                await client._call_with_pool(
                    "text", lambda cl: cl.chat.completions.create(), "text"
                )
        c2.chat.completions.create.assert_not_awaited()


def test_build_client_constructs_a_real_sdk_client():
    """The one test here that does not mock AsyncOpenAI: the rest would pass with any
    constructor. openai 3.46 moved to httpx2 and refused our httpx.Timeout, which 500'd
    every extract while this file stayed green (CA-169)."""
    from openai import AsyncOpenAI

    from app.llm.client import _LLM_TIMEOUT_SECONDS, _build_client

    built = _build_client("sk-test")

    assert isinstance(built, AsyncOpenAI)
    assert built.timeout.read == _LLM_TIMEOUT_SECONDS
    assert built.timeout.connect == 10.0
    assert built.max_retries == 0
