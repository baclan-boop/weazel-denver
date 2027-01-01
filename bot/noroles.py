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


async def report(lines):
    try:  # своя ветка для логов; если не задана или недоступна, канал управления
        await send(int(os.getenv("NOROLE_LOG_ID") or CONTROL_CHANNEL_ID), lines)
    except (ValueError, discord.HTTPException) as ex:
        print("noroles: ветка логов недоступна:", repr(ex))
        await send(CONTROL_CHANNEL_ID, lines)


async def send(channel_id, lines):
    channel = await bot.fetch_channel(channel_id)
    text = ""
    for line in lines:
        if text and len(text) + len(line) > 1900:
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            text = ""
        text += line + "\n"
    if text:
        await channel.send(text, allowed_mentions=discord.AllowedMentions.none())


async def tick():
    if os.getenv("NOROLE_KICK", "1") == "0" or not bot.intents.members:
        return
    seen = bot.cfg.setdefault("noroles", {})  # id сервера -> {id человека: когда замечен}
    before = repr(seen)
    now = discord.utils.utcnow().timestamp()
    lines = []
    for guild in bot.guilds:
        try:
            members = [m async for m in guild.fetch_members(limit=None)]
        except discord.HTTPException as ex:
            print("noroles:", guild.name, repr(ex))
            continue
        old = seen.get(str(guild.id), {})
        cur = {}
        for m in members:
            if m.bot or m.id == guild.owner_id or m.id in ADMIN_IDS or any(not r.is_default() for r in m.roles):
                continue
            key, who = str(m.id), f"<@{m.id}> (`{m.name}`) — {guild.name}"
            if key not in old:
                cur[key] = now
                lines.append(f"⏳ {who}: нет ролей, кик через 3 часа")
                continue
            cur[key] = old[key]
            if now - old[key] < LIMIT:
                continue
            try:
                # пока шла проверка, роль могли выдать
                fresh = await guild.fetch_member(m.id)
                if any(not r.is_default() for r in fresh.roles):
                    cur.pop(key)
                    continue
                await fresh.kick(reason=REASON)
            except discord.NotFound:
                cur.pop(key)
            except discord.HTTPException as ex:
                # не повторяем отчёт каждые 5 минут: следующая попытка через 3 часа
                cur[key] = now
                lines.append(f"❌ {who}: не удалось кикнуть ({ex.text})")
            else:
                cur.pop(key)
                lines.append(f"👢 {who}: кикнут, причина «{REASON}»")
            await asyncio.sleep(0.4)
        seen[str(guild.id)] = cur
    if repr(seen) != before:
        await bot.save()
    if lines:
        await report(["**Без ролей**"] + lines)
