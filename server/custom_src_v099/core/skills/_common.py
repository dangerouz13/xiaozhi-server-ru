# Общие помощники скиллов (music/wave/radio/story): проверка живости WS
# и cooldown Яндекс Музыки после 429.
import time

# Раньше флаг rate-limit ставился навсегда: один 429 убивал «Музыку»/«Волну»
# до перезапуска контейнера. Теперь — временный cooldown.
RATE_LIMIT_COOLDOWN_SEC = 120.0


def conn_alive(conn) -> bool:
    """Живо ли WS-соединение устройства.

    websockets>=13 (ServerConnection) не имеет атрибута .open — есть только
    .state (websockets.protocol.State). Прежняя проверка
    getattr(ws, "open", True) всегда возвращала True, поэтому зомби-воркеры
    на закрытом соединении не определялись.
    """
    ws = getattr(conn, "websocket", None)
    if ws is None:
        return True
    state = getattr(ws, "state", None)
    if state is not None:
        return (getattr(state, "name", None) or str(state)) == "OPEN"
    closed = getattr(ws, "closed", None)  # websockets < 13
    if closed is not None:
        return not closed
    return bool(getattr(ws, "open", True))


def is_rate_limit_error(exc) -> bool:
    msg = repr(exc)
    return "429" in msg or "too-many-requests" in msg


class RateLimitCooldown:
    """Временная блокировка API после 429/too-many-requests."""

    def __init__(self, cooldown: float = RATE_LIMIT_COOLDOWN_SEC):
        self.cooldown = cooldown
        self._until = 0.0

    @property
    def limited(self) -> bool:
        return time.monotonic() < self._until

    def mark(self) -> float:
        """Включает cooldown; возвращает секунды до следующей попытки."""
        self._until = time.monotonic() + self.cooldown
        return self.cooldown
