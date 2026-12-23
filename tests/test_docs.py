import json
import os
import subprocess
import sys

import pytest
from httpx import AsyncClient

from app.utils.config import Settings

_PRINT_ROUTES = """
import asyncio, json
from httpx import ASGITransport, AsyncClient
from app.main import app

async def main():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        found = {}
        for path in ("/", "/docs", "/redoc", "/openapi.json"):
            r = await c.get(path)
            found[path] = [r.status_code, r.headers.get("location")]
    print("RESULT" + json.dumps(found))

asyncio.run(main())
"""


def test_docs_are_disabled_by_default():
    assert Settings.model_fields["docs_enabled"].default is False


@pytest.mark.parametrize("path", ["/", "/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
async def test_docs_are_not_served_when_disabled(unauthed_client: AsyncClient, path: str):
    assert (await unauthed_client.get(path)).status_code == 404


def test_docs_are_served_when_enabled():
    # In a new process, because the app reads the setting when it is imported.
    result = subprocess.run(  # noqa: S603  # fixed command
        [sys.executable, "-c", _PRINT_ROUTES],
        env=os.environ | {"DOCS_ENABLED": "true"},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    found = json.loads(result.stdout.rpartition("RESULT")[2])
    assert found == {
        "/": [307, "/docs"],
        "/docs": [200, None],
        "/redoc": [200, None],
        "/openapi.json": [200, None],
    }
