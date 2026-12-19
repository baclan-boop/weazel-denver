"""Состав: сообщение-вставка со списком людей по ролям. Обновляется само раз в 5 минут.

Роли берутся с контрольного сервера. Для списка участников боту нужен
Server Members Intent (Discord Developer Portal → Bot → Privileged Gateway Intents).
"""
import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import discord

bot = None
CONTROL_GUILD_ID = 0
lock = asyncio.Lock()
shown = {}  # подпись последнего отправленного содержимого: без изменений сообщение не трогаем

NAMES = ["Chief", "Secretary", "Marabunta Grande", "The Bloods Gang", "The Families",
         "Los Santos Vagos", "The Ballas Gang", "Other"]


def default():
    sections = [{"id": n, "name": name, "roles": [], "text": "", "inline": False}
                for n, name in enumerate(NAMES, 1)]
    sections += [{"id": 9, "name": "Capture", "roles": [], "text": "", "inline": True},
                 {"id": 10, "name": "Family", "roles": [], "text": "", "inline": True}]
    return {"title": "Denver | Ghetto — Состав", "description": "", "footer": "Majestic RP · Denver",
            "color": 0x5E35B1, "channel": 0, "message": 0, "sections": sections, "next_id": 11}


def setup(client, guild_id):
    global bot, CONTROL_GUILD_ID
    bot, CONTROL_GUILD_ID = client, guild_id


async def people():
    if not bot.intents.members:
        raise RuntimeError("Список участников выключен (MEMBERS_INTENT=0).")
    guild = bot.get_guild(CONTROL_GUILD_ID)
    if not guild:
        raise RuntimeError("Контрольный сервер недоступен.")
    return [m async for m in guild.fetch_members(limit=None) if not m.bot]


def fit(lines):
    """Поле вставки не длиннее 1024 символов: лишних людей заменяем счётчиком."""
    out, size = [], 0
    for n, text in enumerate(lines):
        if size + len(text) + 1 > 960:
            out.append(f"… и ещё {len(lines) - n}")
            break
        out.append(text)
        size += len(text) + 1
    return "\n".join(out) or "—"


def build(r, members):
    embed = discord.Embed(title=r["title"] or None, description=r["description"] or None,
                          colour=discord.Colour(r["color"]))
    for s in r["sections"]:
        lines = [s["text"].strip()] if s["text"].strip() else []
        want = set(s["roles"])
        found = sorted((m for m in members if want & {role.id for role in m.roles}),
                       key=lambda m: m.name.lower())
        lines += [f"> {m.mention} | {discord.utils.escape_markdown(m.name)}" for m in found]
        embed.add_field(name=(s["name"] or "\u200b")[:256], value=fit(lines), inline=s["inline"])
    return embed


async def refresh(force=False):
    """Обновляет сообщение состава. Возвращает (получилось, текст)."""
    async with lock:
        r = bot.cfg["roster"]
        if not r["channel"]:
            return False, "Канал состава не выбран."
        try:
            embed = build(r, await people())
        except RuntimeError as ex:
            return False, str(ex)
        except discord.Forbidden:
            return False, ("Нет доступа к списку участников: включите Server Members Intent "
                           "в Discord Developer Portal (Bot → Privileged Gateway Intents).")
        except discord.HTTPException as ex:
            return False, f"Не удалось получить участников: {ex.text}"
        sig = json.dumps(embed.to_dict(), sort_keys=True, ensure_ascii=False) + str(r["channel"])
        if not force and r["message"] and sig == shown.get("sig"):
            return True, "Без изменений."
        date = datetime.now(ZoneInfo(bot.cfg["tz"])).strftime("%d.%m.%Y %H:%M")
        embed.set_footer(text=(f"{r['footer']} · {date}" if r["footer"] else date)[:2048])
        try:
            channel = await bot.fetch_channel(r["channel"])
            if r["message"]:
                try:
                    await channel.get_partial_message(r["message"]).edit(embed=embed)
                    shown["sig"] = sig
                    return True, "Обновлено."
                except discord.NotFound:
                    pass  # сообщение удалили — отправим новое
            r["message"] = (await channel.send(embed=embed)).id
            await bot.save()
        except discord.Forbidden:
            return False, ("Нет доступа к каналу состава: нужны права «Просматривать канал», "
                           "«Отправлять сообщения» и «Встраивать ссылки».")
        except discord.HTTPException as ex:
            return False, f"Ошибка: {ex.text}"[:1900]
        shown["sig"] = sig
        return True, "Отправлено."
