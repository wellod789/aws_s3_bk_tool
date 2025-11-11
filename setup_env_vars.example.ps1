# AWS S3 Management Tool - PowerShell Environment Variables Setup Example
# ================================================

Write-Host "AWS S3 Management Tool - Environment Variables Setup Example" -ForegroundColor Green
Write-Host "================================================" -ForegroundColor Green
Write-Host ""
Write-Host "Please set the following environment variables:" -ForegroundColor Yellow
Write-Host ""
Write-Host "AWS_ACCESS_KEY_ID=Your Access Key ID" -ForegroundColor Cyan
Write-Host "AWS_SECRET_ACCESS_KEY=Your Secret Access Key" -ForegroundColor Cyan
Write-Host "AWS_S3_BUCKET_NAME=Your S3 Bucket Name" -ForegroundColor Cyan
Write-Host ""
Write-Host "Example:" -ForegroundColor Yellow
Write-Host '$env:AWS_ACCESS_KEY_ID="AKIA..."' -ForegroundColor White
Write-Host '$env:AWS_SECRET_ACCESS_KEY="..."' -ForegroundColor White
Write-Host '$env:AWS_S3_BUCKET_NAME="my-bucket"' -ForegroundColor White
Write-Host ""
Write-Host "After setting, run: python backup_gui_with_explorer.py" -ForegroundColor Green
Write-Host ""
Read-Host "Press Enter to exit"
