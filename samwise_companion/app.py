"""ASGI entry point for ``uvicorn samwise_companion.app:app``.

Importing this module alone must not initialize a directory, database or HTTP client.
Use the packaged foreground launcher for the supported loopback-only server settings.
"""

from functools import lru_cache

from samwise_companion.web.app import create_app


@lru_cache(maxsize=1)
def _application():
    return create_app()


async def app(scope, receive, send):
    await _application()(scope, receive, send)
