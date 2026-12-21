# 朔 — SAKU

[English](README.md) | 日本語

> **S**elf-**A**dapting **K**nowledge **U**nit

朔（さく）— 新月。何もない空から始まり、満ちて、欠けて、また始まる。

> 家庭に住む、自律成長するパートナーAI。ローカルLLMで完結し、個人情報はクラウドに送らない。毎日育ち、家庭の機器管理も担う。

---

## 支援とトークンについて

SAKUは、暗号資産やトークンとは無関係です。SAKUや作者の名前を使ったコイン、寄付キャンペーン、creator-fee分配は、いずれも承認していません。SAKUへの支援を名乗るトークンは購入しないでください。

現在、公式の支援窓口はありません。将来開設する場合は、このリポジトリで案内します。

---

## What is SAKU?

チャットに答えるだけのツールではありません。SAKUは：

- **記録する** — ジャーナル・独り言・学んだ教訓をMarkdownファイルに蓄積する
- **振り返る** — 毎晩その日を総括し、翌日の計画を自分で立てる
- **調べる** — 自律的にWebを検索し、コードを書いて実験する
- **話しかける** — ユーザーを待つだけでなく、自分から会話を始める
- **成長する** — 経験を重ね、自己モデル（`meta.md`）を更新し続ける

エージェントの人格は `genome.md` に定義します。**ユーザー自身が書きます。**

---

## Why SAKU?

| 観点        | 他のフレームワーク       | SAKU                        |
| ----------- | ------------------------ | --------------------------- |
| 対象        | タスク実行パイプライン   | 1つの人格を持つ個体         |
| 記憶        | ベクターDB / API         | プレーンなMarkdownファイル  |
| 動作        | 呼び出した時だけ         | バックグラウンドで常時稼働  |
| environment | クラウド前提が多い       | 完全ローカル（商用APIも可） |
| 拡張        | 設定ファイルやデコレータ | Pythonファイルを置くだけ    |

ジャーナルや思考ログが普通のMarkdownファイルなので、好きなエディタで読めて、Gitで管理できます。

## 成長記録

SAKUの進化は `examples/growth/` に記録されています。

- examples/growth/week-0.md — 初期状態（公開時のスナップショット）
- [朔の記録（note）](https://note.com/saku_ai_journal/n/n7e51e8938d8e) — 朔自身による外部ログ

---

## Quick Start

```bash
# 0. ローカルLLMサーバーを起動（別ターミナル）
llama-server -m ~/models/your-model.gguf --host 127.0.0.1 --port 8080

# 1. リポジトリを取得
git clone https://github.com/omohikane/saku
cd saku

# 2. venvを作成してインストール（Python 3.11+、uv推奨）
uv venv
uv pip install -e ".[mcp]"   # mcpは任意。使わないなら不要

# 3. 設定ファイル
cp config.example.toml config.toml
# 必要に応じて [llm] api_url を編集

# 4. メモリ/vault構造の初期化
uv run python -m saku.cli setup

# 5. エージェントの人格定義
cp identity/genome.template.md memory/identity/genome.md
cp memory/meta.template.md memory/meta.md
# genome.md の {{...}} プレースホルダを編集
# 実装例: identity/examples/saku.md を参照

# 6. Web UIで起動（自動ループ（daemon）も同じプロセスで起動）
uv run python -m saku.ui
# → ブラウザで http://127.0.0.1:8787 を開く

# 代替:
uv run python -m saku.cli chat      # ターミナル対話
uv run python -m saku.cli daemon    # daemonのみ
uv run python -m saku.cli dream     # dreaming（記憶昇格）を手動実行
uv run python -m saku.cli status    # 成長のサマリ（記憶/wikiの件数、読み取り専用）
uv run python -m saku.ui --no-daemon  # Web UIのみ（自動ループなし）
```

詳細なセットアップは [docs/SETUP.md](docs/SETUP.md) を参照してください。

---

## Defining Your Agent

SAKUの本体は `genome.md`。ここにエージェントの人格を書きます。
**マスターはvault側**（`memory/identity/genome.md`、またはObsidian構成では
`vault_root/identity/genome.md`）に置きます。リポジトリの `identity/genome.md` は
新規クローン用のサンプル/フォールバックです。

### 1. テンプレートから開始

```bash
cp identity/genome.template.md memory/identity/genome.md
```

`{{AGENT_NAME}}` `{{OWNER_NAME}}` などのプレースホルダを書き換えていきます。

### 2. 最低限決めること

- **名前** — エージェントの呼び名
- **本質** — 何のための存在か
- **価値観** — 何を大切にするか
- **文体** — どう話すか
- **禁止事項** — 何をしないか

### 3. 実装例を参考にする

`identity/examples/saku.md` に1つの実装例があります。
朔（Saku）というエージェントの定義です。コピーして名前だけ変えて使うのも可。

### 4. genome.md は個人ファイル

`.gitignore` で除外されています。あなたのエージェントの人格はあなただけのものです。

---

## Architecture

```
identity/
  genome.template.md   # 雛形（プレースホルダ入り、公開）
  genome.md            # ユーザーが書く実体（.gitignore済み）
  examples/
    saku.md            # 実装例（朔）

saku/                  # コアパッケージ（Python、uv管理）
  core.py              # エージェントエンジン（LLM呼び出し・プロンプト・journal）
  daemon.py            # バックグラウンドスケジューラ（自律ティック・振り返り・dreaming）
  reflection.py        # 夜間振り返り（principles統合・meta.md更新）
  cli.py               # CLIエントリ: chat / daemon / ui / setup / dream / mcp
  config.py            # 設定読み込み・バリデーション（paths/llm/channels/mcp）
  llm.py               # LLMクライアント（per-call設定、マルチインスタンス）
  agent_loop.py        # 共通エージェントループ（core/daemon/reflect/UI/子AI共用）
  context.py           # コンテキスト予算・ツール結果pruning・コンパクション
  transport.py         # ツール実行（[[TOOL]] ブロック + MCPツール）
  thinking.py          # <think> 分離
  ui.py                # Web UI（依存ゼロ、SSEストリーミング）
  dreaming.py          # journal/monologue → MEMORY.md（長期記憶へ昇格）
  wiki.py              # 自己整理知識ベース（ノート・リンク・インデックス）
  subagent.py          # 子エージェント: SPAWN_CHILD / DELEGATE
  mcp.py               # MCPクライアント（外部サーバツール）
  mcp_server.py        # MCPサーバ（SAKUの記憶を公開・Bearerトークン認証）
  setup.py             # メモリ/vault構造の初期化
  tools/               # 組み込みツール（朔は読取専用）

sample/                # Obsidianセットアップ用テンプレート
  identity/
  memory/

memory/                # エージェントの記憶（プレーンなMarkdown）
  meta.md              # 自己モデル（.gitignore済み）
  MEMORY.md            # 長期記憶（dreamingが書き込む）
  identity/soul.md     # コアアイデンティティ
  journal/             # 日記・行動ログ
  monologue/           # 独り言・内省
  principles/          # 学んだ教訓
  wiki/                # 自己整理知識ベース（1概念1ノート）
  blog/                # ブログ下書き
  skills/              # 獲得したスキル定義
  children/            # 子AIの定義（SPAWN_CHILDが作成）
  study/               # コード実験サンドボックス
  tools/               # 朔の自作ツール（実行時に作成される）
  state/               # 状態ファイル（saku.log, chat_state.json 等）
  chat.md              # 非同期チャットIF
  request_list.md      # Ownerへのお願いリスト（承認）

config.toml            # ユーザー設定（.gitignore済み）
config.example.toml    # 設定例（公開）
```

> `memory/` は `config.toml` の `[memory] root` で任意のディレクトリ（Obsidian
> vault を含む）を指せます（絶対パス・相対パス対応）。

> **メモリストアについて**: SAKUはプレーンなMarkdownファイルを記憶として使います。
> Obsidianはその一例。`memory/` に相当する場所であれば、通常のディレクトリでも
> クラウド同期フォルダでも動作します。詳細は [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

---

## Daemon の動作

| 間隔       | 動作                                           | 状態      |
| ---------- | ---------------------------------------------- | --------- |
| 5秒        | `chat.md` の新メッセージを確認                 | ✅ 実装済 |
| 30分       | 自律ティック: Web調査・独り言・コード実験      | ✅ 実装済 |
| 1時間      | `00_Inbox/` フォルダのスキャン（Obsidian連携） | ✅ 実装済 |
| 8時間      | SAKUからの自発的な会話開始                     | ✅ 実装済 |
| 毎日 02:00 | 夜間振り返り: その日を総括し翌日を計画         | ✅ 実装済 |

すべての間隔は `config.toml` の `[daemon]` セクションで変更できます。

---

## 自己成長と記憶

SAKUは以下のメモリパイプラインで継続的に成長します:

- **記録** — すべての会話・自律行動を `journal/` と `monologue/` に記録
- **振り返り** — 毎晩その日を総括し、教訓を `principles/` に統合、自己モデル（`meta.md`）を更新
- **Dreaming** — 1日1回、journal/monologueから重要な記憶を **`MEMORY.md`**（長期記憶）へ昇格。毎回プロンプトに反映
- **Wiki** — `wiki/` に自己整理知識ベース（1概念1ノート・`[[リンク]]`・インデックス自動生成）
- **子エージェント** — 役割別の子AIを `[[SPAWN_CHILD]]` / `[[DELEGATE]]` で生成・委譲

成長はプロンプトに即時反映されます（`MEMORY.md`・直近の `principles/`・`skills/` を毎回再構築）。

> **技術的に誠実な定義**: SAKUが進化させるのは**永続状態・ツール・知識・振る舞い**であり、
> **モデル重みそのものではありません**。LLM自体は不変で、育つのは記憶・スキル・wiki・
> 応答を形作る習慣です。成長は [`evals/longitudinal/`](evals/longitudinal/) の
> スナップショット比較ツールで測れます。

---

## Web UI

```bash
uv run python -m saku.ui
```

ブラウザで **http://127.0.0.1:8787** を開くと会話できます。応答はSSEで
トークン単位にストリーミング表示され、ツール実行もインライン表示されます。
自動ループ（daemon）も既定で一緒に起動し、問いかけ（自発メッセージ）もUIに届きます。

- UIのみ（自動ループなし）: `uv run python -m saku.ui --no-daemon`
- アドレス・ポートは `config.toml` の `[ui]` で変更可能

---

## MCP（Model Context Protocol）

SAKUはMCP**クライアント**です。外部MCPサーバに接続し、`tools/list`でツールを
動的発見し、通常の `[[ツール名]]` ブロックと同じ形式で呼び出せます。

任意依存を一度インストールして（`uv pip install -e ".[mcp]"`）、config.tomlに登録します:

```toml
[mcp.servers.filesystem]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/allow"]

[mcp.servers.homeassistant]
url = "http://127.0.0.1:8766/mcp"
```

対応トランスポート: **Streamable HTTP**（`url`）と **stdio**（`command`）。
設定済みツールはシステムプロンプトの「# MCP Tools」に自動反映されます。

---

## Conversation Interface（`chat.md`）

ターミナルではなく、Markdownファイルで会話できます：

1. `memory/chat.md` をエディタやObsidianで開く
2. メッセージを書いて、末尾に `>` を付けて保存
3. daemonが検知して自動返信

```markdown
今日の調子はどう？ >
```

`>` が送信トリガーです。自動保存による誤送信を防ぎます。

`chat.md` はWeb UIと並ぶレガシーチャネルとして維持され、将来 `[channels]`
設定で無効化できます。

---

## Extending with Tools

ツールには2つの階層があります。

### システムツール（内蔵、朔は読取専用）

`saku/tools/` に Python ファイルを追加するだけで新しいツールを使えます：

```python
# saku/tools/my_tool.py
from pathlib import Path

def run(base: Path, path: str, body: str = "") -> str:
    # body = [[MY_TOOL]] と [[END]] の間の内容
    return "[OK] result"
```

エージェントはこう呼び出します：

```
[[MY_TOOL]]
input here
[[END]]
```

登録不要。`saku/tools/` に置くだけで動的にロードされます。
詳細は [docs/TOOLS.md](docs/TOOLS.md)。

### 朔の自作ツール（実行時に朔が作成）

朔は `WRITE_FILE` を使って `memory/tools/` 配下に自分でツールを作成・改変できます。
システムツールより優先して読み込まれるため、既存のツールを上書きして能力を拡張することも可能です。

---

## Roadmap

| Phase | 名前 | 内容                                | 状態    |
| ----- | ---- | ----------------------------------- | ------- |
| 0     | 書く | ノート整理、ドキュメント執筆        | ✅ Done |
| 1     | 知る | Webリサーチ、自律学習ループ、dreaming | ✅ Done |
| 2     | 守る | ホームネットワーク監視、異常検知    | planned |
| 3     | 繋ぐ | 外部サービス連携（MCP）、API統合    | ✅ MCP実装済 |
| 4     | 生む | 特化型子AI（Sub-Agent）の生成・管理 | 🚧 基盤 |

### Ideas / 今後の方向性

- [x] Web UI（`chat.md` と併存。実装済み）
- [x] MCP（クライアント + サーバ）
- [x] 長期記憶（`MEMORY.md` + dreaming）と知識ベース（`wiki/`）
- [x] 子エージェント基盤（`SPAWN_CHILD` / `DELEGATE`）
- [ ] Memory store の抽象化レイヤー（SQLite、Vector DB）
- [ ] ツールのコミュニティレジストリ
- [ ] ポリグロットツール（任意言語）
- [ ] Matter / Home Assistant を使ったホーム機器管理（MCP経由）

---

## What SAKU is NOT

- クラウドサービスではありません。すべてローカルで動きます
- Obsidian専用ではありません。記憶ストアの一例として使っているだけです
- 特定のLLMに依存しません。OpenAI互換APIが使えれば動きます
- プロダクション品質ではありません（アルファ段階）

---

## Documentation

- [docs/SETUP.md](docs/SETUP.md) — 詳細なセットアップ手順
- [docs/DEPLOY.md](docs/DEPLOY.md) — デプロイ（systemd・専用VM）
- [docs/CONSIDERATIONS.md](docs/CONSIDERATIONS.md) — 検討中の設計課題（検討リスト）
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 構成・データフロー
- [docs/TOOLS.md](docs/TOOLS.md) — ツール拡張ガイド
- [docs/DAEMON.md](docs/DAEMON.md) — daemon動作の詳細
- [CONTRIBUTING.md](CONTRIBUTING.md) — コントリビュート方法

---

## Author

Created by [@omohikane](https://github.com/omohikane)

---

## License

MIT — see [LICENSE](LICENSE)
