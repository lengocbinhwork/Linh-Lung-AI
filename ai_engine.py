import asyncio
import html as _html
import json
import re
import time
from urllib.parse import quote_plus

try:
    import aiohttp
except ImportError:
    aiohttp = None

try:
    from google.genai import types
except ImportError:
    types = None

from config import (
    FALLBACK_MODELS,
    client_1,
    client_2,
    get_cached_gemini_clients,
    get_characters_config,
)
from gdrive_sync import sync_knowledge_to_drive_sync
from memory_engine import (
    append_memory,
    format_history,
    format_relevant_knowledge,
    upsert_knowledge_item,
)
from utils import (
    clean_awkward_words,
    clean_reply_text,
    clean_ayin_style,
    strip_repetitive_openers,
    strip_rp_action_markup,
    expand_search_query,
    is_clean_knowledge_fact,
    is_web_search_allowed,
    write_daily_log,
)

state_lock = asyncio.Lock()
_discover_locks: dict[str, asyncio.Lock] = {}
LAST_AI_SPOKE_TS = 0.0
last_spoken_char_key: str | None = None
last_webhook_sent_ts: float = 0.0
last_reply_time = {"char_1": 0.0, "char_2": 0.0}
MIN_WEBHOOK_GAP_SEC: float = 8.0

def get_last_ai_spoke_ts() -> float:
    return LAST_AI_SPOKE_TS


def get_last_spoken_char_key() -> str | None:
    return last_spoken_char_key

_COHERENCE_NOTE = (
    "Bộ lọc tự kiểm tra trước khi xuất lời thoại:\n"
    "1) Chỉ xuất lời thoại trực tiếp, ngắn gọn 1 đoạn liền mạch (1-2 câu). TUYỆT ĐỐI KHÔNG dùng *...*, (...) hay [...] để miêu tả hành động/biểu cảm.\n"
    "2) Không lặp lại từ đệm (Hừm, Ừm, Hừ, Hì hì, Haha, Ôi dào, Tỷ cứ khéo lo...) vừa xuất hiện ở 2-3 lượt trước; đa số câu vào thẳng ý chính.\n"
    "3) AYin: hạn chế tối đa 'thanh kiếm không có mắt' và không kết thúc liên tiếp các câu bằng ', Jessica.'; vừa đanh đá/dọa kiếm vừa ngầm quan tâm nhắc nhở.\n"
    "4) Vai vế cố định: AYin là tỷ tỷ (chị lớn), Jessica là muội muội (em nhỏ) — luôn giữ đúng xưng hô tỷ-muội (Jessica gọi AYin là tỷ/tỷ tỷ, tự xưng muội; AYin gọi Jessica là muội/nha đầu, tự xưng tỷ/ta), tuyệt đối không đảo ngược; cả hai đều là nữ, giữ nhất quán đại từ nữ tính, không dùng từ kỹ thuật như GIF, icon, emoji, emoij."
)

def _inject_coherence_prompt(payload):
    if isinstance(payload, str) and payload.strip():
        if "Quy tắc đối đáp tự nhiên:" in payload:
            return payload
        return f"{payload.rstrip()}\n\n{_COHERENCE_NOTE}"
    return payload


def generate_reply_sync(
    char_key: str,
    instruction: str,
    is_guide: bool = False,
    archive_context: str = "",
    knowledge_context: str = "",
    media_context: str = "",
    image_attachments: list[dict] | None = None,
) -> str:
    if types is None:
        raise RuntimeError("Thiếu thư viện google-genai.")
    chars = get_characters_config()["characters"]
    char = chars[char_key]
    pool_entries = get_cached_gemini_clients()
    if not pool_entries and char.get("client") is not None:
        pool_entries = [(1, 1, char.get("client"))]
    if not pool_entries:
        raise RuntimeError(f"Chưa cấu hình GEMINI_API_KEY cho {char['name']}")

    extra = []
    if knowledge_context:
        extra.append(f"Tri thức bang hội & thông tin đã tự học liên quan:\n{knowledge_context}")
    if archive_context:
        extra.append(f"Dữ liệu truy tìm được từ nhật ký lịch sử các ngày trước:\n{archive_context}")
    if media_context:
        extra.append(f"Nội dung tài liệu trích xuất từ ảnh/link đính kèm:\n{media_context}")

    recent_hist = format_history(limit=6)
    prompt = (
        f"Lịch sử trò chuyện gần đây:\n{recent_hist}"
        + ("\n\n" + "\n\n".join(extra) if extra else "")
        + f"\n\nTình huống hiện tại: {instruction}"
    )

    contents_payload: str | list = _inject_coherence_prompt(prompt)
    if image_attachments:
        parts: list = [_inject_coherence_prompt(prompt)]
        for img in image_attachments:
            parts.append(types.Part.from_bytes(data=img["bytes"], mime_type=img["mime_type"]))
        contents_payload = parts

    max_tok = 1000 if (is_guide and ('LIỆT KÊ ĐẦY ĐỦ' in instruction or 'băng quỳnh' in instruction.lower())) else (650 if (is_guide or archive_context or media_context) else 160)
    last_err = None
    for _k_idx, _k_tot, gemini_client in pool_entries:
        if gemini_client is None:
            continue
        for model_name in FALLBACK_MODELS:
            try:
                resp = gemini_client.models.generate_content(
                    model=model_name,
                    contents=contents_payload,
                    config=types.GenerateContentConfig(
                        system_instruction=char["prompt"],
                        temperature=0.75 if (archive_context or media_context) else (0.8 if is_guide else 0.85),
                        max_output_tokens=max_tok,
                    ),
                )
                cleaned = clean_reply_text(getattr(resp, "text", None) or "")
                if cleaned:
                    out_txt = strip_rp_action_markup(clean_awkward_words(cleaned))
                    out_txt = strip_repetitive_openers(out_txt, recent_history_text=recent_hist)
                    if char_key == "char_2":
                        out_txt = clean_ayin_style(out_txt, recent_history_text=recent_hist)
                    return out_txt
            except Exception as e:
                last_err = e
                continue
    raise RuntimeError(f"Tất cả model thất bại cho {char['name']}: {last_err}")


async def send_webhook(
    char_key: str,
    content: str,
    mention_user_ids: list[int] | None = None,
    mention_role_ids: list[int] | None = None,
) -> bool:
    global LAST_AI_SPOKE_TS, last_webhook_sent_ts, last_spoken_char_key
    if aiohttp is None:
        return False
    chars = get_characters_config()["characters"]
    char = chars[char_key]
    webhook_url = char.get("webhook", "")
    if not webhook_url or webhook_url.startswith("YOUR_") or not content:
        return False
    allowed = {"parse": []}
    if mention_user_ids:
        allowed["users"] = [str(uid) for uid in dict.fromkeys(mention_user_ids)]
    if mention_role_ids:
        allowed["roles"] = [str(rid) for rid in dict.fromkeys(mention_role_ids)]

    async with state_lock:
        now_m = asyncio.get_running_loop().time()
        wait_gap = MIN_WEBHOOK_GAP_SEC - (now_m - last_webhook_sent_ts)
        if wait_gap > 0:
            await asyncio.sleep(min(wait_gap, 12.0))
        last_webhook_sent_ts = asyncio.get_running_loop().time()

    chunks: list[str] = []
    if len(content) <= 1900:
        chunks = [content]
    else:
        cur = ""
        for ln in content.splitlines():
            cand = f"{cur}\n{ln}".strip() if cur else ln
            if len(cand) <= 1880:
                cur = cand
            else:
                if cur:
                    chunks.append(cur)
                while len(ln) > 1880:
                    chunks.append(ln[:1880])
                    ln = ln[1880:]
                cur = ln
        if cur:
            chunks.append(cur)

    try:
        sent_any = False
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            for idx, ch_txt in enumerate(chunks):
                payload = {
                    "username": char["name"],
                    "content": ch_txt[:1900],
                    "allowed_mentions": allowed if idx == 0 else {"parse": []},
                }
                async with session.post(webhook_url, json=payload) as resp:
                    if resp.status in (200, 204):
                        LAST_AI_SPOKE_TS = time.time()
                        last_spoken_char_key = char_key
                        sent_any = True
                    else:
                        print(f"[WEBHOOK] Lỗi gửi {char['name']} (HTTP {resp.status}): {await resp.text()}")
                        return sent_any
                if idx + 1 < len(chunks):
                    await asyncio.sleep(1.0)
        return sent_any
    except Exception as e:
        print(f"[WEBHOOK] Ngoại lệ gửi {char['name']}: {e}")
        return False


async def speak_as(
    char_key: str,
    instruction: str,
    mention_user_ids: list[int] | None = None,
    is_guide: bool = False,
    log_tag: str = "AI_REPLY",
    archive_context: str = "",
    knowledge_context: str = "",
    media_context: str = "",
    image_attachments: list[dict] | None = None,
) -> bool:
    global last_spoken_char_key
    chars = get_characters_config()["characters"]
    char = chars[char_key]
    try:
        reply = await asyncio.to_thread(
            generate_reply_sync,
            char_key,
            instruction,
            is_guide,
            archive_context,
            knowledge_context,
            media_context,
            image_attachments,
        )
    except Exception as e:
        print(f"[AI] Lỗi tạo câu cho {char['name']}: {e}")
        return False

    if mention_user_ids:
        prefix = " ".join(f"<@{uid}>" for uid in dict.fromkeys(mention_user_ids) if uid)
        if prefix and not re.search(rf"(?<!\d){re.escape(prefix)}(?!\d)", reply):
            reply = f"{prefix} {reply}".strip()
    ok = await send_webhook(char_key, reply, mention_user_ids=mention_user_ids)
    if ok:
        async with state_lock:
            await asyncio.to_thread(append_memory, char["name"], reply, log_tag)
            last_reply_time[char_key] = asyncio.get_running_loop().time()
            last_spoken_char_key = char_key
    return ok


def extract_facts_with_gemini_sync(speaker: str, text: str, roles_str: str = "") -> list[dict]:
    clients = get_cached_gemini_clients()
    if not clients or types is None:
        return []
    role_line = f"Chức vụ/Môn phái hiện tại trên Discord của '{speaker}': {roles_str}\n" if roles_str else ""
    prompt = (
        "Bạn là bộ lọc trích xuất tri thức dài hạn cho bang hội Linh Lung (game Nghịch Thủy Hàn).\n"
        f"{role_line}Nội dung từ '{speaker}': \"{text[:2500]}\"\n\n"
        "Trích xuất thông tin đáng nhớ lâu dài (thành viên/môn phái/chức vụ/sở thích, mẹo/tọa độ game, lịch/quy ước bang, tài liệu hướng dẫn, yêu cầu ghi nhớ).\n"
        "Không có thì trả về đúng: NONE\n"
        "Có thì trả về JSON array tối đa 2 phần tử: "
        '[{"category": "thanh_vien|meo_game|quy_uoc_bang", "subject": "tên/chủ đề", "fact": "tóm tắt <180 ký tự"}]'
    )
    for _k_idx, _k_tot, extractor_client in clients[:min(4, len(clients))]:
        for model_name in FALLBACK_MODELS:
            try:
                resp = extractor_client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=0.1, max_output_tokens=220),
                )
                raw = (getattr(resp, "text", None) or "").strip()
                if not raw or raw.upper() == "NONE":
                    return []
                m = re.search(r"\[.*\]", raw, flags=re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed, list):
                        return [x for x in parsed if isinstance(x, dict)]
            except Exception as exc:
                if "429" in repr(exc) or "RESOURCE_EXHAUSTED" in repr(exc):
                    break
                continue
    return []


def should_attempt_learning(text: str) -> bool:
    clean = (text or "").strip()
    if len(clean) < 14 or clean.startswith(("+", "/", "!", ".")):
        return False
    cfg = get_characters_config()
    explicit_keywords = cfg["EXPLICIT_LEARN_KEYWORDS"]
    extra_hints = cfg["LEARNING_HINT_KEYWORDS"]
    low = clean.lower()
    if any(k in low for k in explicit_keywords):
        return True
    if extra_hints and any(k in low for k in extra_hints):
        return True
    if len(clean) >= 40 and not clean.endswith("?") and any(
        w in low for w in (" là ", " nằm ở", " ở khu ", " mở lúc", " vào lúc", " cần ")
    ):
        return True
    return False


async def learn_from_message_bg(speaker: str, text: str, roles_str: str = ""):
    try:
        facts = await asyncio.to_thread(extract_facts_with_gemini_sync, speaker, text, roles_str)
        if not facts:
            return
        changed = False
        async with state_lock:
            for item in facts[:2]:
                fact_text = str(item.get("fact", "")).strip()
                if (
                    roles_str
                    and roles_str != "Thành viên"
                    and str(item.get("category", "")) == "thanh_vien"
                    and roles_str.lower() not in fact_text.lower()
                ):
                    fact_text = f"{fact_text} [Role: {roles_str}]"
                ok = await asyncio.to_thread(
                    upsert_knowledge_item,
                    str(item.get("category", "chung")),
                    str(item.get("subject", speaker)),
                    fact_text,
                    speaker,
                )
                if ok:
                    changed = True
                    await asyncio.to_thread(
                        write_daily_log,
                        "SYSTEM",
                        f"[TỰ HỌC] ({item.get('category', 'chung')}) {fact_text}",
                        "LEARN",
                    )
        if changed:
            await asyncio.to_thread(sync_knowledge_to_drive_sync)
    except Exception as e:
        print(f"[LEARN] Lỗi tự học nền: {e}")


async def _public_web_search_async(q: str) -> str:
    if aiohttp is None:
        return ""
    out_lines: list[str] = []
    ua = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
    }
    timeout = aiohttp.ClientTimeout(total=4.0)

    async def _fetch_wiki(session, lang: str, suffix: str) -> list[str]:
        found: list[str] = []
        api_url = (
            f"https://{lang}.wikipedia.org/w/api.php"
            f"?action=query&list=search&srsearch={quote_plus(f'{q} {suffix}')}&utf8=&format=json&srlimit=2"
        )
        try:
            async with session.get(api_url, headers=ua) as resp:
                if resp.status != 200:
                    return found
                data = await resp.json(content_type=None)
            for item in (data.get("query", {}).get("search") or []):
                title = str(item.get("title") or "").strip()
                snip = _html.unescape(re.sub(r"<[^>]+>", " ", str(item.get("snippet") or "")))
                snip = re.sub(r"\s+", " ", snip).strip()
                if snip and len(snip) >= 15:
                    found.append(f"[{lang.upper()}] {title}: {snip}"[:240])
        except Exception as e:
            print(f"[AUTO-LEARN-WEB] Wiki {lang} lỗi: {repr(e)[:120]}", flush=True)
        return found

    async def _fetch_ddg(session) -> list[str]:
        found: list[str] = []
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(f'{q} Nghịch Thủy Hàn')}"
        try:
            async with session.get(url, headers=ua) as resp:
                if resp.status != 200:
                    return found
                raw_html = await resp.text(errors="replace")
            snips = re.findall(r'class="result__snippet[^"]*"[^>]*>(.*?)</(?:a|div)>', raw_html, flags=re.S)
            for s in snips[:3]:
                txt = _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
                txt = re.sub(r"\s+", " ", txt).strip()
                if len(txt) >= 15:
                    found.append(txt[:240])
        except Exception as e:
            print(f"[AUTO-LEARN-WEB] DDG lỗi: {repr(e)[:120]}", flush=True)
        return found

    async with aiohttp.ClientSession(timeout=timeout) as session:
        wiki_results = await asyncio.gather(
            _fetch_wiki(session, "vi", "Nghịch Thủy Hàn"),
            _fetch_wiki(session, "zh", "逆水寒"),
        )
        for batch in wiki_results:
            for line in batch:
                if line not in out_lines:
                    out_lines.append(line)
        if not out_lines:
            for line in await _fetch_ddg(session):
                if line not in out_lines:
                    out_lines.append(line)

    return ("\n- ").join([""] + out_lines[:4]).strip() if out_lines else ""


async def auto_discover_knowledge_if_missing(
    query_text: str,
    context_text: str = "",
    speaker: str = "Hệ thống",
    has_media: bool = False,
) -> str:
    if not is_web_search_allowed(query_text, has_media=has_media):
        return ""
    clean_q = expand_search_query(query_text)
    if len(clean_q) < 4:
        return ""

    q_key = clean_q.lower()[:120]
    q_lock = _discover_locks.setdefault(q_key, asyncio.Lock())
    async with q_lock:
        def _web_search_and_extract() -> list[dict]:
            if types is None:
                return []
            ctx_part = ("\nNgữ cảnh tham khảo: " + context_text[:400]) if context_text else ""
            schema_hint = '[{"category": "meo_game", "subject": "Côn Lôn Hư - Kỳ ngộ", "fact": "Tên kỳ ngộ, tọa độ (x,y) nếu có, NPC/điều kiện (<420 ký tự)"}]'
            prompt = (
                "Bạn là trợ lý tra cứu dữ liệu game Nghịch Thủy Hàn (Sword of Justice / 逆水寒). "
                "Hãy tìm thông tin kỳ ngộ, NPC và tọa độ (x, y) của khu vực được hỏi. "
                "Chỉ lấy tọa độ/chi tiết có thật, KHÔNG tự bịa tọa độ. "
                "Trả về tối đa 5 mục JSON array thuần túy: "
                + schema_hint
                + ". Không có thì trả về []."
                + "\nTruy vấn: "
                + clean_q[:400]
                + ctx_part
            )
            clients = get_cached_gemini_clients()
            for key_idx, key_total, pool_client in clients[:min(4, len(clients))]:
                for model_name in FALLBACK_MODELS[:2]:
                    for use_search in (True, False):
                        try:
                            cfg = types.GenerateContentConfig(
                                tools=[{"google_search": {}}] if use_search else None,
                                temperature=0.15,
                                max_output_tokens=1000,
                            )
                            resp = pool_client.models.generate_content(
                                model=model_name,
                                contents=prompt,
                                config=cfg,
                            )
                            raw = (getattr(resp, "text", None) or "").strip()
                            if raw:
                                m = re.search(r"\[.*\]", raw, flags=re.DOTALL)
                                if m:
                                    parsed = json.loads(m.group(0))
                                    if isinstance(parsed, list):
                                        items = [x for x in parsed if isinstance(x, dict)]
                                        if items:
                                            return items
                        except Exception as exc:
                            err_s = repr(exc)
                            if "429" in err_s or "RESOURCE_EXHAUSTED" in err_s:
                                break
                            continue
                    else:
                        continue
                    break
            return []

        try:
            facts = await asyncio.wait_for(asyncio.to_thread(_web_search_and_extract), timeout=18.0)
        except Exception:
            facts = []

        if not facts:
            snip = await _public_web_search_async(clean_q)
            if snip:
                facts = [{"category": "meo_game", "subject": clean_q[:45], "fact": snip[:420]}]

        if not facts or not isinstance(facts, list):
            return ""

        added = 0
        for item in facts[:5]:
            if not isinstance(item, dict):
                continue
            fact_txt = re.sub(r"\s+", " ", str(item.get("fact", "")).strip())
            if not is_clean_knowledge_fact(fact_txt):
                continue
            cat = str(item.get("category", "meo_game")).strip() or "meo_game"
            subj = str(item.get("subject", clean_q[:50])).strip() or clean_q[:50]
            ok = await asyncio.to_thread(upsert_knowledge_item, cat, subj, fact_txt, f"web_search:{speaker}")
            if ok:
                added += 1

        if added > 0:
            try:
                await asyncio.to_thread(sync_knowledge_to_drive_sync)
            except Exception as e:
                print(f"[AUTO-LEARN] Lỗi đồng bộ tri thức: {e}", flush=True)

        stopwords = get_characters_config()["VN_STOPWORDS"]
        return await asyncio.to_thread(format_relevant_knowledge, clean_q, stopwords, 5)
