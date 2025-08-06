# AWS Backup Tool

AWS S3を使用したファイルバックアップツールです。GUIインターフェースで簡単にローカルファイルをS3にバックアップできます。

## 機能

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
- 🔄 自動リトライ機能

## セットアップ

### 前提条件

- Python 3.7以上
- AWSアカウント
- AWS認証情報（アクセスキー、シークレットキー）

### インストール

1. リポジトリをクローン
```bash
git clone https://github.com/yourusername/aws-backup-tool.git
cd aws-backup-tool
```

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

### 設定

1. `config.py`ファイルを作成し、AWS認証情報を設定
```python
# config.py
AWS_ACCESS_KEY_ID = 'your-access-key-id'
AWS_SECRET_ACCESS_KEY = 'your-secret-access-key'
BUCKET_NAME = 'your-bucket-name'
```

2. または、AWS CLIの設定を使用
```bash
aws configure
```

## 使用方法

### GUIアプリケーション

```bash
python backup_gui_with_explorer.py
```

または、Windowsの場合は：

```bash
backup_tool_start.bat
```

### 手順

1. アプリケーションを起動
2. 「ローカルディレクトリ選択」ボタンでバックアップしたいフォルダを選択
3. S3保存先パスを入力（例：`backup/2024/01/`）
4. ストレージクラスを選択
5. 「バックアップ開始」ボタンをクリック

## ストレージクラスについて

- **標準（STANDARD）**: 頻繁にアクセスするデータ向け
- **低頻度アクセス（STANDARD_IA）**: アクセス頻度は低いが即時取得が必要なデータ向け
- **Glacier**: めったに使わないアーカイブデータ向け
- **Deep Archive**: 長期保存が必要な重要データ向け

## 注意事項

- AWS認証情報は安全に管理してください
- 大きなファイルのアップロードには時間がかかる場合があります
- ネットワーク接続が不安定な場合は自動リトライ機能が動作します

## ライセンス

MIT License

## 貢献

プルリクエストやイシューの報告を歓迎します。

## トラブルシューティング

### よくある問題

1. **認証エラー**: AWS認証情報が正しく設定されているか確認してください
2. **バケットアクセスエラー**: S3バケットが存在し、適切な権限が設定されているか確認してください
3. **ネットワークエラー**: インターネット接続を確認してください

## 更新履歴

- v1.0.0: 初回リリース
  - GUIインターフェース
  - 基本的なバックアップ機能
  - 複数ストレージクラス対応 