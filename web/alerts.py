"""Operator alerts: always logged; also emailed through SNS when ALERT_SNS_TOPIC_ARN is set.
Each key is sent at most once per IST day."""
import logging
from typing import Callable

from screener.core.config import now_ist

log = logging.getLogger(__name__)


class Alerts:
    def __init__(self, topic_arn: str, region: str, *, publisher=None, clock: Callable = now_ist):
        self._topic, self._region, self._publisher, self._clock = topic_arn, region, publisher, clock
        self._sent: set = set()

    def _client(self):
        if self._publisher is None:
            import boto3
            self._publisher = boto3.client("sns", region_name=self._region)
        return self._publisher

    def notify(self, key: str, subject: str, body: str) -> bool:
        k = (key, self._clock().date())
        if k in self._sent:
            return False
        self._sent.add(k)
        log.warning("ALERT %s: %s", subject, body)
        if self._topic:
            try:
                self._client().publish(TopicArn=self._topic, Subject=subject[:100], Message=body)
            except Exception:  # noqa: BLE001 - alerting must never crash the app
                log.exception("SNS publish failed")
                self._sent.discard(k)  # let the next tick retry
                return False
        return True
