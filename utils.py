import os
import re
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

try:
    import discord
except ImportError:
    discord = None

from config import (
    ADMIN_USER_IDS,
    LOG_DIR,
    SYNC_ADMIN_ROLE_KEYWORDS,
    get_characters_config,
)

_LOG_WRITE_LOCK = threading.Lock()

CUSTOM_EMOJI_RE = re.compile(r"<a?:([A-Za-z0-9_]+):([0-9]+)>")
UNICODE_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U0001FA70-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "]+",
    flags=re.UNICODE,
)

EMOJI_MOOD_MAP = {
    "\U0001f602": "cười lớn / vui nhộn",
    "\U0001f923": "cười lăn lộn / hài hước",
    "\U0001f606": "cười tươi / hào hứng",
    "\U0001f60a": "thân thiện / vui vẻ",
    "\U0001f970": "yêu mến / ấm áp",
    "\U0001f60d": "thích thú / trầm trồ",
    "\U0001f60e": "ngầu / tự tin",
    "\U0001f60f": "cà khịa nhẹ / ẩn ý",
    "\U0001f644": "ngán ngẩm / trêu nhẹ",
    "\U0001f914": "suy tư / nghi vấn",
    "\U0001f605": "gượng cười / chữa cháy",
    "\U0001f62d": "khóc lóc / bất lực / xúc động",
    "\U0001f622": "buồn bã / chạnh lòng",
    "\U0001f621": "bực bội / nóng tính",
    "\U0001f92c": "tức giận / gắt gỏng",
    "\U0001f631": "hoảng hốt / bất ngờ lớn",
    "\U0001f480": "toang / cạn lời / hài hước",
    "\U0001f525": "bùng nổ / nhiệt huyết / cháy hết mình",
    "\U0001f44d": "đồng ý / khen ngợi / ổn áp",
    "\U0001f44f": "vỗ tay / tán thưởng",
    "\U0001f64f": "mong cầu / cảm ơn / cầu may",
    "\u2764\ufe0f": "yêu quý / thân thương",
    "\u2764": "yêu quý / thân thương",
    "\U0001f494": "tổn thương / hụt hẫng",
    "\u2728": "lung linh / hào hứng",
}

VIETNAM_WEEKDAYS = {
    0: "Thứ Hai",
    1: "Thứ Ba",
    2: "Thứ Tư",
    3: "Thứ Năm",
    4: "Thứ Sáu",
    5: "Thứ Bảy",
    6: "Chủ Nhật",
}

_JUNK_KNOWLEDGE_PATTERNS = (
    "không truy cập được",
    "không đọc được nội dung",
    "trang trống hoặc chặn đọc tự động",
    "định dạng tệp",
    "403 forbidden",
    "404 not found",
    "access denied",
    "bad gateway",
    "service unavailable",
    "cloudflare",
    "!synccode",
    "!synclog",
    "!syncknowledge",
    "!syncevents",
)

_GENERIC_QUERY_WORDS = {
    "kỳ", "ngộ", "nhiệm", "vụ", "phụ", "bản", "boss", "mẹo", "cách", "hướng", "dẫn",
    "vị", "trí", "tọa", "độ", "nội", "công", "trang", "bị", "khinh", "công", "giải", "đố",
    "mở", "khóa", "bước", "làm", "như", "thế", "nào", "đâu", "những", "game", "nghịch", "thủy", "hàn",
}


def vn_now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))


def get_vn_time_context() -> dict[str, str]:
    now = vn_now()
    weekday_name = VIETNAM_WEEKDAYS.get(now.weekday(), f"Thứ {now.weekday() + 1}")
    date_s = now.strftime("%d/%m/%Y")
    time_s = now.strftime("%H:%M")
    h = now.hour
    if 5 <= h < 11:
        period = "buổi sáng"
    elif 11 <= h < 13:
        period = "buổi trưa"
    elif 13 <= h < 18:
        period = "buổi chiều"
    else:
        period = "buổi tối"

    if now.weekday() == 5:
        day_vibe = "Hôm nay là Thứ Bảy (nhịp sinh hoạt có mốc bang chiến 20:00, tập trung chuẩn bị đội hình và sĩ khí)."
    elif now.weekday() == 6:
        day_vibe = "Hôm nay là Chủ Nhật cuối tuần (nhịp thư giãn, khám phá Côn Lôn Hư, làm nhiệm vụ/phụ bản hoặc tán gẫu nhẹ nhàng; không tự nhắc bang chiến nếu chưa được hỏi)."
    else:
        day_vibe = f"Hôm nay là {weekday_name} (nhịp sinh hoạt bang hội ngày thường, rèn luyện, phụ bản, điểm danh; không tự nhắc bang chiến nếu chưa được hỏi)."

    summary = f"Hiện tại: {weekday_name}, ngày {date_s} — {time_s} ({period}). {day_vibe}"
    return {
        "weekday": weekday_name,
        "date": date_s,
        "time": time_s,
        "period": period,
        "bangchien_hint": day_vibe,
        "summary": summary,
    }


def get_member_roles(author, max_roles: int = 6) -> list[str]:
    if discord is None or not isinstance(author, discord.Member):
        return []
    roles = [
        r.name.strip()
        for r in sorted(getattr(author, "roles", []), key=lambda x: getattr(x, "position", 0), reverse=True)
        if getattr(r, "name", None) and r.name != "@everyone"
    ]
    return roles[:max_roles]


def format_member_roles_str(roles: list[str]) -> str:
    return ", ".join(roles) if roles else "Thành viên"


def has_admin_sync_permission(author) -> bool:
    if getattr(author, "id", None) in ADMIN_USER_IDS:
        return True
    if discord is None or not isinstance(author, discord.Member):
        return False
    perms = getattr(author, "guild_permissions", None)
    if perms and getattr(perms, "administrator", False):
        return True
    role_names = get_member_roles(author, max_roles=20)
    for role_name in role_names:
        if any(kw in role_name.lower() for kw in SYNC_ADMIN_ROLE_KEYWORDS):
            return True
    return False


def get_today_log_path() -> tuple[str, str]:
    os.makedirs(LOG_DIR, exist_ok=True)
    fname = f"chat_log_{vn_now().strftime('%Y-%m-%d')}.txt"
    return os.path.join(LOG_DIR, fname), fname


def write_daily_log(speaker: str, text: str, tag: str = "CHAT"):
    clean = (text or "").strip()
    if not clean:
        return
    with _LOG_WRITE_LOCK:
        try:
            fpath, _ = get_today_log_path()
            with open(fpath, "a", encoding="utf-8") as f:
                f.write(f"[{vn_now().strftime('%Y-%m-%d %H:%M:%S')}] [{tag}] {speaker}: {clean}\n")
        except Exception as e:
            print(f"[LOG] Lỗi ghi file nhật ký: {e}")


def extract_emoji_info(text: str) -> dict:
    raw = text or ""
    emojis: list[str] = []
    for m in CUSTOM_EMOJI_RE.finditer(raw):
        token = m.group(0)
        if token not in emojis:
            emojis.append(token)
    for m in UNICODE_EMOJI_RE.finditer(raw):
        token = m.group(0)
        if token not in emojis:
            emojis.append(token)

    moods: list[str] = []
    for em in emojis:
        if em in EMOJI_MOOD_MAP:
            moods.append(EMOJI_MOOD_MAP[em])
        else:
            for ch in em:
                if ch in EMOJI_MOOD_MAP and EMOJI_MOOD_MAP[ch] not in moods:
                    moods.append(EMOJI_MOOD_MAP[ch])

    for m in CUSTOM_EMOJI_RE.finditer(raw):
        ename = (m.group(1) or "").lower()
        if any(k in ename for k in ("pain", "harold", "awkward", "cringe", "gượng")):
            if "cười gượng / dở khóc dở cười" not in moods:
                moods.append("cười gượng / dở khóc dở cười")
        elif any(k in ename for k in ("lol", "lmao", "haha", "laugh", "cười")):
            if "cười lớn / vui nhộn" not in moods:
                moods.append("cười lớn / vui nhộn")
        elif any(k in ename for k in ("oh", "surprised", "shock", "wow", "ngạc")):
            if "ngạc nhiên / ồ lên" not in moods:
                moods.append("ngạc nhiên / ồ lên")

    return {
        "has_emoji": len(emojis) > 0,
        "emojis": emojis,
        "count": len(emojis),
        "moods": moods,
        "summary": f"emojis={emojis}, count={len(emojis)}, moods={moods}" if emojis else "none",
    }


def analyze_visual_cues(text: str, gif_urls: list[str] | None = None, has_image_att: bool = False) -> dict:
    em = extract_emoji_info(text)
    g_list = [u for u in (gif_urls or []) if isinstance(u, str) and u.strip()]
    low = (text or "").lower()
    has_gif = bool(g_list) or (".gif" in low) or ("tenor.com" in low) or ("giphy.com" in low)
    has_visual = bool(em["has_emoji"] or has_gif or has_image_att)
    parts = []
    if em["has_emoji"]:
        mood_txt = ", ".join(em["moods"]) if em["moods"] else "biểu cảm ngắn gọn"
        parts.append(f"biểu cảm={''.join(em['emojis'])} ({mood_txt})")
    if has_gif:
        parts.append(f"ảnh động={len(g_list) or 1} nguồn")
    if has_image_att:
        parts.append("ảnh đính kèm")
    return {
        "has_emoji": em["has_emoji"],
        "emojis": em["emojis"],
        "moods": em["moods"],
        "has_gif": has_gif,
        "gif_urls": g_list,
        "has_visual": has_visual,
        "summary": " | ".join(parts) if parts else "none",
    }


def strip_emojis_and_urls(text: str) -> str:
    s = CUSTOM_EMOJI_RE.sub(" ", text or "")
    s = UNICODE_EMOJI_RE.sub(" ", s)
    s = re.sub(r"https?://\S+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def is_emoji_or_command_only(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return True
    if clean.startswith(("!", "/", "+", ".")):
        return True
    stripped = strip_emojis_and_urls(clean)
    return len(stripped) < 2


def is_web_search_allowed(text: str, has_media: bool = False) -> bool:
    clean = (text or "").strip()
    if not clean or is_emoji_or_command_only(clean):
        return False
    stripped = strip_emojis_and_urls(clean)
    if len(stripped) < 8:
        return False
    cfg = get_characters_config()
    stopwords = cfg["VN_STOPWORDS"]
    guide_kws = cfg["GUIDE_KEYWORDS"]
    hint_kws = cfg["LEARNING_HINT_KEYWORDS"]
    syn_map = cfg["SYNONYM_MAP"]
    expanded = expand_search_query(stripped, syn_map)
    kws = [k for k in extract_search_keywords(expanded, stopwords) if k not in _GENERIC_QUERY_WORDS]
    low = expanded.lower()
    has_game_kw = any(k in low for k in (*guide_kws, *hint_kws, "nghịch thủy hàn", "côn lôn", "linh lung", "tọa độ"))
    if has_game_kw and (len(kws) >= 1 or len(stripped) >= 12):
        return True
    if len(kws) >= 2 and ("?" in clean or len(stripped) >= 16):
        return True
    if has_media and len(kws) >= 1:
        return True
    return False


def is_clean_knowledge_fact(fact_text: str) -> bool:
    clean = re.sub(r"\s+", " ", (fact_text or "").strip())
    if len(clean) < 12:
        return False
    stripped = strip_emojis_and_urls(clean)
    if len(stripped) < 10:
        return False
    low = clean.lower()
    if low in {"none", "null", "n/a", "không có"}:
        return False
    if any(pat in low for pat in _JUNK_KNOWLEDGE_PATTERNS):
        return False
    if clean.startswith(("!", "/", "+", ".")):
        return False
    return True


def expand_search_query(query_text: str, synonym_map: dict[str, str] | None = None) -> str:
    base = (query_text or "").strip()
    if not base:
        return ""
    if synonym_map is None:
        synonym_map = get_characters_config().get("SYNONYM_MAP", {})
    tokens = re.split(r"(\W+)", base)
    out_tokens = []
    for tok in tokens:
        low_t = tok.lower()
        if low_t in synonym_map:
            out_tokens.append(synonym_map[low_t])
        else:
            out_tokens.append(tok)
    return "".join(out_tokens).strip()


def extract_search_keywords(query: str, stopwords: set[str] | None = None) -> list[str]:
    if stopwords is None:
        stopwords = get_characters_config().get("VN_STOPWORDS", set())
    expanded = expand_search_query(query)
    return [t for t in re.findall(r"[\wÀ-ỹ]{2,}", expanded.lower()) if t not in stopwords][:10]


def resolve_target_date_from_query(query: str) -> str | None:
    low = (query or "").lower()
    now = vn_now()
    if "hôm qua" in low or "tối qua" in low or "đêm qua" in low:
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")
    if "hôm kia" in low:
        return (now - timedelta(days=2)).strftime("%Y-%m-%d")
    if "hôm nay" in low or "sáng nay" in low:
        return now.strftime("%Y-%m-%d")
    m = re.search(r"\b(\d{1,2})[/\-](\d{1,2})(?:[/\-](\d{2,4}))?\b", low)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        yr_raw = m.group(3)
        year = now.year if not yr_raw else (2000 + int(yr_raw) if len(yr_raw) == 2 else int(yr_raw))
        try:
            return datetime(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


def resolve_called_characters(text: str) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    chars = get_characters_config()["characters"]
    matched = []
    for key in ("char_1", "char_2"):
        pat_list = chars.get(key, {}).get("patterns", [])
        pos = [m.start() for p in pat_list for m in [re.search(p, clean, flags=re.IGNORECASE | re.UNICODE)] if m]
        if pos:
            matched.append((min(pos), key))
    matched.sort(key=lambda x: x[0])
    return [k for _, k in matched]


def clean_reply_text(text: str) -> str:
    t = (text or "").strip()
    if len(t) >= 2 and ((t.startswith('"') and t.endswith('"')) or (t.startswith("'") and t.endswith("'"))):
        return t[1:-1].strip()
    return t


def clean_awkward_words(text: str) -> str:
    if not text:
        return text
    out = re.sub(r"\b(gif|icon|emoji|emoij)\b", "", text, flags=re.IGNORECASE)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" ([.,!?;:])", r"\1", out)
    return out.strip()


def is_clean_knowledge_entry(subject: str, fact: str, source: str = "") -> bool:
    if not is_clean_knowledge_fact(fact):
        return False
    sub = (subject or "").strip()
    src = (source or "").strip().lower()
    if sub:
        if is_emoji_or_command_only(sub):
            return False
        if src.startswith("web_search:") and not is_web_search_allowed(sub):
            return False
    low_fact = (fact or "").lower()
    if src.startswith("web_search:") and (
        "k ỳ ng ộ" in low_fact
        or "in this video" in low_fact
        or "file này mình soạn" in low_fact
    ):
        return False
    return True



_REPETITIVE_OPENER_RE = re.compile(
    r"^(hừm+|ừm+|hừ|hì\s*hì+|hì+|ha\s*ha+|he\s*he+|ôi\s+chao|ôi\s+dào|úi\s+chà|chà+|tỷ\s+cứ\s+khéo\s+lo)[\.,…!~?\s-]+",
    flags=re.IGNORECASE | re.UNICODE,
)
_RP_ASTERISK_RE = re.compile(r"\*[^*\n]{1,60}\*")
_RP_PAREN_RE = re.compile(r"\([^)\n]{1,60}\)")
_RP_BRACKET_RE = re.compile(r"\[[^\]\n]{1,60}\]")


def strip_rp_action_markup(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return s
    s = _RP_ASTERISK_RE.sub(" ", s)
    # Chỉ xóa (...) nếu không phải tọa độ số như (794, 1874)
    def _clean_paren(m):
        inner = m.group(0)
        if re.search(r"\d", inner) or "cấp" in inner.lower() or "khu" in inner.lower():
            return inner
        return " "
    s = _RP_PAREN_RE.sub(_clean_paren, s)
    s = _RP_BRACKET_RE.sub(" ", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r" ([.,!?;:])", r"\1", s)
    return s.strip()


def strip_repetitive_openers(text: str, recent_history_text: str = "") -> str:
    import random as _rnd
    s = (text or "").strip()
    if not s:
        return s
    m = _REPETITIVE_OPENER_RE.match(s)
    if not m:
        return s
    opener_word = re.sub(r"[^\wÀ-ỹ\s]", "", m.group(1) or "").strip().lower()
    rest = s[m.end():].strip()
    if len(rest) < 8:
        return s
    low_hist = (recent_history_text or "").lower()
    appeared_recently = bool(opener_word and opener_word in low_hist)
    # Nếu từ đệm đã xuất hiện trong 2-3 lượt gần nhất -> cắt bỏ 100%; nếu chưa -> giữ ~25% để tự nhiên
    if appeared_recently or _rnd.random() >= 0.25:
        return rest[0].upper() + rest[1:]
    return s


def clean_ayin_style(text: str, recent_history_text: str = "") -> str:
    s = (text or "").strip()
    if not s:
        return s
    low_hist = (recent_history_text or "").lower()
    # Nếu gần đây đã kết thúc bằng ", Jessica." -> bỏ đuôi ", Jessica."
    if ", jessica" in low_hist:
        s = re.sub(r",\s*jessica([.!?…]*)$", r"\1", s, flags=re.IGNORECASE).strip()
    return s
