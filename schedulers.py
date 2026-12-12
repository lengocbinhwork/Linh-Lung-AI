import asyncio
import json
import os
import random
import time
import traceback

from ai_engine import (
    generate_reply_sync,
    get_last_spoken_char_key,
    send_webhook,
    speak_as,
    state_lock,
)
from config import (
    ACTIVE_HOUR_END,
    ACTIVE_HOUR_START,
    AUTOCHAT_DAY_MULTIPLIER,
    DAYCHAT_MAX_PER_CHAR,
    DAYCHAT_WINDOW_HOURS,
    HOLIDAY_STATE_FILE,
    REMINDER_STATE_FILE,
    get_characters_config,
    get_events_data,
)
from memory_engine import (
    append_memory,
    format_relevant_knowledge,
    pick_topic,
    search_historical_context,
)
from utils import get_vn_time_context, vn_now

BANGCHIEN_ACTIVE: bool = False
HOLIDAY_ACTIVE: bool = False
REMINDER_ACTIVE: bool = False
event_dispatch_lock = asyncio.Lock()

WEEKDAY_MAP_SHORT = {
    0: "mon",
    1: "tue",
    2: "wed",
    3: "thu",
    4: "fri",
    5: "sat",
    6: "sun",
}


def get_auto_chat_block_reason() -> str | None:
    if BANGCHIEN_ACTIVE:
        return "BANGCHIEN"
    if HOLIDAY_ACTIVE:
        return "HOLIDAY"
    if REMINDER_ACTIVE:
        return "REMINDER"
    return None


def is_auto_chat_blocked() -> bool:
    return get_auto_chat_block_reason() is not None


async def sleep_cancellable(total_sec: float, step_sec: float = 5.0) -> bool:
    rem = max(0.0, float(total_sec))
    step = max(1.0, float(step_sec))
    while rem > 0:
        if is_auto_chat_blocked():
            return False
        chunk = min(step, rem)
        await asyncio.sleep(chunk)
        rem -= chunk
    return not is_auto_chat_blocked()


def is_in_active_hours() -> bool:
    now = vn_now()
    mins = now.hour * 60 + now.minute
    start_m = int(ACTIVE_HOUR_START) * 60
    end_m = int(ACTIVE_HOUR_END) * 60
    if start_m <= end_m:
        return start_m <= mins <= end_m
    return mins >= start_m or mins <= end_m


async def _maybe_volley_after_turn(
    speaker_key: str,
    topic_hint: str,
    log_tag: str,
    knowledge_context: str = "",
    counts: dict[str, int] | None = None,
    max_per_char: int = 20,
) -> str | None:
    partner_key = "char_2" if speaker_key == "char_1" else "char_1"
    if isinstance(counts, dict) and counts.get(partner_key, 0) >= max_per_char:
        return None
    chars = get_characters_config()["characters"]
    self_name = chars[speaker_key]["name"]
    if random.random() >= 0.32:
        return None
    wait_volley = random.uniform(30.0, 300.0)
    if not await sleep_cancellable(wait_volley, step_sec=5.0):
        return None
    if is_auto_chat_blocked():
        return None
    if isinstance(counts, dict) and counts.get(partner_key, 0) >= max_per_char:
        return None
    ask_inst = (
        f"{self_name} vừa nói về ({topic_hint}). Hãy trả lời tiếp hoặc hỏi vặn/trêu lại {self_name} "
        "ngay đúng ý vừa rồi trong 1 đoạn ngắn gọn (1-2 câu), không xuống dòng tách đoạn."
    )
    spoke = await speak_as(
        partner_key,
        ask_inst,
        is_guide=False,
        log_tag=log_tag,
        knowledge_context=knowledge_context,
    )
    if spoke:
        if isinstance(counts, dict):
            counts[partner_key] = counts.get(partner_key, 0) + 1
        return partner_key
    return None


async def auto_chat_loop(bot):
    await bot.wait_until_ready()
    batch_idx = 0
    while not bot.is_closed():
        try:
            if is_auto_chat_blocked():
                await asyncio.sleep(5)
                continue
            if not is_in_active_hours():
                await asyncio.sleep(15)
                continue

            batch_idx += 1
            now = vn_now()
            end_of_day = now.replace(hour=min(23, int(ACTIVE_HOUR_END)), minute=0, second=0, microsecond=0)
            if int(ACTIVE_HOUR_END) >= 24:
                end_of_day = now.replace(hour=23, minute=59, second=59, microsecond=0)
            window_sec = max(1800.0, float(DAYCHAT_WINDOW_HOURS) * 3600.0)
            effective_duration = min(window_sec, max(60.0, (end_of_day - now).total_seconds()))
            deadline = time.time() + effective_duration

            cap_upper = max(1, int(DAYCHAT_MAX_PER_CHAR))
            cap_lower = min(cap_upper, max(1, int(round(cap_upper * 0.6))))
            batch_char_limit = random.randint(cap_lower, cap_upper)
            counts = {"char_1": 0, "char_2": 0}
            next_speaker = random.choice(["char_1", "char_2"])
            day_topic = await asyncio.to_thread(pick_topic)

            cfg = get_characters_config()
            stopwords = cfg["VN_STOPWORDS"]
            day_arch = await asyncio.to_thread(search_historical_context, day_topic, stopwords)
            base_k = await asyncio.to_thread(format_relevant_knowledge, day_topic, stopwords, 3)
            if day_arch:
                base_k = f"{base_k}\n[NGỮ CẢNH LỊCH SỬ CHỦ ĐỀ]\n{str(day_arch).strip()[:700]}".strip()

            while not bot.is_closed() and time.time() < deadline:
                if is_auto_chat_blocked() or not is_in_active_hours():
                    break
                cur_now = vn_now()
                if cur_now >= end_of_day:
                    break

                rem_map = {k: max(0, batch_char_limit - counts.get(k, 0)) for k in ("char_1", "char_2")}
                if sum(rem_map.values()) <= 0:
                    break

                if get_last_spoken_char_key() == next_speaker:
                    alt_key = "char_2" if next_speaker == "char_1" else "char_1"
                    if rem_map.get(alt_key, 0) > 0:
                        next_speaker = alt_key
                if rem_map.get(next_speaker, 0) <= 0:
                    next_speaker = "char_2" if next_speaker == "char_1" else "char_1"

                if rem_map.get(next_speaker, 0) > 0:
                    chars = get_characters_config()["characters"]
                    partner_key = "char_2" if next_speaker == "char_1" else "char_1"
                    partner_name = chars[partner_key]["name"]
                    turn_no = counts[next_speaker] + 1
                    if cur_now.hour < 9:
                        period_hint = "buổi sáng sớm (chào ngày mới, điểm danh, chuẩn bị hành trình/nhiệm vụ)"
                    elif cur_now.hour < 12:
                        period_hint = "buổi sáng (trao đổi mẹo game, phụ bản, rèn luyện, chuyện bang)"
                    elif cur_now.hour < 17:
                        period_hint = "buổi chiều (thư giãn, chia sẻ kinh nghiệm, khám phá map/sự kiện)"
                    else:
                        period_hint = "buổi tối (tụ họp cả nhà, bàn kế hoạch/sự kiện, tán gẫu nhẹ nhàng)"

                    prompt_inst = (
                        f"[{get_vn_time_context()['summary']}] Đợt đối thoại (#{batch_idx}), lượt {turn_no}/{batch_char_limit}. "
                        f"Chủ đề: {day_topic} ({period_hint}). Hãy đối đáp tự nhiên với {partner_name}, 1 đoạn ngắn gọn (1-2 câu), không lặp ý."
                    )
                    spoke = await speak_as(
                        next_speaker,
                        prompt_inst,
                        is_guide=False,
                        log_tag="AUTOCHAT_DAY",
                        knowledge_context=base_k,
                    )
                    if spoke:
                        counts[next_speaker] += 1
                        volley_spk = await _maybe_volley_after_turn(
                            next_speaker,
                            day_topic,
                            "AUTOCHAT_DAY",
                            base_k,
                            counts=counts,
                            max_per_char=batch_char_limit,
                        )
                        last_turn_spk = volley_spk or next_speaker
                        next_speaker = "char_2" if last_turn_spk == "char_1" else "char_1"

                left_turns = sum(max(0, batch_char_limit - counts.get(k, 0)) for k in ("char_1", "char_2"))
                if left_turns <= 0:
                    break
                secs_left = max(60.0, deadline - time.time())
                day_mult = float(AUTOCHAT_DAY_MULTIPLIER) if float(AUTOCHAT_DAY_MULTIPLIER) > 0 else 1.0
                even_gap = (secs_left / max(1, left_turns)) / day_mult
                rand_15m = random.uniform(180.0, 900.0)
                sleep_sec = min(900.0, max(rand_15m, min(900.0, even_gap * random.uniform(0.85, 1.15))))
                sleep_sec = min(sleep_sec, max(1.0, deadline - time.time()))
                if sleep_sec <= 1.0:
                    break
                if not await sleep_cancellable(sleep_sec, step_sec=5.0):
                    break

            if vn_now() < end_of_day and is_in_active_hours() and not is_auto_chat_blocked():
                rem_batch_wait = max(60.0, min(deadline - time.time(), (end_of_day - vn_now()).total_seconds()))
                if rem_batch_wait > 1.0:
                    await sleep_cancellable(rem_batch_wait, step_sec=5.0)
        except Exception as e:
            print(f"[AUTO_CHAT] Lỗi vòng lặp tự đối thoại: {e}", flush=True)
            traceback.print_exc()
            await asyncio.sleep(30)


async def bangchien_schedule_loop(bot):
    global BANGCHIEN_ACTIVE
    await bot.wait_until_ready()
    last_triggered_date = ""
    while not bot.is_closed():
        try:
            ev_cfg = get_events_data().get("bangchien", {})
            bc_role_id = int(ev_cfg.get("role_id", 1576218045251067934))
            bc_weekday = int(ev_cfg.get("weekday", 5))
            bc_hour = int(ev_cfg.get("start_hour", 19))
            bc_min = int(ev_cfg.get("start_minute", 55))
            bc_dur = int(ev_cfg.get("chat_duration_sec", 300))

            now = vn_now()
            today_str = now.strftime("%Y-%m-%d")
            if (
                now.weekday() == bc_weekday
                and now.hour == bc_hour
                and now.minute == bc_min
                and last_triggered_date != today_str
            ):
                last_triggered_date = today_str
                async with event_dispatch_lock:
                    BANGCHIEN_ACTIVE = True
                    try:
                        chars = get_characters_config()["characters"]
                        stopwords = get_characters_config()["VN_STOPWORDS"]
                        role_mention = f"<@&{bc_role_id}>" if bc_role_id else ""
                        starter = random.choice(["char_1", "char_2"])
                        other = "char_2" if starter == "char_1" else "char_1"
                        k_ctx = await asyncio.to_thread(
                            format_relevant_knowledge, "bang chiến 20h thứ bảy linh lung", stopwords, 4
                        )
                        open_inst = (
                            f"Hôm nay là Thứ Bảy, sắp tới giờ 20h bang chiến. "
                            f"Hãy mở đầu gọi {role_mention} vào chuẩn bị đội hình, điểm danh, kiểm tra trang bị/nội công "
                            f"và rủ {chars[other]['name']} bắt đầu tán gẫu sôi nổi về bang chiến."
                        )
                        try:
                            opening_msg = await asyncio.to_thread(
                                generate_reply_sync, starter, open_inst, False, "", k_ctx, "", None
                            )
                        except Exception:
                            opening_msg = (
                                f"Sắp tới giờ 20h bang chiến rồi! Cả nhà {role_mention} "
                                "vào điểm danh, chỉnh đội hình và chuẩn bị xuất trận nhé!"
                            )

                        if role_mention and role_mention not in opening_msg:
                            opening_msg = f"{role_mention} {opening_msg}"

                        sent = await send_webhook(
                            starter,
                            opening_msg,
                            mention_role_ids=[bc_role_id] if bc_role_id else None,
                        )
                        if sent:
                            async with state_lock:
                                await asyncio.to_thread(append_memory, chars[starter]["name"], opening_msg, "BANGCHIEN")

                        deadline = time.time() + bc_dur
                        turn_speaker = other
                        while not bot.is_closed() and time.time() < deadline:
                            partner = chars[starter if turn_speaker == other else other]["name"]
                            chat_inst = (
                                f"Đang trong 5 phút tán gẫu khởi động trước giờ bang chiến 20h của bang Linh Lung. "
                                f"Hãy đối đáp tự nhiên với {partner} về chiến thuật bang chiến, phân chia tổ đội, "
                                f"sĩ khí cả bang, mẹo giao tranh hoặc kỷ niệm bang chiến. Ngắn gọn, hào hứng."
                            )
                            k_turn = await asyncio.to_thread(
                                format_relevant_knowledge, "bang chiến chiến thuật tổ đội", stopwords, 3
                            )
                            await speak_as(
                                turn_speaker,
                                chat_inst,
                                is_guide=False,
                                log_tag="BANGCHIEN_CHAT",
                                knowledge_context=k_turn,
                            )
                            turn_speaker = starter if turn_speaker == other else other
                            rem = deadline - time.time()
                            if rem <= 1:
                                break
                            await asyncio.sleep(min(random.randint(25, 45), rem))
                    finally:
                        BANGCHIEN_ACTIVE = False
        except Exception as e:
            print(f"[BANGCHIEN] Lỗi vòng lặp lịch bang chiến: {e}", flush=True)
            traceback.print_exc()
        await asyncio.sleep(15)


def _load_json_set_sync(filepath: str) -> set[str]:
    if not os.path.exists(filepath):
        return set()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        return set(str(x) for x in data) if isinstance(data, list) else set()
    except Exception:
        return set()


def _save_json_set_sync(filepath: str, items: set[str]) -> None:
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(sorted(items), f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[STATE-FILE] Lỗi lưu {filepath}: {e}", flush=True)


async def holiday_greeting_loop(bot):
    global HOLIDAY_ACTIVE
    await bot.wait_until_ready()
    sent_ids = await asyncio.to_thread(_load_json_set_sync, HOLIDAY_STATE_FILE)
    while not bot.is_closed():
        try:
            ev_data = get_events_data()
            holiday_events = ev_data.get("HOLIDAY_EVENTS") or []
            role_id = int(ev_data.get("holiday_greeting_role_id", 1576218045251067934))
            active_dur = int(ev_data.get("holiday_active_duration_sec", 120))
            chars = get_characters_config()["characters"]

            now_str = vn_now().strftime("%Y-%m-%d %H:%M")
            for ev in holiday_events:
                eid = str(ev.get("id", "")).strip()
                target_dt = str(ev.get("at", "")).strip()
                delay_sec = max(1, int(ev.get("delay_sec", 6)))
                should_mention = bool(ev.get("mention_role", True))
                msgs = ev.get("messages") or []
                if not eid or not target_dt or not msgs or eid in sent_ids:
                    continue
                if now_str >= target_dt:
                    async with event_dispatch_lock:
                        HOLIDAY_ACTIVE = True
                        try:
                            sent_any = False
                            role_tag = f"<@&{role_id}>" if (should_mention and role_id) else ""
                            role_ids = [role_id] if (should_mention and role_id) else None
                            for idx, entry in enumerate(msgs):
                                if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                                    continue
                                ck, txt = str(entry[0]).strip(), str(entry[1]).strip()
                                if ck not in chars or not txt:
                                    continue
                                if idx > 0:
                                    await asyncio.sleep(delay_sec)
                                final_txt = (
                                    f"{role_tag} {txt}".strip()
                                    if (idx == 0 and role_tag and role_tag not in txt)
                                    else txt
                                )
                                ok = await send_webhook(ck, final_txt, mention_role_ids=role_ids if idx == 0 else None)
                                if ok:
                                    sent_any = True
                                    async with state_lock:
                                        await asyncio.to_thread(append_memory, chars[ck]["name"], final_txt, "HOLIDAY")
                            if sent_any:
                                sent_ids.add(eid)
                                await asyncio.to_thread(_save_json_set_sync, HOLIDAY_STATE_FILE, sent_ids)
                            if active_dur > 0:
                                await asyncio.sleep(active_dur)
                        finally:
                            HOLIDAY_ACTIVE = False
        except Exception as e:
            print(f"[HOLIDAY] Lỗi vòng lặp lễ Tết: {e}", flush=True)
        await asyncio.sleep(20)


def _is_reminder_due_now(ev: dict, now) -> bool:
    at_str = str(ev.get("at", "")).strip()
    if not at_str or ":" not in at_str:
        return False
    if now.strftime("%H:%M") != at_str:
        return False
    today_iso = now.strftime("%Y-%m-%d")
    dates = ev.get("dates")
    if isinstance(dates, (list, tuple, set)) and dates:
        return today_iso in {str(d).strip() for d in dates}
    days = ev.get("days")
    if isinstance(days, (list, tuple, set)) and days:
        short_day = WEEKDAY_MAP_SHORT.get(now.weekday(), "")
        return short_day in {str(d).strip().lower() for d in days}
    return True


async def guild_reminder_loop(bot):
    global REMINDER_ACTIVE
    await bot.wait_until_ready()
    sent_keys = await asyncio.to_thread(_load_json_set_sync, REMINDER_STATE_FILE)
    while not bot.is_closed():
        try:
            ev_data = get_events_data()
            reminder_events = ev_data.get("GUILD_REMINDER_EVENTS") or []
            default_role_id = int(
                ev_data.get("bangchien", {}).get("role_id", ev_data.get("holiday_greeting_role_id", 1576218045251067934))
            )
            rem_dur = int(ev_data.get("reminder_active_duration_sec", 30))
            chars = get_characters_config()["characters"]
            stopwords = get_characters_config()["VN_STOPWORDS"]

            now = vn_now()
            today_iso = now.strftime("%Y-%m-%d")
            for ev in reminder_events:
                if not isinstance(ev, dict):
                    continue
                eid = str(ev.get("id", "")).strip()
                at_str = str(ev.get("at", "")).strip()
                if not eid or not at_str:
                    continue
                occurrence_key = f"{today_iso}_{eid}_{at_str}"
                if occurrence_key in sent_keys:
                    continue
                if not _is_reminder_due_now(ev, now):
                    continue

                async with event_dispatch_lock:
                    REMINDER_ACTIVE = True
                    try:
                        delay_sec = max(1, int(ev.get("delay_sec", 6)))
                        should_mention = bool(ev.get("mention_role", True))
                        mention_once = bool(ev.get("mention_once", True))
                        role_id = int(ev.get("role_id") or default_role_id)
                        role_tag = f"<@&{role_id}>" if (should_mention and role_id) else ""
                        role_ids = [role_id] if (should_mention and role_id) else None

                        msgs = ev.get("messages") or []
                        sent_any = False
                        mentioned_already = False

                        for idx, entry in enumerate(msgs):
                            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                                continue
                            ck, txt = str(entry[0]).strip(), str(entry[1]).strip()
                            if ck not in chars or not txt:
                                continue
                            if idx > 0:
                                await asyncio.sleep(delay_sec)

                            include_mention = bool(role_tag and (not mention_once or not mentioned_already))
                            final_txt = txt
                            if include_mention and role_tag not in final_txt:
                                final_txt = f"{role_tag} {final_txt}".strip()
                            if not include_mention and role_tag:
                                final_txt = final_txt.replace(role_tag, "").strip()

                            ok = await send_webhook(
                                ck,
                                final_txt,
                                mention_role_ids=role_ids if include_mention else None,
                            )
                            if ok:
                                sent_any = True
                                if include_mention:
                                    mentioned_already = True
                                async with state_lock:
                                    await asyncio.to_thread(append_memory, chars[ck]["name"], final_txt, "REMINDER")

                        free_turns = max(0, int(ev.get("free_chat_turns", 0) or 0))
                        free_delay = max(3, int(ev.get("free_chat_delay_sec", 12) or 12))
                        free_topic = str(ev.get("free_chat_topic", "")).strip()
                        if sent_any and free_turns > 0:
                            turn_ck = "char_1"
                            k_ev = await asyncio.to_thread(
                                format_relevant_knowledge, free_topic or eid, stopwords, 3
                            )
                            for _ in range(free_turns):
                                if bot.is_closed():
                                    break
                                await asyncio.sleep(free_delay)
                                partner_name = chars["char_2" if turn_ck == "char_1" else "char_1"]["name"]
                                inst = (
                                    f"[{get_vn_time_context()['summary']}] Đang trong phần trao đổi nối tiếp sự kiện bang Linh Lung: "
                                    f"{free_topic or eid}. Hãy đối đáp tự nhiên với {partner_name}, ngắn gọn, đúng tính cách nhân vật."
                                )
                                spoke = await speak_as(
                                    turn_ck,
                                    inst,
                                    is_guide=False,
                                    log_tag="REMINDER_CHAT",
                                    knowledge_context=k_ev,
                                )
                                if spoke:
                                    sent_any = True
                                turn_ck = "char_2" if turn_ck == "char_1" else "char_1"

                        if sent_any:
                            sent_keys.add(occurrence_key)
                            await asyncio.to_thread(_save_json_set_sync, REMINDER_STATE_FILE, sent_keys)

                        if rem_dur > 0:
                            await asyncio.sleep(rem_dur)
                    finally:
                        REMINDER_ACTIVE = False
        except Exception as e:
            print(f"[REMINDER] Lỗi vòng lặp nhắc lịch bang: {e}", flush=True)
            traceback.print_exc()
        await asyncio.sleep(15)
