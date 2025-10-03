@echo off
chcp 65001 >nul
echo AWS S3管理ツール - 起動例
echo ================================================
echo.
echo 環境変数を設定してアプリケーションを起動します
echo.
echo 注意: 実際の認証情報に置き換えてください
echo.
set AWS_ACCESS_KEY_ID=YOUR_ACCESS_KEY_ID_HERE
set AWS_SECRET_ACCESS_KEY=YOUR_SECRET_ACCESS_KEY_HERE
set AWS_S3_BUCKET_NAME=YOUR_BUCKET_NAME_HERE
echo.
echo 環境変数を設定しました
echo AWS_ACCESS_KEY_ID=%AWS_ACCESS_KEY_ID%
echo AWS_SECRET_ACCESS_KEY=%AWS_SECRET_ACCESS_KEY%
echo AWS_S3_BUCKET_NAME=%AWS_S3_BUCKET_NAME%
echo.
echo AWS S3管理ツールを起動中...
python backup_gui_with_explorer.py
echo.
pause
