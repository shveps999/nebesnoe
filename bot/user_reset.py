"""
Полное удаление пользователя: анкеты (approved и pending), фото из S3,
согласие, служебные записи, FSM и сообщения бота в его чате.
После этого /start снова показывает политику и кнопку «Согласен».

Работает через пул проекта (bot.database._get_pool), как и весь остальной код.
Ошибки не глотаются: собираются в stats['errors'] и показываются админу.
"""
import asyncio
import logging

from aiogram import Bot
from aiogram.fsm.storage.base import StorageKey

from bot.database import _get_pool, get_user_last_message, get_user_list_messages
from bot.s3_storage import delete_photo_from_s3
from bot.announce_db import get_announce_messages

logger = logging.getLogger(__name__)

TABLES = ("profiles", "user_consents", "user_messages", "announce_messages", "menu_media_messages")


async def find_tg_id_by_username(username: str):
    """@username -> tg_id (ищет в анкетах). None, если не нашли."""
    uname = (username or "").strip()
    if not uname:
        return None
    if not uname.startswith("@"):
        uname = "@" + uname
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT tg_id FROM profiles WHERE tg_username = %s LIMIT 1", (uname,)
                )
                row = await cur.fetchone()
                return int(row[0]) if row else None
    except Exception as e:
        logger.error(f"Поиск по нику {uname} не удался: {e}")
        return None


async def _counts(cur, tg_id: int) -> dict:
    """Сколько строк осталось в каждой таблице (None = таблицы нет)."""
    result = {}
    for t in TABLES:
        try:
            await cur.execute(f"SELECT COUNT(*) FROM {t} WHERE tg_id = %s", (tg_id,))
            row = await cur.fetchone()
            result[t] = int(row[0]) if row else 0
        except Exception:
            result[t] = None
    return result


async def collect_user_summary(tg_id: int) -> dict:
    """Что есть у пользователя — для экрана подтверждения."""
    summary = {"tg_id": tg_id, "profiles": [], "consented": False, "tracked": 0, "counts": {}}
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, name, status, photo_url, tg_username FROM profiles WHERE tg_id = %s",
                (tg_id,)
            )
            rows = await cur.fetchall() or []
            summary["profiles"] = [
                {"id": r[0], "name": r[1], "status": r[2], "photo_url": r[3], "tg_username": r[4]}
                for r in rows
            ]
            try:
                await cur.execute(
                    "SELECT consented FROM user_consents WHERE tg_id = %s", (tg_id,)
                )
                row = await cur.fetchone()
                summary["consented"] = bool(row[0]) if row else False
            except Exception:
                summary["consented"] = False
            summary["counts"] = await _counts(cur, tg_id)

    try:
        anchor = await get_user_last_message(tg_id)
        wall = await get_user_list_messages(tg_id) or []
        announces = await get_announce_messages(tg_id)
        ids = set(wall) | set(announces)
        if anchor:
            ids.add(abs(anchor))
        summary["tracked"] = len(ids)
    except Exception as e:
        logger.warning(f"Не удалось собрать ID сообщений {tg_id}: {e}")
    return summary


async def wipe_user(bot: Bot, tg_id: int, fsm_storage=None, chat_window: int = 60) -> dict:
    """Стирает пользователя отовсюду. Возвращает статистику с проверкой результата."""
    stats = {
        "profiles": 0, "photos": 0, "consent": False, "messages": 0,
        "fsm": False, "errors": [], "left": {}, "ok": False,
    }

    summary = await collect_user_summary(tg_id)

    # 1. Фото из S3
    for p in summary["profiles"]:
        if p.get("photo_url"):
            try:
                await delete_photo_from_s3(p["photo_url"])
                stats["photos"] += 1
            except Exception as e:
                logger.warning(f"Фото анкеты {p['id']} не удалилось из S3: {e}")
                stats["errors"].append(f"S3: {e}")

    # 2. ID сообщений собираем ДО удаления записей
    ids = set()
    try:
        anchor = await get_user_last_message(tg_id)
        if anchor:
            ids.add(abs(anchor))
        ids.update(await get_user_list_messages(tg_id) or [])
        ids.update(await get_announce_messages(tg_id))
    except Exception as e:
        stats["errors"].append(f"ID сообщений: {e}")

    # 3. База: одно соединение, один commit, потом контрольный подсчёт
    try:
        pool = await _get_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                for table in TABLES:
                    try:
                        await cur.execute(f"DELETE FROM {table} WHERE tg_id = %s", (tg_id,))
                        n = cur.rowcount or 0
                        if table == "profiles":
                            stats["profiles"] = n
                        elif table == "user_consents":
                            stats["consent"] = n > 0
                    except Exception as e:
                        logger.warning(f"WIPE {tg_id}: {table}: {e}")
                        stats["errors"].append(f"{table}: {e}")
            await conn.commit()
            async with conn.cursor() as cur:
                stats["left"] = await _counts(cur, tg_id)
    except Exception as e:
        logger.error(f"WIPE {tg_id}: ошибка БД", exc_info=True)
        stats["errors"].append(f"БД: {e}")

    # 4. Состояние формы
    if fsm_storage is not None:
        try:
            key = StorageKey(bot_id=bot.id, chat_id=tg_id, user_id=tg_id)
            await fsm_storage.set_state(key, None)
            await fsm_storage.set_data(key, {})
            stats["fsm"] = True
        except Exception as e:
            logger.warning(f"FSM {tg_id} не сброшена: {e}")
            stats["errors"].append(f"FSM: {e}")

    # 5. Сообщения в чате: точные ID + окно последних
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

    stats["ok"] = not stats["errors"] and all(v in (0, None) for v in stats["left"].values())
    logger.info(f"WIPE {tg_id}: {stats}")
    return stats
