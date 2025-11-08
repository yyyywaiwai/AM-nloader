from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_env_file(path: Path) -> None:
    """Populate os.environ with key/value pairs from a .env style file."""
    resolved = path.resolve()
    if not resolved.is_file():
        return

    with resolved.open("r", encoding="utf-8") as fp:
        for raw_line in fp:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue

            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()

            if not key:
                continue

            # Strip matching quotes so quoted values behave like unquoted ones.
            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in {"'", '"'}
            ):
                value = value[1:-1]

            os.environ.setdefault(key, value)


for candidate in (
    Path.cwd() / ".env",
    Path(__file__).with_name(".env"),
):
    _load_env_file(candidate)


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer.") from exc


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.lower() in {"1", "true", "yes", "on"}


@dataclass(slots=True)
class BotSettings:
    telegram_token: str
    cookies_path: Path
    output_dir: Path
    temp_dir: Path
    default_country: str
    search_limit: int
    max_concurrent_downloads: int
    max_upload_bytes: int
    language: str
    overwrite_existing: bool
    album_folder_template: str
    compilation_folder_template: str
    no_album_folder_template: str
    disable_synced_lyrics: bool

    @classmethod
    def from_env(cls) -> "BotSettings":
        token = os.getenv("TELEGRAM_BOT_TOKEN")
        if not token:
            raise ValueError(
                "Set TELEGRAM_BOT_TOKEN with your Telegram bot token."
            )

        cookies_path = Path(
            os.getenv("GAMDL_COOKIES_PATH", "./cookies.txt")
        ).expanduser()
        output_dir = Path(
            os.getenv("GAMDL_OUTPUT_DIR", "./downloads")
        ).expanduser()
        temp_dir = Path(os.getenv("GAMDL_TEMP_DIR", "./tmp")).expanduser()

        default_country = os.getenv("ITUNES_DEFAULT_COUNTRY", "US").upper()
        search_limit = _env_int("ITUNES_SEARCH_LIMIT", 5)
        max_concurrent_downloads = _env_int("GAMDL_MAX_CONCURRENT", 1)
        upload_limit_mb = _env_int("TELEGRAM_UPLOAD_LIMIT_MB", 45)
        language = os.getenv("APPLE_MUSIC_LANGUAGE", "en-US")
        overwrite_existing = _env_bool("GAMDL_OVERWRITE_EXISTING", False)
        album_folder_template = os.getenv("GAMDL_ALBUM_FOLDER_TEMPLATE", ".")
        compilation_folder_template = os.getenv(
            "GAMDL_COMPILATION_FOLDER_TEMPLATE",
            ".",
        )
        no_album_folder_template = os.getenv(
            "GAMDL_NO_ALBUM_FOLDER_TEMPLATE",
            ".",
        )
        disable_synced_lyrics = _env_bool("GAMDL_NO_SYNCED_LYRICS", True)

        output_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)

        return cls(
            telegram_token=token,
            cookies_path=cookies_path,
            output_dir=output_dir,
            temp_dir=temp_dir,
            default_country=default_country,
            search_limit=search_limit,
            max_concurrent_downloads=max_concurrent_downloads,
            max_upload_bytes=upload_limit_mb * 1024 * 1024,
            language=language,
            overwrite_existing=overwrite_existing,
            album_folder_template=album_folder_template,
            compilation_folder_template=compilation_folder_template,
            no_album_folder_template=no_album_folder_template,
            disable_synced_lyrics=disable_synced_lyrics,
        )
