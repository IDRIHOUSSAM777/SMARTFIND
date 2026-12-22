"""Authentication for IoT webhooks (/iot/heartbeat, /iot/status).

IoT devices and gateways have no user account, so they authenticate with a
shared secret sent in the `X-Device-Token` header and compared against the
`IOT_DEVICE_TOKEN` setting. The check fails closed: when the setting is empty,
every webhook call is rejected.

Used as a FastAPI dependency, it runs before the route body touches the
database, so an unauthenticated caller cannot tell a known MAC address (404)
from an unknown one.
"""
import hmac
import logging
import os
from typing import Optional

from fastapi import Header, HTTPException

logger = logging.getLogger(__name__)


def verify_device_token(x_device_token: Optional[str] = Header(default=None)) -> None:
    expected = (os.getenv("IOT_DEVICE_TOKEN") or "").strip()
    if not expected:
        logger.warning("IOT_DEVICE_TOKEN is not set: IoT webhook call rejected")
    received = (x_device_token or "").strip()
    if not expected or not received or not hmac.compare_digest(
        received.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="X-Device-Token invalide")
