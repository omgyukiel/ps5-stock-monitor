"""Verify Pushover protocol behavior without contacting Pushover."""

import asyncio
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx
from pydantic import SecretStr, ValidationError

from stock_monitor.cli import main
from stock_monitor.config import PushoverCredentials
from stock_monitor.notifications import (
    DeliveryResult, DeliveryStatus, PushoverClient, PushoverMessage, PUSHOVER_MESSAGES_URL,
)


CREDENTIALS = PushoverCredentials(
    app_token=SecretStr("synthetic-app-token"),
    user_key=SecretStr("synthetic-user-key"),
)
MESSAGE = PushoverMessage(title="Synthetic title", message="Synthetic message", priority=1)


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def send_with(self, handler, message=MESSAGE):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await PushoverClient(http, CREDENTIALS).send(message)

    async def test_success_requires_provider_status_and_uses_form_post(self):
        def handler(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), PUSHOVER_MESSAGES_URL)
            self.assertTrue(request.headers["content-type"].startswith("application/x-www-form-urlencoded"))
            self.assertEqual(
                parse_qs(request.content.decode()),
                {
                    "token": ["synthetic-app-token"],
                    "user": ["synthetic-user-key"],
                    "title": ["Synthetic title"],
                    "message": ["Synthetic message"],
                    "priority": ["1"],
                    "url": ["https://example.invalid/product"],
                    "url_title": ["Open listing"],
                },
            )
            return httpx.Response(200, json={"status": 1})

        result = await self.send_with(
            handler,
            PushoverMessage(
                title=MESSAGE.title, message=MESSAGE.message, priority=1,
                url="https://example.invalid/product", url_title="Open listing",
            ),
        )
        self.assertTrue(result.accepted)
        self.assertEqual(result.status, DeliveryStatus.QUEUED)

    async def test_rejections_quota_and_server_errors_are_distinct(self):
        samples = [
            (400, {"status": 0, "errors": ["synthetic-app-token"]}, DeliveryStatus.REJECTED),
            (403, {"status": 0}, DeliveryStatus.REJECTED),
            (429, {"status": 0}, DeliveryStatus.QUOTA_EXCEEDED),
            (500, {}, DeliveryStatus.TEMPORARY_FAILURE),
            (503, {}, DeliveryStatus.TEMPORARY_FAILURE),
            (200, {"status": 0}, DeliveryStatus.REJECTED),
            (200, {"status": True}, DeliveryStatus.UNCERTAIN),
            (200, {"status": "1"}, DeliveryStatus.UNCERTAIN),
            (200, {}, DeliveryStatus.UNCERTAIN),
        ]
        for code, payload, expected in samples:
            with self.subTest(code=code, expected=expected):
                calls = []

                def handler(request):
                    calls.append(request)
                    return httpx.Response(code, json=payload)

                result = await self.send_with(handler)
                self.assertEqual(result.status, expected)
                self.assertFalse(result.accepted)
                self.assertEqual(len(calls), 1)
                self.assertNotIn("synthetic-app-token", repr(result))

    async def test_redirect_never_followed_even_if_injected_client_allows(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(307, headers={"location": "https://example.invalid/"})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), follow_redirects=True
        ) as http:
            result = await PushoverClient(http, CREDENTIALS).send(MESSAGE)
        self.assertEqual(result.status, DeliveryStatus.UNCERTAIN)
        self.assertEqual(len(calls), 1)

    async def test_timeout_is_uncertain_and_does_not_echo_secret(self):
        def handler(request):
            raise httpx.ReadTimeout("synthetic-app-token", request=request)

        result = await self.send_with(handler)
        self.assertEqual(result.status, DeliveryStatus.UNCERTAIN)
        self.assertNotIn("synthetic-app-token", repr(result))

    async def test_invalid_response_body_is_not_success(self):
        for response in (
            httpx.Response(200, html="<html>Unexpected</html>"),
            httpx.Response(200, json=[]),
        ):
            result = await self.send_with(lambda request: response)
            self.assertEqual(result.status, DeliveryStatus.UNCERTAIN)

    async def test_concurrent_sends_are_serialized(self):
        active = 0
        peak = 0

        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(0.01)
            active -= 1
            return httpx.Response(200, json={"status": 1})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            sender = PushoverClient(http, CREDENTIALS)
            results = await asyncio.gather(*(sender.send(MESSAGE) for _ in range(3)))
        self.assertEqual(peak, 1)
        self.assertTrue(all(result.accepted for result in results))

    def test_message_constraints(self):
        for overrides in (
            {"priority": 2},
            {"priority": True},
            {"message": "x" * 1025},
            {"title": " "},
            {"url": "http://example.invalid/"},
            {"url": "https://name:pass@example.invalid/"},
            {"url_title": "Link without URL"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValidationError):
                    PushoverMessage.model_validate(
                        {"title": "test", "message": "test", **overrides}
                    )


class CLIIntegrationTests(unittest.TestCase):
    def test_cli_requires_private_credentials_and_makes_no_request_if_missing(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), patch("stock_monitor.cli.PushoverClient") as sender:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["notify-test", "--env-file", str(Path(directory) / ".env")])
            self.assertEqual(code, 2)
            sender.assert_not_called()

    def test_cli_sends_labeled_test_at_normal_priority(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "PUSHOVER_APP_TOKEN": "synthetic-app-token",
            "PUSHOVER_USER_KEY": "synthetic-user-key",
        }, clear=True), patch("stock_monitor.cli.PushoverClient") as sender:
            sender.return_value.send = AsyncMock(return_value=DeliveryResult(DeliveryStatus.QUEUED, 200))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["notify-test", "--env-file", str(Path(directory) / ".env")])
            self.assertEqual(code, 0)
            message = sender.return_value.send.await_args.args[0]
            self.assertEqual(message.priority, 0)
            self.assertIn("TEST", message.title)
            self.assertIn("not a restock alert", message.message)
            self.assertNotIn("synthetic-app-token", output.getvalue())


if __name__ == "__main__":
    unittest.main()
