import asyncio
import html
import re
from urllib.parse import urlparse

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
    LINK_FETCH_TIMEOUT_SEC,
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_MESSAGE,
    MAX_LINK_RAW_BYTES,
    MAX_LINK_TEXT_CHARS,
    MAX_LINKS_PER_MESSAGE,
    get_cached_gemini_clients,
)

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
URL_REGEX = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


async def collect_image_attachments(message) -> list[dict]:
    images: list[dict] = []
    for att in getattr(message, "attachments", []) or []:
        if len(images) >= MAX_IMAGES_PER_MESSAGE:
            break
        ctype = (getattr(att, "content_type", "") or "").lower()
        fname = (getattr(att, "filename", "") or "image.png").strip()
        is_image = ctype.startswith("image/") or fname.lower().endswith(IMAGE_EXTENSIONS)
        if not is_image:
            continue
        size = getattr(att, "size", 0) or 0
        if size > MAX_IMAGE_BYTES:
            continue
        try:
            raw_bytes = await att.read()
            if not raw_bytes or len(raw_bytes) > MAX_IMAGE_BYTES:
                continue
            mime = ctype.split(";")[0].strip() if ctype.startswith("image/") else "image/png"
            images.append({"filename": fname, "mime_type": mime, "bytes": raw_bytes})
        except Exception as e:
            print(f"[MEDIA-IMG] Không tải được ảnh {fname}: {e}")
    return images


def _html_to_clean_text(raw_html: str) -> tuple[str, str]:
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_html, flags=re.IGNORECASE | re.DOTALL)
    title = html.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip() if title_match else ""
    cleaned = re.sub(
        r"<(script|style|noscript|svg|nav|footer|header|aside)[^>]*>.*?</\1>",
        " ",
        raw_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(r"<!--.*?-->", " ", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r"<(br|p|div|li|tr|h[1-6]|section|article)[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in cleaned.splitlines()]
    lines = [ln for ln in lines if ln]
    text = "\n".join(lines)[:MAX_LINK_TEXT_CHARS]
    return title, text


async def _fetch_single_url_content(session, url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    if parsed.path.lower().endswith(IMAGE_EXTENSIONS):
        return ""
    try:
        async with session.get(
            url,
            allow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; LinhLungBot/1.0)"},
        ) as resp:
            if resp.status >= 400:
                return f"- Link ({url}): Không truy cập được (HTTP {resp.status})."
            ctype = (resp.headers.get("Content-Type", "") or "").lower()
            if not any(t in ctype for t in ("text/html", "text/plain", "application/json", "application/xml")):
                return f"- Link ({url}): Định dạng tệp `{ctype or 'không rõ'}`, không phải trang văn bản."
            raw_bytes = await resp.content.read(MAX_LINK_RAW_BYTES)
            charset = resp.charset or "utf-8"
            decoded = raw_bytes.decode(charset, errors="replace")
            if "text/html" in ctype:
                title, text = _html_to_clean_text(decoded)
                if not text:
                    return f"- Link ({url}): Trang trống hoặc chặn đọc tự động."
                header = f"Tiêu đề: {title} | " if title else ""
                return f"- Link ({url}) [{header}Nội dung trích xuất]:\n{text}"
            plain = re.sub(r"\s+", " ", decoded).strip()[:MAX_LINK_TEXT_CHARS]
            return f"- Link ({url}) [Nội dung văn bản]:\n{plain}" if plain else ""
    except Exception as e:
        return f"- Link ({url}): Không đọc được nội dung ({type(e).__name__})."


async def extract_links_context(text: str) -> str:
    if aiohttp is None:
        return ""
    raw_urls = URL_REGEX.findall(text or "")
    if not raw_urls:
        return ""
    unique_urls: list[str] = []
    for u in raw_urls:
        clean_u = u.rstrip(".,;:!?)]}")
        if clean_u and clean_u not in unique_urls:
            unique_urls.append(clean_u)
        if len(unique_urls) >= MAX_LINKS_PER_MESSAGE:
            break
    if not unique_urls:
        return ""
    timeout = aiohttp.ClientTimeout(total=LINK_FETCH_TIMEOUT_SEC)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        tasks = [_fetch_single_url_content(session, u) for u in unique_urls]
        results = await asyncio.gather(*tasks, return_exceptions=False)
    blocks = [r for r in results if r]
    return "\n\n".join(blocks)


def extract_gif_urls_from_message(message) -> list[str]:
    urls: list[str] = []
    txt = getattr(message, "content", "") or ""
    for part in txt.replace("\n", " ").split():
        clean_u = part.strip("<>()\"'].,;!?")
        low_u = clean_u.lower()
        if clean_u.startswith(("http://", "https://")) and (
            ".gif" in low_u or "tenor.com" in low_u or "giphy.com" in low_u
        ):
            if clean_u not in urls:
                urls.append(clean_u)
    for emb in getattr(message, "embeds", []) or []:
        val = getattr(emb, "url", None)
        if isinstance(val, str) and (".gif" in val.lower() or "tenor.com" in val.lower() or "giphy.com" in val.lower()):
            if val not in urls:
                urls.append(val)
        img_obj = getattr(emb, "image", None) or getattr(emb, "thumbnail", None)
        iurl = getattr(img_obj, "url", None) if img_obj else None
        if isinstance(iurl, str) and (".gif" in iurl.lower() or "tenor.com" in iurl.lower() or "giphy.com" in iurl.lower()):
            if iurl not in urls:
                urls.append(iurl)
    for att in getattr(message, "attachments", []) or []:
        ctype = (getattr(att, "content_type", "") or "").lower()
        fname = (getattr(att, "filename", "") or "").lower()
        aurl = getattr(att, "url", None)
        if ("gif" in ctype or fname.endswith(".gif")) and isinstance(aurl, str) and aurl not in urls:
            urls.append(aurl)
    return urls[:3]


async def fetch_sticker_and_gif_bytes(message, existing_images: list[dict], gif_urls: list[str]) -> list[dict]:
    if aiohttp is None:
        return list(existing_images)
    out = list(existing_images)
    sticker_items = getattr(message, "stickers", None) or []
    for st in sticker_items:
        if len(out) >= MAX_IMAGES_PER_MESSAGE:
            break
        st_url = getattr(st, "url", None)
        if isinstance(st_url, str) and st_url.startswith(("http://", "https://")):
            if not any(x.get("filename", "").startswith("sticker_") for x in out):
                try:
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as sess:
                        async with sess.get(st_url) as resp:
                            if resp.status == 200:
                                sbytes = await resp.read()
                                if 0 < len(sbytes) <= MAX_IMAGE_BYTES:
                                    smime = (
                                        "image/gif"
                                        if st_url.lower().endswith(".gif")
                                        else ("image/png" if st_url.lower().endswith(".png") else "image/webp")
                                    )
                                    out.append(
                                        {
                                            "filename": f"sticker_{getattr(st, 'id', 'item')}.png",
                                            "mime_type": smime,
                                            "bytes": sbytes,
                                        }
                                    )
                except Exception:
                    pass
    if gif_urls and not out:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as gsess:
                for idx, g_url in enumerate(gif_urls[:2]):
                    async with gsess.get(g_url) as gresp:
                        if gresp.status == 200:
                            gbytes = await gresp.read()
                            if 0 < len(gbytes) <= MAX_IMAGE_BYTES:
                                out.append({"filename": f"gif_{idx+1}.gif", "mime_type": "image/gif", "bytes": gbytes})
        except Exception:
            pass
    return out


def describe_images_with_gemini_sync(images: list[dict], user_caption: str = "") -> str:
    clients = get_cached_gemini_clients()
    if not clients or types is None or not images:
        return ""
    prompt = (
        "Hãy phân tích kỹ cả biểu cảm, hành động, khung cảnh và sắc thái tự nhiên (không dùng từ kỹ thuật như GIF, icon, emoji) trong các hình ảnh đính kèm:\n"
        "- Nếu là ảnh biểu cảm/meme/nhân vật: nêu rõ biểu cảm khuôn mặt, hành động/tư thế, sắc thái cảm xúc và ý nghĩa biểu cảm đó.\n"
        "- Nếu có chữ, bảng biểu, thông số, tọa độ, lịch sự kiện hoặc tài liệu game: trích xuất chính xác, súc tích.\n"
        "Trình bày ngắn gọn, rõ ý bằng tiếng Việt."
    )
    if user_caption:
        prompt += f"\nLời nhắn kèm theo của người gửi: \"{user_caption}\""

    parts: list = [prompt]
    for img in images:
        parts.append(types.Part.from_bytes(data=img["bytes"], mime_type=img["mime_type"]))

    for _k_idx, _k_tot, vision_client in clients:
        for model_name in FALLBACK_MODELS:
            try:
                resp = vision_client.models.generate_content(
                    model=model_name,
                    contents=parts,
                    config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=450),
                )
                extracted = (getattr(resp, "text", None) or "").strip()
                if extracted:
                    return extracted
            except Exception as e:
                err_s = repr(e)
                print(f"[MEDIA-IMG] Key#{_k_idx}/{_k_tot} lỗi {model_name}: {err_s[:120]}")
                if "429" in err_s or "RESOURCE_EXHAUSTED" in err_s:
                    break
                continue
    return ""
