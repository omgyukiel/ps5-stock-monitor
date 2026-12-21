"""Pushover delivery over its documented HTTPS messaging API."""

import asyncio
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from .config import PushoverCredentials

PUSHOVER_MESSAGES_URL = "https://api.pushover.net/1/messages.json"


class PushoverMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1, max_length=250)
    message: str = Field(min_length=1, max_length=1024)
    priority: StrictInt = Field(default=0, ge=-2, le=1)
    url: str | None = Field(default=None, max_length=512)
    url_title: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("title", "message", "url_title")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("Message text cannot be blank")
        return value

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if value is not None:
            url = urlsplit(value)
            if url.scheme != "https" or not url.hostname or url.username or url.password:
                raise ValueError("Supplementary URL must be HTTPS without credentials")
        return value

    @model_validator(mode="after")
    def check_url_title(self):
        if self.url_title is not None and self.url is None:
            raise ValueError("A URL title requires a URL")
        return self


def listing_notification(vendor: str, listing_url: str, status: str, *,
                         location: str | None = None, details: tuple[str, ...] = (),
                         high_priority: bool = False, test: bool = False) -> PushoverMessage:
    """Consistent retailer-first alerts with the actionable listing at the top."""
    title = vendor + (f" | {location}" if location is not None else "") + (" | TEST" if test else "")
    return PushoverMessage(
        title=title,
        message="\n".join((listing_url, f"Status updated to: {status}", *details)),
        url=listing_url, url_title="Open listing", priority=1 if high_priority else 0,
    )


class DeliveryStatus(StrEnum):
    QUEUED = "queued"
    REJECTED = "rejected"
    QUOTA_EXCEEDED = "quota_exceeded"
    TEMPORARY_FAILURE = "temporary_failure"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class DeliveryResult:
    status: DeliveryStatus
    http_status: int | None = None

    @property
    def accepted(self) -> bool:
        """Accepted by Pushover for delivery, not confirmed on-device receipt."""
        return self.status is DeliveryStatus.QUEUED


class PushoverClient:
    """One request per send, with no automatic retries or credential-bearing logs."""

    def __init__(self, client: httpx.AsyncClient, credentials: PushoverCredentials):
        self._client = client
        self._credentials = credentials
        # Serialize calls on this client rather than exceeding provider concurrency.
        self._send_lock = asyncio.Lock()

    async def send(self, message: PushoverMessage) -> DeliveryResult:
        form = {
            "token": self._credentials.app_token.get_secret_value(),
            "user": self._credentials.user_key.get_secret_value(),
            "title": message.title,
            "message": message.message,
            "priority": str(message.priority),
        }
        if message.url is not None:
            form["url"] = message.url
        if message.url_title is not None:
            form["url_title"] = message.url_title

        async with self._send_lock:
            try:
                response = await self._client.post(
                    PUSHOVER_MESSAGES_URL, data=form, follow_redirects=False
                )
            except httpx.RequestError:
                # A timeout can happen after the request was accepted. Retrying
                # blindly can duplicate an alert; the future worker owns retries.
                return DeliveryResult(DeliveryStatus.UNCERTAIN)

        code = response.status_code
        if code == 429:
            return DeliveryResult(DeliveryStatus.QUOTA_EXCEEDED, code)
        if 400 <= code < 500:
            return DeliveryResult(DeliveryStatus.REJECTED, code)
        if 500 <= code < 600:
            return DeliveryResult(DeliveryStatus.TEMPORARY_FAILURE, code)
        if code != 200:
            return DeliveryResult(DeliveryStatus.UNCERTAIN, code)

        try:
            data = response.json()
        except ValueError:
            return DeliveryResult(DeliveryStatus.UNCERTAIN, code)
        if not isinstance(data, dict) or type(data.get("status")) is not int:
            return DeliveryResult(DeliveryStatus.UNCERTAIN, code)
        if data["status"] == 1:
            return DeliveryResult(DeliveryStatus.QUEUED, code)
        if data["status"] == 0:
            return DeliveryResult(DeliveryStatus.REJECTED, code)
        return DeliveryResult(DeliveryStatus.UNCERTAIN, code)
