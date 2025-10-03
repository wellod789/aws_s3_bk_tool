@echo off
chcp 65001 >nul
echo AWS S3管理ツール - 環境変数設定例
echo ================================================
echo.
echo 以下の環境変数を設定してください：
echo.
echo AWS_ACCESS_KEY_ID=あなたのアクセスキーID
echo AWS_SECRET_ACCESS_KEY=あなたのシークレットアクセスキー
echo AWS_S3_BUCKET_NAME=あなたのS3バケット名
echo.
echo 例：
echo set AWS_ACCESS_KEY_ID=AKIA...
echo set AWS_SECRET_ACCESS_KEY=...
echo set AWS_S3_BUCKET_NAME=my-bucket
echo.
echo 設定後、python backup_gui_with_explorer.py を実行してください
echo.
pause
