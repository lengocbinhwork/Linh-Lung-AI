import json
import os
import threading
from typing import Any

try:
    from google import genai
except ImportError:
    genai = None  # Cho phép import config khi kiểm tra môi trường chưa cài google-genai


def _load_dotenv_once():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as ef:
            for raw in ef:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except Exception:
        pass


_load_dotenv_once()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
LOG_DIR = os.getenv("LOG_DIR", os.path.join(BASE_DIR, "chat_logs"))

GUILD_ROLES_FILE = os.path.join(DATA_DIR, "guild_roles.json")
CHARACTERS_FILE = os.path.join(DATA_DIR, "characters.json")
EVENTS_DATA_FILE = os.path.join(DATA_DIR, "events_data.json")
DB_PATH = os.getenv("DB_PATH", os.path.join(DATA_DIR, "linhlung_memory.db"))
KNOWLEDGE_SNAPSHOT_FILE = os.getenv(
    "KNOWLEDGE_SNAPSHOT_FILE",
    os.path.join(DATA_DIR, "learned_knowledge_snapshot.json"),
)
LEGACY_KNOWLEDGE_FILE = os.getenv("KNOWLEDGE_FILE", os.path.join(BASE_DIR, "learned_knowledge.json"))
LEGACY_MEMORY_FILE = os.getenv("MEMORY_FILE", os.path.join(BASE_DIR, "memory_state.json"))

DISCORD_BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
WATCH_CHANNEL_ID = int(os.getenv("WATCH_CHANNEL_ID", "1579488564004130977"))

GEMINI_API_KEY_1 = os.getenv("GEMINI_API_KEY_1", "").strip()
GEMINI_API_KEY_2 = os.getenv("GEMINI_API_KEY_2", "").strip()

GDRIVE_CREDENTIALS_FILE = os.getenv("GDRIVE_CREDENTIALS_FILE", os.path.join(BASE_DIR, "gdrive_credentials_3.json"))
GDRIVE_FOLDER_ID = os.getenv("GDRIVE_FOLDER_ID", "1MH3oLVl49vdQ4GRxCpQbJ2S1SOl_v5nR").strip()
GDRIVE_AUTH_MODE = os.getenv("GDRIVE_AUTH_MODE", "auto").strip().lower()
GDRIVE_OAUTH_TOKEN_FILE = os.getenv("GDRIVE_OAUTH_TOKEN_FILE", os.path.join(BASE_DIR, "token.json"))
DRIVE_UPLOAD_INTERVAL_SEC = int(os.getenv("DRIVE_UPLOAD_INTERVAL_SEC", "1800"))
RESTORE_LOG_DAYS = int(os.getenv("RESTORE_LOG_DAYS", "14"))

CODE_WATCH_FILES = [
    "main.py",
    "config.py",
    "utils.py",
    "memory_engine.py",
    "gdrive_sync.py",
    "media_extractor.py",
    "ai_engine.py",
    "schedulers.py",
    "bot.py",
    "test_gemini_keys.py",
]
DATA_SYNC_FILES = [
    "data/guild_roles.json",
    "data/characters.json",
    "data/events_data.json",
    "data/learned_knowledge_snapshot.json",
]
FORBIDDEN_UPLOAD_NAMES = {
    ".env",
    "token.json",
    "gdrive_credentials_3.json",
    ".code_sync_state.json",
}
CODE_SYNC_STATE_FILE = os.getenv("CODE_SYNC_STATE_FILE", os.path.join(BASE_DIR, ".code_sync_state.json"))
CODE_WATCH_INTERVAL_SEC = int(os.getenv("CODE_WATCH_INTERVAL_SEC", "60"))

MAX_KNOWLEDGE_ITEMS = int(os.getenv("MAX_KNOWLEDGE_ITEMS", "200"))
MAX_LOG_FILES_TO_SCAN = int(os.getenv("MAX_LOG_FILES_TO_SCAN", "10"))
MAX_LOG_LINES_PER_FILE = int(os.getenv("MAX_LOG_LINES_PER_FILE", "400"))

MAX_IMAGES_PER_MESSAGE = int(os.getenv("MAX_IMAGES_PER_MESSAGE", "3"))
MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_BYTES", str(5 * 1024 * 1024)))
MAX_LINKS_PER_MESSAGE = int(os.getenv("MAX_LINKS_PER_MESSAGE", "2"))
LINK_FETCH_TIMEOUT_SEC = int(os.getenv("LINK_FETCH_TIMEOUT_SEC", "10"))
MAX_LINK_RAW_BYTES = int(os.getenv("MAX_LINK_RAW_BYTES", str(512 * 1024)))
MAX_LINK_TEXT_CHARS = int(os.getenv("MAX_LINK_TEXT_CHARS", "3500"))

_raw_admin_ids = (os.getenv("ADMIN_USER_IDS", "1540727350851805184") or "").strip()
ADMIN_USER_IDS: set[int] = set()
for _part in _raw_admin_ids.replace(";", ",").split(","):
    _part = _part.strip()
    if _part.isdigit():
        ADMIN_USER_IDS.add(int(_part))
if not ADMIN_USER_IDS:
    ADMIN_USER_IDS = {1540727350851805184}

SYNC_ADMIN_ROLE_KEYWORDS = (
    "quản trị",
    "admin",
    "quản lý",
    "điều hành",
    "bang chủ",
    "phó bang",
    "đường chủ",
    "quân cơ",
    "phong chủ",
    "các chủ",
)

INTERVAL_MINUTES = int(os.getenv("INTERVAL_MINUTES", "22"))
TURNS_PER_SESSION = int(os.getenv("TURNS_PER_SESSION", "10"))
REPLY_COOLDOWN_SEC = 0
ACTIVE_HOUR_START = int(os.getenv("ACTIVE_HOUR_START", "5"))
ACTIVE_HOUR_END = int(os.getenv("ACTIVE_HOUR_END", "23"))
UNMENTIONED_REPLY_CHANCE = float(os.getenv("UNMENTIONED_REPLY_CHANCE", "0.35"))
RANDOM_CHAT_CHANCE = float(os.getenv("RANDOM_CHAT_CHANCE", "0.55"))
RANDOM_CHAT_COOLDOWN_SEC = int(os.getenv("RANDOM_CHAT_COOLDOWN_SEC", "10"))
FOLLOWUP_WINDOW_SEC = int(os.getenv("FOLLOWUP_WINDOW_SEC", "300"))
AUTOCHAT_DAY_MULTIPLIER = float(os.getenv("AUTOCHAT_DAY_MULTIPLIER", "1.0"))
DAYCHAT_MAX_PER_CHAR = int(os.getenv("DAYCHAT_MAX_PER_CHAR", "20"))
DAYCHAT_WINDOW_HOURS = float(os.getenv("DAYCHAT_WINDOW_HOURS", "3.0"))
MAX_HISTORY_LEN = int(os.getenv("MAX_HISTORY_LEN", "50"))

MODEL_ID = os.getenv("MODEL_ID", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
_env_fallback_models = [
    x.strip() for x in os.getenv("GEMINI_FALLBACK_MODELS", "").split(",") if x.strip()
]
_raw_fallback_models = [
    MODEL_ID,
    *_env_fallback_models,
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]
FALLBACK_MODELS: list[str] = []
for _m in _raw_fallback_models:
    _m_clean = str(_m or "").strip()
    if _m_clean and _m_clean not in FALLBACK_MODELS:
        FALLBACK_MODELS.append(_m_clean)

HOLIDAY_STATE_FILE = os.getenv("HOLIDAY_STATE_FILE", os.path.join(BASE_DIR, "holiday_sent.json"))
REMINDER_STATE_FILE = os.getenv("REMINDER_STATE_FILE", os.path.join(BASE_DIR, "reminder_sent.json"))

# ==============================================================================
# GEMINI CLIENT POOL
# ==============================================================================
_env_bkeys = [x.strip() for x in os.getenv("GEMINI_BACKUP_KEYS", "").split(",") if x.strip()]
BACKUP_GEMINI_KEYS = _env_bkeys if _env_bkeys else []

ALL_GEMINI_KEYS: list[str] = []
for _k in [GEMINI_API_KEY_1, GEMINI_API_KEY_2, *BACKUP_GEMINI_KEYS]:
    if isinstance(_k, str):
        _kc = _k.strip()
        if _kc and not _kc.startswith("YOUR_") and _kc not in ALL_GEMINI_KEYS:
            ALL_GEMINI_KEYS.append(_kc)


def _build_genai_client(api_key: str):
    if genai is None or not api_key or api_key.startswith("YOUR_"):
        return None
    try:
        return genai.Client(api_key=api_key)
    except Exception:
        return None


client_1 = _build_genai_client(GEMINI_API_KEY_1)
client_2 = _build_genai_client(GEMINI_API_KEY_2)

_CACHED_CLIENT_POOL: list[tuple[int, int, Any]] = []
if genai is not None:
    for _idx, _k in enumerate(ALL_GEMINI_KEYS):
        _cli = _build_genai_client(_k)
        if _cli is not None:
            _CACHED_CLIENT_POOL.append((_idx + 1, len(ALL_GEMINI_KEYS), _cli))


def get_cached_gemini_clients(extra_keys: list[str] | tuple[str, ...] = ()) -> list[tuple[int, int, Any]]:
    if not extra_keys or genai is None:
        return list(_CACHED_CLIENT_POOL)
    existing_keys = set(ALL_GEMINI_KEYS)
    merged = list(_CACHED_CLIENT_POOL)
    for _ek in extra_keys:
        if isinstance(_ek, str):
            _ekc = _ek.strip()
            if _ekc and not _ekc.startswith("YOUR_") and _ekc not in existing_keys:
                existing_keys.add(_ekc)
                _cli = _build_genai_client(_ekc)
                if _cli is not None:
                    merged.append((len(merged) + 1, len(merged) + 1, _cli))
    total = len(merged)
    return [(i + 1, total, item[2]) for i, item in enumerate(merged)]


# ==============================================================================
# HOT-RELOAD DỮ LIỆU TĨNH TỪ data/*.json THEO MTIME + CHỐNG LỖI CÚ PHÁP
# ==============================================================================
_JSON_CACHE: dict[str, dict[str, Any]] = {}
_JSON_CACHE_LOCK = threading.Lock()


def _load_json_hot(filepath: str, default: dict[str, Any]) -> dict[str, Any]:
    with _JSON_CACHE_LOCK:
        cached = _JSON_CACHE.get(filepath)
        try:
            mtime = os.path.getmtime(filepath)
        except OSError:
            return cached["data"] if cached else default

        if cached and cached["mtime"] == mtime:
            return cached["data"]

        try:
            with open(filepath, "r", encoding="utf-8") as f:
                parsed = json.load(f)
            if not isinstance(parsed, dict):
                raise ValueError(f"JSON root phải là object: {filepath}")
            _JSON_CACHE[filepath] = {"mtime": mtime, "data": parsed}
            return parsed
        except Exception as e:
            print(f"[CONFIG-HOTLOAD] Lỗi đọc {filepath} (giữ bản cũ): {e}", flush=True)
            return cached["data"] if cached else default


def _resolve_webhook(env_keys: list[str] | tuple[str, ...]) -> str:
    for ek in env_keys:
        val = os.getenv(str(ek), "").strip()
        if val and not val.startswith("YOUR_"):
            return val
    return ""


def get_characters_config() -> dict[str, Any]:
    raw = _load_json_hot(CHARACTERS_FILE, {})
    chars_raw = raw.get("characters", {})
    resolved_chars: dict[str, dict[str, Any]] = {}
    for ck in ("char_1", "char_2"):
        c = chars_raw.get(ck, {})
        env_keys = c.get("webhook_env_keys") or (
            ["JESSICA_WEBHOOK_URL", "WEBHOOK_1_URL"] if ck == "char_1" else ["AYIN_WEBHOOK_URL", "WEBHOOK_2_URL"]
        )
        resolved_chars[ck] = {
            "name": str(c.get("name") or ("Jessica" if ck == "char_1" else "AYin")),
            "gender": str(c.get("gender") or "female"),
            "prompt": str(c.get("prompt") or ""),
            "patterns": list(c.get("patterns") or ([r"\bjessica\b", r"\bchar_1\b"] if ck == "char_1" else [r"\bayin\b", r"\bchar_2\b"])),
            "webhook": _resolve_webhook(env_keys),
            "api_key": "",
            "client": client_1 if ck == "char_1" else client_2,
        }
    return {
        "characters": resolved_chars,
        "TOPICS": list(raw.get("TOPICS") or []),
        "OPENING_ANGLES": list(raw.get("OPENING_ANGLES") or []),
        "EXPLICIT_LEARN_KEYWORDS": tuple(raw.get("EXPLICIT_LEARN_KEYWORDS") or ()),
        "LEARNING_HINT_KEYWORDS": tuple(raw.get("LEARNING_HINT_KEYWORDS") or ()),
        "GUIDE_KEYWORDS": tuple(raw.get("GUIDE_KEYWORDS") or ()),
        "HISTORY_QUERY_KEYWORDS": tuple(raw.get("HISTORY_QUERY_KEYWORDS") or ()),
        "VN_STOPWORDS": set(raw.get("VN_STOPWORDS") or ()),
        "SYNONYM_MAP": dict(raw.get("SYNONYM_MAP") or {}),
    }


def get_events_data() -> dict[str, Any]:
    return _load_json_hot(
        EVENTS_DATA_FILE,
        {
            "bangchien": {
                "role_id": 1576218045251067934,
                "weekday": 5,
                "start_hour": 19,
                "start_minute": 55,
                "chat_duration_sec": 300,
            },
            "holiday_greeting_role_id": 1576218045251067934,
            "holiday_active_duration_sec": 120,
            "reminder_active_duration_sec": 30,
            "GUILD_REMINDER_EVENTS": [],
            "HOLIDAY_EVENTS": [],
        },
    )


def get_guild_roles_data() -> dict[str, Any]:
    return _load_json_hot(GUILD_ROLES_FILE, {"guild_roles": {}})


def reload_all_static_configs() -> dict[str, Any]:
    with _JSON_CACHE_LOCK:
        _JSON_CACHE.clear()
    return {
        "characters": len(get_characters_config().get("characters", {})),
        "events": len(get_events_data().get("GUILD_REMINDER_EVENTS", [])),
        "holidays": len(get_events_data().get("HOLIDAY_EVENTS", [])),
        "roles": len(get_guild_roles_data().get("guild_roles", {})),
    }
