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
from core.skills.tasks import TasksSkill
from core.skills.news import NewsSkill, read_news_config, resolve_default_source

TAG = __name__
logger = setup_logging()

radio_skill = RadioSkill()
music_skill = MusicSkill()
wave_skill = WaveSkill()
story_skill = StorySkill()
weather_skill = WeatherSkill()
tasks_skill = TasksSkill()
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


# Прощание пользователя («пока», «до свидания», «хорошо отдыхай» и т.п.):
# короткая реплика, заканчивающаяся прощальной формулой. В отличие от
# ответа LLM это намерение пользователя — сразу произносим фразу прощания
# из админки и закрываем сессию, не ждём таймаута тишины и не оставляем
# устройство в режиме прослушивания.
_USER_FAREWELL_RE = re.compile(
    r"^(?:(?:ну|ладно|хорошо|всё|все|давай|ок|окей)\s+)*"
    r"(?:пока|до\s+свидания|до\s+встречи|до\s+скорого|до\s+завтра|"
    r"прощай(?:те)?|бывай|увидимся|спокойной\s+ночи|доброй\s+ночи|"
    r"отдыхай|отдохни)$",
    re.IGNORECASE,
)


def _is_user_farewell(text: str) -> bool:
    t = re.sub(r"\s+", " ", (text or "").lower())
    t = re.sub(r"[,!?;:…]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    if not t or len(t) > 60:
        return False
    return bool(_USER_FAREWELL_RE.search(t))


def _is_farewell(reply: str, custom_phrase: Optional[str] = None) -> bool:
    text = (reply or "").strip()
    if not text or len(text) > _FAREWELL_MAX_LEN:
        return False
    if _FAREWELL_RE.search(text):
        return True
    phrase = (custom_phrase or "").strip()
    if phrase:
        # В админке ударение хранится маркером «+» (Пак+едова), в субтитрах
        # и репликах LLM его нет — сравниваем без маркеров.
        phrase = re.sub(r"(?<=[А-Яа-яЁё])\+(?=[А-Яа-яЁё])", "", phrase)
        norm_text = re.sub(r"\s+", " ", text.lower()).strip(" !.,…")
        norm_phrase = re.sub(r"\s+", " ", phrase.lower()).strip(" !.,…")
        if norm_phrase and len(norm_text) <= max(_FAREWELL_MAX_LEN, len(norm_phrase) + 40):
            if norm_text.endswith(norm_phrase) or norm_phrase in norm_text:
                return True
    return False


def _unwrap_speaker_query(query: str) -> str:
    """Вернуть чистый текст из JSON-обёртки говорящего для fast skills.

    В первой реплике сессии startToChat кладёт в LLM/чат строку
    {"speaker": "...", "content": "..."} (чтобы модель один раз назвала
    говорящего). Скиллы должны видеть только content.
    """
    if not isinstance(query, str):
        return query
    s = query.strip()
    if s.startswith("{") and s.endswith("}"):
        try:
            data = json.loads(s)
        except Exception:
            return query
        if isinstance(data, dict) and isinstance(data.get("content"), str):
            return data["content"]
    return query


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


def _reset_local_music_soon() -> None:
    """WS-скилл перехватил управление — сбрасываем HTTP-сессию local_music."""
    try:
        from core.skills.local_music import local_music

        asyncio.create_task(local_music.reset_for_ws())
    except Exception:
        pass


def _mcp_resolve_tool(mcp_client, tool_name: str):
    """MCP-клиент хранит имена инструментов в sanitized-виде (точки → '_').

    Поэтому «self.local_music.wave» в mcp_client.tools лежит как
    «self_local_music_wave»; call_mcp_tool ждёт именно sanitized-имя.
    """
    if mcp_client is None or not hasattr(mcp_client, "has_tool"):
        return None
    cands = [tool_name]
    try:
        from core.utils.util import sanitize_tool_name

        cands.append(sanitize_tool_name(tool_name))
    except Exception:
        cands.append(tool_name.replace(".", "_"))
    seen = set()
    for cand in cands:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        try:
            if mcp_client.has_tool(cand):
                return cand
        except Exception:
            continue
    return None


def _local_mcp_available(conn, tools) -> bool:
    mcp_client = getattr(conn, "mcp_client", None) if conn is not None else None
    if mcp_client is None:
        return False
    try:
        return any(_mcp_resolve_tool(mcp_client, t) for t in tools)
    except Exception:
        return False


async def _call_local_mcp(conn, tool_name: str, args=None, timeout: float = 5.0) -> bool:
    mcp_client = getattr(conn, "mcp_client", None) if conn is not None else None
    if mcp_client is None:
        return False
    try:
        resolved = _mcp_resolve_tool(mcp_client, tool_name)
        if not resolved:
            logger.bind(tag=TAG).warning(
                f"local MCP tool not found: {tool_name} "
                f"(tools={list(getattr(mcp_client, 'tools', {}).keys())[:40]})"
            )
            return False
        if hasattr(mcp_client, "is_ready"):
            ready = mcp_client.is_ready()
            if hasattr(ready, "__await__"):
                ready = await ready
            if not ready:
                logger.bind(tag=TAG).warning(f"local MCP not ready: {resolved}")
                return False
        res = await call_mcp_tool(
            conn,
            mcp_client,
            resolved,
            json.dumps(args or {}),
            timeout=int(timeout),
        )
        logger.bind(tag=TAG).info(f"local MCP {resolved} -> {str(res)[:120]}")
        return True
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"local MCP {tool_name} failed: {repr(exc)}")
        return False


def _schedule_local_mcp(conn, tool_name: str, args=None) -> None:
    """Команда локальному плееру устройства — после ответа TTS.

    Иначе старт RadioPlayer прерывает реплику ассистента (AbortSpeaking), и
    подтверждение голосом не слышно.
    """

    async def _run():
        try:
            await music_skill._wait_for_tts_done(conn)
        except Exception:
            await asyncio.sleep(1.5)
        await _call_local_mcp(conn, tool_name, args)

    try:
        asyncio.create_task(_run())
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"schedule local MCP failed: {repr(exc)}")


async def route_fast_skills(text: str, conn=None) -> Optional[str]:
    if not text or not text.strip():
        return None

    target_vol = _parse_volume_command(text, music_skill.volume)
    if target_vol is not None:
        return await _apply_volume(target_vol, conn=conn)

    t_stop = re.sub(r"\s+", " ", (text or "").lower().strip())

    # --- Голосовые команды локального плеера (RadioPlayer на устройстве) ---
    # Устройство публикует MCP-инструменты self.local_music.* (media_tools.cc).
    # Если они есть, «моя волна» и «включи трек» идут тем же путём, что и
    # кнопки/меню: сервер ведёт сессию (HTTP API /music/*), звук играет
    # локальный плеер, без WebSocket-стрима.
    try:
        from core.skills.local_music import local_music
    except Exception:
        local_music = None
    local_active = bool(local_music is not None and local_music.is_active())
    local_ready = _local_mcp_available(
        conn,
        (
            "self.local_music.wave",
            "self.local_music.play_query",
            "self.local_music.play_likes",
            "self.local_music.stop",
        ),
    )

    stop_re = re.compile(
        r"\b(стоп|пауза|паузу|останови|остановись|выключи|прекрати|хватит|замолчи)\b"
    )

    if local_active and local_ready:
        if stop_re.search(t_stop):
            await _call_local_mcp(conn, "self.local_music.stop")
            if local_music is not None:
                try:
                    await local_music.stop()
                except Exception:
                    pass
            return "Останавливаю."
        if re.search(r"\bне нравится\b", t_stop):
            _schedule_local_mcp(conn, "self.local_music.dislike")
            return "Больше не порекомендую этот трек."
        if re.search(
            r"\b(мне нравится|нравится|добавь в нравится|добавь в любимое|лайк)\b",
            t_stop,
        ):
            await _call_local_mcp(conn, "self.local_music.like")
            return "Добавил трек в нравится."
        if re.search(
            r"\b(пропусти|пропустить|скип|следующий трек|следующая песня"
            r"|следующую|дальше|некст)\b",
            t_stop,
        ):
            _schedule_local_mcp(conn, "self.local_music.next", {"reason": "skip"})
            return "Пропускаю трек."

    if local_ready:
        has_wave = bool(re.search(r"волн[ауые]", t_stop))
        wave_stop = bool(
            re.search(r"\b(стоп|выключи|останови|хватит|прекрати)\b.*волн[ауые]", t_stop)
        )
        is_bare_wave = bool(
            re.fullmatch(r"\s*(?:моя\s+волна|мою\s+волну)\s*[!.]?\s*", t_stop)
        )
        has_neg = bool(
            re.search(
                r"\bне\s+(?:включай|надо|хочу|хочется|ставить|врубай|запускай|играй)\b",
                t_stop,
            )
        )
        has_play_verb = bool(
            re.search(
                r"\b(включ\w*|вкл\w*|вруб\w*|запуст\w*|постав\w*|играй\w*"
                r"|дава\w*|хочу|хочется|слуша\w*)\b",
                t_stop,
            )
        )
        is_short_wave = (
            len(t_stop.split()) <= 4
            and bool(re.search(r"\bмо[яю]|\bволн[ауые]", t_stop))
            and not has_neg
        )
        if has_wave and not wave_stop and not has_neg and (
            is_bare_wave or has_play_verb or is_short_wave
        ):
            _schedule_local_mcp(conn, "self.local_music.wave")
            return "Включаю мою волну."

        not_music = (
            has_wave
            or bool(re.search(r"новост|сводк|дайджест", t_stop))
            or bool(re.search(r"\b(?:найди|поищи)\b", t_stop))
            or stop_re.search(t_stop) is not None
            or getattr(music_skill, "playing", False)
            or bool(
                re.search(
                    r"\b(продолжи|продолжим|играй дальше|следующий|дальше|назад"
                    r"|предыдущ)\b",
                    t_stop,
                )
            )
        )
        if not not_music:
            query = music_skill._extract_query(t_stop)
            if query:
                _schedule_local_mcp(
                    conn, "self.local_music.play_query", {"query": query}
                )
                return f"Включаю {query}."
            is_likes = bool(re.search(r"(любим|из моих)", t_stop)) or (
                music_skill._is_bare_music_intent(t_stop)
            )
            if is_likes:
                _schedule_local_mcp(conn, "self.local_music.play_likes")
                return "Включаю музыку."

    # Универсальная команда «Стоп»/«Пауза» (кнопка устройства или голос):
    # гасит любой играющий музыкальный скилл, даже если фраза без названия
    # («стоп» вместо «стоп волна»/«стоп музыка»).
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
    for skill in (
        radio_skill,
        wave_skill,
        story_skill,
        music_skill,
        weather_skill,
        tasks_skill,
        news_skill,
    ):
        try:
            reply = await skill.handle(text, conn=conn)
            if reply is not None:
                # Playing skills must keep the device in Speaking: swallow
                # the intro TTS stop and suppress device-initiated listen.
                # "playing" guards stop-commands (reply must listen normally).
                if (
                    skill.__class__.__name__
                    in ("MusicSkill", "RadioSkill", "WaveSkill", "StorySkill")
                ):
                    _reset_local_music_soon()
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
                    ):
                        _reset_local_music_soon()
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


async def _try_handle_user_farewell(conn, query: str) -> bool:
    if conn is None or not _is_user_farewell(query):
        return False
    phrase = getattr(conn, "farewell_phrase", None)
    if not phrase:
        end_prompt = (getattr(conn, "config", {}) or {}).get("end_prompt", {})
        if isinstance(end_prompt, dict):
            phrase = end_prompt.get("phrase") or ""
    phrase = str(phrase or "").strip() or "До свидания!"
    conn.close_after_chat = True
    try:
        from core.handle.receiveAudioHandle import _speak_farewell_direct

        if await _speak_farewell_direct(conn, phrase, user_query=query):
            logger.bind(tag=TAG).info(
                f"Прощание пользователя: '{query}' -> '{phrase}' (закрываем сессию)"
            )
            return True
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"user farewell direct failed: {repr(exc)}")
    _deliver_reply(conn, query, phrase)
    return True


async def try_handle_fast_skill(conn, query: str) -> bool:
    """Быстрые скиллы для вызова НЕПОСРЕДСТВЕННО из event loop (listen/detect).

    Из loop нельзя звать try_handle_fast_skill_sync: future.result() блокирует
    сам loop, и поставленная на него же корутина не получает управления —
    детерминированный таймаут на каждое сообщение (deadlock).
    """
    if not query or not isinstance(query, str) or not query.strip():
        return False
    clean_query = _unwrap_speaker_query(query)
    if not clean_query or not str(clean_query).strip():
        clean_query = query
    try:
        if await _try_handle_user_farewell(conn, clean_query):
            return True
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"user farewell check failed: {repr(exc)}")
    try:
        # wait_for сам отменяет корутину по таймауту.
        reply = await asyncio.wait_for(
            route_fast_skills(clean_query, conn=conn), timeout=15.0
        )
    except asyncio.TimeoutError:
        logger.bind(tag=TAG).warning("route_fast_skills timeout 15s — задача отменена")
        return False
    except Exception as exc:
        logger.bind(tag=TAG).warning(f"route_fast_skills failed: {repr(exc)}")
        return False

    if not reply:
        return False
    _deliver_reply(conn, clean_query, reply)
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
