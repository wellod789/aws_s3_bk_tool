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
import os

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
                        
                        # ストレージクラスはデフォルト値を使用（API呼び出し削減）
                        storage_class = 'STANDARD'
                        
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
        s3_client.download_file(bucket_name, object_key, local_path)
        return True
    except Exception as e:
        messagebox.showerror("エラー", f"ダウンロードに失敗しました: {e}")
        return False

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
        return {
            'size': format_size(response['ContentLength']),
            'last_modified': response['LastModified'].strftime('%Y-%m-%d %H:%M:%S'),
            'storage_class': response.get('StorageClass', 'STANDARD'),
            'content_type': response.get('ContentType', 'Unknown'),
            'etag': response.get('ETag', 'Unknown')
        }
    except Exception as e:
        messagebox.showerror("エラー", f"メタデータの取得に失敗しました: {e}")
        return None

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
    rb = tk.Radiobutton(
        storage_frame, 
        text=storage_class,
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
    
    # フォルダの場合は警告
    if obj_name in [obj['name'] for obj in object_list if obj['type'] == 'folder']:
        messagebox.showwarning("警告", "フォルダはダウンロードできません。")
        return
    
    # 保存先を選択
    file_path = filedialog.asksaveasfilename(
        title="ダウンロード先を選択",
        initialfile=obj_name
    )
    
    if file_path:
        # オブジェクトのパスを取得
        obj_path = None
        for obj in object_list:
            if obj['name'] == obj_name:
                obj_path = obj['path']
                break
        
        if obj_path:
            if download_object(current_bucket, obj_path, file_path):
                # ダウンロード完了メッセージ（保存先を含む）
                import os
                file_size = os.path.getsize(file_path)
                file_size_str = format_size(file_size)
                
                # ダウンロード履歴に記録
                from datetime import datetime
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
            messagebox.showinfo("オブジェクト詳細情報", info_text)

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
            import os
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

# シグナルの設定
signal.signal(signal.SIGINT, handle_signal)

# Tkinterのメインループ
root.mainloop()
