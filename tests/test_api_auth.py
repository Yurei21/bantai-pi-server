import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from starlette.datastructures import Headers

from api.auth import require_cloudflare_access


class CloudflareAccessAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_matching_service_token(self):
        headers = Headers({
            "CF-Access-Client-Id": "client-id",
            "CF-Access-Client-Secret": "client-secret",
        })
        with patch.dict(os.environ, {
            "CF_ACCESS_CLIENT_ID": "client-id",
            "CF_ACCESS_CLIENT_SECRET": "client-secret",
        }, clear=True):
            self.assertIsNone(
                await require_cloudflare_access(SimpleNamespace(headers=headers))
            )

    async def test_rejects_mismatched_service_token(self):
        headers = Headers({
            "CF-Access-Client-Id": "client-id",
            "CF-Access-Client-Secret": "wrong-secret",
        })
        with patch.dict(os.environ, {
            "CF_ACCESS_CLIENT_ID": "client-id",
            "CF_ACCESS_CLIENT_SECRET": "client-secret",
        }, clear=True):
            with self.assertRaises(HTTPException) as raised:
                await require_cloudflare_access(SimpleNamespace(headers=headers))
        self.assertEqual(raised.exception.status_code, 401)

    async def test_fails_closed_when_server_token_is_unconfigured(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(HTTPException) as raised:
                await require_cloudflare_access(SimpleNamespace(headers=Headers()))
        self.assertEqual(raised.exception.status_code, 503)
