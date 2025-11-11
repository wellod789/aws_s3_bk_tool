import os
import boto3
from boto3.s3.transfer import TransferConfig
import tkinter as tk
from tkinter import messagebox, filedialog, ttk
import time
import signal
import threading
from datetime import datetime
import json

# セキュアな設定読み込み（環境変数優先、config.pyはフォールバック）
def load_secure_config():
    """セキュアな設定読み込み"""
    # 環境変数から認証情報を取得（推奨）
    aws_access_key_id = os.getenv('AWS_ACCESS_KEY_ID')
    aws_secret_access_key = os.getenv('AWS_SECRET_ACCESS_KEY')
    bucket_name = os.getenv('AWS_S3_BUCKET_NAME')
    upload_dir = os.getenv('AWS_S3_UPLOAD_DIR', '')
    
    # 環境変数が設定されていない場合のみconfig.pyを読み込み
    if not aws_access_key_id or not aws_secret_access_key:
        try:
            from config import AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, BUCKET_NAME, UPLOAD_DIR
            aws_access_key_id = aws_access_key_id or AWS_ACCESS_KEY_ID
            aws_secret_access_key = aws_secret_access_key or AWS_SECRET_ACCESS_KEY
            bucket_name = bucket_name or BUCKET_NAME
            upload_dir = upload_dir or UPLOAD_DIR
        except ImportError:
            # config.pyが存在しない場合は環境変数のみ使用
            pass
    
    return aws_access_key_id, aws_secret_access_key, bucket_name, upload_dir

# 設定を読み込み
aws_access_key_id, aws_secret_access_key, bucket_name, upload_dir = load_secure_config()

# ストレージクラスの定義
storage_classes = {
    "短期（標準：頻繁にアクセスするデータ向け）": "STANDARD",
    "中期（低頻度アクセス：アクセス頻度は低いが即時取得が必要なデータ向け）": "STANDARD_IA",
    "長期（Glacier：めったに使わないアーカイブデータ向け）": "GLACIER",
    "超長期（Deep Archive：長期保存が必要な重要データ向け）": "DEEP_ARCHIVE"
}

# S3 クライアントの作成（認証情報が設定されている場合のみ）
if aws_access_key_id and aws_secret_access_key:
    s3_client = boto3.client('s3', 
                             aws_access_key_id=aws_access_key_id, 
                             aws_secret_access_key=aws_secret_access_key,
                             config=boto3.session.Config(
                                 read_timeout=30,  # 読み込みタイムアウト30秒
                                 connect_timeout=10,  # 接続タイムアウト10秒
                                 retries={'max_attempts': 3}  # 最大3回リトライ
                             ))
else:
    # AWS CLIの設定を使用
    s3_client = boto3.client('s3', config=boto3.session.Config(
        read_timeout=30,
        connect_timeout=10,
        retries={'max_attempts': 3}
    ))

# S3アップロードのタイムアウト設定
config = TransferConfig(
    multipart_threshold=1024*25,  # 25MBで分割アップロード開始
    max_concurrency=10,  # 最大10スレッドでアップロード
    use_threads=True  # スレッドを使用
)

# 一時停止用のフラグ
paused = False
# バックアップスレッド
backup_thread = None
# キャンセル用フラグ
cancel_backup = False

# Tkinterウィンドウの作成
root = tk.Tk()
root.title("AWS S3管理ツール")

# 選択されたストレージクラス - rootウィンドウ作成後に初期化
selected_storage_class = tk.StringVar()

# グローバル変数
current_bucket = None
current_path = ""
object_list = []
download_history = []  # ダウンロード履歴

# キャッシュ用変数
buckets_cache = []
buckets_cache_time = 0
CACHE_DURATION = 300  # 5分間キャッシュ

# 読み込み制御用変数
loading_cancelled = False
loading_thread = None

# S3ブラウザ機能（パフォーマンス改善版）
def list_buckets():
    """S3バケット一覧を取得（キャッシュ付き）"""
    global buckets_cache, buckets_cache_time
    
    # キャッシュをチェック
    current_time = time.time()
    if buckets_cache and (current_time - buckets_cache_time) < CACHE_DURATION:
        return buckets_cache
    
    try:
        response = s3_client.list_buckets()
        buckets_cache = [bucket['Name'] for bucket in response['Buckets']]
        buckets_cache_time = current_time
        return buckets_cache
    except Exception as e:
        messagebox.showerror("エラー", f"バケット一覧の取得に失敗しました: {e}")
        return []

def list_buckets_async(callback=None):
    """S3バケット一覧を非同期で取得"""
    def worker():
        try:
            buckets = list_buckets()
            if callback:
                root.after(0, lambda: callback(buckets))
        except Exception as e:
            print(f"バケット一覧取得エラー: {e}")
            if callback:
                root.after(0, lambda: callback([]))
    
    thread = threading.Thread(target=worker)
    thread.daemon = True
    thread.start()

def list_objects(bucket_name, prefix="", max_items=1000):
    """S3オブジェクト一覧を取得（ページネーション対応・高速化）"""
    try:
        objects = []
        folders = []
        continuation_token = None
        total_count = 0
        
        while True:
            # キャンセルチェック
            if loading_cancelled:
                return []
            
            # API呼び出しパラメータ
            params = {
                'Bucket': bucket_name,
                'Prefix': prefix,
                'Delimiter': '/',
                'MaxKeys': min(max_items, 1000)  # 一度に最大1000個まで
            }
            
            if continuation_token:
                params['ContinuationToken'] = continuation_token
            
            # タイムアウト設定でAPI呼び出し
            response = s3_client.list_objects_v2(**params)
            
            # フォルダ（プレフィックス）
            if 'CommonPrefixes' in response:
                for prefix_info in response['CommonPrefixes']:
                    folder_name = prefix_info['Prefix'].rstrip('/')
                    if prefix:
                        folder_name = folder_name.replace(prefix, '', 1).lstrip('/')
                    folders.append({
                        'name': folder_name,
                        'type': 'folder',
                        'path': prefix_info['Prefix'],
                        'size': '-',
                        'last_modified': '-',
                        'storage_class': '-'
                    })
            
            # ファイル（オブジェクト）- メモリ効率化
            if 'Contents' in response:
                for obj in response['Contents']:
                    if obj['Key'] != prefix:  # フォルダ自体は除外
                        file_name = obj['Key']
                        if prefix:
                            file_name = file_name.replace(prefix, '', 1).lstrip('/')
                        
                        # ストレージクラスを取得（list_objects_v2の結果に含まれている場合がある）
                        # StorageClassが含まれていない場合はSTANDARDとみなす
                        storage_class = obj.get('StorageClass', 'STANDARD')
                        
                        objects.append({
                            'name': file_name,
                            'type': 'file',
                            'path': obj['Key'],
                            'size': format_size(obj['Size']),
                            'last_modified': obj['LastModified'].strftime('%Y-%m-%d %H:%M:%S'),
                            'storage_class': storage_class
                        })
            
            total_count += len(response.get('Contents', []))
            
            # キャンセルチェック（各ページの後）
            if loading_cancelled:
                return []
            
            # ページネーション継続チェック
            if not response.get('IsTruncated', False):
                break
            
            continuation_token = response.get('NextContinuationToken')
            if not continuation_token:
                break
            
            # 最大アイテム数に達した場合は停止
            if total_count >= max_items:
                break
        
        result = folders + objects
        print(f"取得完了: フォルダ {len(folders)}個, ファイル {len(objects)}個 (合計: {len(result)}個)")
        return result
        
    except Exception as e:
        print(f"エラー: {e}")
        messagebox.showerror("エラー", f"オブジェクト一覧の取得に失敗しました: {e}")
        return []

def format_size(size_bytes):
    """バイトサイズを人間が読みやすい形式に変換"""
    if size_bytes == 0:
        return "0 B"
    size_names = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while size_bytes >= 1024 and i < len(size_names) - 1:
        size_bytes /= 1024.0
        i += 1
    return f"{size_bytes:.1f} {size_names[i]}"

def download_object(bucket_name, object_key, local_path):
    """S3オブジェクトをダウンロード"""
    try:
        # ファイルが既に存在する場合はスキップ
        if os.path.exists(local_path):
            return 'skipped'
        
        s3_client.download_file(bucket_name, object_key, local_path)
        return True
    except Exception as e:
        error_str = str(e)
        
        # InvalidObjectStateエラーの場合、復元が必要であることを明確に表示
        if 'InvalidObjectState' in error_str or 'storage class' in error_str.lower():
            # ストレージクラスを確認
            try:
                head_response = s3_client.head_object(Bucket=bucket_name, Key=object_key)
                storage_class = head_response.get('StorageClass', 'UNKNOWN')
                restore_status = head_response.get('Restore')
                
                if storage_class in ['GLACIER', 'DEEP_ARCHIVE']:
                    if not restore_status or 'ongoing-request="true"' in restore_status:
                        error_msg = (
                            f"このファイルは{storage_class}ストレージクラスに保存されています。\n\n"
                            f"ダウンロードするには、まず復元（Restore）操作が必要です。\n"
                            f"復元には数時間から数日かかる場合があります。\n\n"
                            f"復元操作はAWSコンソールまたはAWS CLIで実行できます。"
                        )
                    else:
                        error_msg = (
                            f"このファイルは{storage_class}ストレージクラスに保存されています。\n"
                            f"復元が進行中です。復元が完了するまでお待ちください。"
                        )
                else:
                    error_msg = (
                        f"このファイルは{storage_class}ストレージクラスに保存されています。\n"
                        f"ダウンロードするには、まず復元（Restore）操作が必要です。"
                    )
            except:
                error_msg = (
                    f"このファイルはアーカイブストレージ（Glacier/Deep Archive）に保存されています。\n\n"
                    f"ダウンロードするには、まず復元（Restore）操作が必要です。\n"
                    f"復元には数時間から数日かかる場合があります。\n\n"
                    f"詳細: {error_str}"
                )
        else:
            error_msg = f"ダウンロードに失敗しました: {error_str}"
        
        messagebox.showerror("エラー", error_msg)
        return False

def download_folder(bucket_name, folder_prefix, local_base_path, progress_callback=None):
    """S3フォルダ全体を再帰的にダウンロード"""
    downloaded_files = []
    failed_files = []
    total_size = 0
    
    try:
        # フォルダ内のすべてのオブジェクトを取得
        paginator = s3_client.get_paginator('list_objects_v2')
        pages = paginator.paginate(Bucket=bucket_name, Prefix=folder_prefix)
        
        # すべてのオブジェクトを収集
        all_objects = []
        for page in pages:
            if 'Contents' in page:
                for obj in page['Contents']:
                    # フォルダ自体（プレフィックスと同じ）は除外
                    if obj['Key'] != folder_prefix:
                        all_objects.append(obj)
        
        total_files = len(all_objects)
        
        # 各オブジェクトをダウンロード
        for idx, obj in enumerate(all_objects):
            object_key = obj['Key']
            
            # ローカルパスを計算（フォルダ構造を保持）
            # S3のパスからプレフィックスを除去
            relative_path = object_key.replace(folder_prefix, '', 1).lstrip('/')
            
            # S3のパス区切り文字（/）をOSのパス区切り文字に変換
            # パスを分割してから結合することで、クロスプラットフォーム対応
            path_parts = relative_path.split('/')
            # 空のパーツを除去
            path_parts = [p for p in path_parts if p]
            
            # ローカルパスを構築
            if path_parts:
                local_file_path = os.path.join(local_base_path, *path_parts)
            else:
                # パスパーツがない場合はスキップ（フォルダ自体）
                continue
            
            # ディレクトリを作成
            local_dir = os.path.dirname(local_file_path)
            if local_dir:
                os.makedirs(local_dir, exist_ok=True)
            
            # プログレスコールバック（キャンセルチェック）
            if progress_callback:
                should_continue = progress_callback(idx + 1, total_files, relative_path)
                if not should_continue:
                    # キャンセルされた
                    return {
                        'success': False,
                        'error': 'ユーザーによってキャンセルされました',
                        'downloaded_files': downloaded_files,
                        'failed_files': failed_files,
                        'total_files': total_files,
                        'total_size': total_size,
                        'cancelled': True
                    }
            
            # ファイルをダウンロード
            try:
                # ファイルが既に存在する場合はスキップ
                if os.path.exists(local_file_path):
                    # スキップされたファイルとして記録
                    downloaded_files.append({
                        'object_key': object_key,
                        'local_path': local_file_path,
                        'size': obj['Size'],
                        'skipped': True
                    })
                    total_size += obj['Size']
                    continue
                
                # ディレクトリが存在することを確認
                if not os.path.exists(local_dir):
                    os.makedirs(local_dir, exist_ok=True)
                
                # ストレージクラスを確認（Glacier/Deep Archiveの場合は復元が必要）
                # list_objects_v2の結果にStorageClassが含まれていない場合があるため、
                # 含まれていない場合はSTANDARDと仮定（エラー時に再確認）
                storage_class = obj.get('StorageClass')
                if not storage_class:
                    # StorageClassが含まれていない場合、後でエラーが発生したときに確認
                    storage_class = None
                
                # GlacierまたはDeep Archiveの場合は、復元状態を確認
                # storage_classがNoneの場合は、エラーが発生したときに確認
                if storage_class and storage_class in ['GLACIER', 'DEEP_ARCHIVE']:
                    # 復元状態を確認
                    try:
                        head_response = s3_client.head_object(Bucket=bucket_name, Key=object_key)
                        restore_status = head_response.get('Restore')
                        
                        # 復元されていない、または復元中の場合はエラー
                        if not restore_status or 'ongoing-request="true"' in restore_status:
                            error_msg = (
                                f"このファイルは{storage_class}ストレージクラスに保存されています。\n"
                                f"ダウンロードするには、まず復元（Restore）操作が必要です。\n"
                                f"復元には数時間から数日かかる場合があります。"
                            )
                            failed_files.append({
                                'object_key': object_key,
                                'local_path': local_file_path,
                                'error': error_msg,
                                'storage_class': storage_class,
                                'needs_restore': True
                            })
                            continue
                    except Exception as head_error:
                        # head_objectでエラーが発生した場合も、復元が必要と判断
                        error_msg = (
                            f"このファイルは{storage_class}ストレージクラスに保存されています。\n"
                            f"ダウンロードするには、まず復元（Restore）操作が必要です。"
                        )
                        failed_files.append({
                            'object_key': object_key,
                            'local_path': local_file_path,
                            'error': error_msg,
                            'storage_class': storage_class,
                            'needs_restore': True
                        })
                        continue
                
                # ファイルをダウンロード
                s3_client.download_file(bucket_name, object_key, local_file_path)
                downloaded_files.append({
                    'object_key': object_key,
                    'local_path': local_file_path,
                    'size': obj['Size']
                })
                total_size += obj['Size']
            except Exception as e:
                error_str = str(e)
                
                # InvalidObjectStateエラーの場合、復元が必要であることを明確に表示
                if 'InvalidObjectState' in error_str or 'storage class' in error_str.lower():
                    # ストレージクラスを確認
                    try:
                        head_response = s3_client.head_object(Bucket=bucket_name, Key=object_key)
                        storage_class = head_response.get('StorageClass', 'UNKNOWN')
                        error_msg = (
                            f"このファイルは{storage_class}ストレージクラスに保存されています。\n"
                            f"ダウンロードするには、まず復元（Restore）操作が必要です。\n"
                            f"復元には数時間から数日かかる場合があります。\n\n"
                            f"詳細: {error_str}"
                        )
                    except:
                        error_msg = (
                            f"このファイルはアーカイブストレージ（Glacier/Deep Archive）に保存されています。\n"
                            f"ダウンロードするには、まず復元（Restore）操作が必要です。\n\n"
                            f"詳細: {error_str}"
                        )
                else:
                    error_msg = error_str
                
                print(f"ダウンロードエラー: {object_key}: {error_msg}")
                failed_files.append({
                    'object_key': object_key,
                    'local_path': local_file_path,
                    'error': error_msg
                })
        
        return {
            'success': True,
            'downloaded_files': downloaded_files,
            'failed_files': failed_files,
            'total_files': total_files,
            'total_size': total_size
        }
        
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'downloaded_files': downloaded_files,
            'failed_files': failed_files,
            'total_files': len(all_objects) if 'all_objects' in locals() else 0,
            'total_size': total_size
        }

def delete_object(bucket_name, object_key):
    """S3オブジェクトを削除"""
    try:
        s3_client.delete_object(Bucket=bucket_name, Key=object_key)
        return True
    except Exception as e:
        messagebox.showerror("エラー", f"削除に失敗しました: {e}")
        return False

def get_object_metadata(bucket_name, object_key):
    """オブジェクトのメタデータを取得"""
    try:
        response = s3_client.head_object(Bucket=bucket_name, Key=object_key)
        restore_status = response.get('Restore')
        restore_info = None
        
        # 復元状態を解析
        if restore_status:
            if 'ongoing-request="true"' in restore_status:
                restore_info = {'status': 'ongoing', 'message': '復元進行中'}
            elif 'ongoing-request="false"' in restore_status:
                # 復元完了、有効期限を抽出
                import re
                expiry_match = re.search(r'expiry-date="([^"]+)"', restore_status)
                expiry_date = expiry_match.group(1) if expiry_match else None
                restore_info = {'status': 'completed', 'expiry_date': expiry_date, 'message': f'復元完了（有効期限: {expiry_date}）'}
        else:
            storage_class = response.get('StorageClass', 'STANDARD')
            if storage_class in ['GLACIER', 'DEEP_ARCHIVE']:
                restore_info = {'status': 'not_restored', 'message': '復元未実行'}
        
        return {
            'size': format_size(response['ContentLength']),
            'last_modified': response['LastModified'].strftime('%Y-%m-%d %H:%M:%S'),
            'storage_class': response.get('StorageClass', 'STANDARD'),
            'content_type': response.get('ContentType', 'Unknown'),
            'etag': response.get('ETag', 'Unknown'),
            'restore_status': restore_info
        }
    except Exception as e:
        messagebox.showerror("エラー", f"メタデータの取得に失敗しました: {e}")
        return None

def restore_object(bucket_name, object_key, restore_tier='Standard', days=7):
    """S3オブジェクトを復元（Glacier/Deep Archive用）"""
    try:
        # ストレージクラスを確認
        head_response = s3_client.head_object(Bucket=bucket_name, Key=object_key)
        storage_class = head_response.get('StorageClass', 'STANDARD')
        
        # 復元リクエストのパラメータ
        # GlacierとDeep Archiveで同じパラメータ構造を使用
        restore_request = {
            'Days': days,
            'GlacierJobParameters': {
                'Tier': restore_tier  # 'Expedited', 'Standard', 'Bulk'
            }
        }
        
        # 復元リクエストを実行
        s3_client.restore_object(
            Bucket=bucket_name,
            Key=object_key,
            RestoreRequest=restore_request
        )
        
        return True
    except Exception as e:
        error_str = str(e)
        # 既に復元リクエストが存在する場合
        if 'RestoreAlreadyInProgress' in error_str or 'already in progress' in error_str.lower():
            return 'already_in_progress'
        raise e

def check_restore_status(bucket_name, object_key):
    """復元状態を確認"""
    try:
        response = s3_client.head_object(Bucket=bucket_name, Key=object_key)
        restore_status = response.get('Restore')
        storage_class = response.get('StorageClass', 'STANDARD')
        
        if not restore_status:
            if storage_class in ['GLACIER', 'DEEP_ARCHIVE']:
                return {'status': 'not_restored', 'message': '復元未実行'}
            else:
                return {'status': 'not_needed', 'message': '復元不要'}
        
        if 'ongoing-request="true"' in restore_status:
            return {'status': 'ongoing', 'message': '復元進行中'}
        elif 'ongoing-request="false"' in restore_status:
            # 有効期限を抽出
            import re
            expiry_match = re.search(r'expiry-date="([^"]+)"', restore_status)
            expiry_date = expiry_match.group(1) if expiry_match else None
            return {'status': 'completed', 'expiry_date': expiry_date, 'message': f'復元完了（有効期限: {expiry_date}）'}
        else:
            return {'status': 'unknown', 'message': '状態不明'}
    except Exception as e:
        return {'status': 'error', 'message': f'エラー: {str(e)}'}

# 設定チェック（セキュリティ強化版）
def check_config():
    """設定の検証とセキュリティチェック"""
    warnings = []
    
    # 認証情報のチェック
    if not aws_access_key_id or not aws_secret_access_key:
        warnings.append(
            "AWS認証情報が設定されていません。\n"
            "以下のいずれかの方法で設定してください：\n"
            "1. 環境変数: AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY\n"
            "2. AWS CLI設定: aws configure\n"
            "3. config.pyファイル（非推奨）"
        )
    
    # バケット名のチェック
    if not bucket_name:
        warnings.append("S3バケット名が設定されていません。")
    
    # セキュリティ警告
    if os.path.exists('config.py'):
        warnings.append(
            "⚠️ セキュリティ警告: config.pyファイルが検出されました。\n"
            "認証情報は環境変数またはAWS CLI設定の使用を推奨します。"
        )
    
    # 警告を表示
    if warnings:
        messagebox.showwarning("設定警告", "\n\n".join(warnings))
    
    # 認証情報の形式チェック
    if aws_access_key_id and not aws_access_key_id.startswith('AKIA'):
        messagebox.showwarning(
            "認証情報警告", 
            "AWSアクセスキーの形式が正しくない可能性があります。\n"
            "正しい形式: AKIA...で始まる20文字"
        )

# シグナルで一時停止/再開
def handle_signal(signum, frame):
    global paused
    paused = not paused
    if paused:
        update_gui("一時停止中... 再開するにはボタンを押してください。")
    else:
        update_gui("再開中...")

# GUIの更新
def update_gui(message):
    status_label.config(text=message)
    root.update_idletasks()

# ローカルディレクトリ内のファイルをS3にアップロード
def upload_files(directory, s3_path_prefix, storage_class):
    global paused, cancel_backup
    
    if not os.path.exists(directory):
        raise Exception(f"ディレクトリが存在しません: {directory}")
    
    # バケット名を動的に取得
    bucket_name_input = bucket_combo_backup.get().strip()
    
    files_count = 0
    total_files = sum([len(files) for _, _, files in os.walk(directory)])
    
    update_gui(f"合計 {total_files} ファイルをバックアップします...")
    
    for root_dir, dirs, files in os.walk(directory):
        for file in files:
            if cancel_backup:
                return files_count
                
            local_path = os.path.join(root_dir, file)
            relative_path = os.path.relpath(local_path, directory)
            s3_path = f'{s3_path_prefix}/{relative_path}'
            
            # ファイルのアップロード（リトライ機能付き）
            upload_success = False
            initial_retry_count = 0
            extended_retry_count = 0
            
            while not upload_success and not cancel_backup:
                try:
                    # GUIの更新（メインスレッドで実行）
                    root.after(0, update_gui, f"アップロード中 ({files_count+1}/{total_files}): {relative_path}")
                    print(f"アップロード中: {s3_path}")
                    
                    # 一時停止を確認
                    while paused and not cancel_backup:
                        time.sleep(0.5)
                    
                    if cancel_backup:
                        return files_count
                    
                    # S3にアップロード
                    s3_client.upload_file(
                        local_path, 
                        bucket_name_input, 
                        s3_path, 
                        Config=config,
                        ExtraArgs={'StorageClass': storage_class}
                    )
                    files_count += 1
                    upload_success = True
                    print(f"{s3_path} のアップロードが完了しました。ストレージクラス: {storage_class}")
                    
                except Exception as e:
                    if initial_retry_count < 5:  # 最初の5回は30秒間隔
                        initial_retry_count += 1
                        wait_time = 30
                        message = f"リトライ {initial_retry_count}/5 (30秒間隔): {relative_path}"
                    else:  # それ以降は10分間隔で無限リトライ
                        extended_retry_count += 1
                        wait_time = 600  # 10分
                        message = f"拡張リトライ {extended_retry_count} (10分間隔): {relative_path}"
                    
                    print(f"{message} - エラー: {str(e)}")
                    root.after(0, update_gui, f"接続エラー - {message}")
                    
                    # キャンセルされていなければ待機してリトライ
                    if not cancel_backup:
                        # 待機時間のカウントダウン表示
                        for i in range(wait_time):
                            if cancel_backup:
                                return files_count
                            if i % 5 == 0:  # 5秒ごとにメッセージ更新
                                remaining = wait_time - i
                                if initial_retry_count < 5:
                                    root.after(0, update_gui, 
                                        f"次のリトライまで {remaining} 秒... (通常リトライ {initial_retry_count}/5)")
                                else:
                                    root.after(0, update_gui, 
                                        f"次のリトライまで {remaining} 秒... (拡張リトライ {extended_retry_count}回目)")
                            time.sleep(1)
    
    return files_count

# バックアップ処理を別スレッドで実行
def backup_worker():
    global upload_dir, cancel_backup
    
    s3_path_prefix = s3_path_entry.get()  # 入力されたS3パス
    storage_class_key = selected_storage_class.get()
    storage_class = storage_classes[storage_class_key]  # 選択されたストレージクラス
    
    try:
        files_count = upload_files(upload_dir, s3_path_prefix, storage_class)
        if cancel_backup:
            root.after(0, update_gui, "バックアップがキャンセルされました。")
            root.after(0, lambda: messagebox.showinfo("キャンセル", "バックアップがキャンセルされました。"))
        else:
            root.after(0, update_gui, f"バックアップが完了しました！ {files_count}ファイルをアップロードしました。")
            root.after(0, lambda: messagebox.showinfo("完了", f"バックアップが完了しました！\n{files_count}ファイルをアップロードしました。\n保存方法: {storage_class_key}"))
    except Exception as e:
        root.after(0, update_gui, f"エラーが発生しました: {e}")
        root.after(0, lambda: messagebox.showerror("エラー", f"エラーが発生しました: {e}"))
    
    # ボタンの状態を元に戻す
    root.after(0, lambda: start_button.config(state=tk.NORMAL))
    root.after(0, lambda: cancel_button.config(state=tk.DISABLED))

# GUIの初期設定
def start_backup():
    global upload_dir, backup_thread, cancel_backup, s3_client
    
    # バケット名の確認
    bucket_name_input = bucket_combo_backup.get().strip()
    if not bucket_name_input:
        update_gui("S3バケットを選択してください。")
        messagebox.showwarning("警告", "S3バケットを選択してください。")
        return
    
    # バケットへのアクセス権限を確認
    if not validate_bucket_access(bucket_name_input):
        return
    
    # バックアップ元ディレクトリの確認
    if not upload_dir:
        update_gui("バックアップ元フォルダを選択してください。")
        messagebox.showwarning("警告", "バックアップ元フォルダを選択してください。")
        return
    
    # S3パスの確認
    s3_path_prefix = s3_path_entry.get()  # 入力されたS3パス
    if not s3_path_prefix:
        update_gui("S3保存先フォルダを指定してください。")
        messagebox.showwarning("警告", "S3保存先フォルダを指定してください。")
        return
    
    # ストレージクラスの確認
    if not selected_storage_class.get():
        update_gui("保存方法を選択してください。")
        messagebox.showwarning("警告", "保存方法を選択してください。")
        return

    # S3クライアントを動的に作成
    try:
        if aws_access_key_id and aws_secret_access_key:
            s3_client = boto3.client('s3', 
                                     aws_access_key_id=aws_access_key_id, 
                                     aws_secret_access_key=aws_secret_access_key)
        else:
            s3_client = boto3.client('s3')
    except Exception as e:
        update_gui(f"S3クライアントの作成に失敗しました: {e}")
        messagebox.showerror("エラー", f"S3クライアントの作成に失敗しました: {e}")
        return

    # バックアップ開始
    update_gui("バックアップを開始します...")
    start_button.config(state=tk.DISABLED)  # バックアップ中はボタンを無効化
    cancel_button.config(state=tk.NORMAL)   # キャンセルボタンを有効化
    
    # キャンセルフラグをリセット
    cancel_backup = False
    
    # 別スレッドでバックアップを実行
    backup_thread = threading.Thread(target=backup_worker)
    backup_thread.daemon = True
    backup_thread.start()

def cancel_backup_process():
    global cancel_backup
    if messagebox.askyesno("確認", "バックアップをキャンセルしますか？"):
        cancel_backup = True
        update_gui("バックアップをキャンセル中...")

def toggle_pause():
    global paused
    paused = not paused
    if paused:
        update_gui("一時停止中... 再開するにはボタンを押してください。")
    else:
        update_gui("再開中...")

# バックアップ元フォルダの選択ダイアログ
def select_local_dir():
    global upload_dir
    # エクスプローラーを使って、バックアップ元のフォルダを選択
    folder_path = filedialog.askdirectory(title="バックアップ元フォルダを選択")
    if folder_path:
        upload_dir = folder_path
        local_dir_entry.delete(0, tk.END)
        local_dir_entry.insert(0, folder_path)
        
        # フォルダ名を取得してS3パスに設定
        folder_name = os.path.basename(folder_path)
        s3_path_entry.delete(0, tk.END)
        s3_path_entry.insert(0, folder_name)
        
        update_gui(f"バックアップ元フォルダ: {folder_path}")

# バケット内のパス選択ダイアログ
def select_s3_path():
    # S3保存先パスを入力
    folder_path = filedialog.askdirectory(title="S3保存先フォルダを選択")  # フォルダ選択ダイアログ
    if folder_path:
        s3_path_entry.delete(0, tk.END)  # 既存のパスを消去
        s3_path_entry.insert(0, folder_path)  # 選択したパスを入力フィールドに設定

# メインのタブコントロールを作成
notebook = ttk.Notebook(root)
notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

# バックアップタブ
backup_frame = ttk.Frame(notebook)
notebook.add(backup_frame, text="バックアップ")

# ブラウザタブ
browser_frame = ttk.Frame(notebook)
notebook.add(browser_frame, text="S3ブラウザ")

# === バックアップタブの内容 ===
# ステータスラベル
status_label = tk.Label(backup_frame, text="バックアップツールへようこそ！", font=("Arial", 14))
status_label.pack(pady=10)

# S3バケット選択（ドロップダウン + 手動入力）
bucket_selection_frame = tk.Frame(backup_frame)
bucket_selection_frame.pack(pady=5)

bucket_label = tk.Label(bucket_selection_frame, text="S3バケット:", font=("Arial", 12))
bucket_label.pack(side=tk.LEFT, padx=5)

bucket_combo_backup = ttk.Combobox(bucket_selection_frame, font=("Arial", 12), width=25)
bucket_combo_backup.pack(side=tk.LEFT, padx=5)

refresh_buckets_backup_button = tk.Button(bucket_selection_frame, text="更新", font=("Arial", 10), command=lambda: refresh_buckets_backup())
refresh_buckets_backup_button.pack(side=tk.LEFT, padx=5)

# バケット一覧を取得して設定
def refresh_buckets_backup():
    """バックアップタブ用のバケット一覧更新（非同期版）"""
    # ローディング表示
    bucket_combo_backup['values'] = ['読み込み中...']
    bucket_combo_backup.current(0)
    refresh_buckets_backup_button.config(state=tk.DISABLED, text="読み込み中...")
    
    def on_buckets_loaded(buckets):
        """バケット一覧読み込み完了時のコールバック"""
        bucket_combo_backup['values'] = buckets
        refresh_buckets_backup_button.config(state=tk.NORMAL, text="更新")
        
        if buckets and not bucket_combo_backup.get():
            bucket_combo_backup.current(0)
        update_gui(f"バケット一覧を更新しました（{len(buckets)}個）")
    
    # 非同期でバケット一覧を取得
    list_buckets_async(on_buckets_loaded)

def validate_bucket_access(bucket_name):
    """バケットへのアクセス権限を確認"""
    try:
        # バケットの存在確認とアクセス権限チェック
        s3_client.head_bucket(Bucket=bucket_name)
        return True
    except Exception as e:
        messagebox.showerror("エラー", f"バケット '{bucket_name}' へのアクセスに失敗しました: {e}")
        return False

# 初期バケット名設定
if bucket_name:
    bucket_combo_backup.set(bucket_name)

# バックアップ元フォルダ選択用のエントリーフィールド
local_dir_label = tk.Label(backup_frame, text="バックアップ元フォルダ:", font=("Arial", 12))
local_dir_label.pack(pady=5)

local_dir_entry = tk.Entry(backup_frame, font=("Arial", 12), width=30)
local_dir_entry.pack(pady=5)

# バックアップ元フォルダ選択ボタン
local_dir_button = tk.Button(backup_frame, text="フォルダ選択", font=("Arial", 12), command=select_local_dir)
local_dir_button.pack(pady=5)

# バケット内の保存先パス選択用のエントリーフィールド
s3_path_label = tk.Label(backup_frame, text="S3保存先フォルダ:", font=("Arial", 12))
s3_path_label.pack(pady=5)

s3_path_entry = tk.Entry(backup_frame, font=("Arial", 12), width=30)
s3_path_entry.pack(pady=5)

# S3フォルダ選択ボタン
select_button = tk.Button(backup_frame, text="フォルダ選択", font=("Arial", 12), command=select_s3_path)
select_button.pack(pady=5)

# ストレージクラス選択用のラジオボタン
storage_class_label = tk.Label(backup_frame, text="保存方法:", font=("Arial", 12))
storage_class_label.pack(pady=5)

# ラジオボタンを配置するフレーム
storage_frame = tk.Frame(backup_frame)
storage_frame.pack(pady=5)

# デフォルト値を設定
selected_storage_class.set(list(storage_classes.keys())[0])

# ラジオボタンを作成
for i, storage_class in enumerate(storage_classes.keys()):
    # ストレージクラス名を取得
    storage_class_name = storage_classes[storage_class]
    # テキストにストレージクラス名を先頭に追加
    display_text = f"{storage_class_name}：{storage_class}"
    
    rb = tk.Radiobutton(
        storage_frame, 
        text=display_text,
        variable=selected_storage_class,
        value=storage_class,
        font=("Arial", 11)
    )
    rb.pack(anchor=tk.W, pady=2)

# ボタンフレーム
button_frame = tk.Frame(backup_frame)
button_frame.pack(pady=10)

# バックアップ開始ボタン
start_button = tk.Button(button_frame, text="バックアップ開始", font=("Arial", 12), command=start_backup)
start_button.pack(side=tk.LEFT, padx=5)

# キャンセルボタン
cancel_button = tk.Button(button_frame, text="キャンセル", font=("Arial", 12), command=cancel_backup_process, state=tk.DISABLED)
cancel_button.pack(side=tk.LEFT, padx=5)

# 一時停止/再開ボタン
pause_button = tk.Button(button_frame, text="一時停止/再開", font=("Arial", 12), command=toggle_pause)
pause_button.pack(side=tk.LEFT, padx=5)

# === S3ブラウザタブの内容 ===
# ブラウザ用のフレーム
browser_top_frame = tk.Frame(browser_frame)
browser_top_frame.pack(fill=tk.X, padx=10, pady=5)

# バケット選択
bucket_label_browser = tk.Label(browser_top_frame, text="バケット:", font=("Arial", 12))
bucket_label_browser.pack(side=tk.LEFT, padx=5)

bucket_combo = ttk.Combobox(browser_top_frame, font=("Arial", 12), width=20)
bucket_combo.pack(side=tk.LEFT, padx=5)
bucket_combo.bind('<<ComboboxSelected>>', lambda event: on_bucket_selected())

refresh_buckets_button = tk.Button(browser_top_frame, text="更新", font=("Arial", 10), command=lambda: refresh_buckets())
refresh_buckets_button.pack(side=tk.LEFT, padx=5)

# パス表示
path_label = tk.Label(browser_top_frame, text="パス:", font=("Arial", 12))
path_label.pack(side=tk.LEFT, padx=(20, 5))

path_entry = tk.Entry(browser_top_frame, font=("Arial", 12), width=30)
path_entry.pack(side=tk.LEFT, padx=5)

# 検索機能
search_label = tk.Label(browser_top_frame, text="検索:", font=("Arial", 12))
search_label.pack(side=tk.LEFT, padx=(20, 5))

search_entry = tk.Entry(browser_top_frame, font=("Arial", 12), width=20)
search_entry.pack(side=tk.LEFT, padx=5)

search_button = tk.Button(browser_top_frame, text="検索", font=("Arial", 10), command=lambda: search_objects())
search_button.pack(side=tk.LEFT, padx=5)

# オブジェクト一覧用のTreeview
tree_frame = tk.Frame(browser_frame)
tree_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

# Treeviewの作成
columns = ('name', 'size', 'last_modified', 'storage_class')
tree = ttk.Treeview(tree_frame, columns=columns, show='tree headings', height=15)

# 列の設定
tree.heading('#0', text='名前', anchor='w')
tree.heading('name', text='名前', anchor='w')
tree.heading('size', text='サイズ', anchor='w')
tree.heading('last_modified', text='最終更新', anchor='w')
tree.heading('storage_class', text='ストレージクラス', anchor='w')

tree.column('#0', width=300, minwidth=200)
tree.column('name', width=300, minwidth=200)
tree.column('size', width=100, minwidth=80)
tree.column('last_modified', width=150, minwidth=120)
tree.column('storage_class', width=120, minwidth=100)

# スクロールバー
scrollbar = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=tree.yview)
tree.configure(yscrollcommand=scrollbar.set)

tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

# ブラウザ用のボタンフレーム
browser_button_frame = tk.Frame(browser_frame)
browser_button_frame.pack(fill=tk.X, padx=10, pady=5)

# ブラウザ用のボタン
refresh_button = tk.Button(browser_button_frame, text="更新", font=("Arial", 12), command=lambda: refresh_objects_async())
refresh_button.pack(side=tk.LEFT, padx=5)

download_button = tk.Button(browser_button_frame, text="ダウンロード", font=("Arial", 12), command=lambda: download_selected())
download_button.pack(side=tk.LEFT, padx=5)

delete_button = tk.Button(browser_button_frame, text="削除", font=("Arial", 12), command=lambda: delete_selected())
delete_button.pack(side=tk.LEFT, padx=5)

info_button = tk.Button(browser_button_frame, text="詳細情報", font=("Arial", 12), command=lambda: show_object_info())
info_button.pack(side=tk.LEFT, padx=5)

restore_button = tk.Button(browser_button_frame, text="復元", font=("Arial", 12), command=lambda: restore_selected())
restore_button.pack(side=tk.LEFT, padx=5)

history_button = tk.Button(browser_button_frame, text="ダウンロード履歴", font=("Arial", 12), command=lambda: show_download_history())
history_button.pack(side=tk.LEFT, padx=5)

# プログレスバー（非表示状態で初期化）
progress_frame = tk.Frame(browser_frame)
progress_frame.pack(fill=tk.X, padx=10, pady=2)

progress_bar = ttk.Progressbar(progress_frame, mode='indeterminate')
progress_label = tk.Label(progress_frame, text="", font=("Arial", 10))

# キャンセルボタン
cancel_load_button = tk.Button(browser_button_frame, text="キャンセル", font=("Arial", 12), 
                              command=lambda: cancel_object_loading(), state=tk.DISABLED)
cancel_load_button.pack(side=tk.LEFT, padx=5)

# ブラウザ用のイベントハンドラー
def on_bucket_selected():
    """バケットが選択された時の処理"""
    selected_bucket = bucket_combo.get()
    if selected_bucket:
        global current_bucket
        current_bucket = selected_bucket
        # パスをリセット
        path_entry.delete(0, tk.END)
        # オブジェクト一覧を更新
        refresh_objects()

def refresh_buckets():
    """バケット一覧を更新（非同期版）"""
    # ローディング表示
    bucket_combo['values'] = ['読み込み中...']
    bucket_combo.current(0)
    refresh_buckets_button.config(state=tk.DISABLED, text="読み込み中...")
    
    def on_buckets_loaded(buckets):
        """バケット一覧読み込み完了時のコールバック"""
        bucket_combo['values'] = buckets
        refresh_buckets_button.config(state=tk.NORMAL, text="更新")
        
        if buckets:
            bucket_combo.current(0)
            global current_bucket
            current_bucket = buckets[0]
            # パスをリセット
            path_entry.delete(0, tk.END)
            # オブジェクト一覧も非同期で読み込み
            refresh_objects_async()
    
    # 非同期でバケット一覧を取得
    list_buckets_async(on_buckets_loaded)

def refresh_objects():
    """オブジェクト一覧を更新（同期版）"""
    if not current_bucket:
        return
    
    global current_path, object_list
    current_path = path_entry.get()
    
    try:
        object_list = list_objects(current_bucket, current_path)
        
        # Treeviewをクリア
        for item in tree.get_children():
            tree.delete(item)
        
        # オブジェクトをTreeviewに追加
        for obj in object_list:
            if obj['type'] == 'folder':
                tree.insert('', 'end', text=f"📁 {obj['name']}", values=(
                    obj['name'], obj['size'], obj['last_modified'], obj['storage_class']
                ))
            else:
                tree.insert('', 'end', text=f"📄 {obj['name']}", values=(
                    obj['name'], obj['size'], obj['last_modified'], obj['storage_class']
                ))
        
        # ステータス表示（オプション）
        print(f"バケット: {current_bucket}, パス: {current_path or '/'}, オブジェクト数: {len(object_list)}")
        
    except Exception as e:
        messagebox.showerror("エラー", f"オブジェクト一覧の取得に失敗しました: {e}")

def refresh_objects_async():
    """オブジェクト一覧を非同期で更新（大量データ対応）"""
    global loading_cancelled, loading_thread
    
    if not current_bucket:
        return
    
    # キャンセルフラグをリセット
    loading_cancelled = False
    
    # ローディング表示
    for item in tree.get_children():
        tree.delete(item)
    tree.insert('', 'end', text="📂 読み込み中...", values=("読み込み中...", "", "", ""))
    refresh_button.config(state=tk.DISABLED, text="読み込み中...")
    cancel_load_button.config(state=tk.NORMAL)
    
    # プログレスバーを表示
    progress_bar.pack(fill=tk.X, pady=2)
    progress_label.pack(pady=2)
    progress_bar.start()
    progress_label.config(text="オブジェクト一覧を読み込み中...")
    
    def worker():
        try:
            global current_path, object_list, loading_cancelled
            current_path = path_entry.get()
            
            # 段階的読み込み（最初は1000個、必要に応じて追加読み込み）
            max_items = 1000  # 最初は1000個まで
            object_list = list_objects(current_bucket, current_path, max_items)
            
            if loading_cancelled:
                return
            
            # GUIを更新（メインスレッドで実行）
            def update_gui():
                # プログレスバーを非表示
                progress_bar.stop()
                progress_bar.pack_forget()
                progress_label.pack_forget()
                
                # Treeviewをクリア
                for item in tree.get_children():
                    tree.delete(item)
                
                # オブジェクトをTreeviewに追加
                for obj in object_list:
                    if obj['type'] == 'folder':
                        tree.insert('', 'end', text=f"📁 {obj['name']}", values=(
                            obj['name'], obj['size'], obj['last_modified'], obj['storage_class']
                        ))
                    else:
                        tree.insert('', 'end', text=f"📄 {obj['name']}", values=(
                            obj['name'], obj['size'], obj['last_modified'], obj['storage_class']
                        ))
                
                # 大量データの場合は情報と追加読み込みボタンを表示
                if len(object_list) >= 1000:
                    tree.insert('', 'end', text="ℹ️ 情報", values=(
                        f"最初の{len(object_list)}個を表示中（全オブジェクトを読み込むには「さらに読み込み」をクリック）", "", "", ""
                    ))
                
                refresh_button.config(state=tk.NORMAL, text="更新")
                cancel_load_button.config(state=tk.DISABLED)
                print(f"バケット: {current_bucket}, パス: {current_path or '/'}, オブジェクト数: {len(object_list)}")
            
            root.after(0, update_gui)
            
        except Exception as e:
            def show_error():
                # プログレスバーを非表示
                progress_bar.stop()
                progress_bar.pack_forget()
                progress_label.pack_forget()
                
                for item in tree.get_children():
                    tree.delete(item)
                tree.insert('', 'end', text="❌ エラー", values=("エラー", "", "", ""))
                refresh_button.config(state=tk.NORMAL, text="更新")
                cancel_load_button.config(state=tk.DISABLED)
                messagebox.showerror("エラー", f"オブジェクト一覧の取得に失敗しました: {e}")
            
            root.after(0, show_error)
    
    loading_thread = threading.Thread(target=worker)
    loading_thread.daemon = True
    loading_thread.start()

def cancel_object_loading():
    """オブジェクト読み込みをキャンセル"""
    global loading_cancelled
    loading_cancelled = True
    
    # プログレスバーを非表示
    progress_bar.stop()
    progress_bar.pack_forget()
    progress_label.pack_forget()
    
    # ボタンを元に戻す
    refresh_button.config(state=tk.NORMAL, text="更新")
    cancel_load_button.config(state=tk.DISABLED)
    
    # キャンセルメッセージを表示
    for item in tree.get_children():
        tree.delete(item)
    tree.insert('', 'end', text="❌ キャンセル", values=("読み込みがキャンセルされました", "", "", ""))
    
    print("オブジェクト読み込みをキャンセルしました")

def search_objects():
    """オブジェクトを検索"""
    if not current_bucket:
        messagebox.showwarning("警告", "バケットを選択してください。")
        return
    
    search_term = search_entry.get().lower()
    if not search_term:
        refresh_objects()
        return
    
    try:
        global current_path, object_list
        current_path = path_entry.get()
        all_objects = list_objects(current_bucket, current_path)
        
        # 検索結果をフィルタリング
        filtered_objects = [obj for obj in all_objects if search_term in obj['name'].lower()]
        
        # Treeviewをクリア
        for item in tree.get_children():
            tree.delete(item)
        
        # フィルタリングされたオブジェクトをTreeviewに追加
        for obj in filtered_objects:
            if obj['type'] == 'folder':
                tree.insert('', 'end', text=f"📁 {obj['name']}", values=(
                    obj['name'], obj['size'], obj['last_modified'], obj['storage_class']
                ))
            else:
                tree.insert('', 'end', text=f"📄 {obj['name']}", values=(
                    obj['name'], obj['size'], obj['last_modified'], obj['storage_class']
                ))
        
        print(f"検索結果: '{search_term}' -> {len(filtered_objects)}件")
        
    except Exception as e:
        messagebox.showerror("エラー", f"検索に失敗しました: {e}")

def download_selected():
    """選択されたオブジェクトをダウンロード"""
    if not current_bucket:
        messagebox.showwarning("警告", "バケットを選択してください。")
        return
        
    selected_item = tree.selection()
    if not selected_item:
        messagebox.showwarning("警告", "ダウンロードするオブジェクトを選択してください。")
        return
    
    item = tree.item(selected_item[0])
    obj_name = item['values'][0]
    
    # オブジェクトのパスとタイプを取得
    obj_path = None
    obj_type = None
    for obj in object_list:
        if obj['name'] == obj_name:
            obj_path = obj['path']
            obj_type = obj['type']
            break
    
    if not obj_path:
        messagebox.showerror("エラー", "オブジェクトのパスを取得できませんでした。")
        return
    
    # フォルダの場合はフォルダ全体をダウンロード
    if obj_type == 'folder':
        # 保存先フォルダを選択
        download_dir = filedialog.askdirectory(
            title="ダウンロード先フォルダを選択"
        )
        
        if not download_dir:
            return
        
        # フォルダ名を使用してローカルパスを作成
        folder_name = obj_name.rstrip('/')
        local_base_path = os.path.join(download_dir, folder_name)
        
        # プログレスウィンドウを作成
        progress_window = tk.Toplevel(root)
        progress_window.title("フォルダダウンロード中")
        progress_window.geometry("600x200")
        progress_window.transient(root)
        progress_window.grab_set()
        
        # プログレスバー
        progress_frame = tk.Frame(progress_window)
        progress_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
        
        progress_label = tk.Label(progress_frame, text="準備中...", font=("Arial", 10))
        progress_label.pack(pady=10)
        
        progress_bar = ttk.Progressbar(progress_frame, mode='determinate', maximum=100)
        progress_bar.pack(fill=tk.X, pady=10)
        
        status_label = tk.Label(progress_frame, text="", font=("Arial", 9), wraplength=550)
        status_label.pack(pady=5)
        
        cancel_download = False
        
        def cancel_button_click():
            nonlocal cancel_download
            if messagebox.askyesno("確認", "ダウンロードをキャンセルしますか？"):
                cancel_download = True
                cancel_btn.config(state=tk.DISABLED)
                status_label.config(text="キャンセル中...")
        
        cancel_btn = tk.Button(progress_frame, text="キャンセル", command=cancel_button_click)
        cancel_btn.pack(pady=10)
        
        def update_progress(current, total, filename):
            """プログレスを更新"""
            if cancel_download:
                return False
            progress = int((current / total) * 100) if total > 0 else 0
            progress_bar['value'] = progress
            progress_label.config(text=f"ダウンロード中: {current}/{total} ファイル")
            status_label.config(text=f"現在のファイル: {filename}")
            progress_window.update()
            return not cancel_download
        
        def download_worker():
            """ダウンロードを別スレッドで実行"""
            try:
                # フォルダプレフィックスを取得（末尾に/を追加）
                folder_prefix = obj_path if obj_path.endswith('/') else obj_path + '/'
                
                result = download_folder(
                    current_bucket,
                    folder_prefix,
                    local_base_path,
                    progress_callback=update_progress
                )
                
                # メインスレッドで結果を処理
                root.after(0, lambda: handle_download_result(result, progress_window, obj_name, local_base_path))
                
            except Exception as e:
                root.after(0, lambda: handle_download_error(e, progress_window))
        
        # ダウンロードを別スレッドで開始
        download_thread = threading.Thread(target=download_worker)
        download_thread.daemon = True
        download_thread.start()
        
    else:
        # ファイルの場合は従来通り
        # ファイル名だけを取得（パス区切り文字を考慮）
        # Windowsのパス区切り文字（\）とS3のパス区切り文字（/）の両方に対応
        # 両方のパス区切り文字を統一してからbasenameを取得
        normalized_name = obj_name.replace('/', os.sep).replace('\\', os.sep)
        file_name_only = os.path.basename(normalized_name)
        
        file_path = filedialog.asksaveasfilename(
            title="ダウンロード先を選択",
            initialfile=file_name_only
        )
        
        if file_path:
            download_result = download_object(current_bucket, obj_path, file_path)
            
            if download_result == 'skipped':
                # ファイルが既に存在する場合
                messagebox.showinfo(
                    "スキップ",
                    f"{obj_name} は既に存在するため、スキップしました。\n\n"
                    f"保存先: {file_path}"
                )
            elif download_result:
                # ダウンロード完了メッセージ（保存先を含む）
                file_size = os.path.getsize(file_path)
                file_size_str = format_size(file_size)
                
                # ダウンロード履歴に記録
                download_record = {
                    'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    'bucket': current_bucket,
                    'object_name': obj_name,
                    'object_path': obj_path,
                    'local_path': file_path,
                    'file_size': file_size_str
                }
                download_history.append(download_record)
                
                result = messagebox.askyesno(
                    "ダウンロード完了", 
                    f"{obj_name} をダウンロードしました。\n\n"
                    f"保存先: {file_path}\n"
                    f"ファイルサイズ: {file_size_str}\n\n"
                    f"ファイルを開きますか？"
                )
                
                if result:
                    # ファイルを開く
                    try:
                        os.startfile(file_path)  # Windows
                    except AttributeError:
                        try:
                            import subprocess
                            subprocess.run(['open', file_path])  # macOS
                        except:
                            try:
                                subprocess.run(['xdg-open', file_path])  # Linux
                            except:
                                pass

def handle_download_result(result, progress_window, folder_name, local_base_path):
    """フォルダダウンロード結果を処理"""
    progress_window.destroy()
    
    # キャンセルされた場合
    if result.get('cancelled', False):
        downloaded_count = len(result['downloaded_files'])
        if downloaded_count > 0:
            total_size_str = format_size(result['total_size'])
            messagebox.showinfo(
                "ダウンロードキャンセル",
                f"ダウンロードがキャンセルされました。\n\n"
                f"既にダウンロードされたファイル: {downloaded_count} ファイル\n"
                f"保存先: {local_base_path}"
            )
        else:
            messagebox.showinfo("ダウンロードキャンセル", "ダウンロードがキャンセルされました。")
        return
    
    if result['success']:
        total_files = result['total_files']
        all_downloaded = result['downloaded_files']
        
        # スキップされたファイルと実際にダウンロードされたファイルを分ける
        skipped_files = [f for f in all_downloaded if f.get('skipped', False)]
        actually_downloaded = [f for f in all_downloaded if not f.get('skipped', False)]
        
        downloaded_count = len(actually_downloaded)
        skipped_count = len(skipped_files)
        failed_count = len(result['failed_files'])
        total_size_str = format_size(result['total_size'])
        
        # ダウンロード履歴に記録
        download_record = {
            'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'bucket': current_bucket,
            'object_name': folder_name,
            'object_path': folder_name,
            'local_path': local_base_path,
            'file_size': total_size_str
        }
        download_history.append(download_record)
        
        message = (
            f"フォルダ '{folder_name}' のダウンロードが完了しました。\n\n"
            f"保存先: {local_base_path}\n"
            f"ダウンロード成功: {downloaded_count}/{total_files} ファイル\n"
        )
        
        if skipped_count > 0:
            message += f"スキップ: {skipped_count} ファイル（既に存在）\n"
        
        message += f"合計サイズ: {total_size_str}"
        
        if failed_count > 0:
            message += f"\n\n失敗: {failed_count} ファイル"
            messagebox.showwarning("ダウンロード完了（一部失敗）", message)
        else:
            result = messagebox.askyesno("ダウンロード完了", message + "\n\nフォルダを開きますか？")
            if result:
                try:
                    os.startfile(local_base_path)  # Windows
                except AttributeError:
                    try:
                        import subprocess
                        subprocess.run(['open', local_base_path])  # macOS
                    except:
                        try:
                            subprocess.run(['xdg-open', local_base_path])  # Linux
                        except:
                            pass
    else:
        messagebox.showerror("エラー", f"ダウンロードに失敗しました: {result.get('error', '不明なエラー')}")

def handle_download_error(error, progress_window):
    """ダウンロードエラーを処理"""
    progress_window.destroy()
    messagebox.showerror("エラー", f"ダウンロード中にエラーが発生しました: {error}")

def delete_selected():
    """選択されたオブジェクトを削除"""
    if not current_bucket:
        messagebox.showwarning("警告", "バケットを選択してください。")
        return
        
    selected_item = tree.selection()
    if not selected_item:
        messagebox.showwarning("警告", "削除するオブジェクトを選択してください。")
        return
    
    item = tree.item(selected_item[0])
    obj_name = item['values'][0]
    
    # 確認ダイアログ
    if messagebox.askyesno("確認", f"{obj_name} を削除しますか？"):
        # オブジェクトのパスを取得
        obj_path = None
        for obj in object_list:
            if obj['name'] == obj_name:
                obj_path = obj['path']
                break
        
        if obj_path:
            if delete_object(current_bucket, obj_path):
                messagebox.showinfo("成功", f"{obj_name} を削除しました。")
                refresh_objects()

def show_object_info():
    """選択されたオブジェクトの詳細情報を表示"""
    if not current_bucket:
        messagebox.showwarning("警告", "バケットを選択してください。")
        return
        
    selected_item = tree.selection()
    if not selected_item:
        messagebox.showwarning("警告", "詳細情報を表示するオブジェクトを選択してください。")
        return
    
    item = tree.item(selected_item[0])
    obj_name = item['values'][0]
    
    # フォルダの場合は警告
    if obj_name in [obj['name'] for obj in object_list if obj['type'] == 'folder']:
        messagebox.showwarning("警告", "フォルダの詳細情報は表示できません。")
        return
    
    # オブジェクトのパスを取得
    obj_path = None
    for obj in object_list:
        if obj['name'] == obj_name:
            obj_path = obj['path']
            break
    
    if obj_path:
        metadata = get_object_metadata(current_bucket, obj_path)
        if metadata:
            info_text = f"""オブジェクト詳細情報

名前: {obj_name}
パス: {obj_path}
サイズ: {metadata['size']}
最終更新: {metadata['last_modified']}
ストレージクラス: {metadata['storage_class']}
コンテンツタイプ: {metadata['content_type']}
ETag: {metadata['etag']}"""
            
            # 復元状態を追加
            if metadata.get('restore_status'):
                restore_info = metadata['restore_status']
                info_text += f"\n復元状態: {restore_info['message']}"
            
            messagebox.showinfo("オブジェクト詳細情報", info_text)

# 復元進捗管理用のグローバル変数
restore_monitoring = {}  # {object_key: {'window': window, 'thread': thread, 'cancelled': False}}

def restore_selected():
    """選択されたオブジェクトを復元"""
    if not current_bucket:
        messagebox.showwarning("警告", "バケットを選択してください。")
        return
        
    selected_item = tree.selection()
    if not selected_item:
        messagebox.showwarning("警告", "復元するオブジェクトを選択してください。")
        return
    
    item = tree.item(selected_item[0])
    obj_name = item['values'][0]
    
    # オブジェクトのパスとタイプを取得
    obj_path = None
    obj_type = None
    for obj in object_list:
        if obj['name'] == obj_name:
            obj_path = obj['path']
            obj_type = obj['type']
            break
    
    if not obj_path:
        messagebox.showerror("エラー", "オブジェクトのパスを取得できませんでした。")
        return
    
    # フォルダの場合は一括復元
    if obj_type == 'folder':
        restore_folder_batch(current_bucket, obj_path, obj_name)
        return
    
    # ストレージクラスと復元状態を確認
    try:
        head_response = s3_client.head_object(Bucket=current_bucket, Key=obj_path)
        storage_class = head_response.get('StorageClass', 'STANDARD')
        restore_status = head_response.get('Restore')
        
        # 標準ストレージクラスの場合は復元不要
        if storage_class not in ['GLACIER', 'DEEP_ARCHIVE']:
            messagebox.showinfo("情報", f"このファイルは{storage_class}ストレージクラスです。復元は不要です。")
            return
        
        # 既に復元済みか確認
        if restore_status and 'ongoing-request="false"' in restore_status:
            import re
            expiry_match = re.search(r'expiry-date="([^"]+)"', restore_status)
            expiry_date = expiry_match.group(1) if expiry_match else None
            messagebox.showinfo("情報", f"このファイルは既に復元済みです。\n有効期限: {expiry_date}")
            return
        
        # 復元中の場合は進捗ウィンドウを表示
        if restore_status and 'ongoing-request="true"' in restore_status:
            if obj_path in restore_monitoring:
                messagebox.showinfo("情報", "このファイルの復元は既に進行中です。")
            else:
                show_restore_progress_window(current_bucket, obj_path, obj_name)
            return
        
    except Exception as e:
        messagebox.showerror("エラー", f"オブジェクト情報の取得に失敗しました: {e}")
        return
    
    # 復元タイプを選択するダイアログ
    restore_window = tk.Toplevel(root)
    restore_window.title("復元操作")
    restore_window.geometry("550x450")
    restore_window.transient(root)
    restore_window.grab_set()
    
    # 情報表示
    info_frame = tk.Frame(restore_window)
    info_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
    
    tk.Label(info_frame, text=f"オブジェクト: {obj_name}", font=("Arial", 10), wraplength=450).pack(pady=5)
    tk.Label(info_frame, text=f"ストレージクラス: {storage_class}", font=("Arial", 10)).pack(pady=5)
    
    # 復元タイプ選択
    tk.Label(info_frame, text="復元タイプ:", font=("Arial", 11, "bold")).pack(pady=(10, 5))
    
    # 説明フレーム
    explanation_frame = tk.Frame(info_frame)
    explanation_frame.pack(fill=tk.X, pady=(0, 10))
    
    explanation_text = """復元タイプの説明:
• Expedited（最速）: 最も高速（1-5分）ですが、コストが高いです。緊急時に使用します。
• Standard（標準）: バランスの取れた速度とコストです。一般的な用途に適しています。
• Bulk（最安）: 最も安価ですが、復元に時間がかかります。大量データや緊急性の低い場合に適しています。"""
    
    if storage_class == 'GLACIER':
        explanation_text = """復元タイプの説明:
• Expedited（最速）: 最も高速（1-5分）ですが、コストが高いです。緊急時に使用します。
• Standard（標準）: バランスの取れた速度（3-5時間）とコストです。一般的な用途に適しています。
• Bulk（最安）: 最も安価ですが、復元に時間がかかります（5-12時間）。大量データや緊急性の低い場合に適しています。"""
    else:  # DEEP_ARCHIVE
        explanation_text = """復元タイプの説明:
• Standard（標準）: バランスの取れた速度（12時間）とコストです。一般的な用途に適しています。
• Bulk（最安）: 最も安価ですが、復元に時間がかかります（48時間）。大量データや緊急性の低い場合に適しています。"""
    
    tk.Label(explanation_frame, text=explanation_text, font=("Arial", 9), justify=tk.LEFT, 
             bg="#F0F0F0", relief=tk.SUNKEN, padx=10, pady=10, wraplength=450).pack(fill=tk.X)
    
    restore_tier_var = tk.StringVar(value="Standard")
    
    if storage_class == 'GLACIER':
        tk.Radiobutton(info_frame, text="Expedited（1-5分）", variable=restore_tier_var, value="Expedited", font=("Arial", 10)).pack(anchor=tk.W, pady=2)
        tk.Radiobutton(info_frame, text="Standard（3-5時間）", variable=restore_tier_var, value="Standard", font=("Arial", 10)).pack(anchor=tk.W, pady=2)
        tk.Radiobutton(info_frame, text="Bulk（5-12時間）", variable=restore_tier_var, value="Bulk", font=("Arial", 10)).pack(anchor=tk.W, pady=2)
    else:  # DEEP_ARCHIVE
        tk.Radiobutton(info_frame, text="Standard（12時間）", variable=restore_tier_var, value="Standard", font=("Arial", 10)).pack(anchor=tk.W, pady=2)
        tk.Radiobutton(info_frame, text="Bulk（48時間）", variable=restore_tier_var, value="Bulk", font=("Arial", 10)).pack(anchor=tk.W, pady=2)
    
    # 有効期限（日数）
    tk.Label(info_frame, text="復元後の有効期限（日数）:", font=("Arial", 10)).pack(pady=(10, 5))
    days_var = tk.StringVar(value="7")
    days_entry = tk.Entry(info_frame, textvariable=days_var, width=10, font=("Arial", 10))
    days_entry.pack(pady=5)
    
    # ボタン
    button_frame = tk.Frame(restore_window)
    button_frame.pack(fill=tk.X, padx=20, pady=10)
    
    def execute_restore():
        try:
            days = int(days_var.get())
            if days < 1 or days > 365:
                messagebox.showerror("エラー", "有効期限は1日から365日の間で指定してください。")
                return
        except ValueError:
            messagebox.showerror("エラー", "有効期限は数値で入力してください。")
            return
        
        restore_tier = restore_tier_var.get()
        restore_window.destroy()
        
        # 復元操作を実行
        try:
            result = restore_object(current_bucket, obj_path, restore_tier, days)
            if result == 'already_in_progress':
                messagebox.showinfo("情報", "このファイルの復元は既に進行中です。")
            elif result:
                messagebox.showinfo("成功", f"復元リクエストを送信しました。\n復元タイプ: {restore_tier}\n有効期限: {days}日\n\n復元には時間がかかる場合があります。進捗は「復元」ボタンから確認できます。")
                # 進捗管理ウィンドウを表示
                show_restore_progress_window(current_bucket, obj_path, obj_name)
        except Exception as e:
            messagebox.showerror("エラー", f"復元リクエストの送信に失敗しました: {e}")
    
    tk.Button(button_frame, text="復元を開始", font=("Arial", 11), command=execute_restore, bg="#4CAF50", fg="white").pack(side=tk.LEFT, padx=5)
    tk.Button(button_frame, text="キャンセル", font=("Arial", 11), command=restore_window.destroy).pack(side=tk.LEFT, padx=5)

def show_restore_progress_window(bucket_name, object_key, object_name):
    """復元進捗管理ウィンドウを表示"""
    # 既にウィンドウが開いている場合はフォーカス
    if object_key in restore_monitoring:
        restore_monitoring[object_key]['window'].lift()
        return
    
    # 進捗ウィンドウを作成
    progress_window = tk.Toplevel(root)
    progress_window.title(f"復元進捗: {object_name}")
    progress_window.geometry("600x400")
    progress_window.transient(root)
    
    # ウィンドウを閉じたときの処理（後で更新される）
    def on_closing():
        pass
    
    # 情報表示
    info_frame = tk.Frame(progress_window)
    info_frame.pack(fill=tk.X, padx=20, pady=10)
    
    tk.Label(info_frame, text=f"オブジェクト: {object_name}", font=("Arial", 11, "bold"), wraplength=550).pack(pady=5)
    tk.Label(info_frame, text=f"パス: {object_key}", font=("Arial", 9), wraplength=550, fg="gray").pack(pady=2)
    
    # 状態表示
    status_frame = tk.Frame(progress_window)
    status_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=10)
    
    status_label = tk.Label(status_frame, text="復元状態を確認中...", font=("Arial", 11))
    status_label.pack(pady=10)
    
    detail_label = tk.Label(status_frame, text="", font=("Arial", 9), wraplength=550, justify=tk.LEFT)
    detail_label.pack(pady=5)
    
    # ログ表示
    log_frame = tk.Frame(progress_window)
    log_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=10)
    
    tk.Label(log_frame, text="ログ:", font=("Arial", 10, "bold")).pack(anchor=tk.W)
    
    log_text = tk.Text(log_frame, height=10, wrap=tk.WORD, font=("Consolas", 9))
    log_scrollbar = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=log_text.yview)
    log_text.configure(yscrollcommand=log_scrollbar.set)
    
    log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    log_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
    
    def add_log(message):
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        log_text.insert(tk.END, f"[{timestamp}] {message}\n")
        log_text.see(tk.END)
        progress_window.update()
    
    # ボタン
    button_frame = tk.Frame(progress_window)
    button_frame.pack(fill=tk.X, padx=20, pady=10)
    
    # ダウンロードボタン（初期は非表示）
    download_btn = tk.Button(button_frame, text="ダウンロード", font=("Arial", 10), 
                             command=lambda: download_restored_object(bucket_name, object_key, object_name))
    
    def refresh_status():
        try:
            status = check_restore_status(bucket_name, object_key)
            status_label.config(text=status['message'])
            detail_label.config(text=f"状態: {status['status']}")
            
            if status['status'] == 'completed':
                expiry_date = status.get('expiry_date', '不明')
                if 'expiry_date' in status:
                    detail_label.config(text=f"状態: 復元完了\n有効期限: {expiry_date}\n\nダウンロード可能です")
                else:
                    detail_label.config(text=f"状態: 復元完了\n\nダウンロード可能です")
                add_log(f"復元が完了しました。有効期限: {expiry_date}")
                add_log("ダウンロード可能になりました。")
                refresh_btn.config(state=tk.DISABLED)
                
                # ダウンロードボタンを表示
                if download_btn not in button_frame.winfo_children():
                    download_btn.pack(side=tk.LEFT, padx=5)
            elif status['status'] == 'ongoing':
                add_log("復元が進行中です...")
            elif status['status'] == 'not_restored':
                add_log("復元が開始されていません。")
        except Exception as e:
            add_log(f"エラー: {str(e)}")
    
    refresh_btn = tk.Button(button_frame, text="状態を更新", font=("Arial", 10), command=refresh_status)
    refresh_btn.pack(side=tk.LEFT, padx=5)
    
    # 自動更新スレッド
    cancelled_flag = {'value': False}
    
    close_btn = tk.Button(button_frame, text="閉じる", font=("Arial", 10))
    close_btn.pack(side=tk.LEFT, padx=5)
    
    def monitor_restore():
        add_log("復元状態の監視を開始しました。")
        refresh_status()
        
        check_count = 0
        while not cancelled_flag['value']:
            time.sleep(30)  # 30秒ごとにチェック
            if cancelled_flag['value']:
                break
            
            check_count += 1
            try:
                status = check_restore_status(bucket_name, object_key)
                root.after(0, lambda s=status: status_label.config(text=s['message']))
                root.after(0, lambda s=status: detail_label.config(text=f"状態: {s['status']}"))
                
                if status['status'] == 'completed':
                    expiry_date = status.get('expiry_date', '不明')
                    root.after(0, lambda: add_log(f"復元が完了しました！有効期限: {expiry_date}"))
                    root.after(0, lambda: refresh_btn.config(state=tk.DISABLED))
                    
                    # 復元完了通知
                    root.after(0, lambda: messagebox.showinfo(
                        "復元完了",
                        f"復元が完了しました！\n\n"
                        f"オブジェクト: {object_name}\n"
                        f"有効期限: {expiry_date}\n\n"
                        f"有効期限までダウンロード可能です。\n"
                        f"「ダウンロード」ボタンからダウンロードできます。"
                    ))
                    break
                elif status['status'] == 'ongoing':
                    if check_count % 2 == 0:  # 1分ごとにログ
                        root.after(0, lambda: add_log("復元が進行中です..."))
            except Exception as e:
                root.after(0, lambda e=e: add_log(f"エラー: {str(e)}"))
    
    monitor_thread = threading.Thread(target=monitor_restore)
    monitor_thread.daemon = True
    monitor_thread.start()
    
    # 監視情報を保存
    restore_monitoring[object_key] = {
        'window': progress_window,
        'thread': monitor_thread,
        'cancelled': cancelled_flag
    }
    
    # on_closing関数を更新
    def on_closing_updated():
        if object_key in restore_monitoring:
            restore_monitoring[object_key]['cancelled']['value'] = True
            del restore_monitoring[object_key]
        progress_window.destroy()
    
    progress_window.protocol("WM_DELETE_WINDOW", on_closing_updated)
    close_btn.config(command=on_closing_updated)
    
    # 初期状態を更新
    refresh_status()

def download_restored_object(bucket_name, object_key, object_name):
    """復元済みオブジェクトをダウンロード"""
    # 復元状態を確認
    status = check_restore_status(bucket_name, object_key)
    
    if status['status'] != 'completed':
        messagebox.showwarning("警告", "このオブジェクトはまだ復元が完了していません。\n復元が完了するまでお待ちください。")
        return
    
    # ファイル名だけを取得
    normalized_name = object_name.replace('/', os.sep).replace('\\', os.sep)
    file_name_only = os.path.basename(normalized_name)
    
    # 保存先を選択
    file_path = filedialog.asksaveasfilename(
        title="ダウンロード先を選択",
        initialfile=file_name_only
    )
    
    if file_path:
        download_result = download_object(bucket_name, object_key, file_path)
        
        if download_result == 'skipped':
            # ファイルが既に存在する場合
            messagebox.showinfo(
                "スキップ",
                f"{object_name} は既に存在するため、スキップしました。\n\n"
                f"保存先: {file_path}"
            )
            return
        
        if download_result:
            # ダウンロード完了メッセージ
            file_size = os.path.getsize(file_path)
            file_size_str = format_size(file_size)
            
            # ダウンロード履歴に記録
            download_record = {
                'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'bucket': bucket_name,
                'object_name': object_name,
                'object_path': object_key,
                'local_path': file_path,
                'file_size': file_size_str
            }
            download_history.append(download_record)
            
            expiry_date = status.get('expiry_date', '不明')
            result = messagebox.askyesno(
                "ダウンロード完了", 
                f"{object_name} をダウンロードしました。\n\n"
                f"保存先: {file_path}\n"
                f"ファイルサイズ: {file_size_str}\n"
                f"復元有効期限: {expiry_date}\n\n"
                f"ファイルを開きますか？"
            )
            
            if result:
                # ファイルを開く
                try:
                    os.startfile(file_path)  # Windows
                except AttributeError:
                    try:
                        import subprocess
                        subprocess.run(['open', file_path])  # macOS
                    except:
                        try:
                            subprocess.run(['xdg-open', file_path])  # Linux
                        except:
                            pass

def restore_folder_batch(bucket_name, folder_prefix, folder_name):
    """フォルダ内のオブジェクトを一括復元"""
    # フォルダプレフィックスを取得（末尾に/を追加）
    folder_prefix_normalized = folder_prefix if folder_prefix.endswith('/') else folder_prefix + '/'
    
    # 進捗ウィンドウを作成
    scan_window = tk.Toplevel(root)
    scan_window.title(f"フォルダ復元: {folder_name}")
    scan_window.geometry("600x400")
    scan_window.transient(root)
    scan_window.grab_set()
    
    # スキャン中表示
    scan_frame = tk.Frame(scan_window)
    scan_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
    
    tk.Label(scan_frame, text=f"フォルダ: {folder_name}", font=("Arial", 11, "bold"), wraplength=550).pack(pady=10)
    tk.Label(scan_frame, text="フォルダ内のオブジェクトをスキャン中...", font=("Arial", 10)).pack(pady=10)
    
    progress_bar = ttk.Progressbar(scan_frame, mode='indeterminate')
    progress_bar.pack(fill=tk.X, pady=10)
    progress_bar.start()
    
    status_label = tk.Label(scan_frame, text="", font=("Arial", 9), wraplength=550)
    status_label.pack(pady=5)
    
    objects_to_restore = []
    scan_errors = []
    scan_cancelled = {'value': False}
    
    # キャンセルボタン
    button_frame = tk.Frame(scan_frame)
    button_frame.pack(pady=10)
    
    def cancel_scan():
        if messagebox.askyesno("確認", "スキャンをキャンセルしますか？"):
            scan_cancelled['value'] = True
            cancel_btn.config(state=tk.DISABLED)
            status_label.config(text="キャンセル中...")
    
    cancel_btn = tk.Button(button_frame, text="キャンセル", font=("Arial", 10), command=cancel_scan)
    cancel_btn.pack(pady=5)
    
    def scan_objects():
        """フォルダ内のオブジェクトをスキャン"""
        nonlocal objects_to_restore, scan_errors
        
        try:
            # フォルダ内のすべてのオブジェクトを取得
            paginator = s3_client.get_paginator('list_objects_v2')
            pages = paginator.paginate(Bucket=bucket_name, Prefix=folder_prefix_normalized)
            
            all_objects = []
            for page in pages:
                if scan_cancelled['value']:
                    break
                    
                if 'Contents' in page:
                    for obj in page['Contents']:
                        # フォルダ自体は除外
                        if obj['Key'] != folder_prefix_normalized:
                            all_objects.append(obj)
            
            if scan_cancelled['value']:
                root.after(0, lambda: progress_bar.stop())
                root.after(0, lambda: scan_window.destroy())
                root.after(0, lambda: messagebox.showinfo("キャンセル", "スキャンがキャンセルされました。"))
                return
            
            total_count = len(all_objects)
            root.after(0, lambda: status_label.config(text=f"合計 {total_count} 個のオブジェクトを確認中..."))
            
            # 各オブジェクトのストレージクラスと復元状態を確認
            for idx, obj in enumerate(all_objects):
                if scan_cancelled['value']:
                    break
                
                object_key = obj['Key']
                root.after(0, lambda k=object_key, i=idx+1, t=total_count: 
                          status_label.config(text=f"確認中 ({i}/{t}): {os.path.basename(k)}"))
                
                try:
                    head_response = s3_client.head_object(Bucket=bucket_name, Key=object_key)
                    storage_class = head_response.get('StorageClass', 'STANDARD')
                    restore_status = head_response.get('Restore')
                    
                    # Glacier/Deep Archiveで、復元が必要なものだけを抽出
                    if storage_class in ['GLACIER', 'DEEP_ARCHIVE']:
                        # 復元されていない場合のみ（復元中や復元済みは除外）
                        if not restore_status:
                            objects_to_restore.append({
                                'key': object_key,
                                'storage_class': storage_class,
                                'size': obj.get('Size', 0),
                                'name': os.path.basename(object_key)
                            })
                except Exception as e:
                    scan_errors.append({
                        'key': object_key,
                        'error': str(e)
                    })
            
            if scan_cancelled['value']:
                root.after(0, lambda: progress_bar.stop())
                root.after(0, lambda: scan_window.destroy())
                root.after(0, lambda: messagebox.showinfo("キャンセル", "スキャンがキャンセルされました。"))
                return
            
            root.after(0, lambda: progress_bar.stop())
            root.after(0, lambda: scan_window.destroy())
            
            # スキャン結果を処理
            if objects_to_restore:
                root.after(0, lambda: show_batch_restore_dialog(bucket_name, objects_to_restore, folder_name, scan_errors))
            else:
                root.after(0, lambda: messagebox.showinfo(
                    "スキャン完了",
                    f"復元が必要なオブジェクトが見つかりませんでした。\n\n"
                    f"スキャン結果:\n"
                    f"• 確認したオブジェクト: {total_count} 個\n"
                    f"• 復元が必要: 0 個\n"
                    f"• エラー: {len(scan_errors)} 個"
                ))
        except Exception as e:
            if not scan_cancelled['value']:
                root.after(0, lambda: progress_bar.stop())
                root.after(0, lambda: scan_window.destroy())
                root.after(0, lambda: messagebox.showerror("エラー", f"スキャン中にエラーが発生しました: {e}"))
    
    # ウィンドウを閉じたときの処理
    def on_closing():
        if messagebox.askyesno("確認", "スキャンをキャンセルしますか？"):
            scan_cancelled['value'] = True
            scan_window.destroy()
    
    scan_window.protocol("WM_DELETE_WINDOW", on_closing)
    
    # スキャンを別スレッドで実行
    scan_thread = threading.Thread(target=scan_objects)
    scan_thread.daemon = True
    scan_thread.start()

def show_batch_restore_dialog(bucket_name, objects_to_restore, folder_name, scan_errors):
    """一括復元ダイアログを表示"""
    # ストレージクラスの分布を確認
    glacier_count = sum(1 for obj in objects_to_restore if obj['storage_class'] == 'GLACIER')
    deep_archive_count = sum(1 for obj in objects_to_restore if obj['storage_class'] == 'DEEP_ARCHIVE')
    
    # 復元タイプ選択ダイアログ
    restore_window = tk.Toplevel(root)
    restore_window.title(f"フォルダ一括復元: {folder_name}")
    restore_window.geometry("600x500")
    restore_window.transient(root)
    restore_window.grab_set()
    
    # 情報表示
    info_frame = tk.Frame(restore_window)
    info_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
    
    tk.Label(info_frame, text=f"フォルダ: {folder_name}", font=("Arial", 11, "bold"), wraplength=550).pack(pady=5)
    tk.Label(info_frame, text=f"復元対象: {len(objects_to_restore)} 個のオブジェクト", font=("Arial", 10)).pack(pady=2)
    if glacier_count > 0:
        tk.Label(info_frame, text=f"• Glacier: {glacier_count} 個", font=("Arial", 9), fg="blue").pack(anchor=tk.W, padx=20)
    if deep_archive_count > 0:
        tk.Label(info_frame, text=f"• Deep Archive: {deep_archive_count} 個", font=("Arial", 9), fg="blue").pack(anchor=tk.W, padx=20)
    if scan_errors:
        tk.Label(info_frame, text=f"• エラー: {len(scan_errors)} 個", font=("Arial", 9), fg="red").pack(anchor=tk.W, padx=20)
    
    # 復元タイプ選択
    tk.Label(info_frame, text="復元タイプ:", font=("Arial", 11, "bold")).pack(pady=(10, 5))
    
    # 説明フレーム
    explanation_frame = tk.Frame(info_frame)
    explanation_frame.pack(fill=tk.X, pady=(0, 10))
    
    explanation_text = """復元タイプの説明（一括復元）:
• Standard（標準）: バランスの取れた速度とコストです。一般的な用途に適しています。
• Bulk（最安）: 最も安価ですが、復元に時間がかかります。大量データや緊急性の低い場合に適しています。

注意: Expedited（最速）は一括復元では使用できません。個別ファイルの復元のみ対応しています。"""
    
    if glacier_count > 0 and deep_archive_count > 0:
        explanation_text = """復元タイプの説明（一括復元）:
• Standard（標準）: バランスの取れた速度とコストです。
  - Glacier: 3-5時間
  - Deep Archive: 12時間
• Bulk（最安）: 最も安価ですが、復元に時間がかかります。
  - Glacier: 5-12時間
  - Deep Archive: 48時間

注意: Expedited（最速）は一括復元では使用できません。個別ファイルの復元のみ対応しています。"""
    elif glacier_count > 0:
        explanation_text = """復元タイプの説明（一括復元）:
• Standard（標準）: バランスの取れた速度（3-5時間）とコストです。一般的な用途に適しています。
• Bulk（最安）: 最も安価ですが、復元に時間がかかります（5-12時間）。大量データや緊急性の低い場合に適しています。

注意: Expedited（最速）は一括復元では使用できません。個別ファイルの復元のみ対応しています。"""
    else:  # deep_archive_count > 0
        explanation_text = """復元タイプの説明（一括復元）:
• Standard（標準）: バランスの取れた速度（12時間）とコストです。一般的な用途に適しています。
• Bulk（最安）: 最も安価ですが、復元に時間がかかります（48時間）。大量データや緊急性の低い場合に適しています。

注意: Expedited（最速）は一括復元では使用できません。個別ファイルの復元のみ対応しています。"""
    
    tk.Label(explanation_frame, text=explanation_text, font=("Arial", 9), justify=tk.LEFT, 
             bg="#F0F0F0", relief=tk.SUNKEN, padx=10, pady=10, wraplength=550).pack(fill=tk.X)
    
    restore_tier_var = tk.StringVar(value="Standard")
    
    tk.Radiobutton(info_frame, text="Standard（標準）", variable=restore_tier_var, value="Standard", font=("Arial", 10)).pack(anchor=tk.W, pady=2)
    tk.Radiobutton(info_frame, text="Bulk（最安）", variable=restore_tier_var, value="Bulk", font=("Arial", 10)).pack(anchor=tk.W, pady=2)
    
    # 有効期限（日数）
    tk.Label(info_frame, text="復元後の有効期限（日数）:", font=("Arial", 10)).pack(pady=(10, 5))
    days_var = tk.StringVar(value="7")
    days_entry = tk.Entry(info_frame, textvariable=days_var, width=10, font=("Arial", 10))
    days_entry.pack(pady=5)
    
    # ボタン
    button_frame = tk.Frame(restore_window)
    button_frame.pack(fill=tk.X, padx=20, pady=10)
    
    def execute_batch_restore():
        try:
            days = int(days_var.get())
            if days < 1 or days > 365:
                messagebox.showerror("エラー", "有効期限は1日から365日の間で指定してください。")
                return
        except ValueError:
            messagebox.showerror("エラー", "有効期限は数値で入力してください。")
            return
        
        restore_tier = restore_tier_var.get()
        restore_window.destroy()
        
        # 一括復元を実行
        execute_batch_restore_operation(bucket_name, objects_to_restore, restore_tier, days, folder_name)
    
    tk.Button(button_frame, text="一括復元を開始", font=("Arial", 11), command=execute_batch_restore, bg="#4CAF50", fg="white").pack(side=tk.LEFT, padx=5)
    tk.Button(button_frame, text="キャンセル", font=("Arial", 11), command=restore_window.destroy).pack(side=tk.LEFT, padx=5)

def execute_batch_restore_operation(bucket_name, objects_to_restore, restore_tier, days, folder_name):
    """一括復元操作を実行"""
    # 進捗ウィンドウを作成
    progress_window = tk.Toplevel(root)
    progress_window.title(f"フォルダ一括復元: {folder_name}")
    progress_window.geometry("700x500")
    progress_window.transient(root)
    
    # 情報表示
    info_frame = tk.Frame(progress_window)
    info_frame.pack(fill=tk.X, padx=20, pady=10)
    
    tk.Label(info_frame, text=f"フォルダ: {folder_name}", font=("Arial", 11, "bold"), wraplength=650).pack(pady=5)
    tk.Label(info_frame, text=f"復元タイプ: {restore_tier}, 有効期限: {days}日", font=("Arial", 9)).pack(pady=2)
    
    # 進捗表示
    progress_frame = tk.Frame(progress_window)
    progress_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=10)
    
    status_label = tk.Label(progress_frame, text="復元リクエストを送信中...", font=("Arial", 11))
    status_label.pack(pady=10)
    
    progress_bar = ttk.Progressbar(progress_frame, mode='determinate', maximum=len(objects_to_restore))
    progress_bar.pack(fill=tk.X, pady=10)
    
    # ログ表示
    log_frame = tk.Frame(progress_window)
    log_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=10)
    
    tk.Label(log_frame, text="ログ:", font=("Arial", 10, "bold")).pack(anchor=tk.W)
    
    log_text = tk.Text(log_frame, height=12, wrap=tk.WORD, font=("Consolas", 9))
    log_scrollbar = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=log_text.yview)
    log_text.configure(yscrollcommand=log_scrollbar.set)
    
    log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    log_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
    
    def add_log(message):
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        log_text.insert(tk.END, f"[{timestamp}] {message}\n")
        log_text.see(tk.END)
        progress_window.update()
    
    # 統計
    stats_frame = tk.Frame(progress_window)
    stats_frame.pack(fill=tk.X, padx=20, pady=5)
    
    stats_label = tk.Label(stats_frame, text="", font=("Arial", 9))
    stats_label.pack()
    
    def update_stats(success, failed, total):
        stats_label.config(text=f"成功: {success} / 失敗: {failed} / 合計: {total}")
    
    # 復元処理を別スレッドで実行
    def restore_worker():
        success_count = 0
        failed_count = 0
        already_in_progress_count = 0
        
        for idx, obj in enumerate(objects_to_restore):
            object_key = obj['key']
            object_name = obj['name']
            
            root.after(0, lambda k=object_key, n=object_name, i=idx+1, t=len(objects_to_restore):
                      status_label.config(text=f"復元中 ({i}/{t}): {n}"))
            root.after(0, lambda k=object_key: add_log(f"処理中: {k}"))
            
            try:
                result = restore_object(bucket_name, object_key, restore_tier, days)
                if result == 'already_in_progress':
                    root.after(0, lambda n=object_name: add_log(f"既に復元中: {n}"))
                    already_in_progress_count += 1
                elif result:
                    root.after(0, lambda n=object_name: add_log(f"復元リクエスト送信成功: {n}"))
                    success_count += 1
                else:
                    root.after(0, lambda n=object_name: add_log(f"復元リクエスト送信失敗: {n}"))
                    failed_count += 1
            except Exception as e:
                root.after(0, lambda n=object_name, err=str(e): add_log(f"エラー ({n}): {err}"))
                failed_count += 1
            
            progress_value = idx + 1
            root.after(0, lambda v=progress_value: progress_bar.config(value=v))
            root.after(0, lambda s=success_count, f=failed_count, t=len(objects_to_restore): update_stats(s, f, t))
        
        # 完了メッセージ
        root.after(0, lambda: status_label.config(text="復元リクエストの送信が完了しました"))
        root.after(0, lambda: add_log(f"\n=== 復元リクエスト送信完了 ==="))
        root.after(0, lambda: add_log(f"成功: {success_count} 個"))
        root.after(0, lambda: add_log(f"既に復元中: {already_in_progress_count} 個"))
        root.after(0, lambda: add_log(f"失敗: {failed_count} 個"))
        root.after(0, lambda: add_log(f"\n復元には時間がかかります。"))
        root.after(0, lambda: add_log(f"復元タイプ: {restore_tier}"))
        if restore_tier == 'Standard':
            if any(obj['storage_class'] == 'GLACIER' for obj in objects_to_restore):
                root.after(0, lambda: add_log(f"Glacier: 約3-5時間"))
            if any(obj['storage_class'] == 'DEEP_ARCHIVE' for obj in objects_to_restore):
                root.after(0, lambda: add_log(f"Deep Archive: 約12時間"))
        elif restore_tier == 'Bulk':
            if any(obj['storage_class'] == 'GLACIER' for obj in objects_to_restore):
                root.after(0, lambda: add_log(f"Glacier: 約5-12時間"))
            if any(obj['storage_class'] == 'DEEP_ARCHIVE' for obj in objects_to_restore):
                root.after(0, lambda: add_log(f"Deep Archive: 約48時間"))
        root.after(0, lambda: add_log(f"\n復元完了後、有効期限（{days}日）までダウンロード可能です。"))
        root.after(0, lambda: add_log(f"復元状態は「復元」ボタンから確認できます。"))
        
        # 完了ボタンを有効化
        root.after(0, lambda: close_btn.config(state=tk.NORMAL))
        
        # 完了通知
        root.after(0, lambda: messagebox.showinfo(
            "復元リクエスト送信完了",
            f"復元リクエストの送信が完了しました。\n\n"
            f"送信結果:\n"
            f"• 成功: {success_count} 個\n"
            f"• 既に復元中: {already_in_progress_count} 個\n"
            f"• 失敗: {failed_count} 個\n\n"
            f"復元には時間がかかります。\n"
            f"復元タイプ: {restore_tier}\n"
            f"有効期限: {days}日\n\n"
            f"復元完了後、有効期限までダウンロード可能です。\n"
            f"復元状態は「復元」ボタンから確認できます。"
        ))
    
    restore_thread = threading.Thread(target=restore_worker)
    restore_thread.daemon = True
    restore_thread.start()
    
    # ボタン
    button_frame = tk.Frame(progress_window)
    button_frame.pack(fill=tk.X, padx=20, pady=10)
    
    close_btn = tk.Button(button_frame, text="閉じる", font=("Arial", 10), state=tk.DISABLED, command=progress_window.destroy)
    close_btn.pack(side=tk.LEFT, padx=5)

def show_download_history():
    """ダウンロード履歴を表示"""
    if not download_history:
        messagebox.showinfo("ダウンロード履歴", "ダウンロード履歴がありません。")
        return
    
    # 履歴ウィンドウを作成
    history_window = tk.Toplevel(root)
    history_window.title("ダウンロード履歴")
    history_window.geometry("800x400")
    
    # 履歴表示用のTreeview
    history_frame = tk.Frame(history_window)
    history_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
    
    history_columns = ('timestamp', 'bucket', 'object_name', 'local_path', 'file_size')
    history_tree = ttk.Treeview(history_frame, columns=history_columns, show='headings', height=15)
    
    # 列の設定
    history_tree.heading('timestamp', text='日時')
    history_tree.heading('bucket', text='バケット')
    history_tree.heading('object_name', text='オブジェクト名')
    history_tree.heading('local_path', text='保存先')
    history_tree.heading('file_size', text='サイズ')
    
    history_tree.column('timestamp', width=150)
    history_tree.column('bucket', width=120)
    history_tree.column('object_name', width=200)
    history_tree.column('local_path', width=300)
    history_tree.column('file_size', width=100)
    
    # スクロールバー
    history_scrollbar = ttk.Scrollbar(history_frame, orient=tk.VERTICAL, command=history_tree.yview)
    history_tree.configure(yscrollcommand=history_scrollbar.set)
    
    history_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    history_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
    
    # 履歴データを追加（新しい順）
    for record in reversed(download_history):
        history_tree.insert('', 'end', values=(
            record['timestamp'],
            record['bucket'],
            record['object_name'],
            record['local_path'],
            record['file_size']
        ))
    
    # ボタンフレーム
    history_button_frame = tk.Frame(history_window)
    history_button_frame.pack(fill=tk.X, padx=10, pady=5)
    
    # ファイルを開くボタン
    def open_selected_file():
        selected_item = history_tree.selection()
        if not selected_item:
            messagebox.showwarning("警告", "ファイルを選択してください。")
            return
        
        item = history_tree.item(selected_item[0])
        local_path = item['values'][3]
        
        try:
            os.startfile(local_path)  # Windows
        except AttributeError:
            try:
                import subprocess
                subprocess.run(['open', local_path])  # macOS
            except:
                try:
                    subprocess.run(['xdg-open', local_path])  # Linux
                except:
                    messagebox.showerror("エラー", "ファイルを開けませんでした。")
        except:
            messagebox.showerror("エラー", "ファイルが見つかりません。")
    
    open_file_button = tk.Button(history_button_frame, text="ファイルを開く", font=("Arial", 12), command=open_selected_file)
    open_file_button.pack(side=tk.LEFT, padx=5)
    
    # 履歴をクリアするボタン
    def clear_history():
        if messagebox.askyesno("確認", "ダウンロード履歴をクリアしますか？"):
            global download_history
            download_history.clear()
            # Treeviewをクリア
            for item in history_tree.get_children():
                history_tree.delete(item)
            messagebox.showinfo("完了", "ダウンロード履歴をクリアしました。")
    
    clear_button = tk.Button(history_button_frame, text="履歴をクリア", font=("Arial", 12), command=clear_history)
    clear_button.pack(side=tk.LEFT, padx=5)

# ダブルクリックでフォルダを開く
def on_double_click(event):
    selected_item = tree.selection()
    if not selected_item:
        return
    
    item = tree.item(selected_item[0])
    obj_name = item['values'][0]
    
    # フォルダの場合のみ処理
    for obj in object_list:
        if obj['name'] == obj_name and obj['type'] == 'folder':
            new_path = obj['path']
            path_entry.delete(0, tk.END)
            path_entry.insert(0, new_path)
            refresh_objects()
            break

tree.bind('<Double-1>', on_double_click)


root.geometry("1080x700")

# 設定チェックを実行
check_config()

# 初期化時にバケット一覧を読み込み
def initialize_browser():
    """ブラウザを初期化"""
    try:
        refresh_buckets()
    except Exception as e:
        print(f"ブラウザの初期化に失敗しました: {e}")

# アプリケーション起動後にブラウザとバックアップタブを初期化
def initialize_all():
    """全タブを初期化（非同期版）"""
    try:
        print("AWS S3管理ツールを初期化中...")
        # S3ブラウザの初期化（非同期）
        refresh_buckets()
        # バックアップタブの初期化（非同期）
        refresh_buckets_backup()
        print("初期化完了")
    except Exception as e:
        print(f"初期化に失敗しました: {e}")

# 初期化を遅延実行（アプリケーション起動を高速化）
root.after(500, initialize_all)

# プログラム終了時のクリーンアップ処理
def on_closing():
    """プログラム終了時のクリーンアップ処理"""
    # 復元監視中のスレッドを停止
    global restore_monitoring
    for object_key, monitoring_info in list(restore_monitoring.items()):
        try:
            # キャンセルフラグを設定
            if 'cancelled' in monitoring_info:
                monitoring_info['cancelled']['value'] = True
            
            # ウィンドウを閉じる
            if 'window' in monitoring_info:
                try:
                    monitoring_info['window'].destroy()
                except:
                    pass
        except Exception as e:
            print(f"クリーンアップエラー ({object_key}): {e}")
    
    # restore_monitoringをクリア
    restore_monitoring.clear()
    
    # バックアップスレッドを停止
    global cancel_backup, backup_thread
    if backup_thread and backup_thread.is_alive():
        cancel_backup = True
    
    # 読み込みスレッドを停止
    global loading_cancelled, loading_thread
    if loading_thread and loading_thread.is_alive():
        loading_cancelled = True
    
    # メインウィンドウを閉じる
    root.destroy()

# メインウィンドウを閉じたときの処理を設定
root.protocol("WM_DELETE_WINDOW", on_closing)

# シグナルの設定
signal.signal(signal.SIGINT, handle_signal)

# Tkinterのメインループ
root.mainloop()
