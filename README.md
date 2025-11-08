# Telegram Apple Music Downloader Bot

`python-telegram-bot` と `gamdl` を組み合わせて Apple Music の音源を Telegram チャットへ直接アップロードするボットです。  
ディレクトリ名は `amnloader-telegrambot/` に変更されています（Python モジュールは `amnloader_telegrambot`）。

## 前提条件

- Python 3.10+
- `gamdl` の README に記載されている外部バイナリ（FFmpeg, mp4decrypt など）
- Apple Music の `cookies.txt`（Netscape 形式）
- Telegram Bot Token（[@BotFather](https://t.me/BotFather) で取得）

## セットアップ

```bash
cd /path/to/AM-nloader/gamdl
python -m venv .venv
source .venv/bin/activate
pip install -r amnloader-telegrambot/requirements.txt
```

環境変数を設定します。（必要に応じてシェルの rc や systemd へ記述してください）

| 変数名 | 説明 | 既定値 |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | Telegram ボットのトークン | **必須** |
| `GAMDL_COOKIES_PATH` | Apple Music `cookies.txt` のパス | `./cookies.txt` |
| `GAMDL_OUTPUT_DIR` | ダウンロード先 | `./downloads` |
| `GAMDL_TEMP_DIR` | 一時ファイルの保存先 | `./tmp` |
| `GAMDL_MAX_CONCURRENT` | 同時ダウンロード数 | `1` |
| `TELEGRAM_UPLOAD_LIMIT_MB` | Telegram へアップできる最大サイズ (MB) | `45` |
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

ボットをチャットへ招待し、`/download` コマンドでダウンロードを指示します。

- `/download https://music.apple.com/...` で URL を直接ダウンロード
- `/download country=JP ocean eyes` のようにキーワードを渡すと iTunes Search API で候補表示 → ボタンで選択してからダウンロード
- `/download type=album country=JP REFLECTION` のように `type=album` を付けるとアルバム検索になり、選択したアルバム全体をダウンロード
- コマンドを省略してクエリや Apple Music の URL をそのまま送っても同じように処理されます
- ダウンロードの進行メッセージには「キャンセル」ボタンが付き、ユーザー本人のみが操作できます
- Telegram のファイルサイズ上限を超えた場合はローカルパスを案内し、アップロードに成功したファイルは直後にローカルからクリーンアップします
- 音声は Telegram の audio として投稿され、アルバムアートがサムネイル（ファイルアイコン）に反映されます

> **ヒント**: `country=XX` の書式を省略すると `ITUNES_DEFAULT_COUNTRY` が利用されます。URL とキーワードは同時指定できません。`type=album`（または `album` の単語）を含めると検索対象がアルバムになります。コマンドを付けずにテキストを送信しても同様に処理されます。
