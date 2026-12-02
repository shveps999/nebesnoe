"""
Категории анкеты + выравнивание инлайн-кнопок.

В кнопках — версии с эмодзи (OCCUPATIONS / LOOKING).
Везде остальном (карточки, «Выбрано:», модерация, CSV) — версии без эмодзи.

ВЫРАВНИВАНИЕ И ОТМЕТКА ВЫБОРА
Telegram центрирует текст кнопки и ОБРЕЗАЕТ всё, что шире кнопки.
В 2 столбца кнопка = половина экрана, и самая длинная подпись
(«Творческая личность», «Спец. (Свет/звук/IT)») занимает её почти целиком.
Поэтому видимую галочку в КОНЕЦ строки ставить нельзя — она обрежется.

Отметка выбора = замена ведущего эмодзи на ✅ (ширина та же, сдвига нет,
обрезаться нечему — она всегда в начале и всегда видна).

Прижатие влево: содержимое добивается невидимым U+2800 с запасом, чтобы
заполнить кнопку целиком. Лишние невидимые пробелы Telegram обрежет —
это безвредно и как раз прижимает подпись к левому краю.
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
    "producer": "🎧 Продюсер",
    "artist": "🎨 Художник",
    "designer": "✏️ Дизайнер",
    "actor": "🎭 Актёр",
    "director": "🎬 Режиссёр",
    "photographer": "📸 Фотограф",
    "videographer": "📹 Видеограф",
    "event": "🏟️ Event-организатор",
    "content": "💡 Контент-мейкер",
    "tech": "🎛 Спец. (Свет/звук/IT)",
    "creative": "🪅 Творческая личность",
}

LOOKING = {
    "collab": "🎯 Коллаборация",
    "music": "🎶 Создание музыки",
    "visual": "🎆 Создание визуала",
    "project": "🚀 Создание проекта",
    "venue": "🏰 Площадка",
    "organizer": "🏟️ Организатор",
    "techhelp": "🛠 Тех. помощь",
    "network": "💬 Общение",
}


def _plain(label: str) -> str:
    """Отбрасывает ведущий эмодзи и делает первую букву строчной.

    '🎤 Музыкант' -> 'музыкант'
    Внутренние заглавные не трогаем:
    '🎛 Спец. (Свет/звук/IT)' -> 'спец. (Свет/звук/IT)'
    """
    text = label.split(" ", 1)[1] if " " in label else label
    return text[:1].lower() + text[1:]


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

PAD = "\u2800"        # ⠀ невидимый добор (не обрезается как обычный пробел)
HAIR = "\u200a"       # тонкий пробел для точной подгонки
MARK = "⭐️"            # отметка выбора: заменяет ведущий эмодзи

PAD_W = 0.5           # ширина одного добора, в долях эм
HAIR_W = 0.1          # ширина тонкого пробела
EMOJI_W = 1.0         # ширина эмодзи (и ⭐️ той же ширины)
# Запас добора, чтобы содержимое заполнило кнопку и подпись прижалась влево.
# Лишнее — невидимые пробелы: их обрезка Telegram'ом безвредна.
FILL_GAP = 4.0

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
    Подписи кнопок: {key: text}.

    Выбранная категория: ведущий эмодзи заменён на ⭐️ (та же ширина,
    отметка всегда видна и не обрезается). Невыбранная — со своим эмодзи.
    Хвост добит невидимыми пробелами с запасом, чтобы подпись прижалась
    влево; лишние невидимые пробелы Telegram обрежет без последствий.
    """
    if not mapping:
        return {}

    selected = set(selected or [])
    widths = {k: text_width(lbl) for k, lbl in mapping.items()}
    target = max(widths.values()) + FILL_GAP

    out = {}
    for key, lbl in mapping.items():
        if key in selected:
            # ⭐️ вместо ведущего эмодзи: ширина не меняется, сдвига нет
            rest = lbl.split(" ", 1)[1] if " " in lbl else lbl
            body = MARK + " " + rest
        else:
            body = lbl
        gap = max(0.0, target - widths[key])
        n_pad = int(gap // PAD_W)
        n_hair = int(round((gap - n_pad * PAD_W) / HAIR_W))
        out[key] = body + PAD * n_pad + HAIR * n_hair
    return out


if __name__ == "__main__":
    # Наглядная проверка расчёта: python -m bot.categories
    for name, mapping in (("OCCUPATIONS", OCCUPATIONS), ("LOOKING", LOOKING)):
        print(f"\n{name} (· = невидимый добор):")
        texts = button_texts(mapping, set(list(mapping)[:2]))
        for k, t in texts.items():
            print(f"  {k:12s} w={text_width(mapping[k]):5.2f} "
                  f"pad={t.count(PAD):2d}  {t.replace(PAD, '·')}")
