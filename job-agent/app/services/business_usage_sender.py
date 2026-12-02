"""将本地业务用量队列显式发送到独立的 Hub 业务调用接口。"""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.services.business_usage_outbox import BusinessUsageOutbox


def send_pending(outbox: BusinessUsageOutbox, hub_url: str, limit: int = 100) -> tuple[int, int]:
    """只在 Hub 明确确认匹配请求后移除；冲突或不确定结果保留以便人工排查。"""
    sent = failed = 0
    for event in outbox.pending(limit):
        request = Request(
            f"{hub_url.rstrip('/')}/api/business-calls",
            data=json.dumps(event, ensure_ascii=True, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urlopen(request, timeout=2) as response:
                result = json.loads(response.read(8193))
                accepted = (response.status in (200, 201)
                            and result.get("requestId") == event["requestId"]
                            and result.get("accepted") is True)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, AttributeError):
            accepted = False
        if accepted and outbox.acknowledge(event["requestId"], event):
            sent += 1
        else:
            outbox.defer(event["requestId"], event)
            failed += 1
    return sent, failed
