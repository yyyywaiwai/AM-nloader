# Discord Apple Music Downloader Bot

`discord.py` と `gamdl` を組み合わせて Apple Music の音源をダウンロードし、自己ホストした URL を Discord に返すボットです。  \
モジュール名はそのまま `amnloader_telegrambot` ですが、挙動は Discord 向けに書き直されています。

## 前提条件

- Python 3.10+
- `gamdl` の README に記載されている外部バイナリ（FFmpeg, mp4decrypt など）
- Apple Music の `cookies.txt`（Netscape 形式）
- Discord Bot Token（[Developer Portal](https://discord.com/developers/applications) で取得し、Bot を有効化）
- ダウンロード済みファイルを配信するために開くポート（既定: `8080`）または外向きのリバースプロキシ

## セットアップ

```bash
cd /path/to/AM-nloader/gamdl
python -m venv .venv
source .venv/bin/activate
pip install -r amnloader_telegrambot/requirements.txt
```

環境変数を設定します。（必要に応じてシェルの rc や systemd へ記述してください）

| 変数名 | 説明 | 既定値 |
| --- | --- | --- |
| `DISCORD_BOT_TOKEN` | Discord ボットのトークン | **必須** |
| `DISCORD_ENABLE_MESSAGE_CONTENT` | Message Content Intent を使って通常メッセージにも反応するか | `true` |
| `GAMDL_COOKIES_PATH` | Apple Music `cookies.txt` のパス | `./cookies.txt` |
| `GAMDL_OUTPUT_DIR` | ダウンロード先 | `./downloads` |
| `GAMDL_TEMP_DIR` | 一時ファイルの保存先 | `./tmp` |
| `GAMDL_MAX_CONCURRENT` | 同時ダウンロード数 | `1` |
| `FILE_SERVER_ENABLED` | 組み込みの静的ファイルサーバーを起動するか | `true` |
| `FILE_SERVER_HOST` | ファイルサーバーのバインドホスト | `0.0.0.0` |
| `FILE_SERVER_PORT` | ファイルサーバーのポート | `8080` |
| `FILE_URL_PREFIX` | ファイル公開パスのプレフィックス | `/files` |
| `FILE_PUBLIC_BASE_URL` | 共有 URL に使うベース。リバースプロキシを挟む場合に指定 | `http://<host>:<port><prefix>` |
| `FILE_RETENTION_DAYS` | ダウンロードファイルを保持する日数 | `2` |
| `FILE_CLEANUP_INTERVAL_MINUTES` | 期限切れチェックの間隔（分） | `60` |
| `GAMDL_ALBUM_FOLDER_TEMPLATE` | アルバムフォルダのテンプレート (`.` でフラット化) | `.` |
| `GAMDL_COMPILATION_FOLDER_TEMPLATE` | コンピレーションフォルダテンプレート | `.` |
| `GAMDL_NO_ALBUM_FOLDER_TEMPLATE` | アルバム情報がない場合のフォルダテンプレート | `.` |
| `GAMDL_NO_SYNCED_LYRICS` | LRC などの同期歌詞を保存しない | `true` |
| `ITUNES_DEFAULT_COUNTRY` | iTunes Search API の国コード | `US` |
| `ITUNES_SEARCH_LIMIT` | 検索結果の最大件数 | `5` |
| `APPLE_MUSIC_LANGUAGE` | Apple Music API 言語 | `en-US` |
| `GAMDL_OVERWRITE_EXISTING` | 既存ファイルを上書きするか | `false` |

## 実行

```bash
python -m amnloader_telegrambot
```

Discord でボットを DM するかサーバーに招待し、以下のように使います。

- スラッシュコマンド `/download <クエリ or Apple Music URL>` で処理を開始（DM でもサーバーでも利用可）。
- `country=JP ocean eyes` のようにキーワードを渡すと iTunes Search API で候補を表示 → ボタンで選択してからダウンロード。
- `type=album country=JP REFLECTION` のように `type=album` を付けるとアルバム検索になり、選択したアルバム全体をダウンロード。
- DM では Apple Music の URL を含むメッセージにも反応します。サーバーではスラッシュコマンド経由を推奨しますが、Apple Music の URL を含む発言にも反応します。
- 進行メッセージには「キャンセル」ボタンが付き、リクエスト送信者のみが操作できます。
- ダウンロード完了ごとに自己ホストしたリンクを返信します。Discord へファイルをアップロードしません。ファイルは `GAMDL_OUTPUT_DIR` に残るので、不要になったら手動でクリーンアップしてください。

> **ヒント**: `FILE_PUBLIC_BASE_URL` を指定すると、リバースプロキシやトンネル（例: Cloudflare Tunnel, nginx）の公開 URL を使ってリンクを生成できます。指定しなければ組み込みサーバーの `http://<host>:<port><prefix>` が使われます。
