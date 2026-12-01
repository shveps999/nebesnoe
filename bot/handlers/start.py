import asyncio
import html
import logging
import re
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import URLInputFile, InputMediaPhoto
from aiogram.exceptions import TelegramBadRequest
from bot.keyboards import (
    get_main_menu_inline, get_consent_keyboard, get_multiselect_keyboard,
    get_card_keyboard, get_back_to_menu_keyboard, get_manage_profile_keyboard,
    get_refresh_keyboard, get_announce_keyboard
)
from bot.database import (
    get_approved_profiles, get_event_guests, get_profile_by_id, get_profile_by_tg_id,
    get_user_last_message, save_user_message,
    get_user_list_messages, save_user_list_messages,
    update_photo_file_id, set_event_going, user_has_consented, save_user_consent,
    save_user_notice, get_user_notice
)
from bot.config import ADMIN_ID
from bot.categories import (
    OCCUPATIONS, LOOKING, OCCUPATIONS_PLAIN, LOOKING_PLAIN,
    parse_keys, labels
)
from bot.settings import is_event_enabled, get_event_label, get_menu_media
from bot.announce_db import (
    get_announce_messages, clear_announce_messages, mark_announces_clicked
)
from bot.menu_media import (
    get_menu_media_message, clear_menu_media_message
)

logger = logging.getLogger(__name__)
router = Router()

PRIVACY_POLICY_URL = "https://docs.google.com/document/d/1bAcr5y_Ne3oFTOYPK8TXbOe09e-ZyMJhHrb8fpMug0M/edit?usp=sharing"

EVENT_OFF_ALERT = "🌙 Сейчас нет активной вечеринки. Как только анонсируем новую - кнопки записи и списка гостей вернутся в меню."
NEED_PROFILE_ALERT = "⚠️ Сначала добавьте анкету и дождитесь модерации - тогда сможете попасть в список гостей"

# Короткая плашка-заглушка, если гифка не задана (/menu_gif off).
# Когда гифка есть — меню это сама гифка с кнопками, без текста.
MENU_FALLBACK_TEXT = "💌 Меню"

WELCOME_TEXT = (
    "<b>Добро пожаловать в Арт-Нетворкинг «Царства Небесного» 💫</b>\n\n"
    "Это твой доступ к творческому сообществу Петербурга. Здесь можно найти "
    "коллаборацию или новые знакомства в своей сфере, посмотреть участников "
    "мероприятия и их проекты, добавить свою анкету в сообщество\n\n"
    "Как всё работает:\n"
    "• Создай анкету - это минута времени. После модерации она появится "
    "в общем списке по кнопке «Смотреть сообщество»\n"
    "• После публикации анкеты жми «Записаться на вечеринку», если идешь сам\n"
    "• Смотри «Кто будет на вечеринке», пиши тем, с кем хочешь что-то сделать вместе\n"
    "• Жми «Смотреть сообщество» и ищи коллаборации, помощь и общение "
    "вне наших вечеринок в постоянной базе\n\n"
    "📌 Это сообщение останется здесь как памятка. Меню и все кнопки - ниже"
)

WELCOME_MENU_DELAY = 1.0


def display_portfolio_url(url):
    if not url:
        return ""
    return re.sub(r'^https?://', '', url.strip(), flags=re.IGNORECASE)


async def delete_message_safe(bot, chat_id, message_id):
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


async def _can_view(user_tg_id):
    if user_tg_id == ADMIN_ID:
        return True
    profile = await get_profile_by_tg_id(user_tg_id)
    return bool(profile and profile['status'] == 'approved')


async def _guests_count() -> int:
    try:
        return len(await get_event_guests())
    except Exception as e:
        logger.warning(f"Не удалось получить число гостей: {e}")
        return 0


async def _delete_guest_list(bot, user_tg_id):
    ids = await get_user_list_messages(user_tg_id)
    if ids:
        for mid in ids:
            await delete_message_safe(bot, user_tg_id, mid)
        await save_user_list_messages(user_tg_id, [])


async def _drop_menu_anchor(bot, user_tg_id):
    """Удалить текущее меню (гифку с кнопками) и очистить запись в БД."""
    last_id = await get_user_last_message(user_tg_id)
    if last_id and last_id > 0:
        await delete_message_safe(bot, user_tg_id, last_id)
        await save_user_message(user_tg_id, None)


async def _drop_menu_media(bot, user_tg_id):
    """Убрать старую отдельную гифку (legacy-версия, где гифка висела над текстом)."""
    try:
        mid = await get_menu_media_message(user_tg_id)
        if mid:
            await delete_message_safe(bot, user_tg_id, mid)
            await clear_menu_media_message(user_tg_id)
    except Exception as e:
        logger.warning(f"Не удалось убрать меню-медиа {user_tg_id}: {e}")


async def clear_interactive_screens(bot: Bot, user_tg_id: int, delete_announces: bool = True):
    """Снести всё интерактивное: гостей, меню-гифку и прошлые анонсы.
    Используется перед рассылкой анонса."""
    try:
        await _delete_guest_list(bot, user_tg_id)
    except Exception as e:
        logger.warning(f"clean guests {user_tg_id}: {e}")
    try:
        await _drop_menu_anchor(bot, user_tg_id)
    except Exception as e:
        logger.warning(f"clean menu {user_tg_id}: {e}")
    await _drop_menu_media(bot, user_tg_id)
    await _drop_notice(bot, user_tg_id)
    if delete_announces:
        try:
            for mid in await get_announce_messages(user_tg_id):
                await delete_message_safe(bot, user_tg_id, mid)
            await clear_announce_messages(user_tg_id)
        except Exception as e:
            logger.warning(f"clean announces {user_tg_id}: {e}")


# ============================================
# ЕДИНОЕ МЕНЮ = ГИФКА С КНОПКАМИ (без текста)
# ============================================

async def _send_notice(bot: Bot, user_tg_id: int, text: str, parse_mode: str = "Markdown"):
    """Отдельное текстовое уведомление ДО меню.

    ID сохраняется в БД: следующий показ меню удалит это сообщение,
    поэтому уведомления заменяют друг друга, а не копятся в чате.
    """
    msg = None
    try:
        msg = await bot.send_message(chat_id=user_tg_id, text=text, parse_mode=parse_mode,
                                     disable_web_page_preview=True)
    except TelegramBadRequest:
        try:
            msg = await bot.send_message(chat_id=user_tg_id, text=text, parse_mode=None,
                                         disable_web_page_preview=True)
        except Exception as e:
            logger.warning(f"Не удалось отправить уведомление {user_tg_id}: {e}")
    except Exception as e:
        logger.warning(f"Не удалось отправить уведомление {user_tg_id}: {e}")
    await save_user_notice(user_tg_id, msg.message_id if msg else None)


async def _drop_notice(bot, user_tg_id):
    """Удалить прошлое сервисное уведомление («Отменено», «Мы получили данные» и т.п.)."""
    try:
        mid = await get_user_notice(user_tg_id)
        if mid:
            await delete_message_safe(bot, user_tg_id, mid)
            await save_user_notice(user_tg_id, None)
    except Exception as e:
        logger.warning(f"Не удалось убрать уведомление {user_tg_id}: {e}")


async def send_menu_message(bot: Bot, user_tg_id: int, text: str = None,
                            delete_old: bool = True, parse_mode: str = "Markdown"):
    """Показать меню.

    Меню — это сама гифка с инлайн-кнопками, без текстового сообщения.
    Если передан text — он уходит ОТДЕЛЬНЫМ сообщением ДО гифки (уведомление).
    Прошлое уведомление удаляется — в чате всегда максимум одно.
    Если гифка не задана — короткая плашка-заглушка с кнопками.
    """
    profile = await get_profile_by_tg_id(user_tg_id)
    has_profile = bool(profile and profile['status'] == 'approved')
    is_going = bool(profile['is_going_to_event']) if has_profile else False
    event_on = is_event_enabled()
    guests_count = await _guests_count() if event_on else 0
    kb = get_main_menu_inline(has_profile, is_going, guests_count, event_on)

    if delete_old:
        await _delete_guest_list(bot, user_tg_id)
        await _drop_menu_anchor(bot, user_tg_id)

    # legacy: убираем старую отдельную гифку, если осталась с прошлой версии
    await _drop_menu_media(bot, user_tg_id)

    # прошлое уведомление убираем при каждом показе меню — не копится
    await _drop_notice(bot, user_tg_id)

    # уведомление (если есть) — отдельным текстом ДО меню
    if text:
        await _send_notice(bot, user_tg_id, text, parse_mode)

    # само меню: гифка с кнопками
    file_id, kind = get_menu_media()
    msg = None
    if file_id:
        try:
            if kind == "photo":
                msg = await bot.send_photo(chat_id=user_tg_id, photo=file_id, reply_markup=kb)
            else:
                msg = await bot.send_animation(chat_id=user_tg_id, animation=file_id, reply_markup=kb)
        except TelegramBadRequest as e:
            logger.warning(f"Не удалось отправить меню-гифку {user_tg_id}: {e}")
            msg = None
        except Exception as e:
            logger.warning(f"Не удалось отправить меню-гифку {user_tg_id}: {e}")
            msg = None

    if msg is None:
        msg = await bot.send_message(chat_id=user_tg_id, text=MENU_FALLBACK_TEXT,
                                     parse_mode=None, reply_markup=kb)

    await save_user_message(user_tg_id, msg.message_id)
    return msg


async def send_main_menu(message: types.Message, bot: Bot, user_tg_id: int, delete_old: bool = True):
    """Чистое меню-гифка без текста и уведомлений."""
    return await send_menu_message(bot, user_tg_id, text=None, delete_old=delete_old)


# ============================================
# СОГЛАСИЕ + ПРИВЕТСТВИЕ
# ============================================

async def show_consent_flow(message: types.Message, bot: Bot):
    tg_id = message.from_user.id
    consent_text = (
        "👋 <b>Привет! Сейчас покажем как все работает</b>\n\n"
        "Перед началом нужно твоё согласие на обработку персональных данных:\n\n"
        "🔹 Собираем: имя, род деятельности, кого ищешь, фото, ник в тг, "
        "ссылку на работы (по желанию)\n"
        "🔹 Удалить анкету можно в любой момент: «Управление анкетой» → «Удалить анкету»\n\n"
        "Нажимая «Согласен», ты принимаешь условия "
        f'<a href="{PRIVACY_POLICY_URL}">Политики обработки персональных данных</a>.'
    )
    try:
        consent_msg = await message.answer(
            consent_text, parse_mode="HTML", disable_web_page_preview=True,
            reply_markup=get_consent_keyboard()
        )
    except TelegramBadRequest as e:
        # страховка: сломанная разметка не должна убивать /start
        logger.error(f"Оферта: HTML не распарсился, отправляю без разметки: {e}")
        plain = re.sub(r"<[^>]+>", "", consent_text)
        plain += f"\n\n{PRIVACY_POLICY_URL}"
        consent_msg = await message.answer(
            plain, parse_mode=None, disable_web_page_preview=True,
            reply_markup=get_consent_keyboard()
        )
    await save_user_message(tg_id, -consent_msg.message_id)
    logger.info(f"Shown consent flow to user {tg_id}")


@router.callback_query(F.data == "consent_agree")
async def consent_agree_callback(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    already_consented = await user_has_consented(user_tg_id)
    await save_user_consent(user_tg_id)
    await callback.answer()

    saved_id = await get_user_last_message(user_tg_id)
    if saved_id and saved_id < 0:
        await delete_message_safe(bot, user_tg_id, abs(saved_id))
    else:
        await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    await save_user_message(user_tg_id, None)

    if not already_consented:
        try:
            await bot.send_message(
                chat_id=user_tg_id, text=WELCOME_TEXT,
                parse_mode="HTML", disable_web_page_preview=True
            )
        except Exception as e:
            logger.warning(f"Не удалось отправить приветствие {user_tg_id}: {e}")
        else:
            try:
                await bot.send_chat_action(chat_id=user_tg_id, action="typing")
            except Exception:
                pass
            await asyncio.sleep(WELCOME_MENU_DELAY)

    await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)
    logger.info(f"User {user_tg_id} gave consent")


@router.callback_query(F.data == "back_to_menu")
async def back_to_menu_callback(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    await callback.answer()
    data = await state.get_data()
    if data.get("view_ids"):
        await state.update_data(view_ids=None, view_idx=None, view_ctx=None)
    await _delete_guest_list(bot, user_tg_id)
    await _drop_menu_anchor(bot, user_tg_id)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)


# ============================================
# АНОНС: кнопки «Иду» и «Меню»
# ============================================

@router.callback_query(F.data == "announce_go")
async def announce_go_callback(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    if not is_event_enabled():
        await callback.answer(EVENT_OFF_ALERT, show_alert=True)
        return

    profile = await get_profile_by_tg_id(user_tg_id)
    if not profile or profile['status'] != 'approved':
        await callback.answer(NEED_PROFILE_ALERT, show_alert=True)
        return

    label = get_event_label()
    if profile['is_going_to_event']:
        await callback.answer(f"Ты уже в списке гостей на {label} ⭐️", show_alert=True)
    else:
        await set_event_going(user_tg_id, True)
        await callback.answer(f"Принято! Ты в списке гостей на {label} ⭐️", show_alert=True)
        logger.info(f"User {user_tg_id} RSVP from announce -> True")

    try:
        await callback.message.edit_reply_markup(reply_markup=get_announce_keyboard(True))
    except TelegramBadRequest:
        pass

    await _delete_guest_list(bot, user_tg_id)
    await _drop_menu_anchor(bot, user_tg_id)
    await _drop_menu_media(bot, user_tg_id)
    await _drop_notice(bot, user_tg_id)

    # запустили суточный таймер: через 24 ч анонс удалит фоновая задача
    await mark_announces_clicked(user_tg_id)


@router.callback_query(F.data == "announce_menu")
async def announce_menu_callback(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    await callback.answer()

    data = await state.get_data()
    if data.get("last_message_id"):
        await delete_message_safe(bot, user_tg_id, data["last_message_id"])
    await state.clear()

    announce_ids = await get_announce_messages(user_tg_id)
    for mid in announce_ids:
        try:
            await bot.edit_message_reply_markup(chat_id=user_tg_id, message_id=mid, reply_markup=None)
        except Exception:
            pass
    if announce_ids:
        # анонс остаётся без кнопок ещё на сутки, потом его удалит фоновая задача
        await mark_announces_clicked(user_tg_id)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    await _delete_guest_list(bot, user_tg_id)
    await _drop_menu_anchor(bot, user_tg_id)
    await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)


# ============================================
# ЗАПИСЬ НА ВЕЧЕРИНКУ
# ============================================

async def _toggle_rsvp(callback: types.CallbackQuery, bot: Bot, from_manage: bool):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    if not is_event_enabled():
        await callback.answer(EVENT_OFF_ALERT, show_alert=True)
        return
    profile = await get_profile_by_tg_id(user_tg_id)
    if not profile or profile['status'] != 'approved':
        await callback.answer(NEED_PROFILE_ALERT, show_alert=True)
        return

    new_state = not bool(profile['is_going_to_event'])
    await set_event_going(user_tg_id, new_state)
    guests_count = await _guests_count()

    if from_manage:
        kb = get_manage_profile_keyboard(new_state)
    else:
        kb = get_main_menu_inline(True, new_state, guests_count, True)

    # меню — гифка, поэтому меняем только кнопки (текст не редактируем)
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except TelegramBadRequest:
        pass

    if new_state:
        await callback.answer("⭐️ Принято! Ты в списке гостей, теперь твоя анкета отображается в разделе «Кто будет на вечеринке»", show_alert=True)
    else:
        await callback.answer("Запись отменена")
    logger.info(f"User {user_tg_id} RSVP -> {new_state}")


@router.callback_query(F.data == "rsvp_toggle")
async def rsvp_toggle_callback(callback: types.CallbackQuery, bot: Bot):
    await _toggle_rsvp(callback, bot, from_manage=False)


@router.callback_query(F.data == "rsvp_manage")
async def rsvp_manage_callback(callback: types.CallbackQuery, bot: Bot):
    await _toggle_rsvp(callback, bot, from_manage=True)


# ============================================
# КАРТОЧКИ
# ============================================

def _card_caption(p, idx, total, word="Анкета", show_counter=True):
    """HTML-подпись карточки: имя жирное, счётчик курсивом без тире.

    show_counter=False — для стены гостей (там счётчик не нужен).
    Весь пользовательский текст экранируется.
    """
    name = html.escape(str(p.get('name') or ''))
    occ = html.escape(labels(parse_keys(p.get('occupations')), OCCUPATIONS_PLAIN))
    look = html.escape(labels(parse_keys(p.get('looking')), LOOKING_PLAIN))
    tg_line = f"\n\n🔗 Тг: {html.escape(p['tg_username'])}" if p.get('tg_username') else ""
    works = display_portfolio_url(p.get('portfolio_url'))
    works_line = f"\n🎨 Работы: {html.escape(works)}" if works else ""
    counter = f"\n\n<i>{word} {idx + 1} из {total}</i>" if show_counter else ""
    return (
        f"<b>{name}</b>\n\n"
        f"{occ}\n\n"
        f"🔍 Ищу: {look}"
        f"{tg_line}{works_line}"
        f"{counter}"
    )


async def _send_profile_message(bot: Bot, user_tg_id: int, p: dict, caption: str, kb=None):
    fid = p.get('photo_file_id')
    if p.get('photo_url'):
        if fid:
            try:
                return await bot.send_photo(chat_id=user_tg_id, photo=fid, caption=caption,
                                            parse_mode="HTML", reply_markup=kb)
            except TelegramBadRequest:
                pass
        msg = await bot.send_photo(chat_id=user_tg_id, photo=URLInputFile(p['photo_url']),
                                   caption=caption, parse_mode="HTML", reply_markup=kb)
        if msg.photo:
            await update_photo_file_id(p['id'], msg.photo[-1].file_id)
        return msg
    return await bot.send_message(chat_id=user_tg_id, text=caption, parse_mode="HTML",
                                  disable_web_page_preview=True, reply_markup=kb)


# ============================================
# КТО УЖЕ ИДЁТ
# ============================================

async def _send_guest_wall(bot: Bot, user_tg_id: int, guests: list):
    await _delete_guest_list(bot, user_tg_id)
    await _drop_menu_anchor(bot, user_tg_id)
    await _drop_menu_media(bot, user_tg_id)

    sent_ids = []
    total = len(guests)
    for idx, p in enumerate(guests):
        caption = _card_caption(p, idx, total, word="Гость", show_counter=False)
        kb = get_refresh_keyboard() if idx == total - 1 else None
        msg = await _send_profile_message(bot, user_tg_id, p, caption, kb=kb)
        sent_ids.append(msg.message_id)

    await save_user_list_messages(user_tg_id, sent_ids)
    await save_user_message(user_tg_id, None)
    logger.info(f"Sent guest wall ({total}) to user {user_tg_id}")


@router.callback_query(F.data == "guest_list")
async def guest_list_callback(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    if not is_event_enabled():
        await callback.answer(EVENT_OFF_ALERT, show_alert=True)
        return
    if not await _can_view(user_tg_id):
        await callback.answer("⚠️ Сначала добавьте анкету, чтобы посмотреть, кто будет на вечеринке", show_alert=True)
        return

    guests = await get_event_guests()
    if not guests:
        await callback.answer(
            f"Пока никто не записался на вечеринку {get_event_label()} 😴\n"
            f"Будь первым — жми «⚡️ Записаться на вечеринку» в меню!",
            show_alert=True
        )
        return

    await callback.answer()
    await _send_guest_wall(bot, user_tg_id, guests)


@router.callback_query(F.data == "refresh_list")
async def refresh_list_callback(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    if not is_event_enabled():
        await callback.answer(EVENT_OFF_ALERT, show_alert=True)
        await _delete_guest_list(bot, user_tg_id)
        await delete_message_safe(bot, user_tg_id, callback.message.message_id)
        await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)
        return
    await callback.answer("Список обновлён! 🔄")
    await _delete_guest_list(bot, user_tg_id)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    guests = await get_event_guests()
    if guests:
        await _send_guest_wall(bot, user_tg_id, guests)
    else:
        await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)


# ============================================
# КОЛЛАБА
# ============================================

def _collab_filter_text(selected: list) -> str:
    chosen = labels(selected, OCCUPATIONS_PLAIN) if selected else "ничего"
    return (
        "🤝 **Кого ищем?**\n\n"
        "Выбери одну или несколько категорий, или жми «Показать всех»\n\n"
        f"**Выбрано:** {chosen}"
    )


def _collab_filter_keyboard(selected: list):
    return get_multiselect_keyboard(OCCUPATIONS, selected, "search",
                                    done_text="🔍 Показать", all_button=True,
                                    cancel_cb="back_to_menu", cancel_text="💌 Меню")


async def _send_card(bot, user_tg_id, p, idx, total, ctx):
    kb = get_card_keyboard(ctx, p)
    msg = await _send_profile_message(bot, user_tg_id, p, _card_caption(p, idx, total), kb)
    await save_user_message(user_tg_id, msg.message_id)
    return msg


async def _start_view(callback, bot, state, profiles, ctx):
    user_tg_id = callback.from_user.id
    if not profiles:
        try:
            await callback.message.edit_text(
                "Никого не нашлось 😔\n\nПопробуй другие категории или «Показать всех».",
                parse_mode=None, reply_markup=get_back_to_menu_keyboard()
            )
        except TelegramBadRequest:
            pass
        return
    ids = [p['id'] for p in profiles]
    await state.update_data(view_ids=ids, view_idx=0, view_ctx=ctx)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    await _drop_menu_media(bot, user_tg_id)
    await _send_card(bot, user_tg_id, profiles[0], 0, len(ids), ctx)


@router.callback_query(F.data == "collab_search")
async def collab_search_callback(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    if not await _can_view(user_tg_id):
        await callback.answer("⚠️ Сначала добавьте анкету, чтобы смотреть людей из сообщества", show_alert=True)
        return
    await callback.answer()
    await state.update_data(search_sel=[])

    # убираем меню-гифку и показываем фильтр отдельным текстовым сообщением
    await _drop_menu_anchor(bot, user_tg_id)
    await _drop_menu_media(bot, user_tg_id)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    msg = await bot.send_message(
        chat_id=user_tg_id, text=_collab_filter_text([]), parse_mode="Markdown",
        reply_markup=_collab_filter_keyboard([])
    )
    await save_user_message(user_tg_id, msg.message_id)


@router.callback_query(F.data.startswith("search:"))
async def search_select_callback(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
    action = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = list(data.get("search_sel") or [])

    if action in ("done", "all"):
        profiles = await get_approved_profiles()
        if action == "done":
            if not selected:
                await callback.answer("Выбери хотя бы одну категорию или «Показать всех»", show_alert=True)
                return
            profiles = [p for p in profiles if set(parse_keys(p.get('occupations'))) & set(selected)]
        await callback.answer()
        await _start_view(callback, bot, state, profiles, "collab")
        return

    if action in OCCUPATIONS:
        if action in selected:
            selected.remove(action)
        else:
            selected.append(action)
        await state.update_data(search_sel=selected)
        try:
            await callback.message.edit_text(
                _collab_filter_text(selected), parse_mode="Markdown",
                reply_markup=_collab_filter_keyboard(selected)
            )
        except TelegramBadRequest:
            pass
    await callback.answer()


@router.callback_query(F.data.in_({"collab:prev", "collab:next"}))
async def card_nav_callback(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
    user_tg_id = callback.from_user.id
    data = await state.get_data()
    ids = data.get("view_ids") or []
    ctx = data.get("view_ctx") or "collab"
    if not ids:
        await callback.answer("Список устарел — открой заново из меню 🙏", show_alert=True)
        return

    idx = data.get("view_idx") or 0
    step = -1 if callback.data.endswith(":prev") else 1
    idx = (idx + step) % len(ids)

    p = await get_profile_by_id(ids[idx])
    while not p or p['status'] != 'approved':
        ids.pop(idx)
        if not ids:
            await state.update_data(view_ids=None, view_idx=None, view_ctx=None)
            await delete_message_safe(bot, user_tg_id, callback.message.message_id)
            await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)
            await callback.answer("Список опустел 😔", show_alert=True)
            return
        idx = idx % len(ids)
        p = await get_profile_by_id(ids[idx])

    await state.update_data(view_ids=ids, view_idx=idx)
    kb = get_card_keyboard(ctx, p)
    caption = _card_caption(p, idx, len(ids))
    msg_is_photo = bool(callback.message.photo)
    p_has_photo = bool(p.get('photo_url'))

    if msg_is_photo != p_has_photo:
        await delete_message_safe(bot, user_tg_id, callback.message.message_id)
        await _send_card(bot, user_tg_id, p, idx, len(ids), ctx)
        await callback.answer()
        return

    try:
        if msg_is_photo:
            fid = p.get('photo_file_id')
            media = InputMediaPhoto(media=fid or URLInputFile(p['photo_url']),
                                    caption=caption, parse_mode="HTML")
            res = await callback.message.edit_media(media=media, reply_markup=kb)
            if not fid and isinstance(res, types.Message) and res.photo:
                await update_photo_file_id(p['id'], res.photo[-1].file_id)
        else:
            await callback.message.edit_text(caption, parse_mode="HTML",
                                             disable_web_page_preview=True, reply_markup=kb)
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            pass
        else:
            await delete_message_safe(bot, user_tg_id, callback.message.message_id)
            await _send_card(bot, user_tg_id, p, idx, len(ids), ctx)
    await callback.answer()


@router.callback_query(F.data.in_({"collab:menu", "guest:menu"}))
async def card_menu_callback(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
    await state.update_data(view_ids=None, view_idx=None, view_ctx=None)
    await delete_message_safe(bot, callback.from_user.id, callback.message.message_id)
    await send_main_menu(callback.message, bot, callback.from_user.id, delete_old=False)
    await callback.answer()
