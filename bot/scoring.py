"""
Автоматический рейтинг анкеты.

Считается из данных, которые уже есть в базе — ничего дополнительно
собирать не нужно. Веса:
    +35  есть ссылка на работы (portfolio_url)
    +25  есть ник для связи (tg_username)
    +10  идёт на вечеринку (is_going_to_event)
    +10  ищет коллабу / проект / музыку / визуал
    +10  свежесть: первые 14 дней после публикации, дальше затухает до 0
Максимум автоматики — 85. Вес категорий не учитывается.

Ник весит больше, чем «ищу коллабу»: человек, которому можно написать,
не должен уравновешиваться тем, кто просто отметил созидательные запросы.

Ручной /rate ставит любое значение 0..100 и закрепляет его:
автоматика такие анкеты не пересчитывает, пока не снять закрепление
командой /rate <ID> auto.

Модуль импортирует только bot.categories (который ничего из bot.* не тянет),
поэтому его может использовать и database.py — без циклических импортов.
"""
from datetime import datetime

from bot.categories import parse_keys

W_PORTFOLIO = 35
W_USERNAME = 25
W_GOING = 10
W_LOOKING = 10
W_FRESH = 10

MAX_AUTO = W_PORTFOLIO + W_USERNAME + W_GOING + W_LOOKING + W_FRESH   # 85

# «Созидательные» запросы: человек пришёл что-то делать, а не просто общаться
CREATIVE_LOOKING = {"collab", "project", "music", "visual"}

FRESH_FULL_DAYS = 14      # столько дней свежесть даёт полный балл
FRESH_ZERO_DAYS = 60      # к этому сроку затухает до нуля


def _as_dt(value):
    """MySQL TIMESTAMP -> datetime (aiomysql отдаёт datetime, но подстрахуемся)."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(value[:19], fmt)
            except ValueError:
                continue
    return None


def freshness_points(profile: dict, now=None) -> int:
    """10 баллов первые 14 дней, дальше линейно до 0 к 60-му дню.

    У анкеты на модерации published_at ещё нет — берём created_at,
    чтобы свежая заявка не выглядела «старой».
    """
    base = _as_dt(profile.get('published_at')) or _as_dt(profile.get('created_at'))
    if not base:
        return 0
    now = now or datetime.now()
    days = (now - base).total_seconds() / 86400.0
    if days <= FRESH_FULL_DAYS:
        return W_FRESH
    if days >= FRESH_ZERO_DAYS:
        return 0
    span = FRESH_ZERO_DAYS - FRESH_FULL_DAYS
    return int(round(W_FRESH * (FRESH_ZERO_DAYS - days) / span))


def rating_breakdown(profile: dict, now=None) -> list:
    """[(название, начислено, максимум)] — для разбора в /rate <ID>."""
    has_portfolio = bool((profile.get('portfolio_url') or "").strip())
    has_username = bool((profile.get('tg_username') or "").strip())
    going = bool(profile.get('is_going_to_event'))
    creative = bool(set(parse_keys(profile.get('looking'))) & CREATIVE_LOOKING)
    return [
        ("Ссылка на работы", W_PORTFOLIO if has_portfolio else 0, W_PORTFOLIO),
        ("Ник для связи", W_USERNAME if has_username else 0, W_USERNAME),
        ("Идёт на вечеринку", W_GOING if going else 0, W_GOING),
        ("Ищет коллабу/проект/музыку/визуал", W_LOOKING if creative else 0, W_LOOKING),
        ("Свежесть анкеты", freshness_points(profile, now), W_FRESH),
    ]


def compute_rating(profile: dict, now=None) -> int:
    """Итоговый автоматический рейтинг 0..85."""
    if not profile:
        return 0
    return sum(points for _, points, _ in rating_breakdown(profile, now))
