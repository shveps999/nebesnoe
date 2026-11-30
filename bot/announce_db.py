"""
Хранение ID сообщений-анонсов, чтобы снимать с них кнопки и не плодить дубли меню.
Работает через пул проекта: bot.database._get_pool() + async with pool.acquire().
"""
import logging

from bot.database import _get_pool

logger = logging.getLogger(__name__)

_ensured = False

_CREATE = """
CREATE TABLE IF NOT EXISTS announce_messages (
    id INT AUTO_INCREMENT PRIMARY KEY,
    tg_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_announce_tg (tg_id)
)
"""


async def _ensure(cur):
    global _ensured
    if not _ensured:
        await cur.execute(_CREATE)
        _ensured = True


async def save_announce_message(tg_id: int, message_id: int):
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "INSERT INTO announce_messages (tg_id, message_id) VALUES (%s, %s)",
                    (tg_id, message_id)
                )
            await conn.commit()
    except Exception as e:
        logger.warning(f"Не удалось сохранить анонс {tg_id}/{message_id}: {e}")


async def get_announce_messages(tg_id: int) -> list:
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "SELECT message_id FROM announce_messages WHERE tg_id = %s ORDER BY message_id",
                    (tg_id,)
                )
                rows = await cur.fetchall() or []
                return [int(r[0]) for r in rows]
    except Exception as e:
        logger.warning(f"Не удалось получить анонсы {tg_id}: {e}")
        return []


async def clear_announce_messages(tg_id: int):
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute("DELETE FROM announce_messages WHERE tg_id = %s", (tg_id,))
            await conn.commit()
    except Exception as e:
        logger.warning(f"Не удалось очистить анонсы {tg_id}: {e}")
