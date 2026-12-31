"""Роли кураторов из Google-таблицы.

Лист выдачи ролей (Ник · Discord · Фракция · Должность) читается как CSV. По тегам из
колонок «Фракция» и «Должность» бот выдаёт и снимает роли на всех серверах: для каждого
тега на каждом сервере задана своя роль (настраивается в панели). Бот снимает только
те роли, которые есть в правилах, и трогает только людей из таблицы и тех, кому выдавал роли сам.

Кик: если человек, у которого в таблице были фракция или должность, пропал из неё или обе
ячейки очистили, бот кикает его с сервера KICK_GUILD_ID (по умолчанию сервер управления), а на остальных снимает роли. Защита от случайных правок: автосинхронизация
кикает только со второй проверки подряд, а если пропало больше MAX_KICKS человек, ждёт
подтверждения кнопкой в панели.
"""
import asyncio
import csv
import io
import os
import re

import aiohttp
import discord

bot = None
CONTROL_GUILD_ID = CONTROL_CHANNEL_ID = 0
lock = asyncio.Lock()
last = {"sig": ""}
MAX_KICKS = 5  # больше за раз автосинхронизация не кикает без подтверждения
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}

SEED_FACTIONS = ["Ballas", "Vagos", "Families", "Bloods", "MG-13", "Family", "Capture", "Other"]
SEED_POSITIONS = ["Chief", "Secretary"]


def default():
    tags = {"f:" + n.lower(): "Фракция · " + n for n in SEED_FACTIONS}
    tags.update({"p:" + n.lower(): "Должность · " + n for n in SEED_POSITIONS})
    # rules: тег -> {id сервера: [id ролей]}; ids: discord-ник -> id пользователя;
    # granted: id пользователя -> {id сервера: [id ролей, выданных ботом]}
    return {"auto": False, "tags": tags, "rules": {}, "ids": {}, "granted": {}, "runs": 0,
            # kick: кикать убранных; members: id -> кто числится в таблице; missing: id -> проверок подряд без него
            "kick": True, "members": {}, "missing": {}}


def setup(client, guild_id, channel_id):
    global bot, CONTROL_GUILD_ID, CONTROL_CHANNEL_ID
    bot, CONTROL_GUILD_ID, CONTROL_CHANNEL_ID = client, guild_id, channel_id


def url():
    return os.getenv("SHEET_CSV_URL", "").strip()


# ---------- чтение таблицы ----------
def split_tags(text):
    return [t.strip() for t in re.split(r"[,;\n]", text or "") if t.strip()]


def parse(text):
    table = list(csv.reader(io.StringIO(text)))
    if not table:
        return []
    head = [h.strip().lower() for h in table[0]]

    def col(names, fallback):
        return next((n for n, h in enumerate(head) if h in names), fallback)

    nick_i, disc_i = col({"ник", "nick"}, 0), col({"discord", "дискорд"}, 1)
    fac_i, pos_i = col({"фракция"}, 3), col({"должность"}, 4)

    def cell(row, n):
        return row[n].strip() if n < len(row) else ""

    rows = []
    for number, row in enumerate(table[1:], 2):
        discord_name = cell(row, disc_i).lstrip("@").strip().lower()
        if not discord_name:
            continue
        rows.append({"row": number, "nick": cell(row, nick_i) or discord_name, "discord": discord_name,
                     "factions": split_tags(cell(row, fac_i)), "positions": split_tags(cell(row, pos_i))})
    return rows


async def fetch_rows():
    link = url()
    if not link:
        raise RuntimeError("Не задана переменная SHEET_CSV_URL (ссылка на лист выдачи ролей).")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(link) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Таблица ответила кодом {resp.status}: проверьте ссылку и публикацию.")
                text = await resp.text()
    except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
        raise RuntimeError(f"Не удалось скачать таблицу: {ex}") from ex
    if text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        raise RuntimeError("Вместо таблицы пришла веб-страница: лист не опубликован или ссылка неверная.")
    rows = parse(text)
    if not rows:  # «forbidden», пустой лист и т.п. не должны снимать роли и кикать всех
        raise RuntimeError("В таблице нет ни одной строки с Discord-ником: проверьте ссылку, токен и лист.")
    return rows


def collect(rows):
    """Что должно быть у каждого. Заодно запоминает новые теги из таблицы.
    Возвращает ({discord: {id сервера: {id ролей}}}, {discord: ник})."""
    s = bot.cfg["sync"]
    want, nicks = {}, {}
    for r in rows:
        per = want.setdefault(r["discord"], {})
        nicks.setdefault(r["discord"], r["nick"])
        tags = ([("f:" + t.lower(), "Фракция · " + t) for t in r["factions"]]
                + [("p:" + t.lower(), "Должность · " + t) for t in r["positions"]])
        for key, label in tags:
            s["tags"].setdefault(key, label)
            for gid, ids in s["rules"].get(key, {}).items():
                per.setdefault(int(gid), set()).update(ids)
    return want, nicks


# ---------- поиск человека по нику ----------
async def resolve(name):
    ids = bot.cfg["sync"]["ids"]
    if name in ids:
        return ids[name]
    if name.isdigit():
        ids[name] = int(name)
        return ids[name]
    for guild in sorted(bot.guilds, key=lambda g: g.id != CONTROL_GUILD_ID):
        try:
            found = await guild.query_members(query=name, limit=10)
        except (discord.HTTPException, asyncio.TimeoutError, ValueError):
            continue
        exact = [m for m in found if m.name.lower() == name]
        if not exact and len(found) == 1 and name in {(found[0].global_name or "").lower(),
                                                      found[0].display_name.lower()}:
            exact = found
        if exact:
            ids[name] = exact[0].id
            return exact[0].id
    return None


# ---------- план и выполнение ----------
def record(uid, gid, roles):
    granted = bot.cfg["sync"]["granted"]
    if roles:
        granted.setdefault(str(uid), {})[str(gid)] = sorted(roles)
    else:
        granted.get(str(uid), {}).pop(str(gid), None)
        if not granted.get(str(uid)):
            granted.pop(str(uid), None)


async def compute(full=False):
    """Строит план. full=True: сверяется с реальными ролями на серверах, а не только с записью бота."""
    s = bot.cfg["sync"]
    rows = await fetch_rows()
    want, nicks = collect(rows)
    ids_before = len(s["ids"])
    members = s.setdefault("members", {})
    members_before = dict(members)
    tagged = {r["discord"] for r in rows if r["factions"] or r["positions"]}
    unknown = set()  # игровые ники из строк с ролями, чей Discord не найден
    problems, names, target = [], {}, {}
    for name in want:
        uid = await resolve(name)
        if uid is None:
            problems.append(f"❓ @{name} ({nicks[name]}): не найден ни на одном сервере")
            if name in tagged:
                unknown.add(nicks[name].lower())
            continue
        if name in tagged:
            members[str(uid)] = {"name": name, "nick": nicks[name]}
        names[uid] = f"**{nicks[name]}** (@{name})"
        for gid, roles in want[name].items():
            target.setdefault(uid, {}).setdefault(gid, set()).update(roles)
        target.setdefault(uid, {})
    guilds = {g.id: g for g in bot.guilds}
    managed = {}  # роли из правил по серверам: их бот приводит в соответствие с таблицей
    for per in s["rules"].values():
        for gid, roles in per.items():
            managed.setdefault(int(gid), set()).update(roles)
    actions = []
    for uid in sorted(set(target) | {int(u) for u in s["granted"]}):
        gids = set(target.get(uid, {})) | {int(g) for g in s["granted"].get(str(uid), {})}
        if full:
            gids |= set(managed) if uid in target else set()
        for gid in sorted(gids):
            guild = guilds.get(gid)
            if not guild:
                continue
            want_roles = target.get(uid, {}).get(gid, set())
            have_record = set(s["granted"].get(str(uid), {}).get(str(gid), []))
            add, rem, gone = want_roles - have_record, have_record - want_roles, False
            if full and (want_roles or have_record or managed.get(gid)):
                try:
                    member = await guild.fetch_member(uid)
                    actual = {r.id for r in member.roles}
                    add = want_roles - actual
                    rem = ((have_record | managed.get(gid, set())) & actual) - want_roles
                except discord.NotFound:
                    member, gone = None, True
                except discord.HTTPException as ex:
                    problems.append(f"❌ {names.get(uid, uid)} — {guild.name}: {ex.text}")
                    continue
            if gone:
                if want_roles:
                    problems.append(f"⚠️ {names.get(uid, f'<@{uid}>')}: нет на сервере {guild.name}")
                if have_record:
                    actions.append({"uid": uid, "gid": gid, "add": set(), "rem": set(), "gone": True})
            elif add or rem:
                actions.append({"uid": uid, "gid": gid, "add": add, "rem": rem, "gone": False})
    # кто числился в таблице с ролями, а теперь пропал или остался без них
    present = {s["ids"].get(name) for name in tagged}
    leaving = []
    for key, info in list(members.items()):
        uid = int(key)
        if uid in present:
            continue
        if not s.get("kick", True) or uid in ADMIN_IDS:
            members.pop(key)
        elif not tagged:
            problems.append("⚠️ Во всей таблице нет ни фракций, ни должностей: никого не кикаю")
            break
        elif info["nick"].lower() in unknown:
            problems.append(f"⚠️ **{info['nick']}**: Discord в таблице изменён и не найден, не кикаю. Проверьте ник")
        else:
            leaving.append(uid)
            names[uid] = f"**{info['nick']}** (@{info['name']})"
    if len(s["ids"]) != ids_before or members != members_before:
        await bot.save()
    for uid in {a["uid"] for a in actions}:
        names.setdefault(uid, f"<@{uid}>")
    return {"actions": actions, "problems": problems, "names": names, "leaving": leaving}


def describe(plan):
    lines = [f"• 👢 {plan['names'][uid]}: **кик с основного сервера, на остальных снятие ролей**" for uid in plan["leaving"]]
    for a in plan["actions"]:
        guild = bot.get_guild(a["gid"])
        who = plan["names"].get(a["uid"], f"<@{a['uid']}>")

        def role_name(x):
            role = guild.get_role(x)
            return role.name if role else f"роль {x}"

        parts = ([f"+{role_name(x)}" for x in sorted(a["add"])] + [f"−{role_name(x)}" for x in sorted(a["rem"])])
        if a["gone"]:
            parts = ["нет на сервере, запись сбросится"]
        lines.append(f"• {who} — {guild.name}: {', '.join(parts)}")
    return lines + plan["problems"]


def kick_guild():
    """Сервер, с которого убранных из таблицы кикают. На остальных только снимают роли."""
    return int(os.getenv("KICK_GUILD_ID") or CONTROL_GUILD_ID)


async def kick(uid, who):
    """Убранный из таблицы: кик с одного сервера, на остальных снимаются роли из правил.
    Если где-то не вышло, человек остаётся в учёте для повтора."""
    s = bot.cfg["sync"]
    done, failed = [], []
    for guild in bot.guilds:
        expel = guild.id == kick_guild()
        try:
            member = await guild.fetch_member(uid)
            if member.bot or uid == guild.owner_id:
                done.append(f"⚠️ {who} — {guild.name}: владельца сервера или бота трогать нельзя")
                continue
            if expel:
                await member.kick(reason="Убран из таблицы кураторов")
                done.append(f"👢 {who} — {guild.name}: кикнут")
            else:
                ids = {r for per in s["rules"].values() for r in per.get(str(guild.id), [])}
                ids |= set(s["granted"].get(str(uid), {}).get(str(guild.id), []))
                roles = [r for r in member.roles if r.id in ids and not r.managed]
                if roles:
                    await member.remove_roles(*roles, reason="Убран из таблицы кураторов")
                    done.append(f"✅ {who} — {guild.name}: сняты роли {', '.join(r.name for r in roles)}")
        except discord.NotFound:
            record(uid, guild.id, [])
            continue
        except discord.Forbidden:
            failed.append(f"❌ {who} — {guild.name}: нет прав (кик или управление ролями, "
                          f"роль бота должна быть выше)")
        except discord.HTTPException as ex:
            failed.append(f"❌ {who} — {guild.name}: {ex.text}")
        else:
            record(uid, guild.id, [])
        await asyncio.sleep(0.4)
    if not failed:
        s["members"].pop(str(uid), None)
        s["missing"].pop(str(uid), None)
    return done + failed


async def execute(plan, kicks=()):
    """Применяет план и кикает перечисленных. Возвращает строки отчёта."""
    async with lock:
        report = []
        for a in plan["actions"]:
            uid, gid = a["uid"], a["gid"]
            guild = bot.get_guild(gid)
            who = plan["names"].get(uid, f"<@{uid}>")
            if a["gone"]:
                record(uid, gid, [])
                continue
            try:
                member = await guild.fetch_member(uid)
            except discord.NotFound:
                report.append(f"⚠️ {who}: нет на сервере {guild.name}")
                record(uid, gid, [])
                continue
            except discord.HTTPException as ex:
                report.append(f"❌ {who} — {guild.name}: {ex.text}")
                continue
            add = [r for r in (guild.get_role(x) for x in a["add"]) if r and not r.managed]
            rem = [r for r in (guild.get_role(x) for x in a["rem"]) if r and not r.managed]
            try:
                if add:
                    await member.add_roles(*add, reason="Таблица кураторов")
                if rem:
                    await member.remove_roles(*rem, reason="Таблица кураторов")
            except discord.Forbidden:
                report.append(f"❌ {who} — {guild.name}: нет прав (нужно право «Управлять ролями», "
                              f"роль бота должна стоять выше выдаваемых ролей)")
                continue
            except discord.HTTPException as ex:
                report.append(f"❌ {who} — {guild.name}: {ex.text}")
                continue
            have = set(bot.cfg["sync"]["granted"].get(str(uid), {}).get(str(gid), []))
            record(uid, gid, (have | {r.id for r in add}) - set(a["rem"]))
            parts = [f"+{r.name}" for r in add] + [f"−{r.name}" for r in rem]
            report.append(f"✅ {who} — {guild.name}: {', '.join(parts) or 'без изменений'}")
            await asyncio.sleep(0.4)
        for uid in kicks:
            report += await kick(uid, plan["names"].get(uid, f"<@{uid}>"))
        await bot.save()
        return report


async def post(lines):
    """Отчёт в канал управления, кусками до 1900 символов."""
    channel = await bot.fetch_channel(CONTROL_CHANNEL_ID)
    chunk = ""
    for line in lines:
        if len(chunk) + len(line) + 1 > 1900:
            await channel.send(chunk, allowed_mentions=discord.AllowedMentions.none())
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        await channel.send(chunk, allowed_mentions=discord.AllowedMentions.none())


async def tick():
    """Автосинхронизация: каждые 3 минуты по записи бота, раз в час — полная сверка с серверами."""
    s = bot.cfg["sync"]
    full = s["runs"] % 20 == 0
    s["runs"] += 1
    try:
        plan = await compute(full)
    except RuntimeError as ex:
        lines = [f"❌ Роли из таблицы: {ex}"]
    else:
        before = s.setdefault("missing", {})
        missing = {str(u): before.get(str(u), 0) + 1 for u in plan["leaving"]}
        s["missing"] = missing
        due, notes = [], []
        if len(plan["leaving"]) > MAX_KICKS:
            notes = [f"🛑 Из таблицы пропали сразу {len(plan['leaving'])} чел., никого не кикаю. Если это не ошибка: "
                     f"«Роли из таблицы» → «Предпросмотр и применение»."]
        else:
            due = [u for u in plan["leaving"] if missing[str(u)] >= 2]
            notes = [f"⏳ {plan['names'][u]}: нет в таблице, кикну при следующей проверке"
                     for u in plan["leaving"] if u not in due]
        report = await execute(plan, due) if plan["actions"] or due else []
        if missing != before and not (plan["actions"] or due):
            await bot.save()
        lines = report + notes + plan["problems"]
    sig = "\n".join(lines)
    if lines and sig != last["sig"]:
        await post(["**Роли из таблицы**"] + lines)
    last["sig"] = sig
