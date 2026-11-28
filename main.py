import asyncio
from datetime import datetime, timedelta, timezone
import html
import os
import re
import sqlite3
import urllib.parse
import xml.etree.ElementTree as ET
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv
from groq import Groq
import httpx
from tavily import TavilyClient

load_dotenv()

bot = Bot(token=(os.getenv("BOT_TOKEN") or "").strip())
dp = Dispatcher()

tavily_key = (os.getenv("TAVILY_API_KEY") or "").strip()
tavily_client = TavilyClient(api_key=tavily_key) if tavily_key else None

groq_client = Groq(
    api_key=(os.getenv("GROQ_API_KEY") or "").strip(),
    http_client=httpx.Client(),
)

user_sports = {}

# ================= БАЗА ДАННЫХ БАЛАНСОВ =================
db_conn = sqlite3.connect("bot_database.db")
db_cur = db_conn.cursor()
db_cur.execute(
    "CREATE TABLE IF NOT EXISTS users ("
    "user_id INTEGER PRIMARY KEY, "
    "balance INTEGER DEFAULT 2, "
    "used INTEGER DEFAULT 0)"
)
db_cur.execute(
    "CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)"
)
db_conn.commit()


def get_config(key: str, default: str = "") -> str:
    db_cur.execute("SELECT value FROM config WHERE key = ?", (key,))
    row = db_cur.fetchone()
    return row[0] if row else default


def set_config(key: str, value: str):
    db_cur.execute(
        "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
        (key, value),
    )
    db_conn.commit()


def get_user_data(user_id: int) -> tuple:
    db_cur.execute(
        "SELECT balance, used FROM users WHERE user_id = ?", (user_id,)
    )
    row = db_cur.fetchone()
    if not row:
        db_cur.execute(
            "INSERT INTO users (user_id, balance, used) VALUES (?, 2, 0)",
            (user_id,),
        )
        db_conn.commit()
        return 2, 0
    return row[0], row[1]


def change_balance(user_id: int, delta: int, count_used: bool = False):
    bal, used = get_user_data(user_id)
    new_bal = max(0, bal + delta)
    new_used = used + (1 if count_used else 0)
    db_cur.execute(
        "UPDATE users SET balance = ?, used = ? WHERE user_id = ?",
        (new_bal, new_used, user_id),
    )
    db_conn.commit()
    return new_bal


def is_admin(user_id: int) -> bool:
    saved_admin = get_config("admin_id", "")
    return str(user_id) == saved_admin


# ================= ФИЛЬТРАЦИЯ СООБЩЕНИЙ =================
GREETINGS_SET = {
    "привет",
    "здравствуйте",
    "здравствуй",
    "здарова",
    "здорово",
    "ку",
    "хай",
    "хеллоу",
    "hello",
    "hi",
    "добрый день",
    "добрый вечер",
    "доброе утро",
    "приветик",
    "салам",
    "как дела",
    "что ты умеешь",
    "помощь",
    "инфо",
    "начать",
    "старт",
    "бот",
    "эй",
    "алло",
    "тест",
    "проверка",
}

BAD_ROOTS = [
    "хуй",
    "хуе",
    "хуя",
    "хуи",
    "пизд",
    "ебат",
    "ебал",
    "ебан",
    "ебл",
    "ебн",
    "бляд",
    "блят",
    "бля",
    "сука",
    "суки",
    "гандон",
    "гондон",
    "мудак",
    "мудил",
    "пидор",
    "пидар",
    "педик",
    "залуп",
    "шлюх",
    "шалав",
    "долбоеб",
    "долбаеб",
    "уеб",
    "охуе",
    "ахуе",
    "нихуя",
    "нахуй",
    "похуй",
    "чмо",
    "дебил",
    "даун",
    "идиот",
    "кретин",
    "урод",
    "тварь",
    "мразь",
    "жопа",
    "жопу",
    "срака",
    "говно",
    "дерьмо",
    "ссан",
    "сран",
    "fuck",
    "shit",
    "bitch",
]


def pre_check_user_text(text: str) -> str:
    clean = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    clean_single = re.sub(r"\s+", " ", clean)
    words = clean_single.split()

    if not words:
        return (
            "⚠️ Пожалуйста, напишите названия двух команд или игроков "
            "(например: Арсенал - Челси)."
        )

    for w in words:
        for bad in BAD_ROOTS:
            if bad in w:
                return (
                    "⛔ Пожалуйста, общайтесь корректно и без нецензурной "
                    "лексики!\n✍️ Введите реальное название матча."
                )

    if clean_single in GREETINGS_SET or (
        len(words) <= 2 and words[0] in GREETINGS_SET
    ):
        return (
            "👋 Привет! Я готов сделать аналитику актуального матча.\n\n"
            "📌 Чтобы получить прогноз:\n"
            "1️⃣ Напиши двух соперников, которые играют в ближайшее время\n"
            "2️⃣ Или просто пришли ссылку на матч с сайта букмекера!"
        )

    if len(words) < 2 or len(clean_single) < 5:
        return (
            "⚠️ Для анализа нужно указать ДВУХ соперников!\n\n"
            "✍️ Напишите их в формате: Команда 1 - Команда 2\n"
            "Например: Арсенал - Челси или Джокович - Алькарас."
        )

    if re.search(r"(.)\1{4,}", clean_single):
        return (
            "⚠️ Похоже на случайный набор букв.\n"
            "Пожалуйста, введите реальные названия команд или спортсменов!"
        )

    return "OK"


# ================= КЛАВИАТУРЫ =================
sport_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="👤 Мой баланс"),
            KeyboardButton(text="💳 Купить запросы"),
        ],
        [KeyboardButton(text="⚽ Футбол"), KeyboardButton(text="🏒 Хоккей")],
        [
            KeyboardButton(text="🏐 Волейбол"),
            KeyboardButton(text="🎮 Киберспорт"),
        ],
        [KeyboardButton(text="🏀 Баскетбол"), KeyboardButton(text="🎾 Теннис")],
        [KeyboardButton(text="🥊 ММА")],
    ],
    resize_keyboard=True,
    one_time_keyboard=False,
)


def get_shop_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔹 1 запрос — 50 ₽",
                    callback_data="pack_1_50_25",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔸 5 запросов — 250 ₽",
                    callback_data="pack_5_250_125",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎁 10 + 2 в подарок (12 шт.) — 500 ₽",
                    callback_data="pack_12_500_250",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔥 25 + 5 в подарок (30 шт.) — 1000 ₽",
                    callback_data="pack_30_1000_500",
                )
            ],
        ]
    )


# ================= ИИ И ПОИСК =================
def get_working_models() -> list:
    preferred = [
        "llama-3.3-70b-versatile",
        "qwen/qwen3-32b",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "llama-3.1-8b-instant",
    ]
    try:
        models_data = groq_client.models.list()
        server_models = []
        skip_words = [
            "whisper",
            "guard",
            "tts",
            "orpheus",
            "playai",
            "embed",
            "allam",
        ]
        for m in models_data.data:
            m_id = m.id
            if not any(w in m_id.lower() for w in skip_words):
                server_models.append(m_id)

        final_list = [m for m in preferred if m in server_models]
        for m in server_models:
            if m not in final_list:
                final_list.append(m)
        return final_list if final_list else preferred
    except Exception:
        return preferred


def ask_groq(system_msg: str, user_msg: str, max_tok: int = 1800) -> str:
    models_to_try = get_working_models()
    last_error = ""
    for model_name in models_to_try:
        try:
            response = groq_client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": user_msg},
                ],
                temperature=0.1,
                max_tokens=max_tok,
            )
            result = response.choices[0].message.content or ""
            result = re.sub(
                r"<think>.*?</think>", "", result, flags=re.DOTALL
            ).strip()
            if result:
                return result
        except Exception as e:
            last_error = str(e)
    return f"Ошибка генерации: {last_error}"


def check_both_teams_in_text(team1: str, team2: str, text_block: str) -> bool:
    """
    Проверяет, упоминаются ли ОБЕ команды одновременно в одном заголовке
    или абзаце (чтобы отсеять новости, где команды играют с другими).
    """
    t1_words = [w for w in re.split(r"\W+", team1.lower()) if len(w) >= 3]
    t2_words = [w for w in re.split(r"\W+", team2.lower()) if len(w) >= 3]
    if not t1_words or not t2_words:
        return True

    t1_key = t1_words[0][:4]
    t2_key = t2_words[0][:4]

    for line in text_block.lower().splitlines():
        if t1_key in line and t2_key in line:
            return True
    return False


async def search_fresh_schedule(team1: str, team2: str) -> str:
    """
    Ищет свежие анонсы и прогнозы строго для пары (team1 и team2 вместе)
    за последние 4 дня.
    """
    info = ""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    pair_exact = f'"{team1}" "{team2}"'

    rss_queries = [
        (f"{pair_exact} прогноз when:4d", "ru", "RU"),
        (f"{team1} {team2} прогноз матча when:3d", "ru", "RU"),
        (f"{team1} {team2} match prediction when:3d", "en", "US"),
    ]

    async with httpx.AsyncClient(
        headers=headers, follow_redirects=True, timeout=12.0
    ) as client:
        for q, hl, gl in rss_queries:
            try:
                eq = urllib.parse.quote(q)
                g_url = (
                    f"https://news.google.com/rss/search"
                    f"?q={eq}&hl={hl}&gl={gl}&ceid={gl}:{hl}"
                )
                resp = await client.get(g_url)
                if resp.status_code == 200:
                    root = ET.fromstring(resp.text)
                    for item in root.findall(".//item")[:6]:
                        title = item.findtext("title", "")
                        pub = item.findtext("pubDate", "")
                        raw_d = html.unescape(item.findtext("description", ""))
                        desc = re.sub(r"<[^>]+>", "", raw_d)
                        combined = f"{title} — {desc}"
                        # Берем новость ТОЛЬКО если обе команды есть в ней одновременно!
                        if check_both_teams_in_text(team1, team2, combined):
                            info += f"[Анонс от {pub}]: {title} | {desc}\n"
            except Exception:
                pass

        try:
            eq = urllib.parse.quote(f'"{team1}" "{team2}" прогноз дата матча')
            b_url = f"https://www.bing.com/search?q={eq}&format=rss"
            resp = await client.get(b_url)
            if resp.status_code == 200:
                root = ET.fromstring(resp.text)
                for item in root.findall(".//item")[:5]:
                    title = item.findtext("title", "")
                    desc = item.findtext("description", "")
                    combined = f"{title} — {desc}"
                    if check_both_teams_in_text(team1, team2, combined):
                        info += f"[Линия/Прогноз]: {title} — {desc}\n"
        except Exception:
            pass

    return info


async def detect_real_sport_and_teams(
    raw_input: str, hinted_sport: str
) -> dict:
    msk_tz = timezone(timedelta(hours=3))
    now_dt = datetime.now(msk_tz)
    now_str = now_dt.strftime("%d.%m.%Y")

    # Шаг 1. Сначала просим ИИ выделить 2 команды и проверить, существуют ли они вообще
    split_prompt = (
        f"Запрос пользователя: '{raw_input}'\n"
        "1. Проверь, существуют ли обе эти команды/спортсмена в реальном "
        "профессиональном спорте или киберспорте.\n"
        "2. Если хотя бы одна команда выдуманная, это спам или введена "
        "только одна команда — ответь СУЩЕСТВУЮТ: NO.\n"
        "Ответь СТРОГО в 4 строки:\n"
        "СУЩЕСТВУЮТ: [YES или NO]\n"
        "КОМАНДА1: [Название 1]\n"
        "КОМАНДА2: [Название 2]\n"
        "СПОРТ: [футбол / хоккей / баскетбол / теннис / волейбол / "
        "киберспорт (CS2) / киберспорт (Dota 2) / ММА]"
    )
    split_ans = ask_groq(
        "Ты эксперт спорта и киберспорта.", split_prompt, max_tok=120
    )

    exists = False
    t1, t2 = "", ""
    detected_sport = (
        hinted_sport if hinted_sport and hinted_sport != "авто" else "спорт"
    )

    for line in split_ans.splitlines():
        up = line.upper()
        if "СУЩЕСТВУЮТ:" in up and "YES" in up:
            exists = True
        elif "КОМАНДА1:" in up:
            t1 = line.split(":", 1)[1].strip().strip('"\'[]')
        elif "КОМАНДА2:" in up:
            t2 = line.split(":", 1)[1].strip().strip('"\'[]')
        elif "СПОРТ:" in up:
            detected_sport = line.split(":", 1)[1].strip().strip('"\'[]')

    if not exists or not t1 or not t2 or t1.lower() == t2.lower():
        return {
            "status": "FAKE",
            "match_name": raw_input,
            "sport": detected_sport,
            "match_date": now_str,
            "initial_info": "",
        }

    match_formatted = f"{t1} — {t2}"

    # Шаг 2. Ищем свежие анонсы именно совместного матча t1 против t2!
    fresh_info = await search_fresh_schedule(t1, t2)

    # Если нет ни одного свежего совместного упоминания за последние дни — матча сейчас нет!
    if not fresh_info.strip():
        return {
            "status": "NO_MATCH",
            "match_name": match_formatted,
            "sport": detected_sport,
            "match_date": now_str,
            "initial_info": "",
        }

    # Шаг 3. Проверяем через ИИ, что найденные новости — это реально актуальный матч
    verify_prompt = (
        f"Сегодняшняя дата: {now_str}.\n"
        f"Матч: {t1} — {t2} ({detected_sport}).\n"
        f"Найденные анонсы:\n{fresh_info[:2000]}\n\n"
        "Подтверждается ли в этих анонсах, что команды играют ДРУГ ПРОТИВ ДРУГА "
        f"сейчас (в районе {now_str}, сегодня или в ближайшие 3 дня)?\n"
        "Если в новостях речь про старый архивный матч прошлого года или они "
        "НЕ играют друг с другом — поставь СТАТУС: NO_MATCH.\n"
        "Если матч актуальный — поставь СТАТУС: ACTIVE и укажи дату.\n"
        "Ответь СТРОГО в 2 строки:\n"
        "СТАТУС: [ACTIVE или NO_MATCH]\n"
        f"ДАТА: [Дата и время по МСК, либо '{now_str} (по линии БК)']"
    )
    ver_ans = ask_groq(
        "Ты строгий судья расписания матчей.", verify_prompt, max_tok=100
    )

    status = "NO_MATCH"
    match_date = f"{now_str} (по линии БК)"

    for line in ver_ans.splitlines():
        up = line.upper()
        if "СТАТУС:" in up and "ACTIVE" in up and "NO_MATCH" not in up:
            status = "ACTIVE"
        elif "ДАТА:" in up:
            val = line.split(":", 1)[1].strip().strip('"\'[]')
            if len(val) > 3:
                match_date = val

    return {
        "status": status,
        "match_name": match_formatted,
        "sport": detected_sport,
        "match_date": match_date,
        "initial_info": fresh_info,
    }


async def parse_bookmaker_link(url: str) -> dict:
    page_data = ""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        ),
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    }
    parsed_url = urllib.parse.urlparse(url)
    full_slug = f"{parsed_url.path} {parsed_url.query} {parsed_url.fragment}"
    url_words = urllib.parse.unquote(full_slug)
    url_words = url_words.replace("-", " ").replace("_", " ").replace("/", " ")

    async with httpx.AsyncClient(
        headers=headers, follow_redirects=True, timeout=14.0
    ) as client:
        try:
            resp = await client.get(url)
            if resp.status_code == 200:
                text_html = resp.text
                titles = re.findall(
                    r"<title[^>]*>(.*?)</title>",
                    text_html,
                    re.IGNORECASE | re.DOTALL,
                )
                metas = re.findall(
                    r'<meta[^>]+content=["\'](.*?)["\'][^>]*>',
                    text_html,
                    re.IGNORECASE,
                )
                extracted = " | ".join(titles[:2] + metas[:8])
                extracted = re.sub(r"<[^>]+>", " ", html.unescape(extracted))
                page_data += f"Мета: {extracted[:1200]}\n"
        except Exception:
            pass
        try:
            jina_url = f"https://r.jina.ai/{url}"
            j_resp = await client.get(jina_url, timeout=12.0)
            if j_resp.status_code == 200 and len(j_resp.text) > 50:
                page_data += f"Текст:\n{j_resp.text[:2000]}\n"
        except Exception:
            pass

    prompt = (
        f"Ссылка: {url}\nСлова URL: {url_words}\n{page_data}\n\n"
        "Найди названия команд/игроков. Если в ссылке только цифры и "
        "команды скрыты, напиши МАТЧ: UNKNOWN.\n"
        "Ответь в две строки:\n"
        "МАТЧ: [Команда 1 — Команда 2] (или UNKNOWN)\n"
        "СПОРТ: [вид спорта]"
    )
    ai_resp = ask_groq("Ты парсер ссылок БК.", prompt, max_tok=150)
    match_name = "UNKNOWN"
    sport = "авто"
    for line in ai_resp.splitlines():
        if "МАТЧ:" in line.upper():
            match_name = line.split(":", 1)[1].strip().strip('"\'[]')
        elif "СПОРТ:" in line.upper():
            sport = line.split(":", 1)[1].strip().strip('"\'[]').lower()
    return {
        "match_name": match_name,
        "sport": sport,
        "page_data": page_data[:1200],
    }


async def search_match_info(
    match_name: str, sport: str, extra_info: str = ""
) -> str:
    info = extra_info + "\n\n" if extra_info else ""
    if tavily_client:
        try:
            q_str = f"{match_name} {sport} прогноз статистика форма"
            resp = tavily_client.search(
                query=q_str, search_depth="basic", max_results=5
            )
            for r in resp.get("results", []):
                info += (
                    f"Заголовок: {r.get('title', '')}\n"
                    f"{r.get('content', '')}\n\n"
                )
        except Exception:
            pass
    return info if info.strip() else "Используй актуальную статистику команд."


async def generate_analysis(
    match_name: str,
    search_info: str,
    sport: str,
    confirmed_date: str = "",
) -> str:
    msk_tz = timezone(timedelta(hours=3))
    now_dt = datetime.now(msk_tz)
    now_msk = now_dt.strftime("%d.%m.%Y")
    date_to_show = confirmed_date if confirmed_date else f"{now_msk} (МСК)"
    sp_low = sport.lower()

    if any(k in sp_low for k in ["кибер", "cs", "dota", "valorant", "esport"]):
        header_icon = "🎮 КИБЕРСПОРТ"
        form_block = (
            "📊 ИГРОВАЯ ФОРМА:\n"
            "🔹 Команда 1: [актуальный тонус, винрейт, стрельба]\n"
            "🔸 Команда 2: [актуальный тонус, винрейт, стрельба]"
        )
        roster_block = (
            "🗺 МАППУЛ И СОСТАВЫ:\n"
            "• [лучшие карты/драфт, стабильность ростера]"
        )
    elif any(k in sp_low for k in ["мма", "бокс", "ufc"]):
        header_icon = "🥊 БОЙ"
        form_block = (
            "📊 ФОРМА БОЙЦОВ:\n"
            "🔹 Боец 1: [стиль, ударная техника / борьба]\n"
            "🔸 Боец 2: [стиль, ударная техника / борьба]"
        )
        roster_block = (
            "⚖️ КОНДИЦИИ:\n"
            "• [выносливость на дистанции, габариты]"
        )
    else:
        header_icon = "🏆 МАТЧ"
        form_block = (
            "📊 ФОРМА СОПЕРНИКОВ:\n"
            "🔹 Команда 1: [игровой тонус, атака и оборона]\n"
            "🔸 Команда 2: [игровой тонус, атака и оборона]"
        )
        roster_block = (
            "📋 СОСТАВЫ И КАДРЫ:\n"
            "• [готовность лидеров и глубина скамейки]"
        )

    prompt = (
        f"Сегодняшняя дата: {now_msk}.\n"
        f"Событие: '{match_name}' | Дисциплина: {sport}.\n\n"
        f"Найденная информация:\n{search_info}\n\n"
        "СТРОГИЕ ПРАВИЛА:\n"
        "1. НЕ ВЫДУМЫВАЙ фамилии травмированных игроков или точные счета "
        "прошлых матчей, если их нет в тексте выше!\n"
        f"2. В строке Дата оставь СТРОГО: {date_to_show}.\n"
        "3. Используй ТОЛЬКО короткий разделитель ────────────── (14 тире), "
        "чтобы текст красиво смотрелся на экране телефона!\n\n"
        "Оформи ответ СТРОГО по этому мобильному шаблону:\n\n"
        f"{header_icon}: {match_name}\n"
        f"📅 Дата: {date_to_show}\n"
        f"🏅 Дисциплина: {sport.capitalize()}\n"
        "──────────────\n\n"
        f"{form_block}\n\n"
        "⚔️ ОЧНЫЕ ВСТРЕЧИ (H2H):\n"
        "• [тенденции личных встреч и стилей]\n\n"
        f"{roster_block}\n\n"
        "⚠️ КЛЮЧЕВЫЕ ФАКТОРЫ:\n"
        "• [главный фактор 1]\n"
        "• [главный фактор 2]\n\n"
        "──────────────\n"
        "🎯 ПРОГНОЗ ЭКСПЕРТА:\n"
        "✅ Основная ставка: [конкретный исход]\n"
        "🔥 Альтернатива / Тотал: [дополнительный вариант]\n"
        "💡 Обоснование: [четкий вывод в 2-3 предложениях]"
    )
    sys_msg = (
        "Ты профессиональный спортивный аналитик. Пиши аккуратно для экрана "
        "смартфона, без длинных линий, без воды и без звездочек (**)."
    )
    result = ask_groq(sys_msg, prompt, max_tok=1600)
    result = result.replace("**", "")
    # На всякий случай заменяем любые длинные полосы, если ИИ их вставит
    result = re.sub(r"[═─━]{15,}", "──────────────", result)
    return result


# ================= КОМАНДЫ АДМИНА И ОПЛАТЫ =================
@dp.message(Command("setadmin"))
async def cmd_setadmin(message: types.Message):
    cur_admin = get_config("admin_id", "")
    uid = str(message.from_user.id)
    if not cur_admin or cur_admin == uid:
        set_config("admin_id", uid)
        await message.answer(
            f"👑 Вы назначены Владельцем бота (ID: {uid})!\n"
            "──────────────\n"
            "🛠 Команды управления:\n"
            "• /setcard [текст] — указать реквизиты карты/СБП\n"
            "• /give [ID] [кол-во] — начислить запросы\n"
            "• /stats — статистика бота\n\n"
            "♾ Для вас запросы бесконечные!"
        )
    else:
        await message.answer("⛔ Владелец бота уже назначен.")


@dp.message(Command("setcard"))
async def cmd_setcard(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer(
            "✍️ Пример установки реквизитов:\n"
            "/setcard СБП: +7 (999) 000-00-00 (Т-Банк / Сбер, Иван И.)"
        )
        return
    set_config("payment_details", parts[1])
    await message.answer(f"✅ Реквизиты обновлены:\n{parts[1]}")


@dp.message(Command("give"))
async def cmd_give(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await message.answer("✍️ Использование: /give ID_пользователя КОЛ_ВО")
        return
    target_id = int(parts[1])
    amount = int(parts[2])
    new_bal = change_balance(target_id, amount)
    await message.answer(
        f"✅ Пользователю {target_id} начислено +{amount} запр. "
        f"(Баланс: {new_bal})"
    )
    try:
        await bot.send_message(
            target_id,
            f"🎉 Вам начислено +{amount} запросов!\n"
            f"💎 Ваш текущий баланс: {new_bal} запросов.",
        )
    except Exception:
        pass


@dp.message(Command("stats"))
async def cmd_stats(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    db_cur.execute("SELECT COUNT(*), SUM(used) FROM users")
    row = db_cur.fetchone()
    total_users = row[0] or 0
    total_used = row[1] or 0
    await message.answer(
        f"📊 СТАТИСТИКА БОТА\n"
        f"──────────────\n"
        f"👥 Пользователей: {total_users}\n"
        f"⚡ Сделано анализов: {total_used}"
    )


# ================= ОБРАБОТКА ПОКУПОК =================
@dp.callback_query(F.data.startswith("pack_"))
async def handle_pack_select(callback: types.CallbackQuery):
    _, count_str, rub_str, stars_str = callback.data.split("_")
    pay_details = get_config(
        "payment_details",
        "Для получения реквизитов напишите администратору бота.",
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Я перевел(а) — Проверить оплату",
                    callback_data=f"paid_{count_str}_{rub_str}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"⭐️ Оплатить Telegram Stars ({stars_str} ⭐️)",
                    callback_data=f"stars_{count_str}_{stars_str}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔙 Назад к тарифам",
                    callback_data="back_to_shop",
                )
            ],
        ]
    )
    text = (
        f"💳 ОФОРМЛЕНИЕ ЗАКАЗА\n"
        f"──────────────\n"
        f"📦 Пакет: {count_str} запросов\n"
        f"💰 К оплате: {rub_str} ₽\n"
        f"──────────────\n"
        f"🏦 Реквизиты (Карта / СБП):\n"
        f"{pay_details}\n\n"
        f"📌 Переведите {rub_str} ₽ и нажмите кнопку «✅ Я перевел(а)» "
        f"либо оплатите мгновенно через Telegram Stars ⭐️"
    )
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@dp.callback_query(F.data == "back_to_shop")
async def handle_back_shop(callback: types.CallbackQuery):
    text = (
        "💳 МАГАЗИН ЗАПРОСОВ\n"
        "──────────────\n"
        "1 запрос = 1 полный ИИ-разбор любого матча или боя.\n"
        "Запросы не сгорают по времени!\n\n"
        "👇 Выберите подходящий пакет:"
    )
    await callback.message.edit_text(text, reply_markup=get_shop_keyboard())
    await callback.answer()


@dp.callback_query(F.data.startswith("paid_"))
async def handle_paid_notify(callback: types.CallbackQuery):
    _, count_str, rub_str = callback.data.split("_")
    user = callback.from_user
    admin_id = get_config("admin_id", "")

    if not admin_id:
        await callback.answer(
            "⚠️ Администратор еще не активировал кассу (/setadmin).",
            show_alert=True,
        )
        return

    uname = f"@{user.username}" if user.username else user.full_name
    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ Подтвердить (+{count_str} запр.)",
                    callback_data=f"appr_{user.id}_{count_str}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ Отклонить",
                    callback_data=f"rejc_{user.id}",
                )
            ],
        ]
    )
    await bot.send_message(
        int(admin_id),
        f"🔔 ЗАЯВКА НА ОПЛАТУ\n"
        f"──────────────\n"
        f"👤 Покупатель: {uname} (ID: {user.id})\n"
        f"📦 Пакет: {count_str} запросов\n"
        f"💰 Сумма: {rub_str} ₽",
        reply_markup=admin_kb,
    )
    await callback.message.edit_text(
        "⏳ Заявка отправлена на проверку!\n"
        "Как только перевод будет подтвержден, бот пришлет уведомление "
        "и автоматически начислит запросы."
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("appr_"))
async def handle_admin_approve(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        return
    _, uid_str, count_str = callback.data.split("_")
    target_id = int(uid_str)
    amount = int(count_str)
    new_bal = change_balance(target_id, amount)

    await callback.message.edit_text(
        f"{callback.message.text}\n\n"
        f"✅ ВЫДАНО: +{amount} запр. (Баланс: {new_bal})"
    )
    try:
        await bot.send_message(
            target_id,
            f"🎉 Оплата подтверждена! Начислено +{amount} запросов.\n"
            f"💎 Ваш баланс: {new_bal} запросов.",
        )
    except Exception:
        pass
    await callback.answer("Запросы начислены!")


@dp.callback_query(F.data.startswith("rejc_"))
async def handle_admin_reject(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        return
    _, uid_str = callback.data.split("_")
    target_id = int(uid_str)
    await callback.message.edit_text(f"{callback.message.text}\n\n❌ ОТКЛОНЕНО")
    try:
        await bot.send_message(
            target_id,
            "❌ Оплата не найдена. Пожалуйста, проверьте чек и повторите заявку.",
        )
    except Exception:
        pass
    await callback.answer("Заявка отклонена.")


@dp.callback_query(F.data.startswith("stars_"))
async def handle_stars_pay(callback: types.CallbackQuery):
    _, count_str, stars_str = callback.data.split("_")
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title=f"Пакет: {count_str} запросов на анализ",
        description=f"Пополнение баланса бота на {count_str} прогнозов.",
        payload=f"stars_pack_{count_str}",
        provider_token="",
        currency="XTR",
        prices=[
            LabeledPrice(label=f"{count_str} запросов", amount=int(stars_str))
        ],
    )
    await callback.answer()


@dp.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    await bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@dp.message(F.successful_payment)
async def process_successful_payment(message: types.Message):
    payload = message.successful_payment.invoice_payload
    if payload.startswith("stars_pack_"):
        amount = int(payload.replace("stars_pack_", ""))
        new_bal = change_balance(message.from_user.id, amount)
        await message.answer(
            f"🎉 Оплата Звёздами прошла успешно!\n"
            f"➕ Начислено: {amount} запросов.\n"
            f"💎 Ваш баланс: {new_bal} запросов!"
        )


# ================= ОСНОВНЫЕ ХЕНДЛЕРЫ =================
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    user_sports[user_id] = "авто"
    bal, _ = get_user_data(user_id)
    bal_str = "♾ Безлимит" if is_admin(user_id) else f"{bal} шт."

    welcome_text = (
        "👋 Привет! Я ИИ-бот для спортивной аналитики.\n"
        f"💎 Ваш баланс: {bal_str}\n"
        "🎁 Новым пользователям — 2 бесплатных запроса!\n"
        "──────────────\n"
        "🚀 КАК ПОЛЬЗОВАТЬСЯ:\n\n"
        "1️⃣ По названию матча:\n"
        "Напиши соперников, которые играют в ближайшие дни.\n\n"
        "2️⃣ По ссылке букмекера 🔗:\n"
        "Отправь прямую ссылку на матч с сайта любой БК!\n"
        "──────────────\n"
        "👇 Выбери вид спорта, напиши матч или открой магазин:"
    )
    await message.answer(welcome_text, reply_markup=sport_keyboard)


@dp.message()
async def handle_message(message: types.Message):
    user_id = message.from_user.id
    text = (message.text or "").strip()

    if text == "👤 Мой баланс":
        bal, used = get_user_data(user_id)
        bal_str = "♾ Безлимит (Владелец)" if is_admin(user_id) else f"{bal} шт."
        await message.answer(
            f"👤 ВАШ ПРОФИЛЬ\n"
            f"──────────────\n"
            f"🆔 ID: {user_id}\n"
            f"💎 Доступно запросов: {bal_str}\n"
            f"📊 Сделано прогнозов: {used}\n"
            f"──────────────\n"
            f"💰 Пополнение: от 50 ₽ за 1 запрос (не сгорают).",
            reply_markup=get_shop_keyboard(),
        )
        return

    if text == "💳 Купить запросы":
        await message.answer(
            "💳 МАГАЗИН ЗАПРОСОВ\n"
            "──────────────\n"
            "1 запрос = 1 полный ИИ-разбор любого матча или боя.\n"
            "Купленные запросы никогда не сгорают!\n\n"
            "👇 Выберите пакет для пополнения:",
            reply_markup=get_shop_keyboard(),
        )
        return

    sports = {
        "⚽ Футбол": ("футбол", "Арсенал - Челси"),
        "🏒 Хоккей": ("хоккей", "Северсталь - Сибирь"),
        "🏐 Волейбол": ("волейбол", "Зенит - Динамо"),
        "🎮 Киберспорт": ("киберспорт", "1W Team - Eternal Fire"),
        "🏀 Баскетбол": ("баскетбол", "Лейкерс - Уорриорз"),
        "🎾 Теннис": ("теннис", "Джокович - Алькарас"),
        "🥊 ММА": ("ММА", "Махачев - Царукян"),
    }

    if text in sports:
        selected_sport, example = sports[text]
        user_sports[user_id] = selected_sport
        await message.answer(
            f"✅ Выбран вид спорта: {text}\n\n"
            f"✍️ Напиши актуальный матч из расписания (например: {example})\n"
            "🔗 Либо отправь ссылку на матч с сайта любой БК!"
        )
        return

    # 1. Фильтр приветствий, мата и спама
    url_match = re.search(r"https?://\S+", text)
    if not url_match:
        filter_response = pre_check_user_text(text)
        if filter_response != "OK":
            await message.answer(filter_response)
            return

    # ПРОВЕРКА БАЛАНСА
    bal, _ = get_user_data(user_id)
    if bal <= 0 and not is_admin(user_id):
        await message.answer(
            "🔒 У вас закончились доступные запросы!\n"
            "──────────────\n"
            "💎 Пополните баланс от 50 ₽, чтобы продолжить:\n"
            "• 1 запрос — 50 ₽\n"
            "• 5 запросов — 250 ₽\n"
            "• 10 + 2 в подарок — 500 ₽",
            reply_markup=get_shop_keyboard(),
        )
        return

    # 2. Анализ по ССЫЛКЕ
    if url_match:
        url = url_match.group(0)
        status_msg = await message.answer(
            "🔗 Перехожу по ссылке букмекера и определяю матч..."
        )
        try:
            parsed = await parse_bookmaker_link(url)
            match_name = parsed["match_name"]
            detected_sport = parsed["sport"]
            extra_page_info = parsed["page_data"]

            if match_name == "UNKNOWN" or len(match_name) < 3:
                user_sports[user_id] = "авто"
                await status_msg.edit_text(
                    "🔒 Этот букмекер шифрует названия команд внутри ссылки.\n"
                    "✍️ Просто напиши названия команд в ответ "
                    "(запрос НЕ списан)!"
                )
                return

            await status_msg.edit_text(
                f"✅ Матч: {match_name}\n"
                "📰 Собираю статистику и новости..."
            )
            search_info = await search_match_info(
                match_name, detected_sport, extra_page_info
            )
            await status_msg.edit_text("🤖 Формирую аналитическую сводку...")
            analysis = await generate_analysis(
                match_name, search_info, detected_sport
            )

            if not is_admin(user_id):
                rem = change_balance(user_id, -1, count_used=True)
                footer = f"\n──────────────\n💎 Осталось запросов: {rem}"
            else:
                footer = "\n──────────────\n👑 Режим Владельца (безлимит)"

            await status_msg.edit_text("✅ Готово!")
            await message.answer(analysis + footer)
        except Exception as e:
            await status_msg.edit_text(f"❌ Ошибка: {str(e)}")
        return

    # 3. Анализ по НАЗВАНИЮ МАТЧА
    hinted_sport = user_sports.get(user_id, "авто")
    status_msg = await message.answer(
        f"🔍 Проверяю актуальное расписание матчей: {text}..."
    )

    try:
        detected = await detect_real_sport_and_teams(text, hinted_sport)
        status = detected["status"]
        real_match = detected["match_name"]
        real_sport = detected["sport"]
        match_date = detected["match_date"]
        init_info = detected["initial_info"]

        if status == "FAKE":
            await status_msg.edit_text(
                "❌ Не удалось найти таких соперников в профессиональном "
                "спорте или киберспорте!\n\n"
                "📌 Проверьте правильность написания обеих команд.\n"
                "💎 Запрос с вашего баланса НЕ списан."
            )
            return

        if status == "NO_MATCH":
            await status_msg.edit_text(
                f"📅 Команды {real_match} ({real_sport.capitalize()}) "
                "существуют, но сейчас между ними НЕТ запланированного "
                "матча в расписании на ближайшие дни!\n\n"
                "✍️ Введите актуальный матч из линии БК или пришлите ссылку.\n"
                "💎 Запрос с вашего баланса НЕ списан."
            )
            return

        await status_msg.edit_text(
            f"✅ Матч в расписании: {real_match}\n"
            f"📅 Дата: {match_date}\n"
            "📰 Собираю статистику и форму..."
        )
        search_info = await search_match_info(real_match, real_sport, init_info)
        await status_msg.edit_text("🤖 Формирую аналитическую сводку...")
        analysis = await generate_analysis(
            real_match, search_info, real_sport, match_date
        )

        if not is_admin(user_id):
            rem = change_balance(user_id, -1, count_used=True)
            footer = f"\n──────────────\n💎 Осталось запросов: {rem}"
        else:
            footer = "\n──────────────\n👑 Режим Владельца (безлимит)"

        await status_msg.edit_text("✅ Готово!")
        await message.answer(analysis + footer)
    except Exception as e:
        await status_msg.edit_text(f"❌ Произошла ошибка: {str(e)}")


async def main():
    print("🚀 МОБИЛЬНАЯ ВЕРСИЯ БОТА ЗАПУЩЕНА")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
