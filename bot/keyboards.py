from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from bot.settings import is_event_enabled, get_event_label
from bot.categories import button_texts


def get_main_menu_inline(has_profile=False, is_going=False, guests_count=0, event_enabled=None):
    """Кнопки видны всем, доступ проверяется в хендлерах.
    Пункты ивента показываются только когда ивент включён (/event_on).
    Счётчик гостей показывается в кнопке списка, когда есть хотя бы один гость."""
    if event_enabled is None:
        event_enabled = is_event_enabled()
    label = get_event_label()

    b = InlineKeyboardBuilder()

    if event_enabled:
        if is_going:
            b.button(text="⭐️ Я иду · отменить запись", callback_data="rsvp_toggle")
        else:
            b.button(text=f"⚡️ Записаться в список гостей {label}", callback_data="rsvp_toggle")

        guests_text = f"👁 Кто будет на вечеринке {label}"
        if guests_count:
            guests_text += f" ({guests_count})"
        b.button(text=guests_text, callback_data="guest_list")

    b.button(text="💎 Смотреть сообщество", callback_data="collab_search")

    if has_profile:
        b.button(text="⚙️ Управление анкетой", callback_data="manage_profile")
    else:
        b.button(text="📝 Создать анкету", callback_data="add_profile")

    b.adjust(1)
    return b.as_markup()


def get_manage_profile_keyboard(is_going=False):
    b = InlineKeyboardBuilder()
    b.button(text="📝 Редактировать анкету", callback_data="edit_profile")
    if is_event_enabled():
        label = get_event_label()
        if is_going:
            b.button(text="❌ Отменить запись на вечеринку", callback_data="rsvp_manage")
        else:
            b.button(text=f"⚡️ Записаться в список гостей {label}", callback_data="rsvp_manage")
    b.button(text="🗑 Удалить анкету", callback_data="delete_profile")
    b.button(text="💌 В главное меню", callback_data="back_to_menu")
    b.adjust(1)
    return b.as_markup()


def get_multiselect_keyboard(mapping, selected, prefix, done_text="⭐️ Готово",
                             all_button=False, cancel_cb=None, cancel_text="❌ Отмена"):
    """Категории: 2 столбца, подписи прижаты влево, галочки по правому краю.
    Ширины добираются невидимыми символами автоматически (bot.categories).
    Отмена слева, действие справа."""
    b = InlineKeyboardBuilder()
    texts = button_texts(mapping, selected)
    for key in mapping:
        b.button(text=texts[key], callback_data=f"{prefix}:{key}")
    b.adjust(2)
    if all_button:
        b.row(InlineKeyboardButton(text="🌟 Показать всех", callback_data=f"{prefix}:all"))

    row = []
    if cancel_cb:
        row.append(InlineKeyboardButton(text=cancel_text, callback_data=cancel_cb))
    row.append(InlineKeyboardButton(text=done_text, callback_data=f"{prefix}:done"))
    b.row(*row)
    return b.as_markup()


def get_card_keyboard(ctx, profile):
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="◀️", callback_data=f"{ctx}:prev"),
        InlineKeyboardButton(text="💌 Меню", callback_data=f"{ctx}:menu"),
        InlineKeyboardButton(text="▶️", callback_data=f"{ctx}:next"),
    )
    extra = []
    username = profile.get("tg_username")
    if username:
        extra.append(InlineKeyboardButton(text="💬 Написать", url=f"https://t.me/{username.lstrip('@')}"))
    portfolio = profile.get("portfolio_url")
    if portfolio:
        extra.append(InlineKeyboardButton(text="🎨 Работы", url=portfolio))
    if extra:
        b.row(*extra)
    return b.as_markup()


def get_refresh_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Обновить", callback_data="refresh_list")
    b.button(text="💌 В меню", callback_data="back_to_menu")
    b.adjust(2)
    return b.as_markup()


def get_consent_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="☑️ Согласен", callback_data="consent_agree")
    b.adjust(1)
    return b.as_markup()


def get_cancel_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="❌ Отмена", callback_data="cancel_process")
    return b.as_markup()


def get_back_to_menu_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="🏠 В главное меню", callback_data="back_to_menu")
    return b.as_markup()


def get_confirm_delete_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="❌ Отмена", callback_data="manage_profile")
    b.button(text="⚠️ Да, удалить", callback_data="delete_profile_confirm")
    b.adjust(2)
    return b.as_markup()


def get_moderation_keyboard(profile_id):
    b = InlineKeyboardBuilder()
    b.button(text="✅ Одобрить", callback_data=f"admin_approve_{profile_id}")
    b.button(text="✏️ Запросить изменения", callback_data=f"admin_edit_{profile_id}")
    b.adjust(2)
    return b.as_markup()


def get_clear_all_confirm_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="❌ Отмена", callback_data="clear_all_cancel")
    b.button(text="⚠️ Да, удалить все", callback_data="clear_all_confirm")
    b.adjust(2)
    return b.as_markup()


def get_update_list_confirm_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="❌ Отмена", callback_data="update_list_cancel")
    b.button(text="⚠️ Да, очистить гостей", callback_data="update_list_confirm")
    b.adjust(2)
    return b.as_markup()


def get_broadcast_cancel_keyboard():
    b = InlineKeyboardBuilder()
    b.button(text="❌ Отменить рассылку", callback_data="broadcast_cancel")
    return b.as_markup()


def get_broadcast_audience_keyboard(count_all, count_approved, count_without=0):
    b = InlineKeyboardBuilder()
    b.button(text=f"👥 Всем ({count_all})", callback_data="broadcast_all")
    b.button(text=f"📋 Только с анкетой ({count_approved})", callback_data="broadcast_approved_only")
    b.button(text=f"👤 Без анкеты ({count_without})", callback_data="broadcast_no_profile")
    b.button(text="🎯 По категориям", callback_data="broadcast_cats")
    b.button(text="❌ Отмена", callback_data="broadcast_cancel")
    b.adjust(1)
    return b.as_markup()


# ============================================
# АНОНС ВЕЧЕРИНКИ
# ============================================

def get_announce_keyboard(is_going=False):
    """Кнопки под анонсом: меню слева, действие справа."""
    b = InlineKeyboardBuilder()
    b.button(text="💌 Меню", callback_data="announce_menu")
    b.button(text="⭐️ Ты идёшь" if is_going else "⚡️ Иду", callback_data="announce_go")
    b.adjust(2)
    return b.as_markup()


def get_announce_confirm_keyboard(count):
    b = InlineKeyboardBuilder()
    b.button(text="❌ Отмена", callback_data="announce_cancel")
    b.button(text=f"🚀 Отправить ({count})", callback_data="announce_send")
    b.adjust(2)
    return b.as_markup()


# ============================================
# ПОЛНОЕ УДАЛЕНИЕ ПОЛЬЗОВАТЕЛЯ
# ============================================

def get_wipe_confirm_keyboard(target_id):
    b = InlineKeyboardBuilder()
    b.button(text="❌ Отмена", callback_data="wipe_cancel")
    b.button(text="⚠️ Да, стереть", callback_data=f"wipe_confirm:{target_id}")
    b.adjust(2)
    return b.as_markup()


# ============================================
# ПОСЛЕДНИЙ ШАГ НОВОЙ АНКЕТЫ: идёшь на вечеринку?
# ============================================

def get_event_question_keyboard():
    """Показывается только при включённом ивенте (/event_on)."""
    b = InlineKeyboardBuilder()
    b.button(text="⚡️ Иду", callback_data="newprofile:go")
    b.button(text="✖️ Не иду", callback_data="newprofile:skip")
    b.adjust(2)
    b.row(InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_process"))
    return b.as_markup()
