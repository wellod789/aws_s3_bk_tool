# AWS S3管理ツール

AWS S3を使用したファイルバックアップ・管理ツールです。GUIインターフェースで簡単にローカルファイルをS3にバックアップし、S3の内容をブラウズ・管理できます。

![Python](https://img.shields.io/badge/Python-3.7+-blue.svg)
![AWS](https://img.shields.io/badge/AWS-S3-orange.svg)
![GUI](https://img.shields.io/badge/GUI-Tkinter-green.svg)
![License](https://img.shields.io/badge/License-MIT-yellow.svg)

## 🔒 セキュリティ機能

- **環境変数による認証情報管理**（推奨）
- **AWS CLI設定の自動検出**
- **認証情報の形式検証**
- **セキュリティ警告システム**
- **config.pyからの認証情報読み込み無効化**

## 機能

### バックアップ機能
- 🖥️ 直感的なGUIインターフェース
- 📁 フォルダ選択による簡単なバックアップ設定
- 🗂️ 複数のストレージクラス対応
  - 標準（STANDARD）
  - 低頻度アクセス（STANDARD_IA）
  - Glacier
  - Deep Archive
- ⏸️ 一時停止/再開機能
- ❌ キャンセル機能
- 📊 リアルタイム進捗表示
- � リアルタイム進捗表示
- �🔄 自動リトライ機能
- 🔄 **同期モード**: 変更分のみをアップロード（サイズ比較）

### S3ブラウザ機能
- 📂 S3バケット一覧表示（自動更新）
- 📁 フォルダ階層の視覚的表示
- 📄 オブジェクト一覧表示（サイズ、最終更新日時、ストレージクラス）
- 🔍 ファイル名での検索機能
- ⬇️ オブジェクト・フォルダのダウンロード
  - フォルダごとの一括ダウンロード対応
  - 既存ファイルのスキップ機能
- ⬆️ **ブラウザからのアップロード**
  - ファイル/フォルダのドラッグ＆ドロップ（将来対応予定）または選択
  - 上書き/同期/スキップのモード選択
- 🗑️ オブジェクトの削除
- ℹ️ オブジェクトの詳細情報表示
- ♻️ **アーカイブ復元機能**
  - Glacier/Deep Archiveからの復元リクエスト
  - 復元タイプ（Expedited/Standard/Bulk）の選択
  - 復元進捗のモニタリング
- 🖱️ ダブルクリックでフォルダ移動
- ⚡ **高速読み込み・ページネーション**
  - 1000件ごとの分割読み込み
  - 非同期処理によるUI応答性の向上
- 🚫 キャンセル機能付き
- 📊 プログレスバー表示

## セットアップ

### 前提条件

- Python 3.7以上
- AWSアカウント
- AWS認証情報（アクセスキー、シークレットキー）

### インストール

1. リポジトリをクローン
```bash
git clone https://github.com/wellod789/aws_s3_bk_tool.git
cd aws_s3_bk_tool
```

または、ZIPファイルをダウンロードして解凍してください。

2. 仮想環境を作成してアクティベート
```bash
python -m venv venv
venv\Scripts\activate  # Windows
# または
source venv/bin/activate  # macOS/Linux
```

3. 依存関係をインストール
```bash
pip install -r requirements.txt
```

### 🔐 セキュアな設定（推奨）

#### 方法1: 環境変数を使用（最も安全）

**Windows (PowerShell):**
```powershell
$env:AWS_ACCESS_KEY_ID="your-access-key-id"
$env:AWS_SECRET_ACCESS_KEY="your-secret-access-key"
$env:AWS_S3_BUCKET_NAME="your-bucket-name"
```

**Windows (コマンドプロンプト):**
```cmd
set AWS_ACCESS_KEY_ID=your-access-key-id
set AWS_SECRET_ACCESS_KEY=your-secret-access-key
set AWS_S3_BUCKET_NAME=your-bucket-name
```

**macOS/Linux:**
```bash
export AWS_ACCESS_KEY_ID="your-access-key-id"
export AWS_SECRET_ACCESS_KEY="your-secret-access-key"
export AWS_S3_BUCKET_NAME="your-bucket-name"
```

**設定例ファイル:**
- `setup_env_vars.example.bat` - Windows用設定例
- `setup_env_vars.example.ps1` - PowerShell用設定例
- `start_app.example.bat` - 起動用設定例

#### 方法2: AWS CLI設定を使用

```bash
aws configure
```

#### 方法3: config.pyファイル（廃止）

⚠️ **注意**: `config.py`による認証情報の読み込みは、セキュリティ上の理由から**廃止**されました。現在は`config.py`に認証情報を記述しても読み込まれません。環境変数またはAWS CLI設定を使用してください。

## 使用方法

### GUIアプリケーション

```bash
python backup_gui_with_explorer.py
```

または、Windowsの場合は：

```bash
backup_tool_start.bat
```

**設定例ファイルを使用する場合:**
```bash
# 設定例ファイルをコピーして編集
copy setup_env_vars.example.bat setup_env_vars.bat
# setup_env_vars.batを編集して実際の認証情報を設定
setup_env_vars.bat
```

### 手順

#### バックアップ機能
1. 「バックアップ」タブを選択
2. 「フォルダ選択」ボタンでバックアップしたいフォルダを選択
3. S3保存先パスを入力（例：`backup/2024/01/`）
4. ストレージクラスを選択
5. 「バックアップ開始」ボタンをクリック
   - **同期モード**: チェックを入れると、S3上に同名・同サイズのファイルがある場合はスキップします。

#### ブラウザからのアップロード
1. 「S3ブラウザ」タブでアップロード先のフォルダに移動
2. 「アップロード」ボタンをクリック
3. アップロード対象（ファイル/フォルダ）を選択
4. ストレージクラスを選択
5. 重複時の動作を選択（上書き/差分のみ/スキップ）
6. ファイル/フォルダを選択してアップロード開始

#### S3ブラウザ機能
1. 「S3ブラウザ」タブを選択
2. バケット一覧から対象バケットを選択
3. パスを指定してオブジェクト一覧を表示
4. ダブルクリックでフォルダを移動
5. 検索機能でファイルを検索
6. オブジェクトを選択してダウンロード・削除・詳細表示
   - **フォルダダウンロード**: フォルダを選択してダウンロードすると、中身を再帰的にダウンロードします。
   - **復元**: Glacier/Deep Archiveのファイルを選択して「復元」をクリックすると、復元リクエストを送信できます。進捗状況も確認可能です。

## ストレージクラスについて

- **標準（STANDARD）**: 頻繁にアクセスするデータ向け
- **低頻度アクセス（STANDARD_IA）**: アクセス頻度は低いが即時取得が必要なデータ向け
- **Glacier**: めったに使わないアーカイブデータ向け
- **Deep Archive**: 長期保存が必要な重要データ向け

## 🔒 セキュリティ注意事項

### 認証情報の管理
- **絶対に**認証情報をコードに直接記載しないでください
- 環境変数またはAWS CLI設定の使用を強く推奨します
- `config.py`ファイルは`.gitignore`に含まれています
- 認証情報は定期的にローテーションしてください

### アクセス権限
- 最小権限の原則に従い、必要最小限のS3権限のみを付与してください
- IAMロールを使用することを推奨します

### ネットワークセキュリティ
- VPNまたはプライベートネットワーク経由でのアクセスを推奨します
- 可能な限りHTTPS接続を使用してください

## トラブルシューティング

### よくある問題

1. **認証エラー**: 
   - 環境変数が正しく設定されているか確認してください
   - AWS CLI設定: `aws sts get-caller-identity`で確認
   - 認証情報の形式が正しいか確認（AKIA...で始まる20文字）

2. **バケットアクセスエラー**: 
   - S3バケットが存在し、適切な権限が設定されているか確認してください
   - バケット名の大文字小文字を確認してください

3. **ネットワークエラー**: 
   - インターネット接続を確認してください
   - ファイアウォール設定を確認してください

4. **セキュリティ警告**: 
   - `config.py`ファイルが存在する場合は環境変数の使用を検討してください
   - 認証情報の形式が正しくない場合は再確認してください

## 更新履歴

- v2.2.0: パフォーマンス最適化
  - S3ブラウザの高速読み込み（1000個まで表示）
  - キャンセル機能の強化
  - プログレスバー表示
  - API呼び出しの最適化
- v2.1.0: セキュリティ強化
  - 環境変数による認証情報管理
  - 認証情報の形式検証
  - セキュリティ警告システム
  - config.pyからの認証情報読み込み無効化
- v2.0.0: S3ブラウザ機能追加
  - S3バケット・オブジェクトブラウザ機能
  - ファイル管理機能（ダウンロード・削除・詳細表示）
  - 検索・フィルタリング機能
  - タブベースのインターフェース
- v1.0.0: 初回リリース
  - GUIインターフェース
  - 基本的なバックアップ機能
  - 複数ストレージクラス対応

## ライセンス

MIT License

## 貢献

プルリクエストやイシューの報告を歓迎します。貢献する前に、以下の点をご確認ください：

1. コードの品質とコメント
2. セキュリティの考慮（認証情報の保護）
3. テストの実行
4. READMEの更新

## サポート

問題が発生した場合は、[Issues](https://github.com/wellod789/aws_s3_bk_tool/issues)で報告してください。
