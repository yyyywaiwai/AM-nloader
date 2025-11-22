from __future__ import annotations

import logging
from pathlib import Path

from aiohttp import web

logger = logging.getLogger(__name__)


class FileServerError(Exception):
    """Raised when the embedded file server cannot start."""


class FileServer:
    def __init__(
        self,
        *,
        root: Path,
        host: str = "0.0.0.0",
        port: int = 8080,
        url_prefix: str = "/files",
    ) -> None:
        self.root = root
        self.host = host
        self.port = port
        self.url_prefix = "/" + url_prefix.lstrip("/")
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    @property
    def base_url(self) -> str:
        visible_host = "127.0.0.1" if self.host == "0.0.0.0" else self.host
        return f"http://{visible_host}:{self.port}{self.url_prefix}"

    async def start(self) -> None:
        if self._runner:
            return

        app = web.Application()
        app.router.add_static(self.url_prefix, str(self.root), show_index=False)

        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=self.host, port=self.port)
        try:
            await self._site.start()
        except OSError as exc:  # pragma: no cover - startup guard
            raise FileServerError(f"ファイルサーバーの起動に失敗しました: {exc}") from exc

        logger.info(
            "File server listening on %s (serving %s)",
            self.base_url,
            self.root,
        )

    async def stop(self) -> None:
        if self._site:
            await self._site.stop()
            self._site = None
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
