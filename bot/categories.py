# Категории для выбора (с эмодзи - для кнопок)
OCCUPATIONS = {
    "musician": "🎵 Музыкант",
    "artist": "🎨 Художник",
    "photographer": "📸 Фотограф",
    "designer": "✏️ Дизайнер",
    "writer": "✍️ Писатель",
    "actor": "🎭 Актёр",
    "dancer": "💃 Танцор",
    "producer": "🎬 Продюсер",
    "other": "🌟 Другое"
}

LOOKING = {
    "collaboration": "🤝 Коллаборацию",
    "projects": "📋 Проекты",
    "networking": "🌐 Нетворкинг",
    "mentorship": "🎓 Менторство",
    "friends": "👥 Друзей",
    "other": "✨ Другое"
}

# Категории БЕЗ эмодзи (для отображения в тексте)
OCCUPATIONS_PLAIN = {
    "musician": "Музыкант",
    "artist": "Художник",
    "photographer": "Фотограф",
    "designer": "Дизайнер",
    "writer": "Писатель",
    "actor": "Актёр",
    "dancer": "Танцор",
    "producer": "Продюсер",
    "other": "Другое"
}

LOOKING_PLAIN = {
    "collaboration": "Коллаборацию",
    "projects": "Проекты",
    "networking": "Нетворкинг",
    "mentorship": "Менторство",
    "friends": "Друзей",
    "other": "Другое"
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
