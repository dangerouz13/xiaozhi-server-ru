import re
import uuid
import asyncio
from typing import List, Optional
from config.logger import setup_logging
from core.handle.sendAudioHandle import send_tts_message
from core.providers.tts.dto.dto import ContentType, SentenceType, TTSMessageDTO
from core.utils.dialogue import Message

TAG = __name__
logger = setup_logging()

# Phrase spoken before every story after the first one (user requirement).
ANNOUNCE = "Читаю новую сказку. "

_STORY_RE = re.compile(r"\b\w*(сказк|сказу|сказочн|сказан|былин|истори|истор)\w*\b")
_STOP_VERB_RE = re.compile(r"\b(стоп|выключи|выключай|останови|останавливай|хватит|прекрати|достаточно)\b")
_START_VERB_RE = re.compile(
    r"\b(расскажи|расскажи-ка|раскажи|разкажи|рассказывай|скажи|скажи-ка|давай|хочу|"
    r"включай|включи|начинай|начни|начнем|начнём|будем|слушать)\b"
)
# Bare one-word requests: "сказку", "сказку пожалуйста" are handled by the verb
# branch ("пожалуйста" not in verbs), so list politeness particles here.
_BARE_STORY_RE = re.compile(
    r"^\s*(?:ну|давай|пожалуйста|а)\s*(?:ну|давай|пожалуйста|а)\s*"
    r"(сказку|сказка|сказки|сказочку|историю|история|истории|байку)\s*[!.]?\s*$"
)

# Storyteller brief. Sent as the USER message: openai.py sanitizer replaces any
# system message with the default assistant persona, so the brief must live in
# the user turn.
_STORY_BRIEF = (
    "Ты — детский сказочник умной колонки. Придумай ОДНУ НОВУЮ короткую "
    "авторскую сказку для детей 4-8 лет на русском языке.\n"
    "Требования:\n"
    "- объём 500-700 знаков, 4-6 коротких абзацев, простой живой язык;\n"
    "- обязательно диалог героев и один яркий образ;\n"
    "- финал добрый и ПОУЧИТЕЛЬНЫЙ: в конце одной фразой — чему сказка учит "
    "(дружба, честность, смелость, доброта, трудолюбие);\n"
    "- без страха, насилия и смерти;\n"
    "- это продолжение бесконечного потока сказок: каждый раз новый герой, "
    "новое место, новый сюжет, первая строка не должна повторять прошлые;\n"
    "- выведи ТОЛЬКО текст сказки, без заголовков, нумерации и пояснений.\n"
)


class StorySkill:
    def __init__(self):
        self.playing: bool = False
        self.characters: Optional[str] = None
        # Исходная фраза слушателя целиком: ASR склеивает «про Полину» в
        # «прополи ну», и регулярка тогда ничего не вырезает, поэтому в LLM
        # отдаём запрос как есть — модель исправляет ошибки распознавания сама.
        self.request_text: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._conn: Optional[object] = None
        self._recent: List[str] = []  # первых фраз предыдущих сказок (антиповтор)

    # ---------------- control ----------------

    def _drain_tts_queues(self, conn) -> None:
        """Drop story audio/text still queued so it does not keep playing
        after stop (also used on cross-skill stops, without touching abort
        state of the skill that is taking over the device)."""
        if conn is None:
            return
        tts = getattr(conn, "tts", None)
        for q in (
            getattr(tts, "tts_text_queue", None) if tts is not None else None,
            getattr(tts, "tts_audio_queue", None) if tts is not None else None,
        ):
            try:
                while q is not None and not q.empty():
                    q.get_nowait()
            except Exception:
                pass
        # The real send backlog lives in the AudioRateController queue: drop it
        # too, otherwise already-"drained" story audio keeps playing for a
        # while after stop, and clear a possibly unconsumed swallow flag so
        # the caller's final TTS "stop" actually reaches the device.
        try:
            conn.music_tts_pending = False
        except Exception:
            pass
        rc = getattr(conn, "audio_rate_controller", None)
        if rc is not None:
            try:
                q = getattr(rc, "queue", None)
                if q is not None:
                    q.clear()
                rc.queue_empty_event.set()
                rc.queue_has_data_event.clear()
                rc.stop_sending()
            except Exception:
                pass

    async def stop_stream(self):
        self.playing = False
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        self.characters = None
        self.request_text = None
        self._recent = []
        conn = self._conn
        self._conn = None
        if conn is not None:
            self._drain_tts_queues(conn)
            try:
                conn.music_skill_playing = False
            except Exception:
                pass

    async def _stop_now(self, conn) -> None:
        # stop_stream drains the tts queues (queued story audio must not keep
        # playing); the worker's finally then sends the standard TTS "stop"
        # so the device returns to Listening. No handleAbortMessage here:
        # it would set client_abort and suppress our own reply.
        await self.stop_stream()

    # ---------------- helpers ----------------

    def _extract_characters(self, raw: str) -> Optional[str]:
        m = re.search(r"\bпро\s+(.+?)\s*[.!]?\s*$", raw, re.IGNORECASE)
        if not m:
            return None
        chars = re.sub(r"\s+", " ", m.group(1)).strip()
        if not chars or chars.lower() in ("что", "что-то", "ним", "ней", "него"):
            return None
        return chars[:120]

    def _conn_alive(self, conn) -> bool:
        """WS-close не ставит client_abort (его пишет только abortHandle по
        сообщению abort), поэтому воркер на умершем conn ждал drain до капа
        и держал playing=True, блокируя старт сказок в новой сессии."""
        ws = getattr(conn, "websocket", None)
        if ws is None:
            return True
        try:
            return bool(getattr(ws, "open", True))
        except Exception:
            return False

    async def _wait_for_tts_done(self, conn, max_wait: float = 10.0):
        if conn is None or not getattr(conn, "tts", None):
            await asyncio.sleep(3.0)
            return
        deadline = asyncio.get_running_loop().time() + max_wait
        await asyncio.sleep(1.2)
        while asyncio.get_running_loop().time() < deadline:
            if getattr(conn, "client_abort", False):
                return
            if getattr(conn, "music_tts_pending", False):
                await asyncio.sleep(0.1)
                continue
            if not self._stream_idle(conn):
                await asyncio.sleep(0.25)
                continue
            break
        await asyncio.sleep(0.6)

    def _stream_idle(self, conn) -> bool:
        """True when no story/intro audio is pending anywhere on the send
        path. The AudioRateController queue is the authoritative backlog:
        tts_audio_queue empties as soon as packets move into it, so checking
        only the tts queues reports 'idle' while the device still has tens of
        seconds of audio to play."""
        text_q = getattr(conn.tts, "tts_text_queue", None)
        audio_q = getattr(conn.tts, "tts_audio_queue", None)
        if text_q is not None and not text_q.empty():
            return False
        if audio_q is not None and not audio_q.empty():
            return False
        rc = getattr(conn, "audio_rate_controller", None)
        if rc is not None and len(getattr(rc, "queue", ())) > 0:
            return False
        return True

    async def _wait_audio_drain(self, conn, cap: float = 900.0):
        """Wait until this story is fully played out: its 'stop' transition
        was consumed (music_tts_pending cleared by the swallow), synthesis is
        done and every packet left the AudioRateController queue. Only then is
        it safe to advance conn.sentence_id for the next story — the base
        sendAudioHandle drops packets of an old sentence and resets (clears!)
        the rate controller queue on sentence change, which used to truncate
        every story mid-way. Stop/abort aware; the next story is generated in
        parallel, so normally the stream goes idle exactly when the next text
        is ready."""
        if conn is None or not getattr(conn, "tts", None):
            await asyncio.sleep(0.5)
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + cap
        while loop.time() < deadline:
            if self._stop_event is not None and self._stop_event.is_set():
                return
            if getattr(conn, "client_abort", False):
                return
            if not self._conn_alive(conn):
                return
            if getattr(conn, "music_tts_pending", False):
                await asyncio.sleep(0.2)
                continue
            if not self._stream_idle(conn):
                await asyncio.sleep(0.25)
                continue
            break
        # last packets still on the wire / device playback tail
        await asyncio.sleep(0.6)

    def _push_tts(self, conn, text: str) -> None:
        # Each story is its own sentence group: a fresh id per push, otherwise
        # consecutive FIRST/MIDDLE/LAST sequences share one id and confuse the
        # base TTS text handler.
        sentence_id = uuid.uuid4().hex
        conn.sentence_id = sentence_id
        conn.tts.store_tts_text(sentence_id, text)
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
                content_detail=text,
            )
        )
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sentence_id,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )

    async def _generate(self, conn) -> Optional[str]:
        llm = getattr(conn, "llm", None) if conn is not None else None
        if llm is None or not hasattr(llm, "generate_response"):
            logger.bind(tag=TAG).warning("StorySkill: LLM unavailable")
            return None
        brief = _STORY_BRIEF
        theme = self.request_text or self.characters
        if theme:
            # ASR-калечащий запрос уходит модели как есть: «прополи ну и леонида»
            # = «про Полину и Леонида». Модель чинит имена сама; без этой строки
            # бриф противоречиво звал «новый герой каждый раз» и тема терялась.
            brief = brief.replace(
                "каждый раз новый герой, новое место, новый сюжет, первая строка "
                "не должна повторять прошлые",
                "каждый раз новое приключение этих же героев в новом месте, первая "
                "строка не должна повторять прошлые",
            )
            brief += (
                f"Тема и герои — строго по запросу слушателя: «{theme}». Фраза "
                "распознана голосом и может содержать ошибки: мысленно исправь "
                "имена и слова на правильные русские, сохранив смысл, и расскажи "
                "сказку именно об этих героях и событиях.\n"
            )
        elif self.characters:
            brief += f"Главный герой (герои) сказки: {self.characters}. Все сказки потока — про них.\n"
        if self._recent:
            brief += "Уже рассказывали (не повторяй эти сюжеты и первые строки): " + " | ".join(
                self._recent
            ) + ".\n"
        messages = [{"role": "user", "content": brief}]
        try:
            text = await llm.generate_response(messages)
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"StorySkill generate failed: {repr(exc)}")
            return None
        text = re.sub(r"\s+", " ", (text or "").strip())
        if len(text) < 80:
            if text:
                logger.bind(tag=TAG).warning(f"StorySkill: too short story dropped ({len(text)} chars)")
            return None
        return text

    # ---------------- worker ----------------

    async def _worker(self, conn):
        first_push = True
        stopped_by_user = False
        try:
            try:
                await self._wait_for_tts_done(conn)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(3.0)
            if not self.playing or (self._stop_event and self._stop_event.is_set()):
                return
            if getattr(conn, "client_abort", False):
                return
            if hasattr(conn, "client_abort"):
                conn.client_abort = False
            conn.music_skill_playing = True

            next_text = await self._generate(conn)
            while self.playing and next_text:
                if self._stop_event and self._stop_event.is_set():
                    stopped_by_user = True
                    break
                if not self._conn_alive(conn):
                    stopped_by_user = True
                    break
                body = next_text if first_push else ANNOUNCE + next_text
                # Swallow this story's TTS "stop" transition: the device must
                # stay in Speaking through the whole stream (one swallow per
                # story; the flag is cleared by the patched stop branch).
                conn.music_tts_pending = True
                try:
                    self._push_tts(conn, body)
                except Exception as exc:
                    logger.bind(tag=TAG).warning(f"StorySkill push failed: {repr(exc)}")
                    break
                first_push = False
                self._recent = (self._recent + [next_text[:120]])[-3:]
                # Pre-generate the next story while this one plays: LLM latency
                # (~10-25 s) is hidden under story audio (~2-3 min), so the
                # device sees an endless stream.
                gen_task = asyncio.ensure_future(self._generate(conn))
                await self._wait_audio_drain(conn)
                if self._stop_event and self._stop_event.is_set():
                    stopped_by_user = True
                    gen_task.cancel()
                    break
                if getattr(conn, "client_abort", False):
                    gen_task.cancel()
                    break
                try:
                    next_text = await gen_task
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.bind(tag=TAG).warning(f"StorySkill generate failed: {repr(exc)}")
                    next_text = None
            if (
                not stopped_by_user
                and self.playing
                and not getattr(conn, "client_abort", False)
            ):
                # LLM died mid-flow: say goodbye once instead of silent gaps.
                try:
                    self._push_tts(conn, "К сожалению, сказки сегодня закончились. Попробуй позже.")
                except Exception:
                    pass
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"StorySkill worker error: {repr(exc)}")
        finally:
            self.playing = False
            self._task = None
            try:
                conn.music_skill_playing = False
            except Exception:
                pass
            try:
                conn.music_tts_pending = False
            except Exception:
                pass
            # On user abort the device already left Speaking on its own.
            if not getattr(conn, "client_abort", False):
                try:
                    await send_tts_message(conn, "stop", None)
                except Exception:
                    pass

    # ---------------- entry point ----------------

    async def _start_stream(self, conn, characters: Optional[str], raw: str = "") -> str:
        # Only one stream can own the device at a time.
        try:
            from core.fast_skills_bridge import music_skill, radio_skill, wave_skill
            if music_skill.playing:
                await music_skill.stop_stream(save_pause=False)
            if radio_skill.playing:
                await radio_skill.stop_stream()
            if wave_skill.playing:
                await wave_skill.stop_stream()
        except Exception:
            pass

        self.characters = characters
        raw = re.sub(r"\s+", " ", (raw or "").strip())
        # Тема = запрос целиком (включая ASR-ошибки); голый «расскажи сказку»
        # (< 3 слов) темой не считается, чтобы не подмешивать команду в сюжет.
        self.request_text = raw if (characters or len(raw.split()) >= 3) else None
        self._recent = []
        self._stop_event = asyncio.Event()
        self.playing = True
        self._conn = conn
        if conn is not None and getattr(conn, "loop", None) and not conn.loop.is_closed():
            self._task = conn.loop.create_task(self._worker(conn))
        if characters:
            return f"Хорошо, слушаем сказки про {characters}. Чтобы остановить, скажи «стоп сказки»."
        if self.request_text:
            return "Хорошо, начинаю сказки по твоему запросу. Чтобы остановить, скажи «стоп сказки»."
        return "Хорошо, начинаю сказки. Чтобы остановить, скажи «стоп сказки»."

    async def handle(self, text: str, conn=None) -> Optional[str]:
        raw = (text or "").strip()
        t = re.sub(r"\s+", " ", raw.lower())
        if not raw:
            return None

        # Переподключение device'а: воркер на мёртвом conn — зомби (WS-close
        # не ставит client_abort), его playing=True сводил новую сессию к
        # ретаргету без запуска. Новое соединение перехватывает навык.
        if (
            self.playing
            and conn is not None
            and self._conn is not None
            and self._conn is not conn
        ):
            await self.stop_stream()

        has_story = bool(_STORY_RE.search(t))
        if not has_story and not self.playing:
            return None

        stop_verb = bool(_STOP_VERB_RE.search(t))
        if stop_verb and has_story:
            if self.playing:
                await self._stop_now(conn)
                return "Останавливаю сказки."
            return None

        # Bare "стоп"/"хватит" while only stories play (nothing else to stop).
        if self.playing and stop_verb and not has_story:
            try:
                from core.fast_skills_bridge import music_skill, radio_skill, wave_skill
                others_playing = music_skill.playing or radio_skill.playing or wave_skill.playing
            except Exception:
                others_playing = False
            if not others_playing:
                await self._stop_now(conn)
                return "Останавливаю сказки."
            return None

        if self.playing and has_story and _START_VERB_RE.search(t):
            # Clarification: "расскажи сказку про Зайку" retargets the stream
            # for the NEXT stories without interrupting the current one.
            chars = self._extract_characters(raw)
            if chars:
                self.characters = chars
                self.request_text = re.sub(r"\s+", " ", raw.strip())
                return f"Понял, дальше сказки будут про {chars}."
            if len(t.split()) >= 3:
                # Тема есть, но регулярка её не вырезала (ASR склеил слова) —
                # перенацеливаем по исходной фразе, модель разберётся сама.
                self.request_text = re.sub(r"\s+", " ", raw.strip())
                return "Понял, дальше сказки будут по твоему запросу."
            return "Сказки уже идут. Скажи «стоп сказки», чтобы остановить."

        is_bare = bool(_BARE_STORY_RE.match(t))
        if (has_story and _START_VERB_RE.search(t)) or is_bare:
            if self.playing:
                return "Сказки уже идут. Скажи «стоп сказки», чтобы остановить."
            chars = self._extract_characters(raw)
            return await self._start_stream(conn, chars, raw)

        return None
