import asyncio
import logging
import sys
import os
from logging.handlers import RotatingFileHandler
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart
from bot.config import BOT_TOKEN, ADMIN_ID
from bot.database import init_db, user_has_consented, refresh_all_ratings
from bot.announce_db import get_expired_announces, remove_announce_message
from bot.handlers import start, profile, admin, admin_photo, admin_stats
from bot.handlers.start import send_main_menu, show_consent_flow
from bot.keyboards import get_main_menu_inline

os.makedirs("logs", exist_ok=True)
os.environ["PYTHONUNBUFFERED"] = "1"

formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

file_handler = RotatingFileHandler("logs/bot.log", maxBytes=5 * 1024 * 1024,
                                   backupCount=3, encoding="utf-8")
file_handler.setFormatter(formatter)
file_handler.setLevel(logging.INFO)

console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(formatter)
console_handler.setLevel(logging.INFO)

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
root_logger.handlers = []
root_logger.addHandler(file_handler)
root_logger.addHandler(console_handler)

# aiogram пишет через root — свои обработчики не нужны (иначе дубли)
aiogram_logger = logging.getLogger("aiogram")
aiogram_logger.setLevel(logging.INFO)
aiogram_logger.handlers = []
aiogram_logger.propagate = True

root_logger.info("=== БОТ ЗАПУЩЕН ===")

# Как часто проверять истёкшие анонсы (секунды)
ANNOUNCE_SWEEP_INTERVAL = 600

# Как часто пересчитывать авторейтинг (секунды). Раз в сутки — чтобы
# свежесть анкет затухала сама, без ручного /rescore.
RATING_SWEEP_INTERVAL = 86400


async def _sweep_expired_announces(bot: Bot) -> int:
    """Удалить анонсы, у которых прошли сутки после нажатия кнопки."""
    expired = await get_expired_announces()
    for tg_id, mid in expired:
        try:
            await bot.delete_message(chat_id=tg_id, message_id=mid)
        except Exception:
            # сообщение старше 48 ч Telegram удалить не даст — снимаем хотя бы кнопки
            try:
                await bot.edit_message_reply_markup(chat_id=tg_id, message_id=mid, reply_markup=None)
            except Exception:
                pass
        await remove_announce_message(tg_id, mid)
        await asyncio.sleep(0.03)
    return len(expired)


async def announce_sweeper(bot: Bot):
    """Фоновая задача: раз в 10 минут чистит истёкшие анонсы."""
    while True:
        await asyncio.sleep(ANNOUNCE_SWEEP_INTERVAL)
        try:
            n = await _sweep_expired_announces(bot)
            if n:
                root_logger.info(f"Announce sweeper: удалено истёкших анонсов: {n}")
        except Exception as e:
            root_logger.warning(f"Announce sweeper: {e}")


async def rating_sweeper():
    """Фоновая задача: раз в сутки пересчитывает авторейтинг (затухание свежести)."""
    while True:
        await asyncio.sleep(RATING_SWEEP_INTERVAL)
        try:
            changed = await refresh_all_ratings()
            if changed:
                root_logger.info(f"Rating sweeper: пересчитано анкет: {changed}")
        except Exception as e:
            root_logger.warning(f"Rating sweeper: {e}")


async def main():
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()

    await init_db()
    root_logger.info("База данных инициализирована")

    # сразу проставляем рейтинги, чтобы не ждать сутки после деплоя
    try:
        changed = await refresh_all_ratings()
        root_logger.info(f"Рейтинги пересчитаны при старте: изменено {changed}")
    except Exception as e:
        root_logger.warning(f"Не удалось пересчитать рейтинги при старте: {e}")

    dp.include_router(start.router)
    dp.include_router(profile.router)
    dp.include_router(admin.router)
    dp.include_router(admin_photo.router)
    dp.include_router(admin_stats.router)

    @dp.update.middleware()
    async def log_updates(handler, event, data):
        if hasattr(event, 'update_id') and hasattr(event, 'from_user'):
            root_logger.info(f"Update: {event.update_id} from user {event.from_user.id if event.from_user else 'unknown'}")
        return await handler(event, data)

    @dp.message(CommandStart())
    async def cmd_start(message: types.Message, bot: Bot):
        user_tg_id = message.from_user.id
        if not await user_has_consented(user_tg_id):
            await show_consent_flow(message, bot)
        else:
            await send_main_menu(message, bot, user_tg_id)
        root_logger.info(f"User {user_tg_id} pressed /start")

    sweeper_task = asyncio.create_task(announce_sweeper(bot))
    rating_task = asyncio.create_task(rating_sweeper())
    root_logger.info("Бот запущен и готов к работе...")
    try:
        await dp.start_polling(bot)
    finally:
        sweeper_task.cancel()
        rating_task.cancel()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        root_logger.info("Бот выключен пользователем")
    except Exception as e:
        root_logger.error(f"Критическая ошибка: {e}", exc_info=True)
