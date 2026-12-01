import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import httpx
from openai import APITimeoutError

from app.core.config import ProviderConfig, Settings
from app.services.business_usage import business_call_type
from app.services.llm import LLMResponseError, LLMServiceError, OpenAICompatibleClient


def response_with(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def test_openai_client_uses_openai_output_token_parameter() -> None:
    config = ProviderConfig(
        provider="openai",
        api_key="sk-test",
        model="gpt-test",
        base_url="https://api.openai.com/v1",
        timeout_seconds=30,
        max_retries=0,
        max_output_tokens=1024,
    )
    client = OpenAICompatibleClient(config)
    create = AsyncMock(return_value=response_with('{"ok":true}'))
    client.client.chat.completions.create = create

    result = asyncio.run(client.generate_json("输出 JSON", "测试"))

    assert result == {"ok": True}
    kwargs = create.await_args.kwargs
    assert kwargs["max_completion_tokens"] == 1024
    assert "max_tokens" not in kwargs


def test_deepseek_client_disables_thinking_for_json_extraction() -> None:
    config = ProviderConfig(
        provider="deepseek",
        api_key="ds-test",
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com",
        timeout_seconds=30,
        max_retries=0,
        max_output_tokens=2048,
    )
    client = OpenAICompatibleClient(config)
    create = AsyncMock(return_value=response_with('{"ok":true}'))
    client.client.chat.completions.create = create

    result = asyncio.run(client.generate_json("输出 JSON", "测试"))

    assert result == {"ok": True}
    kwargs = create.await_args.kwargs
    assert kwargs["max_tokens"] == 2048
    assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}


def test_business_metadata_success_missing_usage_and_failure(monkeypatch):
    from app.services import business_usage, llm

    config = ProviderConfig("openai", "fake-key", "configured-model", "https://example.test",
                            30, 0, 1024)
    client = OpenAICompatibleClient(config)
    events = []
    monkeypatch.setattr(llm, "get_settings", lambda: Settings(_env_file=None, hub_business_usage_enabled=True))
    monkeypatch.setattr(business_usage, "submit", events.append)
    marker = business_call_type.set("resume_analysis")
    try:
        client.client.chat.completions.create = AsyncMock(return_value=response_with('{"ok":true}'))
        assert asyncio.run(client.generate_json("secret prompt", "private resume")) == {"ok": True}
        assert events[0]["modelId"] is None
        assert events[0]["inputTokens"] is None
        assert events[0]["status"] == "success"
        assert "private resume" not in str(events)
        assert "fake-key" not in str(events)

        client.client.chat.completions.create = AsyncMock(return_value=response_with("not json"))
        with pytest.raises(LLMResponseError):
            asyncio.run(client.generate_json("secret prompt", "private resume"))
        assert events[1]["status"] == "error"
        assert events[1]["errorType"] == "invalid_response"
        assert events[0]["requestId"] != events[1]["requestId"]
        client.client.chat.completions.create = AsyncMock(
            side_effect=APITimeoutError(request=httpx.Request("POST", "https://example.test"))
        )
        with pytest.raises(LLMServiceError, match="超时"):
            asyncio.run(client.generate_json("secret prompt", "private resume"))
        assert events[2]["errorType"] == "timeout"
        assert events[2]["modelId"] is None
        assert events[2]["inputTokens"] is None
    finally:
        business_call_type.reset(marker)


def test_business_model_to_fake_hub_keeps_private_content_out(monkeypatch, tmp_path):
    from app.services import business_usage, business_usage_sender, llm
    from app.services.business_usage_outbox import BusinessUsageOutbox

    config = ProviderConfig("openai", "private-api-key", "configured-model", "https://example.test",
                            30, 0, 1024)
    client = OpenAICompatibleClient(config)
    client.client.chat.completions.create = AsyncMock(return_value=SimpleNamespace(
        model="actual-model", usage=SimpleNamespace(prompt_tokens=10, completion_tokens=4),
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok":true}'))],
    ))
    outbox = BusinessUsageOutbox(tmp_path / "outbox.sqlite")
    monkeypatch.setattr(llm, "get_settings", lambda: Settings(_env_file=None, hub_business_usage_enabled=True))
    monkeypatch.setattr(business_usage, "submit", outbox.enqueue)
    marker = business_call_type.set("job_analysis")
    try:
        assert asyncio.run(client.generate_json("private prompt", "private job")) == {"ok": True}
    finally:
        business_call_type.reset(marker)

    requests = []

    class Response(BytesIO):
        status = 200

    def fake_hub(request, timeout):
        import json
        event = json.loads(request.data)
        requests.append(event)
        return Response(json.dumps({"requestId": event["requestId"], "accepted": True}).encode())

    monkeypatch.setattr(business_usage_sender, "urlopen", fake_hub)
    assert business_usage_sender.send_pending(outbox, "http://example.test") == (1, 0)
    assert outbox.pending() == []
    assert requests[0]["modelId"] == "actual-model"
    assert requests[0]["inputTokens"] == 10
    assert requests[0]["outputTokens"] == 4
    assert "private" not in str(requests)
    assert '"ok"' not in str(requests)
