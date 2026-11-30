"""
ID сообщения с гифкой/картинкой, которая висит над меню.
Нужен, чтобы удалять старую гифку перед показом нового меню.
"""
import logging

from bot.database import _get_pool

logger = logging.getLogger(__name__)

_ensured = False

_CREATE = """
CREATE TABLE IF NOT EXISTS menu_media_messages (
    tg_id BIGINT PRIMARY KEY,
    message_id BIGINT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
)
"""


async def _ensure(cur):
    global _ensured
    if not _ensured:
        await cur.execute(_CREATE)
        _ensured = True


async def save_menu_media_message(tg_id: int, message_id: int):
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "INSERT INTO menu_media_messages (tg_id, message_id) VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE message_id = %s",
                    (tg_id, message_id, message_id)
                )
            await conn.commit()
    except Exception as e:
        logger.warning(f"Не удалось сохранить меню-медиа {tg_id}/{message_id}: {e}")


async def get_menu_media_message(tg_id: int):
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "SELECT message_id FROM menu_media_messages WHERE tg_id = %s", (tg_id,)
                )
                row = await cur.fetchone()
                return int(row[0]) if row else None
    except Exception as e:
        logger.warning(f"Не удалось получить меню-медиа {tg_id}: {e}")
        return None


async def clear_menu_media_message(tg_id: int):
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute("DELETE FROM menu_media_messages WHERE tg_id = %s", (tg_id,))
            await conn.commit()
    except Exception as e:
        logger.warning(f"Не удалось очистить меню-медиа {tg_id}: {e}")
