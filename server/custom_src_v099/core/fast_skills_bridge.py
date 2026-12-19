# Мост быстрых голосовых скиллов: инстансы скиллов, роутинг до LLM,
# хук в ConnectionHandler.chat (см. patch_connection.py). В образ раскладывается
# как core/fast_skills_bridge.py; скиллы импортируют синглтоны отсюда лениво.
import re
import json
import asyncio
import uuid
import concurrent.futures
from typing import Optional
from config.logger import setup_logging
from core.providers.tts.dto.dto import ContentType, SentenceType, TTSMessageDTO
from core.utils.dialogue import Message
from core.providers.tools.device_mcp.mcp_handler import call_mcp_tool
from core.skills.radio import RadioSkill
from core.skills.music import MusicSkill
from core.skills.wave import WaveSkill
from core.skills.story import StorySkill
from core.skills.weather import WeatherSkill
from core.skills.news import NewsSkill, read_news_config, resolve_default_source

TAG = __name__
logger = setup_logging()

radio_skill = RadioSkill()
music_skill = MusicSkill()
wave_skill = WaveSkill()
story_skill = StorySkill()
weather_skill = WeatherSkill()
# Источник по умолчанию: data/news_sources.json (админка) > news.default_source
# из .config.yaml > «риа». Оверлей каталога грузится один раз при импорте
# core.skills.news (см. load_overlay в news.py).
_news_config = read_news_config()
news_skill = NewsSkill(
    default_source_key=resolve_default_source(_news_config.get("default_source"))
)

# Прощание — только как финальная реплика короткого ответа: «пока» бывает
# союзом («Пока идёт дождь, ...») в любом длинном ответе LLM, и прежний
# поиск по всему тексту закрывал сессию посреди разговора.
_FAREWELL_RE = re.compile(
    r"\b(?:до скорого|до встречи|хорошего дня|всего доброго|пока|до свидания)\b"
    r"[\s!.,…]*$",
    re.IGNORECASE,
)
_FAREWELL_MAX_LEN = 120

_WORDS_TO_NUM = {
    "ноль": 0, "нуль": 0,
    "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
    "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
    "девятнадцать": 19, "двадцать": 20, "тридцать": 30, "сорок": 40,
    "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80,
    "девяносто": 90, "сто": 100,
}


def _is_farewell(reply: str, custom_phrase: Optional[str] = None) -> bool:
    text = (reply or "").strip()
    if not text or len(text) > _FAREWELL_MAX_LEN:
        return False
    if _FAREWELL_RE.search(text):
        return True
    phrase = (custom_phrase or "").strip()
    if phrase:
        norm_text = re.sub(r"\s+", " ", text.lower()).strip(" !.,…")
        norm_phrase = re.sub(r"\s+", " ", phrase.lower()).strip(" !.,…")
        if norm_phrase and len(norm_text) <= max(_FAREWELL_MAX_LEN, len(norm_phrase) + 40):
            if norm_text.endswith(norm_phrase) or norm_phrase in norm_text:
                return True
    return False


def _parse_volume_command(text: str, current_vol: int) -> Optional[int]:
    t = re.sub(r"\s+", " ", (text or "").lower().strip())
    if "громкость" not in t and "громче" not in t and "тише" not in t:
        return None

    m_digits = re.search(r"\b(\d{1,3})\b", t)
    if m_digits:
        return max(0, min(100, int(m_digits.group(1))))

    total = 0
    found_word = False
    for tok in re.findall(r"[а-яё]+", t):
        if tok in _WORDS_TO_NUM:
            total += _WORDS_TO_NUM[tok]
            found_word = True
    if found_word:
        return max(0, min(100, total))

    if "громче" in t:
        return max(0, min(100, current_vol + 20))
    if "тише" in t:
        return max(0, min(100, current_vol - 20))
    return None


async def _apply_volume(vol: int, conn=None) -> str:
    # set_volume меняет громкость и у уже играющего потока (перезапуск
    # ffmpeg с новой громкостью), а не только поле volume на будущее.
    for skill in (music_skill, radio_skill, wave_skill):
        setter = getattr(skill, "set_volume", None)
        if setter is None:
            skill.volume = vol
            continue
        try:
            await setter(vol, conn=conn)
        except Exception as exc:
            logger.bind(tag=TAG).warning(
                f"{skill.__class__.__name__}.set_volume error: {repr(exc)}"
            )

    mcp_client = getattr(conn, "mcp_client", None) if conn is not None else None
    if conn is not None and mcp_client is not None:
        tool_name = None
        for cand in ("self.audio_speaker.set_volume", "self_audio_speaker_set_volume"):
            if hasattr(mcp_client, "has_tool") and mcp_client.has_tool(cand):
                tool_name = cand
                break
        if tool_name:
            try:
                res = await call_mcp_tool(
                    conn,
                    mcp_client,
                    tool_name,
                    json.dumps({"volume": vol}),
                    timeout=5,
                )
                logger.bind(tag=TAG).info(
                    f"MCP {tool_name}({vol}) -> {str(res)[:120]}"
                )
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"MCP set_volume error: {repr(exc)}")
        else:
            logger.bind(tag=TAG).warning(
                f"MCP set_volume tool not found (ready={getattr(mcp_client, 'ready', None)}, tools={list(getattr(mcp_client, 'tools', {}).keys())})"
            )

    return f"Громкость установлена на {vol} процентов."


async def route_fast_skills(text: str, conn=None) -> Optional[str]:
    if not text or not text.strip():
        return None

    target_vol = _parse_volume_command(text, music_skill.volume)
    if target_vol is not None:
        return await _apply_volume(target_vol, conn=conn)

    # Универсальная команда «Стоп»/«Пауза» (кнопка устройства или голос):
    # гасит любой играющий музыкальный скилл, даже если фраза без названия
    # («стоп» вместо «стоп волна»/«стоп музыка»).
    t_stop = re.sub(r"\s+", " ", (text or "").lower().strip())
    if any_music_skill_playing() and re.search(
        r"\b(стоп|пауза|паузу|останови|остановись|выключи|прекрати|хватит|замолчи)\b",
        t_stop,
    ):
        stopped = False
        for skill in (radio_skill, wave_skill, music_skill, story_skill):
            if not getattr(skill, "playing", False):
                continue
            try:
                await skill.stop_stream()
                stopped = True
            except Exception as exc:
                logger.bind(tag=TAG).warning(
                    f"stop {skill.__class__.__name__} failed: {repr(exc)}"
                )
        # Сбрасываем флаг воспроизведения до ответа, чтобы device снова
        # слушал обычные команды (listen start больше не подавляется).
        if conn is not None:
            conn.music_skill_playing = False
            conn.music_tts_pending = False
        if stopped:
            return "Останавливаю."

    # wave_skill goes before music_skill: its generic query extraction
    # ("включи X") would otherwise claim "включи мою волну" as a track name.
    # story_skill also goes first: "расскажи историю про X" must not fall to
    # music's generic query or to the LLM.
    for skill in (radio_skill, wave_skill, story_skill, music_skill, weather_skill, news_skill):
        try:
            reply = await skill.handle(text, conn=conn)
            if reply is not None:
                # Playing skills must keep the device in Speaking: swallow
                # the intro TTS stop and suppress device-initiated listen.
                # "playing" guards stop-commands (reply must listen normally).
                if (
                    skill.__class__.__name__
                    in ("MusicSkill", "RadioSkill", "WaveSkill", "StorySkill")
                    and conn is not None
                    and getattr(skill, "playing", False)
                ):
                    conn.music_skill_playing = True
                    conn.music_tts_pending = True
                return reply
        except TypeError:
            try:
                reply = await skill.handle(text)
                if reply is not None:
                    if (
                        skill.__class__.__name__
                        in ("MusicSkill", "RadioSkill", "WaveSkill", "StorySkill")
                        and conn is not None
                        and getattr(skill, "playing", False)
                    ):
                        conn.music_skill_playing = True
                        conn.music_tts_pending = True
                    return reply
            except Exception as exc:
                logger.bind(tag=TAG).warning(
                    f"Skill {skill.__class__.__name__} error: {repr(exc)}"
                )
        except Exception as exc:
            logger.bind(tag=TAG).warning(
                f"Skill {skill.__class__.__name__} error: {repr(exc)}"
            )
    return None


def any_music_skill_playing() -> bool:
    """Глобальная проверка: любой музыкальный скилл (синглтон) играет.

    Per-conn флаг music_skill_playing не покрывает случай, когда устройство
    открывает новую WS-сессию (кнопка) — на новом коннекте флаг False, а
    синглтон всё ещё playing=True. Guard в listenMessageHandler использует
    эту функцию вместо per-conn флага.
    """
    return any(
        getattr(s, "playing", False)
        for s in (music_skill, radio_skill, wave_skill, story_skill)
    )


async def try_handle_fast_skill(conn, query: str) -> bool:
    """Быстрые скиллы для вызова НЕПОСРЕДСТВЕННО из event loop (listen/detect).

    Из loop нельзя звать try_handle_fast_skill_sync: future.result() блокирует
    сам loop, и поставленная на него же корутина не получает управления —
    детерминированный таймаут на каждое сообщение (deadlock).
    """
    if not query or not isinstance(query, str) or not query.strip():
        return False
    try:
        # wait_for сам отменяет корутину по таймауту.
        reply = await asyncio.wait_for(
            route_fast_skills(query, conn=conn), timeout=15.0
        )
    except asyncio.TimeoutError:
        logger.bind(tag=TAG).warning("route_fast_skills timeout 15s — задача отменена")
        return False
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"route_fast_skills failed: {repr(exc)}")
        return False

    if not reply:
        return False
    _deliver_reply(conn, query, reply)
    return True


def try_handle_fast_skill_sync(conn, query: str) -> bool:
    """Вызывает быстрые скиллы из потока ConnectionHandler.chat и отправляет ответ в TTS."""
    if not query or not isinstance(query, str) or not query.strip():
        return False
    if not getattr(conn, "loop", None) or conn.loop.is_closed():
        return False

    try:
        future = asyncio.run_coroutine_threadsafe(
            try_handle_fast_skill(conn, query), conn.loop
        )
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"route_fast_skills submit failed: {repr(exc)}")
        return False
    try:
        # Внешний таймаут больше внутреннего 15s, чтобы wait_for внутри
        # успел отменить корутину раньше, чем мы бросим future.cancel().
        return bool(future.result(timeout=17.0))
    except concurrent.futures.TimeoutError:
        future.cancel()
        logger.bind(tag=TAG).warning("try_handle_fast_skill_sync timeout 17s — задача отменена")
        return False
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"route_fast_skills failed: {repr(exc)}")
        return False


def _deliver_reply(conn, query: str, reply: str) -> None:
    """Реплика скилла в историю диалога и в TTS-очередь (без LLM)."""
    if _is_farewell(reply):
        conn.close_after_chat = True

    sentence_id = getattr(conn, "sentence_id", None) or str(uuid.uuid4().hex)
    conn.sentence_id = sentence_id
    # Хук в chat() срабатывает до обычного dialogue.put(role="user") (connection.py),
    # поэтому фиксируем реплику пользователя здесь, иначе в истории LLM останутся
    # подряд идущие assistant-сообщения (ломает строгих провайдеров и контекст).
    conn.dialogue.put(Message(role="user", content=query))
    conn.dialogue.put(Message(role="assistant", content=reply))
    conn.tts.store_tts_text(sentence_id, reply)
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sentence_id,
            sentence_type=SentenceType.FIRST,
            content_type=ContentType.ACTION,
        )
    )
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sentence_id,
            sentence_type=SentenceType.MIDDLE,
            content_type=ContentType.TEXT,
            content_detail=reply,
        )
    )
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sentence_id,
            sentence_type=SentenceType.LAST,
            content_type=ContentType.ACTION,
        )
    )
