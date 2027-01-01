import asyncio, io, json, os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import tasks

import panel
import newbies
import noroles
import roster
import sheetsync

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
    "panel": 0,    # id сообщения с панелью управления в канале управления
    "sync": sheetsync.default(),  # роли кураторов из таблицы: теги, правила по серверам, учёт выданного
    "newbies": newbies.default(),  # список новичков одного сервера и кик по выбору
    "roster": roster.default(),  # сообщение «Состав»: оформление, разделы и привязанные роли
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
        intents = discord.Intents.default()
        # Server Members Intent нужен для списка людей в «Составе». Должен быть включён и в
        # Discord Developer Portal. MEMBERS_INTENT=0 выключает его (тогда «Состав» не работает).
        intents.members = os.getenv("MEMBERS_INTENT", "1") != "0"
        # Message Content Intent нужен казне: бот читает скриншоты, которые игрок присылает в канал. Должен быть
        # включён и в Developer Portal. MESSAGE_CONTENT=0 выключает его (тогда «скриншоты в чат» не работают).
        intents.message_content = os.getenv("MESSAGE_CONTENT", "1") != "0"
        # участников в памяти не копим: «Состав» запрашивает список сам, раз в 5 минут
        super().__init__(intents=intents, member_cache_flags=discord.MemberCacheFlags.none())
        self.tree = Tree(self)
        self.cfg = json.loads(json.dumps(DEFAULTS))
        self.config_message = None
        self.lock = asyncio.Lock()

    async def setup_hook(self):
        if not os.getenv("BOT_NO_WEB"):  # вместе с сайтом порт занимает Node
            app = web.Application()
            app.router.add_get("/", lambda r: web.Response(text="OK"))
            runner = web.AppRunner(app)
            await runner.setup()
            await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", 10000))).start()
        await self.load()
        self.add_view(panel.PanelView())  # кнопки панели работают и после перезапуска
        self.add_view(newbies.NewbieView())  # меню под списками новичков тоже
        await self.tree.sync(guild=CONTROL)  # остаётся одна команда /панель, остальные удаляются
        try:
            await panel.ensure_panel()
        except Exception as ex:  # нет прав в канале управления — бот всё равно запустится
            print("panel error:", repr(ex))
        self.scheduler.start()
        self.results.start()
        self.broadcasts.start()
        self.roster_loop.start()
        self.sync_loop.start()
        self.newbies_loop.start()
        self.noroles_loop.start()

    # ---------- настройки хранятся файлом в канале Discord ----------
    async def stored(self):
        """Канал хранения и сообщение с config.json (или None)."""
        channel = await self.fetch_channel(STORAGE_CHANNEL_ID)
        # без лимита: сообщение не переезжает вниз, и над ним могут копиться другие
        async for m in channel.history(limit=None):
            if (m.author.id == self.user.id and m.attachments
                    and m.attachments[0].filename == "config.json"):
                return channel, m
        return channel, None

    async def load(self):
        # любая ошибка здесь остановит запуск, чтобы не затереть настройки пустыми
        _, self.config_message = await self.stored()
        if self.config_message:
            self.cfg.update(json.loads(await self.config_message.attachments[0].read()))

    async def save(self):
        async with self.lock:
            data = json.dumps(self.cfg, ensure_ascii=False, indent=2).encode()
            file = lambda: discord.File(io.BytesIO(data), "config.json")
            if self.config_message:
                try:
                    self.config_message = await self.config_message.edit(attachments=[file()])
                    return
                except discord.NotFound:
                    pass  # сообщение удалили руками
            channel = await self.fetch_channel(STORAGE_CHANNEL_ID)
            self.config_message = await channel.send(file=file())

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

    async def send_text(self, gid, item) -> str:
        guild = self.get_guild(int(gid))
        # на сервере управления канал и роль хранятся в самом сообщении
        e = item if int(gid) == CONTROL_GUILD_ID else self.cfg["guilds"].get(str(gid), {})
        text = item["text"]
        channel = guild and guild.get_channel(e.get("channel", 0))
        if not channel:
            return f"❌ `{gid}`: сервер или канал не настроен"
        roles = e.get("roles") or ([e["role"]] if e.get("role") else [])
        mention = " ".join(f"<@&{r}>" for r in roles)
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
                report = [await self.send_text(g, item) for g in (item["guilds"] or self.active())]
                control = await self.fetch_channel(CONTROL_CHANNEL_ID)
                await control.send(f"Сообщение №{item['id']}:\n" + "\n".join(report))
        except Exception as ex:
            print("broadcast error:", repr(ex))

    @broadcasts.before_loop
    async def before_broadcasts(self):
        await self.wait_until_ready()

    @tasks.loop(minutes=5)
    async def roster_loop(self):
        try:
            ok, text = await roster.refresh()
            if not ok and self.cfg["roster"]["channel"]:
                print("roster:", text)
        except Exception as ex:
            print("roster error:", repr(ex))

    @tasks.loop(minutes=3)
    async def sync_loop(self):
        if not self.cfg["sync"]["auto"]:
            return
        try:
            await sheetsync.tick()
        except Exception as ex:
            print("sync error:", repr(ex))

    @tasks.loop(seconds=30)
    async def newbies_loop(self):
        try:
            await newbies.tick()
        except Exception as ex:
            print("newbies error:", repr(ex))

    @tasks.loop(minutes=5)
    async def noroles_loop(self):
        try:
            await noroles.tick()
        except Exception as ex:
            print("noroles error:", repr(ex))

    @noroles_loop.before_loop
    async def before_noroles(self):
        await self.wait_until_ready()

    @newbies_loop.before_loop
    async def before_newbies(self):
        await self.wait_until_ready()

    @sync_loop.before_loop
    async def before_sync(self):
        await self.wait_until_ready()

    @roster_loop.before_loop
    async def before_roster(self):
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


@bot.tree.command(name="панель", description="Отправить панель управления заново (если сообщение пропало)", guild=CONTROL)
async def panel_cmd(i: discord.Interaction):
    if not allowed(i):
        return await i.response.send_message("Нет доступа.", ephemeral=True)
    await i.response.defer(ephemeral=True)
    await panel.ensure_panel(fresh=True)
    await i.followup.send("Панель отправлена.", ephemeral=True)


noroles.setup(bot, CONTROL_CHANNEL_ID)
panel.setup(bot, CONTROL_GUILD_ID, CONTROL_CHANNEL_ID, allowed)
bot.run(TOKEN)
