"""
Рантайм-настройки ивента: включён/выключен и дата (label).

Хранятся в JSON-файле (по умолчанию data/event_settings.json),
переживают рестарт. Менять можно командами /event_on, /event_off, /set_date.

Путь можно переопределить через .env: EVENT_SETTINGS_PATH=/opt/nebesnoe/data/event_settings.json
Значения по умолчанию берутся из bot.categories.EVENT_LABEL (то, что было в .env).
"""
import json
import logging
import os
import re
from pathlib import Path

from bot.categories import EVENT_LABEL as _DEFAULT_LABEL

logger = logging.getLogger(__name__)

_SETTINGS_PATH = Path(os.getenv("EVENT_SETTINGS_PATH", "data/event_settings.json"))

_state = {
    "event_enabled": True,
    "event_label": str(_DEFAULT_LABEL),
}
_loaded = False

MAX_LABEL_LEN = 32


def load_settings(force: bool = False) -> dict:
    """Ленивая загрузка с диска (один раз за процесс)."""
    global _loaded
    if _loaded and not force:
        return _state
    try:
        if _SETTINGS_PATH.exists():
            raw = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw.get("event_enabled"), bool):
                _state["event_enabled"] = raw["event_enabled"]
            label = str(raw.get("event_label") or "").strip()
            if label:
                _state["event_label"] = label
            logger.info(f"Event settings loaded: {_state}")
    except Exception as e:
        logger.warning(f"Не удалось прочитать {_SETTINGS_PATH}: {e}. Использую значения по умолчанию.")
    _loaded = True
    return _state


def _save() -> bool:
    try:
        _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(_SETTINGS_PATH)
        return True
    except Exception as e:
        logger.error(f"Не удалось сохранить настройки ивента в {_SETTINGS_PATH}: {e}")
        return False


def is_event_enabled() -> bool:
    return bool(load_settings()["event_enabled"])


def get_event_label() -> str:
    return str(load_settings()["event_label"])


def set_event_enabled(flag: bool) -> bool:
    """Вернёт True, если значение изменилось."""
    load_settings()
    changed = _state["event_enabled"] != bool(flag)
    _state["event_enabled"] = bool(flag)
    _save()
    logger.info(f"event_enabled -> {flag}")
    return changed


def normalize_event_label(text: str):
    """Чистит дату/название. Возвращает строку или None, если получилось пусто."""
    if not text:
        return None
    label = text.strip().replace("\n", " ")
    # символы, которые ломают Markdown в сообщениях меню
    label = re.sub(r'[*_`\[\]]', '', label)
    label = re.sub(r'\s+', ' ', label).strip()
    if not label:
        return None
    return label[:MAX_LABEL_LEN]


def set_event_label(label: str) -> bool:
    load_settings()
    clean = normalize_event_label(label)
    if not clean:
        return False
    _state["event_label"] = clean
    _save()
    logger.info(f"event_label -> {clean}")
    return True
