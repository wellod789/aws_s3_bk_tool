# AWS S3管理ツール - PowerShell環境変数設定例
# ================================================

Write-Host "AWS S3管理ツール - 環境変数設定例" -ForegroundColor Green
Write-Host "================================================" -ForegroundColor Green
Write-Host ""
Write-Host "以下の環境変数を設定してください：" -ForegroundColor Yellow
Write-Host ""
Write-Host "AWS_ACCESS_KEY_ID=あなたのアクセスキーID" -ForegroundColor Cyan
Write-Host "AWS_SECRET_ACCESS_KEY=あなたのシークレットアクセスキー" -ForegroundColor Cyan
Write-Host "AWS_S3_BUCKET_NAME=あなたのS3バケット名" -ForegroundColor Cyan
Write-Host ""
Write-Host "例：" -ForegroundColor Yellow
Write-Host '$env:AWS_ACCESS_KEY_ID="AKIA..."' -ForegroundColor White
Write-Host '$env:AWS_SECRET_ACCESS_KEY="..."' -ForegroundColor White
Write-Host '$env:AWS_S3_BUCKET_NAME="my-bucket"' -ForegroundColor White
Write-Host ""
Write-Host "設定後、python backup_gui_with_explorer.py を実行してください" -ForegroundColor Green
Write-Host ""
Read-Host "Enterキーを押して終了"
