# Repository Guidelines

## Project Structure & Module Organization
- `amnloader_telegrambot/` contains all runtime code: `bot.py` hosts Telegram command/update handling, `gamdl_service.py` wraps `gamdl`, `itunes_search.py` isolates HTTPX-based lookups, and `config.py` resolves environment variables. `__main__.py` allows `python -m amnloader_telegrambot` execution.
- `gamdl/` is the upstream downloader source; keep your virtual environment inside this folder (see README) to avoid polluting the repo root.
- `downloads/`, `tmp/`, and `cookies.txt` are runtime artifacts; never commit their contents. Use the provided paths when testing upload/cleanup flows.

## Build, Test, and Development Commands
```bash
cd /path/to/AM-nloader
uv venv -p 3.13
source .venv/bin/activate
uv pip install -r amnloader_telegrambot/requirements.txt
python -m amnloader_telegrambot  # starts the bot locally
pytest -q  # run tests once you add them under tests/
```
Use `.env` or export variables before launching so `BotSettings` can resolve Telegram and Apple Music credentials.

## Coding Style & Naming Conventions
- Target Python 3.10+, 4-space indentation, and type hints. Mirror the existing async patterns in `bot.py` (e.g., `async def download_command`).
- Use `snake_case` for functions and `CamelCase` for dataclasses such as `DownloadSession`.
- Prefer `logging.getLogger(__name__)` instead of prints, and keep i18n-ready strings in Japanese where the bot already speaks Japanese.

## Testing Guidelines
- Add `pytest` suites under `tests/` with filenames like `test_download_flow.py` and functions named `test_*`.
- Stub network calls with `pytest-asyncio` and `respx` (httpx mock) where possible; the bot’s handlers should be tested without hitting Telegram or Apple Music.
- Before pushing, run `pytest -q` and, if you add CLI utilities, consider lightweight smoke tests such as `python -m amnloader_telegrambot --help`.

## Commit & Pull Request Guidelines
- Follow the conventional commit style already used here: `<type>(<scope>): <imperative>`, e.g., `feat(bot): add album search keyboard`. Approved types include `feat`, `fix`, `chore`, `refactor`, and `perf`.
- Each PR should describe the user workflow affected, list environment variables or files touched (`cookies.txt`, `downloads/`, etc.), and attach logs or Telegram screenshots when UI behavior changes.
- Reference related issues, keep diffs focused, and ensure `git status` is clean (no `downloads/` artifacts) before requesting review.

## Security & Configuration Tips
- Never commit real `cookies.txt`, `.env`, or Telegram tokens. Use sample values or redact secrets in logs.
- Apple Music cookies expire; document how you refreshed them in PR descriptions so operators can reproduce the setup.
- When sharing test steps, prefer placeholder chat IDs and Apple Music URLs to avoid leaking personal data.
