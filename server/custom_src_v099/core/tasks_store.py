# -*- coding: utf-8 -*-
"""Хранилище задач и напоминаний скилла «Задачи».

Данные лежат в data/tasks.json (docker-volume, переживают пересборку
образа). Запись атомарная: временный файл + os.replace. Токен API
устройства (/device/tasks) хранится в data/tasks_config.json и
генерируется автоматически при первом обращении.

Поля задачи:
  id, title, due, remind_at, done, created_at, updated_at,
  source (voice/web/device), device_mac, announced_at, calendar_event_id

Время внутри — Unix-секунды (UTC). Отображение и разбор дат для голоса —
в часовом поясе Europe/Moscow.
"""
import calendar
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core import site_settings

try:
    from zoneinfo import ZoneInfo

    MSK = ZoneInfo("Europe/Moscow")
except Exception:  # pragma: no cover - tzdata отсутствует
    MSK = timezone(timedelta(hours=3))

TASKS_FILENAME = "tasks.json"
CONFIG_FILENAME = "tasks_config.json"
_lock = threading.RLock()

_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def now_ts() -> float:
    return time.time()


def now_msk() -> datetime:
    return datetime.now(MSK)


def to_msk(ts: Any) -> Optional[datetime]:
    try:
        val = float(ts)
    except (TypeError, ValueError):
        return None
    if val != val or val <= 0:
        return None
    # Различаем секунды и миллисекунды.
    if val > 1e12:
        val /= 1000.0
    return datetime.fromtimestamp(val, MSK)


_UNIT_WORDS = (
    "ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь",
    "восемь", "девять", "десять", "одиннадцать", "двенадцать",
    "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать",
    "семнадцать", "восемнадцать", "девятнадцать",
)
_TENS_WORDS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят")

REPEATS = ("daily", "weekdays", "weekly", "monthly")
REPEAT_LABELS = {
    "daily": "каждый день",
    "weekdays": "по будням",
    "weekly": "каждую неделю",
    "monthly": "каждый месяц",
}


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def _num_words(n: int, feminine: bool = False) -> str:
    n = int(n)
    if n < 0:
        n = 0
    if n < 20:
        word = _UNIT_WORDS[n]
        if feminine and word == "один":
            return "одна"
        if feminine and word == "два":
            return "две"
        return word
    if n < 60:
        tens, ones = divmod(n, 10)
        head = _TENS_WORDS[tens]
        if ones == 0:
            return head
        tail = _UNIT_WORDS[ones]
        if feminine and tail == "один":
            tail = "одна"
        elif feminine and tail == "два":
            tail = "две"
        return f"{head} {tail}"
    return str(n)


def fmt_time_spoken(hour: int, minute: int) -> str:
    """Время словами для TTS: 23:04 → «двадцать три часа четыре минуты»."""
    hh = int(hour) % 24
    mm = int(minute) % 60
    head = f"{_num_words(hh)} {_plural(hh, 'час', 'часа', 'часов')}"
    if mm == 0:
        return f"{head} ровно"
    tail = f"{_num_words(mm, feminine=True)} {_plural(mm, 'минута', 'минуты', 'минут')}"
    return f"{head} {tail}"


def fmt_when(ts: Any, now: Any = None) -> str:
    """Человеческое описание момента: «завтра в 09:00», «22 декабря в 18:00»."""
    dt = to_msk(ts)
    if dt is None:
        return ""
    now_dt = to_msk(now if now is not None else time.time()) or now_msk()
    d = dt.date()
    today = now_dt.date()
    delta_days = (d - today).days
    hm = dt.strftime("%H:%M")
    if delta_days == 0:
        return f"сегодня в {hm}"
    if delta_days == 1:
        return f"завтра в {hm}"
    if delta_days == -1:
        return f"вчера в {hm}"
    base = f"{d.day} {_MONTHS_GEN[d.month - 1]}"
    if d.year != today.year:
        base += f" {d.year}"
    return f"{base} в {hm}"


def fmt_when_spoken(ts: Any, now: Any = None) -> str:
    """Как fmt_when, но время словами — TTS не давится «23:04»."""
    dt = to_msk(ts)
    if dt is None:
        return ""
    now_dt = to_msk(now if now is not None else time.time()) or now_msk()
    d = dt.date()
    today = now_dt.date()
    delta_days = (d - today).days
    hm = fmt_time_spoken(dt.hour, dt.minute)
    if delta_days == 0:
        return f"сегодня в {hm}"
    if delta_days == 1:
        return f"завтра в {hm}"
    if delta_days == -1:
        return f"вчера в {hm}"
    base = f"{d.day} {_MONTHS_GEN[d.month - 1]}"
    if d.year != today.year:
        base += f" {d.year}"
    return f"{base} в {hm}"


def normalize_repeat(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw or raw in ("none", "no", "нет", "0", "false", "off"):
        return ""
    if raw in REPEATS:
        return raw
    if raw in ("day", "everyday", "every_day", "daily", "ежедневно", "каждый день"):
        return "daily"
    if raw in ("weekdays", "workdays", "будни", "по будням", "рабочие дни"):
        return "weekdays"
    if raw in ("week", "weekly", "каждую неделю", "еженедельно"):
        return "weekly"
    if raw in ("month", "monthly", "каждый месяц", "ежемесячно"):
        return "monthly"
    return ""


def next_repeat_ts(ts: Any, repeat: Any, after: Any = None) -> Optional[int]:
    """Следующий момент повторяющегося напоминания строго позже `after`."""
    rep = normalize_repeat(repeat)
    base = to_msk(ts)
    if not rep or base is None:
        return None
    after_dt = to_msk(after if after is not None else time.time()) or now_msk()
    cur = base
    for _ in range(10000):
        if rep == "daily":
            cur = cur + timedelta(days=1)
        elif rep == "weekdays":
            cur = cur + timedelta(days=1)
            while cur.weekday() >= 5:
                cur = cur + timedelta(days=1)
        elif rep == "weekly":
            cur = cur + timedelta(days=7)
        elif rep == "monthly":
            year = cur.year + (1 if cur.month == 12 else 0)
            month = 1 if cur.month == 12 else cur.month + 1
            day = min(cur.day, calendar.monthrange(year, month)[1])
            cur = cur.replace(year=year, month=month, day=day)
        else:
            return None
        if cur > after_dt:
            return int(cur.timestamp())
    return None


def normalize_device_key(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return site_settings.normalize_any_key(raw)
    except Exception:
        return raw.lower()


def _data_dir() -> str:
    path = site_settings.get_data_dir()
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def tasks_path() -> str:
    return os.path.join(_data_dir(), TASKS_FILENAME)


def config_path() -> str:
    return os.path.join(_data_dir(), CONFIG_FILENAME)


# ---------------------------------------------------------------------------
# tasks.json
# ---------------------------------------------------------------------------

def _normalize_ts(value: Any) -> Optional[int]:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    if val != val:
        return None
    if val > 1e12:
        val /= 1000.0
    if val <= 0:
        return None
    return int(val)


def _normalize_task(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    created = _normalize_ts(raw.get("created_at"))
    if created is None:
        created = int(time.time())
    return {
        "id": str(raw.get("id") or ("t" + secrets.token_hex(6))),
        "title": title[:500],
        "due": _normalize_ts(raw.get("due")),
        "remind_at": _normalize_ts(raw.get("remind_at")),
        "done": bool(raw.get("done", False)),
        "created_at": created,
        "updated_at": _normalize_ts(raw.get("updated_at")) or created,
        "source": str(raw.get("source") or "web")[:16],
        "device_mac": normalize_device_key(raw.get("device_mac")),
        "repeat": normalize_repeat(raw.get("repeat")),
        "announced_at": _normalize_ts(raw.get("announced_at")),
        "calendar_event_id": (
            str(raw.get("calendar_event_id"))
            if raw.get("calendar_event_id")
            else None
        ),
    }


def _read_tasks() -> List[Dict[str, Any]]:
    path = tasks_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return []
    raw_list = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(raw_list, list):
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for item in raw_list:
        task = _normalize_task(item)
        if not task:
            continue
        tid = task["id"]
        if tid in seen:
            tid = "t" + secrets.token_hex(6)
            task["id"] = tid
        seen.add(tid)
        out.append(task)
    return out


def _write_tasks(tasks: List[Dict[str, Any]]) -> None:
    path = tasks_path()
    tmp = path + ".tmp"
    payload = {"version": 1, "tasks": tasks}
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except Exception:
            pass
    os.replace(tmp, path)


def _sort_tasks(tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def key(task: Dict[str, Any]):
        due = task.get("remind_at") or task.get("due") or 10**18
        return (1 if task.get("done") else 0, due, task.get("created_at") or 0)

    return sorted(tasks, key=key)


def list_tasks(
    include_done: bool = True, device_mac: Optional[str] = None
) -> List[Dict[str, Any]]:
    with _lock:
        tasks = _read_tasks()
        if not include_done:
            tasks = [t for t in tasks if not t["done"]]
        if device_mac is not None:
            key = normalize_device_key(device_mac)
            tasks = [
                t for t in tasks if not t["device_mac"] or t["device_mac"] == key
            ]
        return [dict(t) for t in _sort_tasks(tasks)]


def get_task(task_id: Any) -> Optional[Dict[str, Any]]:
    tid = str(task_id or "").strip()
    if not tid:
        return None
    with _lock:
        for task in _read_tasks():
            if task["id"] == tid:
                return dict(task)
    return None


def add_task(
    title: Any,
    due: Any = None,
    remind_at: Any = None,
    device_mac: Any = "",
    source: str = "web",
    calendar_event_id: Any = None,
    repeat: Any = "",
) -> Optional[Dict[str, Any]]:
    title = str(title or "").strip()
    if not title:
        return None
    ts = int(time.time())
    task = {
        "id": "t" + secrets.token_hex(6),
        "title": title[:500],
        "due": _normalize_ts(due),
        "remind_at": _normalize_ts(remind_at),
        "done": False,
        "created_at": ts,
        "updated_at": ts,
        "source": str(source or "web")[:16],
        "device_mac": normalize_device_key(device_mac),
        "repeat": normalize_repeat(repeat),
        "announced_at": None,
        "calendar_event_id": (
            str(calendar_event_id) if calendar_event_id else None
        ),
    }
    with _lock:
        tasks = _read_tasks()
        tasks.append(task)
        _write_tasks(tasks)
    return dict(task)


def update_task(task_id: Any, **fields: Any) -> Optional[Dict[str, Any]]:
    tid = str(task_id or "").strip()
    if not tid:
        return None
    allowed = {
        "title", "due", "remind_at", "done", "device_mac", "calendar_event_id",
        "repeat",
    }
    with _lock:
        tasks = _read_tasks()
        updated = None
        for task in tasks:
            if task["id"] != tid:
                continue
            old_remind = task.get("remind_at")
            old_done = task.get("done")
            if "title" in fields:
                title = str(fields.get("title") or "").strip()
                if title:
                    task["title"] = title[:500]
            if "due" in fields:
                task["due"] = _normalize_ts(fields.get("due"))
            if "remind_at" in fields:
                task["remind_at"] = _normalize_ts(fields.get("remind_at"))
            if "device_mac" in fields:
                task["device_mac"] = normalize_device_key(fields.get("device_mac"))
            if "calendar_event_id" in fields:
                val = fields.get("calendar_event_id")
                task["calendar_event_id"] = str(val) if val else None
            if "repeat" in fields:
                task["repeat"] = normalize_repeat(fields.get("repeat"))
            if "done" in fields:
                task["done"] = bool(fields.get("done"))
            if (
                task.get("remind_at") != old_remind
                or (old_done and not task.get("done"))
            ):
                task["announced_at"] = None
            task["updated_at"] = int(time.time())
            updated = dict(task)
            break
        if updated is not None:
            _write_tasks(tasks)
        return updated


def set_done(task_id: Any, done: bool = True) -> Optional[Dict[str, Any]]:
    return update_task(task_id, done=bool(done))


def delete_task(task_id: Any) -> bool:
    tid = str(task_id or "").strip()
    if not tid:
        return False
    with _lock:
        tasks = _read_tasks()
        kept = [t for t in tasks if t["id"] != tid]
        if len(kept) == len(tasks):
            return False
        _write_tasks(kept)
        return True


def delete_done() -> int:
    with _lock:
        tasks = _read_tasks()
        kept = [t for t in tasks if not t.get("done")]
        removed = len(tasks) - len(kept)
        if removed:
            _write_tasks(kept)
        return removed


def delete_all() -> int:
    with _lock:
        tasks = _read_tasks()
        if tasks:
            _write_tasks([])
        return len(tasks)


# ---------------------------------------------------------------------------
# Напоминания
# ---------------------------------------------------------------------------

def due_reminders(now: Any = None) -> List[Dict[str, Any]]:
    """Активные задачи с наступившим и ещё не объявленным напоминанием."""
    now_val = float(now if now is not None else time.time())
    with _lock:
        out = []
        for task in _read_tasks():
            remind = task.get("remind_at")
            if task["done"] or remind is None:
                continue
            if task.get("announced_at") is not None:
                continue
            if remind <= now_val:
                out.append(dict(task))
        out.sort(key=lambda t: t.get("remind_at") or 0)
        return out


def pending_for_device(
    device_key: Any, now: Any = None
) -> List[Dict[str, Any]]:
    """Просроченные напоминания для устройства (свои + общие)."""
    key = normalize_device_key(device_key)
    now_val = float(now if now is not None else time.time())
    with _lock:
        out = []
        for task in _read_tasks():
            remind = task.get("remind_at")
            if task["done"] or remind is None or remind > now_val:
                continue
            if task.get("announced_at") is not None:
                continue
            owner = task.get("device_mac") or ""
            if owner and key and owner != key:
                continue
            if owner and not key:
                continue
            out.append(dict(task))
        out.sort(key=lambda t: t.get("remind_at") or 0)
        return out


def claim_reminder(task_id: Any, now: Any = None) -> bool:
    """Атомарно занять напоминание, чтобы не объявить его дважды."""
    tid = str(task_id or "").strip()
    now_val = float(now if now is not None else time.time())
    with _lock:
        tasks = _read_tasks()
        for task in tasks:
            if task["id"] != tid:
                continue
            if (
                task["done"]
                or task.get("remind_at") is None
                or task.get("announced_at") is not None
                or task["remind_at"] > now_val
            ):
                return False
            repeat = normalize_repeat(task.get("repeat"))
            if repeat:
                old_remind = task.get("remind_at")
                nxt = next_repeat_ts(old_remind, repeat, after=now_val)
                if nxt is None:
                    return False
                task["remind_at"] = nxt
                if task.get("due") is not None:
                    task["due"] = nxt
                task["announced_at"] = None
            else:
                task["announced_at"] = int(now_val)
            task["updated_at"] = int(time.time())
            _write_tasks(tasks)
            return True
    return False


def release_reminder(task_id: Any) -> None:
    tid = str(task_id or "").strip()
    if not tid:
        return
    with _lock:
        tasks = _read_tasks()
        changed = False
        for task in tasks:
            if task["id"] == tid and task.get("announced_at") is not None:
                task["announced_at"] = None
                task["updated_at"] = int(time.time())
                changed = True
                break
        if changed:
            _write_tasks(tasks)


def mark_announced(task_id: Any, ts: Any = None) -> Optional[Dict[str, Any]]:
    val = int(ts if ts is not None else time.time())
    with _lock:
        tasks = _read_tasks()
        updated = None
        for task in tasks:
            if task["id"] != str(task_id or ""):
                continue
            task["announced_at"] = val
            task["updated_at"] = int(time.time())
            updated = dict(task)
            break
        if updated is not None:
            _write_tasks(tasks)
        return updated


# ---------------------------------------------------------------------------
# API-время
# ---------------------------------------------------------------------------

def parse_ts(value: Any) -> Optional[int]:
    """Принимает epoch (сек/мс), ISO-строку или YYYY-MM-DD (→ 09:00 МСК)."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _normalize_ts(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return _normalize_ts(float(text))
    except ValueError:
        pass
    iso = text
    if iso.endswith("Z"):
        iso = iso[:-1] + "+00:00"
    try:
        if len(iso) == 10 and iso[4] == "-" and iso[7] == "-":
            dt = datetime.strptime(iso, "%Y-%m-%d")
            dt = dt.replace(hour=9, minute=0, second=0, tzinfo=MSK)
        else:
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=MSK)
        return int(dt.timestamp())
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Токены API устройства
# ---------------------------------------------------------------------------

def _read_config() -> Dict[str, Any]:
    path = config_path()
    raw: Any = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    devices = raw.get("devices")
    if not isinstance(devices, dict):
        devices = {}
    return {
        "version": 1,
        "default_token": str(raw.get("default_token") or "").strip(),
        "devices": devices,
    }


def _write_config(cfg: Dict[str, Any]) -> None:
    path = config_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except Exception:
            pass
    os.replace(tmp, path)


def get_default_token() -> str:
    with _lock:
        cfg = _read_config()
        token = cfg.get("default_token") or ""
        if not token:
            token = secrets.token_hex(16)
            cfg["default_token"] = token
            _write_config(cfg)
        return token


def rotate_default_token() -> str:
    with _lock:
        cfg = _read_config()
        cfg["default_token"] = secrets.token_hex(16)
        _write_config(cfg)
        return cfg["default_token"]


def get_token_for_device(device_key: Any = None) -> str:
    key = normalize_device_key(device_key)
    with _lock:
        cfg = _read_config()
        if key:
            entry = cfg.get("devices", {}).get(key)
            if isinstance(entry, dict) and entry.get("token"):
                return str(entry["token"])
        if not cfg.get("default_token"):
            cfg["default_token"] = secrets.token_hex(16)
            _write_config(cfg)
        return str(cfg["default_token"])


def verify_device_token(token: Any, device_key: Any = None) -> bool:
    given = str(token or "").strip()
    if not given:
        return False
    expected = get_token_for_device(device_key)
    if not expected:
        return False
    return hmac.compare_digest(given, expected)
