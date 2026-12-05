"""``python -m samwise_companion`` — run the dashboard server.

Binds to 127.0.0.1 only; the port comes from settings (default 8787).
"""

from __future__ import annotations

import logging

import uvicorn

from samwise_companion.config import (
    ensure_data_dir,
    load_settings,
    write_default_settings_file,
)
from samwise_companion.version import APP_NAME, __version__


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    ensure_data_dir(settings)
    write_default_settings_file(settings)
    banner = f"""
  {APP_NAME} v{__version__} by Kayock
  Dashboard : http://127.0.0.1:{settings.port}/
  Health    : http://127.0.0.1:{settings.port}/api/health
  Data dir  : {settings.resolved_data_dir}
  Binding   : {settings.host} ONLY — this app is never reachable from the network.
"""
    print(banner.replace("—", "-"))
    from samwise_companion.web.app import create_app
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="info",
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
