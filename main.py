import asyncio
import html
import json
import logging
import os
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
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

FIELDS = ["version", "workupload", "yandex", "file"]
KEYS = {"version": "version", "workupload": "workupload", "yandex": "yandex", "file": "file_id"}
PROMPTS = {
    "version": "Версия чита:",
    "workupload": "Ссылка WorkUpload:",
    "yandex": "Ссылка Яндекс:",
    "file": "Файл чита (документом):",
}
LABELS = {"version": "Версия", "workupload": "WorkUpload", "yandex": "Яндекс", "file": "Файл"}

esc = html.escape


class Storage:
    def __init__(self, path):
        self.path = path
        self.data = {"versions": {}, "current": None, "users": [], "next_id": 1}
        if path.exists():
            self.data = json.loads(path.read_text("utf-8"))

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(self.path)

    def add_user(self, uid):
        if uid not in self.data["users"]:
            self.data["users"].append(uid)
            self.save()

    def users(self):
        return list(self.data["users"])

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


async def deliver(bot, chat_id):
    v = storage.current()
    if not v:
        await bot.send_message(chat_id, "Версия пока не загружена.")
        return
    text = build_text(v)
    if v.get("file_id"):
        try:
            await bot.send_document(chat_id, v["file_id"], caption=text)
            return
        except TelegramAPIError:
            pass
    await bot.send_message(chat_id, text)


def sub_kb():
    b = InlineKeyboardBuilder()
    b.button(text="Подписаться", url=f"https://t.me/{CHANNEL.lstrip('@')}")
    b.button(text="Проверить подписку", callback_data="check")
    b.adjust(1)
    return b.as_markup()


def download_kb():
    b = InlineKeyboardBuilder()
    b.button(text="Скачать", callback_data="download")
    return b.as_markup()


async def send_safe(bot, uid):
    for _ in range(2):
        try:
            await bot.send_message(uid, UPDATE_TEXT, reply_markup=download_kb())
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except TelegramAPIError:
            return False
    return False


async def broadcast(bot):
    ok = 0
    fail = 0
    for uid in storage.users():
        if await send_safe(bot, uid):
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
    await deliver(bot, message.chat.id)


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
    await deliver(bot, cb.message.chat.id)


admin = Router()
admin.message.filter(F.from_user.id == OWNER_ID)
admin.callback_query.filter(F.from_user.id == OWNER_ID)


class Edit(StatesGroup):
    waiting = State()


def menu_kb():
    b = InlineKeyboardBuilder()
    b.button(text="Новая версия", callback_data="new")
    b.button(text="Версии", callback_data="list")
    b.adjust(1)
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
    d = data["draft"]
    file_state = "есть" if d.get("file_id") else "нет"
    text = f"{build_text(d)}\nФайл: {file_state}\n\nОбновить версию?"
    b = InlineKeyboardBuilder()
    for f in FIELDS:
        b.button(text=LABELS[f], callback_data=f"pe:{f}")
    b.button(text="Да", callback_data="yes:1")
    b.button(text="Без рассылки", callback_data="yes:0")
    b.button(text="Отменить", callback_data="cancel")
    b.adjust(2, 2, 2, 1)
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


@admin.callback_query(F.data == "new")
async def cb_new(cb, state):
    await state.clear()
    draft = {"version": None, "workupload": None, "yandex": None, "file_id": None}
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
        if field != "version" and not text.startswith(("http://", "https://")):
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
        spawn(broadcast(bot))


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
        f"{build_text(v)}\nФайл: {'есть' if v.get('file_id') else 'нет'}\n"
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
        spawn(broadcast(bot))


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
