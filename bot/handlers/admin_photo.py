import logging
from aiogram import Router, F, types, Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command
from bot.config import ADMIN_ID
from bot.database import (
    get_profile_by_id, get_all_profiles, update_profile_photo,
    get_user_last_message, save_user_message,
    get_profile_by_tg_id, set_event_going, get_event_guests,
    set_profile_rating, release_profile_rating, refresh_all_ratings
)
from bot.scoring import rating_breakdown, compute_rating, MAX_AUTO, FRESH_FULL_DAYS, FRESH_ZERO_DAYS
from bot.s3_storage import upload_photo_to_s3, delete_photo_from_s3
from bot.keyboards import get_cancel_keyboard, get_main_menu_inline
from bot.settings import get_event_label, is_event_enabled
from bot.user_reset import find_tg_id_by_username
from bot.handlers.start import send_menu_message, send_main_menu, delete_message_safe

logger = logging.getLogger(__name__)
router = Router()


class AdminPhotoForm(StatesGroup):
    photo = State()


async def _send_lines(message: types.Message, lines: list):
    """Отправить список сообщений, режа по 3500 символов."""
    chunk, size = [], 0
    for line in lines:
        if chunk and size + len(line) + 1 > 3500:
            await message.answer("\n".join(chunk), parse_mode=None)
            chunk, size = [], 0
        chunk.append(line)
        size += len(line) + 1
    if chunk:
        await message.answer("\n".join(chunk), parse_mode=None)


@router.message(Command("profiles"), F.from_user.id == ADMIN_ID)
async def cmd_profiles(message: types.Message):
    profiles = await get_all_profiles()
    if not profiles:
        await message.answer("Анкет пока нет.", parse_mode=None)
        return

    try:
        going_ids = {p['id'] for p in await get_event_guests()}
    except Exception as e:
        logger.warning(f"profiles: не удалось получить список гостей: {e}")
        going_ids = set()

    lines = ["📋 Анкеты: статус · ID · имя · ник   (⭐️ = идёт, ★N = рейтинг, 📌 = вручную)"]
    for p in profiles:
        status = "✅" if p['status'] == 'approved' else ("⏳" if p['status'] == 'pending' else "❓")
        username = p.get('tg_username') or "—"
        mark = " ⭐️" if p['id'] in going_ids else ""
        rating = int(p.get('rating') or 0)
        pin = "📌" if p.get('rating_manual') else ""
        rate = f" · ★{rating}{pin}"
        lines.append(f"{status} #{p['id']} · {p['name']} · {username}{mark}{rate}")
    await _send_lines(message, lines)


@router.message(Command("guests"), F.from_user.id == ADMIN_ID)
async def cmd_guests(message: types.Message):
    """Кто идёт на вечеринку — с ID анкет, чтобы удобно ставить/снимать флаг."""
    label = get_event_label()
    try:
        guests = await get_event_guests()
    except Exception as e:
        logger.error(f"guests: {e}")
        await message.answer("❌ Не удалось получить список гостей. Смотри logs/bot.log", parse_mode=None)
        return

    if not guests:
        await message.answer(f"На вечеринку {label} пока никто не записан.", parse_mode=None)
        return

    lines = [f"⭐️ Идут на вечеринку {label} — {len(guests)}:"]
    for p in guests:
        username = p.get('tg_username') or "—"
        rating = int(p.get('rating') or 0)
        lines.append(f"#{p['id']} · {p['name']} · {username} · ★{rating}")
    lines.append("")
    lines.append("Снять отметку: /notgoing <ID>")
    await _send_lines(message, lines)


# ============================================
# /going и /notgoing — ручная отметка «иду»
# ============================================

@router.message(Command("going", "notgoing"), F.from_user.id == ADMIN_ID)
async def cmd_going(message: types.Message, bot: Bot):
    """/going <ID|@ник> — поставить флажок «иду», /notgoing — снять."""
    parts = (message.text or "").split()
    cmd = parts[0].lstrip("/").split("@")[0].lower() if parts else "going"
    want = (cmd == "going")

    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "⭐️ **Флажок «иду на вечеринку»**\n\n"
            "`/going 12` — отметить, что человек идёт\n"
            "`/notgoing 12` — снять отметку\n\n"
            "Вместо ID можно ник: `/going @username`\n"
            "ID смотри в /profiles, список идущих — /guests\n\n"
            "Человеку придёт уведомление и обновится меню, "
            "чтобы кнопка не рассинхронилась с базой.",
            parse_mode="Markdown"
        )
        return

    arg = parts[1].strip()
    if len(parts) > 2 and parts[2].strip().lower() in ("off", "нет", "0", "снять"):
        want = False

    if arg.lstrip("-").isdigit():
        profile = await get_profile_by_id(int(arg))
    else:
        target_id = await find_tg_id_by_username(arg)
        profile = await get_profile_by_tg_id(target_id) if target_id else None

    if not profile:
        await message.answer(
            f"❌ Анкета «{arg}» не найдена.\n"
            f"Список: /profiles (по нику ищет только среди анкет).",
            parse_mode=None
        )
        return

    if profile['status'] != 'approved':
        await message.answer(
            f"⚠️ Анкета #{profile['id']} ({profile['name']}) ещё на модерации.\n\n"
            f"Сначала одобри её: в список гостей попадают только опубликованные анкеты.",
            parse_mode=None
        )
        return

    label = get_event_label()
    was = bool(profile['is_going_to_event'])

    await set_event_going(profile['tg_id'], want)

    # проверяем, что реально записалось
    fresh = await get_profile_by_id(profile['id'])
    now = bool(fresh['is_going_to_event']) if fresh else want

    # пересобираем меню пользователя: иначе у него останется старая кнопка,
    # и нажатие «Записаться» сработает как переключатель и снимет флаг
    if want:
        notice = (
            f"⭐️ Организатор отметил тебя в списке гостей на {label}.\n\n"
            f"Если планы поменялись — жми «Я иду · отменить запись» в меню."
        )
    else:
        notice = (
            f"Организатор снял твою запись на вечеринку {label}.\n\n"
            f"Если всё ещё идёшь — жми «⚡️ Записаться» в меню."
        )

    notified = True
    try:
        await send_menu_message(bot, profile['tg_id'], notice, parse_mode=None)
    except Exception as e:
        notified = False
        logger.warning(f"going: не удалось обновить меню {profile['tg_id']}: {e}")

    try:
        guests_count = len(await get_event_guests())
    except Exception:
        guests_count = "?"

    if now == want:
        head = ("✅" if want else "➖")
        state_txt = "идёт на вечеринку" if want else "не идёт на вечеринку"
        extra = " (уже было так)" if was == now else ""
    else:
        head = "⚠️"
        state_txt = "флаг не изменился, смотри logs/bot.log"
        extra = ""

    lines = [
        f"{head} {profile['name']} (#{profile['id']}) — {state_txt} {label}{extra}",
        f"Гостей сейчас: {guests_count}",
    ]
    if fresh:
        lines.append(f"Рейтинг: ★{int(fresh.get('rating') or 0)}"
                     + (" 📌 (вручную)" if fresh.get('rating_manual') else ""))
    if not notified:
        lines.append("⚠️ Уведомление человеку не доставлено (мог заблокировать бота) — флаг сохранён.")
    if not is_event_enabled():
        lines.append("🌙 Ивент выключен: флаг сохранён, кнопки появятся после /event_on.")

    await message.answer("\n".join(lines), parse_mode=None)
    logger.info(f"Admin {message.from_user.id} set going={want} for profile {profile['id']} (was {was})")


# ============================================
# /rate — рейтинг: разбор, ручная установка, возврат к автоматике
# /rescore — пересчитать все незакреплённые анкеты
# ============================================

def _rating_report(profile: dict) -> str:
    """Разбор рейтинга: что начислено и почему."""
    auto = compute_rating(profile)
    current = int(profile.get('rating') or 0)
    manual = bool(profile.get('rating_manual'))

    lines = [f"★ Анкета #{profile['id']} ({profile['name']})", ""]
    if manual:
        lines.append(f"Сейчас: ★{current} — поставлен вручную 📌")
        lines.append(f"Автоматика насчитала бы: {auto}")
    else:
        lines.append(f"Сейчас: ★{current} — считается автоматически")
    lines.append("")
    lines.append("Из чего складывается автоматический рейтинг:")
    for name, points, maximum in rating_breakdown(profile):
        icon = "✅" if points == maximum else ("◐" if points else "➖")
        lines.append(f"{icon} {name}: {points} из {maximum}")
    lines.append("")
    lines.append(f"Максимум автоматики: {MAX_AUTO}")
    lines.append(f"Свежесть: полный балл {FRESH_FULL_DAYS} дней, затухает к {FRESH_ZERO_DAYS}-му.")
    lines.append("")
    if manual:
        lines.append("Вернуть автоматике: /rate %s auto" % profile['id'])
    else:
        lines.append("Переопределить вручную: /rate %s 95" % profile['id'])
    return "\n".join(lines)


@router.message(Command("rate"), F.from_user.id == ADMIN_ID)
async def cmd_rate(message: types.Message):
    """/rate <ID> — разбор рейтинга; /rate <ID> <0..100> — вручную; /rate <ID> auto — вернуть автоматике."""
    parts = (message.text or "").split()

    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "★ **Рейтинг анкеты**\n\n"
            "Считается автоматически:\n"
            "• +35 есть ссылка на работы\n"
            "• +15 есть ник для связи\n"
            "• +10 идёт на вечеринку\n"
            "• +15 ищет коллабу/проект/музыку/визуал\n"
            f"• +10 свежесть (полный балл {FRESH_FULL_DAYS} дней, дальше затухает)\n"
            f"Максимум автоматики: {MAX_AUTO}\n\n"
            "**Команды:**\n"
            "`/rate 17` — показать разбор рейтинга\n"
            "`/rate 17 95` — поставить вручную (0–100) и закрепить 📌\n"
            "`/rate 17 auto` — снять закрепление, вернуть автоматике\n"
            "`/rescore` — пересчитать все незакреплённые анкеты\n\n"
            "Рейтинг влияет только на порядок анкет:\n"
            "• «Смотреть сообщество» — высокий рейтинг первым\n"
            "• «Кто будет на вечеринке» — высокий рейтинг последним\n\n"
            "Пользователю ничего не приходит, в карточке рейтинг не показывается.",
            parse_mode="Markdown"
        )
        return

    raw_id = parts[1].strip()
    if not raw_id.lstrip("-").isdigit():
        await message.answer("❌ ID анкеты должен быть числом. Список: /profiles", parse_mode=None)
        return

    profile_id = int(raw_id)
    profile = await get_profile_by_id(profile_id)
    if not profile:
        await message.answer(f"❌ Анкета #{profile_id} не найдена. Список: /profiles", parse_mode=None)
        return

    # /rate 17 — просто разбор
    if len(parts) < 3 or not parts[2].strip():
        await message.answer(_rating_report(profile), parse_mode=None)
        return

    value_raw = parts[2].strip().lower()

    # /rate 17 auto — вернуть под автоматику
    if value_raw in ("auto", "авто", "reset", "сброс"):
        score = await release_profile_rating(profile_id)
        fresh = await get_profile_by_id(profile_id)
        shown = int(fresh.get('rating') or 0) if fresh else (score or 0)
        await message.answer(
            f"★ Анкета #{profile_id} ({profile['name']}) снова считается автоматически.\n"
            f"Текущий рейтинг: ★{shown}\n"
            f"Закрепление снято.",
            parse_mode=None
        )
        logger.info(f"Admin {message.from_user.id} released rating of profile {profile_id} -> {shown}")
        return

    if not value_raw.lstrip("-").isdigit():
        await message.answer(
            "❌ Нужно число 0–100 или слово auto.\n"
            "Пример: /rate 17 95   или   /rate 17 auto",
            parse_mode=None
        )
        return

    value = int(value_raw)
    if not 0 <= value <= 100:
        await message.answer("❌ Рейтинг должен быть от 0 до 100.", parse_mode=None)
        return

    old = int(profile.get('rating') or 0)
    await set_profile_rating(profile_id, value)
    fresh = await get_profile_by_id(profile_id)
    now = int(fresh.get('rating') or 0) if fresh else value
    auto = compute_rating(fresh or profile)

    await message.answer(
        f"★ Анкета #{profile_id} ({profile['name']}): рейтинг {old} → {now} 📌\n"
        f"Закреплён вручную — автоматика его больше не пересчитывает.\n"
        f"Автоматика насчитала бы: {auto}\n"
        f"Вернуть автоматике: /rate {profile_id} auto\n"
        f"Порядок обновится при следующем открытии списка. "
        f"Пользователю ничего не отправлено.",
        parse_mode=None
    )
    logger.info(f"Admin {message.from_user.id} set rating={value} for profile {profile_id} (was {old})")


@router.message(Command("rescore"), F.from_user.id == ADMIN_ID)
async def cmd_rescore(message: types.Message):
    """Пересчитать авторейтинг всех незакреплённых анкет."""
    try:
        changed = await refresh_all_ratings()
    except Exception as e:
        logger.error(f"rescore: {e}", exc_info=True)
        await message.answer(f"❌ Не удалось пересчитать: {e}", parse_mode=None)
        return
    await message.answer(
        f"★ Пересчёт завершён.\n"
        f"Изменилось анкет: {changed}\n"
        f"Закреплённые вручную 📌 не тронуты.",
        parse_mode=None
    )
    logger.info(f"Admin {message.from_user.id} rescored ratings, changed={changed}")


# ============================================
# /setphoto — замена фото анкеты
# ============================================

@router.message(Command("setphoto"), F.from_user.id == ADMIN_ID)
async def cmd_setphoto(message: types.Message, state: FSMContext):
    """Админ-замена фото анкеты: /setphoto <id>"""
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "Использование: /setphoto <ID анкеты>\n\n"
            "ID можно посмотреть командой /profiles",
            parse_mode=None
        )
        return

    profile_id = int(parts[1])
    profile = await get_profile_by_id(profile_id)
    if not profile:
        await message.answer(f"❌ Анкета #{profile_id} не найдена. Список: /profiles", parse_mode=None)
        return

    await state.update_data(
        setphoto_profile_id=profile_id,
        setphoto_old_url=profile.get('photo_url')
    )
    msg = await message.answer(
        f"📸 Пришли новое фото для анкеты #{profile_id} ({profile['name']}).\n\n"
        f"Статус анкеты не изменится, модерация не нужна.",
        parse_mode=None,
        reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)
    await state.set_state(AdminPhotoForm.photo)
    logger.info(f"Admin {message.from_user.id} started setphoto for profile {profile_id}")


@router.message(AdminPhotoForm.photo, F.photo)
async def admin_setphoto_photo(message: types.Message, state: FSMContext, bot: Bot):
    """Получили фото: S3 -> БД (без смены статуса) -> удаление старого фото"""
    data = await state.get_data()
    profile_id = data.get('setphoto_profile_id')
    old_url = data.get('setphoto_old_url')
    last_msg_id = data.get('last_message_id')

    if last_msg_id:
        await delete_message_safe(bot, message.from_user.id, last_msg_id)

    # Анкету могли удалить, пока админ искал фото — перепроверяем
    profile = await get_profile_by_id(profile_id) if profile_id else None
    if not profile:
        await state.clear()
        await send_menu_message(bot, message.from_user.id, "❌ Анкета больше не существует.", parse_mode=None)
        return

    photo_id = message.photo[-1].file_id
    try:
        photo_url = await upload_photo_to_s3(photo_id, bot)
    except Exception as e:
        logger.error(f"setphoto: ошибка загрузки в S3: {e}")
        msg = await message.answer(
            "❌ Ошибка загрузки фото. Пришли ещё раз.",
            parse_mode=None,
            reply_markup=get_cancel_keyboard()
        )
        await state.update_data(last_message_id=msg.message_id)
        return

    # Только фото + кэш. Статус, тексты, портфолио — не трогаем.
    await update_profile_photo(profile_id, photo_url, photo_file_id=photo_id)

    # Старое фото удаляем ПОСЛЕ успешного обновления, чтобы не потерять его при сбое
    if old_url and old_url != photo_url:
        try:
            await delete_photo_from_s3(old_url)
        except Exception as e:
            logger.warning(f"setphoto: старое фото не удалено из S3: {e}")

    await state.clear()
    await message.answer_photo(
        photo=photo_id,
        caption=(
            f"✅ Фото анкеты #{profile_id} ({profile['name']}) обновлено.\n"
            f"Статус: {profile['status']} (без изменений).\n"
            f"В списке гостей покажется при следующем обновлении."
        ),
        parse_mode=None
    )
    await send_main_menu(message, bot, message.from_user.id)
    logger.info(f"Admin {message.from_user.id} replaced photo of profile {profile_id}")


@router.message(AdminPhotoForm.photo, Command("cancel"))
async def admin_setphoto_cancel_cmd(message: types.Message, state: FSMContext, bot: Bot):
    """Отмена командой /cancel"""
    data = await state.get_data()
    last_msg_id = data.get('last_message_id')
    if last_msg_id:
        await delete_message_safe(bot, message.from_user.id, last_msg_id)
    await state.clear()
    await send_menu_message(bot, message.from_user.id, "❌ Отменено.", parse_mode=None)


@router.message(AdminPhotoForm.photo)
async def admin_setphoto_not_photo(message: types.Message, state: FSMContext, bot: Bot):
    """Прислали не фото — переспрашиваем"""
    data = await state.get_data()
    last_msg_id = data.get('last_message_id')
    if last_msg_id:
        await delete_message_safe(bot, message.from_user.id, last_msg_id)
    msg = await message.answer(
        "📸 Нужно именно фото. Пришли изображение или нажми «Отмена» (/cancel).",
        parse_mode=None,
        reply_markup=get_cancel_keyboard()
    )
    await state.update_data(last_message_id=msg.message_id)
