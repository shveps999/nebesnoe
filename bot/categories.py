# Категории для выбора (с эмодзи - для кнопок)
OCCUPATIONS = {
    "musician": "🎤 Музыкант⠀⠀⠀⠀⠀⠀",
    "producer": "🎬 Продюсер⠀⠀⠀⠀⠀⠀",
    "artist": "🎨 Художник",
    "designer": "✏️ Дизайнер",
    "actor": "🎭 Актёр⠀⠀⠀",
    "director": "🎥 Режиссёр⠀⠀⠀⠀⠀⠀",
    "photographer": "📸 Фотограф⠀⠀⠀⠀⠀⠀",
    "videographer": "📹 Видеограф⠀⠀⠀⠀⠀",
    "event_organizer": "🎪 Event-организатор",
    "content_maker": "📱 Контент-мейкер",
    "tech_specialist": "🎛 Cпец. (Свет/звук/IT)",
    "creative_person": "✨ Творческая личность"
}

LOOKING = {
    "collaboration": "🤝 Коллаборация",
    "music_creation": "🎶 Создание музыки",
    "visual_creation": "🖼 Создание визуала",
    "venue": "🏛 Площадку",
    "organizer": "👔 Организатора",
    "tech_help": "🔧 Тех. помощь",
    "networking": "💬 Общение",
    "project_creation": "🚀 Создание проекта"
}

# Категории БЕЗ эмодзи (для отображения в тексте)
OCCUPATIONS_PLAIN = {
    "musician": "Музыкант",
    "producer": "Продюсер",
    "artist": "Художник",
    "designer": "Дизайнер",
    "actor": "Актёр",
    "director": "Режиссёр",
    "photographer": "Фотограф",
    "videographer": "Видеограф",
    "event_organizer": "Event-организатор",
    "content_maker": "Контент-мейкер",
    "tech_specialist": "Тех. спец. (Свет/звук/IT)",
    "creative_person": "Творческая личность"
}

LOOKING_PLAIN = {
    "collaboration": "Коллаборация",
    "music_creation": "Создание музыки",
    "visual_creation": "Создание визуала",
    "venue": "Площадку",
    "organizer": "Организатора",
    "tech_help": "Тех. помощь",
    "networking": "Общение",
    "project_creation": "Создание проекта"
}

EVENT_LABEL = "1 декабря"


def parse_keys(data):
    """Парсит JSON-строку или список в список ключей"""
    if not data:
        return []
    if isinstance(data, list):
        return data
    try:
        import json
        return json.loads(data)
    except:
        return []


def labels(keys, mapping):
    """Преобразует ключи в читаемые названия через mapping"""
    if not keys:
        return ""
    return ", ".join([mapping.get(k, k) for k in keys if k in mapping])
