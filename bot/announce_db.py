"""
Хранение ID сообщений-анонсов, чтобы потом снимать с них кнопки
и не плодить дубли меню. Таблица создаётся сама при первом использовании.
"""
import logging

from bot.database import get_connection

logger = logging.getLogger(__name__)

_ensured = False

_CREATE = """
CREATE TABLE IF NOT EXISTS announce_messages (
    id INT AUTO_INCREMENT PRIMARY KEY,
    tg_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_announce_tg (tg_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


async def _ensure(cur):
    global _ensured
    if not _ensured:
        await cur.execute(_CREATE)
        _ensured = True


async def save_announce_message(tg_id: int, message_id: int):
    try:
        conn = await get_connection()
        try:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "INSERT INTO announce_messages (tg_id, message_id) VALUES (%s, %s)",
                    (tg_id, message_id)
                )
            await conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Не удалось сохранить анонс {tg_id}/{message_id}: {e}")


async def get_announce_messages(tg_id: int) -> list:
    try:
        conn = await get_connection()
        try:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "SELECT message_id FROM announce_messages WHERE tg_id = %s ORDER BY message_id",
                    (tg_id,)
                )
                rows = await cur.fetchall() or []
                return [int(r["message_id"] if isinstance(r, dict) else r[0]) for r in rows]
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Не удалось получить анонсы {tg_id}: {e}")
        return []


async def clear_announce_messages(tg_id: int):
    try:
        conn = await get_connection()
        try:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute("DELETE FROM announce_messages WHERE tg_id = %s", (tg_id,))
            await conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Не удалось очистить анонсы {tg_id}: {e}")
