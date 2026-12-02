"""日常模型调用的本地待上报队列；不存储模型输入或输出正文。"""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path


FIELDS = frozenset({
    "requestId", "source", "callType", "provider", "modelId", "startedAt",
    "latencyMs", "status", "errorType", "inputTokens", "outputTokens", "priceVersion",
})


class OutboxConflict(ValueError):
    """相同请求 ID 的内容不一致。"""


class BusinessUsageOutbox:
    """以 SQLite 事务协调多进程写入；只用于尚未送达的元数据。"""

    def __init__(self, path: Path, max_pending: int = 10000) -> None:
        self.path = path
        self.max_pending = max_pending

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=0.1)
        connection.execute("PRAGMA busy_timeout=100")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS pending (request_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        return connection

    def enqueue(self, payload: dict) -> bool:
        if set(payload) != FIELDS or not isinstance(payload["requestId"], str):
            raise ValueError("业务调用元数据字段无效")
        if payload["source"] != "job-agent" or payload["callType"] not in {
            "resume_analysis", "job_analysis", "match_analysis",
        } or payload["provider"] not in {"openai", "deepseek"}:
            raise ValueError("业务调用类别无效")
        if payload["status"] not in {"success", "error"} or payload["errorType"] not in {
            None, "timeout", "provider_error", "invalid_response", "unexpected_error",
        }:
            raise ValueError("业务调用状态无效")
        if not re.fullmatch(r"[a-f0-9]{32}", payload["requestId"]):
            raise ValueError("请求 ID 无效")
        if not isinstance(payload["startedAt"], str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z", payload["startedAt"]
        ):
            raise ValueError("调用时间无效")
        for field in ("modelId", "priceVersion"):
            value = payload[field]
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value)
                or (field == "priceVersion" and len(value) > 64)
            ):
                raise ValueError("元数据字段无效")
        for field in ("latencyMs", "inputTokens", "outputTokens"):
            value = payload[field]
            if value is not None and (type(value) is not int or not 0 <= value <= 1_000_000_000):
                raise ValueError("数值字段无效")
        data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT payload FROM pending WHERE request_id = ?", (payload["requestId"],)
            ).fetchone()
            if existing:
                if existing[0] != data:
                    raise OutboxConflict("请求 ID 与已有内容冲突")
                return False
            count = connection.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
            if count >= self.max_pending:
                raise OverflowError("待上报队列已满")
            connection.execute("INSERT INTO pending VALUES (?, ?)", (payload["requestId"], data))
        return True

    def pending(self, limit: int = 100) -> list[dict]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute("SELECT payload FROM pending ORDER BY rowid LIMIT ?", (limit,))
            return [json.loads(row[0]) for row in rows]

    def acknowledge(self, request_id: str, payload: dict) -> bool:
        data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        with closing(self._connect()) as connection, connection:
            result = connection.execute(
                "DELETE FROM pending WHERE request_id = ? AND payload = ?", (request_id, data)
            )
            return result.rowcount == 1

    def defer(self, request_id: str, payload: dict) -> bool:
        """将未确认的记录移到队尾，保留原始内容以便重试。"""
        data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            result = connection.execute(
                "UPDATE pending SET rowid = (SELECT COALESCE(MAX(rowid), 0) + 1 FROM pending) "
                "WHERE request_id = ? AND payload = ?", (request_id, data)
            )
            return result.rowcount == 1
