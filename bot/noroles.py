"""Кик людей без ролей: на всех серверах бота, если человек без ролей дольше 3 часов.

Discord не сообщает, когда сняли роли, поэтому эти 3 часа считаются с момента, когда бот впервые увидел
человека без ролей. О каждом новом бот заранее пишет в ветку NOROLE_LOG_ID (или в канал управления). Выключить: NOROLE_KICK=0.
Нужны Server Members Intent и право «Выгонять участников».
"""
import asyncio
import os

import discord

bot = None
CONTROL_CHANNEL_ID = 0
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
REASON = "Нет ролей"
LIMIT = 3 * 3600


def setup(client, channel_id):
    global bot, CONTROL_CHANNEL_ID
    bot, CONTROL_CHANNEL_ID = client, channel_id


NOBODY = discord.AllowedMentions.none()


async def post(entry, text):
    """Меняет сообщение о человеке, а если его нет, отправляет новое."""
    text = "**Без ролей**\n" + text
    if entry.get("msg"):
        try:
            channel = await bot.fetch_channel(entry["ch"])
            await channel.get_partial_message(entry["msg"]).edit(content=text, allowed_mentions=NOBODY)
            return
        except discord.NotFound:
            pass  # удалили руками
        except discord.HTTPException as ex:
            print("noroles: не изменил сообщение:", repr(ex))
            return
    try:  # своя ветка для логов; если не задана или недоступна, канал управления
        channel = await bot.fetch_channel(int(os.getenv("NOROLE_LOG_ID") or CONTROL_CHANNEL_ID))
        message = await channel.send(text, allowed_mentions=NOBODY)
    except (ValueError, discord.HTTPException) as ex:
        print("noroles: ветка логов недоступна:", repr(ex))
        channel = await bot.fetch_channel(CONTROL_CHANNEL_ID)
        message = await channel.send(text, allowed_mentions=NOBODY)
    entry["msg"], entry["ch"] = message.id, channel.id


async def erase(entry):
    if not entry.get("msg"):
        return
    try:
        channel = await bot.fetch_channel(entry["ch"])
        await channel.get_partial_message(entry["msg"]).delete()
    except discord.NotFound:
        pass
    except discord.HTTPException as ex:
        print("noroles: не удалил сообщение:", repr(ex))


def label(member, guild):
    """Без упоминания: после кика Discord показал бы вместо имени голый ID."""
    return f"**{discord.utils.escape_markdown(member.display_name)}** (`{member.name}`) — {guild.name}"


def has_role(member):
    return any(not r.is_default() for r in member.roles)


async def handle(guild, member, entry, now):
    """Один человек без ролей. Возвращает запись для учёта или None, если следить больше не нужно."""
    mention = f"<@{member.id}> (`{member.name}`) — {guild.name}"
    if entry is None:
        entry = {"t": now, "name": label(member, guild)}
        await post(entry, f"⏳ {mention}: нет ролей, кик через 3 часа")
        return entry
    entry["name"] = label(member, guild)
    if now - entry["t"] < LIMIT:
        return entry
    try:
        # пока шла проверка, роль могли выдать
        fresh = await guild.fetch_member(member.id)
        if has_role(fresh):
            await erase(entry)
            return None
        await fresh.kick(reason=REASON)
    except discord.NotFound:
        await post(entry, f"🚪 {entry['name']}: вышел сам")
    except discord.HTTPException as ex:
        # следующая попытка через 3 часа
        entry["t"] = now
        await post(entry, f"❌ {mention}: не удалось кикнуть ({ex.text})")
        return entry
    else:
        await post(entry, f"👢 {entry['name']}: кикнут, причина «{REASON}»")
    await asyncio.sleep(0.4)
    return None


async def tick():
    if os.getenv("NOROLE_KICK", "1") == "0" or not bot.intents.members:
        return
    seen = bot.cfg.setdefault("noroles", {})  # id сервера -> {id человека: запись}
    before = repr(seen)
    now = discord.utils.utcnow().timestamp()
    for guild in bot.guilds:
        try:
            members = {str(m.id): m async for m in guild.fetch_members(limit=None)}
        except discord.HTTPException as ex:
            print("noroles:", guild.name, repr(ex))
            continue
        # раньше в учёте хранилось только время
        old = {k: v if isinstance(v, dict) else {"t": v}
               for k, v in seen.get(str(guild.id), {}).items()}
        cur = {}
        for key, m in members.items():
            if m.bot or m.id == guild.owner_id or m.id in ADMIN_IDS or has_role(m):
                continue
            try:
                entry = await handle(guild, m, old.get(key), now)
            except discord.HTTPException as ex:
                print("noroles:", guild.name, repr(ex))
                entry = old.get(key)
            if entry:
                cur[key] = entry
        # те, кто получил роль или ушёл с сервера
        for key, entry in old.items():
            if key in members and (key in cur or not has_role(members[key])):
                continue
            if key in members:
                await erase(entry)
            elif entry.get("msg"):
                await post(entry, f"🚪 {entry['name']}: вышел сам")
        seen[str(guild.id)] = cur
    if repr(seen) != before:
        await bot.save()
