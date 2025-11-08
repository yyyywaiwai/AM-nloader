from __future__ import annotations

import asyncio
import logging
import secrets
import shlex
import uuid
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Awaitable, Sequence

import httpx
from gamdl.downloader.types import DownloadItem
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.constants import ChatAction
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import BotSettings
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
    chat_id: int
    message_id: int
    cancel_event: asyncio.Event
    results: list[ItunesTrackResult | ItunesAlbumResult] | None = None
    awaiting_selection: bool = False
    downloading: bool = False
    search_header: str | None = None
    selected_artwork_url: str | None = None
    artwork_thumb_cache: bytes | None = None
    artwork_thumb_url: str | None = None
    search_type: str = "track"
    download_total: int = 0
    download_completed: int = 0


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
        self.application = (
            Application.builder()
            .token(settings.telegram_token)
            .post_shutdown(self._on_shutdown)
            .build()
        )
        self.application.add_handler(CommandHandler("start", self.start_command))
        self.application.add_handler(
            CommandHandler(["download", "dl"], self.download_command)
        )
        self.application.add_handler(
            MessageHandler(
                filters.TEXT & (~filters.COMMAND),
                self.freeform_message,
            )
        )
        self.application.add_handler(
            CallbackQueryHandler(self.cancel_callback, pattern=r"^cancel:")
        )
        self.application.add_handler(
            CallbackQueryHandler(self.selection_callback, pattern=r"^select:")
        )

    def run(self) -> None:
        self.application.run_polling(allowed_updates=Update.ALL_TYPES)

    async def start_command(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        message = update.effective_message
        if not message:
            return
        await message.reply_text(
            "Apple Music から音源をダウンロードしてこのチャットへ投稿します。\n"
            "使い方:\n"
            "- /download https://music.apple.com/... でURLを直接ダウンロード\n"
            "- /download country=JP キーワード で検索→候補を選択してダウンロード\n"
            "- クエリやURLだけ送っても同じ操作が可能です\n"
            "URLとキーワードは同時指定できません。"
        )

    async def download_command(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        args = context.args or []
        await self._handle_download_request(
            update=update,
            context=context,
            args=args,
        )

    async def freeform_message(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        message = update.effective_message
        if not message or not message.text or message.text.startswith("/"):
            return

        text = message.text.strip()
        if not text:
            return

        args = self._tokenize_text(text)
        if not args:
            return

        await self._handle_download_request(
            update=update,
            context=context,
            args=args,
        )

    async def _handle_download_request(
        self,
        *,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        args: list[str],
    ) -> None:
        chat = update.effective_chat
        user = update.effective_user
        message = update.effective_message
        if not (chat and user and message):
            return

        query, url, country, search_type, error = self._parse_arguments(args)
        if error:
            await message.reply_text(error)
            return

        await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)

        request_id = secrets.token_urlsafe(8)
        cancel_event = asyncio.Event()
        keyboard = self._build_keyboard(request_id=request_id, include_cancel=True)
        status_message = await message.reply_text(
            "リクエストを受け付けました。準備中…",
            reply_markup=keyboard,
        )

        session = DownloadSession(
            request_id=request_id,
            user_id=user.id,
            chat_id=chat.id,
            message_id=status_message.message_id,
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
                bot=context.bot,
            )
            return

        assert query is not None  # already validated when url is None
        self._track_task(
            self._handle_search_flow(
                session=session,
                query=query,
                country=country,
                search_type=search_type,
                bot=context.bot,
            )
        )

    async def cancel_callback(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        query = update.callback_query
        if not query or not query.data:
            return

        request_id = query.data.split(":", 1)[1]
        session = self.sessions.get(request_id)
        if not session:
            await query.answer("このリクエストは見つかりません。", show_alert=True)
            return

        if not query.from_user or query.from_user.id != session.user_id:
            await query.answer(
                "このリクエストを操作できるのは実行者のみです。",
                show_alert=True,
            )
            return

        if session.downloading:
            if session.cancel_event.is_set():
                await query.answer("すでにキャンセル処理中です。", show_alert=False)
                return
            session.cancel_event.set()
            await query.answer("キャンセルしています…", show_alert=False)
            await self._edit_status_message(
                session,
                bot=context.bot,
                text="キャンセル処理中…",
                reply_markup=None,
            )
            return

        await query.answer("キャンセルしました。", show_alert=False)
        self.sessions.pop(session.request_id, None)
        await self._edit_status_message(
            session,
            bot=context.bot,
            text="キャンセルしました。",
            reply_markup=None,
        )

    async def selection_callback(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        query = update.callback_query
        if not query or not query.data:
            return

        try:
            _, request_id, index_str = query.data.split(":", 2)
        except ValueError:
            return

        session = self.sessions.get(request_id)
        if not session:
            await query.answer("このリクエストは見つかりません。", show_alert=True)
            return

        if not query.from_user or query.from_user.id != session.user_id:
            await query.answer(
                "このリクエストを操作できるのは実行者のみです。",
                show_alert=True,
            )
            return

        if not session.awaiting_selection or not session.results:
            await query.answer("現在選択できません。", show_alert=True)
            return

        try:
            index = int(index_str)
            result = session.results[index]
        except (ValueError, IndexError):
            await query.answer("選択肢が無効です。", show_alert=True)
            return

        session.awaiting_selection = False
        session.selected_artwork_url = getattr(result, "artwork_url", None)
        session.artwork_thumb_cache = None
        session.artwork_thumb_url = None
        selection_summary = (
            f"{session.search_header or '検索結果'}\n"
            f"選択: {result.title} / {result.artist}"
        )
        if session.search_type == "album":
            track_count = getattr(result, "track_count", None)
            if track_count:
                selection_summary += f"\n収録曲数: {track_count}"
        await query.answer("ダウンロードを開始します。", show_alert=False)
        await self._start_download(
            session=session,
            url=result.view_url,
            summary=selection_summary,
            bot=context.bot,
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
        bot,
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
                bot=bot,
                text=f"エラー: {exc}",
                reply_markup=None,
            )
            self.sessions.pop(session.request_id, None)
            return

        if session.request_id not in self.sessions:
            return

        if session.cancel_event.is_set():
            await self._edit_status_message(
                session,
                bot=bot,
                text="キャンセルしました。",
                reply_markup=None,
            )
            self.sessions.pop(session.request_id, None)
            return

        if not results:
            await self._edit_status_message(
                session,
                bot=bot,
                text="検索結果が見つかりませんでした。",
                reply_markup=None,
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
            "下のボタンからダウンロード対象を選んでください。"
        )
        keyboard = self._build_selection_keyboard(session)
        await self._edit_status_message(
            session,
            bot=bot,
            text=summary,
            reply_markup=keyboard,
        )

    async def _start_download(
        self,
        *,
        session: DownloadSession,
        url: str,
        summary: str,
        bot,
    ) -> None:
        session.cancel_event = asyncio.Event()
        session.downloading = True
        session.download_completed = 0
        session.download_total = 0
        message_text = f"{summary}\nダウンロードを開始します…"
        keyboard = self._build_keyboard(
            request_id=session.request_id,
            include_cancel=True,
        )
        await self._edit_status_message(
            session,
            bot=bot,
            text=message_text,
            reply_markup=keyboard,
        )
        self._track_task(
            self._perform_download(
                session=session,
                url=url,
                summary=summary,
                bot=bot,
            )
        )

    async def _perform_download(
        self,
        *,
        session: DownloadSession,
        url: str,
        summary: str,
        bot,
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
                    bot=bot,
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
                    bot=bot,
                    summary=summary,
                )
                await self._handle_progress(
                    bot=bot,
                    chat_id=session.chat_id,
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

            if session.cancel_event.is_set():
                final_text = f"{summary}\nキャンセルが完了しました。"
            else:
                final_text = f"{summary}\nダウンロード完了: {len(completed)}件"

            await self._edit_status_message(
                session,
                bot=bot,
                text=final_text,
                reply_markup=None,
            )
        except asyncio.CancelledError:
            await self._edit_status_message(
                session,
                bot=bot,
                text=f"{summary}\nキャンセル処理を完了しました。",
                reply_markup=None,
            )
        except GamdlServiceError as exc:
            await self._edit_status_message(
                session,
                bot=bot,
                text=f"{summary}\nエラー: {exc}",
                reply_markup=None,
            )
        except Exception as exc:  # pragma: no cover - guard rail
            logger.exception("Unexpected error while processing download")
            await self._edit_status_message(
                session,
                bot=bot,
                text=f"{summary}\n予期しないエラーが発生しました: {exc}",
                reply_markup=None,
            )
        finally:
            session.downloading = False
            self.sessions.pop(session.request_id, None)

    async def _update_download_status(
        self,
        *,
        session: DownloadSession,
        bot,
        summary: str,
    ) -> None:
        if session.cancel_event.is_set():
            return

        total = session.download_total
        if total <= 0:
            return

        text = f"{summary}\nダウンロード中…({session.download_completed}/{total})"
        keyboard = self._build_keyboard(
            request_id=session.request_id,
            include_cancel=True,
        )
        await self._edit_status_message(
            session,
            bot=bot,
            text=text,
            reply_markup=keyboard,
        )

    async def _handle_progress(
        self,
        *,
        bot,
        chat_id: int,
        download_item: DownloadItem,
        session: DownloadSession,
    ) -> None:
        final_path = self._prepare_flat_file(download_item)
        tags = download_item.media_tags
        title = getattr(tags, "title", None) if tags else None
        artist = getattr(tags, "artist", None) if tags else None
        description = f"{title or final_path.stem} / {artist or 'Unknown Artist'}"

        try:
            file_size = final_path.stat().st_size
        except FileNotFoundError:
            await bot.send_message(
                chat_id=chat_id,
                text=f"{description}\nファイルを見つけられませんでした: {final_path}",
            )
            return

        if file_size > self.settings.max_upload_bytes:
            size_mb = file_size / (1024 * 1024)
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"{description}\n"
                    f"ファイルサイズ {size_mb:.2f}MB のためTelegramにアップロードできません。"
                    f" ローカルパス: {final_path}"
                ),
            )
            return

        audio_suffixes = {".m4a", ".mp3", ".aac", ".alac", ".flac", ".wav", ".ogg"}
        thumb_bytes = await self._get_artwork_thumbnail(session, download_item)

        uploaded = False
        if final_path.suffix.lower() in audio_suffixes:
            uploaded = await self._send_audio_with_thumb(
                bot=bot,
                chat_id=chat_id,
                file_path=final_path,
                description=description,
                tags=tags,
                thumb_bytes=thumb_bytes,
            )
        else:
            uploaded = await self._send_document_fallback(
                bot=bot,
                chat_id=chat_id,
                file_path=final_path,
                description=description,
            )

        if uploaded:
            try:
                final_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning("Failed to remove %s: %s", final_path, exc)

    async def _send_audio_with_thumb(
        self,
        *,
        bot,
        chat_id: int,
        file_path: Path,
        description: str,
        tags,
        thumb_bytes: bytes | None,
    ) -> bool:
        kwargs = {}
        if tags:
            if getattr(tags, "artist", None):
                kwargs["performer"] = tags.artist
            if getattr(tags, "title", None):
                kwargs["title"] = tags.title

        thumb_file = None
        if thumb_bytes:
            thumb_file = InputFile(BytesIO(thumb_bytes), filename="artwork.jpg")

        try:
            with file_path.open("rb") as audio_fp:
                await bot.send_audio(
                    chat_id=chat_id,
                    audio=InputFile(audio_fp, filename=file_path.name),
                    caption=description,
                    thumbnail=thumb_file,
                    **kwargs,
                )
            return True
        except TelegramError as exc:
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"{description}\n"
                    f"Telegramへのアップロードに失敗しました ({exc}). "
                    f"パス: {file_path}"
                ),
            )
            return False

    async def _send_document_fallback(
        self,
        *,
        bot,
        chat_id: int,
        file_path: Path,
        description: str,
    ) -> bool:
        try:
            with file_path.open("rb") as fp:
                await bot.send_document(
                    chat_id=chat_id,
                    document=fp,
                    filename=file_path.name,
                    caption=description,
                )
            return True
        except TelegramError as exc:
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"{description}\n"
                    f"Telegramへのアップロードに失敗しました ({exc}). "
                    f"パス: {file_path}"
                ),
            )
            return False

    async def _get_artwork_thumbnail(
        self,
        session: DownloadSession,
        download_item: DownloadItem,
    ) -> bytes | None:
        url = session.selected_artwork_url or self._derive_cover_url(download_item)
        if not url:
            return None

        if (
            session.artwork_thumb_cache
            and session.artwork_thumb_url == url
        ):
            return session.artwork_thumb_cache

        data = await self._fetch_artwork_bytes(url)
        if data:
            session.artwork_thumb_cache = data
            session.artwork_thumb_url = url
        return data

    def _derive_cover_url(self, download_item: DownloadItem) -> str | None:
        template = getattr(download_item, "cover_url_template", None)
        if template:
            return template

        metadata = getattr(download_item, "media_metadata", None) or {}
        artwork = metadata.get("artwork") if isinstance(metadata, dict) else None
        if isinstance(artwork, dict):
            return artwork.get("url") or artwork.get("url_template")
        return None

    async def _fetch_artwork_bytes(self, url: str) -> bytes | None:
        best_data: bytes | None = None
        async with httpx.AsyncClient(timeout=10) as client:
            for size in (800, 600, 400, 300, 200):
                prepared = self._prepare_artwork_url(url, size)
                try:
                    response = await client.get(prepared)
                    response.raise_for_status()
                except httpx.HTTPError:
                    continue

                data = response.content
                if len(data) <= 200_000:
                    return data
                if best_data is None:
                    best_data = data

        return best_data if best_data and len(best_data) <= 200_000 else None

    @staticmethod
    def _prepare_artwork_url(url: str, size: int) -> str:
        prepared = url
        replacements = {
            "{w}": str(size),
            "{h}": str(size),
            "{c}": "bb",
            "{f}": "jpg",
        }
        for token, value in replacements.items():
            prepared = prepared.replace(token, value)

        pattern = r"/(\d+)x(\d+)(bb[a-zA-Z0-9\-]*)?/"
        if re.search(pattern, prepared):
            prepared = re.sub(
                pattern,
                lambda match: f"/{size}x{size}{match.group(3) or ''}/",
                prepared,
                count=1,
            )
        return prepared

    def _prepare_flat_file(self, download_item: DownloadItem) -> Path:
        original_path = Path(download_item.final_path)
        if not original_path.exists():
            return original_path

        output_dir = self.settings.output_dir
        output_dir.mkdir(parents=True, exist_ok=True)

        new_path = self._generate_unique_path(original_path.suffix)

        try:
            original_path.replace(new_path)
        except FileNotFoundError:
            return original_path

        download_item.final_path = str(new_path)
        self._remove_lyrics_files(download_item, original_path, new_path)
        self._cleanup_directory_tree(original_path.parent)
        return new_path

    def _generate_unique_path(self, suffix: str) -> Path:
        suffix = suffix or ""
        while True:
            candidate = self.settings.output_dir / f"{uuid.uuid4().hex}{suffix}"
            if not candidate.exists():
                return candidate

    def _remove_lyrics_files(
        self,
        download_item: DownloadItem,
        original_path: Path,
        new_path: Path,
    ) -> None:
        candidates: set[Path] = set()
        synced_path = getattr(download_item, "synced_lyrics_path", None)
        if synced_path:
            candidates.add(Path(synced_path))
        candidates.add(original_path.with_suffix(".lrc"))
        candidates.add(new_path.with_suffix(".lrc"))

        for candidate in candidates:
            try:
                candidate.unlink()
            except FileNotFoundError:
                continue
            except OSError:
                continue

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

    async def _edit_status_message(
        self,
        session: DownloadSession,
        *,
        bot,
        text: str,
        reply_markup: InlineKeyboardMarkup | None,
    ) -> None:
        try:
            await bot.edit_message_text(
                chat_id=session.chat_id,
                message_id=session.message_id,
                text=text,
                reply_markup=reply_markup,
            )
        except TelegramError as exc:
            logger.debug(
                "Failed to edit status message (%s): %s", session.message_id, exc
            )

    def _build_selection_keyboard(
        self,
        session: DownloadSession,
    ) -> InlineKeyboardMarkup | None:
        if not session.results:
            return self._build_keyboard(
                request_id=session.request_id,
                include_cancel=True,
            )

        buttons = [
            InlineKeyboardButton(
                text=(
                    f"{idx + 1}. "
                    f"{self._short_label(result.title, result.artist, kind=session.search_type)}"
                ),
                callback_data=f"select:{session.request_id}:{idx}",
            )
            for idx, result in enumerate(session.results)
        ]
        return self._build_keyboard(
            request_id=session.request_id,
            selection_buttons=buttons,
            include_cancel=True,
        )

    @staticmethod
    def _short_label(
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

    def _build_keyboard(
        self,
        *,
        request_id: str,
        selection_buttons: list[InlineKeyboardButton] | None = None,
        include_cancel: bool,
    ) -> InlineKeyboardMarkup | None:
        rows: list[list[InlineKeyboardButton]] = []
        if selection_buttons:
            for button in selection_buttons:
                rows.append([button])
        if include_cancel:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="キャンセル",
                        callback_data=f"cancel:{request_id}",
                    )
                ]
            )
        if not rows:
            return None
        return InlineKeyboardMarkup(rows)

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
            if lowered.startswith("type=") or lowered.startswith("kind="):
                value = token.split("=", 1)[1].lower()
                if value in {"album", "track", "song"}:
                    search_type = "album" if value == "album" else "track"
                continue
            if lowered == "album":
                search_type = "album"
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

    async def _on_shutdown(self, _: Application) -> None:
        for task in list(self.active_tasks):
            task.cancel()
        if self.active_tasks:
            await asyncio.gather(*self.active_tasks, return_exceptions=True)
        await self.gamdl_service.close()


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
