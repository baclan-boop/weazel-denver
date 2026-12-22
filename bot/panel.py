"""Панель управления ботом: бывшие слэш-команды — это кнопки, списки и формы.

Одно закреплённое сообщение с кнопками живёт в канале управления. Каждая кнопка
открывает приватное (видно только нажавшему) меню; итог действия, как и раньше
ответ команды, публикуется в канале управления.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord import ui

import newbies
import roster
import sheetsync
import treasury

bot = None
CONTROL_GUILD_ID = CONTROL_CHANNEL_ID = 0
allowed = None
NO_PING = discord.AllowedMentions.none()
DAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

PANEL_TEXT = (
    "## Панель управления\n"
    "**Опросы:** статус · предпросмотр · отправить · закрыть\n"
    "**Настройки:** сервер (канал, роль, вкл/выкл, текст, ветка, получатель, казна) · текст · расписание · получатель\n"
    "**Сообщения по расписанию:** новое · список · изменить · удалить · отправить\n"
    "**Казна:** настройки · панель · текст\n"
    "**Состав:** оформление · разделы · роли · канал\n"
    "**Новички:** серверы (ветка, роли) · расписание · отправить · кик по выбору\n"
    "**Роли кураторов:** теги из таблицы · роли по серверам · предпросмотр · автосинхронизация"
)


def setup(client, guild_id, channel_id, access):
    global bot, CONTROL_GUILD_ID, CONTROL_CHANNEL_ID, allowed
    bot, CONTROL_GUILD_ID, CONTROL_CHANNEL_ID, allowed = client, guild_id, channel_id, access
    treasury.setup(client)
    roster.setup(client, guild_id)
    sheetsync.setup(client, guild_id, channel_id)
    newbies.setup(client, guild_id, channel_id)


# ---------- общие мелочи ----------
def other_guilds():
    return [g for g in bot.guilds if g.id != CONTROL_GUILD_ID]


def find_guild(value):
    value = str(value)
    if value.isdigit() and int(value) != CONTROL_GUILD_ID:
        return bot.get_guild(int(value))
    return None


def parse_time(value):
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


async def say(i, text, **kw):
    """Публичное сообщение в канале управления (как раньше ответ команды)."""
    try:
        channel = i.channel or await bot.fetch_channel(CONTROL_CHANNEL_ID)
        await channel.send(text[:2000], allowed_mentions=NO_PING, **kw)
    except discord.HTTPException:
        await i.followup.send(text[:2000], ephemeral=True)


async def finish(i, text="Готово."):
    await i.edit_original_response(content=text, view=None)


async def report_error(i, error):
    print("panel error:", repr(error))
    text = f"❌ Ошибка: {error}"[:2000]
    try:
        if i.response.is_done():
            await i.followup.send(text, ephemeral=True)
        else:
            await i.response.send_message(text, ephemeral=True)
    except discord.HTTPException:
        pass


class BaseView(ui.View):
    async def on_error(self, i, error, item):
        await report_error(i, error)


class BaseModal(ui.Modal):
    async def on_error(self, i, error):
        await report_error(i, error)


# ---------- выбор из списка: страницы по 25, поиск по названию или ID ----------
class Picker(BaseView):
    def __init__(self, items, on_pick, title, back=None, allow_raw=False, placeholder="Выберите из списка"):
        super().__init__(timeout=900)
        self.items = [((str(label) or "—")[:100], str(value)) for label, value in items]
        self.shown = self.items
        self.on_pick, self.title, self.back = on_pick, title, back
        self.allow_raw, self.placeholder = allow_raw, placeholder
        self.page, self.query = 0, ""
        self.render()

    def pages(self):
        return max(1, -(-len(self.shown) // 25))

    def text(self):
        text = self.title
        if self.query:
            text += f"\nПоиск: «{self.query}»"
        if self.pages() > 1:
            text += f"\nСтраница {self.page + 1} из {self.pages()}"
        if not self.shown:
            text += "\nНичего не найдено."
        return text

    def render(self):
        self.clear_items()
        self.page = max(0, min(self.page, self.pages() - 1))
        chunk = self.shown[self.page * 25:(self.page + 1) * 25]
        if chunk:
            select = ui.Select(placeholder=self.placeholder, row=0,
                               options=[discord.SelectOption(label=l, value=v) for l, v in chunk])
            select.callback = self.chosen
            self.add_item(select)
        if self.pages() > 1:
            for emoji, step, off in (("◀️", -1, self.page == 0), ("▶️", 1, self.page >= self.pages() - 1)):
                button = ui.Button(emoji=emoji, row=1, disabled=off)
                button.callback = self.turner(step)
                self.add_item(button)
        if len(self.items) > 25 or self.allow_raw:
            button = ui.Button(label="Поиск / ID", emoji="🔍", row=1)
            button.callback = self.search
            self.add_item(button)
        if self.back:
            button = ui.Button(label="Назад", emoji="⬅️", row=1)
            button.callback = self.go_back
            self.add_item(button)

    def turner(self, step):
        async def turn(i):
            self.page += step
            self.render()
            await i.response.edit_message(content=self.text(), view=self)
        return turn

    async def chosen(self, i):
        await self.on_pick(i, i.data["values"][0])

    async def search(self, i):
        await i.response.send_modal(SearchModal(self))

    async def go_back(self, i):
        await self.back(i)


class SearchModal(BaseModal, title="Поиск"):
    def __init__(self, picker):
        super().__init__()
        self.picker = picker
        self.q = ui.TextInput(label="Название или ID", required=False, max_length=100)
        self.add_item(self.q)

    async def on_submit(self, i):
        p, q = self.picker, self.q.value.strip()
        if q.isdigit() and (p.allow_raw or any(v == q for _, v in p.items)):
            return await p.on_pick(i, q)
        p.shown = [it for it in p.items if q.lower() in it[0].lower() or q in it[1]] if q else p.items
        p.query, p.page = q, 0
        p.render()
        await i.response.edit_message(content=p.text(), view=p)


async def ask(i, title, items, on_pick, **kw):
    """Первое приватное меню после нажатия кнопки на панели."""
    picker = Picker(items, on_pick, title, **kw)
    await i.response.send_message(picker.text(), view=picker, ephemeral=True)


def guild_items(first=None):
    rows = [(g.name, g.id) for g in other_guilds()]
    return ([first] if first else []) + rows


# ---------- статус ----------
def status_line(g):
    e = bot.cfg["guilds"].get(str(g.id))
    if not e or not e["channel"]:
        return f"⚪ {g.name}: не настроен"
    role = g.get_role(e["role"])
    user = e.get("user") or bot.cfg["user"]
    return (f"{'🟢' if e['enabled'] else '🔴'} {g.name}: <#{e['channel']}>, "
            f"роль {role.name if role else 'нет'} (`{e['role']}`), "
            f"текст {'свой' if e['texts'] else 'общий'}, "
            f"ветка {'<#%s>' % e['thread'] if e.get('thread') else 'нет'}, "
            f"отмечать {'<@%s>' % user if user else 'никого'}")


async def show_status(i):
    lines = [f"**{DAYS[bot.cfg['weekday']].capitalize()} {bot.cfg['time']} ({bot.cfg['tz']}), "
             f"опрос {bot.cfg['hours']} ч.**"]
    lines += [status_line(g) for g in other_guilds() if g.id != CONTROL_GUILD_ID]
    await i.response.send_message("\n".join(lines)[:2000], allowed_mentions=NO_PING)


# ---------- предпросмотр / отправка / закрытие ----------
async def preview_start(i):
    await ask(i, "**Предпросмотр** — чей текст показать?", guild_items(("📄 Общий текст", "common")), preview_pick)


async def preview_pick(i, value):
    if value != "common" and not find_guild(value):
        return await i.response.edit_message(content="Выберите сервер из списка.", view=None)
    content, poll = bot.build(None if value == "common" else value)
    await i.response.edit_message(content="Предпросмотр отправлен в канал.", view=None)
    try:
        await i.channel.send(content or "(пусто)", poll=poll, allowed_mentions=NO_PING)
    except discord.HTTPException as ex:
        await i.followup.send(f"Не удалось показать предпросмотр: {ex.text}", ephemeral=True)


class Confirm(BaseView):
    """Подтверждение рассылки: work() делает отправку и возвращает строки отчёта."""

    def __init__(self, work):
        super().__init__(timeout=120)
        self.work = work

    @ui.button(label="Отправить", style=discord.ButtonStyle.danger)
    async def go(self, i, button):
        self.stop()  # защита от двойного нажатия
        await i.response.edit_message(content="Отправляю…", view=None)
        report = await self.work()
        await say(i, "\n".join(report))
        await finish(i)

    @ui.button(label="Отмена", style=discord.ButtonStyle.secondary)
    async def cancel(self, i, button):
        self.stop()
        await i.response.edit_message(content="Отменено.", view=None)


async def send_start(i):
    await ask(i, "**Отправить опрос сейчас** — куда?", guild_items(("📤 Во все включённые", "all")), send_pick)


async def send_pick(i, value):
    targets = bot.active() if value == "all" else [value]
    if not targets:
        return await i.response.edit_message(content="Нет настроенных серверов.", view=None)
    names = ", ".join(bot.get_guild(int(g)).name for g in targets if bot.get_guild(int(g)))

    async def work():
        return [await bot.deliver(g) for g in targets]

    await i.response.edit_message(content=f"Отправить сейчас в: {names}?", view=Confirm(work))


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


async def close_start(i):
    await ask(i, "**Досрочно завершить голосование** — где?",
              guild_items(("🛑 Во всех настроенных", "all")), close_pick)


async def close_pick(i, value):
    await i.response.edit_message(content="Закрываю…", view=None)
    targets = [g for g, e in bot.cfg["guilds"].items() if e["channel"]] if value == "all" else [value]
    report = [await close_polls(g) for g in targets]
    await bot.save()
    await say(i, "\n".join(report) or "Нет настроенных серверов.")
    await finish(i)


# ---------- настройки сервера ----------
def server_text(g):
    return f"**Настройки сервера**\n{status_line(g)}"


async def show_server(i, g):
    await i.response.edit_message(content=server_text(g), view=ServerMenu(g))


async def refresh_server(i, g):
    """Вернуть меню сервера после действия (когда ответ уже отложен)."""
    await i.edit_original_response(content=server_text(g), view=ServerMenu(g))


async def server_start(i):
    await ask(i, "**Настройки сервера** — выберите сервер:", guild_items(), server_pick)


async def server_pick(i, value):
    g = find_guild(value)
    if not g:
        return await i.response.edit_message(content="Выберите сервер из списка.", view=None)
    await show_server(i, g)


class ServerMenu(BaseView):
    def __init__(self, g):
        super().__init__(timeout=900)
        self.g = g
        enabled = bot.cfg["guilds"].get(str(g.id), {}).get("enabled", True)
        self.b_toggle.label = "Выключить рассылку" if enabled else "Включить рассылку"
        self.b_toggle.emoji = "🔴" if enabled else "🟢"

    @ui.button(label="Канал", emoji="📍", row=0)
    async def b_channel(self, i, button):
        g = self.g

        async def picked(i, value):
            ch = g.get_channel(int(value))
            if not isinstance(ch, discord.TextChannel):
                return await i.response.edit_message(content="Такого текстового канала на сервере нет.",
                                                     view=ServerMenu(g))
            await i.response.defer()
            e = bot.entry(g.id)
            e["channel"] = ch.id
            await bot.save()
            await refresh_server(i, g)
            await say(i, f"Сохранено **{g.name}**: канал <#{e['channel']}>, роль `{e['role']}`")

        picker = Picker([(f"#{c.name}", c.id) for c in g.text_channels], picked,
                        f"**{g.name}** — канал для рассылки:", back=lambda i: show_server(i, g))
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Роль", emoji="🏷️", row=0)
    async def b_role(self, i, button):
        g = self.g

        async def picked(i, value):
            if value != "0" and not g.get_role(int(value)):
                return await i.response.edit_message(content="Такой роли на сервере нет.", view=ServerMenu(g))
            await i.response.defer()
            e = bot.entry(g.id)
            e["role"] = int(value)
            await bot.save()
            await refresh_server(i, g)
            await say(i, f"Сохранено **{g.name}**: канал <#{e['channel']}>, роль `{e['role']}`")

        picker = Picker([("без упоминания", 0)] + [(r.name, r.id) for r in g.roles[1:]], picked,
                        f"**{g.name}** — роль для пинга:", back=lambda i: show_server(i, g))
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Включить рассылку", row=0)
    async def b_toggle(self, i, button):
        g = self.g
        await i.response.defer()
        e = bot.entry(g.id)
        e["enabled"] = not e["enabled"]
        await bot.save()
        await refresh_server(i, g)
        await say(i, f"{g.name}: {'включено' if e['enabled'] else 'выключено'}")

    @ui.button(label="Свой текст", emoji="✏️", row=1)
    async def b_text(self, i, button):
        g = self.g
        await i.response.send_modal(TextModal(str(g.id), lambda i: refresh_server(i, g)))

    @ui.button(label="Вернуть общий текст", emoji="↩️", row=1)
    async def b_reset(self, i, button):
        g = self.g
        await i.response.defer()
        bot.entry(g.id)["texts"] = None
        await bot.save()
        await refresh_server(i, g)
        await say(i, f"{g.name}: теперь используется общий текст")

    @ui.button(label="Ветка результатов", emoji="🧵", row=2)
    async def b_thread(self, i, button):
        g = self.g

        async def picked(i, value):
            try:
                thread = await bot.fetch_channel(int(value))
            except (ValueError, discord.HTTPException):
                thread = None
            if not isinstance(thread, discord.Thread) or thread.guild.id != CONTROL_GUILD_ID:
                return await i.response.edit_message(
                    content="Ветка не найдена на этом сервере или у бота нет доступа.", view=ServerMenu(g))
            await i.response.defer()
            bot.entry(g.id)["thread"] = thread.id
            await bot.save()
            await refresh_server(i, g)
            await say(i, f"{g.name}: результаты будут приходить в <#{thread.id}>")

        items = [(f"{t.parent.name if t.parent else '?'} / {t.name}", t.id) for t in i.guild.threads]
        picker = Picker(items, picked, f"**{g.name}** — ветка 6-го сервера для результатов (или введите ID через поиск):",
                        back=lambda i: show_server(i, g), allow_raw=True)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Кого отмечать", emoji="👤", row=2)
    async def b_user(self, i, button):
        g = self.g
        await i.response.send_modal(UserModal(str(g.id), lambda i: refresh_server(i, g)))

    @ui.button(label="Казна", emoji="💰", row=2)
    async def b_treasury(self, i, button):
        g = self.g
        await show_treasury(i, g, back=lambda i: show_server(i, g))


class TextModal(BaseModal, title="Текст рассылки"):
    def __init__(self, gid, after):
        super().__init__()
        self.gid, self.after = gid, after  # gid=None — общий текст
        e = bot.cfg["guilds"].get(gid, {}) if gid else {}
        t = e.get("texts") or bot.cfg["texts"]
        fields = [("message", "Сообщение ({роль} = пинг)", 1900, discord.TextStyle.paragraph),
                  ("question", "Вопрос голосования", 300, discord.TextStyle.short),
                  ("yes", "Вариант ✅", 55, discord.TextStyle.short),
                  ("no", "Вариант ❌", 55, discord.TextStyle.short)]
        self.inputs = {}
        for key, label, size, style in fields:
            self.inputs[key] = ui.TextInput(label=label, default=t[key], max_length=size, style=style)
            self.add_item(self.inputs[key])

    async def on_submit(self, i):
        await i.response.defer()
        values = {k: v.value for k, v in self.inputs.items()}
        if self.gid:
            bot.entry(self.gid)["texts"] = values
        else:
            bot.cfg["texts"] = values
        await bot.save()
        await self.after(i)
        await say(i, "Текст сохранён. Проверьте кнопкой «Предпросмотр».")


async def text_start(i):
    await ask(i, "**Изменить текст** — чей?", guild_items(("📄 Общий текст", "common")), text_pick)


async def text_pick(i, value):
    if value != "common" and not find_guild(value):
        return await i.response.edit_message(content="Выберите сервер из списка.", view=None)
    await i.response.send_modal(TextModal(None if value == "common" else value, finish))


class UserModal(BaseModal, title="Кого отмечать в результатах"):
    def __init__(self, scope, after):
        super().__init__()
        self.scope, self.after = scope, after  # scope=None — для всех серверов
        current = (bot.cfg["guilds"].get(scope, {}).get("user") if scope else bot.cfg["user"]) or 0
        self.uid = ui.TextInput(label="ID пользователя (0 — убрать отметку)", default=str(current), max_length=25)
        self.add_item(self.uid)

    async def on_submit(self, i):
        value = self.uid.value.strip()
        if not value.isdigit():
            return await i.response.send_message("ID должен состоять из цифр.", ephemeral=True)
        await i.response.defer()
        if self.scope:
            bot.entry(self.scope)["user"] = int(value)
        else:
            bot.cfg["user"] = int(value)
        await bot.save()
        await self.after(i)
        await say(i, f"Сохранено: <@{value}>" if int(value) else "Отметка убрана")


async def user_start(i):
    await ask(i, "**Кого отмечать в результатах** — для какого сервера?",
              guild_items(("🌐 Для всех серверов", "all")), user_pick)


async def user_pick(i, value):
    if value != "all" and not find_guild(value):
        return await i.response.edit_message(content="Выберите сервер из списка.", view=None)
    await i.response.send_modal(UserModal(None if value == "all" else value, finish))


# ---------- расписание опроса ----------
def schedule_result():
    return (f"{DAYS[bot.cfg['weekday']].capitalize()} {bot.cfg['time']} ({bot.cfg['tz']}), "
            f"опрос {bot.cfg['hours']} ч.")


def schedule_text():
    return f"**Расписание опроса**\nСейчас: {schedule_result()}\nДень — списком, остальное — кнопкой."


class ScheduleView(BaseView):
    def __init__(self):
        super().__init__(timeout=900)
        select = ui.Select(placeholder="День недели голосования", row=0, options=[
            discord.SelectOption(label=d.capitalize(), value=str(n), default=n == bot.cfg["weekday"])
            for n, d in enumerate(DAYS)])
        select.callback = self.day
        self.add_item(select)

    async def day(self, i):
        await i.response.defer()
        bot.cfg["weekday"] = int(i.data["values"][0])
        await bot.save()
        await i.edit_original_response(content=schedule_text(), view=ScheduleView())
        await say(i, schedule_result())

    @ui.button(label="Время, часовой пояс, длительность", emoji="⏰", row=1)
    async def b_edit(self, i, button):
        await i.response.send_modal(ScheduleModal())


class ScheduleModal(BaseModal, title="Расписание опроса"):
    def __init__(self):
        super().__init__()
        self.t = ui.TextInput(label="Время отправки (ЧЧ:ММ)", default=bot.cfg["time"], max_length=5)
        self.tz = ui.TextInput(label="Часовой пояс (например Europe/Moscow)", default=bot.cfg["tz"], max_length=64)
        self.h = ui.TextInput(label="Длительность опроса, часов (1–768)", default=str(bot.cfg["hours"]),
                              max_length=3)
        for item in (self.t, self.tz, self.h):
            self.add_item(item)

    async def on_submit(self, i):
        try:
            time = datetime.strptime(self.t.value.strip(), "%H:%M").strftime("%H:%M")
            tz = self.tz.value.strip()
            ZoneInfo(tz)
        except Exception:
            return await i.response.send_message("Неверное время или часовой пояс.", ephemeral=True)
        hours = self.h.value.strip()
        if not (hours.isdigit() and 1 <= int(hours) <= 768):
            return await i.response.send_message("Часы опроса — число от 1 до 768.", ephemeral=True)
        await i.response.defer()
        bot.cfg.update(time=time, tz=tz, hours=int(hours))
        await bot.save()
        await i.edit_original_response(content=schedule_text(), view=ScheduleView())
        await say(i, schedule_result())


async def schedule_start(i):
    await i.response.send_message(schedule_text(), view=ScheduleView(), ephemeral=True)


# ---------- сообщения по расписанию ----------
def msg_items():
    return [(f"№{m['id']} {DAYS[m['day']]} {m['time']}: {m['text'][:40]}", m["id"]) for m in bot.cfg["scheduled"]]


def find_msg(value):
    return next((m for m in bot.cfg["scheduled"] if str(m["id"]) == str(value)), None)


class MsgForm(BaseView):
    """День и сервер выбираются списками, время и текст — формой."""

    def __init__(self, item, new):
        super().__init__(timeout=900)
        self.orig, self.new = item, new
        self.day = item["day"]
        self.server = item["guilds"][0] if item["guilds"] else "all"
        self.channel = item.get("channel", 0)
        self.roles = item.get("roles") or ([item["role"]] if item.get("role") else [])
        self.render()

    def is_control(self):
        return self.server == str(CONTROL_GUILD_ID)

    def header(self):
        hint = "\nДля этого сервера выберите канал; роли для {роль} — по желанию, можно несколько." if self.is_control() else ""
        if self.is_control() and self.roles:
            hint += "\nРоли: " + " ".join(f"<@&{r}>" for r in self.roles)
        return self.base_header() + hint

    def base_header(self):
        if self.new:
            return (f"**Новое сообщение по расписанию**\nВыберите день и сервер, затем нажмите «Время и текст». "
                    f"Часовой пояс: {bot.cfg['tz']}")
        it = self.orig
        return (f"**Сообщение №{it['id']}**\nСейчас: {DAYS[it['day']]} {it['time']} ({bot.cfg['tz']}). "
                f"Выберите день и нажмите «Время и текст».")

    def render(self):
        self.clear_items()
        day = ui.Select(placeholder="День недели", row=0, options=[
            discord.SelectOption(label=d.capitalize(), value=str(n), default=n == self.day)
            for n, d in enumerate(DAYS)])
        day.callback = self.pick_day
        self.add_item(day)
        if self.new:
            options = [("Все включённые серверы", "all")] + [(g.name, str(g.id)) for g in other_guilds()][:23]
            control = bot.get_guild(CONTROL_GUILD_ID)
            if control:
                options.append((control.name, str(control.id)))
            server = ui.Select(placeholder="Сервер", row=1, options=[
                discord.SelectOption(label=l[:100], value=v, default=v == self.server) for l, v in options])
            server.callback = self.pick_server
            self.add_item(server)
        if self.is_control():
            channel = ui.ChannelSelect(
                placeholder="Канал", row=2,
                channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                default_values=[discord.Object(id=self.channel)] if self.channel else [])
            channel.callback = self.pick_channel
            self.add_item(channel)
            label = f"Роли для пинга: {len(self.roles)}" if self.roles else "Роли для пинга"
            role = ui.Button(label=label, emoji="🏷️", row=3)
            role.callback = self.pick_roles
            self.add_item(role)
        button = ui.Button(label="Время и текст", emoji="📝", style=discord.ButtonStyle.primary, row=4)
        button.callback = self.fill
        self.add_item(button)

    async def pick_day(self, i):
        self.day = int(i.data["values"][0])
        self.render()
        await i.response.edit_message(content=self.header(), view=self)

    async def pick_server(self, i):
        self.server = i.data["values"][0]
        self.render()
        await i.response.edit_message(content=self.header(), view=self)

    async def pick_channel(self, i):
        self.channel = int(i.data["values"][0])
        self.render()
        await i.response.edit_message(content=self.header(), view=self)

    async def pick_roles(self, i):
        guild = bot.get_guild(CONTROL_GUILD_ID)

        async def show_form(i):
            self.render()
            await i.response.edit_message(content=self.header(), view=self)

        async def done(i, selected):
            self.roles = [int(x) for x in selected]
            await show_form(i)

        picker = MultiPicker([(r.name, r.id) for r in reversed(guild.roles[1:])], self.roles,
                             "**Роли для пинга** — отметьте и нажмите «Готово»:", done, back=show_form)
        await i.response.edit_message(content=picker.text(), view=picker)

    async def fill(self, i):
        if self.day is None:
            return await i.response.send_message("Сначала выберите день недели.", ephemeral=True)
        if self.is_control() and not self.channel:
            return await i.response.send_message("Сначала выберите канал.", ephemeral=True)
        await i.response.send_modal(MsgModal(self))


class MsgModal(BaseModal, title="Сообщение по расписанию"):
    def __init__(self, form):
        super().__init__()
        self.form = form
        item = form.orig
        self.time = ui.TextInput(label="Время (ЧЧ:ММ)", default=item["time"] or None, max_length=5,
                                 placeholder="18:30")
        self.text = ui.TextInput(label="Текст ({роль} = пинг роли)", default=item["text"] or None,
                                 style=discord.TextStyle.paragraph, max_length=1900)
        self.add_item(self.time)
        self.add_item(self.text)

    async def on_submit(self, i):
        f = self.form
        t = parse_time(self.time.value.strip())
        if not t:
            return await i.response.send_message("Время нужно в формате ЧЧ:ММ, например 18:30.", ephemeral=True)
        if f.server != "all" and not f.is_control() and not find_guild(f.server):
            return await i.response.send_message("Выберите сервер из списка.", ephemeral=True)
        await i.response.defer()
        if f.new:
            item = {"id": bot.cfg["next_id"], "text": self.text.value, "day": f.day, "time": t,
                    "guilds": [] if f.server == "all" else [f.server], "last": ""}
            bot.cfg["next_id"] += 1
            bot.cfg["scheduled"].append(item)
        else:
            item = f.orig
            item.update(day=f.day, time=t, text=self.text.value, last="")
        if f.is_control():
            item.update(channel=f.channel, roles=f.roles)
            item.pop("role", None)
        await bot.save()
        await finish(i)
        await say(i, f"Сообщение №{item['id']}: {DAYS[item['day']]} {item['time']} ({bot.cfg['tz']}), "
                     f"{'выбранный сервер' if item['guilds'] else 'все серверы'}")


async def newmsg_start(i):
    form = MsgForm({"id": 0, "text": "", "day": None, "time": "", "guilds": [], "last": ""}, True)
    await i.response.send_message(form.header(), view=form, ephemeral=True)


async def list_msgs(i):
    rows = [f"**№{m['id']}** {DAYS[m['day']]} {m['time']} → "
            f"{'все' if not m['guilds'] else bot.get_guild(int(m['guilds'][0])) or 'сервер'}"
            f"{' <#%s>' % m['channel'] if m.get('channel') else ''}: {m['text'][:60]}"
            for m in bot.cfg["scheduled"]]
    await i.response.send_message(("\n".join(rows) or "Сообщений нет.")[:2000], allowed_mentions=NO_PING)


async def edit_start(i):
    if not bot.cfg["scheduled"]:
        return await i.response.send_message("Сообщений нет.", ephemeral=True)

    async def picked(i, value):
        item = find_msg(value)
        if not item:
            return await i.response.edit_message(content="Выберите сообщение из списка.", view=None)
        form = MsgForm(item, False)
        await i.response.edit_message(content=form.header(), view=form)

    await ask(i, "**Изменить сообщение** — какое?", msg_items(), picked)


async def delete_start(i):
    if not bot.cfg["scheduled"]:
        return await i.response.send_message("Сообщений нет.", ephemeral=True)

    async def picked(i, value):
        item = find_msg(value)
        if not item:
            return await i.response.edit_message(content="Выберите сообщение из списка.", view=None)
        await i.response.defer()
        bot.cfg["scheduled"].remove(item)
        await bot.save()
        await finish(i)
        await say(i, f"Сообщение №{value} удалено.")

    await ask(i, "**Удалить сообщение** — какое?", msg_items(), picked)


async def sendmsgs_start(i):
    if not bot.cfg["scheduled"]:
        return await i.response.send_message("Нет сообщений для отправки.", ephemeral=True)

    async def picked(i, value):
        items = [m for m in bot.cfg["scheduled"] if value == "all" or str(m["id"]) == value]
        pairs = [(g, m) for m in items for g in (m["guilds"] or bot.active())]
        if not pairs:
            return await i.response.edit_message(content="Нет сообщений для отправки.", view=None)
        names = [f"№{m['id']}" for m in items]

        async def work():
            return [await bot.send_text(g, m) for g, m in pairs]

        await i.response.edit_message(
            content=f"Отправить сейчас сообщения {', '.join(names)}: всего отправок **{len(pairs)}** "
                    f"на серверы ({len({g for g, _ in pairs})})?", view=Confirm(work))

    await ask(i, "**Отправить сообщения сразу** — какие?", [("📤 Все сообщения", "all")] + msg_items(), picked)


# ---------- казна ----------
def treasury_text(g):
    return "**Казна**\n" + treasury.summary(g)


async def show_treasury(i, g, back=None):
    await i.response.edit_message(content=treasury_text(g), view=TreasuryMenu(g, back))


class TreasuryMenu(BaseView):
    def __init__(self, g, back=None):
        super().__init__(timeout=900)
        self.g, self.back = g, back
        if back:
            button = ui.Button(label="К серверу", emoji="⬅️", row=3)
            button.callback = back
            self.add_item(button)

    async def show(self, i):
        await show_treasury(i, self.g, self.back)

    async def pick_channel(self, i, key, title):
        g = self.g

        async def picked(i, value):
            ch = g.get_channel(int(value))
            if not isinstance(ch, discord.TextChannel):
                return await i.response.edit_message(content="Такого канала на сервере нет.",
                                                     view=TreasuryMenu(g, self.back))
            await i.response.defer()
            await treasury.apply(g, {key: ch.id})
            await i.edit_original_response(content=treasury_text(g), view=TreasuryMenu(g, self.back))
            await say(i, treasury.summary(g))

        picker = Picker([(f"#{c.name}", c.id) for c in g.text_channels], picked, f"**{g.name}** — {title}:",
                        back=self.show)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Название", emoji="🏷️", row=0)
    async def b_name(self, i, button):
        await i.response.send_modal(NameModal(self))

    @ui.button(label="Канал панели", emoji="📌", row=0)
    async def b_panel(self, i, button):
        await self.pick_channel(i, "panel", "канал с кнопками")

    @ui.button(label="Канал отчётов", emoji="📥", row=1)
    async def b_reports(self, i, button):
        await self.pick_channel(i, "reports", "канал отчётов")

    @ui.button(label="Канал отказов", emoji="🚫", row=1)
    async def b_rejects(self, i, button):
        await self.pick_channel(i, "rejects", "канал отклонений")

    @ui.button(label="Роль проверяющих", emoji="🛡️", row=1)
    async def b_role(self, i, button):
        g = self.g

        async def picked(i, value):
            if not g.get_role(int(value)):
                return await i.response.edit_message(content="Такой роли на сервере нет.",
                                                     view=TreasuryMenu(g, self.back))
            await i.response.defer()
            await treasury.apply(g, {"role": int(value)})
            await i.edit_original_response(content=treasury_text(g), view=TreasuryMenu(g, self.back))
            await say(i, treasury.summary(g))

        picker = Picker([(r.name, r.id) for r in g.roles[1:]], picked, f"**{g.name}** — роль проверяющих:",
                        back=self.show)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Отправить / обновить панель", emoji="📤", style=discord.ButtonStyle.primary, row=2)
    async def b_publish(self, i, button):
        await i.response.defer()
        ok, text = await treasury.publish(self.g)
        if ok:
            await say(i, text)
        else:
            await i.followup.send(text, ephemeral=True)


class NameModal(BaseModal, title="Название фракции"):
    def __init__(self, menu):
        super().__init__()
        self.menu = menu
        self.name = ui.TextInput(label="Название фракции в заголовке", max_length=80,
                                 default=treasury.conf(menu.g.id)["name"] or None)
        self.add_item(self.name)

    async def on_submit(self, i):
        g, name = self.menu.g, self.name.value.strip()
        if not name:
            return await i.response.send_message("Название не может быть пустым.", ephemeral=True)
        await i.response.defer()
        await treasury.apply(g, {"name": name})
        await i.edit_original_response(content=treasury_text(g), view=TreasuryMenu(g, self.menu.back))
        await say(i, treasury.summary(g))


async def treasury_start(i):
    await ask(i, "**Настройки казны** — выберите сервер:", guild_items(), treasury_pick)


async def treasury_pick(i, value):
    g = find_guild(value)
    if not g:
        return await i.response.edit_message(content="Выберите сервер из списка.", view=None)
    await show_treasury(i, g)


async def treasury_panel_start(i):
    await ask(i, "**Панель казны** — на каком сервере отправить или обновить?", guild_items(), treasury_panel_pick)


async def treasury_panel_pick(i, value):
    g = find_guild(value)
    if not g:
        return await i.response.edit_message(content="Выберите сервер из списка.", view=None)
    await i.response.edit_message(content="Отправляю…", view=None)
    ok, text = await treasury.publish(g)
    await finish(i, "Готово." if ok else text)
    if ok:
        await say(i, text)


# ---------- состав ----------
def rcfg():
    return bot.cfg["roster"]


def find_section(sid):
    return next((s for s in rcfg()["sections"] if str(s["id"]) == str(sid)), None)


def roles_text(s):
    return ", ".join(f"<@&{x}>" for x in s["roles"]) or "не привязаны"


def roster_text():
    r = rcfg()
    lines = ["**Состав**",
             f"Заголовок: {r['title'] or '—'}",
             f"Описание: {r['description'][:100] or '—'}",
             f"Подвал: {r['footer'] or '—'} · дата и время обновления",
             f"Цвет: `#{r['color']:06X}` · Канал: {'<#%s>' % r['channel'] if r['channel'] else 'не выбран'}",
             "", "**Разделы** — выберите в списке, чтобы настроить:"]
    for n, s in enumerate(r["sections"], 1):
        lines.append(f"{n}. **{s['name']}**{' (в ряд)' if s['inline'] else ''} — {roles_text(s)}")
    return "\n".join(lines)[:2000]


def section_text(s):
    sections = rcfg()["sections"]
    n = sections.index(s) + 1 if s in sections else "?"
    return (f"**Раздел {n}: {s['name']}**\nРоли: {roles_text(s)}\n"
            f"Текст над списком: {s['text'] or '—'}\n"
            f"Показ: {'в ряд с соседними' if s['inline'] else 'отдельной строкой'}\n\n"
            f"Люди с привязанными ролями выводятся в разделе списком.")[:2000]


async def push():
    """Обновить сообщение состава после изменения настроек (ошибки только в лог)."""
    try:
        ok, text = await roster.refresh(force=True)
        if not ok:
            print("roster:", text)
    except Exception as ex:
        print("roster error:", repr(ex))


async def roster_start(i):
    await i.response.send_message(roster_text(), view=RosterMenu(), ephemeral=True)


async def show_roster(i):
    await i.response.edit_message(content=roster_text(), view=RosterMenu())


class MultiPicker(BaseView):
    """Выбор нескольких пунктов со страницами по 25. Выбор не теряется при смене страницы."""

    def __init__(self, items, selected, title, on_done, back=None):
        super().__init__(timeout=900)
        self.items = [((str(l) or "—")[:100], str(v)) for l, v in items]
        self.names = {v: l for l, v in self.items}
        self.selected = {str(x) for x in selected} & set(self.names)
        self.shown, self.title, self.on_done, self.back = self.items, title, on_done, back
        self.page, self.query = 0, ""
        self.render()

    def pages(self):
        return max(1, -(-len(self.shown) // 25))

    def chunk(self):
        self.page = max(0, min(self.page, self.pages() - 1))
        return self.shown[self.page * 25:(self.page + 1) * 25]

    def text(self):
        text = f"{self.title}\nВыбрано: {len(self.selected)}"
        if self.selected:
            text += " — " + ", ".join(sorted((self.names[v] for v in self.selected), key=str.lower))
        if self.query:
            text += f"\nПоиск: «{self.query}»"
        if self.pages() > 1:
            text += f"\nСтраница {self.page + 1} из {self.pages()}"
        if not self.shown:
            text += "\nНичего не найдено."
        return text[:2000]

    def render(self):
        self.clear_items()
        chunk = self.chunk()
        if chunk:
            select = ui.Select(placeholder="Отметьте нужное на этой странице", row=0, min_values=0,
                               max_values=len(chunk), options=[
                                   discord.SelectOption(label=l, value=v, default=v in self.selected)
                                   for l, v in chunk])
            select.callback = self.chosen
            self.add_item(select)
        if self.pages() > 1:
            for emoji, step, off in (("◀️", -1, self.page == 0), ("▶️", 1, self.page >= self.pages() - 1)):
                button = ui.Button(emoji=emoji, row=1, disabled=off)
                button.callback = self.turner(step)
                self.add_item(button)
        if len(self.items) > 25:
            button = ui.Button(label="Поиск", emoji="🔍", row=1)
            button.callback = self.search
            self.add_item(button)
        done = ui.Button(label="Готово", emoji="✅", style=discord.ButtonStyle.success, row=2)
        done.callback = self.finish_pick
        self.add_item(done)
        clear = ui.Button(label="Сбросить всё", emoji="🧹", row=2)
        clear.callback = self.clear_all
        self.add_item(clear)
        if self.back:
            button = ui.Button(label="Назад", emoji="⬅️", row=2)
            button.callback = self.go_back
            self.add_item(button)

    def turner(self, step):
        async def turn(i):
            self.page += step
            self.render()
            await i.response.edit_message(content=self.text(), view=self)
        return turn

    async def chosen(self, i):
        page = {v for _, v in self.chunk()}
        self.selected = (self.selected - page) | set(i.data["values"])
        self.render()
        await i.response.edit_message(content=self.text(), view=self)

    async def clear_all(self, i):
        self.selected.clear()
        self.render()
        await i.response.edit_message(content=self.text(), view=self)

    async def search(self, i):
        await i.response.send_modal(FilterModal(self))

    async def finish_pick(self, i):
        await self.on_done(i, sorted(self.selected))

    async def go_back(self, i):
        await self.back(i)


class FilterModal(BaseModal, title="Поиск"):
    def __init__(self, view):
        super().__init__()
        self.view = view
        self.q = ui.TextInput(label="Часть названия", required=False, max_length=100)
        self.add_item(self.q)

    async def on_submit(self, i):
        v, q = self.view, self.q.value.strip()
        v.shown = [it for it in v.items if q.lower() in it[0].lower() or q in it[1]] if q else v.items
        v.query, v.page = q, 0
        v.render()
        await i.response.edit_message(content=v.text(), view=v)


class RosterMenu(BaseView):
    def __init__(self):
        super().__init__(timeout=900)
        sections = rcfg()["sections"]
        if sections:
            select = ui.Select(placeholder="Настроить раздел…", row=0, options=[
                discord.SelectOption(label=f"{n}. {s['name']}"[:100], value=str(s["id"]))
                for n, s in enumerate(sections[:25], 1)])
            select.callback = self.pick
            self.add_item(select)

    async def pick(self, i):
        s = find_section(i.data["values"][0])
        if not s:
            return await show_roster(i)
        await i.response.edit_message(content=section_text(s), view=SectionMenu(s))

    @ui.button(label="Оформление", emoji="✏️", row=1)
    async def b_design(self, i, button):
        await i.response.send_modal(DesignModal())

    @ui.button(label="Канал", emoji="📍", row=1)
    async def b_channel(self, i, button):
        guild = bot.get_guild(CONTROL_GUILD_ID)

        async def picked(i, value):
            ch = guild.get_channel(int(value))
            if not isinstance(ch, discord.TextChannel):
                return await i.response.edit_message(content="Такого текстового канала нет.", view=RosterMenu())
            await i.response.defer()
            r = rcfg()
            if r["message"] and r["channel"]:  # старое сообщение из прежнего канала убираем
                try:
                    await bot.get_channel(r["channel"]).get_partial_message(r["message"]).delete()
                except (discord.HTTPException, AttributeError):
                    pass
            r["channel"], r["message"] = ch.id, 0
            await bot.save()
            ok, text = await roster.refresh(force=True)
            await i.edit_original_response(content=f"{roster_text()}\n\n{'✅' if ok else '❌'} {text}",
                                           view=RosterMenu())

        picker = Picker([(f"#{c.name}", c.id) for c in guild.text_channels], picked,
                        "**Состав** — канал для сообщения (на контрольном сервере):", back=show_roster)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Раздел", emoji="➕", row=1)
    async def b_add(self, i, button):
        if len(rcfg()["sections"]) >= 25:
            return await i.response.send_message("Разделов не может быть больше 25.", ephemeral=True)
        await i.response.send_modal(SectionModal(None))

    @ui.button(label="Обновить сейчас", emoji="🔄", style=discord.ButtonStyle.primary, row=1)
    async def b_refresh(self, i, button):
        await i.response.defer()
        ok, text = await roster.refresh(force=True)
        await i.edit_original_response(content=f"{roster_text()}\n\n{'✅' if ok else '❌'} {text}",
                                       view=RosterMenu())


class DesignModal(BaseModal, title="Оформление состава"):
    def __init__(self):
        super().__init__()
        r = rcfg()
        self.heading = ui.TextInput(label="Заголовок (шапка)", default=r["title"] or None, max_length=256)
        self.desc = ui.TextInput(label="Описание под заголовком (можно ссылку)", default=r["description"] or None,
                                 required=False, style=discord.TextStyle.paragraph, max_length=1000)
        self.footer = ui.TextInput(label="Подвал (дата и время добавляются сами)", default=r["footer"] or None,
                                   required=False, max_length=100)
        self.color = ui.TextInput(label="Цвет полоски, HEX (например 5E35B1)", default=f"{r['color']:06X}",
                                  max_length=7)
        for item in (self.heading, self.desc, self.footer, self.color):
            self.add_item(item)

    async def on_submit(self, i):
        code = self.color.value.strip().lstrip("#")
        try:
            if len(code) != 6:
                raise ValueError
            color = int(code, 16)
        except ValueError:
            return await i.response.send_message("Цвет — 6 символов 0–9 и A–F, например 5E35B1.", ephemeral=True)
        await i.response.defer()
        r = rcfg()
        r.update(title=self.heading.value.strip(), description=self.desc.value.strip(),
                 footer=self.footer.value.strip(), color=color)
        await bot.save()
        await i.edit_original_response(content=roster_text(), view=RosterMenu())
        await push()


class SectionModal(BaseModal, title="Раздел состава"):
    def __init__(self, section):
        super().__init__()
        self.section = section  # None — новый раздел
        self.title_in = ui.TextInput(label="Название раздела", default=section["name"] if section else None,
                                     max_length=100)
        self.extra = ui.TextInput(label="Текст над списком людей (необязательно)",
                                  default=(section["text"] or None) if section else None, required=False,
                                  style=discord.TextStyle.paragraph, max_length=300)
        self.add_item(self.title_in)
        self.add_item(self.extra)

    async def on_submit(self, i):
        name = self.title_in.value.strip()
        if not name:
            return await i.response.send_message("Название не может быть пустым.", ephemeral=True)
        await i.response.defer()
        r = rcfg()
        if self.section is None:
            s = {"id": r["next_id"], "name": name, "roles": [], "text": self.extra.value.strip(), "inline": False}
            r["next_id"] += 1
            r["sections"].append(s)
        else:
            s = self.section
            s["name"], s["text"] = name, self.extra.value.strip()
        await bot.save()
        await i.edit_original_response(content=section_text(s), view=SectionMenu(s))
        await push()


class SectionMenu(BaseView):
    def __init__(self, s):
        super().__init__(timeout=900)
        self.s = s
        self.b_inline.label = "Показывать отдельной строкой" if s["inline"] else "Показывать в ряд"

    async def apply(self, i):
        """После изменения: сохранить, вернуть меню раздела и обновить сообщение состава."""
        await bot.save()
        await i.edit_original_response(content=section_text(self.s), view=SectionMenu(self.s))
        await push()

    @ui.button(label="Название и текст", emoji="✏️", row=0)
    async def b_name(self, i, button):
        await i.response.send_modal(SectionModal(self.s))

    @ui.button(label="Роли", emoji="🏷️", row=0)
    async def b_roles(self, i, button):
        s, guild = self.s, bot.get_guild(CONTROL_GUILD_ID)

        async def done(i, selected):
            await i.response.defer()
            s["roles"] = [int(x) for x in selected]
            await bot.save()
            await i.edit_original_response(content=section_text(s), view=SectionMenu(s))
            await push()

        async def back(i):
            await i.response.edit_message(content=section_text(s), view=SectionMenu(s))

        items = [(r.name, r.id) for r in reversed(guild.roles[1:])]
        picker = MultiPicker(items, s["roles"], f"**{s['name']}** — роли, люди с которыми попадут в раздел:",
                             done, back=back)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Выше", emoji="⬆️", row=1)
    async def b_up(self, i, button):
        await self.move(i, -1)

    @ui.button(label="Ниже", emoji="⬇️", row=1)
    async def b_down(self, i, button):
        await self.move(i, 1)

    async def move(self, i, step):
        await i.response.defer()
        sections = rcfg()["sections"]
        n = sections.index(self.s)
        m = n + step
        if 0 <= m < len(sections):
            sections[n], sections[m] = sections[m], sections[n]
        await self.apply(i)

    @ui.button(label="Показывать в ряд", emoji="↔️", row=1)
    async def b_inline(self, i, button):
        await i.response.defer()
        self.s["inline"] = not self.s["inline"]
        await self.apply(i)

    @ui.button(label="Удалить раздел", emoji="🗑️", style=discord.ButtonStyle.danger, row=2)
    async def b_delete(self, i, button):
        await i.response.edit_message(content=f"Удалить раздел **{self.s['name']}**?", view=DeleteSection(self.s))

    @ui.button(label="К составу", emoji="⬅️", row=2)
    async def b_back(self, i, button):
        await show_roster(i)


class DeleteSection(BaseView):
    def __init__(self, s):
        super().__init__(timeout=120)
        self.s = s

    @ui.button(label="Удалить", style=discord.ButtonStyle.danger)
    async def yes(self, i, button):
        self.stop()
        await i.response.defer()
        if self.s in rcfg()["sections"]:
            rcfg()["sections"].remove(self.s)
        await bot.save()
        await i.edit_original_response(content=roster_text(), view=RosterMenu())
        await push()

    @ui.button(label="Отмена", style=discord.ButtonStyle.secondary)
    async def no(self, i, button):
        self.stop()
        await i.response.edit_message(content=section_text(self.s), view=SectionMenu(self.s))


# ---------- роли кураторов из таблицы ----------
def sync_text():
    s = bot.cfg["sync"]
    with_roles = sum(1 for per in s["rules"].values() if any(per.values()))
    return ("**Роли кураторов из таблицы**\n"
            f"Таблица: {'✅ ссылка задана' if sheetsync.url() else '❌ не задана переменная SHEET_CSV_URL'}\n"
            f"Автосинхронизация: {'🟢 включена, каждые 3 минуты' if s['auto'] else '🔴 выключена'}\n"
            f"Кик убранных из таблицы: {'🟢 включён' if s.get('kick', True) else '🔴 выключен'}\n"
            f"Тегов с ролями: {with_roles} из {len(s['tags'])}\n"
            f"Людей с ролями, выданными ботом: {len(s['granted'])}\n\n"
            "Порядок: роли по тегам → «Предпросмотр и применение» → включить автосинхронизацию.")


def tag_text(key):
    s = bot.cfg["sync"]
    per = s["rules"].get(key, {})
    lines = [f"**{s['tags'].get(key, key)}** — какие роли выдавать на каждом сервере:"]
    for g in bot.guilds:
        names = [g.get_role(x).name if g.get_role(x) else f"удалена ({x})" for x in per.get(str(g.id), [])]
        lines.append(f"• {g.name}{' (контрольный)' if g.id == CONTROL_GUILD_ID else ''}: {', '.join(names) or '—'}")
    return "\n".join(lines)[:2000]


async def sync_start(i):
    await i.response.send_message(sync_text(), view=SyncMenu(), ephemeral=True)


async def show_sync(i):
    await i.response.edit_message(content=sync_text(), view=SyncMenu())


async def show_tags(i):
    tags = bot.cfg["sync"]["tags"]
    items = sorted(tags.items(), key=lambda kv: (kv[0][0] != "f", kv[1].lower()))

    async def picked(i, key):
        await i.response.edit_message(content=tag_text(key), view=TagMenu(key))

    picker = Picker([(label, key) for key, label in items], picked,
                    "**Роли по тегам** — выберите тег из таблицы:", back=show_sync)
    await i.response.edit_message(content=picker.text(), view=picker)


class SyncMenu(BaseView):
    def __init__(self):
        super().__init__(timeout=900)
        on = bot.cfg["sync"]["auto"]
        self.b_auto.label = "Выключить автосинхронизацию" if on else "Включить автосинхронизацию"
        self.b_auto.emoji = "🔴" if on else "🟢"
        kick = bot.cfg["sync"].get("kick", True)
        self.b_kick.label = "Выключить кик" if kick else "Включить кик"

    @ui.button(label="Роли по тегам", emoji="🏷️", row=0)
    async def b_tags(self, i, button):
        await show_tags(i)

    @ui.button(label="Предпросмотр и применение", emoji="🔍", style=discord.ButtonStyle.primary, row=0)
    async def b_preview(self, i, button):
        await i.response.defer()
        try:
            plan = await sheetsync.compute(full=True)
        except Exception as ex:
            return await i.edit_original_response(content=f"{sync_text()}\n\n❌ {ex}", view=SyncMenu())
        lines = sheetsync.describe(plan)
        head = "**Предпросмотр** — что изменится:" if plan["actions"] or plan["leaving"] else "**Предпросмотр** — менять ничего не нужно."
        text = head + ("\n" + "\n".join(lines) if lines else "")
        if len(text) > 1950:
            text = text[:1950] + "\n… (список длиннее, остальное применится так же)"
        await i.edit_original_response(content=text, view=ApplyPlan(plan))

    @ui.button(label="Обновить теги из таблицы", emoji="📋", row=1)
    async def b_refresh(self, i, button):
        await i.response.defer()
        try:
            before = len(bot.cfg["sync"]["tags"])
            rows = await sheetsync.fetch_rows()
            sheetsync.collect(rows)
            await bot.save()
        except Exception as ex:
            return await i.edit_original_response(content=f"{sync_text()}\n\n❌ {ex}", view=SyncMenu())
        new = len(bot.cfg["sync"]["tags"]) - before
        await i.edit_original_response(
            content=f"{sync_text()}\n\n✅ Строк с Discord-ником в таблице: {len(rows)}, новых тегов: {new}",
            view=SyncMenu())

    @ui.button(label="Включить автосинхронизацию", emoji="🟢", row=1)
    async def b_auto(self, i, button):
        await i.response.defer()
        s = bot.cfg["sync"]
        s["auto"] = not s["auto"]
        await bot.save()
        await i.edit_original_response(content=sync_text(), view=SyncMenu())

    @ui.button(label="Выключить кик", emoji="👢", row=2)
    async def b_kick(self, i, button):
        await i.response.defer()
        s = bot.cfg["sync"]
        s["kick"] = not s.get("kick", True)
        s["missing"] = {}
        await bot.save()
        await i.edit_original_response(content=sync_text(), view=SyncMenu())



class ApplyPlan(BaseView):
    def __init__(self, plan):
        super().__init__(timeout=900)
        self.plan = plan
        self.go.disabled = not (plan["actions"] or plan["leaving"])
        if plan["leaving"]:
            self.go.label = f"Применить и кикнуть: {len(plan['leaving'])}"
            self.go.style = discord.ButtonStyle.danger

    @ui.button(label="Применить", emoji="✅", style=discord.ButtonStyle.success)
    async def go(self, i, button):
        self.stop()
        await i.response.edit_message(content="Выдаю и снимаю роли…", view=None)
        kicks = []
        if self.plan["leaving"]:  # таблицу могли поправить после предпросмотра
            try:
                still = (await sheetsync.compute())["leaving"]
            except Exception as ex:
                return await i.edit_original_response(content=f"❌ {ex}")
            kicks = [u for u in self.plan["leaving"] if u in still]
        report = await sheetsync.execute(self.plan, kicks)
        await sheetsync.post(["**Роли из таблицы**"] + report + self.plan["problems"])
        await finish(i)

    @ui.button(label="Назад", emoji="⬅️", style=discord.ButtonStyle.secondary)
    async def back(self, i, button):
        await show_sync(i)


class TagMenu(BaseView):
    def __init__(self, key):
        super().__init__(timeout=900)
        self.key = key
        select = ui.Select(placeholder="Выберите сервер, чтобы указать роли…", row=0, options=[
            discord.SelectOption(label=g.name[:100], value=str(g.id)) for g in bot.guilds[:25]])
        select.callback = self.pick_guild
        self.add_item(select)

    async def pick_guild(self, i):
        key, g = self.key, bot.get_guild(int(i.data["values"][0]))
        label = bot.cfg["sync"]["tags"].get(key, key)

        async def done(i, selected):
            await i.response.defer()
            per = bot.cfg["sync"]["rules"].setdefault(key, {})
            if selected:
                per[str(g.id)] = [int(x) for x in selected]
            else:
                per.pop(str(g.id), None)
            await bot.save()
            await i.edit_original_response(content=tag_text(key), view=TagMenu(key))

        async def back(i):
            await i.response.edit_message(content=tag_text(key), view=TagMenu(key))

        items = [(r.name, r.id) for r in reversed(g.roles[1:]) if not r.managed]
        current = bot.cfg["sync"]["rules"].get(key, {}).get(str(g.id), [])
        picker = MultiPicker(items, current, f"**{label}** — роли на сервере **{g.name}**:", done, back=back)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Очистить тег", emoji="🧹", row=1)
    async def b_clear(self, i, button):
        await i.response.defer()
        bot.cfg["sync"]["rules"].pop(self.key, None)
        await bot.save()
        await i.edit_original_response(content=tag_text(self.key), view=TagMenu(self.key))

    @ui.button(label="К тегам", emoji="⬅️", row=1)
    async def b_back(self, i, button):
        await show_tags(i)


# ---------- главная панель ----------
class PanelView(BaseView):
    def __init__(self):
        super().__init__(timeout=None)

    async def interaction_check(self, i):
        if allowed(i):
            return True
        await i.response.send_message("Нет доступа: управление работает только в канале управления.", ephemeral=True)
        return False

    @ui.button(label="Статус", emoji="📊", custom_id="pn:status", row=0)
    async def b_status(self, i, b):
        await show_status(i)

    @ui.button(label="Предпросмотр", emoji="👁️", custom_id="pn:preview", row=0)
    async def b_preview(self, i, b):
        await preview_start(i)

    @ui.button(label="Отправить опрос", emoji="📤", style=discord.ButtonStyle.primary, custom_id="pn:send", row=0)
    async def b_send(self, i, b):
        await send_start(i)

    @ui.button(label="Закрыть опросы", emoji="🛑", style=discord.ButtonStyle.danger, custom_id="pn:close", row=0)
    async def b_close(self, i, b):
        await close_start(i)

    @ui.button(label="Сервер", emoji="⚙️", style=discord.ButtonStyle.secondary, custom_id="pn:server", row=1)
    async def b_server(self, i, b):
        await server_start(i)

    @ui.button(label="Текст", emoji="✏️", style=discord.ButtonStyle.secondary, custom_id="pn:text", row=1)
    async def b_text(self, i, b):
        await text_start(i)

    @ui.button(label="Расписание", emoji="⏰", style=discord.ButtonStyle.secondary, custom_id="pn:schedule", row=1)
    async def b_schedule(self, i, b):
        await schedule_start(i)

    @ui.button(label="Получатель", emoji="👤", style=discord.ButtonStyle.secondary, custom_id="pn:user", row=1)
    async def b_user(self, i, b):
        await user_start(i)

    @ui.button(label="Новое сообщение", emoji="➕", custom_id="pn:newmsg", row=2)
    async def b_newmsg(self, i, b):
        await newmsg_start(i)

    @ui.button(label="Список", emoji="📋", custom_id="pn:msgs", row=2)
    async def b_msgs(self, i, b):
        await list_msgs(i)

    @ui.button(label="Изменить", emoji="✏️", custom_id="pn:editmsg", row=2)
    async def b_editmsg(self, i, b):
        await edit_start(i)

    @ui.button(label="Удалить", emoji="🗑️", custom_id="pn:delmsg", row=2)
    async def b_delmsg(self, i, b):
        await delete_start(i)

    @ui.button(label="Отправить сообщения", emoji="📤", style=discord.ButtonStyle.primary, custom_id="pn:sendmsgs",
               row=2)
    async def b_sendmsgs(self, i, b):
        await sendmsgs_start(i)

    @ui.button(label="Казна: настройки", emoji="💰", style=discord.ButtonStyle.success, custom_id="pn:treasury",
               row=3)
    async def b_treasury(self, i, b):
        await treasury_start(i)

    @ui.button(label="Казна: панель", emoji="📌", style=discord.ButtonStyle.success, custom_id="pn:tpanel", row=3)
    async def b_tpanel(self, i, b):
        await treasury_panel_start(i)

    @ui.button(label="Казна: текст", emoji="📝", style=discord.ButtonStyle.success, custom_id="pn:ttext", row=3)
    async def b_ttext(self, i, b):
        await i.response.send_modal(treasury.TextModal())

    @ui.button(label="Состав", emoji="👥", style=discord.ButtonStyle.primary, custom_id="pn:roster", row=4)
    async def b_roster(self, i, b):
        await roster_start(i)

    @ui.button(label="Роли из таблицы", emoji="🔗", style=discord.ButtonStyle.primary, custom_id="pn:sync", row=4)
    async def b_sync(self, i, b):
        await sync_start(i)

    @ui.button(label="Новички", emoji="🆕", style=discord.ButtonStyle.primary, custom_id="pn:newbies", row=4)
    async def b_newbies(self, i, b):
        await newbies_start(i)


# ---------- новички ----------
def newbies_text():
    n = newbies.cfg()
    lines = []
    for g in other_guilds():
        e = newbies.entry(g.id)
        if e["thread"]:
            roles = " ".join("<@&%s>" % r for r in e["roles"])
            lines.append(f"• ✅ {g.name}: <#{e['thread']}>" + (f", роли: {roles}" if roles else ""))
        else:
            lines.append(f"• ➖ {g.name}: не настроен")
    return ("**Новички** — у каждого сервера своя ветка и свои роли для отметки\n"
            f"Показывать зашедших за: {n['days']} дн.\n"
            f"Отправка: {DAYS[n['weekday']]} в {n['time']} ({bot.cfg['tz']}), "
            f"{'🟢 включена' if n['auto'] else '🔴 выключена'}\n\n"
            + "\n".join(lines)[:1400] + "\n\n"
            "Сервер, ветка и роли задаются кнопкой «Серверы». Под списком в ветке есть меню: отметьте, кого кикнуть "
            f"(причина «{newbies.REASON}»), подтвердите, и бот пришлёт в ветку отчёт.")


def nb_server_text(g):
    e = newbies.entry(g.id)
    roles = " ".join("<@&%s>" % r for r in e["roles"]) or "—"
    return (f"**Новички: {g.name}**\n"
            f"Ветка: {'<#%s>' % e['thread'] if e['thread'] else '❌ не выбрана'}\n"
            f"Отмечать роли: {roles}")


async def newbies_start(i):
    await i.response.send_message(newbies_text(), view=NewbiesMenu(), ephemeral=True)


async def show_newbies(i):
    await i.response.edit_message(content=newbies_text(), view=NewbiesMenu())


async def redraw_newbies(i):
    await i.edit_original_response(content=newbies_text(), view=NewbiesMenu())


async def show_nb_server(i, g):
    await i.response.edit_message(content=nb_server_text(g), view=NewbieServerMenu(g))


async def redraw_nb_server(i, g):
    await i.edit_original_response(content=nb_server_text(g), view=NewbieServerMenu(g))


class NewbiesModal(BaseModal, title="Время и период"):
    def __init__(self):
        super().__init__()
        n = newbies.cfg()
        self.t = ui.TextInput(label="Время отправки (ЧЧ:ММ)", default=n["time"], max_length=5)
        self.d = ui.TextInput(label="За сколько дней показывать (1–30)", default=str(n["days"]), max_length=2)
        self.add_item(self.t)
        self.add_item(self.d)

    async def on_submit(self, i):
        time, days = parse_time(self.t.value.strip()), self.d.value.strip()
        if not time:
            return await i.response.send_message("Неверное время, нужно ЧЧ:ММ.", ephemeral=True)
        if not (days.isdigit() and 1 <= int(days) <= 30):
            return await i.response.send_message("Дни — число от 1 до 30.", ephemeral=True)
        await i.response.defer()
        newbies.cfg().update(time=time, days=int(days))
        await bot.save()
        await redraw_newbies(i)


class NewbiesMenu(BaseView):
    def __init__(self):
        super().__init__(timeout=900)
        n = newbies.cfg()
        select = ui.Select(placeholder="День недели отправки", row=0, options=[
            discord.SelectOption(label=d.capitalize(), value=str(k), default=k == n["weekday"])
            for k, d in enumerate(DAYS)])
        select.callback = self.day
        self.add_item(select)
        self.b_auto.label = "Выключить отправку" if n["auto"] else "Включить отправку"
        self.b_auto.emoji = "🔴" if n["auto"] else "🟢"

    async def day(self, i):
        await i.response.defer()
        newbies.cfg()["weekday"] = int(i.data["values"][0])
        await bot.save()
        await redraw_newbies(i)

    @ui.button(label="Серверы", emoji="🖥️", row=1)
    async def b_servers(self, i, button):
        async def picked(i, value):
            g = find_guild(value)
            if not g:
                return await i.response.edit_message(content="Бота нет на этом сервере.", view=NewbiesMenu())
            await show_nb_server(i, g)

        items = [(f"{'✅' if newbies.entry(g.id)['thread'] else '➖'} {g.name}", g.id) for g in other_guilds()]
        picker = Picker(items, picked, "**Новички** — выберите сервер, чтобы настроить его ветку и роли:",
                        back=show_newbies)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Время и период", emoji="⏰", row=1)
    async def b_time(self, i, button):
        await i.response.send_modal(NewbiesModal())

    @ui.button(label="Включить отправку", emoji="🟢", row=2)
    async def b_auto(self, i, button):
        await i.response.defer()
        n = newbies.cfg()
        n["auto"] = not n["auto"]
        await bot.save()
        await redraw_newbies(i)

    @ui.button(label="Отправить везде сейчас", emoji="📤", style=discord.ButtonStyle.primary, row=2)
    async def b_now(self, i, button):
        await i.response.defer()
        if not newbies.configured():
            return await say(i, "❌ Новички: ни у одного сервера не выбрана ветка")
        results = await newbies.send_all()
        await say(i, "**Новички:**\n" + "\n".join(("✅ " if ok else "❌ ") + text for ok, text in results))


class NewbieServerMenu(BaseView):
    def __init__(self, g):
        super().__init__(timeout=900)
        self.g = g

    @ui.button(label="Ветка", emoji="🧵", row=0)
    async def b_thread(self, i, button):
        g = self.g

        async def picked(i, value):
            try:
                thread = await bot.fetch_channel(int(value))
            except (ValueError, discord.HTTPException):
                thread = None
            if not isinstance(thread, discord.Thread) or thread.guild.id != CONTROL_GUILD_ID:
                return await i.response.edit_message(
                    content="Ветка не найдена на этом сервере или у бота нет доступа.", view=NewbieServerMenu(g))
            await i.response.defer()
            newbies.edit(g.id)["thread"] = thread.id
            await bot.save()
            await redraw_nb_server(i, g)

        control = bot.get_guild(CONTROL_GUILD_ID)
        items = [(f"{t.parent.name if t.parent else '?'} / {t.name}", t.id) for t in control.threads]
        picker = Picker(items, picked, f"**Новички: {g.name}** — ветка 6-го сервера для списка "
                                       "(или введите ID через поиск):",
                        back=lambda i: show_nb_server(i, g), allow_raw=True)
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Роли для отметки", emoji="🏷️", row=0)
    async def b_roles(self, i, button):
        g = self.g
        control = bot.get_guild(CONTROL_GUILD_ID)

        async def done(i, selected):
            await i.response.defer()
            newbies.edit(g.id)["roles"] = [int(x) for x in selected]
            await bot.save()
            await redraw_nb_server(i, g)

        picker = MultiPicker([(r.name, r.id) for r in reversed(control.roles[1:])], newbies.entry(g.id)["roles"],
                             f"**Новички: {g.name}** — какие роли отмечать в сообщении со списком "
                             "(отметьте и нажмите «Готово»):", done, back=lambda i: show_nb_server(i, g))
        await i.response.edit_message(content=picker.text(), view=picker)

    @ui.button(label="Отправить сейчас", emoji="📤", style=discord.ButtonStyle.primary, row=1)
    async def b_now(self, i, button):
        await i.response.defer()
        ok, text = await newbies.send(self.g.id)
        await say(i, f"✅ Новички: {text}" if ok else f"❌ Новички: {text}")

    @ui.button(label="Убрать сервер", emoji="🗑️", style=discord.ButtonStyle.danger, row=1)
    async def b_remove(self, i, button):
        await i.response.defer()
        newbies.cfg()["servers"].pop(str(self.g.id), None)
        await bot.save()
        await i.edit_original_response(content=newbies_text(), view=NewbiesMenu())

    @ui.button(label="Назад", emoji="⬅️", row=1)
    async def b_back(self, i, button):
        await show_newbies(i)


async def ensure_panel(fresh=False):
    """Кладёт панель в канал управления: обновляет прежнее сообщение или отправляет новое."""
    channel = await bot.fetch_channel(CONTROL_CHANNEL_ID)
    mid = bot.cfg.get("panel", 0)
    old = None
    if mid:
        try:
            old = await channel.fetch_message(mid)
        except discord.NotFound:
            old = None
    if old and not fresh:
        await old.edit(content=PANEL_TEXT, view=PanelView())
        return
    msg = await channel.send(PANEL_TEXT, view=PanelView())
    bot.cfg["panel"] = msg.id
    await bot.save()
    if old:
        try:
            await old.delete()
        except discord.HTTPException:
            pass
