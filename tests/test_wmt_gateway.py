"""Tests for the Walmart LLM Gateway integration (wmt_gateway.py).

Unit tests run without network. Integration tests (marked ``wmt_gateway``)
hit the live gateway and require VPN + valid SR3 credentials.

Run integration tests only:
    pytest tests/test_wmt_gateway.py -m wmt_gateway

Skip them:
    pytest tests/test_wmt_gateway.py -m "not wmt_gateway"
"""

import os
from unittest.mock import patch

import pytest

from tau2.utils.wmt_gateway import (
    _strip_date_suffix,
    is_gateway_configured,
    remap_model_for_gateway,
)


# ── Unit: remap_model_for_gateway ────────────────────────────────────────


class TestRemapModel:
    """Pure logic — no network, no env vars."""

    @pytest.mark.parametrize(
        "input_model, expected",
        [
            ("gpt-4.1-2025-04-14", "azure/gpt-4.1"),
            ("gpt-5.2", "azure/gpt-5.2"),
            ("gpt-4o-mini", "azure/gpt-4o-mini"),
            ("o4-mini-2025-04-16", "azure/o4-mini"),
            ("o1-preview", "azure/o1-preview"),
            ("o3-mini", "azure/o3-mini"),
            ("text-embedding-3-small", "azure/text-embedding-3-small"),
            (
                "ft:gpt-4.1-mini-2025-04-14:sierra::BSQA2TFg",
                "azure/ft:gpt-4.1-mini-2025-04-14:sierra::BSQA2TFg",
            ),
        ],
    )
    def test_openai_models_get_azure_prefix(self, input_model, expected):
        assert remap_model_for_gateway(input_model) == expected

    @pytest.mark.parametrize(
        "input_model, expected",
        [
            ("openai/gpt-4.1-mini", "azure/gpt-4.1-mini"),
            ("openai/gpt-5.2", "azure/gpt-5.2"),
        ],
    )
    def test_openai_prefix_replaced_with_azure(self, input_model, expected):
        assert remap_model_for_gateway(input_model) == expected

    @pytest.mark.parametrize(
        "input_model",
        [
            "azure/gpt-4o",
            "azure/gpt-5.2",
        ],
    )
    def test_already_azure_prefixed_unchanged(self, input_model):
        assert remap_model_for_gateway(input_model) == input_model

    @pytest.mark.parametrize(
        "input_model",
        [
            "claude-opus-4-5",
            "claude-sonnet-4-20250514",
            "vertex_ai/gemini-3-flash",
            "anthropic/claude-3.5-sonnet",
        ],
    )
    def test_non_openai_models_pass_through(self, input_model):
        assert remap_model_for_gateway(input_model) == input_model


# ── Unit: _strip_date_suffix ──────────────────────────────────────────────


class TestStripDateSuffix:
    @pytest.mark.parametrize(
        "input_model, expected",
        [
            ("gpt-4.1-2025-04-14", "gpt-4.1"),
            ("gpt-4.1-mini-2025-04-14", "gpt-4.1-mini"),
            ("gpt-4o-2024-08-06", "gpt-4o"),
            ("o4-mini-2025-04-16", "o4-mini"),
            ("gpt-5.2", "gpt-5.2"),
            ("gpt-4o", "gpt-4o"),
        ],
    )
    def test_strips_date_suffix(self, input_model, expected):
        assert _strip_date_suffix(input_model) == expected


# ── Unit: is_gateway_configured ──────────────────────────────────────────


class TestIsGatewayConfigured:
    def test_false_when_no_env_vars(self):
        with patch.dict(os.environ, {}, clear=True):
            assert is_gateway_configured() is False

    def test_true_with_api_key(self):
        with patch.dict(os.environ, {"WMT_LLM_GATEWAY_API_KEY": "fake-jwt"}):
            assert is_gateway_configured() is True

    def test_true_with_consumer_id(self):
        with patch.dict(os.environ, {"WMT_CONSUMER_ID": "fake-uuid"}):
            assert is_gateway_configured() is True

    def test_true_with_both(self):
        env = {"WMT_LLM_GATEWAY_API_KEY": "jwt", "WMT_CONSUMER_ID": "uuid"}
        with patch.dict(os.environ, env):
            assert is_gateway_configured() is True


# ── Integration: live gateway call ───────────────────────────────────────


@pytest.mark.wmt_gateway
class TestGatewayLive:
    """Hits the real Walmart LLM Gateway. Requires VPN + SR3 creds."""

    def test_generate_simple_response(self):
        from tau2.data_model.message import (
            AssistantMessage,
            SystemMessage,
            UserMessage,
        )
        from tau2.utils.llm_utils import generate

        messages = [
            SystemMessage(
                role="system",
                content="You are a funny comedian. Keep it short.",
            ),
            UserMessage(role="user", content="Tell me two jokes."),
        ]

        response = generate(model="gpt-5.2", messages=messages)

        assert isinstance(response, AssistantMessage)
        assert response.content is not None
        assert len(response.content) > 10
        assert response.tool_calls is None
