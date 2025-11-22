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
    discord_token: str
    cookies_path: Path
    output_dir: Path
    temp_dir: Path
    default_country: str
    search_limit: int
    max_concurrent_downloads: int
    enable_message_content: bool
    language: str
    overwrite_existing: bool
    album_folder_template: str
    compilation_folder_template: str
    no_album_folder_template: str
    disable_synced_lyrics: bool
    enable_file_server: bool
    file_host: str
    file_port: int
    file_url_prefix: str
    public_base_url: str | None
    file_retention_days: int
    file_cleanup_interval_minutes: int

    @classmethod
    def from_env(cls) -> "BotSettings":
        token = os.getenv("DISCORD_BOT_TOKEN")
        if not token:
            raise ValueError(
                "Set DISCORD_BOT_TOKEN with your Discord bot token."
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
        enable_message_content = _env_bool("DISCORD_ENABLE_MESSAGE_CONTENT", True)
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

        enable_file_server = _env_bool("FILE_SERVER_ENABLED", True)
        file_host = os.getenv("FILE_SERVER_HOST", "0.0.0.0")
        file_port = _env_int("FILE_SERVER_PORT", 8080)
        file_url_prefix = os.getenv("FILE_URL_PREFIX", "/files")
        public_base_url = os.getenv("FILE_PUBLIC_BASE_URL")
        file_retention_days = _env_int("FILE_RETENTION_DAYS", 2)
        file_cleanup_interval_minutes = _env_int(
            "FILE_CLEANUP_INTERVAL_MINUTES",
            60,
        )

        output_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)

        return cls(
            discord_token=token,
            cookies_path=cookies_path,
            output_dir=output_dir,
            temp_dir=temp_dir,
            default_country=default_country,
            search_limit=search_limit,
            max_concurrent_downloads=max_concurrent_downloads,
            enable_message_content=enable_message_content,
            language=language,
            overwrite_existing=overwrite_existing,
            album_folder_template=album_folder_template,
            compilation_folder_template=compilation_folder_template,
            no_album_folder_template=no_album_folder_template,
            disable_synced_lyrics=disable_synced_lyrics,
            enable_file_server=enable_file_server,
            file_host=file_host,
            file_port=file_port,
            file_url_prefix=file_url_prefix,
            public_base_url=public_base_url,
            file_retention_days=file_retention_days,
            file_cleanup_interval_minutes=file_cleanup_interval_minutes,
        )
