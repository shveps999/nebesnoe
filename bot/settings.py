"""
Рантайм-настройки: ивент (вкл/выкл, дата) и медиа над меню.
Хранятся в JSON (data/event_settings.json), переживают рестарт.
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
    "menu_media_id": "",
    "menu_media_kind": "animation",
}
_loaded = False

MAX_LABEL_LEN = 32


def load_settings(force: bool = False) -> dict:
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
            _state["menu_media_id"] = str(raw.get("menu_media_id") or "")
            kind = str(raw.get("menu_media_kind") or "animation")
            _state["menu_media_kind"] = kind if kind in ("animation", "photo") else "animation"
            logger.info(f"Event settings loaded: event_enabled={_state['event_enabled']}, "
                        f"label={_state['event_label']}, menu_media={'yes' if _state['menu_media_id'] else 'no'}")
    except Exception as e:
        logger.warning(f"Не удалось прочитать {_SETTINGS_PATH}: {e}")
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
        logger.error(f"Не удалось сохранить настройки в {_SETTINGS_PATH}: {e}")
        return False


def is_event_enabled() -> bool:
    return bool(load_settings()["event_enabled"])


def get_event_label() -> str:
    return str(load_settings()["event_label"])


def set_event_enabled(flag: bool) -> bool:
    load_settings()
    changed = _state["event_enabled"] != bool(flag)
    _state["event_enabled"] = bool(flag)
    _save()
    logger.info(f"event_enabled -> {flag}")
    return changed


def normalize_event_label(text: str):
    if not text:
        return None
    label = text.strip().replace("\n", " ")
    label = re.sub(r'[*_`\[\]]', '', label)
    label = re.sub(r'\s+', ' ', label).strip()
    return label[:MAX_LABEL_LEN] if label else None


def set_event_label(label: str) -> bool:
    load_settings()
    clean = normalize_event_label(label)
    if not clean:
        return False
    _state["event_label"] = clean
    _save()
    logger.info(f"event_label -> {clean}")
    return True


# ---------- медиа над меню ----------

def get_menu_media():
    """(file_id, kind) или (None, kind), если медиа не задано."""
    load_settings()
    return (_state["menu_media_id"] or None), _state["menu_media_kind"]


def set_menu_media(file_id: str, kind: str = "animation") -> bool:
    load_settings()
    if not file_id:
        return False
    _state["menu_media_id"] = file_id
    _state["menu_media_kind"] = kind if kind in ("animation", "photo") else "animation"
    _save()
    logger.info(f"menu_media set: kind={_state['menu_media_kind']}")
    return True


def clear_menu_media() -> bool:
    load_settings()
    had = bool(_state["menu_media_id"])
    _state["menu_media_id"] = ""
    _save()
    logger.info("menu_media cleared")
    return had
