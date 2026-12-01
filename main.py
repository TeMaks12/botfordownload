import asyncio
import html
import json
import logging
import os
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID"))
CHANNEL = os.getenv("CHANNEL", "@Reaper_DLC")
MC_VERSION = os.getenv("MC_VERSION", "1.21.4 fabric")
DATA_FILE = Path(os.getenv("DATA_FILE", "data.json"))

UPDATE_TEXT = "Вышло новое обновление нашего чита."

FIELDS = ["version", "workupload", "yandex", "file", "changelog"]
KEYS = {
    "version": "version",
    "workupload": "workupload",
    "yandex": "yandex",
    "file": "file_id",
    "changelog": "changelog",
}
PROMPTS = {
    "version": "Версия чита:",
    "workupload": "Ссылка WorkUpload:",
    "yandex": "Ссылка Яндекс:",
    "file": "Файл чита:",
    "changelog": "Что нового (текст):",
}
LABELS = {
    "version": "Версия",
    "workupload": "WorkUpload",
    "yandex": "Яндекс",
    "file": "Файл",
    "changelog": "Changelog",
}

esc = html.escape


class Storage:
    def __init__(self, path):
        self.path = path
        self.data = {"versions": {}, "current": None, "users": {}, "downloads": [], "next_id": 1}
        if path.exists():
            self.data.update(json.loads(path.read_text("utf-8")))
        if isinstance(self.data["users"], list):
            self.data["users"] = {str(u): 0 for u in self.data["users"]}

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(self.path)

    def add_user(self, uid):
        key = str(uid)
        if key not in self.data["users"]:
            self.data["users"][key] = int(time.time())
            self.save()

    def users(self):
        return [int(k) for k in self.data["users"]]

    def log_download(self, uid, vid, name):
        self.data["downloads"].append([uid, vid, name, int(time.time())])
        self.save()

    def stats(self):
        now = int(time.time())
        day = now - 86400
        week = now - 604800
        joined = list(self.data["users"].values())
        dl = self.data["downloads"]
        per = {}
        for _, vid, name, _ in dl:
            per.setdefault(vid, [name, 0])[1] += 1
        return {
            "users": len(joined),
            "users_day": sum(1 for t in joined if t >= day),
            "users_week": sum(1 for t in joined if t >= week),
            "dl": len(dl),
            "dl_day": sum(1 for d in dl if d[3] >= day),
            "dl_week": sum(1 for d in dl if d[3] >= week),
            "unique": len({d[0] for d in dl}),
            "per": sorted(per.values(), key=lambda x: -x[1]),
            "versions": len(self.data["versions"]),
        }

    def current_id(self):
        return self.data["current"]

    def current(self):
        vid = self.data["current"]
        return self.data["versions"].get(vid) if vid else None

    def get(self, vid):
        return self.data["versions"].get(vid)

    def put(self, draft, vid=None):
        if vid is None:
            vid = str(self.data["next_id"])
            self.data["next_id"] += 1
            draft["created"] = datetime.now().strftime("%d.%m.%Y %H:%M")
            self.data["current"] = vid
        self.data["versions"][vid] = draft
        self.save()
        return vid

    def set_current(self, vid):
        self.data["current"] = vid
        self.save()

    def delete(self, vid):
        self.data["versions"].pop(vid, None)
        if self.data["current"] == vid:
            ids = sorted(self.data["versions"], key=int)
            self.data["current"] = ids[-1] if ids else None
        self.save()


storage = Storage(DATA_FILE)
tasks = set()


def build_text(v):
    lines = [f"Версия майнкрафта: {esc(MC_VERSION)}.", f"Версия чита: {esc(v['version'])}"]
    links = []
    if v.get("workupload"):
        links.append(f'WorkUpload: <a href="{esc(v["workupload"])}">Скачать</a>')
    if v.get("yandex"):
        links.append(f'Яндекс: <a href="{esc(v["yandex"])}">Скачать</a>')
    if links:
        lines += ["", "Ссылки на скачивания:", *links]
    return "\n".join(lines)


def admin_text(v):
    text = build_text(v) + f"\nФайл: {'есть' if v.get('file_id') else 'нет'}"
    cl = v.get("changelog")
    if cl:
        short = cl if len(cl) <= 300 else cl[:300] + "…"
        text += f"\nChangelog: {esc(short)}"
    else:
        text += "\nChangelog: нет"
    return text


def chunks(text, size=4000):
    out = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        if cut <= 0:
            cut = size
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    out.append(text)
    return out


async def is_allowed(bot, uid):
    if uid == OWNER_ID:
        return True
    try:
        member = await bot.get_chat_member(CHANNEL, uid)
    except TelegramAPIError:
        return False
    if member.status in ("creator", "administrator", "member"):
        return True
    return member.status == "restricted" and getattr(member, "is_member", False)


async def deliver(bot, chat_id, uid):
    v = storage.current()
    if not v:
        await bot.send_message(chat_id, "Версия пока не загружена.")
        return
    text = build_text(v)
    sent = False
    if v.get("file_id"):
        try:
            await bot.send_document(chat_id, v["file_id"], caption=text)
            sent = True
        except TelegramAPIError:
            pass
    if not sent:
        await bot.send_message(chat_id, text)
    if uid != OWNER_ID:
        storage.log_download(uid, storage.current_id(), v["version"])


def sub_kb():
    b = InlineKeyboardBuilder()
    b.button(text="Подписаться", url=f"https://t.me/{CHANNEL.lstrip('@')}")
    b.button(text="Проверить подписку", callback_data="check")
    b.adjust(1)
    return b.as_markup()


def update_kb(vid):
    b = InlineKeyboardBuilder()
    b.button(text="Скачать", callback_data="download")
    v = storage.get(vid)
    if v and v.get("changelog"):
        b.button(text="Что нового", callback_data=f"log:{vid}")
    b.adjust(2)
    return b.as_markup()


async def send_safe(bot, uid, text, kb):
    for _ in range(2):
        try:
            await bot.send_message(uid, text, reply_markup=kb)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except TelegramAPIError:
            return False
    return False


async def broadcast(bot, text, kb):
    ok = 0
    fail = 0
    for uid in storage.users():
        if await send_safe(bot, uid, text, kb):
            ok += 1
        else:
            fail += 1
        await asyncio.sleep(0.05)
    with suppress(TelegramAPIError):
        await bot.send_message(OWNER_ID, f"Рассылка завершена: доставлено {ok}, ошибок {fail}.")


def spawn(coro):
    t = asyncio.create_task(coro)
    tasks.add(t)
    t.add_done_callback(tasks.discard)


async def show(event, text, kb=None):
    if isinstance(event, CallbackQuery):
        with suppress(TelegramAPIError):
            await event.message.edit_text(text, reply_markup=kb)
            return
        await event.message.answer(text, reply_markup=kb)
    else:
        await event.answer(text, reply_markup=kb)


user = Router()


@user.message(CommandStart())
async def cmd_start(message, bot, state):
    await state.clear()
    storage.add_user(message.from_user.id)
    if not await is_allowed(bot, message.from_user.id):
        await message.answer("Для использования бота подпишитесь на канал.", reply_markup=sub_kb())
        return
    await deliver(bot, message.chat.id, message.from_user.id)


@user.callback_query(F.data.in_({"check", "download"}))
async def cb_access(cb, bot):
    storage.add_user(cb.from_user.id)
    if not await is_allowed(bot, cb.from_user.id):
        await cb.answer("Подписка не найдена.", show_alert=True)
        return
    await cb.answer()
    if cb.data == "check":
        with suppress(TelegramAPIError):
            await cb.message.delete()
    await deliver(bot, cb.message.chat.id, cb.from_user.id)


@user.callback_query(F.data.startswith("log:"))
async def cb_log(cb, bot):
    if not await is_allowed(bot, cb.from_user.id):
        await cb.answer("Подписка не найдена.", show_alert=True)
        return
    await cb.answer()
    v = storage.get(cb.data.split(":")[1]) or storage.current()
    if not v or not v.get("changelog"):
        await cb.message.answer("Список изменений не указан.")
        return
    raw = f"Что нового в {v['version']}:\n\n{v['changelog']}"
    for part in chunks(raw):
        await cb.message.answer(esc(part))


admin = Router()
admin.message.filter(F.from_user.id == OWNER_ID)
admin.callback_query.filter(F.from_user.id == OWNER_ID)


class Edit(StatesGroup):
    waiting = State()


class Bc(StatesGroup):
    text = State()


def menu_kb():
    b = InlineKeyboardBuilder()
    b.button(text="Новая версия", callback_data="new")
    b.button(text="Версии", callback_data="list")
    b.button(text="Рассылка", callback_data="bc")
    b.button(text="Статистика", callback_data="stats")
    b.adjust(2)
    return b.as_markup()


async def ask(event, state, field):
    data = await state.get_data()
    await state.set_state(Edit.waiting)
    await state.update_data(field=field)
    b = InlineKeyboardBuilder()
    if field != "version":
        b.button(text="Пропустить" if data.get("wizard") else "Убрать", callback_data="skip")
    b.button(text="Отмена", callback_data="cancel")
    b.adjust(2)
    await show(event, PROMPTS[field], b.as_markup())


async def preview(event, state):
    data = await state.get_data()
    text = f"{admin_text(data['draft'])}\n\nОбновить версию?"
    b = InlineKeyboardBuilder()
    for f in FIELDS:
        b.button(text=LABELS[f], callback_data=f"pe:{f}")
    b.button(text="Да", callback_data="yes:1")
    b.button(text="Без рассылки", callback_data="yes:0")
    b.button(text="Отменить", callback_data="cancel")
    b.adjust(2, 2, 1, 2, 1)
    await show(event, text, b.as_markup())


async def advance(event, state):
    data = await state.get_data()
    if data.get("wizard"):
        i = FIELDS.index(data["field"]) + 1
        if i < len(FIELDS):
            await ask(event, state, FIELDS[i])
            return
        await state.update_data(wizard=False)
    await state.set_state(None)
    await preview(event, state)


@admin.message(Command("admin"))
async def cmd_admin(message, state):
    await state.clear()
    await message.answer("Админ-панель", reply_markup=menu_kb())


@admin.callback_query(F.data.in_({"menu", "cancel"}))
async def cb_menu(cb, state):
    await state.clear()
    await show(cb, "Админ-панель", menu_kb())
    await cb.answer()


@admin.callback_query(F.data == "stats")
async def cb_stats(cb):
    s = storage.stats()
    lines = [
        "Статистика",
        "",
        f"Пользователей: {s['users']}",
        f"Новых за 24ч: {s['users_day']}, за 7д: {s['users_week']}",
        "",
        f"Скачиваний: {s['dl']}",
        f"За 24ч: {s['dl_day']}, за 7д: {s['dl_week']}",
        f"Уникальных скачавших: {s['unique']}",
        f"Версий в базе: {s['versions']}",
    ]
    if s["per"]:
        lines += ["", "По версиям:"]
        lines += [f"{esc(name)} — {count}" for name, count in s["per"][:15]]
    lines += ["", f"Обновлено: {datetime.now().strftime('%H:%M:%S')}"]
    b = InlineKeyboardBuilder()
    b.button(text="Обновить", callback_data="stats")
    b.button(text="Назад", callback_data="menu")
    b.adjust(2)
    await show(cb, "\n".join(lines), b.as_markup())
    await cb.answer()


@admin.callback_query(F.data == "bc")
async def cb_bc(cb, state):
    await state.clear()
    await state.set_state(Bc.text)
    b = InlineKeyboardBuilder()
    b.button(text="Отмена", callback_data="cancel")
    await show(cb, "Текст рассылки (поддерживается форматирование Telegram):", b.as_markup())
    await cb.answer()


@admin.message(Bc.text)
async def on_bc_text(message, state):
    if not message.text:
        await message.answer("Нужен текст.")
        return
    if len(message.text) > 3500:
        await message.answer("Слишком длинный текст (максимум 3500 символов).")
        return
    await state.update_data(bc_text=message.html_text)
    await state.set_state(None)
    await message.answer(message.html_text)
    b = InlineKeyboardBuilder()
    b.button(text="Да", callback_data="bcok")
    b.button(text="Отменить", callback_data="cancel")
    b.adjust(2)
    await message.answer(f"Отправить {len(storage.users())} пользователям?", reply_markup=b.as_markup())


@admin.callback_query(F.data == "bcok")
async def cb_bcok(cb, state, bot):
    data = await state.get_data()
    text = data.get("bc_text")
    if not text:
        await cb.answer("Сессия устарела.", show_alert=True)
        return
    await state.clear()
    await show(cb, "Рассылка запущена.", menu_kb())
    await cb.answer()
    spawn(broadcast(bot, text, None))


@admin.callback_query(F.data == "new")
async def cb_new(cb, state):
    await state.clear()
    draft = {"version": None, "workupload": None, "yandex": None, "file_id": None, "changelog": None}
    await state.update_data(draft=draft, target=None, wizard=True)
    await ask(cb, state, "version")
    await cb.answer()


@admin.callback_query(Edit.waiting, F.data == "skip")
async def cb_skip(cb, state):
    data = await state.get_data()
    field = data["field"]
    if field != "version":
        draft = data["draft"]
        draft[KEYS[field]] = None
        await state.update_data(draft=draft)
    await advance(cb, state)
    await cb.answer()


@admin.message(Edit.waiting)
async def on_input(message, state):
    data = await state.get_data()
    field = data["field"]
    draft = data["draft"]
    if field == "file":
        if not message.document:
            await message.answer("Отправьте файл документом.")
            return
        draft["file_id"] = message.document.file_id
    else:
        text = (message.text or "").strip()
        if not text:
            await message.answer("Нужен текст.")
            return
        if field in ("workupload", "yandex") and not text.startswith(("http://", "https://")):
            await message.answer("Нужна ссылка (http/https).")
            return
        draft[KEYS[field]] = text
    await state.update_data(draft=draft)
    await advance(message, state)


@admin.callback_query(F.data.startswith("pe:"))
async def cb_pe(cb, state):
    data = await state.get_data()
    if not data.get("draft"):
        await cb.answer("Сессия устарела.", show_alert=True)
        return
    await state.update_data(wizard=False)
    await ask(cb, state, cb.data.split(":")[1])
    await cb.answer()


@admin.callback_query(F.data.startswith("yes:"))
async def cb_yes(cb, state, bot):
    data = await state.get_data()
    draft = data.get("draft")
    if not draft:
        await cb.answer("Сессия устарела.", show_alert=True)
        return
    notify = cb.data == "yes:1"
    vid = storage.put(draft, data.get("target"))
    await state.clear()
    send = notify and storage.current_id() == vid
    await show(cb, "Сохранено." + (" Рассылка запущена." if send else ""), menu_kb())
    await cb.answer()
    if send:
        spawn(broadcast(bot, UPDATE_TEXT, update_kb(vid)))


@admin.callback_query(F.data == "list")
async def cb_list(cb):
    versions = storage.data["versions"]
    if not versions:
        await show(cb, "Версий нет.", menu_kb())
        await cb.answer()
        return
    b = InlineKeyboardBuilder()
    for vid in sorted(versions, key=int, reverse=True):
        mark = "✅ " if vid == storage.current_id() else ""
        b.button(text=f"{mark}{versions[vid]['version']}", callback_data=f"ver:{vid}")
    b.button(text="Назад", callback_data="menu")
    b.adjust(1)
    await show(cb, "Версии:", b.as_markup())
    await cb.answer()


@admin.callback_query(F.data.startswith("ver:"))
async def cb_ver(cb):
    vid = cb.data.split(":")[1]
    v = storage.get(vid)
    if not v:
        await cb.answer("Не найдено.", show_alert=True)
        return
    is_cur = vid == storage.current_id()
    text = (
        f"{admin_text(v)}\n"
        f"Создана: {v.get('created', '-')}\nСтатус: {'текущая' if is_cur else 'архив'}"
    )
    b = InlineKeyboardBuilder()
    b.button(text="Изменить", callback_data=f"edit:{vid}")
    if not is_cur:
        b.button(text="Сделать текущей", callback_data=f"cur:{vid}")
    b.button(text="Удалить", callback_data=f"del:{vid}")
    b.button(text="Назад", callback_data="list")
    b.adjust(2, 2)
    await show(cb, text, b.as_markup())
    await cb.answer()


@admin.callback_query(F.data.startswith("edit:"))
async def cb_edit(cb, state):
    vid = cb.data.split(":")[1]
    v = storage.get(vid)
    if not v:
        await cb.answer("Не найдено.", show_alert=True)
        return
    await state.clear()
    await state.update_data(draft=dict(v), target=vid, wizard=False)
    await preview(cb, state)
    await cb.answer()


@admin.callback_query(F.data.startswith("cur:"))
async def cb_cur(cb):
    vid = cb.data.split(":")[1]
    v = storage.get(vid)
    if not v:
        await cb.answer("Не найдено.", show_alert=True)
        return
    b = InlineKeyboardBuilder()
    b.button(text="Да", callback_data=f"curok:{vid}:1")
    b.button(text="Без рассылки", callback_data=f"curok:{vid}:0")
    b.button(text="Отменить", callback_data=f"ver:{vid}")
    b.adjust(2, 1)
    await show(cb, f"Сделать текущей {esc(v['version'])}?\n\nОбновить версию?", b.as_markup())
    await cb.answer()


@admin.callback_query(F.data.startswith("curok:"))
async def cb_curok(cb, bot):
    _, vid, flag = cb.data.split(":")
    if not storage.get(vid):
        await cb.answer("Не найдено.", show_alert=True)
        return
    storage.set_current(vid)
    await show(cb, "Сохранено." + (" Рассылка запущена." if flag == "1" else ""), menu_kb())
    await cb.answer()
    if flag == "1":
        spawn(broadcast(bot, UPDATE_TEXT, update_kb(vid)))


@admin.callback_query(F.data.startswith("del:"))
async def cb_del(cb):
    vid = cb.data.split(":")[1]
    v = storage.get(vid)
    if not v:
        await cb.answer("Не найдено.", show_alert=True)
        return
    b = InlineKeyboardBuilder()
    b.button(text="Да", callback_data=f"delok:{vid}")
    b.button(text="Отменить", callback_data=f"ver:{vid}")
    b.adjust(2)
    await show(cb, f"Удалить версию {esc(v['version'])}?", b.as_markup())
    await cb.answer()


@admin.callback_query(F.data.startswith("delok:"))
async def cb_delok(cb):
    storage.delete(cb.data.split(":")[1])
    await show(cb, "Удалено.", menu_kb())
    await cb.answer()


async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(
        BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_routers(user, admin)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
