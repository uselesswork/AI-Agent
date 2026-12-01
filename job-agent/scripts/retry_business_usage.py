"""显式重试本地待上报业务调用；不触发大模型调用。"""

import argparse

from app.core.config import get_settings
from app.services.business_usage import outbox
from app.services.business_usage_sender import send_pending


def main() -> None:
    parser = argparse.ArgumentParser(description="重试发送本地业务调用元数据")
    parser.add_argument("--limit", type=int, default=100, help="本次最多发送条数（1～100）")
    args = parser.parse_args()
    if not 1 <= args.limit <= 100:
        parser.error("--limit 必须为 1～100")
    sent, failed = send_pending(outbox(), get_settings().hub_business_usage_url, args.limit)
    print(f"已确认送达：{sent}；未送达或冲突：{failed}。未确认的记录保留在队列。")


if __name__ == "__main__":
    main()
