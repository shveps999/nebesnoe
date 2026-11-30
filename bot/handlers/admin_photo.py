import logging
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command
from bot.config import ADMIN_ID
from bot.database import (
    get_profile_by_id, get_all_profiles, update_profile_photo,
    get_user_last_message, save_user_message
)
from bot.s3_storage import upload_photo_to_s3, delete_photo_from_s3
from bot.keyboards import get_cancel_keyboard, get_main_menu_inline
from bot.handlers.start import send_menu_message, delete_message_safe

logger = logging.getLogger(__name__)
router = Router()


class AdminPhotoForm(StatesGroup):
    photo = State()


@router.message(Command("profiles"), F.from_user.id == ADMIN_ID)
async def cmd_profiles(message: types.Message):
    profiles = await get_all_profiles()
    if not profiles:
        await message.answer("Анкет пока нет.", parse_mode=None)
        return
    lines = ["📋 Анкеты: статус · ID · имя · ник"]
    for p in profiles:
        status = "✅" if p['status'] == 'approved' else ("⏳" if p['status'] == 'pending' else "❓")
        username = p.get('tg_username') or "—"
        lines.append(f"{status} #{p['id']} · {p['name']} · {username}")
    chunk, size = [], 0
    for line in lines:
        if chunk and size + len(line) + 1 > 3500:
            await message.answer("\n".join(chunk), parse_mode=None)
            chunk, size = [], 0
        chunk.append(line)
        size +=
