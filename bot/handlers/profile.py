import logging
import re
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import StateFilter
from aiogram.types import URLInputFile
from aiogram.exceptions import TelegramBadRequest
from bot.keyboards import (
    get_cancel_keyboard, get_manage_profile_keyboard,
    get_confirm_delete_keyboard, get_moderation_keyboard, get_multiselect_keyboard,
    get_event_question_keyboard
)
from bot.database import (
    add_profile, update_profile, get_profile_by_tg_id, delete_profile_by_tg_id,
    update_profile_status, user_has_consented
)
from bot.config import ADMIN_ID, MODERATION_CHAT_ID
from bot.s3_storage import upload_photo_to_s3, delete_photo_from_s3
from bot.settings import is_event_enabled, get_event_label
from bot.categories import OCCUPATIONS, LOOKING, OCCUPATIONS_PLAIN, LOOKING_PLAIN, parse_keys, labels
from bot.handlers.start import (
    send_menu_message, send_main_menu, delete_message_safe,
    _drop_menu_anchor, _drop_menu_media
)

logger = logging.getLogger(__name__)
router = Router()


def escape_markdown(text: str) -> str:
    if not text:
        return text
    escape_chars = r'\_*[`'
    backslash = chr(92)
    return ''.join(backslash + char if char in escape_chars else char for char in text)


class ProfileForm(StatesGroup):
    name = State()
    occupations = State()
    looking = State()
    tg_username = State()
    portfolio = State()
    photo = State()
    event = State()


class EditForm(StatesGroup):
    name = State()
    occupations = State()
    looking = State()
    tg_username = State()
    portfolio = State()
    photo = State()


def validate_tg_username(text: str) -> bool:
    text = text.strip()
    if text.lower() in ('skip', '/skip', 'оставить'):
        return True
    if not text.startswith('@'):
        return False
    return bool(re.match(r'^@[a-zA-Z0-9_]{3,32}$', text))


def format_tg_username(text: str):
    text = text.strip()
    if text.lower() in ('skip', '/skip'):
        return None
    if not text.startswith('@'):
        return '@' + text
    return text


def normalize_portfolio_url(text: str):
    text = text.strip()
    if text.lower() in ('skip', '/skip'):
        return None
    if not re.match(r'^https?://', text, flags=re.IGNORECASE):
        text = 'https://' + text
    return text


def validate_portfolio_url(text: str) -> bool:
    if not text or len(text) > 300:
        return False
    if re.search(r'[\s()<>\[\]`*]', text):
        return False
    return bool(re.match(r'^https?://[^\s/?#]+\.[^\s/?#]{2,}\S*$', text, flags=re.IGNORECASE))


def get_works_line(data: dict) -> str:
    portfolio_url = data.get('portfolio_url')
    if not portfolio_url:
        return ""
    short = re.sub(r'^https?://', '', portfolio_url.strip(), flags=re.IGNORECASE)
    safe_text = escape_markdown(short)
    safe_url = portfolio_url.replace(chr(92), chr(92) * 2)
    return f"\n🎨 Работы: [{safe_text}]({safe_url})"


def format_selected(selected: list, mapping: dict) -> str:
    """Форматирует список выбранных категорий для отображения (без эмодзи)"""
    if not selected:
        return "ничего"
    # Используем plain-словари для отображения
    plain_mapping = OCCUPATIONS_PLAIN if mapping == OCCUPATIONS else LOOKING_PLAIN
    return ", ".join([plain_mapping.get(key, key) for key in selected])


TG_PROMPT = (
    "📱 **Твой Telegram для связи**\n\n"
    "Введи никнейм в формате **@username**\n\n"
    "💡 Или нажми **/skip** чтобы пропустить:"
)
TG_PROMPT_EDIT = (
    "📱 **Твой Telegram для связи**\n\n"
    "Введи никнейм в формате **@username**, напиши «оставить» чтобы не менять, "
    "или **/skip** чтобы убрать:"
)
PORTFOLIO_PROMPT = (
    "🎨 **Ссылка на твои работы**\n\n"
    "Отправь ссылку, где можно посмотреть твои работы: музыкальные стриминги, insta, канал, behance - что угодно.\n\n"
    "💡 Или нажми **/skip** чтобы пропустить:"
)
PORTFOLIO_PROMPT_EDIT = (
    "🎨 **Ссылка на твои работы**\n\n"
    "Отправь ссылку, напиши «оставить» чтобы не менять, "
    "или **/skip** чтобы убрать ссылку из анкеты:"
)
PHOTO_PROMPT = "📸 **Теперь отправь свое фото, чтобы тебя могли узнать на ивенте**\n\n"


async def _leave_menu(bot: Bot, user_tg_id: int, callback_message_id: int):
    """Убрать меню-гифку перед входом в форму/экран анкеты."""
    await _drop_menu_anchor(bot, user_tg_id)
    await _drop_menu_media(bot, user_tg_id)
    await delete_message_safe(bot, user_tg_id, callback_message_id)


@router.callback_query(F.data == "add_profile")
async def add_profile_callback(callback: types.CallbackQuery, state: FSMContext):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    profile = await get_profile_by_tg_id(user_tg_id)
    if profile and profile['status'] == 'approved':
        await send_menu_message(
            callback.bot, user_tg_id,
            "ℹ️ **У тебя уже есть одобренная анкета**\n\n"
            "Если хочешь обновить информацию — используй **Управление анкетой**."
        )
        await callback.answer()
        return
    await _leave_menu(callback.bot, user_tg_id, callback.message.message_id)
    msg = await callback.message.answer(
        "📩 **Заполнение анкеты**\n\nВведи **Имя**:",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id, is_edit=False)
    await state.set_state(ProfileForm.name)
    await callback.answer()
    logger.info(f"Started profile form for user {user_tg_id}")


@router.callback_query(F.data == "manage_profile")
async def manage_profile_callback(callback: types.CallbackQuery):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    profile = await get_profile_by_tg_id(user_tg_id)
    if not profile or profile['status'] != 'approved':
        await send_menu_message(callback.bot, user_tg_id, "❌ У вас нет одобренной анкеты.")
        await callback.answer()
        return
    await _leave_menu(callback.bot, user_tg_id, callback.message.message_id)
    await callback.message.answer(
        "⚙️ **Управление анкетой**\n\nВыбери действие:",
        parse_mode="Markdown",
        reply_markup=get_manage_profile_keyboard(bool(profile['is_going_to_event']))
    )
    await callback.answer()


@router.callback_query(F.data == "edit_profile")
async def edit_profile_callback(callback: types.CallbackQuery, state: FSMContext):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    profile = await get_profile_by_tg_id(user_tg_id)
    if not profile or profile['status'] != 'approved':
        await send_menu_message(callback.bot, user_tg_id, "❌ У вас нет одобренной анкеты для редактирования.")
        await callback.answer()
        return
    await state.update_data(profile_id=profile['id'], is_edit=True)
    await _leave_menu(callback.bot, user_tg_id, callback.message.message_id)
    msg = await callback.message.answer(
        f"📝 **Редактирование анкеты**\n\n"
        f"Текущее имя: {profile['name']}\n\n"
        f"Введи **новое имя** (или напиши «оставить» чтобы не менять):",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(EditForm.name)
    await callback.answer()


@router.callback_query(F.data == "delete_profile")
async def delete_profile_callback(callback: types.CallbackQuery):
    user_tg_id = callback.from_user.id
    profile = await get_profile_by_tg_id(user_tg_id)
    if not profile:
        await send_menu_message(callback.bot, user_tg_id, "❌ У вас нет анкеты.")
        await callback.answer()
        return
    await _leave_menu(callback.bot, user_tg_id, callback.message.message_id)
    await callback.message.answer(
        "⚠️ **Удаление анкеты**\n\n"
        "Уверен? Анкета исчезнет из поиска коллаб и из списка гостей.\n\n",
        parse_mode="Markdown", reply_markup=get_confirm_delete_keyboard()
    )
    await callback.answer()


@router.callback_query(F.data == "delete_profile_confirm")
async def delete_profile_confirm(callback: types.CallbackQuery, bot: Bot):
    user_tg_id = callback.from_user.id
    profile = await get_profile_by_tg_id(user_tg_id)
    if not profile:
        await send_menu_message(bot, user_tg_id, "❌ Анкета не найдена.")
        await callback.answer()
        return
    if profile['photo_url']:
        await delete_photo_from_s3(profile['photo_url'])
    await delete_profile_by_tg_id(user_tg_id)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    await send_menu_message(bot, user_tg_id, "**Анкета успешно удалена**\n\n")
    logger.info(f"User {user_tg_id} deleted their profile")
    await callback.answer()


@router.callback_query(F.data == "cancel_process")
async def cancel_process(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if data.get('last_message_id'):
        await delete_message_safe(bot, callback.from_user.id, data['last_message_id'])
    await state.clear()
    await delete_message_safe(bot, callback.from_user.id, callback.message.message_id)
    await send_main_menu(callback.message, bot, callback.from_user.id)
    await callback.answer("❌ Отменено")


@router.message(StateFilter(ProfileForm.name, EditForm.name), F.text)
async def process_name(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    is_edit = bool(data.get('is_edit'))
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])

    text = message.text.strip()
    if is_edit and text.lower() == 'оставить':
        profile = await get_profile_by_tg_id(message.from_user.id)
        name = profile['name'] if profile else ''
    else:
        if len(text) < 2:
            msg = await message.answer("❌ Имя слишком короткое.", reply_markup=get_cancel_keyboard())
            await state.update_data(last_message_id=msg.message_id)
            return
        name = text

    occ_sel = []
    if is_edit:
        profile = await get_profile_by_tg_id(message.from_user.id)
        if profile:
            occ_sel = parse_keys(profile.get('occupations'))

    await state.update_data(name=name, occ_sel=occ_sel)

    selected_text = format_selected(occ_sel, OCCUPATIONS)
    msg = await message.answer(
        f"🎭 **Род деятельности**\n\n"
        f"Выбери одну или несколько категорий.\n\n"
        f"**Выбрано:** {selected_text}",
        parse_mode="Markdown",
        reply_markup=get_multiselect_keyboard(OCCUPATIONS, occ_sel, "occ", cancel_cb="cancel_process")
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(EditForm.occupations if is_edit else ProfileForm.occupations)


@router.callback_query(StateFilter(ProfileForm.occupations, EditForm.occupations), F.data.startswith("occ:"))
async def process_occupations(callback: types.CallbackQuery, state: FSMContext):
    action = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = list(data.get("occ_sel") or [])
    is_edit = bool(data.get('is_edit'))

    if action == "done":
        if not selected:
            await callback.answer("Выбери хотя бы одну категорию ⭐️", show_alert=True)
            return
        look_sel = []
        if is_edit:
            profile = await get_profile_by_tg_id(callback.from_user.id)
            if profile:
                look_sel = parse_keys(profile.get('looking'))
        await state.update_data(occupations=selected, look_sel=look_sel)

        selected_text = format_selected(look_sel, LOOKING)
        try:
            await callback.message.edit_text(
                f"🔍 **Кого или что ищешь?**\n\n"
                f"Выбери одну или несколько категорий.\n\n"
                f"**Выбрано:** {selected_text}",
                parse_mode="Markdown",
                reply_markup=get_multiselect_keyboard(LOOKING, look_sel, "look", cancel_cb="cancel_process")
            )
        except TelegramBadRequest:
            pass
        await state.set_state(EditForm.looking if is_edit else ProfileForm.looking)
        await callback.answer()
        return

    if action in OCCUPATIONS:
        if action in selected:
            selected.remove(action)
        else:
            selected.append(action)
        await state.update_data(occ_sel=selected)

        selected_text = format_selected(selected, OCCUPATIONS)
        try:
            await callback.message.edit_text(
                f"🎭 **Род деятельности**\n\n"
                f"Выбери одну или несколько категорий.\n\n"
                f"**Выбрано:** {selected_text}",
                parse_mode="Markdown",
                reply_markup=get_multiselect_keyboard(OCCUPATIONS, selected, "occ", cancel_cb="cancel_process")
            )
        except TelegramBadRequest:
            pass
    await callback.answer()


@router.callback_query(StateFilter(ProfileForm.looking, EditForm.looking), F.data.startswith("look:"))
async def process_looking(callback: types.CallbackQuery, state: FSMContext):
    action = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = list(data.get("look_sel") or [])
    is_edit = bool(data.get('is_edit'))

    if action == "done":
        if not selected:
            await callback.answer("Выбери хотя бы одну категорию ⭐️", show_alert=True)
            return
        await state.update_data(looking=selected)
        try:
            await callback.message.edit_text(
                TG_PROMPT_EDIT if is_edit else TG_PROMPT,
                parse_mode="Markdown", reply_markup=get_cancel_keyboard()
            )
        except TelegramBadRequest:
            pass
        await state.set_state(EditForm.tg_username if is_edit else ProfileForm.tg_username)
        await callback.answer()
        return

    if action in LOOKING:
        if action in selected:
            selected.remove(action)
        else:
            selected.append(action)
        await state.update_data(look_sel=selected)

        selected_text = format_selected(selected, LOOKING)
        try:
            await callback.message.edit_text(
                f"🔍 **Кого или что ищешь?**\n\n"
                f"Выбери одну или несколько категорий.\n\n"
                f"**Выбрано:** {selected_text}",
                parse_mode="Markdown",
                reply_markup=get_multiselect_keyboard(LOOKING, selected, "look", cancel_cb="cancel_process")
            )
        except TelegramBadRequest:
            pass
    await callback.answer()


@router.message(StateFilter(ProfileForm.tg_username, EditForm.tg_username), F.text)
async def process_tg_username(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    is_edit = bool(data.get('is_edit'))
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])
    text = message.text.strip()

    if is_edit and text.lower() == 'оставить':
        profile = await get_profile_by_tg_id(message.from_user.id)
        tg_username = profile.get('tg_username') if profile else None
    elif text.lower() in ('skip', '/skip'):
        tg_username = None
    elif not validate_tg_username(text):
        msg = await message.answer(
            "❌ **Неверный формат**\n\nНикнейм: @, 3-32 символа, буквы/цифры/_\n\n"
            "Попробуй еще раз или **/skip**:",
            parse_mode="Markdown", reply_markup=get_cancel_keyboard()
        )
        await state.update_data(last_message_id=msg.message_id)
        return
    else:
        tg_username = format_tg_username(text)

    await state.update_data(tg_username=tg_username)
    msg = await message.answer(
        PORTFOLIO_PROMPT_EDIT if is_edit else PORTFOLIO_PROMPT,
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(EditForm.portfolio if is_edit else ProfileForm.portfolio)


@router.message(StateFilter(ProfileForm.portfolio, EditForm.portfolio), F.text)
async def process_portfolio(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    is_edit = bool(data.get('is_edit'))
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])
    text = message.text.strip()

    if is_edit and text.lower() == 'оставить':
        profile = await get_profile_by_tg_id(message.from_user.id)
        url = profile.get('portfolio_url') if profile else None
    elif text.lower() in ('skip', '/skip'):
        url = None
    else:
        url = normalize_portfolio_url(text)
        if not validate_portfolio_url(url):
            msg = await message.answer(
                "❌ **Не похоже на ссылку**\n\nПришли одну ссылку без пробелов, например:\n"
                "**https://behance.net/username**\n\nПопробуй еще раз или **/skip**:",
                parse_mode="Markdown", reply_markup=get_cancel_keyboard()
            )
            await state.update_data(last_message_id=msg.message_id)
            return

    await state.update_data(portfolio_url=url)
    msg = await message.answer(PHOTO_PROMPT, parse_mode="Markdown", reply_markup=get_cancel_keyboard())
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(EditForm.photo if is_edit else ProfileForm.photo)


@router.message(StateFilter(ProfileForm.portfolio, EditForm.portfolio))
async def process_portfolio_not_text(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])
    msg = await message.answer(
        "🔗 Пришли, пожалуйста, **ссылку текстом** или нажми **/skip**.",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)


@router.message(StateFilter(ProfileForm.photo, EditForm.photo), F.photo)
async def process_photo(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    is_edit = bool(data.get('is_edit'))
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])

    photo_id = message.photo[-1].file_id
    try:
        photo_url = await upload_photo_to_s3(photo_id, bot)
    except Exception as e:
        logger.error(f"Ошибка загрузки в S3: {e}")
        msg = await message.answer("❌ Ошибка загрузки фото. Попробуй еще раз.",
                                   reply_markup=get_cancel_keyboard())
        await state.update_data(last_message_id=msg.message_id)
        return

    if is_edit:
        profile_id = data.get('profile_id')
        profile = await get_profile_by_tg_id(message.from_user.id)
        if profile and profile['photo_url']:
            await delete_photo_from_s3(profile['photo_url'])
        await update_profile(
            profile_id, data['name'], data['occupations'], data['looking'],
            data.get('tg_username'), photo_url,
            portfolio_url=data.get('portfolio_url'), photo_file_id=photo_id
        )
        sent = await notify_moderation(bot, message.from_user.id, data, photo_url, profile_id, is_edit=True)
        if sent:
            await send_menu_message(bot, message.from_user.id,
                                    "**☑️ Мы получили все данные и скоро опубликуем их в общем списке сообщества**\n\n")
            logger.info(f"Profile {profile_id} edit submitted by user {message.from_user.id}")
        else:
            await update_profile_status(profile_id, 'approved')
            await send_menu_message(bot, message.from_user.id,
                                    "⚠️ **Временная ошибка связи с сервером**\n\nИзменения не отправлены, анкета осталась без изменений. Попробуйте позже.")
        await state.clear()
        return

    # Новая анкета. Если ивент включён — последний вопрос про участие,
    # анкету создаём только после ответа.
    if is_event_enabled():
        await state.update_data(photo_url=photo_url, photo_file_id=photo_id)
        msg = await message.answer(
            f"⚡️ **Идёшь на вечеринку {escape_markdown(get_event_label())}?**\n\n"
            f"Если да — после одобрения анкеты ты сразу окажешься в списке гостей "
            f"«Кто будет на вечеринке».\n"
            f"Если нет — анкета будет только в сообществе, записаться можно позже из меню.",
            parse_mode="Markdown", reply_markup=get_event_question_keyboard()
        )
        await state.update_data(last_message_id=msg.message_id)
        await state.set_state(ProfileForm.event)
        return

    await _finish_new_profile(bot, message.from_user.id, state, photo_url, photo_id, going=False)


@router.message(StateFilter(ProfileForm.photo, EditForm.photo))
async def process_photo_not_photo(message: types.Message, state: FSMContext, bot: Bot):
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])
    msg = await message.answer(
        "❌ **Нужно отправить фото!**\n\n📸 Пожалуйста, прикрепите изображение.\n",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)


async def _finish_new_profile(bot: Bot, user_tg_id: int, state: FSMContext,
                              photo_url: str, photo_id: str, going: bool):
    """Создаёт анкету после последнего шага и отправляет её на модерацию.

    Флаг «иду» уходит в INSERT сразу: пока анкета pending, в списке гостей
    её не видно, а после одобрения она попадает туда автоматически.
    """
    data = await state.get_data()
    profile_id = await add_profile(
        tg_id=user_tg_id, name=data['name'],
        occupations=data['occupations'], looking=data['looking'],
        tg_username=data.get('tg_username'), photo_url=photo_url,
        portfolio_url=data.get('portfolio_url'), photo_file_id=photo_id,
        is_going_to_event=going
    )
    await send_menu_message(bot, user_tg_id,
                            "**Мы получили все данные и скоро опубликуем анкету в общем списке**")
    if is_event_enabled():
        data['is_going_to_event'] = going
    await state.clear()
    await notify_moderation(bot, user_tg_id, data, photo_url, profile_id, is_edit=False)
    logger.info(f"Profile {profile_id} submitted by user {user_tg_id} (going={going})")


@router.callback_query(StateFilter(ProfileForm.event), F.data.startswith("newprofile:"))
async def process_event_choice(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    user_tg_id = callback.from_user.id
    # если ивент успели выключить, пока человек отвечал, — не записываем
    going = callback.data.split(":", 1)[1] == "go" and is_event_enabled()

    data = await state.get_data()
    if data.get('last_message_id'):
        await delete_message_safe(bot, user_tg_id, data['last_message_id'])

    photo_url = data.get('photo_url')
    photo_id = data.get('photo_file_id')
    if not photo_url or not data.get('name'):
        await state.clear()
        await send_menu_message(bot, user_tg_id,
                                "❌ Данные анкеты потерялись, заполни заново.", parse_mode=None)
        await callback.answer()
        return

    await callback.answer("⚡️ Принято, увидимся на вечеринке!" if going else "Принято")
    await _finish_new_profile(bot, user_tg_id, state, photo_url, photo_id, going)


@router.message(StateFilter(ProfileForm.event))
async def process_event_choice_not_button(message: types.Message, state: FSMContext, bot: Bot):
    """На последнем шаге ждём кнопку, а не текст/фото."""
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])
    msg = await message.answer(
        f"⚡️ **Идёшь на вечеринку {escape_markdown(get_event_label())}?**\n\n"
        f"Нажми одну из кнопок ниже.",
        parse_mode="Markdown", reply_markup=get_event_question_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)


async def notify_moderation(bot: Bot, user_id: int, data: dict, photo_url: str,
                            profile_id: int, is_edit: bool) -> bool:
    safe_name = escape_markdown(data['name'])
    safe_occ = escape_markdown(labels(data.get('occupations') or [], OCCUPATIONS_PLAIN))
    safe_look = escape_markdown(labels(data.get('looking') or [], LOOKING_PLAIN))
    tg_username = data.get('tg_username')
    safe_tg = escape_markdown(tg_username) if tg_username else None
    tg_line = f"\n🔗 Тг: {safe_tg}" if safe_tg else ""
    works_line = get_works_line(data)
    going = data.get('is_going_to_event')
    going_line = ""
    if going is not None:
        going_line = f"\n⚡️ **На вечеринку:** {'идёт' if going else 'не идёт'}"
    title = "✏️ **Изменения анкеты на модерацию!**" if is_edit else "🔔 **Новая анкета на модерацию!**"

    text = (
        f"{title}\n\n"
        f"👤 **ID:** {profile_id}\n"
        f"🆔 **Пользователь:** {user_id}\n"
        f"📛 **Имя:** {safe_name}\n"
        f"🎭 **Деятельность:** {safe_occ}\n"
        f"🔍 **Ищет:** {safe_look}"
        f"{tg_line}{works_line}{going_line}\n\n"
        f"⏳ **Статус:** На модерации"
    )

    for chat_id in (MODERATION_CHAT_ID, ADMIN_ID):
        try:
            if photo_url:
                await bot.send_photo(chat_id=chat_id, photo=URLInputFile(photo_url),
                                     caption=text, parse_mode="Markdown",
                                     reply_markup=get_moderation_keyboard(profile_id))
            else:
                await bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown",
                                       reply_markup=get_moderation_keyboard(profile_id))
            logger.info(f"Moderation sent to {chat_id} for profile {profile_id} (edit={is_edit})")
            return True
        except Exception as e:
            logger.error(f"Ошибка отправки в чат модерации {chat_id}: {e}")
    return False
