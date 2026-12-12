import asyncio
import random
import time

try:
    import discord
except ImportError:
    discord = None

from ai_engine import (
    get_last_ai_spoke_ts,
    auto_discover_knowledge_if_missing,
    learn_from_message_bg,
    send_webhook,
    should_attempt_learning,
    speak_as,
    state_lock,
)
from config import (
    FOLLOWUP_WINDOW_SEC,
    MAX_KNOWLEDGE_ITEMS,
    RANDOM_CHAT_CHANCE,
    RANDOM_CHAT_COOLDOWN_SEC,
    UNMENTIONED_REPLY_CHANCE,
    WATCH_CHANNEL_ID,
    get_characters_config,
    reload_all_static_configs,
)
from gdrive_sync import (
    code_watch_loop,
    drive_sync_loop,
    restore_missing_logs_from_drive_sync,
    sync_code_if_changed_sync,
    sync_data_files_to_drive_sync,
    sync_knowledge_to_drive_sync,
    upload_log_to_drive_sync,
)
from media_extractor import (
    collect_image_attachments,
    describe_images_with_gemini_sync,
    extract_gif_urls_from_message,
    extract_links_context,
    fetch_sticker_and_gif_bytes,
)
from memory_engine import (
    append_memory,
    count_knowledge,
    format_relevant_knowledge,
    get_member_profiles,
    has_specific_knowledge_match,
    init_db,
    list_knowledge,
    search_historical_context,
    upsert_knowledge_item,
    upsert_member_profile,
)
from schedulers import (
    auto_chat_loop,
    bangchien_schedule_loop,
    guild_reminder_loop,
    holiday_greeting_loop,
)
from utils import (
    analyze_visual_cues,
    extract_emoji_info,
    extract_search_keywords,
    format_member_roles_str,
    get_member_roles,
    has_admin_sync_permission,
    is_web_search_allowed,
    resolve_called_characters,
    resolve_target_date_from_query,
)

last_random_chat_ts = 0.0


def _is_deep_game_question(text: str) -> bool:
    guide_kws = get_characters_config()["GUIDE_KEYWORDS"]
    return any(k in (text or "").lower() for k in guide_kws)


def _is_history_lookup_needed(text: str) -> bool:
    cfg = get_characters_config()
    low = (text or "").lower()
    if any(k in low for k in cfg["HISTORY_QUERY_KEYWORDS"]) or resolve_target_date_from_query(low) is not None:
        return True
    kws = extract_search_keywords(low, cfg["VN_STOPWORDS"])
    if kws and ("?" in low or any(w in low for w in ("ai", "gì", "đâu", "nào", "nhiêu", "tên", "phái", "chức vụ", "role"))):
        return True
    return False


def _should_catch_random_chat(text: str, has_media: bool = False) -> bool:
    global last_random_chat_ts
    clean = (text or "").strip()
    em_chk = extract_emoji_info(clean)
    if not has_media and not em_chk["has_emoji"] and (len(clean) < 4 or clean.startswith(("+", "/", "!", "."))):
        return False
    now = time.time()
    if (now - last_random_chat_ts) < RANDOM_CHAT_COOLDOWN_SEC:
        return False
    chance = max(UNMENTIONED_REPLY_CHANCE, RANDOM_CHAT_CHANCE) if (now - get_last_ai_spoke_ts()) <= FOLLOWUP_WINDOW_SEC else RANDOM_CHAT_CHANCE
    has_gif_txt = (".gif" in clean.lower()) or ("tenor.com" in clean.lower()) or ("giphy.com" in clean.lower())
    eff_chance = min(0.98, max(chance + 0.40, 0.85)) if (em_chk["has_emoji"] or has_gif_txt) else chance
    if random.random() < eff_chance:
        last_random_chat_ts = now
        return True
    return False


async def _extract_reply_context(message) -> tuple[str, str | None, object | None]:
    if not message.reference or not message.reference.message_id:
        return "", None, None
    ref_msg = message.reference.resolved
    if discord is None or not isinstance(ref_msg, discord.Message):
        try:
            ref_msg = await message.channel.fetch_message(message.reference.message_id)
        except Exception:
            return "", None, None
    ref_author = getattr(ref_msg.author, "display_name", None) or ref_msg.author.name
    ref_roles = get_member_roles(ref_msg.author)
    ref_role_str = f" [Role: {format_member_roles_str(ref_roles)}]" if ref_roles else ""
    ref_content = (ref_msg.content or "").strip()
    if not ref_content and getattr(ref_msg, "attachments", None):
        ref_content = f"[Đính kèm {len(ref_msg.attachments)} tệp]"
    if not ref_content:
        return "", None, ref_msg.author
    chars = get_characters_config()["characters"]
    low = ref_author.lower()
    ref_char = "char_1" if chars["char_1"]["name"].lower() in low else ("char_2" if chars["char_2"]["name"].lower() in low else None)
    return f" (Đang trả lời/reply lại tin nhắn trước đó của '{ref_author}'{ref_role_str}: \"{ref_content[:250]}\")", ref_char, ref_msg.author


def create_bot():
    if discord is None:
        raise RuntimeError("Thiếu thư viện discord.py.")
    intents = discord.Intents.default()
    intents.message_content = True
    intents.messages = True
    intents.guilds = True
    bot = discord.Client(intents=intents)

    @bot.event
    async def on_ready():
        await asyncio.to_thread(init_db)
        await asyncio.to_thread(restore_missing_logs_from_drive_sync)
        k_count = await asyncio.to_thread(count_knowledge)
        print(f"[READY] Đăng nhập thành công: {bot.user} (ID: {bot.user.id}) | Knowledge={k_count}")
        if not getattr(bot, "auto_loop_started", False):
            bot.auto_loop_started = True
            bot.loop.create_task(auto_chat_loop(bot))
            bot.loop.create_task(drive_sync_loop(bot))
            bot.loop.create_task(code_watch_loop(bot))
            bot.loop.create_task(holiday_greeting_loop(bot))
            bot.loop.create_task(guild_reminder_loop(bot))
            bot.loop.create_task(bangchien_schedule_loop(bot))

    @bot.event
    async def on_message(message):
        if WATCH_CHANNEL_ID and message.channel.id != WATCH_CHANNEL_ID:
            return
        if message.author.id == bot.user.id or message.webhook_id is not None:
            return
        content = (message.content or "").strip()

        image_attachments = await collect_image_attachments(message)
        sticker_items = getattr(message, "stickers", None) or []
        sticker_names = [str(getattr(st, "name", "") or "").strip() for st in sticker_items if getattr(st, "name", "")]
        gif_urls = extract_gif_urls_from_message(message)
        all_visual_imgs = await fetch_sticker_and_gif_bytes(message, image_attachments, gif_urls)

        if not content and not all_visual_imgs and not sticker_names:
            return

        low_cmd = content.lower()
        if low_cmd in ("!synclog", "!synccode", "!syncknowledge", "!syncevents") or low_cmd.startswith("!ghim "):
            if not has_admin_sync_permission(message.author):
                await message.channel.send("⚠️ Lệnh quản trị chỉ dành cho ban quản trị / lãnh đạo bang.")
                return
            if low_cmd == "!synclog":
                await message.channel.send(f"🧾 {await asyncio.to_thread(upload_log_to_drive_sync)}")
            elif low_cmd == "!synccode":
                _, msg = await asyncio.to_thread(sync_code_if_changed_sync, True)
                await message.channel.send(f"💻 {msg}")
            elif low_cmd == "!syncknowledge":
                try:
                    msg = await asyncio.wait_for(asyncio.to_thread(sync_knowledge_to_drive_sync), timeout=20)
                    k_cnt = await asyncio.to_thread(count_knowledge)
                    await message.channel.send(f"🧠 {msg} (Hiện có {k_cnt} mục tri thức)")
                except asyncio.TimeoutError:
                    await message.channel.send("⚠️ Đồng bộ tri thức quá thời gian chờ (20s), vui lòng thử lại.")
                except Exception as e:
                    await message.channel.send(f"⚠️ Lỗi đồng bộ tri thức: {e}")
            elif low_cmd == "!syncevents":
                reloaded = await asyncio.to_thread(reload_all_static_configs)
                msg = await asyncio.to_thread(sync_data_files_to_drive_sync)
                await message.channel.send(
                    f"📅 Đã nạp lại cấu hình (events={reloaded['events']}, holidays={reloaded['holidays']}, roles={reloaded['roles']}) | {msg}"
                )
            elif low_cmd.startswith("!ghim "):
                pin_text = content[len("!ghim "):].strip()
                sender_name = getattr(message.author, "display_name", None) or message.author.name
                ok = await asyncio.to_thread(upsert_knowledge_item, "quy_uoc_bang", "Ghim bang hội", pin_text, sender_name, 1, 10)
                if ok:
                    await asyncio.to_thread(sync_knowledge_to_drive_sync)
                    await message.channel.send(f"📌 Đã ghim tri thức: `{pin_text[:120]}`")
                else:
                    await message.channel.send("⚠️ Nội dung ghim quá ngắn hoặc không hợp lệ.")
            return

        reply_ctx, replied_char, ref_user = await _extract_reply_context(message)

        if low_cmd == "!vaitro" or low_cmd.startswith("!vaitro "):
            target = ref_user or message.author
            tname = getattr(target, "display_name", None) or target.name
            troles = format_member_roles_str(get_member_roles(target, max_roles=12))
            await message.channel.send(f"🪪 **{tname}** (`{target.id}`) — Chức vụ/Môn phái: **{troles}**")
            return

        if low_cmd == "!hoso" or low_cmd.startswith("!hoso "):
            q = content[len("!hoso"):].strip()
            profs = await asyncio.to_thread(get_member_profiles, q, 6)
            if not profs:
                await message.channel.send("📇 Chưa có hồ sơ thành viên nào khớp trong dữ liệu.")
                return
            lines = [
                f"• **{p['display_name']}** — Phái: {p['sect'] or 'Chưa rõ'} | Role: {p['roles'] or 'Thành viên'}"
                for p in profs
            ]
            await message.channel.send("📇 **Hồ sơ thành viên Linh Lung:**\n" + "\n".join(lines))
            return

        if low_cmd == "!kienthuc" or low_cmd.startswith("!kienthuc "):
            kw = content[len("!kienthuc"):].strip()
            k_cnt = await asyncio.to_thread(count_knowledge)
            if k_cnt == 0:
                await message.channel.send("🧠 Kho tri thức hiện chưa có mục nào được lưu.")
                return
            stopwords = get_characters_config()["VN_STOPWORDS"]
            if kw:
                body = await asyncio.to_thread(format_relevant_knowledge, kw, stopwords, 5)
                body = body or f"Không tìm thấy mục tri thức khớp với `{kw}`."
                await message.channel.send(f"🧠 **Tri thức khớp `{kw}`:**\n{body}")
            else:
                top_items = await asyncio.to_thread(list_knowledge, 5)
                recent_f = "\n".join(f"- {'📌 ' if x.get('pinned') else ''}{x.get('fact', '')}" for x in top_items)
                await message.channel.send(f"🧠 **5 tri thức nổi bật ({k_cnt}/{MAX_KNOWLEDGE_ITEMS}):**\n{recent_f}")
            return

        sender = getattr(message.author, "display_name", None) or message.author.name
        roles_str = format_member_roles_str(get_member_roles(message.author))
        await asyncio.to_thread(upsert_member_profile, sender, str(message.author.id), roles_str)

        role_ctx = f" [Role Discord của '{sender}': {roles_str}]"
        called_keys = resolve_called_characters(content) or ([replied_char] if replied_char else [])

        vis_cues = analyze_visual_cues(content, gif_urls=gif_urls, has_image_att=bool(image_attachments))
        links_ctx = await extract_links_context(content) if content else ""
        image_summary = (
            await asyncio.to_thread(describe_images_with_gemini_sync, all_visual_imgs, content)
            if all_visual_imgs
            else ""
        )

        media_parts = []
        if image_summary:
            img_names = ", ".join(x["filename"] for x in all_visual_imgs)
            media_parts.append(f"[Nội dung đọc được từ {len(all_visual_imgs)} khung hình/ảnh ({img_names})]:\n{image_summary}")
        if sticker_names:
            st_joined = ", ".join(sticker_names)
            if not any(st_joined in p for p in media_parts):
                media_parts.append(f"[Sticker gửi kèm: {st_joined}]")
        if vis_cues.get("has_emoji"):
            emo_list = ", ".join(vis_cues.get("emojis", [])[:8])
            emo_moods = ", ".join(vis_cues.get("moods", [])[:6])
            emo_desc = f" ({emo_moods})" if emo_moods else ""
            media_parts.append(f"[Biểu cảm trong tin nhắn: {emo_list}{emo_desc}]")
        if links_ctx:
            clean_link_blocks = [
                blk.strip()
                for blk in links_ctx.split("\n\n")
                if blk.strip()
                and not any(
                    err_tag in blk.lower()
                    for err_tag in (
                        "không truy cập được",
                        "không đọc được nội dung",
                        "định dạng tệp",
                        "trang trống hoặc chặn đọc tự động",
                        "403",
                        "404",
                    )
                )
            ]
            if clean_link_blocks:
                media_parts.append("[Nội dung đọc được từ liên kết đính kèm]:\n" + "\n\n".join(clean_link_blocks))
        media_ctx = "\n\n".join(media_parts)

        display_msg = content or (
            f"[Gửi sticker: {', '.join(sticker_names)}]"
            if sticker_names and not image_attachments
            else (
                f"[Gửi {len(image_attachments)} hình ảnh tài liệu]"
                + (f" + sticker: {', '.join(sticker_names)}" if sticker_names else "")
            )
        )
        memory_record = f"{display_msg}{reply_ctx}"
        if media_ctx:
            memory_record += f" | {media_ctx[:350]}"

        async with state_lock:
            await asyncio.to_thread(append_memory, f"{sender} ({roles_str})", memory_record, "MEMBER")

        learn_source_text = "\n".join(p for p in (content, image_summary, links_ctx) if p)
        if media_ctx or should_attempt_learning(learn_source_text):
            asyncio.create_task(learn_from_message_bg(sender, learn_source_text, roles_str))

        stopwords = get_characters_config()["VN_STOPWORDS"]
        need_history = await asyncio.to_thread(_is_history_lookup_needed, content)
        archive_ctx = await asyncio.to_thread(search_historical_context, content, stopwords) if need_history else ""
        q_lookup = learn_source_text or content
        is_full_list_req = any(k in content.lower() for k in ("băng quỳnh", "tọa độ", "danh sách", "toàn bộ", "tất cả"))
        k_limit = 12 if is_full_list_req else 6
        knowledge_ctx = await asyncio.to_thread(format_relevant_knowledge, q_lookup, stopwords, k_limit)

        has_spec = await asyncio.to_thread(has_specific_knowledge_match, q_lookup, stopwords)
        need_web_lookup = (
            not called_keys
            and is_web_search_allowed(content, has_media=bool(image_summary or links_ctx))
            and ((_is_deep_game_question(content) or "?" in content) and not has_spec)
        )
        if need_web_lookup:
            discovered_ctx = await auto_discover_knowledge_if_missing(
                q_lookup,
                context_text=archive_ctx,
                speaker=sender,
                has_media=bool(image_summary or links_ctx),
            )
            if discovered_ctx:
                knowledge_ctx = (
                    f"{discovered_ctx}\n{knowledge_ctx}".strip()
                    if knowledge_ctx and discovered_ctx not in knowledge_ctx
                    else discovered_ctx
                )

        is_guide = _is_deep_game_question(content)
        ground_rule = (
            " [QUY TẮC SỰ THẬT: Chỉ nêu tọa độ (x, y) nếu xuất hiện rõ ràng trong phần Tri thức đã lưu ở trên; "
            "nếu chưa có tọa độ số thì phải nói thẳng là hiện chưa tra được tọa độ số chính xác từ nguồn web] "
        )
        guide_prefix = (
            "[CHẾ ĐỘ LIỆT KÊ ĐẦY ĐỦ DỮ LIỆU - XUẤT TOÀN BỘ TỪNG KHU VỰC, TỪNG TỌA ĐỘ VÀ CHI TIẾT CÓ TRONG PHẦN TRI THỨC Ở TRÊN THÀNH CÁC GẠCH ĐẦU DÒNG RÕ RÀNG]: "
            if (is_guide and is_full_list_req)
            else (
                "[CHẾ ĐỘ HƯỚNG DẪN CHI TIẾT - TRẢ LỜI ĐẦY ĐỦ CÁC MỤC LIÊN QUAN THÀNH GẠCH ĐẦU DÒNG RÕ RÀNG, VẪN GIỮ ĐÚNG GIỌNG ĐIỆU NHÂN VẬT]: "
                if is_guide
                else ""
            )
        )
        history_prefix = (
            "[CHẾ ĐỘ TRA CỨU LỊCH SỬ - Dựa vào dữ liệu nhật ký lịch sử và tri thức đã lưu ở trên để trả lời chính xác ai đã nói gì/vào lúc nào]: "
            if archive_ctx
            else ""
        )

        if called_keys:
            for ck in called_keys:
                inst = (
                    f"{guide_prefix}{history_prefix}Thành viên '{sender}'{role_ctx} đang gọi bạn và nhắn: \"{display_msg}\". "
                    "Hãy phản hồi trực tiếp, đúng trọng tâm và nhắc tên/chức vụ tự nhiên nếu phù hợp."
                )
                asyncio.create_task(
                    speak_as(
                        ck,
                        inst,
                        mention_user_ids=[message.author.id],
                        is_guide=is_guide,
                        log_tag="AI_CALLED",
                        archive_context=archive_ctx,
                        knowledge_context=knowledge_ctx,
                        media_context=media_ctx,
                        image_attachments=image_attachments,
                    )
                )
            return

        if any(k in content.lower() for k in ("băng quỳnh", "toạ độ băng quỳnh", "tọa độ băng quỳnh")):
            all_k = await asyncio.to_thread(list_knowledge, MAX_KNOWLEDGE_ITEMS)
            bq_facts = []
            seen_b = set()
            for x in all_k:
                subj = str(x.get("subject", "")).strip()
                fact = str(x.get("fact", "")).strip()
                if "băng quỳnh" in f"{subj} {fact}".lower():
                    line = f"• **{subj}**: {fact}" if subj else f"• {fact}"
                    if line not in seen_b:
                        seen_b.add(line)
                        bq_facts.append(line)
            if bq_facts:
                chars = get_characters_config()["characters"]
                spk_key = random.choice(["char_1", "char_2"])
                header = f"<@{message.author.id}> **Côn Lôn Băng Quỳnh (7 khu vực — 60/60 điểm):**\n"
                chunks, cur = [], header
                for line in bq_facts:
                    candidate = f"{cur}\n{line}".strip() if cur != header else f"{header}{line}"
                    if len(candidate) <= 1880:
                        cur = candidate
                    else:
                        chunks.append(cur)
                        cur = f"**{chars[spk_key]['name']} (tiếp):**\n{line}"
                if cur.strip():
                    chunks.append(cur)

                sent_any = False
                for idx, ch_txt in enumerate(chunks):
                    if await send_webhook(spk_key, ch_txt, mention_user_ids=[message.author.id] if idx == 0 else None):
                        sent_any = True
                if sent_any:
                    async with state_lock:
                        await asyncio.to_thread(append_memory, chars[spk_key]["name"], f"[Gửi danh sách Côn Lôn Băng Quỳnh cho {sender}]", "AI_LIST")
                return

        if is_guide or need_history or vis_cues["has_visual"] or _should_catch_random_chat(content, has_media=bool(media_ctx or vis_cues["has_visual"])):
            inst = (
                f"{guide_prefix}{history_prefix}{ground_rule} Thành viên '{sender}'{role_ctx} vừa gửi trên kênh: \"{display_msg}\". "
                f"Hãy chủ động bắt nhịp trò chuyện tự nhiên với '{sender}'."
            )
            asyncio.create_task(
                speak_as(
                    random.choice(["char_1", "char_2"]),
                    inst,
                    mention_user_ids=[message.author.id],
                    is_guide=is_guide,
                    log_tag="AI_RANDOM",
                    archive_context=archive_ctx,
                    knowledge_context=knowledge_ctx,
                    media_context=media_ctx,
                    image_attachments=image_attachments,
                )
            )

    return bot
