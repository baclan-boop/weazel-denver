import asyncio, io, json, os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import tasks

import treasury

TOKEN = os.environ["DISCORD_TOKEN"]
CONTROL_GUILD_ID = int(os.environ["CONTROL_GUILD_ID"])
CONTROL_CHANNEL_ID = int(os.environ["CONTROL_CHANNEL_ID"])
STORAGE_CHANNEL_ID = int(os.environ["STORAGE_CHANNEL_ID"])
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
CONTROL = discord.Object(id=CONTROL_GUILD_ID)
NO_PING = discord.AllowedMentions.none()

DEFAULTS = {
    "time": "18:00", "tz": "Europe/Moscow", "hours": 24,
    "texts": {
        "message": "{роль} **Опрос на 24 часа. Выберите один вариант ниже.**\n"
                   "**Ответ:** `✅ Требуется` = Заготовленный вопрос",
        "question": "Требуется ли вашей фракции собрание с кураторами на этой неделе?",
        "yes": "Требуется",
        "no": "Не требуется",
    },
    "guilds": {},  # id -> {channel, role, enabled, texts, last_auto, thread, user}
    "weekday": 5,  # день голосования: 0 — понедельник … 6 — воскресенье
    "scheduled": [],  # свои сообщения по расписанию
    "next_id": 1,
    "user": 0,     # кого отмечать в результатах по умолчанию
    "polls": {},   # id сообщения -> {guild, channel, due}; ждут результата
}


def allowed(i: discord.Interaction) -> bool:
    if i.guild_id != CONTROL_GUILD_ID or i.channel_id != CONTROL_CHANNEL_ID:
        return False
    return i.user.id in ADMIN_IDS if ADMIN_IDS else i.permissions.administrator


class Tree(app_commands.CommandTree):
    async def interaction_check(self, i):
        if allowed(i):
            return True
        await i.response.send_message("Нет доступа: команды работают только в канале управления.", ephemeral=True)
        return False


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = Tree(self)
        self.cfg = json.loads(json.dumps(DEFAULTS))
        self.lock = asyncio.Lock()

    async def setup_hook(self):
        if not os.getenv("BOT_NO_WEB"):  # вместе с сайтом порт занимает Node
            app = web.Application()
            app.router.add_get("/", lambda r: web.Response(text="OK"))
            runner = web.AppRunner(app)
            await runner.setup()
            await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 10000))).start()
        await self.load()
        await self.tree.sync(guild=CONTROL)
        self.scheduler.start()
        self.results.start()
        self.broadcasts.start()

    # ---------- настройки хранятся файлом в канале Discord ----------
    async def stored(self):
        channel = await self.fetch_channel(STORAGE_CHANNEL_ID)
        found = [m async for m in channel.history(limit=50)
                 if m.author.id == self.user.id and m.attachments
                 and m.attachments[0].filename == "config.json"]
        return channel, found

    async def load(self):
        # любая ошибка здесь остановит запуск, чтобы не затереть настройки пустыми
        _, found = await self.stored()
        if found:
            self.cfg.update(json.loads(await found[0].attachments[0].read()))

    async def save(self):
        async with self.lock:
            channel, old = await self.stored()
            data = json.dumps(self.cfg, ensure_ascii=False, indent=2).encode()
            await channel.send(file=discord.File(io.BytesIO(data), "config.json"))
            for m in old:
                await m.delete()

    # ---------- отправка ----------
    def entry(self, gid):
        return self.cfg["guilds"].setdefault(
            str(gid), {"channel": 0, "role": 0, "enabled": True, "texts": None, "last_auto": ""})

    def build(self, gid):
        e = self.cfg["guilds"].get(str(gid), {}) if gid else {}
        t = e.get("texts") or self.cfg["texts"]
        mention = f"<@&{e['role']}>" if e.get("role") else ""
        poll = discord.Poll(question=t["question"], duration=timedelta(hours=self.cfg["hours"]))
        poll.add_answer(text=t["yes"], emoji="✅")
        poll.add_answer(text=t["no"], emoji="❌")
        return t["message"].replace("{роль}", mention).strip(), poll

    async def deliver(self, gid) -> str:
        """Отправляет в один сервер и возвращает строку отчёта."""
        guild = self.get_guild(int(gid))
        if not guild:
            return f"❌ `{gid}`: бота нет на этом сервере"
        e = self.entry(gid)
        channel = guild.get_channel(e["channel"])
        if not channel:
            return f"❌ {guild.name}: канал не настроен"
        p = channel.permissions_for(guild.me)
        if not (p.view_channel and p.send_messages and p.send_polls):
            return f"❌ {guild.name}: нет прав (видеть канал, писать, создавать опросы)"
        note = ""
        if e["role"]:
            role = guild.get_role(e["role"])
            if not role:
                note = " (⚠️ роль не найдена)"
            elif not (role.mentionable or p.mention_everyone):
                note = " (⚠️ роль не получит уведомление: нет права упоминать)"
        try:
            content, poll = self.build(gid)
            msg = await channel.send(content, poll=poll,
                                     allowed_mentions=discord.AllowedMentions(roles=True, everyone=False))
        except discord.HTTPException as ex:
            return f"❌ {guild.name}: {ex.text}"
        due = discord.utils.utcnow() + timedelta(hours=self.cfg["hours"])
        self.cfg["polls"][str(msg.id)] = {"guild": str(gid), "channel": channel.id, "due": due.timestamp()}
        try:
            await self.save()
        except discord.HTTPException as ex:
            note += f" (⚠️ не удалось сохранить: {ex.text})"
        return f"✅ {guild.name} → #{channel.name}{note}"

    async def report_result(self, info, m):
        gid = info["guild"]
        e = self.entry(gid)
        guild = self.get_guild(int(gid))
        total = sum(a.vote_count for a in m.poll.answers)
        user = e.get("user") or self.cfg["user"]
        lines = [f"<@{user}>" if user else "",
                 f"**{guild.name if guild else gid}**: голосование завершено",
                 m.poll.question]
        for a in m.poll.answers:
            percent = round(a.vote_count * 100 / total) if total else 0
            lines.append(f"{a.emoji} {a.text}: **{a.vote_count}** ({percent}%)")
        lines += [f"Всего голосов: {total}", m.jump_url]
        text = "\n".join(x for x in lines if x)[:1900]
        ping = discord.AllowedMentions(users=True, roles=False, everyone=False)
        try:
            if not e.get("thread"):
                raise ValueError("ветка не настроена")
            thread = await self.fetch_channel(e["thread"])
            await thread.send(text, allowed_mentions=ping)
        except (ValueError, discord.HTTPException) as ex:
            control = await self.fetch_channel(CONTROL_CHANNEL_ID)
            await control.send(f"{text}\n⚠️ Не в ветке: {ex}"[:2000], allowed_mentions=ping)

    @tasks.loop(seconds=30)
    async def results(self):
        for mid, info in list(self.cfg["polls"].items()):
            if discord.utils.utcnow().timestamp() < info["due"]:
                continue
            try:
                try:
                    channel = await self.fetch_channel(info["channel"])
                    m = await channel.fetch_message(int(mid))
                except (discord.NotFound, discord.Forbidden):
                    m = None  # сообщение удалено или доступ закрыт
                if m and m.poll:
                    if not m.poll.is_finalised():
                        continue  # Discord ещё считает голоса
                    await self.report_result(info, m)
                self.cfg["polls"].pop(mid, None)
                await self.save()
            except Exception as ex:
                print("results error:", repr(ex))

    @results.before_loop
    async def before_results(self):
        await self.wait_until_ready()

    async def send_text(self, gid, text) -> str:
        guild = self.get_guild(int(gid))
        e = self.cfg["guilds"].get(str(gid), {})
        channel = guild and guild.get_channel(e.get("channel", 0))
        if not channel:
            return f"❌ `{gid}`: сервер или канал не настроен"
        mention = f"<@&{e['role']}>" if e.get("role") else ""
        try:
            await channel.send(text.replace("{роль}", mention).strip()[:2000],
                               allowed_mentions=discord.AllowedMentions(roles=True, everyone=False))
        except discord.HTTPException as ex:
            return f"❌ {guild.name}: {ex.text}"
        return f"✅ {guild.name} → #{channel.name}"

    @tasks.loop(seconds=30)
    async def broadcasts(self):
        try:
            now = datetime.now(ZoneInfo(self.cfg["tz"]))
            today = now.date().isoformat()
            for item in list(self.cfg["scheduled"]):
                h, m = map(int, item["time"].split(":"))
                start = now.replace(hour=h, minute=m, second=0, microsecond=0)
                if (item["day"] != now.weekday() or item["last"] == today
                        or not start <= now < start + timedelta(hours=3)):
                    continue
                item["last"] = today
                await self.save()
                report = [await self.send_text(g, item["text"]) for g in (item["guilds"] or self.active())]
                control = await self.fetch_channel(CONTROL_CHANNEL_ID)
                await control.send(f"Сообщение №{item['id']}:\n" + "\n".join(report))
        except Exception as ex:
            print("broadcast error:", repr(ex))

    @broadcasts.before_loop
    async def before_broadcasts(self):
        await self.wait_until_ready()

    def active(self):
        return [g for g, e in self.cfg["guilds"].items() if e["enabled"] and e["channel"]]

    @tasks.loop(seconds=30)
    async def scheduler(self):
        try:
            now = datetime.now(ZoneInfo(self.cfg["tz"]))
            h, m = map(int, self.cfg["time"].split(":"))
            start = now.replace(hour=h, minute=m, second=0, microsecond=0)
            # окно 3 часа: если хостинг перезапускался, бот догонит отправку
            if now.weekday() != self.cfg["weekday"] or not start <= now < start + timedelta(hours=3):
                return
            today = now.date().isoformat()
            due = [g for g in self.active() if self.entry(g)["last_auto"] != today]
            if not due:
                return
            report = []
            for g in due:
                self.entry(g)["last_auto"] = today
                await self.save()  # отметка до отправки защищает от дублей
                report.append(await self.deliver(g))
            control = await self.fetch_channel(CONTROL_CHANNEL_ID)
            await control.send("Субботняя рассылка:\n" + "\n".join(report))
        except Exception as ex:
            print("scheduler error:", repr(ex))

    @scheduler.before_loop
    async def before(self):
        await self.wait_until_ready()


bot = Bot()


DAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
DAY_CHOICES = [app_commands.Choice(name=d, value=n) for n, d in enumerate(DAYS)]


def command(name, description):
    return bot.tree.command(name=name, description=description, guild=CONTROL)


def pick(pairs, current):
    c = current.lower()
    return [app_commands.Choice(name=n[:100], value=str(v)) for n, v in pairs
            if c in n.lower() or c in str(v)][:25]


async def ac_guild(i, current: str):
    if not allowed(i):
        return []
    return pick([(g.name, g.id) for g in bot.guilds if g.id != CONTROL_GUILD_ID], current)


def chosen_guild(i):
    value = str(getattr(i.namespace, "сервер", ""))
    return bot.get_guild(int(value)) if value.isdigit() else None


async def ac_channel(i, current: str):
    g = chosen_guild(i)
    if not (allowed(i) and g):
        return []
    return pick([(f"#{c.name}", c.id) for c in g.text_channels], current)


async def ac_role(i, current: str):
    g = chosen_guild(i)
    if not (allowed(i) and g):
        return []
    return pick([("без упоминания", 0)] + [(r.name, r.id) for r in g.roles[1:]], current)


async def valid_guild(i, value):
    if value.isdigit() and int(value) != CONTROL_GUILD_ID and bot.get_guild(int(value)):
        return bot.get_guild(int(value))
    await i.response.send_message("Выберите сервер из списка.", ephemeral=True)


@command("настроить", "Канал и роль для сервера")
@app_commands.describe(сервер="Целевой сервер", канал="Канал или его ID", роль="Роль или её ID, 0 — без пинга")
@app_commands.autocomplete(сервер=ac_guild, канал=ac_channel, роль=ac_role)
async def setup_cmd(i: discord.Interaction, сервер: str, канал: str = None, роль: str = None):
    g = await valid_guild(i, сервер)
    if not g:
        return
    if канал is not None and not (канал.isdigit() and isinstance(g.get_channel(int(канал)), discord.TextChannel)):
        return await i.response.send_message("Такого текстового канала на сервере нет.", ephemeral=True)
    if роль is not None and not (роль == "0" or (роль.isdigit() and g.get_role(int(роль)))):
        return await i.response.send_message("Такой роли на сервере нет.", ephemeral=True)
    await i.response.defer()
    e = bot.entry(g.id)
    if канал is not None:
        e["channel"] = int(канал)
    if роль is not None:
        e["role"] = int(роль)
    await bot.save()
    await i.followup.send(f"Сохранено **{g.name}**: канал <#{e['channel']}>, роль `{e['role']}`")


@command("включить", "Включить или выключить субботнюю рассылку для сервера")
@app_commands.autocomplete(сервер=ac_guild)
async def toggle_cmd(i: discord.Interaction, сервер: str, включено: bool):
    g = await valid_guild(i, сервер)
    if not g:
        return
    await i.response.defer()
    bot.entry(g.id)["enabled"] = включено
    await bot.save()
    await i.followup.send(f"{g.name}: {'включено' if включено else 'выключено'}")


class TextModal(discord.ui.Modal, title="Текст рассылки"):
    def __init__(self, gid):
        super().__init__()
        self.gid = gid
        e = bot.cfg["guilds"].get(gid, {}) if gid else {}
        t = e.get("texts") or bot.cfg["texts"]
        fields = [("message", "Сообщение ({роль} = пинг)", 1900, discord.TextStyle.paragraph),
                  ("question", "Вопрос голосования", 300, discord.TextStyle.short),
                  ("yes", "Вариант ✅", 55, discord.TextStyle.short),
                  ("no", "Вариант ❌", 55, discord.TextStyle.short)]
        self.inputs = {}
        for key, label, size, style in fields:
            self.inputs[key] = discord.ui.TextInput(label=label, default=t[key], max_length=size, style=style)
            self.add_item(self.inputs[key])

    async def on_submit(self, i):
        await i.response.defer()
        values = {k: v.value for k, v in self.inputs.items()}
        if self.gid:
            bot.entry(self.gid)["texts"] = values
        else:
            bot.cfg["texts"] = values
        await bot.save()
        await i.followup.send("Текст сохранён. Проверьте через /предпросмотр.")


@command("текст", "Изменить текст: общий или для одного сервера")
@app_commands.autocomplete(сервер=ac_guild)
async def text_cmd(i: discord.Interaction, сервер: str = None):
    if сервер and not await valid_guild(i, сервер):
        return
    await i.response.send_modal(TextModal(сервер))


@command("общий_текст", "Убрать отдельный текст сервера и вернуть общий")
@app_commands.autocomplete(сервер=ac_guild)
async def reset_cmd(i: discord.Interaction, сервер: str):
    g = await valid_guild(i, сервер)
    if not g:
        return
    await i.response.defer()
    bot.entry(g.id)["texts"] = None
    await bot.save()
    await i.followup.send(f"{g.name}: теперь используется общий текст")


@command("расписание", "Время субботней отправки и длительность опроса")
@app_commands.describe(день="День недели голосования", время="ЧЧ:ММ", часовой_пояс="Например Europe/Moscow",
                       часы_опроса="1–768")
@app_commands.choices(день=DAY_CHOICES)
async def schedule_cmd(i: discord.Interaction, день: app_commands.Choice[int] = None, время: str = None,
                       часовой_пояс: str = None, часы_опроса: app_commands.Range[int, 1, 768] = None):
    try:
        if время:
            время = datetime.strptime(время, "%H:%M").strftime("%H:%M")
        if часовой_пояс:
            ZoneInfo(часовой_пояс)
    except Exception:
        return await i.response.send_message("Неверное время или часовой пояс.", ephemeral=True)
    await i.response.defer()
    if день:
        bot.cfg["weekday"] = день.value
    for key, value in (("time", время), ("tz", часовой_пояс), ("hours", часы_опроса)):
        if value:
            bot.cfg[key] = value
    await bot.save()
    await i.followup.send(f"{DAYS[bot.cfg['weekday']].capitalize()} {bot.cfg['time']} ({bot.cfg['tz']}), "
                          f"опрос {bot.cfg['hours']} ч.")


@command("статус", "Все текущие настройки")
async def status_cmd(i: discord.Interaction):
    lines = [f"**{DAYS[bot.cfg['weekday']].capitalize()} {bot.cfg['time']} ({bot.cfg['tz']}), опрос {bot.cfg['hours']} ч.**"]
    for g in bot.guilds:
        if g.id == CONTROL_GUILD_ID:
            continue
        e = bot.cfg["guilds"].get(str(g.id))
        if not e or not e["channel"]:
            lines.append(f"⚪ {g.name}: не настроен")
            continue
        role = g.get_role(e["role"])
        lines.append(f"{'🟢' if e['enabled'] else '🔴'} {g.name}: <#{e['channel']}>, "
                     f"роль {role.name if role else 'нет'} (`{e['role']}`), "
                     f"текст {'свой' if e['texts'] else 'общий'}, "
                     f"ветка {'<#%s>' % e['thread'] if e.get('thread') else 'нет'}, "
                     f"отмечать {'<@%s>' % (e.get('user') or bot.cfg['user']) if e.get('user') or bot.cfg['user'] else 'никого'}")
    await i.response.send_message("\n".join(lines)[:2000], allowed_mentions=NO_PING)


@command("предпросмотр", "Показать сообщение здесь без пинга")
@app_commands.autocomplete(сервер=ac_guild)
async def preview_cmd(i: discord.Interaction, сервер: str = None):
    if сервер and not await valid_guild(i, сервер):
        return
    content, poll = bot.build(сервер)
    await i.response.send_message(content or "(пусто)", poll=poll, allowed_mentions=NO_PING)


class Confirm(discord.ui.View):
    def __init__(self, user_id, targets):
        super().__init__(timeout=60)
        self.user_id, self.targets = user_id, targets

    async def interaction_check(self, i):
        return i.user.id == self.user_id

    @discord.ui.button(label="Отправить", style=discord.ButtonStyle.danger)
    async def send(self, i, button):
        self.stop()  # защита от двойного нажатия
        await i.response.edit_message(content="Отправляю…", view=None)
        report = [await bot.deliver(g) for g in self.targets]
        await i.followup.send("\n".join(report))


@command("отправить", "Принудительно разослать сообщение и голосование")
@app_commands.describe(сервер="Пусто — во все включённые")
@app_commands.autocomplete(сервер=ac_guild)
async def send_cmd(i: discord.Interaction, сервер: str = None):
    if сервер and not await valid_guild(i, сервер):
        return
    targets = [сервер] if сервер else bot.active()
    if not targets:
        return await i.response.send_message("Нет настроенных серверов.", ephemeral=True)
    names = ", ".join(bot.get_guild(int(g)).name for g in targets if bot.get_guild(int(g)))
    await i.response.send_message(f"Отправить сейчас в: {names}?", view=Confirm(i.user.id, targets))


async def close_polls(gid) -> str:
    """Завершает все открытые опросы бота в настроенном канале сервера."""
    guild = bot.get_guild(int(gid))
    channel = guild and guild.get_channel(bot.entry(gid)["channel"])
    if not channel:
        return f"❌ `{gid}`: сервер или канал недоступен"
    count = 0
    try:
        async for m in channel.history(limit=200):
            if (m.author.id == bot.user.id and m.poll and m.poll.expires_at
                    and m.poll.expires_at > discord.utils.utcnow()):
                await m.end_poll()
                bot.cfg["polls"][str(m.id)] = {"guild": str(gid), "channel": channel.id, "due": 0}
                count += 1
    except discord.HTTPException as ex:
        return f"❌ {guild.name}: {ex.text}"
    return f"✅ {guild.name}: закрыто опросов: {count}"


@command("закрыть", "Досрочно завершить голосование")
@app_commands.describe(сервер="Пусто — во всех настроенных")
@app_commands.autocomplete(сервер=ac_guild)
async def close_cmd(i: discord.Interaction, сервер: str = None):
    if сервер and not await valid_guild(i, сервер):
        return
    await i.response.defer()
    targets = [сервер] if сервер else [g for g, e in bot.cfg["guilds"].items() if e["channel"]]
    report = [await close_polls(g) for g in targets]
    await bot.save()
    await i.followup.send("\n".join(report) or "Нет настроенных серверов.")


async def ac_thread(i, current: str):
    if not allowed(i):
        return []
    return pick([(f"{t.parent.name if t.parent else '?'} / {t.name}", t.id) for t in i.guild.threads], current)


@command("ветка", "Ветка 6-го сервера для результатов этого сервера")
@app_commands.describe(ветка="Ветка из списка или её ID")
@app_commands.autocomplete(сервер=ac_guild, ветка=ac_thread)
async def thread_cmd(i: discord.Interaction, сервер: str, ветка: str):
    g = await valid_guild(i, сервер)
    if not g:
        return
    await i.response.defer()
    try:
        thread = await bot.fetch_channel(int(ветка))
    except (ValueError, discord.HTTPException):
        thread = None
    if not isinstance(thread, discord.Thread) or thread.guild.id != CONTROL_GUILD_ID:
        return await i.followup.send("Ветка не найдена на этом сервере или у бота нет доступа.")
    bot.entry(g.id)["thread"] = thread.id
    await bot.save()
    await i.followup.send(f"{g.name}: результаты будут приходить в <#{thread.id}>")


@command("получатель", "Кого отмечать в результатах")
@app_commands.describe(айди="ID пользователя, 0 — убрать", сервер="Пусто — для всех серверов")
@app_commands.autocomplete(сервер=ac_guild)
async def user_cmd(i: discord.Interaction, айди: str, сервер: str = None):
    if not айди.isdigit():
        return await i.response.send_message("ID должен состоять из цифр.", ephemeral=True)
    if сервер and not await valid_guild(i, сервер):
        return
    await i.response.defer()
    if сервер:
        bot.entry(сервер)["user"] = int(айди)
    else:
        bot.cfg["user"] = int(айди)
    await bot.save()
    await i.followup.send(f"Сохранено: <@{айди}>" if айди != "0" else "Отметка убрана",
                          allowed_mentions=NO_PING)


def parse_time(value):
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


class MsgModal(discord.ui.Modal, title="Текст сообщения"):
    def __init__(self, item, new):
        super().__init__()
        self.item, self.new = item, new
        self.text = discord.ui.TextInput(label="Текст ({роль} = пинг роли)", default=item["text"],
                                         style=discord.TextStyle.paragraph, max_length=1900)
        self.add_item(self.text)

    async def on_submit(self, i):
        await i.response.defer()
        self.item["text"] = self.text.value
        if self.new:
            self.item["id"] = bot.cfg["next_id"]
            bot.cfg["next_id"] += 1
            bot.cfg["scheduled"].append(self.item)
        await bot.save()
        it = self.item
        await i.followup.send(f"Сообщение №{it['id']}: {DAYS[it['day']]} {it['time']} ({bot.cfg['tz']}), "
                              f"{'выбранный сервер' if it['guilds'] else 'все серверы'}")


async def ac_msg(i, current: str):
    if not allowed(i):
        return []
    return pick([(f"№{m['id']} {DAYS[m['day']]} {m['time']}: {m['text'][:40]}", m["id"])
                 for m in bot.cfg["scheduled"]], current)


@command("сообщение", "Новое сообщение по дню недели и времени")
@app_commands.describe(день="День недели", время="ЧЧ:ММ (часовой пояс из /расписание, по умолчанию МСК)",
                       сервер="Пусто — во все включённые")
@app_commands.choices(день=DAY_CHOICES)
@app_commands.autocomplete(сервер=ac_guild)
async def msg_cmd(i: discord.Interaction, день: app_commands.Choice[int], время: str, сервер: str = None):
    t = parse_time(время)
    if not t:
        return await i.response.send_message("Время нужно в формате ЧЧ:ММ, например 18:30.", ephemeral=True)
    if сервер and not await valid_guild(i, сервер):
        return
    item = {"id": 0, "text": "", "day": день.value, "time": t, "guilds": [сервер] if сервер else [], "last": ""}
    await i.response.send_modal(MsgModal(item, True))


@command("сообщения", "Список сообщений по расписанию")
async def msgs_cmd(i: discord.Interaction):
    rows = [f"**№{m['id']}** {DAYS[m['day']]} {m['time']} → "
            f"{'все' if not m['guilds'] else bot.get_guild(int(m['guilds'][0])) or 'сервер'}: {m['text'][:60]}"
            for m in bot.cfg["scheduled"]]
    await i.response.send_message(("\n".join(rows) or "Сообщений нет.")[:2000], allowed_mentions=NO_PING)


@command("изменить_сообщение", "Изменить текст, день или время сообщения")
@app_commands.choices(день=DAY_CHOICES)
@app_commands.autocomplete(номер=ac_msg)
async def edit_msg_cmd(i: discord.Interaction, номер: str, день: app_commands.Choice[int] = None,
                       время: str = None):
    item = next((m for m in bot.cfg["scheduled"] if str(m["id"]) == номер), None)
    if not item:
        return await i.response.send_message("Выберите сообщение из списка.", ephemeral=True)
    if время and not parse_time(время):
        return await i.response.send_message("Время нужно в формате ЧЧ:ММ.", ephemeral=True)
    if день:
        item["day"] = день.value
    if время:
        item["time"] = parse_time(время)
    item["last"] = ""
    await i.response.send_modal(MsgModal(item, False))


@command("удалить_сообщение", "Убрать сообщение из расписания")
@app_commands.autocomplete(номер=ac_msg)
async def del_msg_cmd(i: discord.Interaction, номер: str):
    item = next((m for m in bot.cfg["scheduled"] if str(m["id"]) == номер), None)
    if not item:
        return await i.response.send_message("Выберите сообщение из списка.", ephemeral=True)
    await i.response.defer()
    bot.cfg["scheduled"].remove(item)
    await bot.save()
    await i.followup.send(f"Сообщение №{номер} удалено.")


class ManyConfirm(discord.ui.View):
    def __init__(self, user_id, texts):
        super().__init__(timeout=120)
        self.user_id, self.texts = user_id, texts

    async def interaction_check(self, i):
        return i.user.id == self.user_id

    @discord.ui.button(label="Отправить", style=discord.ButtonStyle.danger)
    async def go(self, i, button):
        self.stop()  # защита от двойного нажатия
        await i.response.edit_message(content="Отправляю…", view=None)
        report = [await bot.send_text(g, t) for g, t in self.texts]
        await i.followup.send("\n".join(report))


@command("отправить_сообщения", "Сразу разослать сообщения из расписания, не дожидаясь времени")
@app_commands.describe(номер="Пусто — все сообщения")
@app_commands.autocomplete(номер=ac_msg)
async def send_msgs_cmd(i: discord.Interaction, номер: str = None):
    items = [m for m in bot.cfg["scheduled"] if not номер or str(m["id"]) == номер]
    pairs = [(g, m["text"]) for m in items for g in (m["guilds"] or bot.active())]
    if not pairs:
        return await i.response.send_message("Нет сообщений для отправки.", ephemeral=True)
    names = [f"№{m['id']}" for m in items]
    await i.response.send_message(
        f"Отправить сейчас сообщения {', '.join(names)}: всего отправок **{len(pairs)}** "
        f"на серверы ({len({g for g, _ in pairs})})?", view=ManyConfirm(i.user.id, pairs))


treasury.setup(bot, command, ac_guild, valid_guild, ac_channel, ac_role)
bot.run(TOKEN)
