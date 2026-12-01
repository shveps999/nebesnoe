"""
Категории анкеты + выравнивание инлайн-кнопок.

В кнопках — версии с эмодзи (OCCUPATIONS / LOOKING).
Везде остальном (карточки, «Выбрано:», модерация, CSV) — версии без эмодзи.

ВЫРАВНИВАНИЕ КНОПОК
Telegram всегда центрирует текст инлайн-кнопки, привязки к левому краю нет.
Но если у всех кнопок сетки одинаковая суммарная ширина содержимого,
содержимое заполняет кнопку целиком: подписи визуально прижаты влево,
галочки выстроены по правому краю.

Ширина добирается невидимым U+2800 (⠀) — он не обрезается Telegram'ом,
в отличие от обычного пробела. Точная подгонка — тонким пробелом U+200A
внутри строки. Количество доборов считается по таблице ширин букв,
поэтому вручную расставлять пробелы в подписях больше не нужно.

Невыбранная кнопка получает невидимый слот той же ширины, что и ✅, —
поэтому при выборе ширина не меняется и сетка не «прыгает».
"""
import json
import os
import unicodedata

# Дата/название ивента по умолчанию. Рантайм-значение живёт в bot/settings.py
EVENT_LABEL = os.getenv("EVENT_LABEL", "19.12")


# ============================================
# КАТЕГОРИИ (с эмодзи — только для кнопок)
# ============================================

OCCUPATIONS = {
    "musician": "🎤 Музыкант",
    "producer": "🎬 Продюсер",
    "artist": "🎨 Художник",
    "designer": "✏️ Дизайнер",
    "actor": "🎭 Актёр",
    "director": "🎥 Режиссёр",
    "photographer": "📸 Фотограф",
    "videographer": "📹 Видеограф",
    "event": "🎪 Event-организатор",
    "content": "📱 Контент-мейкер",
    "tech": "🎛 Спец. (Свет/звук/IT)",
    "creative": "✨ Творческая личность",
}

LOOKING = {
    "collab": "🤝 Коллаборация",
    "music": "🎶 Создание музыки",
    "visual": "🖼 Создание визуала",
    "project": "🚀 Создание проекта",
    "venue": "🏛 Площадка",
    "organizer": "📋 Организатор",
    "techhelp": "🛠 Тех. помощь",
    "network": "💬 Общение",
}


def _plain(label: str) -> str:
    """Отбрасывает ведущий эмодзи: '🎤 Музыкант' -> 'Музыкант'."""
    return label.split(" ", 1)[1] if " " in label else label


# Версии без эмодзи — выводятся автоматически, чтобы не разъезжались с кнопками
OCCUPATIONS_PLAIN = {k: _plain(v) for k, v in OCCUPATIONS.items()}
LOOKING_PLAIN = {k: _plain(v) for k, v in LOOKING.items()}


# Старые ключи из ранних версий -> актуальные (чтобы анкеты в БД не потерялись)
_KEY_ALIASES = {
    "event_organizer": "event",
    "content_maker": "content",
    "tech_specialist": "tech",
    "creative_person": "creative",
    "collaboration": "collab",
    "music_creation": "music",
    "visual_creation": "visual",
    "project_creation": "project",
    "tech_help": "techhelp",
    "networking": "network",
}


def parse_keys(raw):
    """JSON-строка или список -> список актуальных ключей."""
    if not raw:
        return []
    if isinstance(raw, list):
        value = raw
    else:
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            return []
    if not isinstance(value, list):
        return []
    keys = []
    for k in value:
        if not isinstance(k, str):
            continue
        k = _KEY_ALIASES.get(k, k)
        if k not in keys:
            keys.append(k)
    return keys


def labels(keys, mapping):
    return ", ".join(mapping[k] for k in keys if k in mapping)


# ============================================
# ВЫРАВНИВАНИЕ КНОПОК
# ============================================

PAD = "\u2800"        # ⠀ невидимый добор (не обрезается Telegram'ом)
HAIR = "\u200a"       # тонкий пробел для точной подгонки (внутри строки)
MARK = "✅"            # отметка выбора

PAD_W = 0.5           # ширина одного добора, в долях эм
HAIR_W = 0.1          # ширина тонкого пробела
EMOJI_W = 1.0         # ширина эмодзи
MIN_GAP = 0.75        # минимальный зазор между подписью и галочкой

# Ширины строчных кириллических букв (приблизительно, Roboto/SF)
_CYR = {
    "а": .56, "б": .57, "в": .57, "г": .46, "д": .60, "е": .55, "ё": .55,
    "ж": .82, "з": .52, "и": .60, "й": .60, "к": .55, "л": .57, "м": .74,
    "н": .60, "о": .58, "п": .60, "р": .58, "с": .53, "т": .50, "у": .54,
    "ф": .82, "х": .53, "ц": .62, "ч": .56, "ш": .86, "щ": .90, "ъ": .66,
    "ы": .80, "ь": .55, "э": .54, "ю": .82, "я": .57,
}

# Ширины строчных латинских букв
_LAT = {
    "a": .55, "b": .58, "c": .52, "d": .58, "e": .55, "f": .35, "g": .58,
    "h": .58, "i": .25, "j": .25, "k": .53, "l": .25, "m": .88, "n": .58,
    "o": .58, "p": .58, "q": .58, "r": .38, "s": .50, "t": .35, "u": .58,
    "v": .53, "w": .78, "x": .53, "y": .53, "z": .50,
}

_PUNCT = {
    " ": .28, "-": .35, "–": .50, "—": 1.0, "/": .40, "(": .33, ")": .33,
    ".": .27, ",": .27, ":": .27, ";": .27, "!": .27, "?": .50,
    "'": .22, '"': .35, "·": .27,
}

_CYR_UPPER_EXTRA = .09
_LAT_UPPER_EXTRA = .10
_DIGIT_W = .58
_DEFAULT_W = .55


def text_width(s: str) -> float:
    """Приблизительная ширина строки в долях эм (для расчёта доборов)."""
    total = 0.0
    for ch in s:
        if ch in ("\ufe0f", "\ufe0e", "\u200d") or unicodedata.combining(ch):
            continue
        if ch == PAD:
            total += PAD_W
            continue
        if ch == HAIR:
            total += HAIR_W
            continue
        if unicodedata.category(ch) in ("So", "Sk") or ord(ch) >= 0x1F000:
            total += EMOJI_W
            continue
        if ch in _PUNCT:
            total += _PUNCT[ch]
            continue
        low = ch.lower()
        if low in _CYR:
            total += _CYR[low] + (_CYR_UPPER_EXTRA if ch != low else 0)
            continue
        if low in _LAT:
            total += _LAT[low] + (_LAT_UPPER_EXTRA if ch != low else 0)
            continue
        if ch.isdigit():
            total += _DIGIT_W
            continue
        total += _DEFAULT_W
    return total


def button_texts(mapping: dict, selected) -> dict:
    """
    Подписи кнопок с доборами: {key: text}.

    У всех кнопок одинаковая суммарная ширина -> подписи прижаты влево,
    галочки по правому краю. Невыбранная кнопка получает невидимый слот
    той же ширины, что и ✅, поэтому при выборе ничего не сдвигается.
    """
    if not mapping:
        return {}

    selected = set(selected or [])
    mark_slots = max(1, int(round(EMOJI_W / PAD_W)))
    empty_mark = PAD * mark_slots          # невидимый слот шириной с галочку

    widths = {k: text_width(lbl) for k, lbl in mapping.items()}
    target = max(widths.values()) + MIN_GAP + EMOJI_W

    out = {}
    for key, lbl in mapping.items():
        gap = max(0.0, target - widths[key] - EMOJI_W)
        n_pad = int(gap // PAD_W)
        n_hair = int(round((gap - n_pad * PAD_W) / HAIR_W))
        mark = MARK if key in selected else empty_mark
        out[key] = lbl + PAD * n_pad + HAIR * n_hair + mark
    return out


if __name__ == "__main__":
    # Наглядная проверка расчёта: python -m bot.categories
    for name, mapping in (("OCCUPATIONS", OCCUPATIONS), ("LOOKING", LOOKING)):
        print(f"\n{name} (· = невидимый добор):")
        texts = button_texts(mapping, set())
        for k, t in texts.items():
            print(f"  {k:12s} w={text_width(mapping[k]):5.2f} "
                  f"pad={t.count(PAD):2d}  {t.replace(PAD, '·')}")
