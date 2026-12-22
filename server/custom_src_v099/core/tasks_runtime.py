# -*- coding: utf-8 -*-
"""Доставка напоминаний скилла «Задачи» на активные WS-коннекты.

Реестр коннектов заполняется из ConnectionHandler.handle_connection
(register_connection) и чистится в close() (unregister_connection).
Фоновый планировщик опрашивает tasks_store.due_reminders() раз в 15 с:
онлайн-устройству реплика кладётся прямо в TTS-очередь коннекта,
офлайн-задача остаётся необъявленной и повторно отдаётся при следующем
подключении (on_listen_start → deliver_pending_for_conn).
"""
import asyncio
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from config.logger import setup_logging
from core import tasks_store
from core.providers.tts.dto.dto import ContentType, SentenceType, TTSMessageDTO
from core.utils.dialogue import Message

TAG = __name__
logger = setup_logging()

_lock = threading.RLock()
_connections: Dict[int, Dict[str, Any]] = {}
_scheduler_task: Optional[asyncio.Task] = None
_poll_seconds = 15.0


def connection_key(conn: Any) -> str:
    if conn is None:
        return ""
    return tasks_store.normalize_device_key(getattr(conn, "device_id", None))


def register_connection(conn: Any) -> None:
    if conn is None:
        return
    try:
        with _lock:
            _connections[id(conn)] = {"conn": conn, "at": time.time()}
    except Exception:
        pass


def unregister_connection(conn: Any) -> None:
    if conn is None:
        return
    try:
        with _lock:
            _connections.pop(id(conn), None)
    except Exception:
        pass


def _active_entries() -> List[Dict[str, Any]]:
    with _lock:
        return list(_connections.values())


def find_connections(device_key: str) -> List[Any]:
    key = tasks_store.normalize_device_key(device_key)
    out = []
    for entry in _active_entries():
        conn = entry.get("conn")
        if conn is None:
            continue
        if getattr(conn, "stop_event", None) is not None and conn.stop_event.is_set():
            continue
        if not key or connection_key(conn) == key:
            out.append(conn)
    # Свежие коннекты — в конце (предпочитаем последний активный).
    return out


def _music_playing() -> bool:
    try:
        from core.fast_skills_bridge import any_music_skill_playing

        return bool(any_music_skill_playing())
    except Exception:
        return False


def format_reminder(task: Dict[str, Any]) -> str:
    title = str(task.get("title") or "").strip().rstrip(".!")
    if not title:
        title = "задача"
    phrase = f"Напоминаю: {title}."
    due = task.get("due")
    remind = task.get("remind_at")
    if due and (not remind or abs(int(due) - int(remind)) > 60):
        when = tasks_store.fmt_when_spoken(due)
        if when:
            phrase += f" Срок — {when}."
    return phrase


async def _start_and_enqueue_tts(conn: Any, phrase: str, sentence_id: str) -> None:
    """Отправить устройству tts start и положить реплику в TTS-очередь.

    Устройство принимает аудио только в состоянии Speaking, а его переводит
    именно сообщение {"type":"tts","state":"start"}. Без него серверный
    push-напоминание генерировалось, но на устройстве (Idle) молчало.
    """
    try:
        stop_ev = getattr(conn, "stop_event", None)
        if stop_ev is not None and stop_ev.is_set():
            return
        t = getattr(conn, "tts", None)
        if t is None:
            return
        from core.handle.sendAudioHandle import send_tts_message

        await send_tts_message(conn, "start")
        conn.client_is_speaking = True
        t.store_tts_text(sentence_id, phrase)
        t.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.FIRST,
                content_type=ContentType.ACTION,
            )
        )
        t.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.MIDDLE,
                content_type=ContentType.TEXT,
                content_detail=phrase,
            )
        )
        t.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )
        logger.bind(tag=TAG).info(
            f"reminder queued for {connection_key(conn) or '?'}: {phrase[:80]}"
        )
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"reminder enqueue failed: {exc!r}")


def _enqueue_tts(conn: Any, phrase: str) -> bool:
    """Кладёт реплику в TTS-очередь коннекта (в его event loop)."""
    if conn is None:
        return False
    tts = getattr(conn, "tts", None)
    if tts is None:
        return False
    loop = getattr(conn, "loop", None)
    if loop is None or loop.is_closed() or not loop.is_running():
        return False
    stop_event = getattr(conn, "stop_event", None)
    if stop_event is not None and stop_event.is_set():
        return False

    def _do_enqueue() -> None:
        try:
            stop_ev = getattr(conn, "stop_event", None)
            if stop_ev is not None and stop_ev.is_set():
                return
            if getattr(conn, "tts", None) is None:
                return
            sentence_id = str(uuid.uuid4().hex)
            conn.sentence_id = sentence_id
            conn.client_abort = False
            try:
                conn.dialogue.put(Message(role="assistant", content=phrase))
            except Exception:
                pass
            loop.create_task(_start_and_enqueue_tts(conn, phrase, sentence_id))
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"reminder enqueue failed: {exc!r}")

    try:
        loop.call_soon_threadsafe(_do_enqueue)
        return True
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"reminder schedule failed: {exc!r}")
        return False


def _deliver_task(task: Dict[str, Any], conn: Any) -> bool:
    now = time.time()
    if not tasks_store.claim_reminder(task.get("id"), now):
        return False
    if not _enqueue_tts(conn, format_reminder(task)):
        tasks_store.release_reminder(task.get("id"))
        return False
    return True


async def deliver_pending_for_conn(conn: Any) -> int:
    """Объявить просроченные напоминания при подключении устройства."""
    key = connection_key(conn)
    tasks = tasks_store.pending_for_device(key)
    if not tasks:
        return 0
    if _music_playing():
        return 0
    delivered = 0
    for task in tasks:
        stop_event = getattr(conn, "stop_event", None)
        if stop_event is not None and stop_event.is_set():
            break
        if _music_playing():
            break
        if _deliver_task(task, conn):
            delivered += 1
            await asyncio.sleep(1.0)
    return delivered


def claim_due_for_conn(conn: Any) -> Optional[str]:
    """Забрать просроченные напоминания и вернуть текст для озвучки.

    Вызывается скиллом «Задачи» по фразе «наступившие напоминания»: устройство
    в Idle отключает WS (планировщик доставить не может), поэтому оно само
    опрашивает /device/tasks и открывает сессию фразой-триггером. Задача
    занимается атомарно (claim_reminder), чтобы не объявить её дважды.
    """
    if conn is None:
        return None
    key = connection_key(conn)
    tasks = tasks_store.pending_for_device(key)
    if not tasks:
        return None
    phrases: List[str] = []
    now = time.time()
    for task in tasks:
        if tasks_store.claim_reminder(task.get("id"), now):
            phrases.append(format_reminder(task))
    if not phrases:
        return None
    logger.bind(tag=TAG).info(
        f"reminder claimed by device {key or '?'}: {len(phrases)} task(s)"
    )
    return " ".join(phrases)


async def on_listen_start(conn: Any) -> None:
    """Хук listen/start: короткая задержка и повтор офлайн-напоминаний."""
    if conn is None:
        return
    if getattr(conn, "_tasks_pending_running", False):
        return
    conn._tasks_pending_running = True
    try:
        await asyncio.sleep(1.2)
        stop_event = getattr(conn, "stop_event", None)
        if stop_event is not None and stop_event.is_set():
            return
        await deliver_pending_for_conn(conn)
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"pending reminders failed: {exc!r}")
    finally:
        try:
            conn._tasks_pending_running = False
        except Exception:
            pass


async def tick_reminders() -> int:
    """Один проход планировщика: доставить наступившие напоминания онлайн."""
    tasks = tasks_store.due_reminders()
    if not tasks:
        return 0
    if _music_playing():
        return 0
    delivered = 0
    for task in tasks:
        owner = str(task.get("device_mac") or "")
        conns = find_connections(owner)
        if not conns:
            continue
        # Предпочитаем коннект, у которого уже готов TTS.
        ready = [c for c in conns if getattr(c, "tts", None) is not None]
        if not ready:
            continue
        if _deliver_task(task, ready[-1]):
            delivered += 1
    return delivered


async def reminder_loop() -> None:
    logger.bind(tag=TAG).info(
        f"Tasks reminder scheduler started (poll {int(_poll_seconds)}s)"
    )
    while True:
        try:
            await tick_reminders()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"reminder tick failed: {exc!r}")
        await asyncio.sleep(_poll_seconds)


def start_reminder_scheduler() -> None:
    """Запустить фоновый планировщик в текущем event loop (идемпотентно)."""
    global _scheduler_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _scheduler_task is not None and not _scheduler_task.done():
        return
    _scheduler_task = loop.create_task(reminder_loop())
