from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import shlex
import re
import uuid
from urllib.parse import quote
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Sequence

import discord
from gamdl.downloader.types import DownloadItem

from .config import BotSettings
from .file_server import FileServer
from .gamdl_service import GamdlService, GamdlServiceError
from .itunes_search import (
    ItunesAlbumResult,
    ItunesSearchClient,
    ItunesSearchError,
    ItunesTrackResult,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class DownloadSession:
    request_id: str
    user_id: int
    channel_id: int
    message: discord.Message
    cancel_event: asyncio.Event
    results: list[ItunesTrackResult | ItunesAlbumResult] | None = None
    awaiting_selection: bool = False
    downloading: bool = False
    search_header: str | None = None
    search_type: str = "track"
    download_total: int = 0
    download_completed: int = 0


class DownloadSelect(discord.ui.Select):
    def __init__(
        self,
        *,
        bot: "DownloadBot",
        session_id: str,
        options: list[tuple[int, str]],
    ) -> None:
        select_options = [
            discord.SelectOption(label=label[:100], value=str(index))
            for index, label in options[:25]
        ]
        super().__init__(
            placeholder="ダウンロード対象を選択…",
            min_values=1,
            max_values=1,
            options=select_options,
        )
        self.bot_ref = bot
        self.session_id = session_id

    async def callback(self, interaction: discord.Interaction) -> None:  # type: ignore[override]
        try:
            index = int(self.values[0])
        except (ValueError, IndexError):
            await interaction.response.send_message(
                "選択肢が無効です。",
                ephemeral=True,
            )
            return

        await self.bot_ref.handle_selection_interaction(
            request_id=self.session_id,
            index=index,
            interaction=interaction,
        )


class DownloadView(discord.ui.View):
    def __init__(
        self,
        *,
        bot: "DownloadBot",
        session_id: str,
        selection_options: list[tuple[int, str]] | None = None,
        include_cancel: bool = False,
    ) -> None:
        super().__init__(timeout=None)
        self.bot_ref = bot
        self.session_id = session_id

        if selection_options:
            self.add_item(
                DownloadSelect(
                    bot=bot,
                    session_id=session_id,
                    options=selection_options,
                )
            )

        if include_cancel:
            cancel_button = discord.ui.Button(
                label="キャンセル",
                style=discord.ButtonStyle.danger,
                custom_id=f"cancel:{session_id}",
            )

            async def _cancel(interaction: discord.Interaction) -> None:
                await self.bot_ref.handle_cancel_interaction(
                    request_id=session_id,
                    interaction=interaction,
                )

            cancel_button.callback = _cancel
            self.add_item(cancel_button)


class DownloadBot:
    def __init__(self, settings: BotSettings) -> None:
        self.settings = settings
        self.gamdl_service = GamdlService(
            cookies_path=settings.cookies_path,
            output_dir=settings.output_dir,
            temp_dir=settings.temp_dir,
            language=settings.language,
            overwrite=settings.overwrite_existing,
            album_folder_template=settings.album_folder_template,
            compilation_folder_template=settings.compilation_folder_template,
            no_album_folder_template=settings.no_album_folder_template,
            disable_synced_lyrics=settings.disable_synced_lyrics,
        )
        self.itunes_client = ItunesSearchClient(
            default_country=settings.default_country
        )
        self.download_semaphore = asyncio.Semaphore(
            settings.max_concurrent_downloads
        )
        self.sessions: dict[str, DownloadSession] = {}
        self.active_tasks: set[asyncio.Task[Any]] = set()
        self.cleanup_task: asyncio.Task[Any] | None = None
        self.allowed_mentions = discord.AllowedMentions.none()

        intents = discord.Intents.default()
        intents.message_content = self.settings.enable_message_content
        self.client = discord.Client(intents=intents)
        self.tree = discord.app_commands.CommandTree(self.client)
        self._tree_synced = False

        if settings.enable_file_server:
            self.file_server = FileServer(
                root=settings.output_dir,
                host=settings.file_host,
                port=settings.file_port,
                url_prefix=settings.file_url_prefix,
            )
        else:
            self.file_server = None

        @self.client.event
        async def on_ready() -> None:
            await self._on_ready()

        @self.client.event
        async def on_message(message: discord.Message) -> None:
            await self._on_message(message)

        @self.tree.command(
            name="download",
            description="Apple Music を検索または URL からダウンロードします",
        )
        @discord.app_commands.describe(
            query="Apple Music の URL または検索キーワード",
            album="アルバム検索を行う場合は true",
        )
        async def download_command(
            interaction: discord.Interaction,
            query: str,
            album: bool = False,
        ) -> None:
            await self._handle_slash_download(interaction, query, album)

    def run(self) -> None:
        asyncio.run(self._run())

    async def _run(self) -> None:
        try:
            if self.file_server:
                await self.file_server.start()
            self.cleanup_task = asyncio.create_task(self._cleanup_loop())
            await self.client.start(self.settings.discord_token)
        except discord.PrivilegedIntentsRequired as exc:
            logger.error(
                "Discord Message Content intent (or other privileged intent) is not enabled. "
                "Enable it in the Developer Portal or set DISCORD_ENABLE_MESSAGE_CONTENT=false.",
                exc_info=exc,
            )
            raise
        finally:
            if self.cleanup_task:
                self.cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.cleanup_task
            if self.file_server:
                await self.file_server.stop()
            await self.gamdl_service.close()

    async def _on_ready(self) -> None:
        user = self.client.user
        logger.info("Logged in as %s", user)
        if not self._tree_synced:
            try:
                await self.tree.sync()
                self._tree_synced = True
                logger.info("Slash commands synced")
            except discord.HTTPException as exc:
                logger.error("Failed to sync commands: %s", exc)

    async def _on_message(self, message: discord.Message) -> None:
        if not self.settings.enable_message_content:
            return
        if message.author.bot:
            return

        content = (message.content or "").strip()
        if not content:
            return

        if content.lower() in {"!start", "/start"}:
            await message.channel.send(
                self._usage_text(),
                allowed_mentions=self.allowed_mentions,
            )
            return

        should_handle = (
            message.guild is None
            or self._is_command_message(content)
            or "music.apple.com" in content
        )
        if not should_handle:
            return

        args = self._extract_args(content)
        if not args:
            return

        await self._handle_download_request(
            author=message.author,
            channel=message.channel,
            args=args,
        )

    async def _handle_slash_download(
        self,
        interaction: discord.Interaction,
        query: str,
        album: bool,
    ) -> None:
        await interaction.response.defer(thinking=True, ephemeral=False)
        args = self._tokenize_text(query)
        if not args:
            await interaction.followup.send(
                "検索キーワードかApple MusicのURLを指定してください。",
                allowed_mentions=self.allowed_mentions,
            )
            return

        await self._handle_download_request(
            author=interaction.user,
            channel=interaction.channel,
            args=args,
            followup=interaction.followup,
            search_type_override="album" if album else "track",
        )

    def _usage_text(self) -> str:
        return (
            "Apple Music から音源をダウンロードしてURLリンクを返す Discord ボットです。\n"
            "使い方:\n"
            "- /download <URL or キーワード> で開始 (サーバー/DM 両方対応)\n"
            "- /download のオプション album=true でアルバム検索、指定なしは曲検索\n"
            "- country=JP などを併用すると検索国を指定\n"
            "- サーバーでは Apple Music の URL を含むメッセージにも反応します "
            "(DISCORD_ENABLE_MESSAGE_CONTENT=true 時のみ)\n"
            "URL とキーワードは同時指定できません。"
        )

    def _is_command_message(self, content: str) -> bool:
        lowered = content.lower()
        return lowered.startswith("!download") or lowered.startswith("/download") \
            or lowered.startswith("!dl") or lowered.startswith("/dl")

    def _extract_args(self, content: str) -> list[str]:
        stripped = content.strip()
        for prefix in ("!download", "/download", "!dl", "/dl"):
            if stripped.lower().startswith(prefix):
                remainder = stripped[len(prefix) :].strip()
                return self._tokenize_text(remainder)
        return self._tokenize_text(stripped)

    async def _handle_download_request(
        self,
        *,
        author: discord.abc.User,
        channel: discord.abc.Messageable,
        args: list[str],
        followup: discord.Webhook | None = None,
        search_type_override: str | None = None,
    ) -> None:
        query, url, country, search_type, error = self._parse_arguments(args)
        if search_type_override in {"album", "track"}:
            search_type = search_type_override
        if error:
            if followup:
                await followup.send(
                    error,
                    allowed_mentions=self.allowed_mentions,
                )
            elif channel:
                await channel.send(
                    error,
                    allowed_mentions=self.allowed_mentions,
                )
            else:
                logger.warning("Cannot deliver error response: no channel/followup")
            return

        request_id = secrets.token_urlsafe(8)
        cancel_event = asyncio.Event()
        status_view = self._build_view(
            request_id=request_id,
            include_cancel=True,
        )
        if followup:
            status_message = await followup.send(
                "リクエストを受け付けました。準備中…",
                view=status_view,
                allowed_mentions=self.allowed_mentions,
                silent=True,
                wait=True,
            )
        elif channel:
            status_message = await channel.send(
                "リクエストを受け付けました。準備中…",
                view=status_view,
                allowed_mentions=self.allowed_mentions,
                silent=True,
            )
        else:
            logger.warning("Cannot start request: no channel/followup")
            return

        session = DownloadSession(
            request_id=request_id,
            user_id=author.id,
            channel_id=status_message.channel.id,
            message=status_message,
            cancel_event=cancel_event,
            search_type=search_type,
        )
        self.sessions[request_id] = session

        if url:
            summary = f"URLでダウンロード: {url}"
            await self._start_download(
                session=session,
                url=url,
                summary=summary,
            )
            return

        assert query is not None
        self._track_task(
            self._handle_search_flow(
                session=session,
                query=query,
                country=country,
                search_type=search_type,
            )
        )

    async def handle_cancel_interaction(
        self,
        *,
        request_id: str,
        interaction: discord.Interaction,
    ) -> None:
        session = self.sessions.get(request_id)
        if not session:
            await interaction.response.send_message(
                "このリクエストは見つかりません。",
            )
            return

        if interaction.user and interaction.user.id != session.user_id:
            await interaction.response.send_message(
                "このリクエストを操作できるのは実行者のみです。",
            )
            return

        if session.downloading:
            if session.cancel_event.is_set():
                await interaction.response.send_message(
                    "すでにキャンセル処理中です。",
                )
                return
            session.cancel_event.set()
            await interaction.response.send_message(
                "キャンセルしています…",
            )
            await self._edit_status_message(
                session,
                text="キャンセル処理中…",
                view=None,
            )
            return

        await interaction.response.send_message(
            "キャンセルしました。",
        )
        self.sessions.pop(session.request_id, None)
        await self._edit_status_message(
            session,
            text="キャンセルしました。",
            view=None,
        )

    async def handle_selection_interaction(
        self,
        *,
        request_id: str,
        index: int,
        interaction: discord.Interaction,
    ) -> None:
        session = self.sessions.get(request_id)
        if not session:
            await interaction.response.send_message(
                "このリクエストは見つかりません。",
            )
            return

        if interaction.user and interaction.user.id != session.user_id:
            await interaction.response.send_message(
                "このリクエストを操作できるのは実行者のみです。",
            )
            return

        if not session.awaiting_selection or not session.results:
            await interaction.response.send_message(
                "現在選択できません。",
            )
            return

        try:
            result = session.results[index]
        except (IndexError, ValueError):
            await interaction.response.send_message(
                "選択肢が無効です。",
            )
            return

        await interaction.response.send_message("ダウンロードを開始します。")

        session.awaiting_selection = False
        selection_summary = (
            f"{session.search_header or '検索結果'}\n"
            f"選択: {result.title} / {result.artist}"
        )
        if session.search_type == "album":
            track_count = getattr(result, "track_count", None)
            if track_count:
                selection_summary += f"\n収録曲数: {track_count}"
        await self._start_download(
            session=session,
            url=result.view_url,
            summary=selection_summary,
        )

    def _track_task(self, coro: Awaitable[Any]) -> None:
        task = asyncio.create_task(coro)
        self.active_tasks.add(task)
        task.add_done_callback(self.active_tasks.discard)

    async def _handle_search_flow(
        self,
        *,
        session: DownloadSession,
        query: str,
        country: str | None,
        search_type: str,
    ) -> None:
        search_country = (country or self.settings.default_country).upper()
        try:
            if search_type == "album":
                results = await self.itunes_client.search_albums(
                    query,
                    country=search_country,
                    limit=self.settings.search_limit,
                )
            else:
                results = await self.itunes_client.search_tracks(
                    query,
                    country=search_country,
                    limit=self.settings.search_limit,
                )
        except ItunesSearchError as exc:
            await self._edit_status_message(
                session,
                text=f"エラー: {exc}",
                view=None,
            )
            self.sessions.pop(session.request_id, None)
            return

        if session.request_id not in self.sessions:
            return

        if session.cancel_event.is_set():
            await self._edit_status_message(
                session,
                text="キャンセルしました。",
                view=None,
            )
            self.sessions.pop(session.request_id, None)
            return

        if not results:
            await self._edit_status_message(
                session,
                text="検索結果が見つかりませんでした。",
                view=None,
            )
            self.sessions.pop(session.request_id, None)
            return

        session.results = results
        session.awaiting_selection = True
        session.search_type = search_type
        session.search_header = f'検索キーワード: "{query}" ({search_country})'

        formatted = ItunesSearchClient.format_results(
            results,
            kind="album" if search_type == "album" else "track",
        )
        summary = (
            f"{session.search_header}\n"
            f"候補:\n{formatted}\n"
            "ボタンからダウンロード対象を選んでください。"
        )
        view = self._build_selection_view(session)
        await self._edit_status_message(
            session,
            text=summary,
            view=view,
        )

    async def _start_download(
        self,
        *,
        session: DownloadSession,
        url: str,
        summary: str,
    ) -> None:
        session.cancel_event = asyncio.Event()
        session.downloading = True
        session.download_completed = 0
        session.download_total = 0
        message_text = f"{summary}\nダウンロードを開始します…"
        view = self._build_view(
            request_id=session.request_id,
            include_cancel=True,
        )
        await self._edit_status_message(
            session,
            text=message_text,
            view=view,
        )
        self._track_task(
            self._perform_download(
                session=session,
                url=url,
                summary=summary,
            )
        )

    async def _perform_download(
        self,
        *,
        session: DownloadSession,
        url: str,
        summary: str,
    ) -> None:
        try:
            if session.cancel_event.is_set():
                raise asyncio.CancelledError()

            async def queue_callback(total_count: int) -> None:
                session.download_total = total_count
                session.download_completed = min(
                    session.download_completed, total_count
                )
                await self._update_download_status(
                    session=session,
                    summary=summary,
                )

            async def progress_callback(
                download_item: DownloadItem,
                completed_count: int,
                total_count: int,
            ) -> None:
                session.download_completed = completed_count
                session.download_total = total_count
                await self._update_download_status(
                    session=session,
                    summary=summary,
                )
                await self._announce_download(
                    download_item=download_item,
                    session=session,
                )

            async with self.download_semaphore:
                completed = await self.gamdl_service.download_url(
                    url,
                    progress_callback=progress_callback,
                    queue_callback=queue_callback,
                    cancel_event=session.cancel_event,
                )

            final_text = (
                f"{summary}\nキャンセルが完了しました。"
                if session.cancel_event.is_set()
                else f"{summary}\nダウンロード完了: {len(completed)}件"
            )

            await self._edit_status_message(
                session,
                text=final_text,
                view=None,
            )
        except asyncio.CancelledError:
            await self._edit_status_message(
                session,
                text=f"{summary}\nキャンセル処理を完了しました。",
                view=None,
            )
        except GamdlServiceError as exc:
            await self._edit_status_message(
                session,
                text=f"{summary}\nエラー: {exc}",
                view=None,
            )
        except Exception as exc:  # pragma: no cover - guard rail
            logger.exception("Unexpected error while processing download")
            await self._edit_status_message(
                session,
                text=f"{summary}\n予期しないエラーが発生しました: {exc}",
                view=None,
            )
        finally:
            session.downloading = False
            self.sessions.pop(session.request_id, None)

    async def _update_download_status(
        self,
        *,
        session: DownloadSession,
        summary: str,
    ) -> None:
        if session.cancel_event.is_set():
            return

        total = session.download_total
        if total <= 0:
            return

        text = f"{summary}\nダウンロード中…({session.download_completed}/{total})"
        view = self._build_view(
            request_id=session.request_id,
            include_cancel=True,
        )
        await self._edit_status_message(
            session,
            text=text,
            view=view,
        )

    async def _announce_download(
        self,
        *,
        download_item: DownloadItem,
        session: DownloadSession,
    ) -> None:
        final_path, lrc_path = self._prepare_flat_file(download_item)
        tags = download_item.media_tags
        title = getattr(tags, "title", None) if tags else None
        artist = getattr(tags, "artist", None) if tags else None
        description = f"{title or final_path.stem} / {artist or 'Unknown Artist'}"

        try:
            file_size = final_path.stat().st_size
        except FileNotFoundError:
            await session.message.channel.send(
                f"{description}\nファイルを見つけられませんでした: {final_path}",
                allowed_mentions=self.allowed_mentions,
            )
            return

        url = self._build_file_url(final_path)
        if not url:
            await session.message.channel.send(
                f"{description}\nファイルURLを生成できませんでした。パス: {final_path}",
                allowed_mentions=self.allowed_mentions,
            )
            return

        size_mb = file_size / (1024 * 1024)
        lines = [
            f"{description}",
            f"サイズ: {size_mb:.2f}MB",
            f"**ダウンロードリンク:** [m4aリンク]({url})",
        ]
        if lrc_path:
            lrc_url = self._build_file_url(lrc_path)
            if lrc_url:
                lines.append(f"**歌詞(LRC):** [lrcリンク]({lrc_url})")

        await session.message.channel.send("\n".join(lines), allowed_mentions=self.allowed_mentions)

    def _build_file_url(self, file_path: Path) -> str | None:
        base = self.settings.public_base_url
        if not base and self.file_server:
            base = self.file_server.base_url
        if not base:
            return None
        try:
            relative = file_path.relative_to(self.settings.output_dir)
        except ValueError:
            relative = file_path.name
        path_str = "/".join(relative.parts) if isinstance(relative, Path) else str(relative)
        encoded = quote(path_str, safe="/")
        return f"{base.rstrip('/')}/{encoded}"

    def _prepare_flat_file(self, download_item: DownloadItem) -> tuple[Path, Path | None]:
        original_path = Path(download_item.final_path)
        if not original_path.exists():
            return original_path, None

        output_dir = self.settings.output_dir
        output_dir.mkdir(parents=True, exist_ok=True)

        target_dir = self._generate_unique_dir()
        base_name = self._compose_filename(download_item, fallback_stem=original_path.stem)
        new_path = target_dir / f"{base_name}{original_path.suffix or ''}"

        try:
            original_path.replace(new_path)
        except FileNotFoundError:
            return original_path, None

        download_item.final_path = str(new_path)
        lrc_path = self._handle_lyrics_files(download_item, original_path, new_path)
        self._cleanup_directory_tree(original_path.parent)
        return new_path, lrc_path

    def _generate_unique_dir(self) -> Path:
        while True:
            candidate = self.settings.output_dir / uuid.uuid4().hex
            try:
                candidate.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            return candidate

    def _compose_filename(self, download_item: DownloadItem, *, fallback_stem: str) -> str:
        tags = download_item.media_tags
        title = getattr(tags, "title", None) if tags else None
        album = getattr(tags, "album", None) if tags else None
        raw = f"{album or 'Unknown Album'} - {title or fallback_stem}"
        return self._safe_filename(raw)

    def _safe_filename(self, name: str, *, max_length: int = 120) -> str:
        cleaned = re.sub(r"[\\/:*?\"<>|]", "_", name).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if not cleaned:
            return "file"
        if len(cleaned) > max_length:
            cleaned = cleaned[:max_length].rstrip()
        return cleaned

    def _handle_lyrics_files(
        self,
        download_item: DownloadItem,
        original_path: Path,
        new_path: Path,
    ) -> Path | None:
        candidates: set[Path] = set()
        synced_path = getattr(download_item, "synced_lyrics_path", None)
        if synced_path:
            candidates.add(Path(synced_path))
        candidates.add(original_path.with_suffix(".lrc"))
        candidates.add(new_path.with_suffix(".lrc"))

        if self.settings.disable_synced_lyrics:
            for candidate in candidates:
                try:
                    candidate.unlink()
                except FileNotFoundError:
                    continue
                except OSError:
                    continue
            return None

        target = new_path.with_suffix(".lrc")
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                candidate.replace(target)
                download_item.synced_lyrics_path = str(target)
                return target
            except OSError:
                continue
        return None

    def _cleanup_directory_tree(self, start: Path) -> None:
        try:
            output_dir = self.settings.output_dir.resolve()
            current = start.resolve()
        except FileNotFoundError:
            return

        while True:
            if current == output_dir:
                return
            try:
                Path(current).rmdir()
            except OSError:
                return
            current = current.parent.resolve()

    async def _cleanup_loop(self) -> None:
        interval = max(self.settings.file_cleanup_interval_minutes, 1)
        while True:
            await asyncio.sleep(interval * 60)
            await self._cleanup_once()

    async def _cleanup_once(self) -> None:
        retention_seconds = max(self.settings.file_retention_days, 1) * 86400
        now = asyncio.get_event_loop().time()
        removed = 0
        for entry in self.settings.output_dir.rglob("*"):
            if not entry.is_file():
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if now - mtime < retention_seconds:
                continue
            try:
                entry.unlink()
                removed += 1
            except OSError as exc:
                logger.warning("Failed to delete expired file %s: %s", entry, exc)
        # remove empty uuid directories
        for entry in sorted(self.settings.output_dir.glob("*"), key=lambda p: len(p.parts), reverse=True):
            if entry == self.settings.output_dir or not entry.is_dir():
                continue
            try:
                entry.rmdir()
            except OSError:
                continue
        if removed:
            logger.info("Expired files cleaned up: %d", removed)

    async def _edit_status_message(
        self,
        session: DownloadSession,
        *,
        text: str,
        view: discord.ui.View | None,
    ) -> None:
        try:
            await session.message.edit(
                content=text,
                view=view,
                allowed_mentions=self.allowed_mentions,
            )
        except discord.HTTPException as exc:
            logger.debug(
                "Failed to edit status message (%s): %s",
                session.message.id,
                exc,
            )

    def _build_selection_view(
        self,
        session: DownloadSession,
    ) -> discord.ui.View | None:
        if not session.results:
            return self._build_view(
                request_id=session.request_id,
                include_cancel=True,
            )

        labels: list[tuple[int, str]] = []
        for idx, result in enumerate(session.results):
            label = self._short_label(
                result.title,
                result.artist,
                kind=session.search_type,
            )
            labels.append((idx, f"{idx + 1}. {label}"))

        return self._build_view(
            request_id=session.request_id,
            selection_options=labels,
            include_cancel=True,
        )

    def _short_label(
        self,
        title: str,
        artist: str,
        *,
        limit: int = 40,
        kind: str = "track",
    ) -> str:
        prefix = "[ALBUM] " if kind == "album" else ""
        label = f"{prefix}{title} / {artist}"
        if len(label) <= limit:
            return label
        return label[: limit - 1] + "…"

    def _build_view(
        self,
        *,
        request_id: str,
        selection_options: list[tuple[int, str]] | None = None,
        include_cancel: bool,
    ) -> discord.ui.View | None:
        if not selection_options and not include_cancel:
            return None
        return DownloadView(
            bot=self,
            session_id=request_id,
            selection_options=selection_options,
            include_cancel=include_cancel,
        )

    def _tokenize_text(self, text: str) -> list[str]:
        cleaned = text.replace("\n", " ").strip()
        if not cleaned:
            return []
        try:
            return shlex.split(cleaned)
        except ValueError:
            return cleaned.split()

    def _parse_arguments(
        self,
        args: Sequence[str] | None,
    ) -> tuple[str | None, str | None, str | None, str, str | None]:
        if not args:
            return (
                None,
                None,
                None,
                "track",
                "検索キーワードかApple MusicのURLを指定してください。",
            )

        country: str | None = None
        url: str | None = None
        terms: list[str] = []
        search_type = "track"

        for token in args:
            lowered = token.lower()
            if lowered.startswith("country="):
                country = token.split("=", 1)[1]
                continue
            if lowered.startswith("url="):
                url = token.split("=", 1)[1]
                continue
            if token.startswith("https://music.apple.com"):
                url = token
                continue
            terms.append(token)

        query = " ".join(terms).strip() if terms else None

        if query and url:
            return (
                None,
                None,
                None,
                "track",
                "検索キーワードとURLはどちらか一方のみ指定してください。",
            )
        if not query and not url:
            return (
                None,
                None,
                None,
                "track",
                "検索キーワードかApple MusicのURLを指定してください。",
            )

        return query, url, country, search_type, None


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = BotSettings.from_env()
    bot = DownloadBot(settings)
    bot.run()


if __name__ == "__main__":
    main()
