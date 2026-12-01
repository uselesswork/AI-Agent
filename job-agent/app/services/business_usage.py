"""仅在网页业务请求中收集允许的调用元数据。"""

import logging
import queue
import threading
from contextvars import ContextVar
from pathlib import Path

from app.core.config import PROJECT_ROOT, get_settings
from app.services.business_usage_outbox import BusinessUsageOutbox
from app.services.business_usage_sender import send_pending

logger = logging.getLogger(__name__)
business_call_type: ContextVar[str | None] = ContextVar("business_call_type", default=None)
_events: queue.Queue[dict] = queue.Queue(maxsize=256)
_lock = threading.Lock()
_started = False


def outbox() -> BusinessUsageOutbox:
    path = Path(get_settings().hub_business_usage_path)
    return BusinessUsageOutbox(path if path.is_absolute() else PROJECT_ROOT / path)


def _worker() -> None:
    while True:
        try:
            try:
                event = _events.get(timeout=10)
            except queue.Empty:
                event = None
            if event is not None:
                try:
                    outbox().enqueue(event)
                finally:
                    _events.task_done()
            send_pending(outbox(), get_settings().hub_business_usage_url, limit=5)
        except Exception:
            logger.warning("业务调用元数据未能排队或上报，请检查本地配置与队列。")


def submit(event: dict) -> None:
    """尽力提交给后台线程；任何异常不得改变业务结果。"""
    global _started
    try:
        with _lock:
            if not _started:
                threading.Thread(target=_worker, name="business-usage", daemon=True).start()
                _started = True
        _events.put_nowait(event)
    except Exception:
        logger.warning("业务调用元数据队列不可用或已满。")
