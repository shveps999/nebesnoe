import logging
import re
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import StateFilter
from aiogram.types import URLInputFile
from aiogram.exceptions import TelegramBadRequest
from bot.keyboards import (
    get_cancel_keyboard, get_main_menu_inline, get_manage_profile_keyboard,
    get_confirm_delete_keyboard, get_moderation_keyboard, get_multiselect_keyboard
)
from bot.database import (
    add_profile, update_profile, get_profile_by_tg_id, delete_profile_by_tg_id,
    update_profile_status, user_has_consented
)
from bot.config import ADMIN_ID, MODERATION_CHAT_ID
from bot.s3_storage import upload_photo_to_s3, delete_photo_from_s3
from bot.categories import OCCUPATIONS, LOOKING, parse_keys, labels

logger = logging.getLogger(__name__)
router = Router()


def escape_markdown(text: str) -> str:
    """Экранирует спецсимволы legacy Markdown. chr(92) = бэкслеш."""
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


class EditForm(StatesGroup):
    name = State()
    occupations = State()
    looking = State()
    tg_username = State()
    portfolio = State()
    photo = State()


async def delete_message_safe(bot: Bot, chat_id: int, message_id: int):
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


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


# ============================================
# ВХОДНЫЕ КНОПКИ
# ============================================

@router.callback_query(F.data == "add_profile")
async def add_profile_callback(callback: types.CallbackQuery, state: FSMContext):
    user_tg_id = callback.from_user.id
    if not await user_has_consented(user_tg_id):
        await callback.answer("⚠️ Сначала дайте согласие на обработку данных", show_alert=True)
        return
    profile = await get_profile_by_tg_id(user_tg_id)
    if profile and profile['status'] == 'approved':
        await callback.message.answer(
            "ℹ️ **У тебя уже есть одобренная анкета**\n\n"
            "Если хочешь обновить информацию — используй **Управление анкетой**.",
            parse_mode="Markdown",
            reply_markup=get_main_menu_inline(True, bool(profile['is_going_to_event']))
        )
        await callback.answer()
        return
    await delete_message_safe(callback.bot, user_tg_id, callback.message.message_id)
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
        await callback.message.answer("❌ У вас нет одобренной анкеты.",
                                      reply_markup=get_main_menu_inline())
        await callback.answer()
        return
    await delete_message_safe(callback.bot, user_tg_id, callback.message.message_id)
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
        await callback.message.answer("❌ У вас нет одобренной анкеты для редактирования.",
                                      reply_markup=get_main_menu_inline())
        await callback.answer()
        return
    await state.update_data(profile_id=profile['id'], is_edit=True)
    await delete_message_safe(callback.bot, user_tg_id, callback.message.message_id)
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
        await callback.message.answer("❌ У вас нет анкеты.", reply_markup=get_main_menu_inline())
        await callback.answer()
        return
    await delete_message_safe(callback.bot, user_tg_id, callback.message.message_id)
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
        await callback.message.answer("❌ Анкета не найдена.", reply_markup=get_main_menu_inline())
        await callback.answer()
        return
    if profile['photo_url']:
        await delete_photo_from_s3(profile['photo_url'])
    await delete_profile_by_tg_id(user_tg_id)
    await delete_message_safe(bot, user_tg_id, callback.message.message_id)
    await callback.message.answer("**Анкета успешно удалена**\n\n",
                                  parse_mode="Markdown", reply_markup=get_main_menu_inline())
    logger.info(f"User {user_tg_id} deleted their profile")
    await callback.answer()


@router.callback_query(F.data == "cancel_process")
async def cancel_process(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    last_msg_id = data.get('last_message_id')
    if last_msg_id:
        await delete_message_safe(bot, callback.from_user.id, last_msg_id)
    await state.clear()
    profile = await get_profile_by_tg_id(callback.from_user.id)
    has = bool(profile and profile['status'] == 'approved')
    going = bool(profile['is_going_to_event']) if has else False
    await callback.message.answer("❌ Отменено.", reply_markup=get_main_menu_inline(has, going))
    await callback.answer()


# ============================================
# ШАГ 1: ИМЯ (общий для добавления и редактирования)
# ============================================

@router.message(StateFilter(ProfileForm.name, EditForm.name), F.text)
async def process_name(message: types.Message, state: FSMContext, bot: Bot):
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

    # Предзаполнение категорий при редактировании
    occ_sel = []
    if is_edit:
        profile = await get_profile_by_tg_id(message.from_user.id)
        if profile:
            occ_sel = parse_keys(profile.get('occupations'))

    await state.update_data(name=name, occ_sel=occ_sel)
    msg = await message.answer(
        "🎭 **Род деятельности**\n\nВыбери одну или несколько категорий:",
        parse_mode="Markdown",
        reply_markup=get_multiselect_keyboard(OCCUPATIONS, occ_sel, "occ", cancel_cb="cancel_process")
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(EditForm.occupations if is_edit else ProfileForm.occupations)


# ============================================
# ШАГ 2: РОД ДЕЯТЕЛЬНОСТИ (мультивыбор)
# ============================================

@router.callback_query(StateFilter(ProfileForm.occupations, EditForm.occupations), F.data.startswith("occ:"))
async def process_occupations(callback: types.CallbackQuery, state: FSMContext):
    action = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = list(data.get("occ_sel") or [])
    is_edit = bool(data.get('is_edit'))

    if action == "done":
        if not selected:
            await callback.answer("Выбери хотя бы одну категорию ✅", show_alert=True)
            return
        look_sel = []
        if is_edit:
            profile = await get_profile_by_tg_id(callback.from_user.id)
            if profile:
                look_sel = parse_keys(profile.get('looking'))
        await state.update_data(occupations=selected, look_sel=look_sel)
        try:
            await callback.message.edit_text(
                "🔍 **Кого или что ищешь?**\n\nВыбери одну или несколько категорий:",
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
        try:
            await callback.message.edit_reply_markup(
                reply_markup=get_multiselect_keyboard(OCCUPATIONS, selected, "occ", cancel_cb="cancel_process")
            )
        except TelegramBadRequest:
            pass
    await callback.answer()


# ============================================
# ШАГ 3: КОГО ИЩУТ (мультивыбор)
# ============================================

@router.callback_query(StateFilter(ProfileForm.looking, EditForm.looking), F.data.startswith("look:"))
async def process_looking(callback: types.CallbackQuery, state: FSMContext):
    action = callback.data.split(":", 1)[1]
    data = await state.get_data()
    selected = list(data.get("look_sel") or [])
    is_edit = bool(data.get('is_edit'))

    if action == "done":
        if not selected:
            await callback.answer("Выбери хотя бы одну категорию ✅", show_alert=True)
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
        try:
            await callback.message.edit_reply_markup(
                reply_markup=get_multiselect_keyboard(LOOKING, selected, "look", cancel_cb="cancel_process")
            )
        except TelegramBadRequest:
            pass
    await callback.answer()


# ============================================
# ШАГ 4: TELEGRAM
# ============================================

@router.message(StateFilter(ProfileForm.tg_username, EditForm.tg_username), F.text)
async def process_tg_username(message: types.Message, state: FSMContext, bot: Bot):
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


# ============================================
# ШАГ 5: ССЫЛКА НА РАБОТЫ
# ============================================

@router.message(StateFilter(ProfileForm.portfolio, EditForm.portfolio), F.text)
async def process_portfolio(message: types.Message, state: FSMContext, bot: Bot):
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
    data = await state.get_data()
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])
    msg = await message.answer(
        "🔗 Пришли, пожалуйста, **ссылку текстом** или нажми **/skip**.",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)


# ============================================
# ШАГ 6: ФОТО -> СОХРАНЕНИЕ
# ============================================

@router.message(StateFilter(ProfileForm.photo, EditForm.photo), F.photo)
async def process_photo(message: types.Message, state: FSMContext, bot: Bot):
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
            await message.answer(
                "**☑️ Мы получили все данные и скоро опубликуем их в общем списке гостей**\n\n",
                parse_mode="Markdown", reply_markup=get_main_menu_inline()
            )
            logger.info(f"Profile {profile_id} edit submitted by user {message.from_user.id}")
        else:
            await update_profile_status(profile_id, 'approved')
            await message.answer(
                "⚠️ **Временная ошибка связи с сервером**\n\nИзменения не отправлены, анкета осталась без изменений. Попробуйте позже.",
                parse_mode="Markdown", reply_markup=get_main_menu_inline()
            )
        await state.clear()
        return

    profile_id = await add_profile(
        tg_id=message.from_user.id, name=data['name'],
        occupations=data['occupations'], looking=data['looking'],
        tg_username=data.get('tg_username'), photo_url=photo_url,
        portfolio_url=data.get('portfolio_url'), photo_file_id=photo_id
    )
    await message.answer(
        "**Мы получили все данные и скоро опубликуем анкету в общем списке**",
        parse_mode="Markdown", reply_markup=get_main_menu_inline()
    )
    await state.clear()
    await notify_moderation(bot, message.from_user.id, data, photo_url, profile_id, is_edit=False)
    logger.info(f"Profile {profile_id} submitted by user {message.from_user.id}")


@router.message(StateFilter(ProfileForm.photo, EditForm.photo))
async def process_photo_not_photo(message: types.Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if data.get('last_message_id'):
        await delete_message_safe(bot, message.from_user.id, data['last_message_id'])
    msg = await message.answer(
        "❌ **Нужно отправить фото!**\n\n📸 Пожалуйста, прикрепите изображение.\n",
        parse_mode="Markdown", reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)


# ============================================
# МОДЕРАЦИЯ
# ============================================

async def notify_moderation(bot: Bot, user_id: int, data: dict, photo_url: str,
                            profile_id: int, is_edit: bool) -> bool:
    safe_name = escape_markdown(data['name'])
    safe_occ = escape_markdown(labels(data.get('occupations') or [], OCCUPATIONS))
    safe_look = escape_markdown(labels(data.get('looking') or [], LOOKING))
    tg_username = data.get('tg_username')
    safe_tg = escape_markdown(tg_username) if tg_username else None
    tg_line = f"\n🔗 Тг: {safe_tg}" if safe_tg else ""
    works_line = get_works_line(data)
    title = "✏️ **Изменения анкеты на модерацию!**" if is_edit else "🔔 **Новая анкета на модерацию!**"

    text = (
        f"{title}\n\n"
        f"👤 **ID:** {profile_id}\n"
        f"🆔 **Пользователь:** {user_id}\n"
        f"📛 **Имя:** {safe_name}\n"
        f"🎭 **Деятельность:** {safe_occ}\n"
        f"🔍 **Ищет:** {safe_look}"
        f"{tg_line}{works_line}\n\n"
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
