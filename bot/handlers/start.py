import logging
import re
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import URLInputFile, InputMediaPhoto
from aiogram.exceptions import TelegramBadRequest
from bot.keyboards import (
    get_main_menu_inline, get_consent_keyboard, get_multiselect_keyboard,
    get_card_keyboard, get_back_to_menu_keyboard, get_manage_profile_keyboard,
    get_refresh_keyboard
)
from bot.database import (
    get_approved_profiles, get_event_guests, get_profile_by_id, get_profile_by_tg_id,
    get_user_last_message, save_user_message,
    get_user_list_messages, save_user_list_messages,
    update_photo_file_id, set_event_going, user_has_consented, save_user_consent
)
from bot.config import ADMIN_ID
from bot.categories import OCCUPATIONS, LOOKING, EVENT_LABEL, parse_keys, labels

logger = logging.getLogger(__name__)
router = Router()

PRIVACY_POLICY_URL = "https://docs.google.com/document/d/1bAcr5y_Ne3oFTOYPK8TXbOe09e-ZyMJhHrb8fpMug0M/edit?usp=sharing"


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


async def _delete_guest_list(bot, user_tg_id):
    """Точное удаление стены гостей по сохранённым ID"""
    ids = await get_user_list_messages(user_tg_id)
    if ids:
        for mid in ids:
            await delete_message_safe(bot, user_tg_id, mid)
        await save_user_list_messages(user_tg_id, [])


# ============================================
# ЕДИНОЕ МЕНЮ: все сообщения с кнопками меню — только через эту функцию
# ============================================

async def send_menu_message(bot: Bot, user_tg_id: int, text: str,
                            delete_old: bool = True, parse_mode: str = "Markdown"):
    profile = await get_profile_by_tg_id(user_tg_id)
    has_profile = bool(profile and profile['status'] == 'approved')
    is_going = bool(profile['is_going_to_event']) if has_profile else False

    if delete_old:
        await _delete_guest_list(bot, user_tg_id)
        last_id = await get_user_last_message(user_tg_id)
        if last_id and last_id > 0:
            await delete_message_safe(bot, user_tg_id, last_id)

    msg = await bot.send_message(
        chat_id=user_tg_id, text=text, parse_mode=parse_mode,
        reply_markup=get_main_menu_inline(has_profile, is_going)
    )
    await save_user_message(user_tg_id, msg.message_id)
    return msg


async def send_main_menu(message: types.Message, bot: Bot, user_tg_id: int, delete_old: bool = True):
    return await send_menu_message(bot, user_tg_id,
                                   "🏠 **Главное меню**\n\nВыберите действие:",
                                   delete_old=delete_old)


# ============================================
# СОГЛАСИЕ
# ============================================

async def show_consent_flow(message: types.Message, bot: Bot):
    tg_id = message.from_user.id
    await message.answer("Привет! Рады видеть тебя в нашем боте, сейчас все покажем ✨")
    consent_text = (
        "Перед тем, как начать, нам нужно получить твое согласие на обработку персональных данных:\n\n"
        "🔹 Собираем: имя, род деятельности, кого ищете, фото, никнейм в тг, ссылку на работы (по желанию)\n"
        "🔹 Удалить анкету: через меню «Управление анкетой» → «Удалить анкету»\n\n"
        "Нажимая «Согласен», вы принимаете условия Политики обработки персональных данных."
    )
    consent_msg = await message.answer(
        consent_text, parse_mode="Markdown", disable_web_page_preview=True,
        reply_markup=get_consent_keyboard()
    )
    await save_user_message(tg_id, -consent_msg.message_id)
    logger.info(f"Shown consent flow to user {tg_id}")


@router.callback_query(F.data == "consent_agree")
async def consent_agree_callback(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    await save_user_consent(user_tg_id)
    saved_id = await get_user_last_message(user_tg_id)
    if saved_id and saved_id < 0:
        consent_msg_id = abs(saved_id)
        await delete_message_safe(bot, user_tg_id, consent_msg_id)
        await delete_message_safe(bot, user_tg_id, consent_msg_id - 1)
    await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)
    await callback.answer()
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
    last_id = await get_user_last_message(user_tg_id)
    if last_id and last_id > 0:
        await delete_message_safe(bot, user_tg_id, last_id)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    await send_main_menu(callback.message, bot, user_tg_id, delete_old=False)


# ============================================
# RSVP
# ============================================

async def _toggle_rsvp(callback: types.CallbackQuery, from_manage: bool):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    profile = await get_profile_by_tg_id(user_tg_id)
    if not profile or profile['status'] != 'approved':
        await callback.answer("⚠️ Сначала добавь анкету и дождись одобрения — тогда сможешь записаться 😉", show_alert=True)
        return
    new_state = not bool(profile['is_going_to_event'])
    await set_event_going(user_tg_id, new_state)
    kb = get_manage_profile_keyboard(new_state) if from_manage else get_main_menu_inline(True, new_state)
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except TelegramBadRequest:
        pass
    if new_state:
        await callback.answer("Принято! Ты в списке гостей ✅ Теперь тебя увидят остальные", show_alert=True)
    else:
        await callback.answer("Запись отменена")
    logger.info(f"User {user_tg_id} RSVP -> {new_state}")


@router.callback_query(F.data == "rsvp_toggle")
async def rsvp_toggle_callback(callback: types.CallbackQuery):
    await _toggle_rsvp(callback, from_manage=False)


@router.callback_query(F.data == "rsvp_manage")
async def rsvp_manage_callback(callback: types.CallbackQuery):
    await _toggle_rsvp(callback, from_manage=True)


# ============================================
# КАРТОЧКИ: отправка и подпись
# ============================================

def _card_caption(p, idx, total, word="Анкета"):
    occ = labels(parse_keys(p.get('occupations')), OCCUPATIONS)
    look = labels(parse_keys(p.get('looking')), LOOKING)
    tg_line = f"\n\n🔗 Тг: {p['tg_username']}" if p.get('tg_username') else ""
    works = display_portfolio_url(p.get('portfolio_url'))
    works_line = f"\n🎨 Работы: {works}" if works else ""
    return (
        f"{p['name']}\n\n"
        f"{occ}\n\n"
        f"🔍 Ищу: {look}"
        f"{tg_line}{works_line}\n\n"
        f"— {word} {idx + 1} из {total} —"
    )


async def _send_profile_message(bot: Bot, user_tg_id: int, p: dict, caption: str, kb=None):
    """Фото по кэшу file_id; протух — по URL и обновить кэш; нет фото — текст"""
    fid = p.get('photo_file_id')
    if p.get('photo_url'):
        if fid:
            try:
                return await bot.send_photo(chat_id=user_tg_id, photo=fid, caption=caption,
                                            parse_mode=None, reply_markup=kb)
            except TelegramBadRequest:
                pass
        msg = await bot.send_photo(chat_id=user_tg_id, photo=URLInputFile(p['photo_url']),
                                   caption=caption, parse_mode=None, reply_markup=kb)
        if msg.photo:
            await update_photo_file_id(p['id'], msg.photo[-1].file_id)
        return msg
    return await bot.send_message(chat_id=user_tg_id, text=caption, parse_mode=None,
                                  disable_web_page_preview=True, reply_markup=kb)


# ============================================
# ГОСТИ: стена отдельных сообщений
# ============================================

async def _send_guest_wall(bot: Bot, user_tg_id: int, guests: list):
    await _delete_guest_list(bot, user_tg_id)
    last_id = await get_user_last_message(user_tg_id)
    if last_id and last_id > 0:
        await delete_message_safe(bot, user_tg_id, last_id)

    sent_ids = []
    total = len(guests)
    for idx, p in enumerate(guests):
        caption = _card_caption(p, idx, total, word="Гость")
        msg = await _send_profile_message(bot, user_tg_id, p, caption, kb=None)
        sent_ids.append(msg.message_id)

    tail = await bot.send_message(chat_id=user_tg_id, text=f"👥 Гостей: {total}",
                                  parse_mode=None, reply_markup=get_refresh_keyboard())
    sent_ids.append(tail.message_id)

    await save_user_list_messages(user_tg_id, sent_ids)
    await save_user_message(user_tg_id, None)
    logger.info(f"Sent guest wall ({total}) to user {user_tg_id}")


@router.callback_query(F.data == "guest_list")
async def guest_list_callback(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    if not await _can_view(user_tg_id):
        await callback.answer("⚠️ Сначала добавь свою анкету — просмотр доступен участникам 😉", show_alert=True)
        return
    await callback.answer()
    guests = await get_event_guests()
    if not guests:
        try:
            await callback.message.edit_text(
                f"Пока никто не записался на вечеринку {EVENT_LABEL} 😴\n\n"
                f"Будь первым — жми ⚡️ в главном меню!",
                parse_mode=None, reply_markup=get_back_to_menu_keyboard()
            )
        except TelegramBadRequest:
            pass
        return
    await _send_guest_wall(bot, user_tg_id, guests)


@router.callback_query(F.data == "refresh_list")
async def refresh_list_callback(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    await callback.answer("Список обновлён! 🔄")
    await _delete_guest_list(bot, user_tg_id)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    guests = await get_event_guests()
    if guests:
        await _send_guest_wall(bot, user_tg_id, guests)
    else:
        await send_menu_message(bot, user_tg_id,
                                f"Пока никто не записался на вечеринку {EVENT_LABEL} 😴",
                                parse_mode=None)


# ============================================
# КОЛЛАБА: фильтр + карусель
# ============================================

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
    await _send_card(bot, user_tg_id, profiles[0], 0, len(ids), ctx)


@router.callback_query(F.data == "collab_search")
async def collab_search_callback(callback: types.CallbackQuery, state: FSMContext):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    if not await _can_view(user_tg_id):
        await callback.answer("⚠️ Сначала добавь свою анкету — просмотр доступен участникам 😉", show_alert=True)
        return
    await callback.answer()
    await state.update_data(search_sel=[])
    try:
        await callback.message.edit_text(
            "🤝 **Кого ищем?**\n\nВыбери одну или несколько категорий, или покажи всех:",
            parse_mode="Markdown",
            reply_markup=get_multiselect_keyboard(OCCUPATIONS, [], "search",
                                                  done_text="🔍 Показать", all_button=True,
                                                  cancel_cb="back_to_menu", cancel_text="🏠 Меню")
        )
    except TelegramBadRequest:
        pass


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
            await callback.message.edit_reply_markup(
                reply_markup=get_multiselect_keyboard(OCCUPATIONS, selected, "search",
                                                      done_text="🔍 Показать", all_button=True,
                                                      cancel_cb="back_to_menu", cancel_text="🏠 Меню")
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
            await send_menu_message(bot, user_tg_id, "Список опустел 😔", parse_mode=None)
            await callback.answer()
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
                                    caption=caption, parse_mode=None)
            res = await callback.message.edit_media(media=media, reply_markup=kb)
            if not fid and isinstance(res, types.Message) and res.photo:
                await update_photo_file_id(p['id'], res.photo[-1].file_id)
        else:
            await callback.message.edit_text(caption, parse_mode=None,
                                             disable_web_page_preview=True, reply_markup=kb)
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            pass
        else:
            await delete_message_safe(bot, user_tg_id, callback.message.message_id)
            await _send_card(bot, user_tg_id, p, idx, len(ids), ctx)
    await callback.answer()


@router.callback_query(F.data == "collab:menu")
async def card_menu_callback(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
    await state.update_data(view_ids=None, view_idx=None, view_ctx=None)
    await delete_message_safe(bot, callback.from_user.id, callback.message.message_id)
    await send_main_menu(callback.message, bot, callback.from_user.id, delete_old=False)
    await callback.answer()
