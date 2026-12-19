"""Производственный календарь РФ и раскладка часов практики по дням.

2026 год — по утверждённому календарю (перенос 3 и 4 января на 9 января и 31 декабря).
Для других лет праздники считаются по ст. 112 ТК РФ без переносов правительства:
такие расчёты помечаются как приблизительные.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

# Нерабочие праздничные и перенесённые выходные дни по утверждённым календарям.
OFFICIAL_DAYS_OFF: dict[int, set[date]] = {
    2026: {
        *(date(2026, 1, d) for d in range(1, 12)),
        date(2026, 2, 23),
        date(2026, 3, 9),
        date(2026, 5, 1),
        date(2026, 5, 11),
        date(2026, 6, 12),
        date(2026, 11, 4),
        date(2026, 12, 31),
    },
}
# Рабочие субботы/воскресенья по переносам (в 2026 году их нет).
OFFICIAL_WORKING_WEEKENDS: dict[int, set[date]] = {2026: set()}

FIXED_HOLIDAYS = [(1, d) for d in range(1, 9)] + [(2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4)]
WEEKDAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MONTHS_GEN = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


def is_official_year(year: int) -> bool:
    return year in OFFICIAL_DAYS_OFF


def days_off(year: int) -> set[date]:
    if year in OFFICIAL_DAYS_OFF:
        return OFFICIAL_DAYS_OFF[year]
    result = {date(year, m, d) for m, d in FIXED_HOLIDAYS}
    # ст. 112 ТК РФ: праздник в выходной (кроме январских) переносится на следующий рабочий день.
    for m, d in FIXED_HOLIDAYS:
        if m == 1:
            continue
        day = date(year, m, d)
        if day.weekday() >= 5:
            shift = day + timedelta(days=1)
            while shift.weekday() >= 5 or shift in result:
                shift += timedelta(days=1)
            result.add(shift)
    return result


def is_holiday(day: date) -> bool:
    return day in days_off(day.year)


def is_working_day(day: date, six_day_week: bool = False) -> bool:
    if day in OFFICIAL_WORKING_WEEKENDS.get(day.year, set()):
        return True
    if is_holiday(day):
        return False
    if day.weekday() == 6:
        return False
    if day.weekday() == 5:
        return six_day_week
    return True


def is_pre_holiday(day: date, six_day_week: bool = False) -> bool:
    """Рабочий день прямо перед нерабочим праздником (ст. 112 ТК) — по ст. 95 ТК он на час короче.
    Перенесённые выходные (9 января, 31 декабря и т. п.) сокращения не дают."""
    nxt = day + timedelta(days=1)
    return is_working_day(day, six_day_week) and (nxt.month, nxt.day) in FIXED_HOLIDAYS


def working_days(start: date, end: date, six_day_week: bool = False) -> list[date]:
    days = []
    day = start
    while day <= end:
        if is_working_day(day, six_day_week):
            days.append(day)
        day += timedelta(days=1)
    return days


def hours_word(n: int | float) -> str:
    n = int(n)
    if n % 10 == 1 and n % 100 != 11:
        return "час"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "часа"
    return "часов"


def date_long(day: date) -> str:
    return f"«{day.day:02d}» {MONTHS_GEN[day.month - 1]} {day.year} г."


@dataclass
class ModulePlan:
    code: str
    name: str
    start: date
    end: date
    hours: int
    days: list[tuple[date, int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def plan_module(
    code: str, name: str, start: date, end: date, hours: int, six_day_week: bool = False, max_hours_per_day: int = 8
) -> ModulePlan:
    plan = ModulePlan(code=code, name=name, start=start, end=end, hours=hours)
    if end < start:
        plan.warnings.append(f"{code}: дата окончания раньше даты начала")
        return plan
    days = working_days(start, end, six_day_week)
    if not days:
        plan.warnings.append(f"{code}: в периоде нет рабочих дней")
        return plan
    base, extra = divmod(hours, len(days))
    hours_by_day = [base + (1 if i < extra else 0) for i in range(len(days))]
    peak = base + (1 if extra else 0)
    # Предпраздничный день — на час короче остальных: час переносим на обычный день, если он помещается в лимит.
    pre = [i for i, d in enumerate(days) if is_pre_holiday(d, six_day_week)]
    normal = [i for i in range(len(days)) if i not in pre]
    not_shortened = []
    for i in pre:
        top = max((hours_by_day[j] for j in normal), default=hours_by_day[i])
        if hours_by_day[i] < top or hours_by_day[i] <= 1:
            continue
        target = min((j for j in normal if hours_by_day[j] + 1 <= max_hours_per_day), key=lambda j: hours_by_day[j], default=None)
        if target is None:
            not_shortened.append(days[i])
            continue
        hours_by_day[i] -= 1
        hours_by_day[target] += 1
    plan.days = list(zip(days, hours_by_day))
    shortened = [d for i, d in enumerate(days) if i in pre and d not in not_shortened]
    if shortened:
        plan.warnings.append(
            f"{code}: предпраздничный день {', '.join(d.strftime('%d.%m') for d in shortened)} — на час короче (ст. 95 ТК)."
        )
    if not_shortened:
        plan.warnings.append(
            f"{code}: {', '.join(d.strftime('%d.%m') for d in not_shortened)} — предпраздничный день, по ст. 95 ТК он на час короче, "
            f"но иначе {hours} {hours_word(hours)} не помещаются в {max_hours_per_day} ч в день. Уточните часы у руководителя."
        )
    if peak > max_hours_per_day:
        plan.warnings.append(
            f"{code}: {hours} {hours_word(hours)} на {len(days)} раб. дн. — до {peak} ч в день, больше лимита {max_hours_per_day} ч. "
            "Проверьте даты или режим недели."
        )
    if len(set(hours_by_day)) > 1 and not pre:
        plan.warnings.append(
            f"{code}: {hours} ч не делятся поровну на {len(days)} дн. — в первые {extra} дн. по {base + 1} ч, в остальные по {base} ч."
        )
    skipped = [
        d for d in (start + timedelta(days=i) for i in range((end - start).days + 1))
        if is_holiday(d) and d.weekday() < (6 if six_day_week else 5)
    ]
    if skipped:
        plan.warnings.append(f"{code}: праздничные дни в периоде пропущены: " + ", ".join(d.strftime("%d.%m") for d in skipped))
    for year in {start.year, end.year}:
        if not is_official_year(year):
            plan.warnings.append(f"Календарь на {year} год приблизительный (без переносов правительства) — сверьте праздники.")
    weekly: dict[tuple[int, int], int] = {}
    for d, h in plan.days:
        key = d.isocalendar()[:2]
        weekly[key] = weekly.get(key, 0) + h
    if weekly and max(weekly.values()) > 40:
        plan.warnings.append(f"{code}: больше 40 ч в неделю — превышение нормы рабочего времени.")
    return plan
