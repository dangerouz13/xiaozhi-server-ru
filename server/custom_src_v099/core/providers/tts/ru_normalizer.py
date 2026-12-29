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
    # IT/технические аббревиатуры: читаем по названиям букв, а не «апи/впн».
    "API": "Эй-Пи-Ай",
    "SDK": "Эс-Ди-Кей",
    "VPN": "Вэ-Пэ-Эн",
    "DNS": "Ди-Эн-Эс",
    "IP": "Ай-Пи",
    "TCP": "Ти-Си-Пи",
    "UDP": "Ю-Ди-Пи",
    "SSH": "Эс-Эс-Эйч",
    "FTP": "Эф-Ти-Пи",
    "HTTPS": "Эйч-Ти-Ти-Пи-Эс",
    "CSS": "Си-Эс-Эс",
    "JS": "Джей-Эс",
    "JSON": "Джейсон",
    "XML": "Экс-Эм-Эл",
    "SQL": "Эс-Кью-Эл",
    "PDF": "Пэ-Дэ-Эф",
    "CSV": "Си-Эс-Ви",
    "ZIP": "Зип",
    "RAM": "Рэм",
    "ROM": "Ром",
    "GPU": "Джи-Пи-Ю",
    "SSD": "Эс-Эс-Ди",
    "HDD": "Эйч-Ди-Ди",
    "LCD": "Эл-Си-Ди",
    "OLED": "Оу-Эл-И-Ди",
    "IT": "Ай-Ти",
    "HR": "Эйч-Ар",
    "PR": "Пи-Ар",
    "CEO": "Си-И-О",
    "ID": "Ай-Ди",
    "SMS": "Эс-Эм-Эс",
    "MMS": "Эм-Эм-Эс",
    "CRM": "Си-Ар-Эм",
    "ERP": "И-Ар-Пи",
    "SEO": "Эс-И-О",
    "PIN": "Пин",
    "FAQ": "Эф-Эй-Кью",
    "Wi-Fi": "Вай-фай",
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
    r"(?<![A-Za-z])(" + "|".join(re.escape(k) for k in _LATIN_SPECIAL_KEYS) + r")(?![A-Za-z])",
    flags=re.IGNORECASE,
)
_LATIN_RUN_RE = re.compile(r"[A-Za-z]{2,}")

# --- Русские сокращения и аббревиатуры: раскрываем в произносимый текст ---
_RU_ABBREV = {
    "т.е.": "то есть",
    "т. е.": "то есть",
    "т.д.": "так далее",
    "т. д.": "так далее",
    "т.п.": "тому подобное",
    "т. п.": "тому подобное",
    "т.к.": "так как",
    "т. к.": "так как",
    "т.н.": "так называемый",
    "т. н.": "так называемый",
    "и др.": "и другие",
    "и пр.": "и прочее",
    "ул.": "улица",
    "кв.": "квартира",
    "им.": "имени",
    "обл.": "область",
    "пос.": "посёлок",
    "дер.": "деревня",
    "проф.": "профессор",
    "акад.": "академик",
    "доц.": "доцент",
    "руб.": "рублей",
    "коп.": "копеек",
    "долл.": "долларов",
    "тыс.": "тысяч",
    "млн.": "миллионов",
    "млрд.": "миллиардов",
    "гг.": "годов",
    "вв.": "веков",
}

# Устоявшиеся буквенные аббревиатуры: Silero иначе читает их как слово
# («мчс», «огэ» -> «ага»). ВУЗ/МИД/ГОСТ и т.п. уже читаются словом — их не трогаем.
_RU_ACRONYMS = {
    "МЧС": "эм-че-эс",
    "РЖД": "эр-же-дэ",
    "ЕГЭ": "е-гэ",
    "ОГЭ": "о-гэ",
    "РФ": "эр-эф",
    "СССР": "эс-эс-эс-эр",
    "СНГ": "эс-эн-гэ",
    "ФСБ": "эф-эс-бэ",
    "МВД": "эм-вэ-дэ",
    "ЦБ": "цэ-бэ",
    "ЖКХ": "же-ка-ха",
    "ДТП": "дэ-тэ-пэ",
    "НДС": "эн-дэ-эс",
    "ПДД": "пэ-дэ-дэ",
    "МФЦ": "эм-эф-цэ",
    "МГУ": "эм-гэ-у",
    "США": "сэ-шэ-а",
    "ОАЭ": "о-а-э",
    "КНР": "ка-эн-эр",
    "ООН": "о-о-эн",
}

_ABBREV_KEYS = sorted(_RU_ABBREV, key=len, reverse=True)
_ABBREV_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])(" + "|".join(re.escape(k) for k in _ABBREV_KEYS) + r")(?![А-Яа-яЁёA-Za-z])",
    flags=re.IGNORECASE,
)
_ACRONYM_KEYS = sorted(_RU_ACRONYMS, key=len, reverse=True)
_ACRONYM_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])(" + "|".join(re.escape(k) for k in _ACRONYM_KEYS) + r")(?![А-Яа-яЁёA-Za-z])",
    flags=re.IGNORECASE,
)

# Русские названия букв для побуквенного чтения аббревиатур без гласных
# (КГ, СМС, ДНК, КПД, ...). Silero иначе «проглатывает» такую аббревиатуру.
_RU_LETTER_NAMES = {
    "А": "а", "Б": "бэ", "В": "вэ", "Г": "гэ", "Д": "дэ", "Е": "е",
    "Ё": "ё", "Ж": "же", "З": "зэ", "И": "и", "Й": "и-краткое",
    "К": "ка", "Л": "эл", "М": "эм", "Н": "эн", "О": "о", "П": "пэ",
    "Р": "эр", "С": "эс", "Т": "тэ", "У": "у", "Ф": "эф", "Х": "ха",
    "Ц": "цэ", "Ч": "че", "Ш": "ша", "Щ": "ща", "Ъ": "твёрдый знак",
    "Ы": "ы", "Ь": "мягкий знак", "Э": "э", "Ю": "ю", "Я": "я",
}
_RU_VOWELS = set("АЕЁИОУЫЭЮЯ")
# Только заглавные кириллические 2-5 букв без гласных; слова вроде ВУЗ/МИД/
# ГОСТ/ТАСС содержат гласные и сюда не попадают.
_CONS_ACRONYM_RE = re.compile(r"(?<![А-Яа-яЁёA-Za-z])([А-ЯЁ]{2,5})(?![А-Яа-яЁёA-Za-z])")


def _spell_consonant_acronym(m: re.Match) -> str:
    word = m.group(1)
    if any(ch in _RU_VOWELS for ch in word):
        return word
    return "-".join(_RU_LETTER_NAMES.get(ch, ch) for ch in word)

# Частые слова с «ё», где Silero может ошибиться без явной буквы.
_YO_WORDS = {
    "еще": "ещё",
    "ее": "её",
    "свекла": "свёкла",
    "свеклы": "свёклы",
    "свеклу": "свёклу",
    "свекле": "свёкле",
    "свеклой": "свёклой",
    "свекольный": "свёкольный",
    "новорожденный": "новорождённый",
    "ученый": "учёный",
    "черный": "чёрный",
    "желтый": "жёлтый",
    "теплый": "тёплый",
    "легкий": "лёгкий",
    "темный": "тёмный",
    "зеленый": "зелёный",
    "веселый": "весёлый",
    "далекий": "далёкий",
    "осужденный": "осуждённый",
    "приведенный": "приведённый",
    "включенный": "включённый",
    "отключенный": "отключённый",
    "заключенный": "заключённый",
}
_YO_KEYS = sorted(_YO_WORDS, key=len, reverse=True)
_YO_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z])(" + "|".join(re.escape(k) for k in _YO_KEYS) + r")(?![А-Яа-яЁёA-Za-z])",
    flags=re.IGNORECASE,
)


def _ru_plural(num_raw: str, forms: tuple) -> str:
    if "," in num_raw or "." in num_raw:
        return forms[1]
    v = abs(int(num_raw)) % 100
    last = v % 10
    if 11 <= v <= 14 or last == 0 or last >= 5:
        return forms[2]
    if last == 1:
        return forms[0]
    return forms[1]


def _expand_abbreviations(text: str) -> str:
    if not text:
        return text
    s = _ABBREV_RE.sub(lambda m: _RU_ABBREV[m.group(1).lower()], text)
    s = _ACRONYM_RE.sub(lambda m: _RU_ACRONYMS[m.group(1).upper()], s)
    s = _CONS_ACRONYM_RE.sub(_spell_consonant_acronym, s)
    s = _YO_RE.sub(lambda m: _YO_WORDS[m.group(1).lower()], s)
    return s


def _apply_stress_overrides(text: str) -> str:
    """Явные ударения для слов, где авто-стрессор ошибается.

    Формат Silero: «+» перед ударной гласной. Silero-Stress и модель
    сохраняют уже расставленные «+», поэтому переопределяем точечно.
    """
    if not text:
        return text
    s = text
    s = re.sub(r"(?<![А-Яа-яЁё])обеспеч", "обесп+еч", s, flags=re.IGNORECASE)
    s = re.sub(r"щавел", "щав+ел", s, flags=re.IGNORECASE)
    s = re.sub(r"красив", "крас+ив", s, flags=re.IGNORECASE)
    s = re.sub(r"одновремен", "одновр+емен", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<![А-Яа-яЁё])мастерски(?![А-Яа-яЁё])", "мастерск+и", s, flags=re.IGNORECASE)
    # «начала» как глагол прошедшего времени: она начала́ (не на́чала/нача́ла).
    s = re.sub(
        r"\b(она|я|ты|мы|вы|они|оно)\s+начала\b",
        lambda m: m.group(1) + " начал+а",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"\bначала\s+(?=[А-Яа-яЁё]+ть\b)",
        "начал+а ",
        s,
        flags=re.IGNORECASE,
    )
    return s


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


_CYR_CONSONANTS = "бвгджзйклмнпрстфхцчшщъьБВГДЖЗЙКЛМНПРСТФХЦЧШЩЪЬ"
_CYR_VOWELS = "аеёиоуыэюяАЕЁИОУЫЭЮЯ"
_STRESS_MARK_RE = re.compile(
    r"(?<=[" + _CYR_CONSONANTS + r"])\+(?=[" + _CYR_VOWELS + r"])"
)


def strip_stress_marks(text: str) -> str:
    """Убрать маркеры ударения Silero («+» между согласной и гласной)."""
    if not text:
        return text
    return _STRESS_MARK_RE.sub("", str(text))


def normalize_ru_tts_text(text: str) -> str:
    if not text:
        return text

    s = str(text)
    s = s.replace("±", " плюс-минус ")
    s = s.replace("−", "-").replace("–", "-").replace("—", " - ")

    # Температура вида +1°, -3°, 2.5°
    def _repl_deg(m: re.Match) -> str:
        sign_raw = (m.group(1) or "").strip()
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

    s = re.sub(r"([+-]\s*)?(\d+(?:[.,]\d+)?)\s*°", _repl_deg, s)
    s = s.replace("°", " градус ")

    # Проценты, валюта, номер — до преобразования чисел в слова.
    s = re.sub(
        r"(?<![а-яёa-z0-9])(\d+(?:[.,]\d+)?)\s*%",
        lambda m: m.group(1) + " " + _ru_plural(m.group(1), ("процент", "процента", "процентов")),
        s,
        flags=re.IGNORECASE,
    )
    _CURRENCIES = (
        ("₽", ("рубль", "рубля", "рублей")),
        ("$", ("доллар", "доллара", "долларов")),
        ("€", ("евро", "евро", "евро")),
    )
    for sym, forms in _CURRENCIES:
        escaped = re.escape(sym)
        s = re.sub(
            r"(?<![а-яёa-z0-9])(\d+(?:[.,]\d+)?)\s*" + escaped,
            lambda m, f=forms: m.group(1) + " " + _ru_plural(m.group(1), f),
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(
            escaped + r"\s*(\d+(?:[.,]\d+)?)",
            lambda m, f=forms: m.group(1) + " " + _ru_plural(m.group(1), f),
            s,
            flags=re.IGNORECASE,
        )
    s = re.sub(r"№\s*", " номер ", s)
    # Рубли с точкой/без и единицы измерения после числа.
    s = re.sub(
        r"(?<![а-яёa-z0-9])(\d+(?:[.,]\d+)?)\s*руб\.?(?![а-яёa-z0-9])",
        lambda m: m.group(1) + " " + _ru_plural(m.group(1), ("рубль", "рубля", "рублей")),
        s,
        flags=re.IGNORECASE,
    )
    _UNITS = {
        "кг": ("килограмм", "килограмма", "килограммов"),
        "км": ("километр", "километра", "километров"),
        "см": ("сантиметр", "сантиметра", "сантиметров"),
        "мм": ("миллиметр", "миллиметра", "миллиметров"),
        "мл": ("миллилитр", "миллилитра", "миллилитров"),
        "м": ("метр", "метра", "метров"),
        "л": ("литр", "литра", "литров"),
    }
    units_re = "|".join(sorted((re.escape(k) for k in _UNITS), key=len, reverse=True))
    s = re.sub(
        r"(?<![а-яёa-z0-9])(\d+(?:[.,]\d+)?)\s*(" + units_re + r")(?![а-яёa-z0-9])",
        lambda m: m.group(1) + " " + _ru_plural(m.group(1), _UNITS[m.group(2).lower()]),
        s,
        flags=re.IGNORECASE,
    )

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

    # Сокращения и аббревиатуры раскрываем до латиницы
    s = _expand_abbreviations(s)

    # Оставшиеся «+»: маркер ударения (согласная + гласная, Пак+едова)
    # сохраняем для Silero v5, все прочие (2+2, +5) — это «плюс».
    def _plus_repl(m: re.Match) -> str:
        src = m.string
        i = m.start()
        prev = src[i - 1] if i > 0 else ""
        nxt = src[i + 1] if i + 1 < len(src) else ""
        if prev in _CYR_CONSONANTS and nxt in _CYR_VOWELS:
            return "+"
        return " плюс "

    s = re.sub(r"\+", _plus_repl, s)
    # Латинские слова (Google, ChatGPT, ...) TeraTTS не произносит — транслит
    s = latinize_to_cyrillic(s)
    # Точечные исправления ударений
    s = _apply_stress_overrides(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s
