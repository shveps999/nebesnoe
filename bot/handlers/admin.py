import asyncio
import io
import logging
from datetime import datetime
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command, StateFilter
from aiogram.types import BufferedInputFile
from aiogram.exceptions import TelegramBadRequest
from bot.keyboards import (
    get_main_menu_inline, get_clear_all_confirm_keyboard,
    get_broadcast_cancel_keyboard, get_broadcast_audience_keyboard,
    get_multiselect_keyboard, get_update_list_confirm_keyboard,
    get_cancel_keyboard, get_announce_keyboard, get_announce_confirm_keyboard,
    get_wipe_confirm_keyboard
)
from bot.database import (
    get_pending_profiles, get_approved_profiles, update_profile_status, get_profile_by_id,
    get_all_approved_with_photos, delete_all_approved_profiles,
    get_all_user_tg_ids, get_approved_user_tg_ids, get_user_tg_ids_without_profile,
    reset_event_list, get_all_profiles_full, get_all_consented
)
from bot.s3_storage import delete_multiple_photos_from_s3
from bot.config import ADMIN_ID, MODERATION_CHAT_ID
from bot.categories import (
    OCCUPATIONS, LOOKING, OCCUPATIONS_PLAIN, LOOKING_PLAIN, parse_keys, labels
)
from bot.settings import (
    is_event_enabled, get_event_label, set_event_enabled,
    set_event_label, normalize_event_label, MAX_LABEL_LEN,
    get_menu_media, set_menu_media, clear_menu_media
)
from bot.announce_db import save_announce_message
from bot.user_reset import wipe_user, collect_user_summary, find_tg_id_by_username
from bot.handlers.profile import escape_markdown
from bot.handlers.start import (
    send_menu_message, send_main_menu, clear_interactive_screens
)

logger = logging.getLogger(__name__)
router = Router()

ANNOUNCE_MAX = 700


class AdminEdit(StatesGroup):
    comment = State()


class BroadcastForm(StatesGroup):
    message = State()
    audience = State()


class EventDateForm(StatesGroup):
    label = State()


class AnnounceForm(StatesGroup):
    text = State()
    media = State()
    confirm = State()


class MenuMediaForm(StatesGroup):
    media = State()


# ============================================
# РЕЖИМ ИВЕНТА
# ============================================

def _event_status_text() -> str:
    if is_event_enabled():
        mode = "🟢 Ивент ВКЛЮЧЁН"
        detail = "В меню есть «⚡️ Записаться в список гостей» и «👁 Кто будет на вечеринке»."
    else:
        mode = "🌙 Ивент ВЫКЛЮЧЕН"
        detail = "В меню только сообщество и анкеты."
    media_id, kind = get_menu_media()
    media_line = f"🎞 Медиа над меню: {'да (' + kind + ')' if media_id else 'нет'}"
    return (
        f"{mode}\n"
        f"📅 Дата: **{escape_markdown(get_event_label())}**\n"
        f"{media_line}\n\n"
        f"{detail}\n\n"
        f"Команды:\n"
        f"/event\\_on — включить ивент\n"
        f"/event\\_off — выключить\n"
        f"/set\\_date 22.01 — сменить дату\n"
        f"/announce — анонс с кнопкой «Иду»\n"
        f"/menu\\_gif — гифка над меню\n"
        f"/update\\_list — очистить список гостей"
    )


@router.message(Command("event_on"), F.from_user.id == ADMIN_ID)
async def cmd_event_on(message: types.Message, bot: Bot):
    changed = set_event_enabled(True)
    head = "✅ Ивент включён." if changed else "ℹ️ Ивент уже был включён."
    await message.answer(f"{head}\n\n{_event_status_text()}", parse_mode="Markdown")
    await send_main_menu(message, bot, message.from_user.id)
    logger.info(f"Admin {message.from_user.id} -> event_on")


@router.message(Command("event_off"), F.from_user.id == ADMIN_ID)
async def cmd_event_off(message: types.Message, bot: Bot):
    changed = set_event_enabled(False)
    head = "🌙 Ивент выключен." if changed else "ℹ️ Ивент уже был выключен."
    await message.answer(
        f"{head}\n\n{_event_status_text()}\n\n"
        f"Отметки «иду» в базе сохранены. Обнулить гостей — /update\\_list.",
        parse_mode="Markdown"
    )
    await send_main_menu(message, bot, message.from_user.id)
    logger.info(f"Admin {message.from_user.id} -> event_off")


@router.message(Command("event"), F.from_user.id == ADMIN_ID)
async def cmd_event(message: types.Message, bot: Bot):
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip().lower() if len(parts) > 1 else ""
    if arg in ("on", "вкл", "включить"):
        await cmd_event_on(message, bot)
        return
    if arg in ("off", "выкл", "выключить"):
        await cmd_event_off(message, bot)
        return
    await message.answer(_event_status_text(), parse_mode="Markdown")
    await send_main_menu(message, bot, message.from_user.id)


@router.message(Command("set_date"), F.from_user.id == ADMIN_ID)
async def cmd_set_date(message: types.Message, state: FSMContext, bot: Bot):
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if not arg:
        msg = await message.answer(
            f"📅 Текущая дата: **{escape_markdown(get_event_label())}**\n\n"
            f"Пришли новую дату (до {MAX_LABEL_LEN} символов): `22.01` или `22 января`.\n"
            f"Или сразу: /set\\_date 22.01",
            parse_mode="Markdown", reply_markup=get_cancel_keyboard()
        )
        await state.update_data(last_message_id=msg.message_id)
        await state.set_state(EventDateForm.label)
        return
    await _apply_date(message, state, bot, arg)


@router.message(EventDateForm.label, F.text)
async def process_event_date(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get("last_message_id"):
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=data["last_message_id"])
        except Exception:
            pass
    await _apply_date(message, state, bot, message.text)


async def _apply_date(message: types.Message, state: FSMContext, bot: Bot, raw: str):
    clean = normalize_event_label(raw)
    if not clean:
        msg = await message.answer("❌ Пустая или недопустимая дата. Например: **22.01**",
                                   parse_mode="Markdown", reply_markup=get_cancel_keyboard())
        await state.update_data(last_message_id=msg.message_id)
        await state.set_state(EventDateForm.label)
        return
    old = get_event_label()
    set_event_label(clean)
    await state.clear()
    extra = "" if is_event_enabled() else "\n\n🌙 Ивент выключен — дата сохранена, кнопки появятся после /event\\_on."
    await message.answer(
        f"✅ Дата обновлена: **{escape_markdown(old)}** → **{escape_markdown(clean)}**{extra}",
        parse_mode="Markdown"
    )
    await send_main_menu(message, bot, message.from_user.id)
    logger.info(f"Admin set event date: {old} -> {clean}")


# ============================================
# ГИФКА НАД МЕНЮ: /menu_gif
# ============================================

@router.message(Command("menu_gif"), F.from_user.id == ADMIN_ID)
async def cmd_menu_gif(message: types.Message, state: FSMContext, bot: Bot):
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip().lower() if len(parts) > 1 else ""

    if arg in ("off", "выкл", "убрать", "remove", "нет"):
        had = clear_menu_media()
        await message.answer(
            "✅ Гифка над меню убрана." if had else "ℹ️ Гифки и так не было.",
            parse_mode=None
        )
        await send_main_menu(message, bot, message.from_user.id)
        return

    media_id, kind = get_menu_media()
    status = f"Сейчас: **{'задана (' + kind + ')' if media_id else 'не задана'}**"
    msg = await message.answer(
        f"🎞 **Медиа над меню**\n\n{status}\n\n"
        f"Пришли **GIF** или **фото** — оно будет висеть прямо над главным меню "
        f"у всех пользователей, при каждом вызове меню.\n\n"
        f"⚠️ GIF отправляй именно как гифку (не файлом/документом).\n"
        f"Убрать: /menu\\_gif off",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(MenuMediaForm.media)


@router.message(MenuMediaForm.media, F.animation | F.photo)
async def menu_gif_set(message: types.Message, state: FSMContext, bot: Bot):
    if message.animation:
        file_id, kind = message.animation.file_id, "animation"
    else:
        file_id, kind = message.photo[-1].file_id, "photo"

    data = await state.get_data()
    if data.get("last_message_id"):
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=data["last_message_id"])
        except Exception:
            pass
    try:
        await message.delete()
    except Exception:
        pass

    set_menu_media(file_id, kind)
    await state.clear()
    await message.answer(
        f"✅ Медиа над меню сохранено ({'GIF' if kind == 'animation' else 'фото'}). "
        f"Смотри, как выглядит:",
        parse_mode=None
    )
    await send_main_menu(message, bot, message.from_user.id)
    logger.info(f"Admin set menu media: {kind}")


@router.message(MenuMediaForm.media)
async def menu_gif_wrong(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get("last_message_id"):
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=data["last_message_id"])
        except Exception:
            pass
    msg = await message.answer(
        "❌ Нужен **GIF** или **фото** (не файл и не текст).\n\n"
        "Пришли медиа или убери его: /menu\\_gif off",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)


# ============================================
# АНОНС: /announce (текст + медиа)
# ============================================

async def _deliver_announce(bot: Bot, chat_id: int, text: str,
                            media_id, kind, kb):
    """Отправить анонс: с медиа (caption) или текстом. Markdown с фоллбэком."""
    if media_id:
        sender = bot.send_photo if kind == "photo" else bot.send_animation
        key = "photo" if kind == "photo" else "animation"
        try:
            return await sender(chat_id=chat_id, caption=text, parse_mode="Markdown",
                                reply_markup=kb, **{key: media_id})
        except TelegramBadRequest:
            return await sender(chat_id=chat_id, caption=text, parse_mode=None,
                                reply_markup=kb, **{key: media_id})
    try:
        return await bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown",
                                      reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest:
        return await bot.send_message(chat_id=chat_id, text=text, parse_mode=None,
                                      reply_markup=kb, disable_web_page_preview=True)


@router.message(Command("announce"), F.from_user.id == ADMIN_ID)
async def cmd_announce(message: types.Message, state: FSMContext, bot: Bot):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1 and parts[1].strip():
        text = parts[1].strip()
        if len(text) > ANNOUNCE_MAX:
            await message.answer(f"❌ Длиннее {ANNOUNCE_MAX} символов — сократи.", parse_mode=None)
            return
        await state.update_data(announce_text=text, announce_media=None, announce_kind=None)
        await _ask_announce_media(message, state)
        return

    msg = await message.answer(
        "📣 **Анонс вечеринки**\n\n"
        "Шаг 1/3. Пришли короткий текст анонса.\n\n"
        f"Дата сейчас: **{escape_markdown(get_event_label())}** (меняется /set\\_date)\n"
        f"Можно сразу: `/announce Вечеринка 22.01, сбор в 19:00`",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(AnnounceForm.text)


@router.message(AnnounceForm.text, F.text)
async def announce_text(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get("last_message_id"):
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=data["last_message_id"])
        except Exception:
            pass

    text = (message.text or "").strip()
    if text == "/cancel":
        await state.clear()
        await send_menu_message(bot, message.from_user.id, "❌ Анонс отменён.", parse_mode=None)
        return
    if not text:
        await _ask_announce_text_again(message, state, "❌ Пустой текст.")
        return
    if len(text) > ANNOUNCE_MAX:
        await _ask_announce_text_again(message, state,
                                       f"❌ Слишком длинно (больше {ANNOUNCE_MAX} символов). Это тизер, сократи.")
        return

    await state.update_data(announce_text=text, announce_media=None, announce_kind=None)
    await _ask_announce_media(message, state)


async def _ask_announce_text_again(message: types.Message, state: FSMContext, note: str):
    msg = await message.answer(f"{note}\n\nПришли текст анонса ещё раз:",
                               parse_mode=None, reply_markup=get_cancel_keyboard())
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(AnnounceForm.text)


async def _ask_announce_media(message: types.Message, state: FSMContext):
    msg = await message.answer(
        "🖼 **Шаг 2/3. Картинка или GIF к анонсу**\n\n"
        "Пришли медиа — оно уйдёт вместе с текстом.\n"
        "Или **/skip**, чтобы отправить только текст.\n\n"
        "⚠️ GIF отправляй как гифку, не файлом.",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(AnnounceForm.media)


@router.message(AnnounceForm.media, F.animation | F.photo)
async def announce_media_ok(message: types.Message, state: FSMContext, bot: Bot):
    if message.animation:
        media_id, kind = message.animation.file_id, "animation"
    else:
        media_id, kind = message.photo[-1].file_id, "photo"

    data = await state.get_data()
    if data.get("last_message_id"):
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=data["last_message_id"])
        except Exception:
            pass
    try:
        await message.delete()
    except Exception:
        pass

    await state.update_data(announce_media=media_id, announce_kind=kind)
    await _announce_preview(message, state, bot)


@router.message(AnnounceForm.media, Command("skip"))
async def announce_media_skip(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get("last_message_id"):
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=data["last_message_id"])
        except Exception:
            pass
    await state.update_data(announce_media=None, announce_kind=None)
    await _announce_preview(message, state, bot)


@router.message(AnnounceForm.media)
async def announce_media_wrong(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get("last_message_id"):
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=data["last_message_id"])
        except Exception:
            pass
    msg = await message.answer(
        "❌ Нужен **GIF** или **фото**.\n\n"
        "Пришли медиа или нажми /skip:",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)


async def _announce_preview(message: types.Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    text = data.get("announce_text")
    if not text:
        await state.clear()
        await send_menu_message(bot, message.from_user.id, "❌ Текст потерян, начни заново.", parse_mode=None)
        return

    media_id = data.get("announce_media")
    kind = data.get("announce_kind")
    count = len(await get_all_user_tg_ids())
    await state.update_data(announce_count=count)

    warn = "" if is_event_enabled() else "\n\n⚠️ Ивент выключен: «Иду» будет отвечать, что записи нет. Включи /event\\_on."
    head = f"📣 Шаг 3/3. Так увидят люди ({'с медиа' if media_id else 'только текст'}):"
    await _deliver_announce(bot, message.from_user.id, f"{head}\n\n{text}",
                            media_id, kind, None)

    note = (
        f"👥 Получателей: **{count}**\n"
        f"🧹 У каждого будут удалены: меню, гифка, список гостей и прошлые анонсы.\n"
        f"Кнопки: 💌 Меню · ⚡️ Иду{warn}"
    )
    msg = await message.answer(note, parse_mode="Markdown",
                               reply_markup=get_announce_confirm_keyboard(count))
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(AnnounceForm.confirm)


@router.callback_query(F.data == "announce_cancel",
                       StateFilter(AnnounceForm.text, AnnounceForm.media, AnnounceForm.confirm))
async def announce_cancel(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    await state.clear()
    try:
        await callback.message.edit_text("❌ **Анонс отменён.**", parse_mode="Markdown")
    except TelegramBadRequest:
        pass
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data == "announce_send", AnnounceForm.confirm)
async def announce_send(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return

    data = await state.get_data()
    text = data.get("announce_text")
    media_id = data.get("announce_media")
    kind = data.get("announce_kind")
    if not text:
        await callback.message.edit_text("❌ Текст анонса потерян, начни заново.", parse_mode=None)
        await state.clear()
        return

    user_ids = await get_all_user_tg_ids()
    if not user_ids:
        await callback.message.edit_text("❌ Нет получателей.", parse_mode=None)
        await state.clear()
        await send_main_menu(callback.message, bot, callback.from_user.id)
        return

    await callback.message.edit_text("⏳ Чищу экраны и отправляю анонс...", parse_mode=None)
    await callback.answer()

    sent = failed = blocked = cleaned = 0
    for uid in user_ids:
        try:
            await clear_interactive_screens(bot, uid)
            cleaned += 1
        except Exception as e:
            logger.warning(f"Announce cleanup failed for {uid}: {e}")
        try:
            msg = await _deliver_announce(bot, uid, text, media_id, kind, get_announce_keyboard())
            await save_announce_message(uid, msg.message_id)
            sent += 1
        except Exception as e:
            error_str = str(e).lower()
            if "forbidden" in error_str or "blocked" in error_str:
                blocked += 1
            else:
                failed += 1
            logger.warning(f"Announce failed for {uid}: {e}")
        await asyncio.sleep(0.07)

    await callback.message.edit_text(
        f"✅ **Анонс отправлен!**\n\n"
        f"📊 Получателей: **{len(user_ids)}**\n"
        f"• ✅ Доставлено: **{sent}**\n"
        f"• 🧹 Экранов очищено: **{cleaned}**\n"
        f"• ❌ Ошибок: **{failed}**\n"
        f"• 🚫 Заблокировали бота: **{blocked}**\n\n"
        f"Медиа: {'да (' + str(kind) + ')' if media_id else 'нет'} · "
        f"Дата: {escape_markdown(get_event_label())}",
        parse_mode="Markdown"
    )
    await state.clear()
    await send_main_menu(callback.message, bot, callback.from_user.id)
    logger.info(f"Announce: sent={sent}, cleaned={cleaned}, failed={failed}, blocked={blocked}, "
                f"media={'yes' if media_id else 'no'}")


# ============================================
# /wipe — ПОЛНОЕ УДАЛЕНИЕ ПОЛЬЗОВАТЕЛЯ
# ============================================

@router.message(Command("wipe", "forget"), F.from_user.id == ADMIN_ID)
async def cmd_wipe(message: types.Message, bot: Bot):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "🧨 **Полное удаление пользователя**\n\n"
            "Формат: `/wipe 123456789` или `/wipe @username`\n\n"
            "Удалит: анкеты (и на модерации), фото из S3, согласие, служебные записи "
            "и сообщения бота в его чате.\n"
            "Следующий /start начнётся с политики. Себя стереть нельзя.\n\n"
            "ID смотри в /profiles или /export.",
            parse_mode="Markdown"
        )
        return

    arg = parts[1].strip()
    if arg.lstrip("-").isdigit():
        target_id = int(arg)
    else:
        target_id = await find_tg_id_by_username(arg)
        if not target_id:
            await message.answer(f"❌ Не нашёл анкету с ником {arg}. Пришли числовой tg\\_id.",
                                 parse_mode="Markdown")
            return

    if target_id == ADMIN_ID:
        await message.answer(
            "🚫 Себя (админа) стереть нельзя.\n\n"
            "Тестируй /wipe на втором аккаунте.",
            parse_mode=None
        )
        return

    info = await collect_user_summary(target_id)
    lines = [f"🧨 **Полное удаление:** `{target_id}`", ""]
    if info["profiles"]:
        for p in info["profiles"]:
            st = "опубликована" if p["status"] == "approved" else "на модерации"
            lines.append(f"• Анкета #{p['id']} — {escape_markdown(str(p['name']))} ({st})")
    else:
        lines.append("• Анкет нет")
    photos = sum(1 for p in info["profiles"] if p.get("photo_url"))
    lines.append(f"• Фото в S3: {photos}")
    lines.append(f"• Согласие: {'есть' if info['consented'] else 'нет'}")
    lines.append(f"• Служебных сообщений: {info['tracked']}")
    lines.append("")
    lines.append("После подтверждения человек станет «новым»: политика → «Согласен» → анкета.")

    await message.answer("\n".join(lines), parse_mode="Markdown",
                         reply_markup=get_wipe_confirm_keyboard(target_id))


@router.callback_query(F.data.startswith("wipe_confirm:"))
async def wipe_confirm(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    target_id = int(callback.data.split(":", 1)[1])
    if target_id == ADMIN_ID:
        await callback.answer("🚫 Себя стереть нельзя", show_alert=True)
        return

    await callback.message.edit_text(f"⏳ стираю пользователя `{target_id}`...", parse_mode="Markdown")
    await callback.answer()

    stats = await wipe_user(bot, target_id, fsm_storage=state.storage)

    lines = [
        f"{'✅' if stats['ok'] else '⚠️'} **Пользователь `{target_id}`**",
        "",
        f"• Анкет удалено: **{stats['profiles']}**",
        f"• Фото из S3: **{stats['photos']}**",
        f"• Согласие удалено: **{'да' if stats['consent'] else 'не было'}**",
        f"• Сообщений удалено: **{stats['messages']}**",
        f"• Форма сброшена: **{'да' if stats['fsm'] else 'нет'}**",
    ]
    if stats["left"]:
        left = ", ".join(f"{t}: {n}" for t, n in stats["left"].items() if n)
        lines.append("")
        lines.append(f"🔎 Контроль: {left or 'в базе не осталось ни одной строки'}")
    if stats["errors"]:
        lines.append("")
        lines.append("❗ Ошибки:")
        for e in stats["errors"][:5]:
            lines.append(f"• {escape_markdown(str(e))[:200]}")
    if stats["ok"]:
        lines.append("")
        lines.append("При следующем /start он увидит политику и кнопку «Согласен».")

    await callback.message.edit_text("\n".join(lines), parse_mode="Markdown")
    await send_main_menu(callback.message, bot, callback.from_user.id)


@router.callback_query(F.data == "wipe_cancel")
async def wipe_cancel(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    await callback.message.edit_text("❌ Отменено. Пользователь не тронут.", parse_mode=None)
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer()


# ============================================
# МОДЕРАЦИЯ
# ============================================

@router.callback_query(F.data.startswith("admin_approve_"))
async def admin_approve(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    profile_id = int(callback.data.split("_")[-1])
    profile = await get_profile_by_id(profile_id)
    if not profile:
        await callback.answer("❌ Анкета не найдена", show_alert=True)
        return
    await update_profile_status(profile_id, 'approved')
    try:
        await send_menu_message(
            bot, profile['tg_id'],
            "**Твоя анкета опубликована!**\n\n"
            "Теперь ты можешь искать коллабы и записаться на ивент.\n\n"
            "До встречи в Небесном ❤️‍🔥"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить пользователя {profile['tg_id']}: {e}")
    try:
        await callback.message.delete()
    except Exception as e:
        logger.error(f"Не удалось удалить сообщение модерации: {e}")
    await callback.answer("Анкета опубликована!")
    logger.info(f"Profile {profile_id} approved")


@router.callback_query(F.data.startswith("admin_edit_"))
async def admin_edit_request(callback: types.CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    profile_id = int(callback.data.split("_")[-1])
    await state.update_data(
        profile_id=profile_id,
        moderation_message_id=callback.message.message_id,
        moderation_chat_id=callback.message.chat.id
    )
    await callback.message.answer(
        "✏️ **Введите комментарий для пользователя**\n\n"
        "Что нужно исправить в анкете?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminEdit.comment)
    await callback.answer()


@router.message(AdminEdit.comment, Command("cancel"))
async def admin_edit_cancel(message: types.Message, state: FSMContext, bot: Bot):
    await state.clear()
    await send_menu_message(bot, message.from_user.id, "❌ Отменено.", parse_mode=None)


@router.message(AdminEdit.comment, F.text)
async def admin_send_comment(message: types.Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    profile_id = data.get('profile_id')
    if not profile_id:
        await state.clear()
        await send_menu_message(bot, message.from_user.id, "❌ Ошибка: профиль не найден.")
        return
    profile = await get_profile_by_id(profile_id)
    if not profile:
        await state.clear()
        await send_menu_message(bot, message.from_user.id, "❌ Ошибка: профиль не найден в БД.")
        return
    comment = message.text
    await update_profile_status(profile_id, 'pending', comment)
    try:
        await send_menu_message(
            bot, profile['tg_id'],
            f"⚠️ **Организатор запросил изменения**\n\n"
            f"**Комментарий:**\n{escape_markdown(comment)}\n\n"
            f"Пожалуйста, заполни анкету заново через меню."
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить комментарий {profile['tg_id']}: {e}")
    moderation_message_id = data.get('moderation_message_id')
    moderation_chat_id = data.get('moderation_chat_id', MODERATION_CHAT_ID)
    if moderation_message_id:
        try:
            await bot.delete_message(chat_id=moderation_chat_id, message_id=moderation_message_id)
        except Exception as e:
            logger.error(f"Не удалось удалить сообщение модерации: {e}")
    await state.clear()
    await send_menu_message(bot, message.from_user.id, "✅ **Сообщение отправлено пользователю!**")


# ============================================
# /update_list
# ============================================

@router.message(Command("update_list"), F.from_user.id == ADMIN_ID)
async def cmd_update_list(message: types.Message):
    await message.answer(
        f"⚠️ **Новый ивент?**\n\n"
        f"Снимет отметку «иду» со **всех** гостей вечеринки {escape_markdown(get_event_label())}.\n"
        f"✅ Анкеты останутся в базе и в поиске коллаб.\n"
        f"Дату меняй командой /set\\_date.",
        parse_mode="Markdown", reply_markup=get_update_list_confirm_keyboard()
    )


@router.callback_query(F.data == "update_list_confirm")
async def update_list_confirm(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    count = await reset_event_list()
    await callback.message.edit_text(
        f"✅ Список гостей очищен: снято отметок — **{count}**.\n"
        f"Анкеты не тронуты.",
        parse_mode="Markdown"
    )
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer()
    logger.info(f"Admin reset event list ({count})")


@router.callback_query(F.data == "update_list_cancel")
async def update_list_cancel(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    await callback.message.edit_text("❌ Отменено. Список гостей не тронут.", parse_mode=None)
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer()


# ============================================
# /export — Excel-таблица ВСЕХ пользователей бота
# ============================================

DASH = "—"

EXPORT_HEADERS = ["Имя", "Род деятельности", "Кого ищет",
                  "Дата публикации анкеты", "Имя пользователя в Telegram",
                  "ID в Telegram", "Статус анкеты"]


def _latest_profiles(profiles: list) -> dict:
    """{tg_id: самая свежая анкета} — записей на человека может быть несколько."""
    latest = {}
    for p in profiles:
        prev = latest.get(p['tg_id'])
        if prev is None or p['id'] > prev['id']:
            latest[p['tg_id']] = p
    return latest


async def _tg_identity(bot: Bot, tg_id: int):
    """Имя и @username из Telegram — для тех, у кого нет анкеты или не указан ник."""
    try:
        chat = await bot.get_chat(chat_id=tg_id)
    except Exception as e:
        logger.warning(f"export: get_chat {tg_id}: {e}")
        return "", ""
    name = " ".join(x for x in (getattr(chat, 'first_name', None),
                                getattr(chat, 'last_name', None)) if x)
    uname = getattr(chat, 'username', None)
    return name, ("@" + uname if uname else "")


async def _collect_export_rows(bot: Bot) -> list:
    """Строки таблицы: опубликованные → на модерации → без анкеты."""
    profiles = await get_all_profiles_full()
    consented = await get_all_consented()
    latest = _latest_profiles(profiles)
    consent_map = {c['tg_id']: c.get('consented_at') for c in consented}

    prepared = []
    for tg_id in set(latest) | set(consent_map):
        p = latest.get(tg_id)
        if p and p.get('status') == 'approved':
            status, group = 'опубликована', 0
        elif p:
            status, group = 'на модерации', 1
        else:
            status, group = 'без анкеты', 2
        when = (p.get('published_at') or p.get('created_at')) if p else None
        when = when or consent_map.get(tg_id) or datetime.min
        prepared.append((group, when, tg_id, p, status))
    prepared.sort(key=lambda r: (r[0], r[1], r[2]))

    rows = []
    for _group, _when, tg_id, p, status in prepared:
        name = (p.get('name') or "") if p else ""
        username = (p.get('tg_username') or "") if p else ""
        if not name or not username:
            tg_name, tg_uname = await _tg_identity(bot, tg_id)
            name = name or tg_name
            username = username or tg_uname
            await asyncio.sleep(0.03)
        occ = labels(parse_keys(p.get('occupations')), OCCUPATIONS_PLAIN) if p else ""
        look = labels(parse_keys(p.get('looking')), LOOKING_PLAIN) if p else ""
        rows.append([
            name or DASH,
            occ or DASH,
            look or DASH,
            (p.get('published_at') if p else None) or DASH,
            username or DASH,
            str(tg_id),
            status,
        ])
    return rows


def _build_users_xlsx(rows: list) -> bytes:
    """Готовый .xlsx: закреплённая шапка, автофильтр, ширины, даты как даты."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Участники"
    ws.append(EXPORT_HEADERS)
    for row in rows:
        ws.append(row)

    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(fill_type="solid", fgColor="4F6BED")
        cell.alignment = Alignment(vertical="center")
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            # имя, начинающееся с '=', не должно превратиться в формулу
            if isinstance(cell.value, str):
                cell.data_type = "s"
        row[3].number_format = "DD.MM.YYYY HH:MM"

    for idx, column in enumerate(ws.iter_cols(), start=1):
        width = max((len(str(c.value)) for c in column if c.value is not None), default=10)
        ws.column_dimensions[get_column_letter(idx)].width = min(60, max(12, width + 3))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.message(Command("export"), F.from_user.id == ADMIN_ID)
async def cmd_export(message: types.Message, bot: Bot):
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        await message.answer(
            "❌ Для выгрузки нужна библиотека openpyxl.\n\n"
            "На сервере:\n"
            "cd /opt/nebesnoe\n"
            "venv/bin/pip install openpyxl\n"
            "systemctl restart nebesnoe",
            parse_mode=None
        )
        return

    progress = await message.answer("⏳ Собираю таблицу...", parse_mode=None)
    try:
        rows = await _collect_export_rows(bot)
        data = _build_users_xlsx(rows)
    except Exception as e:
        logger.error(f"export: {e}", exc_info=True)
        try:
            await bot.delete_message(chat_id=message.from_user.id, message_id=progress.message_id)
        except Exception:
            pass
        await message.answer(f"❌ Не удалось собрать таблицу: {e}", parse_mode=None)
        return

    total = len(rows)
    approved = sum(1 for r in rows if r[6] == 'опубликована')
    pending = sum(1 for r in rows if r[6] == 'на модерации')
    without = total - approved - pending

    await bot.send_document(
        chat_id=message.from_user.id,
        document=BufferedInputFile(data, filename="nebesnoe_users.xlsx"),
        caption=(
            f"📊 Все пользователи бота: {total}\n\n"
            f"• ✅ Опубликовано анкет: {approved}\n"
            f"• ⏳ На модерации: {pending}\n"
            f"• 👤 Без анкеты: {without}\n\n"
            f"Excel и Google Таблицы открывают файл сразу, без настроек импорта.\n"
            f"У кого нет анкеты — имя и ник взяты из Telegram."
        ),
        parse_mode=None
    )
    try:
        await bot.delete_message(chat_id=message.from_user.id, message_id=progress.message_id)
    except Exception:
        pass
    logger.info(f"Admin exported XLSX ({total} users, {approved} approved)")


# ============================================
# /clear_all
# ============================================

@router.message(Command("clear_all"), F.from_user.id == ADMIN_ID)
async def cmd_clear_all(message: types.Message):
    await message.answer(
        "⚠️ **ВНИМАНИЕ!**\n\n"
        "Удалит **ВСЕ опубликованные анкеты** и фото из S3.\n"
        "Для смены ивента — /update_list, точечно — /wipe <tg_id>.\n\n"
        "Действие **НЕЛЬЗЯ ОТМЕНИТЬ**. Подтвердите:",
        parse_mode="Markdown", reply_markup=get_clear_all_confirm_keyboard()
    )


@router.callback_query(F.data == "clear_all_confirm")
async def clear_all_confirm(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    await callback.message.edit_text("⏳ **Удаление...**", parse_mode="Markdown")
    try:
        profiles = await get_all_approved_with_photos()
        photo_urls = [p['photo_url'] for p in profiles if p['photo_url']]
        s3_stats = {'success': 0, 'failed': 0}
        if photo_urls:
            s3_stats = await delete_multiple_photos_from_s3(photo_urls)
        deleted = await delete_all_approved_profiles()
        await callback.message.edit_text(
            f"✅ **Удаление завершено!**\n\n"
            f"🗑 Анкет из БД: **{deleted}**\n"
            f"📸 Фото из S3: **{s3_stats['success']}**\n"
            f"❌ Ошибок: **{s3_stats['failed']}**",
            parse_mode="Markdown"
        )
        logger.info(f"Admin cleared {deleted} profiles. S3: {s3_stats}")
    except Exception as e:
        logger.error(f"Ошибка при очистке: {e}")
        await callback.message.edit_text(f"❌ **Ошибка при удалении:**\n\n{str(e)}", parse_mode="Markdown")
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data == "clear_all_cancel")
async def clear_all_cancel(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    await callback.message.edit_text("❌ **Удаление отменено.**", parse_mode="Markdown")
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer()


# ============================================
# /broadcast
# ============================================

@router.message(Command("broadcast"), F.from_user.id == ADMIN_ID)
async def cmd_broadcast(message: types.Message, state: FSMContext):
    await message.answer(
        "📢 **Рассылка уведомлений**\n\n"
        "Введите текст сообщения (**Markdown**).\n\n"
        "❌ /cancel для отмены\n"
        "Анонс с кнопкой «Иду» и картинкой — /announce",
        parse_mode="Markdown", reply_markup=get_broadcast_cancel_keyboard()
    )
    await state.set_state(BroadcastForm.message)


@router.message(BroadcastForm.message, F.text)
async def broadcast_preview(message: types.Message, state: FSMContext):
    text = message.text
    if text.strip() == '/cancel':
        await state.clear()
        await send_menu_message(message.bot, message.from_user.id, "❌ Рассылка отменена", parse_mode=None)
        return
    await state.update_data(broadcast_text=text, bcat_sel=[])
    count_all = len(await get_all_user_tg_ids())
    count_approved = len(await get_approved_user_tg_ids())
    count_without = len(await get_user_tg_ids_without_profile())
    preview = (
        f"📢 **Предпросмотр рассылки**\n\n"
        f"📝 **Текст:**\n{escape_markdown(text)}\n\n"
        f"Кому отправляем?"
    )
    await message.answer(preview, parse_mode="Markdown",
                         reply_markup=get_broadcast_audience_keyboard(count_all, count_approved, count_without))
    await state.set_state(BroadcastForm.audience)


@router.callback_query(F.data == "broadcast_cancel", StateFilter(BroadcastForm.message, BroadcastForm.audience))
async def broadcast_cancel(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    await state.clear()
    try:
        await callback.message.edit_text("❌ **Рассылка отменена**", parse_mode="Markdown")
    except TelegramBadRequest:
        pass
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data == "broadcast_all", BroadcastForm.audience)
async def broadcast_send_all(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    ids = await get_all_user_tg_ids()
    await _send_broadcast(callback, state, bot, ids, "всем")


@router.callback_query(F.data == "broadcast_approved_only", BroadcastForm.audience)
async def broadcast_send_approved(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    ids = await get_approved_user_tg_ids()
    await _send_broadcast(callback, state, bot, ids, "с одобренной анкетой")


@router.callback_query(F.data == "broadcast_no_profile", BroadcastForm.audience)
async def broadcast_send_no_profile(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    ids = await get_user_tg_ids_without_profile()
    await _send_broadcast(callback, state, bot, ids, "без анкеты")


@router.callback_query(F.data == "broadcast_cats", BroadcastForm.audience)
async def broadcast_cats(callback: types.CallbackQuery, state: FSMContext):
    await state.update_data(bcat_sel=[])
    try:
        await callback.message.edit_text(
            "🎯 **Кому шлём?**\n\n"
            "Выбери категории (мультивыбор), потом «Отправить»:",
            parse_mode="Markdown",
            reply_markup=get_multiselect_keyboard(OCCUPATIONS, [], "bcat",
                                                  done_text="🚀 Отправить", cancel_cb="broadcast_cancel")
        )
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(BroadcastForm.audience, F.data.startswith("bcat:"))
async def broadcast_cats_select(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    action = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = list(data.get("bcat_sel") or [])

    if action == "done":
        if not selected:
            await callback.answer("Выбери хотя бы одну категорию", show_alert=True)
            return
        profiles = await get_approved_profiles()
        ids = list({p['tg_id'] for p in profiles
                    if set(parse_keys(p.get('occupations'))) & set(selected)})
        cat_names = labels(selected, OCCUPATIONS)
        await _send_broadcast(callback, state, bot, ids, f"категории: {cat_names}")
        return

    if action in OCCUPATIONS:
        if action in selected:
            selected.remove(action)
        else:
            selected.append(action)
        await state.update_data(bcat_sel=selected)
        try:
            await callback.message.edit_reply_markup(
                reply_markup=get_multiselect_keyboard(OCCUPATIONS, selected, "bcat",
                                                      done_text="🚀 Отправить", cancel_cb="broadcast_cancel")
            )
        except TelegramBadRequest:
            pass
    await callback.answer()


async def _send_broadcast(callback: types.CallbackQuery, state: FSMContext, bot: Bot,
                          user_ids: list, target: str):
    data = await state.get_data()
    text = data.get('broadcast_text')
    if not text:
        await callback.message.edit_text("❌ **Ошибка:** текст не найден.", parse_mode="Markdown")
        await state.clear()
        return
    if not user_ids:
        await callback.message.edit_text(f"❌ **Нет получателей** ({target}).", parse_mode="Markdown")
        await state.clear()
        await send_main_menu(callback.message, bot, callback.from_user.id)
        return

    await callback.message.edit_text("⏳ **Отправка...**", parse_mode="Markdown")
    await callback.answer()

    sent = failed = blocked = 0
    for user_id in user_ids:
        try:
            await bot.send_message(chat_id=user_id, text=text, parse_mode="Markdown")
            sent += 1
        except Exception as e:
            error_str = str(e).lower()
            if "forbidden" in error_str or "blocked" in error_str:
                blocked += 1
            else:
                failed += 1
            logger.warning(f"Failed to send to {user_id}: {e}")
        await asyncio.sleep(0.05)

    await callback.message.edit_text(
        f"✅ **Рассылка завершена!**\n\n"
        f"📊 Получателей: **{len(user_ids)}** ({target})\n"
        f"• ✅ Доставлено: **{sent}**\n"
        f"• ❌ Ошибок: **{failed}**\n"
        f"• 🚫 Заблокировали бота: **{blocked}**",
        parse_mode="Markdown"
    )
    await state.clear()
    await send_main_menu(callback.message, bot, callback.from_user.id)
    logger.info(f"Broadcast: sent={sent}, failed={failed}, blocked={blocked}, target={target}")
