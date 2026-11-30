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
    get_multiselect_keyboard,\n\n{str(e)}", parse_mode="Markdown")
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
