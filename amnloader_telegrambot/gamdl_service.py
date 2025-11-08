from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Awaitable, Callable

from gamdl.api import AppleMusicApi, ItunesApi
from gamdl.downloader import (
    AppleMusicBaseDownloader,
    AppleMusicDownloader,
    AppleMusicMusicVideoDownloader,
    AppleMusicSongDownloader,
    AppleMusicUploadedVideoDownloader,
)
from gamdl.downloader.types import DownloadItem
from gamdl.interface import (
    AppleMusicInterface,
    AppleMusicMusicVideoInterface,
    AppleMusicSongInterface,
    AppleMusicUploadedVideoInterface,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[DownloadItem, int, int], Awaitable[None]]
QueueCallback = Callable[[int], Awaitable[None]]


class GamdlServiceError(Exception):
    """Raised for user-facing errors during downloads."""


class GamdlService:
    def __init__(
        self,
        *,
        cookies_path: Path,
        output_dir: Path,
        temp_dir: Path,
        language: str,
        overwrite: bool = False,
        album_folder_template: str = ".",
        compilation_folder_template: str = ".",
        no_album_folder_template: str = ".",
        disable_synced_lyrics: bool = True,
    ) -> None:
        self.cookies_path = cookies_path
        self.output_dir = output_dir
        self.temp_dir = temp_dir
        self.language = language
        self.overwrite = overwrite
        self.album_folder_template = album_folder_template
        self.compilation_folder_template = compilation_folder_template
        self.no_album_folder_template = no_album_folder_template
        self.disable_synced_lyrics = disable_synced_lyrics

        self._ready = asyncio.Event()
        self._setup_lock = asyncio.Lock()
        self.apple_music_api: AppleMusicApi | None = None
        self.itunes_api: ItunesApi | None = None
        self.downloader: AppleMusicDownloader | None = None

    async def ensure_ready(self) -> None:
        if self._ready.is_set():
            return

        async with self._setup_lock:
            if self._ready.is_set():
                return

            logger.info("Initialising gamdl components...")
            apple_music_api = AppleMusicApi.from_netscape_cookies(
                cookies_path=str(self.cookies_path),
                language=self.language,
            )
            await apple_music_api.setup()

            itunes_api = ItunesApi(
                apple_music_api.storefront,
                apple_music_api.language,
            )
            itunes_api.setup()

            interface = AppleMusicInterface(apple_music_api, itunes_api)
            song_interface = AppleMusicSongInterface(interface)
            music_video_interface = AppleMusicMusicVideoInterface(interface)
            uploaded_video_interface = AppleMusicUploadedVideoInterface(interface)

            base_downloader = AppleMusicBaseDownloader(
                output_path=str(self.output_dir),
                temp_path=str(self.temp_dir),
                overwrite=self.overwrite,
                save_cover=False,
                save_playlist=False,
                silent=True,
                album_folder_template=self.album_folder_template,
                compilation_folder_template=self.compilation_folder_template,
                no_album_folder_template=self.no_album_folder_template,
                single_disc_file_template="{title}",
                multi_disc_file_template="{title}",
                no_album_file_template="{title}",
            )
            base_downloader.setup()

            song_downloader = AppleMusicSongDownloader(
                base_downloader=base_downloader,
                interface=song_interface,
                no_synced_lyrics=self.disable_synced_lyrics,
            )
            music_video_downloader = AppleMusicMusicVideoDownloader(
                base_downloader=base_downloader,
                interface=music_video_interface,
            )
            uploaded_video_downloader = AppleMusicUploadedVideoDownloader(
                base_downloader=base_downloader,
                interface=uploaded_video_interface,
            )

            self.apple_music_api = apple_music_api
            self.itunes_api = itunes_api
            self.interface = interface
            self.base_downloader = base_downloader
            self.song_downloader = song_downloader
            self.music_video_downloader = music_video_downloader
            self.uploaded_video_downloader = uploaded_video_downloader
            self.downloader = AppleMusicDownloader(
                interface=interface,
                base_downloader=base_downloader,
                song_downloader=song_downloader,
                music_video_downloader=music_video_downloader,
                uploaded_video_downloader=uploaded_video_downloader,
            )

            self._ready.set()
            logger.info("gamdl is ready.")

    async def download_url(
        self,
        url: str,
        *,
        progress_callback: ProgressCallback | None = None,
        queue_callback: QueueCallback | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> list[Path]:
        await self.ensure_ready()

        if not self.downloader:
            raise GamdlServiceError("ダウンローダーが初期化されていません。")

        if not url:
            raise GamdlServiceError("URL is required.")

        url_info = self.downloader.get_url_info(url)
        if not url_info:
            raise GamdlServiceError("指定されたURLはApple Musicの形式として認識できませんでした。")

        download_queue = await self.downloader.get_download_queue(url_info)
        if not download_queue:
            raise GamdlServiceError("ダウンロード対象を取得できませんでした。")

        total_items = len(download_queue)
        if queue_callback:
            await queue_callback(total_items)
        completed_paths: list[Path] = []
        for index, queue_item in enumerate(download_queue, start=1):
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError()

            download_item = await self.downloader.download(queue_item)

            if not download_item.final_path:
                raise GamdlServiceError("ダウンロード後のファイルパスを取得できませんでした。")

            final_path = Path(download_item.final_path)
            completed_paths.append(final_path)

            if progress_callback:
                await progress_callback(download_item, index, total_items)

        return completed_paths

    async def close(self) -> None:
        close_tasks = []
        client = getattr(self.apple_music_api, "client", None)
        if client:
            close_tasks.append(client.aclose())
        itunes_client = getattr(self.itunes_api, "client", None)
        if itunes_client:
            close_tasks.append(itunes_client.aclose())

        if close_tasks:
            await asyncio.gather(*close_tasks, return_exceptions=True)
