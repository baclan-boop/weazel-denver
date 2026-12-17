"""Казна фракций: панель с кнопками, форма отчёта, принятие и отклонение."""
import discord
from discord import app_commands, ui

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


class ReportModal(ui.Modal):
    def __init__(self, kind):
        super().__init__(title="Отчет о " + KINDS[kind])
        self.kind = kind
        self.who = ui.TextInput(placeholder="Leader | Hugo Shelbi", max_length=80)
        self.passport = ui.TextInput(max_length=15)
        self.amount = ui.TextInput(max_length=15)
        self.reason = ui.TextInput(style=discord.TextStyle.paragraph, max_length=1000)
        self.files = ui.FileUpload(required=False, max_values=10)
        for label, item in (("Ранг и ник", self.who), ("Номер паспорта", self.passport),
                            ("Сумма", self.amount), ("Причина", self.reason), ("Скриншоты", self.files)):
            self.add_item(ui.Label(text=label, component=item))

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        t = conf(i.guild_id)
        channel = i.guild.get_channel(t["reports"] or t["panel"])
        amount = self.amount.value.replace(" ", "").replace(".", "")
        text = (f"**Заполнил**\n- {i.user.mention} | {self.who.value}\n"
                f"**Номер паспорта**\n- {self.passport.value}\n"
                f"**Сумма**\n- {amount}\n**Причина**\n- {self.reason.value}")
        copy = f"Ваш текст:\n{self.who.value} | {self.passport.value} | {self.amount.value}\n{self.reason.value}"
        if not channel or not t["role"]:
            return await i.followup.send("Казна ещё не настроена.\n" + copy, ephemeral=True)
        if not amount.isdigit():
            return await i.followup.send("Сумма должна быть числом. Подайте ещё раз.\n" + copy, ephemeral=True)
        if any(not (a.content_type or "").startswith("image/") for a in self.files.values):
            return await i.followup.send("Прикладывать можно только картинки.\n" + copy, ephemeral=True)
        try:
            files = []
            for n, a in enumerate(self.files.values):
                ext = a.filename.rsplit(".", 1)[-1].lower() if "." in a.filename else "png"
                files.append(await a.to_file())
                files[-1].filename = f"shot{n}.{ext}"
            box = ui.Container(accent_colour=GREY, id=2)
            box.add_item(ui.TextDisplay(
                f"## Отчет о {KINDS[self.kind]} | {t['name'] or i.guild.name} | <@&{t['role']}>", id=1))
            box.add_item(ui.TextDisplay(f"{text}\n{discord.utils.format_dt(discord.utils.utcnow(), 'F')}"))
            if files:
                box.add_item(ui.MediaGallery(*[discord.MediaGalleryItem(f) for f in files]))
            box.add_item(ui.Separator())
            box.add_item(ui.ActionRow(ReviewButton("ok", i.user.id), ReviewButton("no", i.user.id)))
            view = ui.LayoutView(timeout=None)
            view.add_item(box)
            msg = await channel.send(view=view, files=files,
                                     allowed_mentions=discord.AllowedMentions(roles=True, users=False, everyone=False))
        except discord.HTTPException as ex:
            return await i.followup.send(f"Не удалось отправить: {ex.text}\n{copy}"[:2000], ephemeral=True)
        await i.followup.send(f"Отчёт отправлен: {msg.jump_url}", ephemeral=True)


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
        await i.followup.send("Сохранено. Обновите панели командой /казна_панель.")


def setup(client, command, ac_guild, valid_guild, ac_channel, ac_role):
    global bot
    bot = client
    bot.add_dynamic_items(NewButton, ReviewButton)

    @command("казна", "Настройки казны сервера")
    @app_commands.describe(название="Название фракции в заголовке", панель="Канал с кнопками",
                           отчёты="Канал отчётов", отказы="Канал отклонений", роль="Роль проверяющих")
    @app_commands.autocomplete(сервер=ac_guild, панель=ac_channel, отчёты=ac_channel,
                               отказы=ac_channel, роль=ac_role)
    async def treasury_cmd(i: discord.Interaction, сервер: str, название: app_commands.Range[str, 1, 80] = None,
                           панель: str = None, отчёты: str = None, отказы: str = None, роль: str = None):
        g = await valid_guild(i, сервер)
        if not g:
            return
        new = {}
        for key, value in (("panel", панель), ("reports", отчёты), ("rejects", отказы)):
            if value is not None:
                if not (value.isdigit() and isinstance(g.get_channel(int(value)), discord.TextChannel)):
                    return await i.response.send_message("Такого канала на сервере нет.", ephemeral=True)
                new[key] = int(value)
        if роль is not None:
            if not (роль.isdigit() and g.get_role(int(роль))):
                return await i.response.send_message("Такой роли на сервере нет.", ephemeral=True)
            new["role"] = int(роль)
        if название:
            new["name"] = название
        await i.response.defer()
        t = conf(g.id)
        if new.get("panel", t["panel"]) != t["panel"]:
            t["message"] = 0
        t.update(new)
        await bot.save()
        ch = lambda x: f"<#{x}>" if x else "нет"
        await i.followup.send(
            f"**{g.name}**: название {t['name'] or g.name}\nпанель {ch(t['panel'])}, "
            f"отчёты {ch(t['reports'] or t['panel'])}, отказы {ch(t['rejects'])}, роль `{t['role']}`")

    @command("казна_панель", "Отправить или обновить сообщение казны")
    @app_commands.autocomplete(сервер=ac_guild)
    async def panel_cmd(i: discord.Interaction, сервер: str):
        g = await valid_guild(i, сервер)
        if not g:
            return
        t = conf(g.id)
        channel = g.get_channel(t["panel"])
        if not channel or not t["role"] or not t["rejects"]:
            return await i.response.send_message("Сначала задайте панель, отказы и роль через /казна.", ephemeral=True)
        await i.response.defer()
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
            return await i.followup.send(f"Ошибка: {ex.text}"[:2000])
        await i.followup.send(f"{g.name}: панель {'обновлена' if old else 'отправлена'} в <#{channel.id}>")

    @command("казна_текст", "Изменить текст панели казны")
    async def text_cmd(i: discord.Interaction):
        await i.response.send_modal(TextModal())
