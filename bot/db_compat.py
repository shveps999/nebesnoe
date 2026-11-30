"""
Совместимость с bot/database.py: находим, как в проекте получают соединение с БД,
чтобы не зависеть от конкретного имени функции (get_connection / get_conn / pool / ...).
"""
import inspect
import logging

import bot.database as _db

logger = logging.getLogger(__name__)

_FUNC_NAMES = (
    "get_connection", "get_conn", "get_db_connection", "get_db", "connect",
    "get_connection_pool", "get_pool", "create_pool", "_get_connection",
    "get_mysql_connection", "get_db_pool",
)
_POOL_NAMES = ("pool", "_pool", "db_pool", "_db_pool", "POOL", "mysql_pool", "_pool_instance")

_resolved = None  # кэш имени найденного способа


async def _call(obj):
    res = obj() if callable(obj) else obj
    if inspect.isawaitable(res):
        res = await res
    return res


async def _resolve():
    global _resolved

    # 1) известные имена функций
    for name in _FUNC_NAMES:
        fn = getattr(_db, name, None)
        if callable(fn):
            try:
                obj = await _call(fn)
            except TypeError:
                continue
            except Exception as e:
                logger.warning(f"db_compat: {name}() не сработала: {e}")
                continue
            if hasattr(obj, "acquire") or hasattr(obj, "cursor"):
                _resolved = name
                logger.info(f"db_compat: использую bot.database.{name}()")
                return obj

    # 2) готовый глобальный пул
    for name in _POOL_NAMES:
        obj = getattr(_db, name, None)
        if obj is not None and hasattr(obj, "acquire"):
            _resolved = name
            logger.info(f"db_compat: использую пул bot.database.{name}")
            return obj

    # 3) перебор остальных подходящих имён
    for name in dir(_db):
        low = name.lower()
        if name.startswith("__") or "close" in low or "init" in low:
            continue
        if not (low.startswith("get_") or low.startswith("_get_") or low.startswith("create_")):
            continue
        if "conn" not in low and "pool" not in low:
            continue
        fn = getattr(_db, name, None)
        if not callable(fn):
            continue
        try:
            obj = await _call(fn)
        except Exception:
            continue
        if hasattr(obj, "acquire") or hasattr(obj, "cursor"):
            _resolved = name
            logger.info(f"db_compat: использую bot.database.{name}()")
            return obj

    raise RuntimeError(
        "db_compat: не нашёл в bot/database.py функцию/пул для подключения. "
        "Пришли вывод: grep -n 'async def\\|^def \\|aiomysql' bot/database.py"
    )


async def get_connection():
    """Возвращает соединение с БД (из пула или новое)."""
    obj = await _resolve()
    if hasattr(obj, "acquire"):          # это пул
        return await obj.acquire()
    if hasattr(obj, "cursor"):           # это соединение
        return obj
    raise RuntimeError(f"db_compat: объект от {_resolved} не похож на соединение/пул")
