# -*- coding: utf-8 -*-
"""Голосовой скилл «Задачи»: планирование дел и напоминаний.

Понимает русские фразы:
  «напомни завтра в 18:00 позвонить маме»
  «через 2 часа выключить духовку»
  «запиши задачу купить хлеб на сегодня»
  «что у меня на сегодня»
  «отметь задачу купить хлеб выполненной»
  «перенеси задачу ... на завтра в 10»
  «удали задачу ...»

Даты и время разбираются в Europe/Moscow. Для нестандартных фраз с явным
намерением («напомни…», «задача…») есть JSON-fallback через LLM.
"""
import asyncio
import json
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from config.logger import setup_logging
from core import tasks_store
from core.tasks_store import (
    MSK,
    fmt_time_spoken,
    fmt_when_spoken,
    normalize_device_key,
    now_msk,
)

TAG = __name__
logger = setup_logging()

_NUM_WORDS = {
    "ноль": 0, "нуль": 0, "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19, "двадцать": 20,
    "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
    "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100,
}

_MONTH_PREFIXES = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6,
    "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11,
    "декабр": 12,
}

_WEEKDAY_STEMS = {
    "понедельник": 0,
    "вторник": 1,
    "сред": 2,  # среду/среда/среды
    "четверг": 3,
    "пятниц": 4,
    "суббот": 5,
    "воскресен": 6,
}

_PERIOD_HOURS = {
    "утро": 9, "утром": 9,
    "день": 13, "днем": 13, "днём": 13, "после обеда": 15,
    "вечер": 19, "вечером": 19,
    "ночь": 22, "ночью": 22,
}

_ORDINAL_RE = re.compile(
    r"\b(перв|втор|трет|четверт|пят|шест|седьм|восьм|девят|десят)\w*"
)

_NUM_WORD_ALT = "|".join(
    sorted((re.escape(w) for w in _NUM_WORDS), key=len, reverse=True)
)

_PENDING_TTL = 180

_ASR_REMINDER_PREFIX_RE = re.compile(
    r"^\s*(наклонн\w*|наклан\w*|наклон\w*)\b", re.IGNORECASE
)


def _unwrap_speaker_json(raw: str) -> str:
    """Достать content из обёртки {"speaker": ..., "content": ...}."""
    s = str(raw or "").strip()
    if s.startswith("{") and s.endswith("}"):
        try:
            data = json.loads(s)
        except Exception:
            return raw
        if isinstance(data, dict) and isinstance(data.get("content"), str):
            return data["content"]
    return raw


def _to_int(token: str) -> Optional[int]:
    tok = str(token or "").strip().lower()
    if not tok:
        return None
    if tok.isdigit():
        return int(tok)
    return _NUM_WORDS.get(tok)


def _month_from_word(word: str) -> Optional[int]:
    low = word.lower()
    for prefix, num in _MONTH_PREFIXES.items():
        if low.startswith(prefix):
            return num
    return None


def _weekday_from_word(word: str) -> Optional[int]:
    low = word.lower()
    for stem, idx in _WEEKDAY_STEMS.items():
        if low.startswith(stem):
            return idx
    return None


def _parse_relative(t: str, base: datetime) -> Optional[Tuple[datetime, str]]:
    m = re.search(r"\bчерез\s+полчаса\b", t)
    if m:
        return base + timedelta(minutes=30), m.group(0)
    m = re.search(r"\bчерез\s+час\b", t)
    if m:
        return base + timedelta(hours=1), m.group(0)
    m = re.search(r"\bчерез\s+минуту\b", t)
    if m:
        return base + timedelta(minutes=1), m.group(0)
    m = re.search(
        r"\bчерез\s+(\d+|[а-яё]+)\s*"
        r"(минут[уы]?|мин|час(?:а|ов)?|ч|день|дня|дней|сутки|суток|"
        r"недел[юия]|недель)\b",
        t,
    )
    if m:
        num = _to_int(m.group(1))
        if num is not None and num > 0:
            unit = m.group(2)
            if unit.startswith(("минут", "мин")):
                return base + timedelta(minutes=num), m.group(0)
            if unit.startswith(("час", "ч")):
                return base + timedelta(hours=num), m.group(0)
            if unit.startswith(("недел",)):
                return base + timedelta(weeks=num), m.group(0)
            return base + timedelta(days=num), m.group(0)
    return None


def _apply_period(hh: int, suffix: Optional[str]) -> Optional[int]:
    if hh < 0 or hh > 23:
        return None
    if suffix in ("дня", "вечера") and hh < 12:
        hh += 12
    elif suffix in ("утра", "ночи") and hh == 12:
        hh = 0
    return hh if 0 <= hh <= 23 else None


def _parse_time(t: str) -> Optional[Tuple[int, int, str]]:
    # 18:30 / в 09:05 / просто 18:50
    m = re.search(r"(?:(?:в|к|на)\s+)?\b(\d{1,2}):(\d{2})\b", t)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm, m.group(0)
    # «восемнадцать пятьдесят», «шесть часов вечера пятьдесят минут»,
    # «в восемь тридцать», «в шесть вечера».
    m = re.search(
        r"\b(?:(?P<prep>в|к|на)\s+)?"
        r"(?P<h>" + _NUM_WORD_ALT + r")"
        r"(?:\s+час(?:а|ов)?)?"
        r"(?:\s+(?P<period>утра|дня|вечера|ночи))?"
        r"(?:\s+(?P<min>" + _NUM_WORD_ALT + r")\s*(?:минут[уы]?|мин)?)?\b",
        t,
    )
    if m:
        raw = m.group(0).lower()
        hh = _to_int(m.group("h"))
        mm = _to_int(m.group("min")) if m.group("min") else 0
        has_marker = bool(
            m.group("prep") or m.group("period") or m.group("min")
            or re.search(r"\bчас", raw)
        )
        if has_marker and hh is not None and mm is not None:
            hh = _apply_period(hh, m.group("period"))
            if hh is not None and 0 <= mm <= 59:
                return hh, mm, m.group(0)
    # в 8 вечера / в 9 утра / 6 часов вечера 50 минут
    m = re.search(
        r"\b(?:(?:в|к|на)\s+)?(\d{1,2})\s*(?:час(?:а|ов)?)?\s*"
        r"(утра|дня|вечера|ночи)\b"
        r"(?:\s+(\d{1,2})\s*(?:минут[уы]?|мин)?)?",
        t,
    )
    if m:
        hh = _apply_period(int(m.group(1)), m.group(2))
        mm = int(m.group(3)) if m.group(3) else 0
        if hh is not None and 0 <= mm <= 59:
            return hh, mm, m.group(0)
    # в 18 50 (цифры без двоеточия, только с предлогом)
    m = re.search(r"\b(?:в|к|на)\s+(\d{1,2})\s+(\d{2})\b", t)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm, m.group(0)
    # в 18 / в 9 / к 7 (не путать с датой «на 15 декабря»)
    m = re.search(
        r"\b(?:в|к|на)\s+(\d{1,2})\s*(?:час(?:а|ов)?)?"
        r"(?=\s|$|[,.;!?])"
        r"(?!\s*(?:январ|феврал|март|апрел|ма[йя]|июн|июл|август|"
        r"сентябр|октябр|ноябр|декабр|[./]\d|минут|мин\b))",
        t,
    )
    if m:
        hh = int(m.group(1))
        if 0 <= hh <= 23:
            return hh, 0, m.group(0)
    # в полдень / в полночь
    m = re.search(r"\bв\s+полдень\b", t)
    if m:
        return 12, 0, m.group(0)
    m = re.search(r"\bв\s+полночь\b", t)
    if m:
        return 0, 0, m.group(0)
    # утром / вечером / ночью / после обеда
    for word in ("после обеда", "утром", "вечером", "ночью", "днем", "днём", "утро", "вечер"):
        m = re.search(rf"\b{re.escape(word)}\b", t)
        if m and word in _PERIOD_HOURS:
            return _PERIOD_HOURS[word], 0, m.group(0)
    return None


def _parse_date(
    t: str, base: datetime
) -> Optional[Tuple[Optional[datetime], Optional[int], Optional[str]]]:
    """Вернуть (дата или None, weekday или None, найденный фрагмент)."""
    m = re.search(r"\bпослезавтра\b", t)
    if m:
        return base.date() + timedelta(days=2), None, m.group(0)
    m = re.search(r"\bзавтра\b", t)
    if m:
        return base.date() + timedelta(days=1), None, m.group(0)
    m = re.search(r"\bсегодня\b", t)
    if m:
        return base.date(), None, m.group(0)
    # «в следующий понедельник» / «в понедельник»
    m = re.search(
        r"\b(?:в|во|на)?\s*(?:следующ\w+\s+)?"
        r"(понедельник\w*|вторник\w*|сред[уаы]\w*|четверг\w*|"
        r"пятниц\w*|суббот\w*|воскресень\w*)\b",
        t,
    )
    if m:
        wd = _weekday_from_word(m.group(1))
        if wd is not None:
            return None, wd, m.group(0)
    # 15.12 или 15.12.2026
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b", t)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else base.year
        if year < 100:
            year += 2000
        try:
            d = datetime(year, month, day, tzinfo=MSK)
            if not m.group(3) and d.date() < base.date():
                d = datetime(year + 1, month, day, tzinfo=MSK)
            return d.date(), None, m.group(0)
        except ValueError:
            pass
    # 15 декабря / 15 декабря 2026
    m = re.search(
        r"\b(\d{1,2})\s+"
        r"(январ\w*|феврал\w*|март\w*|апрел\w*|ма[йя]|июн\w*|июл\w*|"
        r"август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)"
        r"(?:\s+(\d{4}))?\b",
        t,
    )
    if m:
        day = int(m.group(1))
        month = _month_from_word(m.group(2))
        year = int(m.group(3)) if m.group(3) else base.year
        if month:
            try:
                d = datetime(year, month, day, tzinfo=MSK)
                if not m.group(3) and d.date() < base.date():
                    d = datetime(year + 1, month, day, tzinfo=MSK)
                return d.date(), None, m.group(0)
            except ValueError:
                pass
    return None


def _parse_when(
    t: str, base: Optional[datetime] = None
) -> Tuple[Optional[datetime], bool, List[str], bool]:
    """Разобрать дату/время из фразы.

    Возвращает (datetime, has_time, найденные фрагменты, is_default_relative).
    """
    base = base or now_msk()
    spans: List[str] = []

    rel = _parse_relative(t, base)
    if rel:
        dt, span = rel
        return dt, True, [span], False

    date_part = _parse_date(t, base)
    time_part = _parse_time(t)

    if not date_part and not time_part:
        return None, False, [], False

    weekday: Optional[int] = None
    date_val = None
    explicit_date = False
    if date_part:
        date_val, weekday, dspan = date_part
        spans.append(dspan)
        explicit_date = True

    hour = minute = None
    has_time = False
    if time_part:
        hour, minute, tspan = time_part
        spans.append(tspan)
        has_time = True

    if weekday is not None:
        days_ahead = (weekday - base.weekday()) % 7
        candidate_date = base.date() + timedelta(days=days_ahead)
        if days_ahead == 0 and has_time:
            cand = datetime(
                candidate_date.year, candidate_date.month, candidate_date.day,
                hour, minute, tzinfo=MSK,
            )
            if cand <= base:
                candidate_date += timedelta(days=7)
        date_val = candidate_date

    if date_val is None:
        date_val = base.date()

    if has_time:
        cand = datetime(
            date_val.year, date_val.month, date_val.day, hour or 0, minute or 0,
            tzinfo=MSK,
        )
        if weekday is None:
            if cand <= base:
                cand = cand + timedelta(days=1)
        elif cand <= base and weekday is not None:
            cand = cand + timedelta(days=7)
        return cand, True, spans, False

    # Дата без времени.
    if date_val == base.date():
        # «сегодня» без времени: ближайший час (чтобы не напомнить в прошлом).
        cand = (base + timedelta(hours=1)).replace(second=0, microsecond=0)
        return cand, False, spans, False
    cand = datetime(date_val.year, date_val.month, date_val.day, 9, 0, tzinfo=MSK)
    return cand, False, spans, False


def _parse_repeat(t: str) -> Tuple[str, List[str]]:
    """Разобрать признак периодичности: «каждый день», «по будням»,
    «каждую пятницу», «каждый месяц»."""
    spans: List[str] = []
    repeat = ""
    patterns = (
        ("daily", r"\b(?:каждый\s+день|ежедневно|каждодневно)\b"),
        (
            "weekdays",
            r"\b(?:по\s+будням|по\s+рабочим\s+дням|в\s+будни|будни)\b",
        ),
        ("weekly", r"\b(?:каждую\s+неделю|еженедельно)\b"),
        ("monthly", r"\b(?:каждый\s+месяц|ежемесячно)\b"),
    )
    for rep, pat in patterns:
        m = re.search(pat, t)
        if m:
            repeat = rep
            spans.append(m.group(0))
            break
    if not repeat:
        m = re.search(
            r"\bкажд\w+\s+"
            r"(понедельник\w*|вторник\w*|сред[уаы]\w*|четверг\w*|"
            r"пятниц\w*|суббот\w*|воскресень\w*)\b",
            t,
        )
        if m:
            repeat = "weekly"
            spans.append(m.group(0))
    return repeat, spans


def _normalize_asr_task_text(t: str) -> str:
    """Поправить типовые ASR-искажения «напомни» в начале фразы."""
    m = _ASR_REMINDER_PREFIX_RE.match(t)
    if not m:
        return t
    rest = t[m.end():].strip()
    if not rest:
        return t
    base = now_msk()
    has_when = bool(
        _parse_relative(rest, base)
        or _parse_time(rest)
        or _parse_date(rest, base)
    )
    has_action = bool(
        re.search(
            r"\b(?:выпить|принять|купить|позвонить|написать|сделать|забрать|"
            r"оплатить|пойти|сходить|проверить|поздравить|заказать|покормить|"
            r"записаться|сдать|заехать|отправить)\w*\b",
            rest,
        )
    )
    if has_when or has_action:
        return "напомни " + rest
    return t


def _clean_title(raw: str, spans: List[str]) -> str:
    title = _unwrap_speaker_json(str(raw or "")).strip()

    trigger_re = re.compile(
        r"^\s*(?:пожалуйста[,\s]+)?"
        r"(?:"
        r"напом(?:н|ин)\w*(?:\s+мне)?|"
        r"поставь\s+напоминание|создай\s+напоминание|напоминание|"
        r"запиши\s+(?:мне\s+)?(?:задачу|в\s+задачи|в\s+список\s+дел)|"
        r"добавь\s+(?:мне\s+)?(?:задачу|в\s+задачи|в\s+список\s+дел)|"
        r"поставь\s+задачу|создай\s+задачу|новая\s+задача|задача|"
        r"запланируй|внеси\s+в\s+дела|запиши\s+в\s+дела|добавь\s+в\s+дела|"
        r"запиши|добавь|не\s+забыть"
        r")"
        r"(?:[,\s]+пожалуйста)?[\s,:;\-]+",
        re.IGNORECASE,
    )
    title = trigger_re.sub("", title, count=1)
    for span in sorted(spans, key=len, reverse=True):
        if span:
            title = re.sub(re.escape(span), " ", title, flags=re.IGNORECASE)
    # Служебные связки в начале.
    title = re.sub(
        r"^\s*(?:(?:о\s+том|о|об|про)\s*,?\s*(?:что\s+)?|"
        r"что(?:\s+(?:нужно|надо))?|мне|пожалуйста)[,\s]+",
        " ",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"\s+", " ", title).strip(" .,!?;:-\u2014")
    title = re.sub(r"^(?:на|в|во|к|до|с|со)\s+", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+(?:на|в|во|к|до|с|со)$", "", title, flags=re.IGNORECASE)
    return title.strip(" .,!?;:-\u2014")


def _plural_tasks(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "задача"
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return "задачи"
    return "задач"


def _has_add_intent(t: str) -> bool:
    if re.search(r"\bнапом(?:н|ин)\w*\b|\bнапоминани\w*\b", t):
        return True
    if re.search(
        r"\b(?:запиши|добавь|поставь|создай|внеси|запланируй|отметь)\b",
        t,
    ) and re.search(r"\b(?:задач\w*|дел[ао]?\b|напоминани\w*|план\w*)\b", t):
        return True
    if re.search(r"^\s*(?:новая\s+)?задача\b", t):
        return True
    if re.search(r"^\s*не\s+забыть\b", t):
        return True
    return False


def _looks_task_related(t: str) -> bool:
    return bool(
        re.search(
            r"\b(?:напом(?:н|ин)\w*|напоминани\w*|задач\w*|забыть|не\s+забыть)\b",
            t,
        )
    )


class TasksSkill:
    def __init__(self):
        self._last_list: List[str] = []
        # Черновик напоминания, ожидающий уточнения времени («Во сколько?»):
        # {device_key: {title, date, repeat, created}}.
        self._pending: Dict[str, Dict[str, Any]] = {}

    # --- выбор задач по названию -------------------------------------------
    def _device_key(self, conn: Any) -> str:
        if conn is None:
            return ""
        return normalize_device_key(getattr(conn, "device_id", None))

    def _pending_key(self, conn: Any) -> str:
        return self._device_key(conn) or "_"

    def _get_pending(self, conn: Any) -> Optional[Dict[str, Any]]:
        key = self._pending_key(conn)
        draft = self._pending.get(key)
        if not draft:
            return None
        if time.time() - float(draft.get("created") or 0) > _PENDING_TTL:
            self._pending.pop(key, None)
            return None
        return draft

    def _clear_pending(self, conn: Any) -> None:
        self._pending.pop(self._pending_key(conn), None)

    def _try_resolve_pending(self, t: str, conn: Any) -> Optional[str]:
        draft = self._get_pending(conn)
        if not draft:
            return None
        if re.fullmatch(r"(?:отмена|отменить|не\s+надо|не\s+нужно|ничего|забудь)", t):
            self._clear_pending(conn)
            return "Хорошо, напоминание отменил."
        base = now_msk()
        dt, has_time, spans, _ = _parse_when(t, base)
        if dt is None or not has_time:
            return None
        # Уточнение времени — это короткая фраза без нового названия задачи.
        clean = t
        for span in sorted(spans, key=len, reverse=True):
            if span:
                clean = re.sub(re.escape(span), " ", clean, flags=re.IGNORECASE)
        clean = re.sub(
            r"\b(?:напомни|напомнить|напоминание|пожалуйста|мне|на|в|во|к|про|о|об)\b",
            " ",
            clean,
        )
        clean = re.sub(r"[^0-9a-zа-яё]+", " ", clean).strip()
        if clean:
            return None
        self._clear_pending(conn)
        if re.search(r"\bчерез\b", t):
            target = dt
        else:
            d = datetime.strptime(draft["date"], "%Y-%m-%d").date()
            target = datetime(d.year, d.month, d.day, dt.hour, dt.minute, tzinfo=MSK)
        ts = int(target.timestamp())
        title = draft["title"]
        repeat = draft.get("repeat") or ""
        task = tasks_store.add_task(
            title,
            due=ts,
            remind_at=ts,
            device_mac=self._device_key(conn),
            source="voice",
            repeat=repeat,
        )
        if not task:
            return "Не получилось записать задачу."
        if repeat:
            label = tasks_store.REPEAT_LABELS.get(repeat, "регулярно")
            time_part = fmt_time_spoken(target.hour, target.minute)
            return f"Хорошо, буду напоминать {label} в {time_part}: {title}."
        return f"Напомню {fmt_when_spoken(ts)}: {title}."

    def _find_task(
        self, query: str, device_key: str = "", include_done: bool = False
    ) -> Optional[Dict[str, Any]]:
        tasks = tasks_store.list_tasks(
            include_done=include_done, device_mac=device_key or None
        )
        if not include_done:
            active = [t for t in tasks if not t.get("done")]
            if active:
                tasks = active
        if not tasks:
            return None
        q = str(query or "").lower().strip(" .,!?;:-\u2014")
        q = re.sub(
            r"\b(?:задачу|задача|задачи|напоминание|напоминание|"
            r"выполненн\w*|сделанн\w*|готов\w*|как|уже|мою|моё|мое|"
            r"эту|ту|под|номер|пожалуйста|мне)\b",
            " ",
            q,
        )
        q = re.sub(r"\s+", " ", q).strip()
        if not q:
            return None
        # Прямое совпадение id.
        for task in tasks:
            if task["id"].lower() == q:
                return task
        # Порядковый номер из последнего списка/активных задач.
        ord_map = {
            "перв": 0, "втор": 1, "трет": 2, "четверт": 3, "пят": 4,
            "шест": 5, "седьм": 6, "восьм": 7, "девят": 8, "десят": 9,
        }
        q_tokens = [
            tok for tok in re.findall(r"[0-9a-zа-яё]+", q.lower()) if len(tok) >= 2
        ]
        if len(q_tokens) == 1:
            for stem, idx in ord_map.items():
                if q_tokens[0].startswith(stem):
                    if 0 <= idx < len(tasks):
                        return tasks[idx]
                    return None
        best = None
        best_score = 0
        stopwords = {
            "это", "эту", "тот", "том", "для", "про", "что", "как", "мне",
            "моя", "мою", "мои", "надо", "нужно", "было", "есть",
        }
        for task in tasks:
            title = str(task.get("title") or "").lower().strip()
            if not title:
                continue
            score = 0
            if q and (q == title or q in title or title in q):
                score += 100 + min(len(title), 50)
            title_tokens = [
                tok for tok in re.findall(r"[0-9a-zа-яё]+", title)
                if len(tok) >= 3 and tok not in stopwords
            ]
            for tok in q_tokens:
                if len(tok) < 3 or tok in stopwords:
                    continue
                for ttok in title_tokens:
                    if tok == ttok or (
                        min(len(tok), len(ttok)) >= 4
                        and tok[:4] == ttok[:4]
                    ):
                        score += 1
                        break
            if score > best_score:
                best_score = score
                best = task
        return best if best_score > 0 else None

    # --- разбор команд ------------------------------------------------------
    def _handle_list(self, t: str, conn: Any) -> Optional[str]:
        list_re = re.compile(
            r"(?:что\s+(?:у\s+меня\s+)?(?:на|по)\s+(?:сегодня|завтра|послезавтра|неделю)|"
            r"что\s+у\s+меня\s+(?:сегодня|завтра)|"
            r"какие\s+(?:у\s+меня\s+)?(?:задачи|дела|планы|напоминания)"
            r"(?:\s+на\s+(?:сегодня|завтра|послезавтра|неделю))?|"
            r"(?:покажи|скажи|назови|перечисли)\s+(?:мои\s+)?(?:задачи|дела|планы|напоминания)|"
            r"(?:список|списочек)\s+(?:дел|задач|напоминаний)|"
            r"мои\s+(?:задачи|дела|планы|напоминания)|"
            r"что\s+у\s+меня\s+(?:в\s+делах|в\s+задачах|в\s+напоминаниях|запланировано)|"
            r"что\s+запланировано|"
            r"что\s+мне\s+делать(?:\s+сегодня|\s+завтра)?|"
            r"какие\s+дела|"
            r"что\s+просрочено)"
        )
        if not list_re.search(t):
            return None
        device_key = self._device_key(conn)
        active = tasks_store.list_tasks(include_done=False, device_mac=device_key or None)
        now_dt = now_msk()
        today = now_dt.date()
        label = "Активных"
        if re.search(r"\bпросрочен\w*", t):
            label = "Просроченных"
            tasks = [
                task for task in active
                if (task.get("due") or task.get("remind_at"))
                and tasks_store.to_msk(task.get("due") or task.get("remind_at")).date() < today
            ]
        elif "послезавтра" in t:
            target = today + timedelta(days=2)
            label = "На послезавтра"
            tasks = [
                task for task in active
                if (task.get("due") or task.get("remind_at"))
                and tasks_store.to_msk(task.get("due") or task.get("remind_at")).date() == target
            ]
        elif re.search(r"\bзавтра\b", t):
            target = today + timedelta(days=1)
            label = "На завтра"
            tasks = [
                task for task in active
                if (task.get("due") or task.get("remind_at"))
                and tasks_store.to_msk(task.get("due") or task.get("remind_at")).date() == target
            ]
        elif re.search(r"\bсегодня\b", t) or "что мне делать" in t:
            label = "На сегодня"
            tasks = [
                task for task in active
                if (task.get("due") or task.get("remind_at"))
                and tasks_store.to_msk(task.get("due") or task.get("remind_at")).date() <= today
            ]
        elif re.search(r"\bнедел\w*", t):
            label = "На неделю"
            end = today + timedelta(days=7)
            tasks = [
                task for task in active
                if (task.get("due") or task.get("remind_at"))
                and today <= tasks_store.to_msk(task.get("due") or task.get("remind_at")).date() < end
            ]
        else:
            tasks = active

        if not tasks:
            if label == "На сегодня":
                return "На сегодня задач нет."
            if label == "На завтра":
                return "На завтра задач нет."
            if label == "На послезавтра":
                return "На послезавтра задач нет."
            if label == "На неделю":
                return "На неделю задач нет."
            if label == "Просроченных":
                return "Просроченных задач нет."
            return "Задач нет."

        shown = tasks[:8]
        parts = []
        for task in shown:
            ts = task.get("remind_at") or task.get("due")
            when = fmt_when_spoken(ts) if ts else ""
            title = str(task.get("title") or "").strip().rstrip(".")
            rep = tasks_store.normalize_repeat(task.get("repeat"))
            part = title
            if when:
                part += f" — {when}"
            if rep:
                part += f", {tasks_store.REPEAT_LABELS.get(rep, rep)}"
            parts.append(part)
        extra = ""
        if len(tasks) > len(shown):
            extra = f" И ещё {len(tasks) - len(shown)}."
        n_tasks = len(tasks)
        if label == "Активных":
            head = f"Активных задач: {n_tasks}"
        elif label == "Просроченных":
            head = f"Просроченных задач: {n_tasks}"
        else:
            head = f"{label} — {n_tasks} {_plural_tasks(n_tasks)}"
        return head + ": " + "; ".join(parts) + "." + extra

    def _handle_done(self, t: str, conn: Any) -> Optional[str]:
        device_key = self._device_key(conn)
        query = None
        explicit = False
        m = re.match(
            r"^(?:я\s+)?(?:отметь|отметить|закрой|закрыть|заверши|завершить|"
            r"выполни|выполнить)\s+(?:задачу\s+|напоминание\s+)?(.*)$",
            t,
        )
        if m:
            explicit = True
            query = m.group(1)
            query = re.sub(
                r"\b(?:как\s+)?(?:выполненн\w*|сделанн\w*|готов\w*)\b",
                " ",
                query,
            ).strip()
        if query is None:
            m = re.match(
                r"^(?:я\s+)?(?:выполнил|выполнила|сделал|сделала|закончил|"
                r"закончила|закрыл|закрыла)\s+(?:задачу\s+|напоминание\s+)?(.+)$",
                t,
            )
            if m:
                query = m.group(1).strip()
                explicit = bool(re.search(r"задач|напомин", t))
        if query is None:
            m = re.search(
                r"\bзадача\s+(.+?)\s+(?:выполнена|сделана|готова)\b", t
            )
            if m:
                query = m.group(1).strip()
                explicit = True
        if query is None:
            return None
        if re.search(r"\bвсе\b", query):
            active = tasks_store.list_tasks(
                include_done=False, device_mac=device_key or None
            )
            if not active:
                return "Активных задач нет."
            for task in active:
                tasks_store.set_done(task["id"], True)
            return f"Отметил выполненными все задачи: {len(active)}."
        task = self._find_task(query, device_key)
        if not task:
            if explicit:
                return "Не нашёл такую задачу."
            return None
        tasks_store.set_done(task["id"], True)
        return f"Отметил задачу «{task['title']}» выполненной."

    def _handle_delete(self, t: str, conn: Any) -> Optional[str]:
        device_key = self._device_key(conn)
        m = re.match(
            r"^(?:удали|удалить|убери|убрать|отмени|отменить|сотри|стереть)\s+"
            r"(?:задачу\s+|напоминание\s+)?(.*)$",
            t,
        )
        if not m:
            return None
        query = m.group(1).strip()
        explicit = bool(re.search(r"задач|напомин", t))
        if re.search(r"\bвсе\s+(?:задачи|дела|напоминания)\b", query):
            count = tasks_store.delete_all()
            if not count:
                return "Задач нет."
            return f"Удалил все задачи: {count}."
        if re.search(r"\bвыполненн|готов\w*|сделанн", query):
            count = tasks_store.delete_done()
            if not count:
                return "Выполненных задач нет."
            return f"Удалил выполненные задачи: {count}."
        task = self._find_task(query, device_key, include_done=True)
        if not task:
            if explicit:
                return "Не нашёл такую задачу."
            return None
        tasks_store.delete_task(task["id"])
        return f"Удалил задачу «{task['title']}»."

    def _handle_reschedule(self, t: str, conn: Any) -> Optional[str]:
        m = re.match(
            r"^(?:перенеси|перенести|передвинь|сдвинь|отложи)\s+"
            r"(?:задачу\s+|напоминание\s+)?(.+)\s+на\s+(.+)$",
            t,
        )
        if not m:
            return None
        query = m.group(1).strip()
        when_text = m.group(2).strip()
        device_key = self._device_key(conn)
        task = self._find_task(query, device_key)
        if not task:
            return "Не нашёл такую задачу."
        dt, has_time, _spans, _ = _parse_when(when_text, now_msk())
        if dt is None:
            return "Не понял, на какое время перенести."
        ts = int(dt.timestamp())
        tasks_store.update_task(
            task["id"], due=ts, remind_at=ts if (has_time or task.get("remind_at")) else None
        )
        return f"Перенёс задачу «{task['title']}» на {fmt_when_spoken(ts)}."

    def _handle_add(self, t: str, conn: Any) -> Optional[str]:
        if not _has_add_intent(t):
            return None
        base = now_msk()
        repeat, repeat_spans = _parse_repeat(t)
        when_dt, has_time, spans, _ = _parse_when(t, base)
        title = _clean_title(t, spans + repeat_spans)
        is_remind = bool(re.search(r"\bнапом(?:н|ин)\w*|\bнапоминани\w*", t))
        if not title:
            if is_remind:
                return "Что именно напомнить?"
            return "Какую задачу записать?"
        # Напоминание с датой, но без времени: не подставляем молча 09:00,
        # сохраняем черновик и спрашиваем время; следующая фраза его уточнит.
        if is_remind and when_dt is not None and not has_time:
            if repeat == "weekdays" and when_dt.weekday() >= 5:
                when_dt = when_dt + timedelta(days=7 - when_dt.weekday())
            self._pending[self._pending_key(conn)] = {
                "title": title,
                "date": when_dt.date().isoformat(),
                "repeat": repeat,
                "created": time.time(),
            }
            return f"Во сколько напомнить: {title}?"
        default_remind = False
        remind_ts = None
        due_ts = None
        if when_dt is not None:
            if repeat == "weekdays" and when_dt.weekday() >= 5:
                when_dt = when_dt + timedelta(days=7 - when_dt.weekday())
            due_ts = int(when_dt.timestamp())
            if is_remind:
                remind_ts = due_ts
        elif is_remind:
            # «Напомни позвонить маме» без времени — через час.
            remind_ts = int((base + timedelta(hours=1)).timestamp())
            due_ts = remind_ts
            default_remind = True
        elif not is_remind:
            due_ts = None

        if not is_remind and has_time and due_ts is not None:
            remind_ts = due_ts

        device_key = self._device_key(conn)
        task = tasks_store.add_task(
            title,
            due=due_ts,
            remind_at=remind_ts,
            device_mac=device_key,
            source="voice",
            repeat=repeat,
        )
        if not task:
            return "Не получилось записать задачу."
        if is_remind and remind_ts:
            if repeat:
                label = tasks_store.REPEAT_LABELS.get(repeat, "регулярно")
                dt_obj = tasks_store.to_msk(remind_ts) or when_dt
                time_part = fmt_time_spoken(dt_obj.hour, dt_obj.minute)
                return f"Хорошо, буду напоминать {label} в {time_part}: {title}."
            if default_remind:
                return f"Хорошо, напомню через час: {title}."
            return f"Напомню {fmt_when_spoken(remind_ts)}: {title}."
        if due_ts:
            return f"Записал задачу: {title}. Срок — {fmt_when_spoken(due_ts)}."
        return f"Записал задачу: {title}."

    # --- LLM fallback -------------------------------------------------------
    async def _llm_parse(
        self, text: str, conn: Any
    ) -> Optional[Dict[str, Any]]:
        if conn is None:
            return None
        llm = getattr(conn, "llm", None)
        if llm is None or not hasattr(llm, "response_no_stream"):
            return None
        now_dt = now_msk()
        weekdays = (
            "понедельник", "вторник", "среда", "четверг",
            "пятница", "суббота", "воскресенье",
        )
        system = (
            "Ты извлекаешь задачу или напоминание из русской фразы. "
            "Верни ТОЛЬКО JSON без пояснений.\n"
            f"Сейчас {now_dt.strftime('%Y-%m-%d %H:%M')} ({weekdays[now_dt.weekday()]}, "
            "Europe/Moscow).\n"
            'Формат: {"action":"add|list|done|delete|none","title":"...",'
            '"due":"YYYY-MM-DDTHH:MM или null","remind_at":"YYYY-MM-DDTHH:MM или null",'
            '"repeat":"daily|weekdays|weekly|monthly|null","query":"..."}\n'
            "due — срок задачи, remind_at — когда напомнить. repeat — если "
            "напоминание повторяется (каждый день / по будням / каждую неделю / "
            "каждый месяц), иначе null. Если время не названо, "
            "для напоминания поставь null. Если это не про задачи — action none."
        )
        try:
            reply = await asyncio.wait_for(
                asyncio.to_thread(
                    llm.response_no_stream,
                    system,
                    user_data=text,
                    max_tokens=220,
                    temperature=0.0,
                ),
                timeout=9.0,
            )
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"tasks LLM fallback failed: {exc!r}")
            return None
        raw = str(reply or "")
        m = re.search(r"\{.*\}", raw, flags=re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    async def _run_llm_action(self, text: str, conn: Any) -> Optional[str]:
        data = await self._llm_parse(text, conn)
        if not data:
            return None
        action = str(data.get("action") or "none").lower()
        if action == "none":
            return None
        device_key = self._device_key(conn)
        if action == "add":
            title = str(data.get("title") or "").strip()
            if not title:
                return None
            due_ts = tasks_store.parse_ts(data.get("due"))
            remind_ts = tasks_store.parse_ts(data.get("remind_at"))
            repeat = tasks_store.normalize_repeat(data.get("repeat"))
            if due_ts is None and remind_ts is not None:
                due_ts = remind_ts
            tasks_store.add_task(
                title,
                due=due_ts,
                remind_at=remind_ts,
                device_mac=device_key,
                source="voice",
                repeat=repeat,
            )
            if remind_ts:
                if repeat:
                    label = tasks_store.REPEAT_LABELS.get(repeat, "регулярно")
                    dt_obj = tasks_store.to_msk(remind_ts)
                    time_part = fmt_time_spoken(dt_obj.hour, dt_obj.minute)
                    return f"Хорошо, буду напоминать {label} в {time_part}: {title}."
                return f"Напомню {fmt_when_spoken(remind_ts)}: {title}."
            if due_ts:
                return f"Записал задачу: {title}. Срок — {fmt_when_spoken(due_ts)}."
            return f"Записал задачу: {title}."
        if action == "list":
            return self._handle_list("список дел", conn)
        if action in ("done", "delete"):
            query = str(data.get("query") or data.get("title") or "").strip()
            task = self._find_task(query, device_key, include_done=(action == "delete"))
            if not task:
                return "Не нашёл такую задачу."
            if action == "done":
                tasks_store.set_done(task["id"], True)
                return f"Отметил задачу «{task['title']}» выполненной."
            tasks_store.delete_task(task["id"])
            return f"Удалил задачу «{task['title']}»."
        return None

    # --- entrypoint ---------------------------------------------------------
    async def handle(self, text: str, conn=None) -> Optional[str]:
        raw = _unwrap_speaker_json(str(text or "")).strip()
        if not raw:
            return None
        t = re.sub(r"\s+", " ", raw.lower()).strip(" ?!.,")
        t = _normalize_asr_task_text(t)

        # 0. Триггер устройства: озвучить наступившие напоминания (устройство
        # в Idle держит WS закрытым и опрашивает /device/tasks само).
        if re.search(
            r"^(?:наступивш\w+\s+напоминани\w*|"
            r"проверь\s+напоминани\w*|"
            r"озвучь\s+напоминани\w*)$",
            t,
        ):
            try:
                from core import tasks_runtime

                claimed = tasks_runtime.claim_due_for_conn(conn)
                return claimed or "Напоминаний нет."
            except Exception as exc:
                logger.bind(tag=TAG).warning(
                    f"tasks claim due failed: {exc!r}"
                )
                return "Напоминаний нет."

        # Черновик напоминания, ждущий времени («Во сколько напомнить?»).
        pending_reply = self._try_resolve_pending(t, conn)
        if pending_reply is not None:
            return pending_reply
        self._clear_pending(conn)

        # 1. Список задач
        reply = self._handle_list(t, conn)
        if reply is not None:
            return reply

        # 2. Отметить выполненной / удалить / перенести
        reply = self._handle_done(t, conn)
        if reply is not None:
            return reply
        reply = self._handle_delete(t, conn)
        if reply is not None:
            return reply
        reply = self._handle_reschedule(t, conn)
        if reply is not None:
            return reply

        # 3. Добавить задачу/напоминание
        if _has_add_intent(t):
            reply = self._handle_add(t, conn)
            if reply is not None:
                return reply

        # 4. Нестандартная фраза с явным намерением — LLM JSON fallback.
        if _looks_task_related(t) and conn is not None:
            try:
                return await self._run_llm_action(raw, conn)
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"tasks LLM action failed: {exc!r}")
        return None
