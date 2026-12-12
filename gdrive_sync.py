import asyncio
import glob
import hashlib
import io
import json
import os
import threading
from datetime import timedelta
from pathlib import Path

try:
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
except ImportError:
    Request = None
    service_account = None
    Credentials = None
    build = None
    MediaFileUpload = None
    MediaIoBaseDownload = None

from config import (
    BASE_DIR,
    CODE_SYNC_STATE_FILE,
    CODE_WATCH_FILES,
    CODE_WATCH_INTERVAL_SEC,
    DATA_DIR,
    DATA_SYNC_FILES,
    DB_PATH,
    DRIVE_UPLOAD_INTERVAL_SEC,
    FORBIDDEN_UPLOAD_NAMES,
    GDRIVE_AUTH_MODE,
    GDRIVE_CREDENTIALS_FILE,
    GDRIVE_FOLDER_ID,
    GDRIVE_OAUTH_TOKEN_FILE,
    KNOWLEDGE_SNAPSHOT_FILE,
    LOG_DIR,
    RESTORE_LOG_DAYS,
)
from memory_engine import create_db_backup, export_knowledge_snapshot
from utils import get_today_log_path, vn_now, write_daily_log

GDRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
_GDRIVE_SERVICE = None
_GDRIVE_LOCK = threading.Lock()


def _is_forbidden_upload(filepath: str, drive_filename: str = "") -> bool:
    base_local = os.path.basename(os.path.abspath(filepath)).lower()
    base_drive = os.path.basename(drive_filename or filepath).lower()
    for name in (base_local, base_drive):
        if name in FORBIDDEN_UPLOAD_NAMES:
            return True
        if name.endswith((".env", ".key", ".pem")) or "credentials" in name or "secret" in name or name == "token.json":
            return True
    # Không cho phép upload trực tiếp file DB gốc đang mở WAL (chỉ upload file backup sạch)
    if os.path.abspath(filepath) == os.path.abspath(DB_PATH):
        return True
    return False


def _has_valid_folder_id() -> bool:
    return bool(GDRIVE_FOLDER_ID and not str(GDRIVE_FOLDER_ID).strip().startswith("YOUR_"))


def _resolve_auth_method() -> str | None:
    if build is None or not _has_valid_folder_id():
        return None
    has_oauth = bool(GDRIVE_OAUTH_TOKEN_FILE and os.path.exists(GDRIVE_OAUTH_TOKEN_FILE))
    has_sa = bool(GDRIVE_CREDENTIALS_FILE and os.path.exists(GDRIVE_CREDENTIALS_FILE))
    mode = (GDRIVE_AUTH_MODE or "auto").strip().lower()
    if mode == "oauth":
        return "oauth" if has_oauth else None
    if mode == "service_account":
        return "service_account" if has_sa else None
    if has_oauth:
        return "oauth"
    if has_sa:
        return "service_account"
    return None


def is_drive_configured() -> bool:
    return _resolve_auth_method() is not None


def get_gdrive_service(force_refresh: bool = False):
    global _GDRIVE_SERVICE
    if build is None:
        raise RuntimeError("Thiếu thư viện google-api-python-client / google-auth.")
    with _GDRIVE_LOCK:
        method = _resolve_auth_method()
        if method == "oauth":
            token_path = Path(GDRIVE_OAUTH_TOKEN_FILE)
            creds = Credentials.from_authorized_user_file(str(token_path), GDRIVE_SCOPES)
            if not creds.valid:
                if creds.refresh_token:
                    creds.refresh(Request())
                    token_path.write_text(creds.to_json(), encoding="utf-8")
                    force_refresh = True
                else:
                    _GDRIVE_SERVICE = None
                    raise RuntimeError("Token OAuth đã hết hạn và không có refresh_token.")
            if _GDRIVE_SERVICE is None or force_refresh:
                _GDRIVE_SERVICE = build("drive", "v3", credentials=creds, cache_discovery=False)
            return _GDRIVE_SERVICE
        if method == "service_account":
            if _GDRIVE_SERVICE is None or force_refresh:
                creds = service_account.Credentials.from_service_account_file(
                    GDRIVE_CREDENTIALS_FILE,
                    scopes=GDRIVE_SCOPES,
                )
                _GDRIVE_SERVICE = build("drive", "v3", credentials=creds, cache_discovery=False)
            return _GDRIVE_SERVICE
        _GDRIVE_SERVICE = None
        raise RuntimeError("Chưa cấu hình xác thực Google Drive hợp lệ.")


def upload_or_update_drive_file(filepath: str, drive_filename: str, mimetype: str = "text/plain") -> tuple[bool, str]:
    if _is_forbidden_upload(filepath, drive_filename):
        return False, f"Từ chối upload tệp nhạy cảm hoặc DB đang mở WAL: {drive_filename}"
    if not is_drive_configured():
        return False, "Chưa cấu hình Google Drive credentials hoặc GDRIVE_FOLDER_ID."
    if not os.path.exists(filepath):
        return False, f"Không tìm thấy tệp {filepath}"
    try:
        service = get_gdrive_service()
        safe_name = drive_filename.replace("'", "\\'")
        query = f"name = '{safe_name}' and '{GDRIVE_FOLDER_ID}' in parents and trashed = false"
        files = (
            service.files()
            .list(q=query, fields="files(id, name)", supportsAllDrives=True, includeItemsFromAllDrives=True)
            .execute()
            .get("files", [])
        )
        media = MediaFileUpload(filepath, mimetype=mimetype, resumable=True)
        if files:
            service.files().update(fileId=files[0]["id"], media_body=media, supportsAllDrives=True).execute()
            return True, f"Đã cập nhật trên Drive: {drive_filename}"
        service.files().create(
            body={"name": drive_filename, "parents": [GDRIVE_FOLDER_ID]},
            media_body=media,
            fields="id",
            supportsAllDrives=True,
        ).execute()
        return True, f"Đã tải mới lên Drive: {drive_filename}"
    except Exception as e:
        try:
            get_gdrive_service(force_refresh=True)
        except Exception:
            pass
        return False, f"Lỗi Drive ({drive_filename}): {e}"


def download_drive_file_if_exists(drive_filename: str, local_filepath: str) -> bool:
    if not is_drive_configured():
        return False
    try:
        service = get_gdrive_service()
        safe_name = drive_filename.replace("'", "\\'")
        query = f"name = '{safe_name}' and '{GDRIVE_FOLDER_ID}' in parents and trashed = false"
        files = (
            service.files()
            .list(q=query, fields="files(id, name)", supportsAllDrives=True, includeItemsFromAllDrives=True)
            .execute()
            .get("files", [])
        )
        if not files:
            return False
        req = service.files().get_media(fileId=files[0]["id"], supportsAllDrives=True)
        os.makedirs(os.path.dirname(os.path.abspath(local_filepath)), exist_ok=True)
        fh = io.BytesIO()
        dl = MediaIoBaseDownload(fh, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
        with open(local_filepath, "wb") as f:
            f.write(fh.getvalue())
        return True
    except Exception as e:
        print(f"[GDRIVE-RESTORE] Không tải được {drive_filename}: {e}")
        return False


def restore_missing_logs_from_drive_sync() -> int:
    if not is_drive_configured():
        return 0
    os.makedirs(LOG_DIR, exist_ok=True)
    restored = 0
    now = vn_now()
    for offset in range(RESTORE_LOG_DAYS):
        fname = f"chat_log_{(now - timedelta(days=offset)).strftime('%Y-%m-%d')}.txt"
        lpath = os.path.join(LOG_DIR, fname)
        if not os.path.exists(lpath) and download_drive_file_if_exists(fname, lpath):
            restored += 1
    return restored


def upload_log_to_drive_sync() -> str:
    fpath, fname = get_today_log_path()
    if not os.path.exists(fpath):
        write_daily_log("SYSTEM", "Khởi tạo tệp nhật ký ngày mới.", tag="SYS")
    _, msg = upload_or_update_drive_file(fpath, fname, mimetype="text/plain")
    return msg


def upload_historical_logs_to_drive_sync() -> int:
    if not is_drive_configured():
        return 0
    _, today_fname = get_today_log_path()
    uploaded = 0
    for fpath in sorted(glob.glob(os.path.join(LOG_DIR, "chat_log_*.txt"))):
        fname = os.path.basename(fpath)
        if fname == today_fname:
            continue
        ok, _ = upload_or_update_drive_file(fpath, fname, mimetype="text/plain")
        if ok:
            uploaded += 1
    return uploaded


def sync_db_backup_to_drive_sync() -> str:
    if not is_drive_configured():
        return "Chưa cấu hình Google Drive."
    tmp_backup = os.path.join(DATA_DIR, "linhlung_memory_backup.db")
    try:
        if not create_db_backup(tmp_backup):
            return "Không tạo được bản sao SQLite sạch để upload."
        _, msg = upload_or_update_drive_file(tmp_backup, "linhlung_memory.db", mimetype="application/x-sqlite3")
        return msg
    finally:
        if os.path.exists(tmp_backup):
            try:
                os.remove(tmp_backup)
            except OSError:
                pass


def sync_knowledge_to_drive_sync() -> str:
    snap_path = export_knowledge_snapshot(KNOWLEDGE_SNAPSHOT_FILE)
    _, msg_snap = upload_or_update_drive_file(snap_path, os.path.basename(snap_path), mimetype="application/json")
    msg_db = sync_db_backup_to_drive_sync()
    return f"{msg_snap} | {msg_db}"


def sync_data_files_to_drive_sync() -> str:
    if not is_drive_configured():
        return "Chưa cấu hình Google Drive."
    export_knowledge_snapshot(KNOWLEDGE_SNAPSHOT_FILE)
    ok_list, err_list = [], []
    for rel_path in DATA_SYNC_FILES:
        fpath = os.path.join(BASE_DIR, rel_path)
        if not os.path.exists(fpath):
            continue
        ok, msg = upload_or_update_drive_file(fpath, os.path.basename(rel_path), mimetype="application/json")
        if ok:
            ok_list.append(os.path.basename(rel_path))
        else:
            err_list.append(msg)
    db_msg = sync_db_backup_to_drive_sync()
    summary = f"Đã đồng bộ data: {', '.join(ok_list) or 'không có'}"
    if err_list:
        summary += f" | Lỗi: {'; '.join(err_list)}"
    return f"{summary} | {db_msg}"


def compute_file_sha256(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def load_last_synced_file_hashes() -> dict[str, str]:
    if not os.path.exists(CODE_SYNC_STATE_FILE):
        return {}
    try:
        with open(CODE_SYNC_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("files"), dict):
            return {str(k): str(v) for k, v in data["files"].items()}
        return {}
    except Exception:
        return {}


def save_last_synced_file_hashes(file_hashes: dict[str, str]):
    try:
        with open(CODE_SYNC_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                {"synced_at": vn_now().strftime("%Y-%m-%d %H:%M:%S"), "files": file_hashes},
                f,
                ensure_ascii=False,
                indent=2,
            )
    except Exception as e:
        print(f"[GDRIVE-CODE] Lỗi lưu trạng thái hash: {e}")


def sync_code_if_changed_sync(force: bool = False) -> tuple[bool, str]:
    if not is_drive_configured():
        return False, "Chưa cấu hình Google Drive credentials hoặc GDRIVE_FOLDER_ID."
    try:
        old_hashes = load_last_synced_file_hashes()
        new_hashes = dict(old_hashes)
        uploaded: list[str] = []
        errors: list[str] = []

        for rel_name in CODE_WATCH_FILES:
            fpath = os.path.join(BASE_DIR, rel_name)
            if not os.path.exists(fpath) or _is_forbidden_upload(fpath, rel_name):
                continue
            cur_hash = compute_file_sha256(fpath)
            if not force and old_hashes.get(rel_name) == cur_hash:
                continue
            ok, msg = upload_or_update_drive_file(fpath, rel_name, mimetype="text/x-python")
            if ok:
                new_hashes[rel_name] = cur_hash
                uploaded.append(rel_name)
            else:
                errors.append(msg)

        if not uploaded and not errors:
            return False, "Tất cả file code đều không có thay đổi mới."
        if uploaded:
            save_last_synced_file_hashes(new_hashes)
            joined = ", ".join(uploaded)
            write_daily_log("SYSTEM", f"Tự động đồng bộ các file code ({joined}) lên Google Drive.", tag="SYS")
            if errors:
                return True, f"Đã đồng bộ: {joined} | Lỗi: {'; '.join(errors)}"
            return True, f"Đã đồng bộ lên Drive: {joined}"
        return False, "; ".join(errors)
    except Exception as e:
        return False, f"Lỗi kiểm tra/đồng bộ code: {e}"


async def drive_sync_loop(bot):
    await bot.wait_until_ready()
    while not bot.is_closed():
        await asyncio.sleep(DRIVE_UPLOAD_INTERVAL_SEC)
        try:
            await asyncio.to_thread(upload_log_to_drive_sync)
            await asyncio.to_thread(upload_historical_logs_to_drive_sync)
            await asyncio.to_thread(sync_data_files_to_drive_sync)
        except Exception as e:
            print(f"[GDRIVE-LOG] Lỗi vòng lặp đồng bộ: {e}")


async def code_watch_loop(bot):
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            await asyncio.to_thread(sync_code_if_changed_sync, False)
        except Exception as e:
            print(f"[GDRIVE-CODE] Lỗi vòng lặp theo dõi code: {e}")
        await asyncio.sleep(CODE_WATCH_INTERVAL_SEC)
