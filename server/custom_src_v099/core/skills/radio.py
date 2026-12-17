import re
import time
import asyncio
from typing import List, Dict, Optional
import aiohttp
import opuslib_next
from config.logger import setup_logging
from core.handle.sendAudioHandle import (
    sendAudioMessage,
    sendAudio,
    send_display_message,
)
from core.providers.tts.dto.dto import SentenceType
from core.skills._common import conn_alive

TAG = __name__
logger = setup_logging()

RADIO_BROWSER_ENDPOINTS = [
    "https://de1.api.radio-browser.info/json/stations/search",
    "https://nl1.api.radio-browser.info/json/stations/search",
]

# Silence padding keeps the device in Speaking while the live stream has
# gaps (intro TTS, ffmpeg connect, network stalls). The firmware drops
# Speaking -> Listening as soon as its playback queue drains.
STALL_LIMIT = 45.0
MAX_RESTARTS = 3
RESTART_RESET_SEC = 30.0
# Lookahead depth for AudioRateController's send queue (60ms per packet).
# The controller paces packets at exact 60ms intervals itself; the producer
# only has to keep the queue filled ahead of it.
LOOKAHEAD_PACKETS = 20


def _queue_depth(conn) -> int:
    """Pending packets in the rate controller (0 when absent, e.g. in tests)."""
    rc = getattr(conn, "audio_rate_controller", None)
    q = getattr(rc, "queue", None) if rc is not None else None
    return len(q) if q is not None else 0


class RadioSkill:
    def __init__(self):
        self.stations: List[Dict[str, str]] = []
        self.index: int = 0
        self.volume: int = 100
        self.playing: bool = False
        self._stream_task: Optional[asyncio.Task] = None
        self._stream_proc: Optional[asyncio.subprocess.Process] = None

    async def stop_stream(self):
        self.playing = False
        if self._stream_proc and self._stream_proc.returncode is None:
            try:
                self._stream_proc.terminate()
                await asyncio.wait_for(self._stream_proc.wait(), timeout=2.0)
            except Exception:
                pass
        self._stream_proc = None
        if self._stream_task and not self._stream_task.done():
            self._stream_task.cancel()
        self._stream_task = None

    async def _query_api(self, params: Dict[str, str]) -> List[Dict[str, str]]:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
            for base_url in RADIO_BROWSER_ENDPOINTS:
                try:
                    async with session.get(base_url, params=params) as resp:
                        if resp.status == 200:
                            raw_list = await resp.json()
                            if raw_list:
                                return [
                                    {
                                        "name": (s.get("name") or "Радио").strip(),
                                        "url": s.get("url_resolved") or s.get("url", ""),
                                    }
                                    for s in raw_list
                                    if s.get("url_resolved") or s.get("url")
                                ]
                except Exception:
                    continue
        return []

    async def _fetch_stations(self, query: str = "") -> List[Dict[str, str]]:
        base_params = {
            "countrycode": "RU",
            "limit": "30",
            "hidebroken": "true",
            "order": "clickcount",
            "reverse": "true",
        }
        candidates: List[Dict[str, str]] = []
        if query:
            candidates = await self._query_api({**base_params, "name": query})
            if not candidates:
                short_q = re.sub(r"\b(fm|эфэм|фэн|радио)\b", "", query).strip()
                if short_q and short_q != query:
                    candidates = await self._query_api({**base_params, "name": short_q})
        if not candidates:
            candidates = await self._query_api(base_params)

        alive = await self._turbo_ping(candidates[:15], timeout=1.2)
        return alive or candidates[:10]

    async def _turbo_ping(
        self, items: List[Dict[str, str]], timeout: float = 1.2
    ) -> List[Dict[str, str]]:
        async def check(st: Dict[str, str]) -> Optional[Dict[str, str]]:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg", "-y", "-t", "1", "-i", st["url"], "-f", "null", "-",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(proc.wait(), timeout=timeout)
                if proc.returncode == 0:
                    return st
            except Exception:
                pass
            return None

        results = await asyncio.gather(*(check(s) for s in items))
        return [r for r in results if r is not None]

    async def _wait_for_tts_done(self, conn, max_wait: float = 10.0):
        # Intro TTS ("Включаю радио X.") is queued by the bridge; its stop
        # message is swallowed via music_tts_pending so the device stays in
        # Speaking. Wait until the server-side TTS queues are drained.
        if conn is None or not getattr(conn, "tts", None):
            await asyncio.sleep(3.0)
            return
        deadline = asyncio.get_running_loop().time() + max_wait
        await asyncio.sleep(1.2)
        while asyncio.get_running_loop().time() < deadline:
            if getattr(conn, "client_abort", False):
                return
            if not conn_alive(conn):
                return
            if getattr(conn, "music_tts_pending", False):
                await asyncio.sleep(0.1)
                continue
            text_q = getattr(conn.tts, "tts_text_queue", None)
            audio_q = getattr(conn.tts, "tts_audio_queue", None)
            text_busy = bool(text_q is not None and not text_q.empty())
            audio_busy = bool(audio_q is not None and not audio_q.empty())
            if not text_busy and not audio_busy:
                break
            await asyncio.sleep(0.25)
        await asyncio.sleep(0.25)

    async def _pump_silence(self, conn, silent_pkt, seconds: float):
        """Send silent opus frames for ~seconds so the device queue never drains."""
        if conn is None:
            await asyncio.sleep(min(seconds, 3.0))
            return
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if getattr(conn, "client_abort", False):
                return
            if not conn_alive(conn):
                return
            await sendAudio(conn, [silent_pkt])
            await asyncio.sleep(0.06)

    def _ffmpeg_cmd(
        self, station: Dict[str, str], sample_rate: int, channels: int, vol_factor: float
    ) -> List[str]:
        # No "-re": AudioRateController owns the output pacing; stacking -re
        # on top delivered the stream at ~0.5x realtime and the device queue
        # eventually drained.
        return [
            "ffmpeg",
            "-loglevel", "error",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
            "-rw_timeout", "15000000",
            "-i", station["url"],
            "-af", f"volume={vol_factor:.2f}",
            "-f", "s16le",
            "-ac", str(channels),
            "-ar", str(sample_rate),
            "pipe:1",
        ]

    async def _stream_worker(self, conn, station: Dict[str, str]):
        sample_rate = int(getattr(conn, "sample_rate", 24000) or 24000)
        channels = 1
        frame_ms = 60
        spf = int(sample_rate * frame_ms / 1000)
        bpf = spf * channels * 2
        vol_factor = max(0.0, min(1.5, self.volume / 100.0))

        try:
            encoder = opuslib_next.Encoder(sample_rate, channels, opuslib_next.APPLICATION_AUDIO)
            silent_pkt = encoder.encode(b"\x00" * (spf * 2), spf)
        except Exception as exc:
            logger.bind(tag=TAG).warning(f"Radio encoder init failed: {repr(exc)}")
            if conn is not None:
                conn.music_skill_playing = False
                try:
                    await sendAudioMessage(conn, SentenceType.LAST, None, None)
                except Exception:
                    pass
            return

        if conn is not None:
            if hasattr(conn, "client_abort"):
                conn.client_abort = False
            conn.music_skill_playing = True

        await self._wait_for_tts_done(conn)

        first_packet = True
        stop_reason = "user_stop"
        aborted = False
        restarts = 0
        last_live = 0.0
        silence_frame = b"\x00" * bpf

        logger.bind(tag=TAG).info(
            f"Radio stream started: '{station['name']}' (sr={sample_rate}, vol={self.volume}%)"
        )
        # Название станции на экран устройства (display-канал без tts-start).
        try:
            if conn:
                await send_display_message(conn, str(station["name"]))
        except Exception:
            pass

        while self.playing:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self._ffmpeg_cmd(station, sample_rate, channels, vol_factor),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            except Exception as exc:
                stop_reason = f"spawn_error:{repr(exc)}"
                break
            self._stream_proc = proc
            died = False
            stall_deadline = time.monotonic() + STALL_LIMIT

            try:
                while self.playing and proc.stdout:
                    if getattr(conn, "client_abort", False):
                        aborted = True
                        stop_reason = "client_abort"
                        break
                    if not conn_alive(conn):
                        aborted = True
                        stop_reason = "conn_closed"
                        break
                    if getattr(conn, "stop_event", None) and conn.stop_event.is_set():
                        stop_reason = "stop_event"
                        break
                    # Pacing is owned by AudioRateController (exact 60ms
                    # cadence). The old per-frame sleep(0.06) plus read/encode/
                    # send overhead made the producer slower than realtime, so
                    # the send queue stayed at 0-1 packets and the device
                    # buffer drained every few seconds ("hiccups"). Throttle
                    # only when the lookahead queue is full.
                    if _queue_depth(conn) >= LOOKAHEAD_PACKETS:
                        await asyncio.sleep(0.02)
                        continue
                    try:
                        chunk = await asyncio.wait_for(
                            proc.stdout.readexactly(bpf), timeout=0.09
                        )
                        is_silence = False
                    except asyncio.TimeoutError:
                        if proc.returncode is not None:
                            died = True
                            stop_reason = "ffmpeg_exit"
                            break
                        if time.monotonic() > stall_deadline:
                            died = True
                            stop_reason = "stall_timeout"
                            break
                        chunk = silence_frame
                        is_silence = True
                    if not chunk or len(chunk) < bpf:
                        died = True
                        stop_reason = "eof"
                        break
                    opus_pkt = encoder.encode(chunk, spf)
                    stype = SentenceType.FIRST if first_packet else SentenceType.MIDDLE
                    first_packet = False
                    # No sentence_id guard: every fast-skill reply rotates
                    # conn.sentence_id, which would silently mute the stream.
                    await sendAudioMessage(conn, stype, [opus_pkt], station["name"])
                    if is_silence:
                        if proc.returncode is not None:
                            died = True
                            stop_reason = "ffmpeg_exit"
                            break
                    else:
                        last_live = time.monotonic()
                        stall_deadline = time.monotonic() + STALL_LIMIT
                else:
                    if not self.playing:
                        stop_reason = "playing_false"
            except asyncio.CancelledError:
                stop_reason = "cancelled"
            except asyncio.IncompleteReadError:
                died = True
                stop_reason = "eof"
            except Exception as exc:
                died = True
                stop_reason = f"error:{repr(exc)}"
                logger.bind(tag=TAG).warning(f"Radio stream error: {repr(exc)}")
            finally:
                if proc.returncode is None:
                    try:
                        proc.terminate()
                        await asyncio.wait_for(proc.wait(), timeout=1.5)
                    except Exception:
                        pass
                if self._stream_proc is proc:
                    self._stream_proc = None

            if aborted or not died or not self.playing:
                break
            if time.monotonic() - last_live > RESTART_RESET_SEC:
                restarts = 0
            if restarts >= MAX_RESTARTS:
                stop_reason = f"{stop_reason}_restarts_exhausted"
                break
            restarts += 1
            logger.bind(tag=TAG).warning(
                f"Radio stream '{station['name']}' lost ({stop_reason}); "
                f"restart {restarts}/{MAX_RESTARTS}"
            )
            await self._pump_silence(conn, silent_pkt, 1.5)

        if conn is not None:
            conn.music_skill_playing = False
            try:
                await sendAudioMessage(conn, SentenceType.LAST, None, None)
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"Radio LAST send error: {repr(exc)}")
        if aborted:
            self.playing = False
        logger.bind(tag=TAG).info(
            f"Radio stream stopped: '{station['name']}' "
            f"(aborted={aborted}, reason={stop_reason}, restarts={restarts})"
        )

    async def _start_station(self, conn, station: Dict[str, str]) -> str:
        await self.stop_stream()
        # Only one stream can own the device at a time.
        try:
            from core.fast_skills_bridge import wave_skill, story_skill
            if wave_skill.playing:
                await wave_skill.stop_stream()
            if story_skill.playing:
                await story_skill.stop_stream()
        except Exception:
            pass
        self.playing = True
        if conn is not None and getattr(conn, "loop", None) and not conn.loop.is_closed():
            self._stream_task = conn.loop.create_task(self._stream_worker(conn, station))
        return f"Включаю радио {station['name']}."

    async def set_volume(self, vol: int, conn=None) -> None:
        """Живой поток нельзя перемотать — перезапускаем станцию с новой
        громкостью (vol_factor фиксируется при старте ffmpeg)."""
        self.volume = max(0, min(100, int(vol)))
        if self.playing and self.stations:
            station = self.stations[self.index] if 0 <= self.index < len(self.stations) else self.stations[0]
            if conn is not None:
                await self._start_station(conn, station)

    def _extract_station_query(self, text: str) -> Optional[str]:
        m = re.search(r"(?:включи|поставь|запусти)\s+радио\s+(.+)", text)
        if m:
            q = m.group(1).strip(" ?!.,")
            q = re.sub(r"\s+(?:эфэм|фэн)$", " fm", q)
            return q
        return None

    async def handle(self, text: str, conn=None) -> Optional[str]:
        t = re.sub(r"\s+", " ", text.lower().strip())

        if any(w in t for w in ("стоп радио", "выключи радио", "хватит радио", "останови радио")):
            await self.stop_stream()
            return "Останавливаю радио."

        if t in ("запусти радио", "включи радио", "поставь радио"):
            found = self.stations or await self._fetch_stations("")
            if found:
                self.stations = found
                self.index = 0
                self.volume = 100
                return await self._start_station(conn, self.stations[self.index])
            return "Не удалось найти радиостанцию."

        if "погромче" in t and self.playing and self.stations:
            self.volume = min(100, self.volume + 20)
            return await self._start_station(conn, self.stations[self.index])

        if "потише" in t and self.playing and self.stations:
            self.volume = max(0, self.volume - 20)
            return await self._start_station(conn, self.stations[self.index])

        if ("следующее радио" in t or "следующая радиостанция" in t) and self.stations:
            self.index = (self.index + 1) % len(self.stations)
            self.volume = 100
            return await self._start_station(conn, self.stations[self.index])

        if ("предыдущее радио" in t or "предыдущая радиостанция" in t) and self.stations:
            self.index = (self.index - 1) % len(self.stations)
            self.volume = 100
            return await self._start_station(conn, self.stations[self.index])

        station_query = self._extract_station_query(t)
        if station_query:
            found = await self._fetch_stations(station_query)
            if found:
                self.stations = found
                self.index = 0
                self.volume = 100
                return await self._start_station(conn, self.stations[0])
            return "Не удалось найти подходящую радиостанцию."

        return None
