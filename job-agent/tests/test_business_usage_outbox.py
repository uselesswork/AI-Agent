import pytest
from io import BytesIO
from urllib.error import HTTPError, URLError

from app.services.business_usage_outbox import BusinessUsageOutbox, OutboxConflict
from app.services.business_usage_sender import send_pending


def payload():
    return {
        "requestId": "a" * 32, "source": "job-agent", "callType": "resume_analysis",
        "provider": "openai", "modelId": None, "startedAt": "2026-12-01T00:00:00.000000Z",
        "latencyMs": 12, "status": "success", "errorType": None,
        "inputTokens": None, "outputTokens": None, "priceVersion": None,
    }


def test_queue_deduplicates_and_detects_conflict(tmp_path):
    outbox = BusinessUsageOutbox(tmp_path / "queue.sqlite")
    event = payload()
    assert outbox.enqueue(event)
    assert not outbox.enqueue(event)
    with pytest.raises(OutboxConflict):
        outbox.enqueue({**event, "latencyMs": 13})
    assert outbox.pending() == [event]
    assert not outbox.acknowledge(event["requestId"], {**event, "latencyMs": 13})
    assert outbox.acknowledge(event["requestId"], event)
    assert outbox.pending() == []


def test_queue_rejects_unapproved_fields_and_limits_growth(tmp_path):
    outbox = BusinessUsageOutbox(tmp_path / "queue.sqlite", max_pending=1)
    event = payload()
    with pytest.raises(ValueError):
        outbox.enqueue({**event, "prompt": "sensitive"})
    assert outbox.enqueue(event)
    with pytest.raises(OverflowError):
        outbox.enqueue({**event, "requestId": "b" * 32})
    assert len(outbox.pending()) == 1


def test_sender_retains_failure_and_accepts_confirmed_retry(tmp_path, monkeypatch):
    from app.services import business_usage_sender

    outbox = BusinessUsageOutbox(tmp_path / "queue.sqlite")
    event = payload()
    outbox.enqueue(event)
    calls = []

    class FakeResponse(BytesIO):
        status = 200

    def unavailable(request, timeout):
        calls.append((request, timeout))
        raise URLError("not available")

    monkeypatch.setattr(business_usage_sender, "urlopen", unavailable)
    assert send_pending(outbox, "http://example.test") == (0, 1)
    assert outbox.pending() == [event]

    def conflict(request, timeout):
        raise HTTPError(request.full_url, 409, "conflict", None, None)

    monkeypatch.setattr(business_usage_sender, "urlopen", conflict)
    assert send_pending(outbox, "http://example.test") == (0, 1)
    assert outbox.pending() == [event]

    monkeypatch.setattr(business_usage_sender, "urlopen", lambda request, timeout: FakeResponse(
        ('{"requestId":"' + event["requestId"] + '","accepted":true}').encode()
    ))
    assert send_pending(outbox, "http://example.test") == (1, 0)
    assert outbox.pending() == []
    assert calls[0][1] == 2
    assert b"prompt" not in calls[0][0].data


def test_failed_head_does_not_block_later_calls(tmp_path, monkeypatch):
    import json
    from app.services import business_usage_sender

    outbox = BusinessUsageOutbox(tmp_path / "queue.sqlite")
    events = [{**payload(), "requestId": f"{i:032x}"} for i in range(6)]
    for event in events:
        outbox.enqueue(event)

    class FakeResponse(BytesIO):
        status = 200

    def respond(request, timeout):
        event = json.loads(request.data)
        if event["requestId"] != events[-1]["requestId"]:
            raise HTTPError(request.full_url, 409, "conflict", None, None)
        return FakeResponse(json.dumps({"requestId": event["requestId"], "accepted": True}).encode())

    monkeypatch.setattr(business_usage_sender, "urlopen", respond)
    assert send_pending(outbox, "http://example.test", limit=5) == (0, 5)
    assert send_pending(outbox, "http://example.test", limit=5) == (1, 4)
    assert len(outbox.pending()) == 5
    assert {e["requestId"] for e in outbox.pending()} == {e["requestId"] for e in events[:5]}
