"""
Хранение ID сообщений-анонсов: снятие кнопок, автоудаление через сутки
после нажатия кнопки, зачистка перед новым анонсом.
Работает через пул проекта: bot.database._get_pool() + async with pool.acquire().
"""
import logging

from bot.database import _get_pool

logger = logging.getLogger(__name__)

# Через сколько часов после нажатия кнопки анонс удаляется
ANNOUNCE_TTL_HOURS = 24

_ensured = False

_CREATE = """
CREATE TABLE IF NOT EXISTS announce_messages (
    id INT AUTO_INCREMENT PRIMARY KEY,
    tg_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    clicked_at TIMESTAMP NULL DEFAULT NULL,
    INDEX idx_announce_tg (tg_id),
    INDEX idx_announce_clicked (clicked_at)
)
"""


async def _ensure(cur):
    global _ensured
    if not _ensured:
        await cur.execute(_CREATE)
        # Миграции для таблиц, созданных прошлой версией
        try:
            await cur.execute("ALTER TABLE announce_messages ADD COLUMN clicked_at TIMESTAMP NULL DEFAULT NULL")
        except Exception:
            pass
        try:
            await cur.execute("ALTER TABLE announce_messages ADD INDEX idx_announce_clicked (clicked_at)")
        except Exception:
            pass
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


async def mark_announces_clicked(tg_id: int):
    """Пользователь нажал кнопку анонса — запускаем отсчёт до автоудаления.

    Повторные нажатия таймер не сбрасывают: время первого клика.
    """
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "UPDATE announce_messages SET clicked_at = NOW() "
                    "WHERE tg_id = %s AND clicked_at IS NULL",
                    (tg_id,)
                )
            await conn.commit()
    except Exception as e:
        logger.warning(f"Не удалось отметить анонсы {tg_id}: {e}")


async def get_expired_announces(hours: int = ANNOUNCE_TTL_HOURS) -> list:
    """[(tg_id, message_id)] анонсов, у которых прошли сутки после клика."""
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "SELECT tg_id, message_id FROM announce_messages "
                    "WHERE clicked_at IS NOT NULL AND clicked_at <= NOW() - INTERVAL %s HOUR",
                    (hours,)
                )
                rows = await cur.fetchall() or []
                return [(int(r[0]), int(r[1])) for r in rows]
    except Exception as e:
        logger.warning(f"Не удалось получить истёкшие анонсы: {e}")
        return []


async def remove_announce_message(tg_id: int, message_id: int):
    """Убрать одну запись об анонсе (после удаления сообщения)."""
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await _ensure(cur)
                await cur.execute(
                    "DELETE FROM announce_messages WHERE tg_id = %s AND message_id = %s",
                    (tg_id, message_id)
                )
            await conn.commit()
    except Exception as e:
        logger.warning(f"Не удалить запись анонса {tg_id}/{message_id}: {e}")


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
