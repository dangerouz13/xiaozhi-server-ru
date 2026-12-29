import os
import re
import subprocess
import tempfile
import threading
import numpy as np
import soundfile as sf
import torch
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

try:  # CPU без NNPACK: иначе каждый вызов модели печатает десятки C++-предупреждений
    torch.backends.nnpack.set_flags(False)
except Exception:
    pass

# v5_5_ru на CPU: по умолчанию torch берёт 1 поток (очень медленно).
# На 8-ядерном сервере явно включаем многопоточность — синтез ускоряется в 2-4 раза.
try:
    _threads = int(os.environ.get("TTS_TORCH_THREADS", "0") or 0)
except ValueError:
    _threads = 0
if _threads <= 0:
    _threads = min(8, os.cpu_count() or 4)


def _ensure_torch_threads() -> None:
    """torch.package.load_pickle сбрасывает число потоков к 1 — возвращаем
    настроенное значение после загрузки модели и перед синтезом."""
    try:
        if torch.get_num_threads() != _threads:
            torch.set_num_threads(_threads)
    except Exception:
        pass


_ensure_torch_threads()

app = FastAPI(title="TeraTTS v5_5_ru + Silero-Stress + Studio EQ")

STUDIO_EQ_FILTER = (
    "highpass=f=85,"
    "equalizer=f=2800:width_type=q:w=1.2:g=2.5,"
    "equalizer=f=7500:width_type=q:w=1.5:g=3.5,"
    "acompressor=threshold=-18dB:ratio=3:attack=10:release=120,"
    "loudnorm=I=-16:TP=-1.5:LRA=11"
)

MAX_CHUNK = 400  # Silero v5: 400 символов безопасно; 1000+ символов OOM/slow
SAMPLE_RATE = 48000
DEFAULT_SPEAKER = "kseniya"
MODEL_PATH = os.environ.get("SILERO_MODEL_PATH", "/app/v5_5_ru.pt")

_WS_RE = re.compile(r"\s+")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…;:])\s+|\n+")
# Silero v5_5_ru alphabet: lower-case russian + ё, space, basic punctuation, '+' stress mark.
_V5_ALLOWED_RE = re.compile(r"[^а-яё+ ,.!?:;\-–…\s]")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,!?;:…])")
_SPACE_AFTER_PUNCT_RE = re.compile(r"([.,!?;:…])(?=[а-яё])")

# ---------------------------------------------------------------------------
# Text normalization (numbers / latin / symbols) for the v5_5_ru alphabet
# ---------------------------------------------------------------------------

_ONES_M = ("ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_ONES_F = ("ноль", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_TEENS = (
    "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
    "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать",
)
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот")
_SCALES = (
    ("", "", ""),
    ("тысяча", "тысячи", "тысяч"),
    ("миллион", "миллиона", "миллионов"),
    ("миллиард", "миллиарда", "миллиардов"),
)


def _plural_form(n: int, forms: tuple) -> str:
    n100 = n % 100
    if 11 <= n100 <= 19:
        return forms[2]
    n10 = n100 % 10
    if n10 == 1:
        return forms[0]
    if 2 <= n10 <= 4:
        return forms[1]
    return forms[2]


def _triple_words(n: int, feminine: bool = False) -> str:
    parts = []
    h, rem = divmod(n, 100)
    if h:
        parts.append(_HUNDREDS[h])
    if 10 <= rem <= 19:
        parts.append(_TEENS[rem - 10])
    else:
        t, u = divmod(rem, 10)
        if t:
            parts.append(_TENS[t])
        if u:
            parts.append((_ONES_F if feminine else _ONES_M)[u])
    return " ".join(parts)


def _number_words(value: int) -> str:
    if value == 0:
        return "ноль"
    if value >= 10 ** 12:
        return " ".join(_ONES_M[int(ch)] for ch in str(value))
    groups = []
    while value > 0:
        groups.append(value % 1000)
        value //= 1000
    parts = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            continue
        chunk = _triple_words(g, feminine=(idx == 1))
        if idx > 0:
            chunk = f"{chunk} {_plural_form(g, _SCALES[idx])}"
        parts.append(chunk)
    return " ".join(parts)


def _num_part_words(raw: str) -> str:
    if len(raw) > 12:
        return " ".join(_ONES_M[int(ch)] for ch in raw)
    return _number_words(int(raw))


def _int_repl(m) -> str:
    return f" {_num_part_words(m.group(0))} "


def _decimal_repl(m) -> str:
    return f" {_num_part_words(m.group(1))} целых {_num_part_words(m.group(2))} "


def _time_repl(m) -> str:
    hh, mm = m.group(1), m.group(2)
    hour = _number_words(int(hh))
    if mm == "00":
        return f" {hour} ноль ноль "
    minute = int(mm)
    if mm.startswith("0"):
        return f" {hour} ноль {_number_words(minute)} "
    return f" {hour} {_number_words(minute)} "


_LATIN_WORDS = {
    "wifi": "вай-фай", "wi-fi": "вай-фай", "bluetooth": "блютус", "google": "гугл",
    "youtube": "ютуб", "iphone": "айфон", "ipad": "айпад", "usb": "ю-эс-би",
    "ok": "окей", "okay": "окей", "telegram": "телеграм", "whatsapp": "ватсап",
    "sms": "эс-эм-эс", "gps": "джи-пи-эс", "gpt": "джи-пи-ти", "ai": "эй-ай",
    "http": "эйч-ти-ти-пи", "https": "эйч-ти-ти-пи-эс", "email": "имейл",
    "online": "онлайн", "offline": "офлайн", "app": "приложение", "smart": "смарт",
    "android": "андроид", "apple": "эппл", "windows": "виндовс", "linux": "линукс",
    "yandex": "яндекс", "alice": "алиса", "hd": "эйч-ди", "tv": "тэ-вэ",
    "led": "лэд", "pdf": "пэ-дэ-эф", "url": "ур-эл", "api": "эй-пи-ай",
    "cpu": "си-пи-ю", "gpu": "джи-пи-ю", "it": "ай-ти", "wi": "ви", "fi": "фай",
}
_LATIN_WORD_RE = re.compile(r"[A-Za-z]+(?:[-'’][A-Za-z]+)*")
_LATIN_TRANSLIT = (
    ("shch", "щ"), ("sch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"),
    ("ts", "ц"), ("ya", "я"), ("yu", "ю"), ("yo", "ё"), ("ye", "е"), ("ph", "ф"),
    ("th", "т"), ("ck", "к"), ("qu", "кв"), ("oo", "у"), ("ee", "и"), ("ea", "и"),
    ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"),
    ("h", "х"), ("i", "и"), ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"),
    ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"),
    ("v", "в"), ("w", "в"), ("x", "кс"), ("y", "и"), ("z", "з"),
)


def _translit_word(word: str) -> str:
    s = word.lower()
    out = []
    i = 0
    while i < len(s):
        ch = s[i]
        if not ch.isalpha():
            out.append(" ")
            i += 1
            continue
        for src, dst in _LATIN_TRANSLIT:
            if s.startswith(src, i):
                out.append(dst)
                i += len(src)
                break
        else:
            i += 1
    return "".join(out).strip()


def _latin_repl(m) -> str:
    word = m.group(0)
    key = word.lower()
    if key in _LATIN_WORDS:
        return f" {_LATIN_WORDS[key]} "
    translated = _translit_word(word)
    return f" {translated} " if translated else " "


_CYR_CONSONANTS = "бвгджзйклмнпрстфхцчшщъьБВГДЖЗЙКЛМНПРСТФХЦЧШЩЪЬ"
_CYR_VOWELS = "аеёиоуыэюяАЕЁИОУЫЭЮЯ"


def _replace_plus_marks(text: str) -> str:
    def repl(m):
        src = m.string
        i = m.start()
        prev = src[i - 1] if i > 0 else ""
        nxt = src[i + 1] if i + 1 < len(src) else ""
        if prev in _CYR_CONSONANTS and nxt in _CYR_VOWELS:
            return "+"
        return " плюс "

    return re.sub(r"\+", repl, text)


def _normalize_text(text: str) -> str:
    t = text or ""
    for ch in ("—", "–", "−", "‑", "‒", "―"):
        t = t.replace(ch, "-")
    for ch in ("«", "»", '"', "“", "”", "„", "'", "`", "’"):
        t = t.replace(ch, " ")
    t = t.replace("%", " процентов ").replace("№", " номер ")
    t = t.replace("&", " и ").replace("@", " собака ")
    # «+» между согласной и гласной — маркер ударения Silero v5
    # (Пак+едова), наружу слова он не произносится как «плюс».
    t = _replace_plus_marks(t)
    t = t.replace("=", " равно ").replace("#", " ")
    t = re.sub(r"[\[\](){}<>|/\\^$*_~]", " ", t)
    t = re.sub(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", _time_repl, t)
    t = re.sub(r"(?<!\d)(\d+)[.,](\d+)(?!\d)", _decimal_repl, t)
    t = re.sub(r"\d+", _int_repl, t)
    t = _LATIN_WORD_RE.sub(_latin_repl, t)
    return t


# ---------------------------------------------------------------------------
# Accentor (stress marks '+' in the format expected by Silero v5)
# ---------------------------------------------------------------------------

def _init_accentor():
    try:
        import silero_stress
    except Exception:
        return None

    for attr in ("load_accentor", "Accentor", "SileroStress"):
        obj = getattr(silero_stress, attr, None)
        if callable(obj):
            try:
                return obj()
            except TypeError:
                return obj
            except Exception:
                continue
    return None


accentor = _init_accentor()


def apply_stress(text: str) -> str:
    if accentor is None:
        return text
    try:
        if callable(accentor):
            res = accentor(text)
            if isinstance(res, str) and res.strip():
                return res
        for method_name in ("accentuate", "predict", "process", "stress"):
            fn = getattr(accentor, method_name, None)
            if callable(fn):
                res = fn(text)
                if isinstance(res, str) and res.strip():
                    return res
    except Exception:
        pass
    return text


class TTSRequest(BaseModel):
    text: str
    speaker: str = "default"
    format: str = "wav"
    # Prosody: rate 1.0 = обычный темп (0.65..1.55), pitch -0.25..+0.28,
    # expressiveness 0 = спокойно, 1 = обычная интонация, 2 = выразительная.
    rate: float = 1.0
    pitch: float = 0.0
    expressiveness: float = 1.0


RATE_MIN, RATE_MAX = 0.65, 1.55
PITCH_MIN, PITCH_MAX = -0.25, 0.28
EXPRESS_MIN, EXPRESS_MAX = 0.0, 2.0


def _clamp_float(value, default, lo, hi):
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = default
    if v != v:  # NaN
        v = default
    return max(lo, min(hi, v))


SILERO_VOICES = {"aidar", "baya", "kseniya", "xenia", "eugene"}
VOICE_TITLES = {
    "aidar": "Айдар (мужской)",
    "baya": "Бая (женский)",
    "kseniya": "Ксения (женский, по умолчанию)",
    "xenia": "Ксения xenia (женский)",
    "eugene": "Евгений (мужской)",
}

# Load the Silero v5_5_ru package once at startup: it takes seconds otherwise.
_model_lock = threading.Lock()
_synth_lock = threading.Lock()
_v5_pk = None
_tts_model = None
_v5_speakers = {}


def get_tts_model():
    """Loads Silero v5_5_ru (torch.package) from MODEL_PATH. Returns (model, speakers)."""
    global _v5_pk, _tts_model, _v5_speakers
    if _tts_model is None:
        with _model_lock:
            if _tts_model is None:
                imp = torch.package.PackageImporter(MODEL_PATH)
                big = imp.load_pickle("tts_models", "model")
                pk = big.packages[0]
                _v5_pk = pk
                _v5_speakers = dict(pk.speaker_to_ids[0])
                _tts_model = pk.models[0]
                _ensure_torch_threads()
    return _tts_model, _v5_speakers


def sanitize(text: str) -> str:
    text = (text or "").lower()
    text = _V5_ALLOWED_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    text = _SPACE_AFTER_PUNCT_RE.sub(r"\1 ", text)
    return _WS_RE.sub(" ", text).strip()


def _has_letters(text: str) -> bool:
    return any(ch.isalpha() or ch.isdigit() for ch in text)


def _split_by_words(text: str, max_len: int) -> list:
    chunks = []
    buf = ""
    for word in text.split(" "):
        word = word.strip()
        if not word:
            continue
        while len(word) > max_len:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(word[:max_len])
            word = word[max_len:]
        cand = f"{buf} {word}".strip() if buf else word
        if len(cand) <= max_len:
            buf = cand
        else:
            if buf:
                chunks.append(buf)
            buf = word
    if buf:
        chunks.append(buf)
    return chunks


def split_for_tts(text: str) -> list:
    """Split sanitized text into <=MAX_CHUNK pieces at sentence/clause edge."""
    if len(text) <= MAX_CHUNK:
        return [text]
    parts = [p.strip() for p in _SENT_SPLIT_RE.split(text) if p and p.strip()]
    chunks, current = [], ""
    for part in parts:
        if len(part) > MAX_CHUNK:
            clauses = [
                c.strip()
                for c in re.split(r"(?<=[,])\s+|(?<=[—–])\s+", part)
                if c and c.strip()
            ]
            if len(clauses) <= 1:
                pieces = _split_by_words(part, MAX_CHUNK)
            else:
                pieces = []
                for clause in clauses:
                    if len(clause) <= MAX_CHUNK:
                        pieces.append(clause)
                    else:
                        pieces.extend(_split_by_words(clause, MAX_CHUNK))
        else:
            pieces = [part]
        for piece in pieces:
            cand = f"{current} {piece}".strip() if current else piece
            if len(cand) <= MAX_CHUNK:
                current = cand
            else:
                if current:
                    chunks.append(current)
                current = piece
    if current:
        chunks.append(current)
    return [c for c in chunks if c]


_SSML_SENT_RE = re.compile(r"[^.!?…]+(?:[.!?…]+|$)")


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _split_sentences_ssml(text: str) -> list:
    parts = [m.group(0).strip() for m in _SSML_SENT_RE.finditer(text)]
    parts = [p for p in parts if p]
    return parts or ([text.strip()] if text.strip() else [])


def _fmt_pitch_pct(value: float) -> str:
    # Модель v5 трактует pitch без знака как понижение, поэтому всегда +/-.
    pct = int(round(value * 100))
    sign = "+" if pct >= 0 else "-"
    return f"{sign}{abs(pct)}%"


def build_ssml(text: str, rate: float = 1.0, pitch: float = 0.0,
               expressiveness: float = 1.0) -> str:
    """Собрать SSML для Silero v5_5_ru: темп/тон + автоинтонация.

    Вопросы звучат чуть выше и медленнее, восклицания — выше и бодрее,
    многоточие — с паузой; между предложениями вставляется пауза.
    """
    base_rate = _clamp_float(rate, 1.0, RATE_MIN, RATE_MAX)
    base_pitch = _clamp_float(pitch, 0.0, PITCH_MIN, PITCH_MAX)
    expr = _clamp_float(expressiveness, 1.0, EXPRESS_MIN, EXPRESS_MAX)
    sentences = _split_sentences_ssml(text)
    if not sentences:
        return "<speak></speak>"
    parts = []
    base_break = int(round(140 + 90 * expr))  # 230ms при обычной интонации
    for i, sent in enumerate(sentences):
        tail = sent.rstrip()
        s_rate = base_rate
        s_pitch = base_pitch
        extra_break = 0
        if tail.endswith("?"):
            s_rate *= 1.0 - 0.03 * expr
            s_pitch += 0.08 * expr
        elif "!" in tail[-2:]:
            s_rate *= 1.0 + 0.03 * expr
            s_pitch += 0.10 * expr
        elif tail.endswith("…") or tail.endswith("..."):
            s_rate *= 1.0 - 0.04 * expr
            s_pitch -= 0.02 * expr
            extra_break = int(round(120 * expr))
        s_rate = max(RATE_MIN, min(RATE_MAX, s_rate))
        s_pitch = max(PITCH_MIN, min(PITCH_MAX, s_pitch))
        parts.append(
            f'<prosody rate="{int(round(s_rate * 100))}%" '
            f'pitch="{_fmt_pitch_pct(s_pitch)}">{_xml_escape(sent)}</prosody>'
        )
        if i < len(sentences) - 1:
            pause = max(100, min(900, base_break + extra_break))
            parts.append(f' <break time="{pause}ms"/> ')
    return "<speak>" + "".join(parts) + "</speak>"


def _synthesize_chunk_ssml(ssml_text: str, speaker: str) -> np.ndarray:
    """Синтез через штатный apply_tts модели: ударения, ё, тип предложения
    (вопрос/восклицание) и SSML-prosody."""
    audio = _v5_pk.apply_tts(
        ssml_text=ssml_text, speaker=speaker, sample_rate=SAMPLE_RATE
    )
    if isinstance(audio, tuple):
        audio = audio[0]
    if hasattr(audio, "detach"):
        audio = audio.detach().cpu().numpy()
    return np.asarray(audio, dtype=np.float32).reshape(-1)


def _trim_silence_edge(audio: np.ndarray, leading: bool,
                       threshold: float = 0.004, keep: int = 1920) -> np.ndarray:
    """Срезать тишину на стыке склеиваемых чанков (оставляем ~40мс)."""
    if audio.size == 0:
        return audio
    loud = np.flatnonzero(np.abs(audio) > threshold)
    if loud.size == 0:
        return audio
    if leading:
        start = max(0, int(loud[0]) - keep)
        return audio[start:]
    end = min(audio.size, int(loud[-1]) + 1 + keep)
    return audio[:end]


def _synthesize_chunk(model, text: str, speaker_id: int) -> np.ndarray:
    """Fallback: ручной вызов модели (lowercase, stressed with '+')."""
    seq, _ = _v5_pk.preprocess_tacotron(text)
    seq = seq.unsqueeze(0)
    n = int(seq.shape[1])
    args = (
        seq,
        torch.LongTensor([int(speaker_id)]),
        SAMPLE_RATE,
        None,
        torch.ones(1, n),
        torch.ones(1, n),
        None,
        None,
        "cpu",
        -1,
        False,
        torch.zeros(1, n, dtype=torch.long),
        None,
    )
    with torch.no_grad():
        audio, _ = model(*args)
    return audio.detach().cpu().numpy().reshape(-1).astype(np.float32)


def _warmup_tts() -> None:
    """Предзагрузка модели + JIT-прогрев первым коротким синтезом (иначе первый
    реальный запрос тратит ~8-10 с на компиляцию графа)."""
    try:
        get_tts_model()
        _synthesize_chunk_ssml(
            build_ssml("привет", rate=1.0, pitch=0.0, expressiveness=1.0),
            DEFAULT_SPEAKER,
        )
    except Exception as exc:  # keep serving; first request will retry
        print(f"[warn] TTS warmup failed: {exc}", flush=True)


_warmup_tts()


def synthesize_raw_wav(text: str, out_wav_path: str, speaker: str = "default",
                       rate: float = 1.0, pitch: float = 0.0,
                       expressiveness: float = 1.0) -> None:
    selected_speaker = (speaker or "default").strip().lower()
    if selected_speaker not in SILERO_VOICES:
        selected_speaker = DEFAULT_SPEAKER

    normalized = _normalize_text(text or "")
    # Явные маркеры '+' из текста сохраняем (apply_tts доставит остальные
    # ударения и ё сам).
    clean = sanitize(normalized.lower())
    if not _has_letters(clean):
        # Nothing pronounceable (emoji/punctuation-only): emit 0.4s silence.
        sf.write(out_wav_path, np.zeros(int(SAMPLE_RATE * 0.4), dtype="float32"), SAMPLE_RATE)
        return

    _ensure_torch_threads()
    model, speakers = get_tts_model()
    speaker_id = speakers.get(selected_speaker, speakers.get(DEFAULT_SPEAKER, 2))
    rate = _clamp_float(rate, 1.0, RATE_MIN, RATE_MAX)
    pitch = _clamp_float(pitch, 0.0, PITCH_MIN, PITCH_MAX)
    expressiveness = _clamp_float(
        expressiveness, 1.0, EXPRESS_MIN, EXPRESS_MAX
    )
    pieces = []
    for chunk in split_for_tts(clean):
        if not _has_letters(chunk):
            continue
        try:
            ssml = build_ssml(
                chunk, rate=rate, pitch=pitch, expressiveness=expressiveness
            )
            pieces.append(_synthesize_chunk_ssml(ssml, selected_speaker))
        except Exception as exc:
            print(f"[warn] ssml synth failed: {exc!r} ({chunk[:60]!r})", flush=True)
            try:
                fallback_text = sanitize(apply_stress(chunk).lower())
                pieces.append(_synthesize_chunk(model, fallback_text, speaker_id))
            except Exception as exc2:
                print(f"[warn] chunk synth failed: {exc2!r} ({chunk[:60]!r})", flush=True)
    if not pieces:
        pieces = [np.zeros(int(SAMPLE_RATE * 0.4), dtype="float32")]
    # Внутренние стыки чанков не должны добавлять хвостовую/начальную тишину
    # модели по 0.15-0.25с: подрезаем края у промежуточных кусков.
    if len(pieces) > 1:
        trimmed = []
        for i, piece in enumerate(pieces):
            if i > 0:
                piece = _trim_silence_edge(piece, leading=True)
            if i < len(pieces) - 1:
                piece = _trim_silence_edge(piece, leading=False)
            trimmed.append(piece)
        pieces = trimmed
    sf.write(out_wav_path, np.concatenate(pieces), SAMPLE_RATE)


@app.get("/voices")
async def voices_endpoint():
    return {
        "voices": ["default", *sorted(SILERO_VOICES)],
        "default": DEFAULT_SPEAKER,
        "titles": VOICE_TITLES,
    }


@app.post("/tts")
def tts_endpoint(req: TTSRequest):
    # sync def: FastAPI выполняет синтез в thread-pool, не блокируя /voices и
    # health-check; _synth_lock сериализует доступ к общей модели.
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as raw_f:
        raw_wav = raw_f.name
    with tempfile.NamedTemporaryFile(suffix=f".{req.format}", delete=False) as eq_f:
        eq_out = eq_f.name

    try:
        try:
            with _synth_lock:
                synthesize_raw_wav(
                    req.text, raw_wav, req.speaker,
                    rate=req.rate, pitch=req.pitch,
                    expressiveness=req.expressiveness,
                )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"TTS synthesis failed: {exc}")
        cmd = [
            "ffmpeg", "-y", "-i", raw_wav,
            "-af", STUDIO_EQ_FILTER,
            "-ar", "24000", "-ac", "1",
        ]
        if req.format == "mp3":
            cmd += ["-b:a", "192k"]
        cmd.append(eq_out)

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(eq_out, "rb") as f:
            payload = f.read()

        media_type = "audio/mpeg" if req.format == "mp3" else "audio/wav"
        return Response(content=payload, media_type=media_type)
    finally:
        for p in (raw_wav, eq_out):
            if os.path.exists(p):
                os.remove(p)
