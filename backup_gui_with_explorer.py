import os
import boto3
from boto3.s3.transfer import TransferConfig
import tkinter as tk
from tkinter import messagebox, filedialog
import time
import signal
import threading

# 設定ファイルの読み込み
try:
    from config import AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, BUCKET_NAME, UPLOAD_DIR
    aws_access_key_id = AWS_ACCESS_KEY_ID
    aws_secret_access_key = AWS_SECRET_ACCESS_KEY
    bucket_name = BUCKET_NAME
    upload_dir = UPLOAD_DIR
except ImportError:
    # 設定ファイルが存在しない場合のデフォルト値
    aws_access_key_id = None
    aws_secret_access_key = None
    bucket_name = None
    upload_dir = ""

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
                             aws_secret_access_key=aws_secret_access_key)
else:
    # AWS CLIの設定を使用
    s3_client = boto3.client('s3')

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
root.title("AWSバックアップツール")

# 選択されたストレージクラス - rootウィンドウ作成後に初期化
selected_storage_class = tk.StringVar()

# 設定チェック
def check_config():
    if not aws_access_key_id or not aws_secret_access_key:
        messagebox.showwarning(
            "設定警告", 
            "AWS認証情報が設定されていません。\n"
            "config.pyファイルを作成するか、AWS CLIの設定を使用してください。\n"
            "詳細はREADME.mdを参照してください。"
        )
    if not bucket_name:
        messagebox.showwarning(
            "設定警告", 
            "S3バケット名が設定されていません。\n"
            "config.pyファイルでBUCKET_NAMEを設定してください。"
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
    bucket_name_input = bucket_entry.get().strip()
    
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
    bucket_name_input = bucket_entry.get().strip()
    if not bucket_name_input:
        update_gui("S3バケット名を入力してください。")
        messagebox.showwarning("警告", "S3バケット名を入力してください。")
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

# ステータスラベル
status_label = tk.Label(root, text="バックアップツールへようこそ！", font=("Arial", 14))
status_label.pack(pady=10)

# S3バケット名入力フィールド
bucket_label = tk.Label(root, text="S3バケット名:", font=("Arial", 12))
bucket_label.pack(pady=5)

bucket_entry = tk.Entry(root, font=("Arial", 12), width=30)
bucket_entry.pack(pady=5)
if bucket_name:
    bucket_entry.insert(0, bucket_name)

# バックアップ元フォルダ選択用のエントリーフィールド
local_dir_label = tk.Label(root, text="バックアップ元フォルダ:", font=("Arial", 12))
local_dir_label.pack(pady=5)

local_dir_entry = tk.Entry(root, font=("Arial", 12), width=30)
local_dir_entry.pack(pady=5)

# バックアップ元フォルダ選択ボタン
local_dir_button = tk.Button(root, text="フォルダ選択", font=("Arial", 12), command=select_local_dir)
local_dir_button.pack(pady=5)

# バケット内の保存先パス選択用のエントリーフィールド
s3_path_label = tk.Label(root, text="S3保存先フォルダ:", font=("Arial", 12))
s3_path_label.pack(pady=5)

s3_path_entry = tk.Entry(root, font=("Arial", 12), width=30)
s3_path_entry.pack(pady=5)

# S3フォルダ選択ボタン
select_button = tk.Button(root, text="フォルダ選択", font=("Arial", 12), command=select_s3_path)
select_button.pack(pady=5)

# ストレージクラス選択用のラジオボタン
storage_class_label = tk.Label(root, text="保存方法:", font=("Arial", 12))
storage_class_label.pack(pady=5)

# ラジオボタンを配置するフレーム
storage_frame = tk.Frame(root)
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
button_frame = tk.Frame(root)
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

# ウィンドウのサイズ
root.geometry("600x600")

# 設定チェックを実行
check_config()

# シグナルの設定
signal.signal(signal.SIGINT, handle_signal)

# Tkinterのメインループ
root.mainloop()
