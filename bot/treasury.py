"""Казна фракций: панель с кнопками, форма отчёта, принятие и отклонение."""
import asyncio
import io
import re

import discord
from discord import ui

TEXT = """**Важно к соблюдению:**
- **Закупки** — прикладывайте скриншоты с **ценой и количеством** товаров.
- **Детали** — указывайте **подробную причину** расхода; при передаче средств другим игрокам укажите их **StaticID**.
- **Согласование** — снятия и переводы только **с одобрения кураторов**; при отказе средства нужно **вернуть в казну**, иначе это **слив**.
- **Проверка** — по запросу предоставьте **видео или откаты**.
- **Доказательная база** — в отчёте должны быть видны:
  - **снятие средств с баланса фракции**
  - **процесс покупки**
  - **поступление товара на склад**
*Если закупка **не через маркет** (24/7, оружие и т.д.), приложите **видеозапись момента покупки**.*
- **Передача средств игроку** — отвечает **снявший деньги**; получатель обязан **записать процесс закупки**.
- **Откаты** — объёмные материалы указывайте **ссылкой в причине**."""

KINDS = {"w": "снятии", "d": "пополнении"}
GREY, GREEN, RED = 0x4E5058, 0x57F287, 0xED4245
NONE = discord.AllowedMentions.none()
bot = None
busy = set()  # отчёты, которые прямо сейчас проверяются
waiting = set()  # (канал, человек): кто сейчас присылает скриншоты в чат
MAX_SHOTS = 10  # скриншотов в одном отчёте
CHAT_WAIT = 600  # сколько секунд даём на отправку скриншотов в чат после «Продолжить»


def conf(gid):
    return bot.entry(gid).setdefault(
        "treasury", {"name": "", "panel": 0, "reports": 0, "rejects": 0, "role": 0, "message": 0})


class NewButton(ui.DynamicItem[ui.Button], template=r"kz:new:(?P<kind>[wd])"):
    def __init__(self, kind):
        label = "• Снятие" if kind == "w" else "• Пополнение"
        super().__init__(ui.Button(label=label, custom_id=f"kz:new:{kind}"))
        self.kind = kind

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(match["kind"])

    async def callback(self, i):
        await i.response.send_modal(ReportModal(self.kind))


class ReviewButton(ui.DynamicItem[ui.Button], template=r"kz:(?P<act>ok|no):(?P<author>\d+)"):
    def __init__(self, act, author, disabled=False):
        ok = act == "ok"
        super().__init__(ui.Button(
            label="• Принять" if ok else "• Отклонить", custom_id=f"kz:{act}:{author}", disabled=disabled,
            style=discord.ButtonStyle.success if ok else discord.ButtonStyle.danger))
        self.act, self.author = act, author

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(match["act"], int(match["author"]), item.disabled)

    async def callback(self, i):
        role = conf(i.guild_id)["role"]
        if not role or not i.user.get_role(role):
            return await i.response.send_message("Проверять отчёты может только роль проверяющих.", ephemeral=True)
        if self.act == "no":
            return await i.response.send_modal(RejectModal(i.message, self.author))
        await i.response.defer(ephemeral=True)
        ok = await finish(i.message, i.user, GREEN)
        await i.followup.send("Отчёт принят." if ok else "Этот отчёт уже проверен.", ephemeral=True)


async def finish(message, reviewer, color):
    """Меняет тег роли на тег проверившего и отключает кнопки. False, если уже проверен."""
    if message.id in busy:
        return False
    busy.add(message.id)
    try:
        message = await message.channel.fetch_message(message.id)
        view = ui.LayoutView.from_message(message, timeout=None)
        buttons = [x for x in view.walk_children() if isinstance(x, ui.Button)]
        if not buttons or all(b.disabled for b in buttons):
            return False
        for b in buttons:
            b.disabled = True
        header = view.find_item(1)
        header.content = header.content.rsplit(" | ", 1)[0] + f" | {reviewer.mention}"
        view.find_item(2).accent_colour = discord.Colour(color)
        await message.edit(view=view, allowed_mentions=NONE)
        return True
    finally:
        busy.discard(message.id)


def split_who(text):
    """«Leader Hugo Shelbi 123456» или «Leader | Hugo Shelbi | 123456»: паспорт — число отдельным словом
    в конце (или в начале). Возвращает (ранг и ник, паспорт) или (\"\", \"\"), если паспорта не нашли."""
    text = text.strip()
    for pattern in (r"^(.*?)(?:^|[\s|,;:/])(\d{1,15})\s*$", r"^\s*(\d{1,15})(?:[\s|,;:/]+)(.*)$"):
        m = re.search(pattern, text, re.S)
        if m:
            who, passport = (m.group(1), m.group(2)) if pattern.startswith("^(.*?)") else (m.group(2), m.group(1))
            who = who.strip(" |,;:/-\n")
            if who:
                return who, passport
    return "", ""


def is_image(a):
    return (a.content_type or "").startswith("image/")


def shot_files(shots):
    """[(имя файла, байты)] -> файлы для отправки, как раньше shot0.png, shot1.jpg…"""
    files = []
    for n, (name, data) in enumerate(shots):
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "png"
        files.append(discord.File(io.BytesIO(data), filename=f"shot{n}.{ext}"))
    return files


async def send_report(guild, author, kind, who, passport, amount, reason, files):
    """Публикует отчёт в канале казны. Возвращает (получилось, ссылка на отчёт или текст ошибки)."""
    t = conf(guild.id)
    channel = guild.get_channel(t["reports"] or t["panel"])
    text = (f"**Заполнил**\n- {author.mention} | {who}\n"
            f"**Номер паспорта**\n- {passport}\n"
            f"**Сумма**\n- {amount}\n**Причина**\n- {reason}")
    try:
        box = ui.Container(accent_colour=GREY, id=2)
        box.add_item(ui.TextDisplay(f"## Отчет о {KINDS[kind]} | {t['name'] or guild.name} | <@&{t['role']}>", id=1))
        box.add_item(ui.TextDisplay(f"{text}\n{discord.utils.format_dt(discord.utils.utcnow(), 'F')}"))
        if files:
            box.add_item(ui.MediaGallery(*[discord.MediaGalleryItem(f) for f in files]))
        box.add_item(ui.Separator())
        box.add_item(ui.ActionRow(ReviewButton("ok", author.id), ReviewButton("no", author.id)))
        view = ui.LayoutView(timeout=None)
        view.add_item(box)
        msg = await channel.send(view=view, files=files,
                                 allowed_mentions=discord.AllowedMentions(roles=True, users=False, everyone=False))
    except discord.HTTPException as ex:
        return False, ex.text
    return True, msg.jump_url


class ReportModal(ui.Modal):
    def __init__(self, kind):
        super().__init__(title="Отчет о " + KINDS[kind])
        self.kind = kind
        self.who = ui.TextInput(placeholder="Leader Hugo Shelbi 123456", max_length=100)
        self.amount = ui.TextInput(max_length=15)
        self.reason = ui.TextInput(style=discord.TextStyle.paragraph, max_length=1000)
        self.files = ui.FileUpload(required=False, max_values=MAX_SHOTS)
        self.chat = ui.Checkbox()
        # В окне не больше 5 элементов, поэтому ранг, ник и номер паспорта в одном поле (паспорт числом в конце).
        self.add_item(ui.Label(text="Ранг, ник и номер паспорта", component=self.who))
        self.add_item(ui.Label(text="Сумма", component=self.amount))
        self.add_item(ui.Label(text="Причина", component=self.reason))
        self.add_item(ui.Label(text="Скриншоты", component=self.files))
        self.add_item(ui.Label(text="Отправить скриншоты в чат", component=self.chat,
                               description="Файлы в окне не нужны: бот дождётся скриншотов в этом канале"))

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        t = conf(i.guild_id)
        channel = i.guild.get_channel(t["reports"] or t["panel"])
        amount = self.amount.value.replace(" ", "").replace(".", "")
        who, passport = split_who(self.who.value)
        copy = f"Ваш текст:\n{self.who.value} | {self.amount.value}\n{self.reason.value}"
        if not channel or not t["role"]:
            return await i.followup.send("Казна ещё не настроена.\n" + copy, ephemeral=True)
        if not who:
            return await i.followup.send("Укажите ранг, ник и номер паспорта, паспорт числом в конце, "
                                         "например: Leader Hugo Shelbi 123456. Подайте ещё раз.\n" + copy,
                                         ephemeral=True)
        if not amount.isdigit():
            return await i.followup.send("Сумма должна быть числом. Подайте ещё раз.\n" + copy, ephemeral=True)
        if any(not is_image(a) for a in self.files.values):
            return await i.followup.send("Прикладывать можно только картинки.\n" + copy, ephemeral=True)
        data = {"kind": self.kind, "who": who, "passport": passport, "amount": amount,
                "reason": self.reason.value, "copy": copy}
        try:
            shots = [(a.filename, await a.read()) for a in self.files.values]
        except discord.HTTPException as ex:
            return await i.followup.send(f"Не удалось получить файлы: {ex.text}\n{copy}"[:2000], ephemeral=True)
        if self.chat.value:  # скриншоты пришлют сообщениями в этот канал
            view = ChatWait(i, data, shots)
            return await i.followup.send(
                "Форма принята. Нажмите «Продолжить», отправьте скриншоты в этот канал и нажмите "
                "«Отправить отчёт»: бот заберёт скриншоты, удалит ваши сообщения и отправит отчёт.",
                view=view, ephemeral=True)
        ok, result = await send_report(i.guild, i.user, **data_args(data), files=shot_files(shots))
        if not ok:
            return await i.followup.send(f"Не удалось отправить: {result}\n{copy}"[:2000], ephemeral=True)
        await i.followup.send(f"Отчёт отправлен: {result}", ephemeral=True)


def data_args(d):
    return {k: d[k] for k in ("kind", "who", "passport", "amount", "reason")}


class ChatWait(ui.View):
    """Скриншоты в чате: «Продолжить» начинает приём, «Отправить отчёт» его заканчивает."""

    def __init__(self, i, data, shots):
        super().__init__(timeout=1500)
        self.guild, self.channel, self.user = i.guild, i.channel, i.user
        self.data, self.shots, self.messages = data, shots, []
        self.started = False
        self.action = None  # "send" или "cancel"
        self.event = asyncio.Event()
        self.remove_item(self.send_now)  # появится после «Продолжить»

    async def interaction_check(self, i):
        if i.user.id == self.user.id:
            return True
        await i.response.send_message("Это чужая заявка.", ephemeral=True)
        return False

    def check(self, m):
        return (m.author.id == self.user.id and m.channel.id == self.channel.id
                and any(is_image(a) for a in m.attachments))

    def status(self):
        text = (f"Отправляйте скриншоты в этот канал (до {MAX_SHOTS} штук, у вас {CHAT_WAIT // 60} минут). "
                f"Когда всё отправите, нажмите «Отправить отчёт»: бот заберёт скриншоты и удалит ваши сообщения.\n"
                f"Получено скриншотов: {len(self.shots)}")
        return text + (" (максимум)" if len(self.shots) >= MAX_SHOTS else "")

    @ui.button(label="Продолжить", style=discord.ButtonStyle.primary)
    async def go(self, i, button):
        key = (self.channel.id, self.user.id)
        if self.started or key in waiting:
            return await i.response.send_message("Вы уже отправляете скриншоты.", ephemeral=True)
        self.started = True
        waiting.add(key)
        self.remove_item(button)
        self.remove_item(self.stop_it)
        self.add_item(self.send_now)
        self.add_item(self.stop_it)
        await i.response.edit_message(content=self.status(), view=self)
        try:
            await self.run(i)
        finally:
            waiting.discard(key)

    @ui.button(label="Отправить отчёт", style=discord.ButtonStyle.success)
    async def send_now(self, i, button):
        if not self.shots:
            return await i.response.send_message(
                "Скриншотов пока нет: отправьте их в этот канал, затем нажмите кнопку снова.", ephemeral=True)
        await i.response.defer()
        self.action = "send"
        self.event.set()

    @ui.button(label="Отмена", style=discord.ButtonStyle.secondary)
    async def stop_it(self, i, button):
        self.action = "cancel"
        self.event.set()
        self.stop()
        await i.response.edit_message(content="Отменено. Отчёт не отправлен.\n" + self.data["copy"][:1800], view=None)

    async def collect(self, i):
        """Принимает скриншоты, пока игрок не нажмёт «Отправить отчёт» или «Отмена» (или не выйдет время)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CHAT_WAIT
        while not self.event.is_set():
            left = deadline - loop.time()
            if left <= 0:
                return
            stop = asyncio.ensure_future(self.event.wait())
            waits = {stop}
            got = None
            if len(self.shots) < MAX_SHOTS:
                got = asyncio.ensure_future(bot.wait_for("message", check=self.check))
                waits.add(got)
            done, pending = await asyncio.wait(waits, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            if got is None or got not in done:
                if stop in done or not done:
                    return
                continue
            msg = got.result()
            self.messages.append(msg)
            for a in msg.attachments:  # запоминаем сразу: после удаления сообщения ссылка перестаёт работать
                if is_image(a) and len(self.shots) < MAX_SHOTS:
                    self.shots.append((a.filename, await a.read()))
            await i.edit_original_response(content=self.status())

    async def run(self, i):
        try:
            await self.collect(i)
        except discord.HTTPException as ex:
            return await i.edit_original_response(
                content=f"Не удалось получить скриншоты: {ex.text}\n{self.data['copy']}"[:2000], view=None)
        if self.action == "cancel":
            return
        if self.action != "send":  # время вышло, кнопку не нажали
            self.stop()
            return await i.edit_original_response(
                content="Время вышло, отчёт не отправлен. Ваши сообщения со скриншотами остались в канале. "
                        "Подайте заново.\n" + self.data["copy"][:1700], view=None)
        self.stop()
        no_rights = False
        for m in self.messages:  # сообщения со скриншотами убираем из канала
            try:
                await m.delete()
            except discord.Forbidden:
                no_rights = True
            except discord.HTTPException:
                pass
        ok, result = await send_report(self.guild, self.user, **data_args(self.data), files=shot_files(self.shots))
        if not ok:
            return await i.edit_original_response(
                content=f"Не удалось отправить: {result}\n{self.data['copy']}"[:2000], view=None)
        note = "\n⚠️ Ваши сообщения со скриншотами удалить не удалось: боту нужно право «Управлять сообщениями»." \
            if no_rights else ""
        await i.edit_original_response(content=f"Отчёт отправлен: {result}{note}", view=None)


class RejectModal(ui.Modal, title="Отклонить отчёт"):
    reason = ui.TextInput(label="Причина отказа", max_length=500)

    def __init__(self, message, author):
        super().__init__()
        self.message, self.author = message, author

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        if not await finish(self.message, i.user, RED):
            return await i.followup.send("Этот отчёт уже проверен.", ephemeral=True)
        channel = i.guild.get_channel(conf(i.guild_id)["rejects"])
        reason = self.reason.value.replace("`", "'")
        text = (f"`!` <@{self.author}> **ваш [отчёт о казне]({self.message.jump_url}) `отклонён`. "
                f"Переподайте его с учётом правок.\nПричина: `{reason}` | Отклонил {i.user.mention}**")
        try:
            if not channel:
                raise ValueError
            await channel.send(text, allowed_mentions=discord.AllowedMentions(
                users=[discord.Object(self.author)], roles=False, everyone=False))
        except (ValueError, discord.HTTPException):
            return await i.followup.send("Отклонён, но уведомление не отправлено: проверьте канал отказов.",
                                         ephemeral=True)
        await i.followup.send("Отчёт отклонён.", ephemeral=True)


def panel_view(name):
    box = ui.Container(accent_colour=GREY)
    box.add_item(ui.TextDisplay(f"## Казна фракции — {name}"))
    box.add_item(ui.TextDisplay(bot.cfg.get("treasury_text") or TEXT))
    box.add_item(ui.Separator())
    box.add_item(ui.ActionRow(NewButton("w"), NewButton("d")))
    view = ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


class TextModal(ui.Modal, title="Текст панели казны"):
    def __init__(self):
        super().__init__()
        self.text = ui.TextInput(label="Текст под заголовком", style=discord.TextStyle.paragraph,
                                 default=bot.cfg.get("treasury_text") or TEXT, max_length=3800)
        self.add_item(self.text)

    async def on_submit(self, i):
        await i.response.defer()
        bot.cfg["treasury_text"] = self.text.value
        await bot.save()
        await i.followup.send("Сохранено. Обновите панели кнопкой «Казна: панель» на панели управления.")


def ref(x):
    return f"<#{x}>" if x else "нет"


def summary(g):
    t = conf(g.id)
    return (f"**{g.name}**: название {t['name'] or g.name}\nпанель {ref(t['panel'])}, "
            f"отчёты {ref(t['reports'] or t['panel'])}, отказы {ref(t['rejects'])}, роль `{t['role']}`")


async def apply(g, new):
    """Сохраняет настройки казны сервера. Смена канала панели сбрасывает id старого сообщения."""
    t = conf(g.id)
    if new.get("panel", t["panel"]) != t["panel"]:
        t["message"] = 0
    t.update(new)
    await bot.save()


async def publish(g):
    """Отправляет или обновляет сообщение казны. Возвращает (получилось, текст)."""
    t = conf(g.id)
    channel = g.get_channel(t["panel"])
    if not channel or not t["role"] or not t["rejects"]:
        return False, "Сначала задайте канал панели, канал отказов и роль в настройках казны."
    view = panel_view(t["name"] or g.name)
    try:
        try:
            old = await channel.fetch_message(t["message"]) if t["message"] else None
        except discord.NotFound:
            old = None
        if old:
            await old.edit(view=view)
        else:
            t["message"] = (await channel.send(view=view)).id
            await bot.save()
    except discord.HTTPException as ex:
        return False, f"Ошибка: {ex.text}"[:2000]
    return True, f"{g.name}: панель {'обновлена' if old else 'отправлена'} в <#{channel.id}>"


def setup(client):
    global bot
    bot = client
    bot.add_dynamic_items(NewButton, ReviewButton)
