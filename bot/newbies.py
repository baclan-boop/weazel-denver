"""Новички: список людей, зашедших на сервер (у каждого сервера своя ветка и свои роли для отметки) за последние N дней (по умолчанию 7).

Бот присылает его в ветку сервера управления по расписанию или кнопкой: ник на сервере, сколько
человек на сервере, его роли. Под каждым списком есть меню: любой, кто видит ветку, отмечает тех, кого нужно
кикнуть, подтверждает, бот кикает с причиной REASON, удаляет сообщение со списком и присылает в ту же ветку отчёт (ID и тег каждого).

Нужен Server Members Intent (Discord Developer Portal → Bot → Privileged Gateway Intents) и право
«Выгонять участников» на проверяемом сервере (роль бота выше ролей новичков).
"""
import asyncio
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import ui

bot = None
CONTROL_GUILD_ID = CONTROL_CHANNEL_ID = 0
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
REASON = "Ник не форме / без ролей"
NO_PING = discord.AllowedMentions.none()
PER_MESSAGE = 25  # столько пунктов помещается в одно меню Discord


def default():
    # servers: id сервера -> {thread: ветка, roles: кого отмечать, messages: сообщения последнего списка}
    return {"servers": {}, "days": 7, "weekday": 0, "time": "12:00", "auto": False, "last": ""}


def setup(client, guild_id, channel_id):
    global bot, CONTROL_GUILD_ID, CONTROL_CHANNEL_ID
    bot, CONTROL_GUILD_ID, CONTROL_CHANNEL_ID = client, guild_id, channel_id


def cfg():
    n = bot.cfg.setdefault("newbies", default())
    if "servers" not in n:  # прежний формат: один сервер
        n["servers"] = {}
        if n.get("guild"):
            n["servers"][str(n["guild"])] = {"thread": n.get("thread", 0), "roles": n.get("roles", []),
                                             "messages": n.get("messages", [])}
        for key in ("guild", "thread", "roles", "messages"):
            n.pop(key, None)
    for key, value in default().items():
        n.setdefault(key, value)
    return n


def entry(gid):
    """Настройки сервера для чтения (если сервера нет в настройках, возвращается пустая запись)."""
    return cfg()["servers"].get(str(gid)) or {"thread": 0, "roles": [], "messages": []}


def edit(gid):
    """Настройки сервера для записи: запись создаётся, если её ещё нет."""
    return cfg()["servers"].setdefault(str(gid), {"thread": 0, "roles": [], "messages": []})


def configured():
    """ID серверов, для которых выбрана ветка."""
    return [int(g) for g, e in cfg()["servers"].items() if e.get("thread")]


# ---------- оформление ----------
def esc(text):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(text)))


def tag(m):
    return m.name if m.discriminator in ("0", "0000") else f"{m.name}#{m.discriminator}"


def shown(m):
    return m.nick or m.global_name or m.name


def duration(delta):
    minutes = max(0, int(delta.total_seconds() // 60))
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} дн. {hours} ч."
    return f"{hours} ч. {mins} мин." if hours else f"{mins} мин."


def entry_text(n, m, now):
    roles = [esc(r.name) for r in reversed(m.roles) if not r.is_default()]
    if len(roles) > 12:
        roles = roles[:12] + [f"и ещё {len(roles) - 12}"]
    nick = f"**{esc(shown(m))}**" + ("" if m.nick else " (на сервере не задан)")
    return (f"**{n}.** Ник на сервере: {nick} · `{tag(m)}` · ID `{m.id}`\n"
            f"На сервере: **{duration(now - m.joined_at)}** (с <t:{int(m.joined_at.timestamp())}:f>)\n"
            f"Роли: {', '.join(roles) if roles else '⚠️ нет ролей'}")


def option(m, now):
    return discord.SelectOption(label=shown(m)[:100], value=f"{m.guild.id}:{m.id}",
                                description=f"{tag(m)} · {duration(now - m.joined_at)}"[:100])


def chunks(members, now):
    """Делит людей на сообщения: не больше 25 в меню и не длиннее лимита описания."""
    out, cur, size = [], [], 0
    for n, m in enumerate(members, 1):
        text = entry_text(n, m, now)
        if cur and (len(cur) >= PER_MESSAGE or size + len(text) + 2 > 3800):
            out.append(cur)
            cur, size = [], 0
        cur.append((m, text))
        size += len(text) + 2
    if cur:
        out.append(cur)
    return out


async def newcomers(guild, days):
    if not bot.intents.members:
        raise RuntimeError("Список участников выключен (MEMBERS_INTENT=0).")
    border = discord.utils.utcnow() - timedelta(days=days)
    try:
        found = [m async for m in guild.fetch_members(limit=None)
                 if not m.bot and m.joined_at and m.joined_at >= border]
    except discord.Forbidden:
        raise RuntimeError("Нет доступа к списку участников: включите Server Members Intent "
                           "в Discord Developer Portal (Bot → Privileged Gateway Intents).")
    except discord.HTTPException as ex:
        raise RuntimeError(f"Не удалось получить участников: {ex.text}")
    return sorted(found, key=lambda m: m.joined_at)


# ---------- отправка списка ----------
async def send(gid):
    """Отправляет список новичков одного сервера в его ветку. Возвращает (получилось, текст)."""
    n, e = cfg(), entry(gid)
    guild = bot.get_guild(int(gid)) if int(gid) != CONTROL_GUILD_ID else None
    if not guild:
        return False, f"`{gid}`: бота нет на этом сервере"
    if not e["thread"]:
        return False, f"{guild.name}: ветка не выбрана"
    try:
        thread = await bot.fetch_channel(e["thread"])
    except discord.HTTPException:
        thread = None
    if not isinstance(thread, discord.Thread):
        return False, f"{guild.name}: ветка не найдена или у бота нет доступа"
    try:
        members = await newcomers(guild, n["days"])
    except RuntimeError as ex:
        return False, f"{guild.name}: {ex}"
    control = bot.get_guild(CONTROL_GUILD_ID)
    roles = [r for r in (control.get_role(x) for x in e["roles"]) if r] if control else []
    ping = " ".join(r.mention for r in roles)
    allow = discord.AllowedMentions(roles=True, users=False, everyone=False)
    warn = ""
    perms = thread.permissions_for(control.me) if control else None
    silent = [r.name for r in roles if not (r.mentionable or (perms and perms.mention_everyone))]
    if silent:
        warn = f" (⚠️ без уведомления, нет права упоминать: {', '.join(silent)})"
    now = discord.utils.utcnow()
    local = datetime.now(ZoneInfo(bot.cfg["tz"])).strftime("%d.%m.%Y %H:%M")
    title = f"{guild.name}: новички за {n['days']} дн. — {len(members)}"
    try:
        if not members:
            await thread.send(ping or None, allowed_mentions=allow, embed=discord.Embed(
                title=title, description="Новичков нет.", colour=discord.Colour.blurple()).set_footer(text=local))
            return True, f"{guild.name}: новичков нет{warn}"
        parts = chunks(members, now)
        posted = []
        for k, part in enumerate(parts, 1):
            embed = discord.Embed(title=title + (f" (часть {k} из {len(parts)})" if len(parts) > 1 else ""),
                                  description="\n\n".join(text for _, text in part),
                                  colour=discord.Colour.blurple())
            embed.set_footer(text=f"{local} · отметьте в меню тех, кого нужно кикнуть: «{REASON}»")
            # роли отмечаем только в первом сообщении, чтобы не пинговать по нескольку раз
            msg = await thread.send(ping if k == 1 and ping else None, embed=embed,
                                    view=NewbieView([option(m, now) for m, _ in part]), allowed_mentions=allow)
            posted.append(msg.id)
            edit(gid)["messages"] = posted  # нужны, чтобы удалить весь список целиком после кика
            await asyncio.sleep(0.5)
        await bot.save()
    except discord.HTTPException as ex:
        return False, f"{guild.name}: не удалось отправить в ветку: {ex.text}"
    return True, f"{guild.name}: {len(members)} чел.{warn}"


async def send_all():
    """Отправляет списки по всем настроенным серверам. Возвращает [(получилось, текст)]."""
    out = []
    for gid in configured():
        out.append(await send(gid))
    return out


async def tick():
    """Раз в 30 секунд из бота: отправляет список в назначенный день и время."""
    n = cfg()
    if not (n["auto"] and configured()):
        return
    now = datetime.now(ZoneInfo(bot.cfg["tz"]))
    h, m = map(int, n["time"].split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    today = now.date().isoformat()
    # окно 3 часа: если хостинг перезапускался, бот догонит отправку
    if n["weekday"] != now.weekday() or n["last"] == today or not start <= now < start + timedelta(hours=3):
        return
    n["last"] = today  # отметка до отправки защищает от дублей
    await bot.save()
    failed = [text for ok, text in await send_all() if not ok]
    if failed:
        control = await bot.fetch_channel(CONTROL_CHANNEL_ID)
        await control.send("❌ Новички:\n" + "\n".join(failed)[:1900])


# ---------- выбор и кик ----------
def can_kick(i):
    # кикать может любой, кто видит ветку на сервере управления: доступ к ветке задаётся её правами
    return i.guild_id == CONTROL_GUILD_ID


async def say_long(channel, lines):
    """Отправляет строки, разбивая на сообщения не длиннее лимита Discord."""
    text = ""
    for line in lines:
        if text and len(text) + len(line) + 1 > 1900:
            await channel.send(text, allowed_mentions=NO_PING)
            text = ""
        text += line + "\n"
    if text.strip():
        await channel.send(text, allowed_mentions=NO_PING)


async def kick_many(guild, uids):
    """Кикает с одного сервера. Возвращает (кикнуты, не вышло, уже ушли)."""
    done, failed, gone = [], [], []
    for uid in uids:
        try:
            m = await guild.fetch_member(uid)
        except discord.NotFound:
            gone.append(uid)
            continue
        except discord.HTTPException as ex:
            failed.append((uid, str(uid), ex.text))
            continue
        who = (m.id, tag(m), shown(m))
        if m.bot or m.id == guild.owner_id or m.id in ADMIN_IDS:
            failed.append((*who, "владельца, бота и администраторов бота кикать нельзя"))
            continue
        try:
            await m.kick(reason=REASON)
        except discord.Forbidden:
            failed.append((*who, "нет права «Выгонять участников» или роль человека выше роли бота"))
        except discord.HTTPException as ex:
            failed.append((*who, ex.text))
        else:
            done.append(who)
        await asyncio.sleep(0.4)
    return done, failed, gone


def report_lines(guild, by, done, failed, gone):
    lines = [f"👢 **Кик новичков — {guild.name}**", f"Причина: {REASON}",
             f"Выбрал: {esc(by.display_name)} (`{by.id}`)", f"**Кикнуто: {len(done)}**"]
    lines += [f"{n}. ID `{uid}` · тег `{t}` · ник «{esc(name)}»" for n, (uid, t, name) in enumerate(done, 1)]
    if failed:
        lines.append(f"❌ **Не удалось: {len(failed)}**")
        lines += [f"• ID `{f[0]}` · тег `{f[1]}`: {f[-1]}" if len(f) > 3 else f"• ID `{f[0]}`: {f[-1]}"
                  for f in failed]
    if gone:
        lines.append("Уже не на сервере: " + ", ".join(f"`{u}`" for u in gone))
    return lines


class ConfirmKick(ui.View):
    def __init__(self, guild, uids, names, message):
        super().__init__(timeout=300)
        self.guild, self.uids, self.names, self.message = guild, uids, names, message

    @ui.button(label="Кикнуть", emoji="👢", style=discord.ButtonStyle.danger)
    async def go(self, i, button):
        await i.response.edit_message(content="⏳ Кикаю…", view=None)
        done, failed, gone = await kick_many(self.guild, self.uids)
        await say_long(self.message.channel, report_lines(self.guild, i.user, done, failed, gone))
        # список с меню больше не нужен: итог остаётся в отчёте
        await delete_list(self.guild.id, self.message)
        await i.edit_original_response(content=f"Готово: кикнуто {len(done)}, не удалось {len(failed)}. "
                                               "Отчёт в ветке.")

    @ui.button(label="Отмена")
    async def cancel(self, i, button):
        await i.response.edit_message(content="Отменено.", view=None)

    async def on_error(self, i, error, item):
        print("newbies error:", repr(error))
        try:
            await i.followup.send(f"❌ Ошибка: {error}"[:2000], ephemeral=True)
        except discord.HTTPException:
            pass


async def delete_list(gid, message):
    """Удаляет все части списка, к которому относится сообщение."""
    sent = entry(gid)["messages"]
    ids = set(sent) if message.id in sent else set()
    for mid in ids | {message.id}:
        try:
            await message.channel.get_partial_message(mid).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as ex:
            print("newbies: не удалил список:", repr(ex))
    if ids:
        edit(gid)["messages"] = []
        await bot.save()


class ConfirmNobody(ui.View):
    def __init__(self, guild, message):
        super().__init__(timeout=300)
        self.guild, self.message = guild, message

    @ui.button(label="Да, нарушений нет", emoji="✅", style=discord.ButtonStyle.success)
    async def go(self, i, button):
        await i.response.edit_message(content="⏳ Отправляю отчёт…", view=None)
        try:  # пока подтверждали, список мог обработать кто-то другой
            await self.message.channel.fetch_message(self.message.id)
        except discord.NotFound:
            return await i.edit_original_response(content="Этот список уже обработан.")
        await say_long(self.message.channel, [
            f"👢 **Кик новичков — {self.guild.name}**",
            f"Проверил: {esc(i.user.display_name)} (`{i.user.id}`)",
            "✅ **Нарушений нет**"])
        await delete_list(self.guild.id, self.message)
        await i.edit_original_response(content="Готово. Отчёт в ветке.")

    @ui.button(label="Отмена")
    async def cancel(self, i, button):
        await i.response.edit_message(content="Отменено.", view=None)

    async def on_error(self, i, error, item):
        print("newbies error:", repr(error))
        try:
            await i.followup.send(f"❌ Ошибка: {error}"[:2000], ephemeral=True)
        except discord.HTTPException:
            pass


class NewbieView(ui.View):
    def __init__(self, options=None):
        super().__init__(timeout=None)
        options = list(options or [discord.SelectOption(label="—", value="0:0")])[:PER_MESSAGE]
        select = ui.Select(custom_id="nb:sel", placeholder="Отметьте, кого кикнуть",
                           min_values=1, max_values=len(options), options=options)
        select.callback = self.picked
        self.add_item(select)
        nobody = ui.Button(custom_id="nb:none", label="Никого не кикать", emoji="✅",
                           style=discord.ButtonStyle.success)
        nobody.callback = self.nobody
        self.add_item(nobody)

    async def nobody(self, i):
        # сервер берём из пунктов меню того же сообщения
        gid = int(i.message.components[0].children[0].options[0].value.split(":")[0])
        guild = bot.get_guild(gid) if gid != CONTROL_GUILD_ID else None
        if not guild:
            return await i.response.send_message("Бота нет на этом сервере.", ephemeral=True)
        await i.response.send_message(
            f"**{esc(guild.name)}**: нарушений нет, никого не кикать? Весь список (все части) будет удалён.",
            view=ConfirmNobody(guild, i.message), ephemeral=True)

    async def interaction_check(self, i):
        if can_kick(i):
            return True
        await i.response.send_message("Кикать можно только на сервере управления.", ephemeral=True)
        return False

    async def picked(self, i):
        pairs = [tuple(int(x) for x in v.split(":")) for v in i.data["values"]]
        gid = pairs[0][0]
        guild = bot.get_guild(gid) if gid != CONTROL_GUILD_ID else None
        if not guild:
            return await i.response.send_message("Бота нет на этом сервере.", ephemeral=True)
        uids = [u for g, u in pairs if g == gid]
        labels = {o.value: o for o in i.message.components[0].children[0].options}
        names = [f"• {esc(labels[f'{gid}:{u}'].label)} — {labels[f'{gid}:{u}'].description}"
                 if f"{gid}:{u}" in labels else f"• ID `{u}`" for u in uids]
        text = (f"Кикнуть с сервера **{esc(guild.name)}** — **{len(uids)}** чел.?\n"
                f"Причина: «{REASON}»\n" + "\n".join(names))
        await i.response.send_message(text[:2000], view=ConfirmKick(guild, uids, names, i.message), ephemeral=True)

    async def on_error(self, i, error, item):
        print("newbies error:", repr(error))
        try:
            await i.response.send_message(f"❌ Ошибка: {error}"[:2000], ephemeral=True)
        except discord.HTTPException:
            pass
