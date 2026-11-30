"""
Полное удаление пользователя: анкеты (approved и pending), фото из S3,
согласие на обработку, служебные записи, FSM и сообщения бота в его чате.
После этого /start снова показывает политику и кнопку «Согласен».
"""
import asyncio
import logging

from aiogram import Bot
from aiogram.fsm.storage.base import StorageKey

from bot.database import get_connection, get_user_last_message, get_user_list_messages
from bot.s3_storage import delete_photo_from_s3
from bot.announce_db import get_announce_messages

logger = logging.getLogger(__name__)


def _get(row, key, idx):
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[idx]
    except Exception:
        return None


async def find_tg_id_by_username(username: str):
    """@username -> tg_id (ищет в анкетах). None, если не нашли."""
    uname = (username or "").strip()
    if not uname:
        return None
    if not uname.startswith("@"):
        uname = "@" + uname
    try:
        conn = await get_connection()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT tg_id FROM profiles WHERE tg_username = %s LIMIT 1", (uname,)
                )
                row = await cur.fetchone()
                return int(_get(row, "tg_id", 0)) if row else None
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"Поиск по нику {uname} не удался: {e}")
        return None


async def collect_user_summary(tg_id: int) -> dict:
    """Что есть у пользователя — для экрана подтверждения."""
    summary = {"tg_id": tg_id, "profiles": [], "consented": False, "tracked": 0}
    try:
        conn = await get_connection()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, name, status, photo_url, tg_username FROM profiles WHERE tg_id = %s",
                    (tg_id,)
                )
                rows = await cur.fetchall() or []
                summary["profiles"] = [
                    {
                        "id": _get(r, "id", 0),
                        "name": _get(r, "name", 1),
                        "status": _get(r, "status", 2),
                        "photo_url": _get(r, "photo_url", 3),
                        "tg_username": _get(r, "tg_username", 4),
                    }
                    for r in rows
                ]
                try:
                    await cur.execute(
                        "SELECT tg_id FROM user_consents WHERE tg_id = %s LIMIT 1", (tg_id,)
                    )
                    summary["consented"] = bool(await cur.fetchone())
                except Exception:
                    summary["consented"] = False
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"Не удалось собрать сводку по {tg_id}: {e}")

    try:
        anchor = await get_user_last_message(tg_id)
        wall = await get_user_list_messages(tg_id) or []
        announces = await get_announce_messages(tg_id)
        ids = set(wall) | set(announces)
        if anchor:
            ids.add(abs(anchor))
        summary["tracked"] = len(ids)
    except Exception:
        pass
    return summary


async def wipe_user(bot: Bot, tg_id: int, fsm_storage=None, chat_window: int = 60) -> dict:
    """Стирает пользователя отовсюду. Возвращает статистику."""
    stats = {"profiles": 0, "photos": 0, "consent": False, "messages": 0, "fsm": False}
    summary = await collect_user_summary(tg_id)

    # 1. Фото из S3
    for p in summary["profiles"]:
        if p.get("photo_url"):
            try:
                await delete_photo_from_s3(p["photo_url"])
                stats["photos"] += 1
            except Exception as e:
                logger.warning(f"Фото анкеты {p['id']} не удалилось из S3: {e}")

    # 2. ID сообщений собираем ДО удаления записей
    ids = set()
    try:
        anchor = await get_user_last_message(tg_id)
        if anchor:
            ids.add(abs(anchor))
        for mid in (await get_user_list_messages(tg_id) or []):
            ids.add(mid)
        for mid in await get_announce_messages(tg_id):
            ids.add(mid)
    except Exception:
        pass

    # 3. База
    try:
        conn = await get_connection()
        try:
            async with conn.cursor() as cur:
                await cur.execute("DELETE FROM profiles WHERE tg_id = %s", (tg_id,))
                stats["profiles"] = cur.rowcount or 0

                try:
                    await cur.execute("DELETE FROM user_consents WHERE tg_id = %s", (tg_id,))
                    stats["consent"] = (cur.rowcount or 0) > 0
                except Exception as e:
                    logger.warning(f"user_consents не очищена для {tg_id}: {e}")

                for table in ("user_messages", "announce_messages"):
                    try:
                        await cur.execute(f"DELETE FROM {table} WHERE tg_id = %s", (tg_id,))
                    except Exception as e:
                        logger.warning(f"{table} не очищена для {tg_id}: {e}")
            await conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"Ошибка очистки БД для {tg_id}: {e}")

    # 4. Состояние формы (чтобы не висела на полпути)
    if fsm_storage is not None:
        try:
            key = StorageKey(bot_id=bot.id, chat_id=tg_id, user_id=tg_id)
            await fsm_storage.set_state(key, None)
            await fsm_storage.set_data(key, {})
            stats["fsm"] = True
        except Exception as e:
            logger.warning(f"FSM {tg_id} не сброшена: {e}")

    # 5. Сообщения в чате: точные ID + окно последних сообщений
    max_id = max(ids) if ids else 0
    if max_id and chat_window > 0:
        ids.update(range(max(1, max_id - chat_window), max_id + 1))

    for mid in sorted(ids, reverse=True):
        try:
            await bot.delete_message(chat_id=tg_id, message_id=mid)
            stats["messages"] += 1
        except Exception:
            pass
        await asyncio.sleep(0.03)

    logger.info(f"WIPE {tg_id}: {stats}")
    return stats
