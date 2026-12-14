import json
import aiomysql
from bot.config import DB_CONFIG
from bot.scoring import compute_rating

_pool = None


async def _get_pool():
    global _pool
    if _pool is None:
        _pool = await aiomysql.create_pool(minsize=1, maxsize=5, **DB_CONFIG)
    return _pool


async def init_consents_table():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS user_consents (
                    tg_id BIGINT PRIMARY KEY,
                    consented BOOLEAN DEFAULT FALSE,
                    consented_at TIMESTAMP NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
            """)
            await conn.commit()


async def init_db():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SHOW TABLES LIKE 'profiles'")
            exists = await cur.fetchone()

            if exists:
                await cur.execute("SHOW COLUMNS FROM profiles")
                cols = {row[0] for row in await cur.fetchall()}
                if "occupations" not in cols:
                    await cur.execute("DROP TABLE profiles")
                    exists = None

            if not exists:
                await cur.execute("""
                    CREATE TABLE profiles (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        tg_id BIGINT NOT NULL,
                        name VARCHAR(255) NOT NULL,
                        occupations TEXT,
                        looking TEXT,
                        tg_username VARCHAR(100),
                        portfolio_url TEXT,
                        photo_url TEXT,
                        photo_file_id TEXT,
                        is_going_to_event BOOLEAN DEFAULT FALSE,
                        rating INT NOT NULL DEFAULT 0,
                        rating_manual BOOLEAN DEFAULT FALSE,
                        status VARCHAR(50) DEFAULT 'pending',
                        admin_comment TEXT,
                        published_at TIMESTAMP NULL DEFAULT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                        INDEX idx_tg_id (tg_id),
                        INDEX idx_status (status)
                    )
                """)
            # Миграция: дата публикации анкеты (для экспорта участников)
            try:
                await cur.execute("ALTER TABLE profiles ADD COLUMN published_at TIMESTAMP NULL DEFAULT NULL")
            except Exception:
                pass
            # Миграция: рейтинг анкеты (ранжирование списков)
            try:
                await cur.execute("ALTER TABLE profiles ADD COLUMN rating INT NOT NULL DEFAULT 0")
            except Exception:
                pass
            # Миграция: замок «поставлено вручную» — автоматика такие анкеты не трогает
            try:
                await cur.execute("ALTER TABLE profiles ADD COLUMN rating_manual BOOLEAN DEFAULT FALSE")
            except Exception:
                pass
            # Уже опубликованным анкетам проставляем дату по последнему обновлению
            try:
                await cur.execute(
                    "UPDATE profiles SET published_at = updated_at "
                    "WHERE status = 'approved' AND published_at IS NULL"
                )
            except Exception:
                pass

            await cur.execute("""
                CREATE TABLE IF NOT EXISTS user_messages (
                    tg_id BIGINT PRIMARY KEY,
                    last_menu_message_id INT NULL,
                    list_message_ids TEXT NULL,
                    notice_message_id INT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                )
            """)
            # Миграция: колонка для точного удаления стены гостей
            try:
                await cur.execute("ALTER TABLE user_messages ADD COLUMN list_message_ids TEXT NULL AFTER last_menu_message_id")
            except Exception:
                pass
            # Миграция: колонка для сервисных уведомлений (заменяются, а не копятся)
            try:
                await cur.execute("ALTER TABLE user_messages ADD COLUMN notice_message_id INT NULL AFTER list_message_ids")
            except Exception:
                pass
            await conn.commit()

    await init_consents_table()


async def add_profile(tg_id, name, occupations, looking, tg_username, photo_url,
                      portfolio_url=None, photo_file_id=None, is_going_to_event=False):
    """Создаёт анкету на модерации.

    is_going_to_event пишется сразу: пока статус pending, в списке гостей
    анкету не видно; после одобрения она попадает туда автоматически.
    """
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM profiles WHERE tg_id = %s", (tg_id,))
            await cur.execute(
                "INSERT INTO profiles (tg_id, name, occupations, looking, tg_username, portfolio_url, photo_url, photo_file_id, is_going_to_event, status) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')",
                (tg_id, name,
                 json.dumps(occupations, ensure_ascii=False),
                 json.dumps(looking, ensure_ascii=False),
                 tg_username, portfolio_url, photo_url, photo_file_id,
                 bool(is_going_to_event))
            )
            await conn.commit()
            profile_id = cur.lastrowid
    await refresh_profile_rating(profile_id)
    return profile_id


async def update_profile(profile_id, name, occupations, looking, tg_username, photo_url,
                         portfolio_url=None, photo_file_id=None):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE profiles SET name = %s, occupations = %s, looking = %s, tg_username = %s, "
                "portfolio_url = %s, photo_url = %s, photo_file_id = %s, status = 'pending' WHERE id = %s",
                (name,
                 json.dumps(occupations, ensure_ascii=False),
                 json.dumps(looking, ensure_ascii=False),
                 tg_username, portfolio_url, photo_url, photo_file_id, profile_id)
            )
            await conn.commit()
    await refresh_profile_rating(profile_id)


async def update_photo_file_id(profile_id, file_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("UPDATE profiles SET photo_file_id = %s WHERE id = %s", (file_id, profile_id))
            await conn.commit()


async def update_profile_photo(profile_id, photo_url, photo_file_id=None):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE profiles SET photo_url = %s, photo_file_id = %s WHERE id = %s",
                (photo_url, photo_file_id, profile_id)
            )
            await conn.commit()


# ============================================
# РЕЙТИНГ: один столбец rating + замок rating_manual
# ============================================

async def refresh_profile_rating(profile_id):
    """Пересчитать авторейтинг одной анкеты. Закреплённые вручную не трогаем."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT * FROM profiles WHERE id = %s", (profile_id,))
            p = await cur.fetchone()
            if not p or p.get('rating_manual'):
                return None
            score = compute_rating(p)
            if int(p.get('rating') or 0) != score:
                await cur.execute("UPDATE profiles SET rating = %s WHERE id = %s", (score, profile_id))
                await conn.commit()
            return score


async def refresh_user_ratings(tg_id):
    """Пересчитать все анкеты пользователя (после смены отметки «иду»)."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT id FROM profiles WHERE tg_id = %s", (tg_id,))
            rows = await cur.fetchall() or []
    for r in rows:
        await refresh_profile_rating(int(r[0]))


async def refresh_all_ratings():
    """Пересчитать все незакреплённые анкеты. Возвращает, сколько изменилось."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT * FROM profiles WHERE rating_manual = FALSE")
            rows = await cur.fetchall() or []
            changed = 0
            for p in rows:
                score = compute_rating(p)
                if int(p.get('rating') or 0) != score:
                    await cur.execute("UPDATE profiles SET rating = %s WHERE id = %s", (score, p['id']))
                    changed += 1
            await conn.commit()
    return changed


async def set_profile_rating(profile_id, rating):
    """Ручной рейтинг 0..100 + закрепление: автоматика его больше не пересчитывает."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE profiles SET rating = %s, rating_manual = TRUE WHERE id = %s",
                (int(rating), profile_id)
            )
            await conn.commit()


async def release_profile_rating(profile_id):
    """Снять закрепление и вернуть анкету под автоматический расчёт."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE profiles SET rating_manual = FALSE WHERE id = %s",
                (profile_id,)
            )
            await conn.commit()
    return await refresh_profile_rating(profile_id)


async def set_event_going(tg_id, going):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE profiles SET is_going_to_event = %s WHERE tg_id = %s AND status = 'approved'",
                (going, tg_id)
            )
            await conn.commit()
    await refresh_user_ratings(tg_id)


async def reset_event_list():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("UPDATE profiles SET is_going_to_event = FALSE WHERE is_going_to_event = TRUE")
            count = cur.rowcount
            await conn.commit()
    await refresh_all_ratings()
    return count


async def get_event_guests():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM profiles WHERE status = 'approved' AND is_going_to_event = TRUE "
                "ORDER BY rating ASC, id DESC"
            )
            result = await cur.fetchall()
    return result


async def get_approved_profiles():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM profiles WHERE status = 'approved' ORDER BY rating DESC, id DESC"
            )
            result = await cur.fetchall()
    return result


async def get_pending_profiles():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT * FROM profiles WHERE status = 'pending' ORDER BY id DESC")
            result = await cur.fetchall()
    return result


async def get_all_profiles():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT id, name, tg_username, status, rating, rating_manual "
                "FROM profiles ORDER BY id DESC"
            )
            result = await cur.fetchall()
    return result


async def get_all_profiles_full():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT * FROM profiles ORDER BY id DESC")
            result = await cur.fetchall()
    return result


async def get_all_consented():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT tg_id, consented_at FROM user_consents WHERE consented = TRUE")
            result = await cur.fetchall()
    return result


async def get_bot_stats():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT COUNT(*) AS cnt FROM user_consents WHERE consented = TRUE")
            users_total = (await cur.fetchone())['cnt']

            await cur.execute(
                "SELECT COUNT(*) AS cnt FROM user_consents "
                "WHERE consented = TRUE AND consented_at >= NOW() - INTERVAL 7 DAY"
            )
            users_new_7d = (await cur.fetchone())['cnt']

            await cur.execute("SELECT COUNT(DISTINCT tg_id) AS cnt FROM profiles")
            users_with_profile = (await cur.fetchone())['cnt']

            await cur.execute("SELECT COUNT(*) AS cnt FROM profiles WHERE status = 'approved'")
            approved = (await cur.fetchone())['cnt']

            await cur.execute("SELECT COUNT(*) AS cnt FROM profiles WHERE status = 'pending'")
            pending = (await cur.fetchone())['cnt']

            await cur.execute(
                "SELECT COUNT(*) AS cnt FROM profiles WHERE status = 'approved' AND is_going_to_event = TRUE"
            )
            going = (await cur.fetchone())['cnt']

            await cur.execute(
                "SELECT COUNT(*) AS cnt FROM ("
                "SELECT tg_id FROM profiles "
                "UNION SELECT tg_id FROM user_consents WHERE consented = TRUE) AS r"
            )
            broadcast_all = (await cur.fetchone())['cnt']

            await cur.execute("SELECT COUNT(DISTINCT tg_id) AS cnt FROM profiles WHERE status = 'approved'")
            broadcast_approved = (await cur.fetchone())['cnt']

    return {
        'users_total': users_total,
        'users_new_7d': users_new_7d,
        'users_with_profile': users_with_profile,
        'users_without_profile': max(0, users_total - users_with_profile),
        'approved': approved,
        'pending': pending,
        'going': going,
        'broadcast_all': broadcast_all,
        'broadcast_approved': broadcast_approved,
    }


async def get_all_approved_with_photos():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT id, photo_url FROM profiles WHERE status = 'approved' AND photo_url IS NOT NULL")
            result = await cur.fetchall()
    return result


async def delete_all_approved_profiles():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM profiles WHERE status = 'approved'")
            count = cur.rowcount
            await conn.commit()
    return count


async def delete_profile_by_tg_id(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT photo_url FROM profiles WHERE tg_id = %s AND status = 'approved'", (tg_id,))
            row = await cur.fetchone()
            photo_url = row[0] if row else None
            await cur.execute("DELETE FROM profiles WHERE tg_id = %s", (tg_id,))
            count = cur.rowcount
            await conn.commit()
    return count, photo_url


async def update_profile_status(profile_id, status, comment=None):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            if status == 'approved':
                # дата первой публикации не сбрасывается при повторном одобрении
                await cur.execute(
                    "UPDATE profiles SET status = %s, admin_comment = %s, "
                    "published_at = COALESCE(published_at, NOW()) WHERE id = %s",
                    (status, comment, profile_id)
                )
            else:
                await cur.execute(
                    "UPDATE profiles SET status = %s, admin_comment = %s WHERE id = %s",
                    (status, comment, profile_id)
                )
            await conn.commit()
    await refresh_profile_rating(profile_id)


async def get_profile_by_id(profile_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT * FROM profiles WHERE id = %s", (profile_id,))
            result = await cur.fetchone()
    return result


async def get_profile_by_tg_id(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT * FROM profiles WHERE tg_id = %s ORDER BY id DESC LIMIT 1", (tg_id,))
            result = await cur.fetchone()
    return result


async def user_has_approved_profile(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) FROM profiles WHERE tg_id = %s AND status = 'approved'", (tg_id,))
            row = await cur.fetchone()
    return row[0] > 0 if row else False


async def save_user_message(tg_id, message_id):
    """>0 — меню/карточка, <0 — экран согласия, None — очистить"""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO user_messages (tg_id, last_menu_message_id) VALUES (%s, %s) "
                "ON DUPLICATE KEY UPDATE last_menu_message_id = %s",
                (tg_id, message_id, message_id)
            )
            await conn.commit()


async def get_user_last_message(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT last_menu_message_id FROM user_messages WHERE tg_id = %s", (tg_id,))
            row = await cur.fetchone()
    return row[0] if row else None


async def save_user_list_messages(tg_id, message_ids):
    """ID всех сообщений стены гостей (карточки + хвост с кнопками), JSON"""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            payload = json.dumps(list(message_ids)) if message_ids else None
            await cur.execute(
                "INSERT INTO user_messages (tg_id, list_message_ids) VALUES (%s, %s) "
                "ON DUPLICATE KEY UPDATE list_message_ids = %s",
                (tg_id, payload, payload)
            )
            await conn.commit()


async def get_user_list_messages(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT list_message_ids FROM user_messages WHERE tg_id = %s", (tg_id,))
            row = await cur.fetchone()
    if not row or not row[0]:
        return []
    try:
        ids = json.loads(row[0])
        return [int(m) for m in ids] if isinstance(ids, list) else []
    except (ValueError, TypeError):
        return []


async def save_user_notice(tg_id, message_id):
    """ID последнего сервисного уведомления перед меню. None — очистить"""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO user_messages (tg_id, notice_message_id) VALUES (%s, %s) "
                "ON DUPLICATE KEY UPDATE notice_message_id = %s",
                (tg_id, message_id, message_id)
            )
            await conn.commit()


async def get_user_notice(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT notice_message_id FROM user_messages WHERE tg_id = %s", (tg_id,))
            row = await cur.fetchone()
    return row[0] if row else None


async def get_all_user_tg_ids():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT tg_id FROM profiles "
                "UNION SELECT tg_id FROM user_consents WHERE consented = TRUE"
            )
            rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_approved_user_tg_ids():
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT DISTINCT tg_id FROM profiles WHERE status = 'approved'")
            rows = await cur.fetchall()
    return [r[0] for r in rows]


async def get_user_tg_ids_without_profile():
    """Дали согласие, но анкету не создавали вообще (ни опубликованную, ни на модерации)."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT c.tg_id FROM user_consents c "
                "LEFT JOIN profiles p ON p.tg_id = c.tg_id "
                "WHERE c.consented = TRUE AND p.id IS NULL"
            )
            rows = await cur.fetchall()
    return [r[0] for r in rows]


async def user_has_consented(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT consented FROM user_consents WHERE tg_id = %s", (tg_id,))
            row = await cur.fetchone()
    return row[0] if row else False


async def save_user_consent(tg_id):
    pool = await _get_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO user_consents (tg_id, consented, consented_at) VALUES (%s, TRUE, NOW()) "
                "ON DUPLICATE KEY UPDATE consented = TRUE, consented_at = NOW()",
                (tg_id,)
            )
            await conn.commit()
