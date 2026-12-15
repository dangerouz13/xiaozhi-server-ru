import re

# --- Латиница -> кириллица для русской TTS (TeraTTS не выговаривает латиницу) ---
# Устоявшиеся варианты произношения часто встречающихся заимствований.
_LATIN_SPECIAL = {
    "GPT": "Джи-Пи-Ти",
    "ChatGPT": "Чат-Джи-Пи-Ти",
    "AI": "ай",
    "ChatGPT4": "Чат-Джи-Пи-Ти фор",
    "OpenAI": "Оупен-Эй-Ай",
    "DeepSeek": "Дипсик",
    "LLM": "Эл-Эл-Эм",
    "Google": "Гугл",
    "YouTube": "Ютуб",
    "Apple": "Эпл",
    "iPhone": "Айфон",
    "iPad": "Айпод",
    "MacBook": "МакБук",
    "Android": "Андроид",
    "Windows": "Виндовс",
    "Microsoft": "Микрософт",
    "Samsung": "Самсунг",
    "Xiaomi": "Ксяоми",
    "Huawei": "Хуавей",
    "Spotify": "Спотифай",
    "Telegram": "Телеграм",
    "WhatsApp": "Ватсап",
    "Instagram": "Инстаграм",
    "Facebook": "Фейсбук",
    "TikTok": "ТикТок",
    "Amazon": "Амазон",
    "Nvidia": "Энвидиа",
    "Python": "Пайтон",
    "JavaScript": "ДжаваСкрипт",
    "HTML": "Эйч-Ти-Эм-Эл",
    "HTTP": "Эйч-Ти-Ти-Пи",
    "URL": "ю-ар-эл",
    "WiFi": "Вай-фай",
    "Bluetooth": "Блутус",
    "OK": "о-кэй",
    "GPS": "Джи-Пи-Эс",
    "USB": "ю-эс-би",
    "CPU": "Ц-П-У",
    "Chrome": "Хром",
    "Firefox": "Файрфокс",
    "Tesla": "Тесла",
    "Toyota": "Тойота",
    "BMW": "БМВ",
    "LED": "Эл-И-Ди",
    "OZON": "Озон",
}

# Буквенный fallback: читаем латиницу по-английски, но кириллицей.
_LATIN_LETTERS = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г",
    "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н",
    "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
    "v": "в", "w": "у", "x": "кс", "y": "и", "z": "з",
}

_LATIN_SPECIAL_KEYS = sorted(_LATIN_SPECIAL, key=len, reverse=True)
_LATIN_SPECIAL_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(re.escape(k) for k in _LATIN_SPECIAL_KEYS) + r")(?![a-z])",
)
_LATIN_RUN_RE = re.compile(r"[A-Za-z]{2,}")


def _transliterate_run(run: str) -> str:
    out = []
    for ch in run.lower():
        out.append(_LATIN_LETTERS.get(ch, ""))
    word = "".join(out)
    if run[:1].isupper():
        word = word.capitalize()
    return word


def latinize_to_cyrillic(text: str) -> str:
    """Заменяет латинские слова кириллической транслитерацией (для TTS)."""
    if not text or not re.search(r"[A-Za-z]", text):
        return text
    s = _LATIN_SPECIAL_RE.sub(lambda m: _LATIN_SPECIAL[m.group(1)], text)
    s = _LATIN_RUN_RE.sub(lambda m: _transliterate_run(m.group(0)), s)
    return s


_UNITS = {
    0: "ноль",
    1: "один",
    2: "два",
    3: "три",
    4: "четыре",
    5: "пять",
    6: "шесть",
    7: "семь",
    8: "восемь",
    9: "девять",
    10: "десять",
    11: "одиннадцать",
    12: "двенадцать",
    13: "тринадцать",
    14: "четырнадцать",
    15: "пятнадцать",
    16: "шестнадцать",
    17: "семнадцать",
    18: "восемнадцать",
    19: "девятнадцать",
}

_UNITS_FEM = {
    1: "одна",
    2: "две",
}

_TENS = {
    20: "двадцать",
    30: "тридцать",
    40: "сорок",
    50: "пятьдесят",
    60: "шестьдесят",
    70: "семьдесят",
    80: "восемьдесят",
    90: "девяносто",
}

_HUNDREDS = {
    100: "сто",
    200: "двести",
    300: "триста",
    400: "четыреста",
    500: "пятьсот",
    600: "шестьсот",
    700: "семьсот",
    800: "восемьсот",
    900: "девятьсот",
}


def _int_to_ru(n: int, feminine: bool = False) -> str:
    if n < 0:
        return "минус " + _int_to_ru(-n, feminine=feminine)
    if n < 20:
        if feminine and n in _UNITS_FEM:
            return _UNITS_FEM[n]
        return _UNITS[n]
    if n < 100:
        tens = (n // 10) * 10
        rem = n % 10
        if rem == 0:
            return _TENS[tens]
        return f"{_TENS[tens]} {_int_to_ru(rem, feminine=feminine)}"
    if n < 1000:
        hunds = (n // 100) * 100
        rem = n % 100
        if rem == 0:
            return _HUNDREDS[hunds]
        return f"{_HUNDREDS[hunds]} {_int_to_ru(rem, feminine=feminine)}"
    if n < 1_000_000:
        thousands = n // 1000
        rem = n % 1000
        t_words = _int_to_ru(thousands, feminine=True)
        last_two = thousands % 100
        last_one = thousands % 10
        if 11 <= last_two <= 14:
            t_form = "тысяч"
        elif last_one == 1:
            t_form = "тысяча"
        elif last_one in (2, 3, 4):
            t_form = "тысячи"
        else:
            t_form = "тысяч"
        res = f"{t_words} {t_form}"
        if rem:
            res += " " + _int_to_ru(rem, feminine=feminine)
        return res
    return str(n)


def _degree_word(val: int) -> str:
    abs_v = abs(val) % 100
    last1 = abs_v % 10
    if 11 <= abs_v <= 14:
        return "градусов"
    if last1 == 1:
        return "градус"
    if last1 in (2, 3, 4):
        return "градуса"
    return "градусов"


def _tenth_word(frac_str: str) -> str:
    if len(frac_str) == 1:
        v = int(frac_str) % 100
        last1 = v % 10
        if 11 <= v <= 14:
            return "десятых"
        if last1 == 1:
            return "десятая"
        if last1 in (2, 3, 4):
            return "десятых"
        return "десятых"
    if len(frac_str) == 2:
        v = int(frac_str) % 100
        last1 = v % 10
        if 11 <= v <= 14:
            return "сотых"
        if last1 == 1:
            return "сотая"
        return "сотых"
    return "десятых"


def normalize_ru_tts_text(text: str) -> str:
    if not text:
        return text

    s = str(text)
    s = s.replace("±", " плюс-минус ")
    s = s.replace("−", "-").replace("–", "-").replace("—", " - ")

    # Температура вида +1°, -3°, 2.5°
    def _repl_deg(m: re.Match) -> str:
        sign_raw = m.group(1) or ""
        num_raw = m.group(2).replace(",", ".")
        parts = []
        if sign_raw == "+":
            parts.append("плюс")
        elif sign_raw == "-":
            parts.append("минус")

        if "." in num_raw:
            int_s, frac_s = num_raw.split(".", 1)
            int_v = int(int_s)
            parts.append(_int_to_ru(int_v, feminine=True))
            parts.append("целых")
            parts.append(_int_to_ru(int(frac_s), feminine=True))
            parts.append(_tenth_word(frac_s))
            deg_ref = int_v
        else:
            int_v = int(num_raw)
            parts.append(_int_to_ru(int_v, feminine=False))
            deg_ref = int_v

        parts.append(_degree_word(deg_ref))
        return " ".join(parts)

    s = re.sub(r"([+-]?)\s*(\d+(?:[.,]\d+)?)\s*°", _repl_deg, s)
    s = s.replace("°", " градус ")

    # Десятичные дроби: 2.6 или 2,6
    def _repl_float(m: re.Match) -> str:
        sign_raw = m.group(1) or ""
        int_s = m.group(2)
        frac_s = m.group(3)
        parts = []
        if sign_raw == "-":
            parts.append("минус")
        elif sign_raw == "+":
            parts.append("плюс")
        int_v = int(int_s)
        parts.append(_int_to_ru(int_v, feminine=True))
        parts.append("целых")
        parts.append(_int_to_ru(int(frac_s), feminine=True))
        parts.append(_tenth_word(frac_s))
        return " ".join(parts)

    s = re.sub(r"(?<![а-яёa-z0-9])([+-]?)(\d+)[.,](\d+)(?![а-яёa-z0-9])", _repl_float, s, flags=re.IGNORECASE)

    # Целые числа со знаком + или -
    def _repl_signed_int(m: re.Match) -> str:
        sign_raw = m.group(1)
        val = int(m.group(2))
        prefix = "плюс " if sign_raw == "+" else "минус "
        return prefix + _int_to_ru(val, feminine=False)

    s = re.sub(r"(?<![а-яёa-z0-9])([+-])(\d+)(?![а-яёa-z0-9])", _repl_signed_int, s, flags=re.IGNORECASE)

    # Обычные целые числа
    def _repl_int(m: re.Match) -> str:
        val = int(m.group(0))
        if val <= 999999:
            return _int_to_ru(val, feminine=False)
        return m.group(0)

    s = re.sub(r"(?<![а-яёa-z0-9])\d+(?![а-яёa-z0-9])", _repl_int, s, flags=re.IGNORECASE)

    # Оставшиеся знаки + перед словами
    s = re.sub(r"\s*\+\s*", " плюс ", s)
    # Латинские слова (Google, ChatGPT, ...) TeraTTS не произносит — транслит
    s = latinize_to_cyrillic(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s
