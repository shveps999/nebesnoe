import os
import json

# Дата/название ивента. Меняется через .env: EVENT_LABEL=22.01
EVENT_LABEL = os.getenv("EVENT_LABEL", "19.12")

OCCUPATIONS = {
    "musician": "🎵 Музыкант",
    "producer": "🎛 Продюсер",
    "artist": "🎨 Художник",
    "designer": "✏️ Дизайнер",
    "actor": "🎭 Актер",
    "director": "🎬 Режиссер",
    "photographer": "📷 Фотограф",
    "videographer": "🎥 Видеограф",
    "event": "🎪 Event-организатор",
    "content": "📱 Контент-мейкер",
    "tech": "🔧 Тех. спец. (свет/звук/IT)",
    "creative": "✨ Творческая личность",
}

LOOKING = {
    "collab": "🤝 Коллаборация",
    "music": "🎶 Создание музыки",
    "visual": "🖼 Создание визуала",
    "venue": "🏛 Площадка",
    "organizer": "📋 Организатор",
    "techhelp": "🛠 Тех. помощь",
    "network": "💬 Общение",
}


def parse_keys(raw):
    """JSON-строка из БД -> список валидных ключей"""
    if not raw:
        return []
    try:
        value = json.loads(raw)
        return [k for k in value if isinstance(k, str)] if isinstance(value, list) else []
    except (ValueError, TypeError):
        return []


def labels(keys, mapping):
    """Ключи -> строка с эмодзи-названиями через запятую"""
    return ", ".join(mapping[k] for k in keys if k in mapping)
