import asyncio
import csv
import io
import logging
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command, StateFilter
from aiogram.types import BufferedInputFile
from aiogram.exceptions import TelegramBadRequest
from bot.keyboards import (
    get_main_menu_inline, get_clear_all_confirm_keyboard,
    get_broadcast_cancel_keyboard, get_broadcast_audience_keyboard,
    get_multiselect_keyboard, get_update_list_confirm_keyboard
)
from bot.database import (
    get_pending_profiles, get_approved_profiles, update_profile_status, get_profile_by_id,
    get_all_approved_with_photos, delete_all_approved_profiles,
    get_all_user_tg_ids, get_approved_user_tg_ids,
    reset_event_list, get_all_profiles_full, get_all_consented
)
from bot.s3_storage import delete_multiple_photos_from_s3
from bot.config import ADMIN_ID, MODERATION_CHAT_ID
from bot.categories import OCCUPATIONS, LOOKING, EVENT_LABEL, parse_keys, labels
from bot.handlers.profile import escape_markdown
from bot.handlers.start import send_menu_message

logger = logging.getLogger(__name__)
router = Router()

MENU_TEXT = "🏠 **Главное меню**\n\nВыберите действие:"


class AdminEdit(StatesGroup):
    comment = State()


class BroadcastForm(StatesGroup):
    message = State()
    audience = State()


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
            "**Твоя визитка опубликована!**\n\n"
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
    logger.info(f"Profile {profile_id} approved by admin {callback.from_user.id}")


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
        "✏️ **Введите комментарий для пользователя**\n\nЧто нужно исправить в анкете?",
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
            f"Пожалуйста, заполни визитку заново через меню."
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить комментарий пользователю {profile['tg_id']}: {e}")
    moderation_message_id = data.get('moderation_message_id')
    moderation_chat_id = data.get('moderation_chat_id', MODERATION_CHAT_ID)
    if moderation_message_id:
        try:
            await bot.delete_message(chat_id=moderation_chat_id, message_id=moderation_message_id)
        except Exception as e:
            logger.error(f"Не удалось удалить сообщение модерации: {e}")
    await state.clear()
    await send_menu_message(bot, message.from_user.id, "✅ **Сообщение отправлено пользователю!**")
    logger.info(f"Comment sent to user {profile['tg_id']} for profile {profile_id}")


# ============================================
# /update_list — ОЧИСТКА СПИСКА ГОСТЕЙ (анкеты остаются!)
# ============================================

@router.message(Command("update_list"), F.from_user.id == ADMIN_ID)
async def cmd_update_list(message: types.Message):
    await message.answer(
        f"⚠️ **Новый ивент?**\n\n"
        f"Это снимет отметку «иду» со **всех** гостей вечеринки {EVENT_LABEL}.\n\n"
        f"✅ Сами анкеты останутся в базе и в поиске коллаб — "
        f"людям нужно будет просто заново нажать ⚡️ на новый ивент.\n\n"
        f"Не забудь обновить дату: `EVENT_LABEL` в .env + рестарт.",
        parse_mode="Markdown", reply_markup=get_update_list_confirm_keyboard()
    )


@router.callback_query(F.data == "update_list_confirm")
async def update_list_confirm(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    count = await reset_event_list()
    await callback.message.edit_text(
        f"✅ Список гостей очищен: снято отметок — **{count}**.\n\n"
        f"Анкеты в постоянной базе не тронуты.",
        parse_mode="Markdown"
    )
    await send_menu_message(bot, callback.from_user.id, MENU_TEXT)
    await callback.answer()
    logger.info(f"Admin {callback.from_user.id} reset event list ({count})")


@router.callback_query(F.data == "update_list_cancel")
async def update_list_cancel(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    await callback.message.edit_text("❌ Отменено. Список гостей не тронут.", parse_mode=None)
    await send_menu_message(bot, callback.from_user.id, MENU_TEXT)
    await callback.answer()


# ============================================
# /export — CSV со всеми пользователями (открывается в Google Таблице)
# ============================================

@router.message(Command("export"), F.from_user.id == ADMIN_ID)
async def cmd_export(message: types.Message, bot: Bot):
    profiles = await get_all_profiles_full()
    consented = await get_all_consented()
    consent_map = {c['tg_id']: c['consented_at'] for c in consented}
    profile_tg_ids = {p['tg_id'] for p in profiles}

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=';')
    writer.writerow(["tg_id", "Имя", "Telegram", "Род деятельности", "Кого ищут",
                     "Работы", "Фото", "Статус анкеты", f"Идёт на ивент {EVENT_LABEL}", "Согласие от"])
    status_ru = {'approved': 'опубликована', 'pending': 'на модерации'}
    for p in profiles:
        writer.writerow([
            p['tg_id'], p['name'], p.get('tg_username') or "",
            labels(parse_keys(p.get('occupations')), OCCUPATIONS),
            labels(parse_keys(p.get('looking')), LOOKING),
            p.get('portfolio_url') or "", p.get('photo_url') or "",
            status_ru.get(p['status'], p['status']),
            "да" if p['is_going_to_event'] else "нет",
            str(consent_map.get(p['tg_id'], "")),
        ])
    for c in consented:
        if c['tg_id'] not in profile_tg_ids:
            writer.writerow([c['tg_id'], "", "", "", "", "", "", "без анкеты", "нет", str(c['consented_at'] or "")])

    data = buf.getvalue().encode('utf-8-sig')  # BOM — чтобы Excel/Google не поломали кириллицу
    await bot.send_document(
        chat_id=message.from_user.id,
        document=BufferedInputFile(data, filename="nebesnoe_users.csv"),
        caption=(
            f"📊 Выгрузка: {len(profiles)} анкет + {len(consented) - len(profile_tg_ids & set(consent_map))} юзеров без анкет.\n\n"
            f"Открыть в Google Таблице: создай пустую таблицу → Файл → Импорт → Загрузить этот файл."
        ),
        parse_mode=None
    )
    logger.info(f"Admin {message.from_user.id} exported CSV ({len(profiles)} profiles)")


# ============================================
# /clear_all — УДАЛЕНИЕ ВСЕХ ОДОБРЕННЫХ АНКЕТ (постоянная база!)
# ============================================

@router.message(Command("clear_all"), F.from_user.id == ADMIN_ID)
async def cmd_clear_all(message: types.Message):
    await message.answer(
        "⚠️ **ВНИМАНИЕ!**\n\n"
        "Это удалит **ВСЕ опубликованные анкеты** из постоянной базы и фото из S3.\n"
        "Для смены ивента используй /update_list — он только чистит список гостей!\n\n"
        "Это действие **НЕЛЬЗЯ ОТМЕНИТЬ**. Подтвердите:",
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
    await send_menu_message(bot, callback.from_user.id, MENU_TEXT)
    await callback.answer()


@router.callback_query(F.data == "clear_all_cancel")
async def clear_all_cancel(callback: types.CallbackQuery, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("❌ Доступ запрещен", show_alert=True)
        return
    await callback.message.edit_text("❌ **Удаление отменено.**", parse_mode="Markdown")
    await send_menu_message(bot, callback.from_user.id, MENU_TEXT)
    await callback.answer()


@router.message(Command("broadcast"), F.from_user.id == ADMIN_ID)
async def cmd_broadcast(message: types.Message, state: FSMContext):
    await message.answer(
        "📢 **Рассылка уведомлений**\n\n"
        "Введите текст сообщения (поддерживается **Markdown**).\n\n"
        "❌ /cancel для отмены",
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
    preview = (
        f"📢 **Предпросмотр рассылки**\n\n"
        f"📝 **Текст:**\n{escape_markdown(text)}\n\n"
        f"Кому отправляем?"
    )
    await message.answer(preview, parse_mode="Markdown",
                         reply_markup=get_broadcast_audience_keyboard(count_all, count_approved))
    await state.set_state(BroadcastForm.audience)


@router.callback_query(F.data == "broadcast_cancel", StateFilter(BroadcastForm.message, BroadcastForm.audience))
async def broadcast_cancel(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    await state.clear()
    try:
        await callback.message.edit_text("❌ **Рассылка отменена**", parse_mode="Markdown")
    except TelegramBadRequest:
        pass
    await send_menu_message(bot, callback.from_user.id, MENU_TEXT)
    await callback.answer()


@router.callback_query(F.data == "broadcast_all", BroadcastForm.audience)
async def broadcast_send_all(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    ids = await get_all_user_tg_ids()
    await _send_broadcast(callback, state, bot, ids, "всем")


@router.callback_query(F.data == "broadcast_approved_only", BroadcastForm.audience)
async def broadcast_send_approved(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    ids = await get_approved_user_tg_ids()
    await _send_broadcast(callback, state, bot, ids, "с одобренной анкетой")


@router.callback_query(F.data == "broadcast_cats", BroadcastForm.audience)
async def broadcast_cats(callback: types.CallbackQuery, state: FSMContext):
    await state.update_data(bcat_sel=[])
    try:
        await callback.message.edit_text(
            "🎯 **Кому шлём?**\n\nВыбери категории (мультивыбор), потом «Отправить»:",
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
        await send_menu_message(bot, callback.from_user.id, MENU_TEXT)
        return

    await callback.message.edit_text("⏳ **Отправка...**\n\nПожалуйста, подождите.", parse_mode="Markdown")
    await callback.answer()

    sent = failed = blocked = 0
    for user_id in user_ids:
        try:
            await bot.send_message(chat_id=user_id, text=text, parse_mode="Markdown")
            sent += 1
            await asyncio.sleep(0.05)
        except Exception as e:
            error_str = str(e).lower()
            if "forbidden" in error_str or "blocked" in error_str:
                blocked += 1
            else:
                failed += 1
            logger.warning(f"Failed to send to {user_id}: {e}")

    report = (
        f"✅ **Рассылка завершена!**\n\n"
        f"📊 Получателей: **{len(user_ids)}** ({target})\n"
        f"• ✅ Доставлено: **{sent}**\n"
        f"• ❌ Ошибок: **{failed}**\n"
        f"• 🚫 Заблокировали бота: **{blocked}**"
    )
    await callback.message.edit_text(report, parse_mode="Markdown")
    await state.clear()
    await send_menu_message(bot, callback.from_user.id, MENU_TEXT)
    logger.info(f"Broadcast by admin: sent={sent}, failed={failed}, blocked={blocked}, target={target}")
