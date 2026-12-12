import json
import os
import random
import re
import sqlite3
import threading
from typing import Any

from config import (
    DATA_DIR,
    DB_PATH,
    KNOWLEDGE_SNAPSHOT_FILE,
    LOG_DIR,
    MAX_HISTORY_LEN,
    MAX_KNOWLEDGE_ITEMS,
    MAX_LOG_FILES_TO_SCAN,
    MAX_LOG_LINES_PER_FILE,
    get_characters_config,
)
from utils import (
    _GENERIC_QUERY_WORDS,
    extract_search_keywords,
    is_clean_knowledge_entry,
    is_clean_knowledge_fact,
    resolve_target_date_from_query,
    strip_emojis_and_urls,
    vn_now,
    write_daily_log,
)

_DB_LOCK = threading.RLock()
_ROLLING_SUMMARY_CACHE: str = ""
_RECENT_TOPICS: list[str] = []


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA cache_size=-2000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    return conn


def init_db() -> None:
    with _DB_LOCK:
        with _connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'chung',
                    subject TEXT NOT NULL DEFAULT '',
                    fact TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    score INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS member_profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_name TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL DEFAULT '',
                    discord_id TEXT NOT NULL DEFAULT '',
                    roles TEXT NOT NULL DEFAULT '',
                    sect TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS short_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    speaker TEXT NOT NULL,
                    text TEXT NOT NULL,
                    time_str TEXT NOT NULL DEFAULT '',
                    log_tag TEXT NOT NULL DEFAULT 'CHAT',
                    created_at TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_knowledge_pinned_score
                    ON knowledge(pinned DESC, score DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_short_memory_id
                    ON short_memory(id DESC);
                """
            )
            conn.commit()
    _refresh_rolling_summary_sync()


def get_pragma_status() -> dict[str, Any]:
    with _DB_LOCK:
        with _connect() as conn:
            return {
                "journal_mode": conn.execute("PRAGMA journal_mode;").fetchone()[0],
                "cache_size": conn.execute("PRAGMA cache_size;").fetchone()[0],
                "synchronous": conn.execute("PRAGMA synchronous;").fetchone()[0],
                "temp_store": conn.execute("PRAGMA temp_store;").fetchone()[0],
            }


def create_db_backup(dest_path: str) -> bool:
    with _DB_LOCK:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
            if os.path.exists(dest_path):
                os.remove(dest_path)
            with _connect() as src:
                with sqlite3.connect(dest_path) as dst:
                    src.backup(dst)
            return os.path.exists(dest_path)
        except Exception as e:
            print(f"[SQLITE-BACKUP] Lỗi backup DB: {e}", flush=True)
            return False


# ==============================================================================
# KNOWLEDGE TABLE
# ==============================================================================
def upsert_knowledge_item(
    category: str,
    subject: str,
    fact: str,
    source: str = "",
    pinned: int = 0,
    score: int = 1,
) -> bool:
    clean_fact = re.sub(r"\s+", " ", (fact or "").strip())[:450]
    if not is_clean_knowledge_entry(subject, clean_fact, source):
        return False
    clean_cat = (category or "chung").strip() or "chung"
    clean_sub = (subject or "").strip()[:120]
    now_str = vn_now().strftime("%Y-%m-%d %H:%M")

    with _DB_LOCK:
        with _connect() as conn:
            rows = conn.execute("SELECT id, fact, subject, pinned, score FROM knowledge").fetchall()
            low_fact = clean_fact.lower()
            for r in rows:
                ex_fact = str(r["fact"] or "").lower()
                if low_fact == ex_fact or (len(low_fact) > 18 and (low_fact in ex_fact or ex_fact in low_fact)):
                    new_fact = clean_fact if len(clean_fact) >= len(str(r["fact"])) else r["fact"]
                    new_pinned = max(int(r["pinned"] or 0), int(pinned))
                    new_score = max(int(r["score"] or 1), int(score)) + (1 if pinned else 0)
                    conn.execute(
                        """
                        UPDATE knowledge
                        SET category=?, subject=?, fact=?, source=?, pinned=?, score=?, updated_at=?
                        WHERE id=?
                        """,
                        (clean_cat, clean_sub or r["subject"], new_fact, source, new_pinned, new_score, now_str, r["id"]),
                    )
                    conn.commit()
                    return True

            conn.execute(
                """
                INSERT INTO knowledge (category, subject, fact, source, pinned, score, updated_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_cat, clean_sub, clean_fact, source, int(pinned), int(score), now_str, now_str),
            )
            # Giữ giới hạn MAX_KNOWLEDGE_ITEMS (ưu tiên giữ mục pinned và score cao)
            total = conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0]
            if total > MAX_KNOWLEDGE_ITEMS:
                excess = total - MAX_KNOWLEDGE_ITEMS
                conn.execute(
                    """
                    DELETE FROM knowledge
                    WHERE id IN (
                        SELECT id FROM knowledge
                        WHERE pinned = 0
                        ORDER BY score ASC, id ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )
            conn.commit()
            return True


def list_knowledge(limit: int = MAX_KNOWLEDGE_ITEMS) -> list[dict[str, Any]]:
    with _DB_LOCK:
        with _connect() as conn:
            rows = conn.execute(
                """
                SELECT id, category, subject, fact, source, pinned, score, updated_at
                FROM knowledge
                ORDER BY pinned DESC, score DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]


def count_knowledge() -> int:
    with _DB_LOCK:
        with _connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0])


def format_relevant_knowledge(query_text: str, stopwords: set[str] | None = None, limit: int = 5) -> str:
    items = list_knowledge(limit=MAX_KNOWLEDGE_ITEMS)
    if not items:
        return ""
    keywords = extract_search_keywords(query_text, stopwords)
    if not keywords:
        return "\n".join(f"- {x['fact']}" for x in items[:limit])

    scored: list[tuple[int, str]] = []
    for x in items:
        hay = f"{x.get('subject', '')} {x.get('fact', '')}".lower()
        hits = sum(2 for kw in keywords if kw in hay)
        if hits > 0:
            bonus = (3 if x.get("pinned") else 0) + min(3, int(x.get("score") or 1) // 2)
            scored.append((hits + bonus, x["fact"]))
    scored.sort(key=lambda t: t[0], reverse=True)
    return "\n".join(f"- {fact}" for _, fact in scored[:limit])


def has_specific_knowledge_match(query_text: str, stopwords: set[str] | None = None) -> bool:
    items = list_knowledge(limit=MAX_KNOWLEDGE_ITEMS)
    if not items:
        return False
    all_kws = extract_search_keywords(query_text, stopwords)
    specific_kws = [k for k in all_kws if k not in _GENERIC_QUERY_WORDS and len(k) >= 2]
    target_kws = specific_kws if specific_kws else all_kws
    if not target_kws:
        return False
    needed_hits = len(specific_kws) if 1 <= len(specific_kws) <= 2 else (2 if len(specific_kws) >= 3 else 1)
    for item in items:
        hay = f"{item.get('subject', '')} {item.get('fact', '')}".lower()
        hits = sum(1 for kw in target_kws if kw in hay)
        if hits >= needed_hits:
            return True
    return False


def export_knowledge_snapshot(filepath: str = KNOWLEDGE_SNAPSHOT_FILE) -> str:
    items = list_knowledge(limit=MAX_KNOWLEDGE_ITEMS)
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    return filepath


# ==============================================================================
# MEMBER PROFILES TABLE
# ==============================================================================
_KNOWN_SECTS = (
    "Huyền Cơ",
    "Cửu Linh",
    "Huyết Hà",
    "Thiết Y",
    "Tố Vấn",
    "Thần Tương",
    "Toái Mộng",
    "Long Ngâm",
    "Triều Quang",
    "Thương Lan",
)


def _canonical_member_key(name: str) -> str:
    clean = re.sub(r"\([^)]*\)", "", name or "").strip().lower()
    clean = re.sub(r"\s+", " ", clean)
    return clean


def upsert_member_profile(
    display_name: str,
    discord_id: str = "",
    roles: str = "",
    sect: str = "",
    notes: str = "",
) -> bool:
    clean_disp = re.sub(r"\([^)]*\)", "", display_name or "").strip()
    if not clean_disp or clean_disp.lower() in {"jessica", "ayin", "system", "hệ thống", "ẩn danh"}:
        return False
    canon = _canonical_member_key(clean_disp)
    if not canon:
        return False
    detected_sect = sect.strip()
    if not detected_sect and roles:
        for s in _KNOWN_SECTS:
            if s.lower() in roles.lower():
                detected_sect = s
                break
    now_str = vn_now().strftime("%Y-%m-%d %H:%M")

    with _DB_LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM member_profiles WHERE canonical_name=?",
                (canon,),
            ).fetchone()
            if row:
                new_did = discord_id.strip() or row["discord_id"]
                new_roles = roles.strip() or row["roles"]
                new_sect = detected_sect or row["sect"]
                new_notes = notes.strip() or row["notes"]
                conn.execute(
                    """
                    UPDATE member_profiles
                    SET display_name=?, discord_id=?, roles=?, sect=?, notes=?, updated_at=?
                    WHERE id=?
                    """,
                    (clean_disp, new_did, new_roles, new_sect, new_notes, now_str, row["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO member_profiles (canonical_name, display_name, discord_id, roles, sect, notes, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (canon, clean_disp, discord_id.strip(), roles.strip(), detected_sect, notes.strip(), now_str),
                )
            conn.commit()
            return True


def get_member_profiles(query: str = "", limit: int = 10) -> list[dict[str, Any]]:
    q = (query or "").strip().lower()
    with _DB_LOCK:
        with _connect() as conn:
            if q:
                rows = conn.execute(
                    """
                    SELECT display_name, discord_id, roles, sect, notes, updated_at
                    FROM member_profiles
                    WHERE lower(display_name) LIKE ? OR lower(roles) LIKE ? OR lower(sect) LIKE ?
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (f"%{q}%", f"%{q}%", f"%{q}%", limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT display_name, discord_id, roles, sect, notes, updated_at
                    FROM member_profiles
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]


# ==============================================================================
# SHORT MEMORY + ROLLING SUMMARY (~450-600 KÝ TỰ)
# ==============================================================================
def _refresh_rolling_summary_sync() -> str:
    global _ROLLING_SUMMARY_CACHE
    with _DB_LOCK:
        with _connect() as conn:
            rows = conn.execute(
                """
                SELECT speaker, text, time_str
                FROM short_memory
                ORDER BY id DESC
                LIMIT 18
                """
            ).fetchall()
    if not rows:
        _ROLLING_SUMMARY_CACHE = ""
        return ""

    parts: list[str] = []
    for r in reversed(rows):
        spk = re.sub(r"\([^)]*\)", "", str(r["speaker"] or "")).strip() or "Ẩn danh"
        txt = strip_emojis_and_urls(str(r["text"] or ""))
        txt = re.sub(r"\(Đang trả lời/reply.*?\)", "", txt).strip()
        txt = re.sub(r"\|.*$", "", txt).strip()
        if not txt:
            continue
        snippet = txt[:75].rstrip() + ("..." if len(txt) > 75 else "")
        parts.append(f"{spk}: {snippet}")

    summary = " | ".join(parts)
    if len(summary) > 580:
        summary = summary[-580:]
        first_sep = summary.find(" | ")
        if 0 <= first_sep < 120:
            summary = summary[first_sep + 3:]
    _ROLLING_SUMMARY_CACHE = summary.strip()
    return _ROLLING_SUMMARY_CACHE


def get_rolling_summary() -> str:
    if not _ROLLING_SUMMARY_CACHE:
        return _refresh_rolling_summary_sync()
    return _ROLLING_SUMMARY_CACHE


def append_memory(speaker: str, text: str, log_tag: str = "CHAT", write_log: bool = True):
    clean = (text or "").strip()
    if not clean:
        return
    now = vn_now()
    time_str = now.strftime("%H:%M %d/%m")
    created_at = now.strftime("%Y-%m-%d %H:%M:%S")
    with _DB_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO short_memory (speaker, text, time_str, log_tag, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (speaker.strip() or "Ẩn danh", clean[:500], time_str, log_tag, created_at),
            )
            total = conn.execute("SELECT COUNT(*) FROM short_memory").fetchone()[0]
            if total > MAX_HISTORY_LEN:
                excess = total - MAX_HISTORY_LEN
                conn.execute(
                    """
                    DELETE FROM short_memory
                    WHERE id IN (SELECT id FROM short_memory ORDER BY id ASC LIMIT ?)
                    """,
                    (excess,),
                )
            conn.commit()
    _refresh_rolling_summary_sync()
    if write_log:
        write_daily_log(speaker, clean, tag=log_tag)


def format_history(limit: int = 12) -> str:
    with _DB_LOCK:
        with _connect() as conn:
            rows = conn.execute(
                """
                SELECT speaker, text, time_str
                FROM short_memory
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    if not rows:
        return "Chưa có đoạn trò chuyện gần đây."
    lines = [
        f"[{r['time_str']}] {r['speaker']}: {r['text']}"
        for r in reversed(rows)
    ]
    summary = get_rolling_summary()
    if summary and len(summary) >= 60:
        return f"[Tóm tắt mạch chuyện gần đây ({len(summary)} ký tự)]: {summary}\n\n" + "\n".join(lines)
    return "\n".join(lines)


def pick_topic() -> str:
    topics = get_characters_config().get("TOPICS") or ["nhịp sinh hoạt bang hội Linh Lung"]
    avail = [t for t in topics if t not in _RECENT_TOPICS[-3:]] or topics
    chosen = random.choice(avail)
    _RECENT_TOPICS.append(chosen)
    if len(_RECENT_TOPICS) > 10:
        del _RECENT_TOPICS[:-10]
    return chosen


def search_historical_context(query: str, stopwords: set[str] | None = None, max_results: int = 8) -> str:
    keywords = extract_search_keywords(query, stopwords)
    target_date = resolve_target_date_from_query(query)
    scored: list[tuple[int, str]] = []
    cap = max_results * 3

    for item in list_knowledge(limit=MAX_KNOWLEDGE_ITEMS):
        sc = sum(3 for kw in keywords if kw in f"{item.get('subject', '')} {item.get('fact', '')}".lower())
        if sc > 0:
            scored.append((sc + 2, f"[Tri thức đã lưu - {item.get('updated_at', '')}] {item.get('fact', '')}"))
            if len(scored) >= cap:
                break

    if os.path.exists(LOG_DIR) and len(scored) < cap:
        files = sorted([f for f in os.listdir(LOG_DIR) if f.startswith("chat_log_") and f.endswith(".txt")], reverse=True)
        if target_date:
            tfile = f"chat_log_{target_date}.txt"
            if os.path.exists(os.path.join(LOG_DIR, tfile)):
                files = [tfile] + [f for f in files if f != tfile]
        for fname in files[:MAX_LOG_FILES_TO_SCAN]:
            if len(scored) >= cap:
                break
            is_day = bool(target_date and target_date in fname)
            try:
                with open(os.path.join(LOG_DIR, fname), "r", encoding="utf-8") as f:
                    lines = f.readlines()[-MAX_LOG_LINES_PER_FILE:]
                for raw in reversed(lines):
                    line = raw.strip()
                    if not line or "[SYS]" in line or "[LEARN]" in line:
                        continue
                    if is_day and not keywords:
                        scored.append((5, line[:260]))
                        if len([x for x in scored if x[0] == 5]) >= 12:
                            break
                        continue
                    sc = sum(2 for kw in keywords if kw in line.lower()) + (2 if is_day else 0)
                    if sc > 0:
                        scored.append((sc, line[:260]))
                        if len(scored) >= cap:
                            break
            except Exception:
                continue

    if not scored:
        return ""
    scored.sort(key=lambda x: x[0], reverse=True)
    seen, out = set(), []
    for _, line in scored:
        if line[-120:] not in seen:
            seen.add(line[-120:])
            out.append(line)
        if len(out) >= max_results:
            break
    return "\n".join(out)


# ==============================================================================
# MIGRATION TỪ DỮ LIỆU CŨ (learned_knowledge.json + memory_state.json)
# ==============================================================================
_SEEDED_GUILD_KNOWLEDGE = [
    (
        "quy_uoc_bang",
        "Sổ Năng Động Bang",
        "Sổ Năng Động Bang tổng hợp các hoạt động hằng ngày và hằng tuần của bang Linh Lung: Vận Chuyển Bang (1/1 mỗi ngày, làm mới 05:00), Phiêu Bạt Giang Hồ (0/2 mỗi tuần, làm mới 05:00 Thứ Hai), Ai Là Gián Điệp (mở 10:00 mỗi ngày), Giải Đấu Bang Hội (mở 20:00 Thứ Bảy).",
        "seed_spec",
        1,
        10,
    ),
    (
        "meo_game",
        "Côn Lôn Băng Quỳnh",
        "Côn Lôn Băng Quỳnh gồm 60 điểm thu thập trải đều trên 7 khu vực tại bản đồ Côn Lôn Hư (Nghịch Thủy Hàn); khi thành viên hỏi chi tiết tọa độ Băng Quỳnh, ưu tiên đối chiếu kho tri thức đã ghim.",
        "seed_spec",
        1,
        10,
    ),
    (
        "meo_game",
        "Côn Lôn Hư - Kỳ ngộ & Tọa độ",
        "Các mốc tọa độ Côn Lôn Hư từng ghi nhận trong bang: kỳ ngộ Đại Cát đốt lửa (794, 1874), cầu treo (1184, 935), Cát Uyên Phong (1271, 966), kỳ ngộ Trung Cát sau Phượng Minh Cửu Thiên (951, 1147), đút quả cho khỉ (1441, 829), ngâm hồ (1476, 816).",
        "memory_state_extract",
        1,
        8,
    ),
]


def migrate_legacy_data(
    learned_path: str | None = None,
    memory_path: str | None = None,
) -> dict[str, int]:
    init_db()
    with _DB_LOCK:
        with _connect() as conn:
            conn.execute("DELETE FROM knowledge")
            conn.commit()
    stats = {
        "knowledge_loaded": 0,
        "knowledge_rejected": 0,
        "knowledge_seeded": 0,
        "profiles_migrated": 0,
        "short_memory_migrated": 0,
    }

    # 1. Seed tri thức chuẩn (ghim)
    for cat, sub, fact, src, pinned, score in _SEEDED_GUILD_KNOWLEDGE:
        if upsert_knowledge_item(cat, sub, fact, source=src, pinned=pinned, score=score):
            stats["knowledge_seeded"] += 1

    # 2. Migrate learned_knowledge.json nếu tồn tại
    if learned_path and os.path.exists(learned_path):
        try:
            with open(learned_path, "r", encoding="utf-8") as f:
                raw_k = json.load(f)
            if isinstance(raw_k, list):
                for item in raw_k:
                    if not isinstance(item, dict):
                        stats["knowledge_rejected"] += 1
                        continue
                    fact = str(item.get("fact", "")).strip()
                    subj = str(item.get("subject", "")).strip()
                    cat = str(item.get("category", "chung")).strip() or "chung"
                    src = str(item.get("source", "legacy")).strip()
                    if not is_clean_knowledge_entry(subj, fact, src):
                        stats["knowledge_rejected"] += 1
                        continue
                    if cat == "thanh_vien" and subj:
                        m_role = re.search(r"\[Role:\s*([^\]]+)\]", fact)
                        roles_txt = m_role.group(1).strip() if m_role else ""
                        upsert_member_profile(subj, roles=roles_txt, notes=fact)
                    pinned = 1 if any(k in f"{subj} {fact}".lower() for k in ("băng quỳnh", "sổ năng động bang")) else 0
                    score = 5 if pinned else 2
                    if upsert_knowledge_item(cat, subj, fact, source=src, pinned=pinned, score=score):
                        stats["knowledge_loaded"] += 1
                    else:
                        stats["knowledge_rejected"] += 1
        except Exception as e:
            print(f"[MIGRATE] Lỗi đọc {learned_path}: {e}", flush=True)

    # 3. Migrate memory_state.json nếu tồn tại
    if memory_path and os.path.exists(memory_path):
        try:
            with open(memory_path, "r", encoding="utf-8") as f:
                raw_m = json.load(f)
            mem_list = raw_m.get("recent_memory", []) if isinstance(raw_m, dict) else (raw_m if isinstance(raw_m, list) else [])
            seen_profiles: set[str] = set()
            with _DB_LOCK:
                with _connect() as conn:
                    conn.execute("DELETE FROM short_memory")
                    conn.commit()
            for entry in mem_list[-MAX_HISTORY_LEN:]:
                if not isinstance(entry, dict):
                    continue
                spk = str(entry.get("speaker", "Ẩn danh")).strip() or "Ẩn danh"
                txt = str(entry.get("text", "")).strip()
                tstr = str(entry.get("time", "")).strip()
                if not txt:
                    continue
                # Tách thông tin profile thành viên từ speaker dạng "Tên (Role1, Role2, Môn phái)"
                m_prof = re.match(r"^([^()]+?)\s*\(([^)]+)\)$", spk)
                if m_prof:
                    pname = m_prof.group(1).strip()
                    proles = m_prof.group(2).strip()
                    if upsert_member_profile(pname, roles=proles):
                        canon = _canonical_member_key(pname)
                        if canon not in seen_profiles:
                            seen_profiles.add(canon)
                            stats["profiles_migrated"] += 1

                # Nạp vào short_memory (không ghi đè log ngày cũ)
                with _DB_LOCK:
                    with _connect() as conn:
                        conn.execute(
                            "INSERT INTO short_memory (speaker, text, time_str, log_tag, created_at) VALUES (?, ?, ?, ?, ?)",
                            (spk, txt[:500], tstr, "MIGRATE", vn_now().strftime("%Y-%m-%d %H:%M:%S")),
                        )
                        conn.commit()
                stats["short_memory_migrated"] += 1
            _refresh_rolling_summary_sync()
        except Exception as e:
            print(f"[MIGRATE] Lỗi đọc {memory_path}: {e}", flush=True)

    export_knowledge_snapshot()
    return stats
