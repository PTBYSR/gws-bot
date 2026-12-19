"""
profit_screenshot_listener.py — Watches admin profit-win channels and forwards
at least 1 clean profit screenshot (2nd image if multiple, else 1st) + original text
per day to LOG_TARGET_USER_ID (lucyliu___).
"""
import io
import asyncio
import aiohttp
import discord
from datetime import datetime, timezone

# PRODIGY TRADING TEAM admin profit screenshot channels (priority order)
PROFIT_SCREENSHOT_CHANNELS = [
    "660637341580394497",   # #💰premium-prodigy-wins
    "1114051687859101736",  # #💰premium-ai-wins
    "1092947873827651686",  # #🔒🟨alert-wins🤑🟨premium
]
PROFIT_CHANNEL_SET = set(PROFIT_SCREENSHOT_CHANNELS)

# In-memory guards (backed by MongoDB db.daily_profit_sends across restarts)
_SENT_DATES = set()
_SENT_MSG_IDS = set()
_SEND_LOCK = asyncio.Lock()


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _extract_image_attachments(attachments):
    imgs = []
    for a in (attachments or []):
        ctype = (getattr(a, "content_type", None) or "").lower()
        fname = (getattr(a, "filename", None) or "").lower()
        if ctype.startswith("image/") or fname.endswith((".png", ".jpg", ".jpeg", ".webp")):
            imgs.append(a)
    return imgs


async def _already_sent_today(db, today_str: str) -> bool:
    if today_str in _SENT_DATES:
        return True
    if db is not None:
        try:
            doc = await db.daily_profit_sends.find_one({"date": today_str})
            if doc:
                _SENT_DATES.add(today_str)
                return True
        except Exception as e:
            print(f"  [!] Profit listener DB date check error: {e}")
    return False


async def _already_sent_msg(db, msg_id: str) -> bool:
    if msg_id in _SENT_MSG_IDS:
        return True
    if db is not None:
        try:
            doc = await db.daily_profit_sends.find_one({"_id": msg_id})
            if doc:
                _SENT_MSG_IDS.add(msg_id)
                return True
        except Exception as e:
            print(f"  [!] Profit listener DB msg check error: {e}")
    return False


async def _forward_profit_message(message, client, db, log_target_user_id: str, source_tag: str = "live") -> bool:
    """Download the 2nd image (or 1st if only 1) and send it + original text only to lucyliu___."""
    if not client or not log_target_user_id:
        return False

    imgs = _extract_image_attachments(message.attachments)
    orig_text = (message.content or "").strip()
    if not imgs or not orig_text:
        return False

    chosen = imgs[1] if len(imgs) >= 2 else imgs[0]
    today_str = _today_utc()
    msg_id = str(message.id)

    async with _SEND_LOCK:
        if await _already_sent_today(db, today_str):
            return False
        if await _already_sent_msg(db, msg_id):
            return False

        try:
            target_user = (
                client.get_user(int(log_target_user_id))
                or await client.fetch_user(int(log_target_user_id))
            )
            if not target_user:
                print(f"  [!] Profit listener: could not resolve target user {log_target_user_id}")
                return False

            async with aiohttp.ClientSession() as session:
                async with session.get(chosen.url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                    if resp.status != 200:
                        print(f"  [!] Profit listener: image download HTTP {resp.status}")
                        return False
                    img_bytes = await resp.read()

            fname = chosen.filename or "profit.png"
            discord_file = discord.File(io.BytesIO(img_bytes), filename=fname)
            await target_user.send(content=orig_text, file=discord_file)

            _SENT_DATES.add(today_str)
            _SENT_MSG_IDS.add(msg_id)
            if db is not None:
                try:
                    await db.daily_profit_sends.replace_one(
                        {"_id": msg_id},
                        {
                            "_id": msg_id,
                            "date": today_str,
                            "channel_id": str(message.channel.id),
                            "author": str(getattr(message.author, "name", "unknown")),
                            "filename": fname,
                            "source": source_tag,
                            "sent_at": datetime.now(timezone.utc),
                        },
                        upsert=True,
                    )
                except Exception as de:
                    print(f"  [!] Profit listener DB save error: {de}")

            print(f"  [📸] Daily Profit Screenshot ({source_tag}) sent to {log_target_user_id}: {fname} | {orig_text[:70]}")
            return True
        except Exception as e:
            print(f"  [!] Profit listener send error: {e}")
            return False


async def handle_live_profit_message(message, client, db, log_target_user_id: str) -> bool:
    """Called from main.py on_message: forwards the first admin profit screenshot posted each day."""
    if not message.guild or str(message.channel.id) not in PROFIT_CHANNEL_SET:
        return False
    if not message.attachments or not (message.content or "").strip():
        return False

    await _forward_profit_message(message, client, db, log_target_user_id, source_tag="live")
    return True


async def daily_profit_screenshot_loop(client, db, log_target_user_id: str):
    """
    Hourly fallback loop: if it's >= 18:00 UTC and no profit screenshot has been
    sent yet today, scans the watched win channels and forwards the newest unsent one.
    """
    await asyncio.sleep(30)
    print(f"  [📸] Daily Profit Screenshot Listener active ({len(PROFIT_SCREENSHOT_CHANNELS)} channels watched).")

    while True:
        try:
            now = datetime.now(timezone.utc)
            today_str = now.strftime("%Y-%m-%d")

            if now.hour >= 18 and not await _already_sent_today(db, today_str):
                sent = False
                for cid in PROFIT_SCREENSHOT_CHANNELS:
                    if sent:
                        break
                    ch = client.get_channel(int(cid))
                    if not ch:
                        try:
                            ch = await client.fetch_channel(int(cid))
                        except Exception:
                            continue
                    if not ch:
                        continue

                    try:
                        async for msg in ch.history(limit=15):
                            imgs = _extract_image_attachments(msg.attachments)
                            if not imgs or not (msg.content or "").strip():
                                continue
                            if await _already_sent_msg(db, str(msg.id)):
                                continue
                            if await _forward_profit_message(msg, client, db, log_target_user_id, source_tag="daily_fallback"):
                                sent = True
                                break
                    except Exception as he:
                        print(f"  [!] Profit fallback history error on {cid}: {he}")
        except Exception as e:
            print(f"  [!] Daily profit fallback loop error: {e}")

        await asyncio.sleep(3600)
