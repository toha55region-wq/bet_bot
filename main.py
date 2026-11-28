import os
import re
import html
import asyncio
import logging
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone, date
from urllib.parse import quote, urlparse, unquote

import httpx
from dotenv import load_dotenv
from groq import Groq
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    Message, CallbackQuery, PreCheckoutQuery, LabeledPrice,
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton,
)

try:
    from tavily import TavilyClient
except Exception:
    TavilyClient = None

load_dotenv()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

BOT_VERSION = "2026-11-27-r3"

BOT_TOKEN = os.getenv("BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")

groq_client = Groq(api_key=GROQ_API_KEY, http_client=httpx.Client())
tavily = None
if TavilyClient and TAVILY_API_KEY:
    try:
        tavily = TavilyClient(api_key=TAVILY_API_KEY)
    except Exception as e:
        log.warning("Tavily init: %s", e)

bot = Bot(BOT_TOKEN)
dp = Dispatcher()

DB = "bot_database.db"
MSK = timezone(timedelta(hours=3))
MAX_DAYS_AHEAD = 14
LINE = "──────────────"
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9",
}
BK_DOMAINS = [
    "pari.ru", "winline.ru", "fon.bet", "betboom.ru",
    "ligastavok.ru", "marathonbet.ru", "championat.com",
    "sports.ru", "flashscore.ru", "khl.ru",
]

SPORTS = {
    "Футбол": "⚽", "Хоккей": "🏒", "Волейбол": "🏐",
    "Киберспорт": "🎮", "Баскетбол": "🏀", "Теннис": "🎾",
    "ММА": "🥊",
}
SPORT_BUTTONS = {
    "⚽ Футбол": ("Футбол", "Реал Мадрид - Барселона"),
    "🏒 Хоккей": ("Хоккей", "Нефтехимик - Барыс"),
    "🏐 Волейбол": ("Волейбол", "Зенит Казань - Динамо Москва"),
    "🎮 Киберспорт": ("Киберспорт", "NaVi - Team Spirit"),
    "🏀 Баскетбол": ("Баскетбол", "ЦСКА - Зенит"),
    "🎾 Теннис": ("Теннис", "Джокович - Алькарас"),
    "🥊 ММА": ("ММА", "Setanta - Pyfer"),
}
PACKS = {
    1: (50, 25),
    5: (250, 125),
    12: (500, 250),
    30: (1000, 500),
}
PACK_LABELS = {
    1: "1 запрос",
    5: "5 запросов",
    12: "12 запросов (10+2 🎁)",
    30: "30 запросов (25+5 🎁)",
}

user_sports = {}
URL_RE = re.compile(r"https?://\S+")


# ───────────── БАЗА ДАННЫХ ─────────────
def db_exec(sql, params=(), fetch=None):
    conn = sqlite3.connect(DB)
    try:
        cur = conn.execute(sql, params)
        res = None
        if fetch == "one":
            res = cur.fetchone()
        elif fetch == "all":
            res = cur.fetchall()
        conn.commit()
        return res
    finally:
        conn.close()


def init_db():
    db_exec(
        "CREATE TABLE IF NOT EXISTS users("
        "user_id INTEGER PRIMARY KEY, "
        "balance INTEGER DEFAULT 2, used INTEGER DEFAULT 0)"
    )
    db_exec(
        "CREATE TABLE IF NOT EXISTS config("
        "key TEXT PRIMARY KEY, value TEXT)"
    )
    db_exec(
        "CREATE TABLE IF NOT EXISTS match_cache("
        "cache_key TEXT PRIMARY KEY, analysis TEXT, "
        "created_date TEXT)"
    )


def get_cfg(key):
    row = db_exec("SELECT value FROM config WHERE key=?",
                  (key,), "one")
    return row[0] if row else None


def set_cfg(key, value):
    db_exec("INSERT OR REPLACE INTO config(key, value) "
            "VALUES(?, ?)", (key, str(value)))


def is_admin(uid):
    return str(uid) == (get_cfg("admin_id") or "")


def ensure_user(uid):
    db_exec("INSERT OR IGNORE INTO users(user_id) VALUES(?)",
            (uid,))


def get_balance(uid):
    ensure_user(uid)
    row = db_exec("SELECT balance FROM users WHERE user_id=?",
                  (uid,), "one")
    return row[0] if row else 0


def add_balance(uid, n):
    ensure_user(uid)
    db_exec("UPDATE users SET balance=balance+? WHERE user_id=?",
            (n, uid))


def spend_request(uid):
    db_exec("UPDATE users SET balance=balance-1, used=used+1 "
            "WHERE user_id=? AND balance>0", (uid,))


def cache_get(key, today):
    row = db_exec(
        "SELECT analysis FROM match_cache "
        "WHERE cache_key=? AND created_date=?",
        (key, today.isoformat()), "one")
    return row[0] if row else None


def cache_put(key, text, today):
    db_exec("INSERT OR REPLACE INTO match_cache VALUES(?,?,?)",
            (key, text, today.isoformat()))


def make_match_cache_key(t1, t2, match_date):
    names = sorted(re.sub(r"\W+", "", x.lower()) for x in (t1, t2))
    tail = match_date.isoformat() if match_date else "nodate"
    return "|".join(names) + "|" + tail


# ───────────── ДАТЫ ─────────────
MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
MONTH_RE = "|".join(MONTHS.keys())
RE_WORD_DATE = re.compile(
    r"\b(\d{1,2})\s+(" + MONTH_RE + r")(?:\s+(\d{4}))?"
    r"(?:\D{0,12}?(\d{1,2}:\d{2}))?",
    re.I,
)
RE_NUM_FULL = re.compile(
    r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b"
    r"(?:\D{0,6}?(\d{1,2}:\d{2}))?"
)
RE_NUM_SHORT = re.compile(
    r"\b(\d{1,2})\.(\d{1,2})\b(?![\.\d])"
    r"(?:\D{0,6}?(\d{1,2}:\d{2}))?"
)


def today_msk():
    return datetime.now(MSK).date()


def make_date(day, month, year, today):
    try:
        if year:
            y = int(year)
            if y < 100:
                y += 2000
            return date(y, int(month), int(day))
        d = date(today.year, int(month), int(day))
        if d < today - timedelta(days=60):
            d = date(today.year + 1, int(month), int(day))
        return d
    except ValueError:
        return None


def _match_date(m, rx, today):
    """Возвращает (date|None, time|None) для найденного совпадения."""
    if rx is RE_WORD_DATE:
        d = make_date(m.group(1), MONTHS[m.group(2).lower()],
                      m.group(3), today)
        return d, m.group(4)
    if rx is RE_NUM_FULL:
        d = make_date(m.group(1), m.group(2), m.group(3), today)
        return d, m.group(4)
    d = make_date(m.group(1), m.group(2), None, today)
    return d, m.group(3)


def find_dates(text, today, allow_short=False):
    """Список (date, time|None) из текста."""
    found = []
    rxs = [RE_WORD_DATE, RE_NUM_FULL]
    if allow_short:
        rxs.append(RE_NUM_SHORT)
    for rx in rxs:
        for m in rx.finditer(text):
            d, t = _match_date(m, rx, today)
            if d:
                found.append((d, t))
    return found


def parse_date_from_text(text, today):
    """Дата/время из ввода пользователя.
    Возвращает (date|None, time|None, текст_без_даты)."""
    d, t, cleaned = None, None, text
    for rx in (RE_WORD_DATE, RE_NUM_FULL, RE_NUM_SHORT):
        for m in rx.finditer(text):
            dd, tt = _match_date(m, rx, today)
            if dd:
                d, t = dd, tt
                cleaned = text.replace(m.group(0), " ")
                break
        if d:
            break
    if d is None:
        low = text.lower()
        for word, delta in (("послезавтра", 2), ("завтра", 1),
                            ("сегодня", 0)):
            if word in low:
                d = today + timedelta(days=delta)
                cleaned = re.sub(word, " ", cleaned,
                                 flags=re.I)
                break
    if d is not None and t is None:
        mt = re.search(r"\b(\d{1,2}:\d{2})\b", cleaned)
        if mt:
            t = mt.group(1)
            cleaned = cleaned.replace(mt.group(0), " ")
    cleaned = re.sub(r"\s+в\s*$", "", cleaned.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return d, t, cleaned


def fmt_date(d):
    return d.strftime("%d.%m.%Y")


# ───────────── ФИЛЬТР ТЕКСТА ─────────────
GREETINGS = {
    "привет", "здравствуйте", "здарова", "хай", "hello", "hi",
    "ку", "салют", "добрый день", "добрый вечер",
    "доброе утро", "спасибо", "пока", "help", "хелп",
    "тест", "test", "ок", "да", "нет", "start",
}
BAD_ROOTS = (
    "хуй", "хуе", "хуя", "пизд", "ебан", "ебат", "ебал",
    "ебуч", "еблан", "бляд", "блят", "мудак", "мудил",
    "залуп", "пидор", "пидар", "пидр", "гандон", "дроч",
    "шлюх", "сучк", "сука", "говн",
)


def pre_check_user_text(text):
    t = text.strip()
    low = t.lower()
    if low.strip("!.?, ") in GREETINGS:
        return False, ("👋 Привет! Я анализирую матчи.\n\n"
                       "Напишите: Команда1 - Команда2\n"
                       "или пришлите ссылку из БК.")
    words = re.findall(r"[a-zа-яё0-9]+", low)
    if any(w.startswith(BAD_ROOTS) for w in words):
        return False, "🚫 Пожалуйста, без нецензурной лексики."
    if re.search(r"(.)\1{4,}", low) or len(t) > 150:
        return False, "🚫 Похоже на спам. Введите матч."
    if len(t) < 5 or len(words) < 2:
        return False, ("✍️ Введите матч полностью:\n"
                       "Команда1 - Команда2")
    return True, ""


# ───────────── GROQ ─────────────
PRIORITY = [
    "llama-3.3-70b-versatile", "qwen/qwen3-32b",
    "openai/gpt-oss-120b", "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
]
EXCLUDE = ("whisper", "guard", "tts", "orpheus", "playai",
           "embed", "allam")
_models_cache = {"t": 0, "list": []}


def get_working_models():
    now = datetime.now().timestamp()
    if _models_cache["list"] and now - _models_cache["t"] < 3600:
        return _models_cache["list"]
    result = []
    try:
        ids = [m.id for m in groq_client.models.list().data]
        ids = [i for i in ids
               if not any(x in i.lower() for x in EXCLUDE)]
        result = [m for m in PRIORITY if m in ids]
        result += [i for i in ids if i not in result]
    except Exception as e:
        log.warning("models.list: %s", e)
    if not result:
        result = PRIORITY[:]
    _models_cache.update(t=now, list=result)
    return result


def _call_model(model, msgs, max_tokens, use_seed):
    kw = dict(model=model, messages=msgs, temperature=0.0,
              max_tokens=max_tokens)
    if use_seed:
        kw["seed"] = 42
    r = groq_client.chat.completions.create(**kw)
    return r.choices[0].message.content or ""


def _ask_sync(system, user, max_tokens=1200):
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": user}]
    for model in get_working_models():
        for use_seed in (True, False):
            try:
                txt = _call_model(model, msgs, max_tokens,
                                  use_seed)
                txt = re.sub(r"<think>.*?</think>", "", txt,
                             flags=re.S).strip()
                if txt:
                    return txt
                break
            except Exception as e:
                log.warning("Groq %s: %s", model, e)
                if "seed" not in str(e).lower():
                    break
    return None


async def ask_groq(system, user, max_tokens=1200):
    return await asyncio.to_thread(_ask_sync, system, user,
                                   max_tokens)


# ───────────── ПОИСК ─────────────
def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def stem(name):
    words = re.findall(r"[\wёЁ]+", name.lower())
    if not words:
        return ""
    w = max(words, key=len)
    return w[:max(4, len(w) - 2)]


def both_in_text(text, t1, t2):
    low = text.lower()
    s1, s2 = stem(t1), stem(t2)
    return bool(s1 and s2 and s1 in low and s2 in low)


def tavily_search(query, domains=None):
    if not tavily:
        return []
    try:
        kw = dict(query=query, max_results=8,
                  search_depth="basic")
        if domains:
            kw["include_domains"] = domains
        res = tavily.search(**kw)
        return [clean(r.get("title", "") + ". "
                      + r.get("content", ""))
                for r in res.get("results", [])]
    except Exception as e:
        log.warning("Tavily: %s", e)
        return []


def rss_search(query):
    out = []
    urls = [
        "https://news.google.com/rss/search?q="
        + quote(query + " when:7d")
        + "&hl=ru&gl=RU&ceid=RU:ru",
        "https://www.bing.com/news/search?q="
        + quote(query) + "&format=rss",
    ]
    for url in urls:
        try:
            r = httpx.get(url, headers=UA, timeout=10,
                          follow_redirects=True)
            if r.status_code != 200:
                continue
            root = ET.fromstring(r.content)
            for item in root.iter("item"):
                title = item.findtext("title") or ""
                desc = html.unescape(
                    item.findtext("description") or "")
                desc = re.sub(r"<[^>]+>", " ", desc)
                out.append(clean(title + ". " + desc))
        except Exception as e:
            log.warning("RSS: %s", e)
    return out[:14]


async def gather_snippets(t1, t2, sport):
    q1 = f"{t1} {t2} расписание матч дата начала"
    q2 = f"{t1} {t2} {sport} прогноз коэффициенты"
    q3 = f"{t1} {t2} линия букмекер"
    jobs = [
        asyncio.to_thread(tavily_search, q1, BK_DOMAINS),
        asyncio.to_thread(tavily_search, q2),
        asyncio.to_thread(rss_search, q1),
        asyncio.to_thread(rss_search, q3),
    ]
    results = await asyncio.gather(*jobs, return_exceptions=True)
    seen, out = set(), []
    for r in results:
        if isinstance(r, Exception):
            continue
        for s in r:
            key = s[:80]
            if s and key not in seen:
                seen.add(key)
                out.append(s)
    return out


def windows_around(text, t1, t2):
    low = text.lower()
    s = stem(t1)
    res = []
    if not s:
        return res
    for m in re.finditer(re.escape(s), low):
        piece = text[max(0, m.start() - 120): m.start() + 300]
        if both_in_text(piece, t1, t2):
            res.append(piece)
        if len(res) >= 5:
            break
    return res


def pick_date(texts, today):
    """Самая частая дата в окне [сегодня; сегодня+14]."""
    cnt = Counter()
    times = {}
    limit = today + timedelta(days=MAX_DAYS_AHEAD)
    for txt in texts:
        seen = set()
        for d, t in find_dates(txt, today):
            if today <= d <= limit and d not in seen:
                seen.add(d)
                cnt[d] += 1
                if t:
                    times.setdefault(d, Counter())[t] += 1
    if not cnt:
        return None, None
    best = sorted(cnt.items(), key=lambda x: (-x[1], x[0]))[0][0]
    t = None
    if best in times:
        t = times[best].most_common(1)[0][0]
    return best, t


# ───────────── ОПРЕДЕЛЕНИЕ КОМАНД ─────────────
def normalize_sport(raw, hint):
    raw = (raw or "").strip().lower()
    for name in SPORTS:
        if name.lower() in raw:
            return name
    aliases = {
        "футбол": "Футбол", "хоккей": "Хоккей",
        "волей": "Волейбол", "кибер": "Киберспорт",
        "dota": "Киберспорт", "cs": "Киберспорт",
        "баскет": "Баскетбол", "теннис": "Теннис",
        "mma": "ММА", "единоборств": "ММА",
    }
    for k, v in aliases.items():
        if k in raw:
            return v
    if hint in SPORTS:
        return hint
    return "Спорт"


async def identify_teams(text, hint, from_link):
    system = (
        "Ты проверяешь спортивный запрос. Определи двух "
        "участников матча (команды, клубы, киберспортивные "
        "организации или спортсмены) и вид спорта.\n"
        "Вид спорта определяй ПО САМИМ КОМАНДАМ. Кнопка "
        "пользователя - лишь подсказка на случай неясности.\n"
        "Если это бессмыслица, не спорт или участники "
        "выдуманы - СТАТУС: FAKE.\n"
        "Если название похоже на реальную команду, но ты "
        "сомневаешься - СТАТУС: OK.\n"
        + ("Матч взят из линии букмекера, он реален, "
           "FAKE не используй.\n" if from_link else "")
        + "Названия пиши в привычной русской форме.\n"
        "Ответ СТРОГО в формате:\n"
        "СТАТУС: OK или FAKE\n"
        "КОМАНДА1: ...\nКОМАНДА2: ...\n"
        "СПОРТ: Футбол/Хоккей/Волейбол/Киберспорт/"
        "Баскетбол/Теннис/ММА"
    )
    user = f"Запрос: {text}\nКнопка пользователя: {hint}"
    ans = await ask_groq(system, user, 200)
    if ans is None:
        return None
    if re.search(r"СТАТУС:\s*FAKE", ans, re.I):
        return {"status": "FAKE"}
    m1 = re.search(r"КОМАНДА1:\s*(.+)", ans)
    m2 = re.search(r"КОМАНДА2:\s*(.+)", ans)
    ms = re.search(r"СПОРТ:\s*(.+)", ans)
    if not (m1 and m2):
        return {"status": "FAKE"}
    t1 = clean(m1.group(1))
    t2 = clean(m2.group(1))
    if not t1 or not t2 or t1.lower() == t2.lower():
        return {"status": "FAKE"}
    sport = normalize_sport(ms.group(1) if ms else "", hint)
    return {"status": "OK", "t1": t1, "t2": t2, "sport": sport}


# ───────────── ССЫЛКИ БК ─────────────
def html_to_text(raw):
    title = re.findall(r"<title[^>]*>(.*?)</title>", raw,
                       re.I | re.S)
    metas = re.findall(
        r'<meta[^>]+content=["\']([^"\']+)["\']', raw, re.I)
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw,
                  flags=re.I | re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    head = " ".join(title + metas[:10])
    return clean(html.unescape(head + " " + body))


async def fetch_page_text(url):
    text = ""
    try:
        async with httpx.AsyncClient(
                timeout=12, follow_redirects=True,
                headers=UA) as c:
            r = await c.get(url)
            if r.status_code == 200:
                text = html_to_text(r.text)
    except Exception as e:
        log.warning("GET link: %s", e)
    if len(text) < 300:
        try:
            async with httpx.AsyncClient(
                    timeout=20, follow_redirects=True) as c:
                r = await c.get("https://r.jina.ai/" + url)
                if r.status_code == 200:
                    text = clean(r.text)
        except Exception as e:
            log.warning("jina: %s", e)
    return text[:8000]


async def parse_bookmaker_link(url):
    page = await fetch_page_text(url)
    slug = unquote(urlparse(url).path)
    slug = re.sub(r"[-_/]+", " ", slug)
    system = (
        "Из ссылки и текста страницы букмекера определи ОДИН "
        "основной матч страницы. Если страница - список многих "
        "матчей или надёжно определить нельзя - ответь UNKNOWN. "
        "Ничего не придумывай.\n"
        "Формат: МАТЧ: Команда1 — Команда2"
    )
    user = ("URL: " + url + "\nПуть: " + slug
            + "\nТекст страницы: " + page[:3500])
    ans = await ask_groq(system, user, 120)
    if not ans or "UNKNOWN" in ans.upper():
        return None, page
    m = re.search(r"МАТЧ:\s*(.+)", ans)
    if not m:
        return None, page
    name = clean(m.group(1))
    if len(name) < 5:
        return None, page
    return name, page


# ───────────── ПРОВЕРКА МАТЧА И ДАТЫ ─────────────
async def resolve_match(t1, t2, sport, u_date, u_time,
                        page, from_link):
    today = today_msk()
    limit = today + timedelta(days=MAX_DAYS_AHEAD)
    snippets = await gather_snippets(t1, t2, sport)
    pair = [s for s in snippets if both_in_text(s, t1, t2)]
    others = [s for s in snippets if s not in pair]
    if page:
        pair += windows_around(page, t1, t2)

    d, t = pick_date(pair, today)
    log.info("resolve %s - %s: snippets=%d pair=%d "
             "search_date=%s user_date=%s",
             t1, t2, len(snippets), len(pair), d, u_date)

    base = {"pair": pair, "others": others}
    if u_date:
        if u_date < today:
            return dict(base, status="PAST", date=u_date)
        if u_date > limit:
            return dict(base, status="FAR", date=u_date)
        return dict(base, status="OK", date=u_date,
                    time=u_time, source="user")

    if d:
        return dict(base, status="OK", date=d, time=t,
                    source="search")
    if from_link:
        return dict(base, status="OK", date=None, time=None,
                    source="link")
    if not pair:
        return dict(base, status="NO_MATCH")
    return dict(base, status="NO_DATE")


def hint_text(t1, t2):
    return ("✍️ Если матч есть в линии БК, добавьте дату "
            "- и я сделаю анализ:\n"
            f"{t1} - {t2} 30 ноября 18:30\n"
            "Можно и так: завтра, 30.11, 30.11.26")


# ───────────── АНАЛИЗ ─────────────
def build_header(t1, t2, sport, d, t, source):
    icon = SPORTS.get(sport, "🏅")
    lines = [f"🏆 МАТЧ: {t1} — {t2}"]
    if d:
        ds = fmt_date(d) + (f", {t} МСК" if t else "")
        lines.append(f"📅 Дата: {ds}")
        if source == "user":
            lines.append("✍️ Дата указана вами")
    else:
        lines.append("📅 Дата: по линии БК (уточните)")
    lines.append(f"{icon} Дисциплина: {sport}")
    lines.append(LINE)
    return "\n".join(lines)


async def generate_analysis(t1, t2, sport, d, pair, others):
    data = [s[:400] for s in pair[:8]] + \
           [s[:300] for s in others[:3]]
    context = "\n".join("- " + s for s in data) or "(данных нет)"
    date_s = fmt_date(d) if d else "не указана"
    system = (
        "Ты спортивный аналитик. Пиши по-русски, коротко, "
        "для экрана телефона.\n"
        "Используй ТОЛЬКО факты из блока ДАННЫЕ. Если фактов "
        "нет, пиши: свежих данных нет.\n"
        "НЕ выдумывай фамилии игроков, травмы, счета и даты. "
        "Дата матча: " + date_s + ". Других дат не пиши.\n"
        "Ставка должна следовать из данных и быть "
        "логичной.\n"
        "Заголовок МАТЧ не пиши, он добавлен отдельно.\n"
        "Строго такой формат:\n\n"
        "📊 ФОРМА СОПЕРНИКОВ:\n"
        "🔹 Первая команда: ...\n"
        "🔶 Вторая команда: ...\n\n"
        "⚔️ ОЧНЫЕ ВСТРЕЧИ (H2H):\n• ...\n\n"
        "📋 СОСТАВЫ И КАДРЫ:\n• ...\n\n"
        "⚠️ КЛЮЧЕВЫЕ ФАКТОРЫ:\n• ...\n\n"
        + LINE + "\n\n"
        "🎯 ПРОГНОЗ ЭКСПЕРТА:\n"
        "✅ Основная ставка: ...\n"
        "🔥 Альтернатива / Тотал: ...\n"
        "💡 Обоснование: ..."
    )
    user = (f"Матч: {t1} — {t2}\nСпорт: {sport}\n"
            f"ДАННЫЕ:\n{context}")
    return await ask_groq(system, user, 1500)


# ───────────── ГЛАВНЫЙ КОНВЕЙЕР ─────────────
async def process_request(text, hint):
    """Возвращает (ok, текст, kind). ok=False: без списания."""
    today = today_msk()
    m = URL_RE.search(text)
    page = ""
    from_link = bool(m)
    nocharge = "\n\n💎 Запрос с баланса НЕ списан."

    if m:
        url = m.group(0).rstrip(").,")
        if re.search(r"/results?/", url, re.I):
            return False, (
                "📜 Это ссылка на страницу РЕЗУЛЬТАТОВ, а не на "
                "предстоящий матч.\n\n"
                "✍️ Пришлите ссылку из раздела «Линия» или "
                "введите команды текстом:\n"
                "Команда1 - Команда2" + nocharge), "LINK_FAIL"
        name, page = await parse_bookmaker_link(url)
        if not name:
            return False, (
                "🔗 Не удалось определить матч по ссылке "
                "(она может быть зашифрована).\n\n"
                "✍️ Введите команды текстом:\n"
                "Команда1 - Команда2" + nocharge), "LINK_FAIL"
        extra = text.replace(m.group(0), " ")
        u_date, u_time, _ = parse_date_from_text(extra, today)
        info = await identify_teams(name, "авто", True)
    else:
        u_date, u_time, clean_text = parse_date_from_text(
            text, today)
        info = await identify_teams(clean_text, hint, False)

    if info is None:
        return False, ("⚠️ ИИ временно недоступен. Попробуйте "
                       "позже." + nocharge), "ERR"
    if info["status"] != "OK":
        return False, (
            "🤔 Не нашёл таких команд или это не спортивный "
            "запрос.\n\n✍️ Введите реальный матч:\n"
            "Команда1 - Команда2" + nocharge), "FAKE"

    t1, t2, sport = info["t1"], info["t2"], info["sport"]
    res = await resolve_match(t1, t2, sport, u_date, u_time,
                              page, from_link)
    st = res["status"]

    if st == "PAST":
        return False, (
            f"⏪ Матч {t1} — {t2} ({sport}) на "
            f"{fmt_date(res['date'])} уже прошёл. Прогноз "
            "делаю только на предстоящие матчи." + nocharge
        ), "PAST"
    if st == "FAR":
        return False, (
            f"📆 Дата {fmt_date(res['date'])} слишком далеко. "
            f"Анализирую матчи в пределах {MAX_DAYS_AHEAD} дней."
            + nocharge), "FAR"
    if st in ("NO_MATCH", "NO_DATE"):
        return False, (
            f"🕒 Команды {t1} — {t2} ({sport}) существуют, но "
            "дату матча в открытых источниках подтвердить "
            "не удалось.\n\n"
            + hint_text(t1, t2) + nocharge), st

    d, t = res.get("date"), res.get("time")
    key = make_match_cache_key(t1, t2, d)
    cached = cache_get(key, today)
    if cached:
        return True, cached, "OK"

    body = await generate_analysis(t1, t2, sport, d,
                                   res["pair"], res["others"])
    if not body:
        return False, ("⚠️ Не удалось получить анализ. "
                       "Попробуйте позже." + nocharge), "ERR"
    header = build_header(t1, t2, sport, d, t, res["source"])
    full = header + "\n\n" + body
    cache_put(key, full, today)
    return True, full, "OK"


# ───────────── КЛАВИАТУРЫ И ТЕКСТЫ ─────────────
def main_kb():
    rows = [
        [KeyboardButton(text="👤 Мой баланс"),
         KeyboardButton(text="💳 Купить запросы")],
        [KeyboardButton(text="⚽ Футбол"),
         KeyboardButton(text="🏒 Хоккей")],
        [KeyboardButton(text="🏐 Волейбол"),
         KeyboardButton(text="🎮 Киберспорт")],
        [KeyboardButton(text="🏀 Баскетбол"),
         KeyboardButton(text="🎾 Теннис")],
        [KeyboardButton(text="🥊 ММА")],
    ]
    return ReplyKeyboardMarkup(keyboard=rows,
                               resize_keyboard=True)


def shop_kb():
    rows = []
    for n, (rub, stars) in PACKS.items():
        rows.append([InlineKeyboardButton(
            text=f"{PACK_LABELS[n]} — {rub} ₽",
            callback_data=f"pack_{n}_{rub}_{stars}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def footer(uid):
    if is_admin(uid):
        return "👑 Режим Владельца (безлимит)"
    return f"💎 Осталось запросов: {get_balance(uid)}"


async def send_long(message, text):
    while text:
        await message.answer(text[:4000])
        text = text[4000:]


# ───────────── ХЕНДЛЕРЫ ─────────────
@dp.message(CommandStart())
async def cmd_start(message: Message):
    ensure_user(message.from_user.id)
    user_sports[message.from_user.id] = "авто"
    await message.answer(
        "🤖 YourAnalysis — спортивная аналитика\n"
        f"{LINE}\n"
        "Пришлите матч текстом:\n"
        "Команда1 - Команда2\n\n"
        "🔗 Или ссылку на матч из любой БК — я сам определю "
        "команды и вид спорта.\n\n"
        "📅 Можно указать дату:\n"
        "Сибирь - Металлург Мг 30 ноября\n\n"
        "Виды спорта: футбол, хоккей, волейбол, киберспорт, "
        "баскетбол, теннис, ММА.\n"
        f"{LINE}\n"
        "🎁 2 бесплатных запроса новичкам.\n"
        "♾ Запросы не сгорают.\n"
        "Если матча или команд нет, запрос не списывается.",
        reply_markup=main_kb())


@dp.message(Command("version"))
async def cmd_version(message: Message):
    await message.answer(
        f"🛠 Версия кода: {BOT_VERSION}\n"
        f"Сегодня (МСК): {fmt_date(today_msk())}")


@dp.message(F.text == "👤 Мой баланс")
async def btn_balance(message: Message):
    await message.answer(footer(message.from_user.id))


@dp.message(F.text == "💳 Купить запросы")
async def btn_shop(message: Message):
    await message.answer(
        "💳 Выберите пакет запросов:\n"
        "Запросы не сгорают.", reply_markup=shop_kb())


@dp.message(F.text.in_(list(SPORT_BUTTONS.keys())))
async def btn_sport(message: Message):
    name, example = SPORT_BUTTONS[message.text]
    user_sports[message.from_user.id] = name
    await message.answer(
        f"{message.text}\n\nВведите матч, например:\n"
        f"{example}\n\nМожно добавить дату: {example} завтра\n"
        "Или пришлите ссылку из БК.")


@dp.callback_query(F.data.startswith("pack_"))
async def cb_pack(call: CallbackQuery):
    _, n, rub, stars = call.data.split("_")
    card = get_cfg("card") or "Реквизиты ещё не заданы"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"⭐ Оплатить {stars} Stars",
            callback_data=f"stars_{n}_{stars}")],
        [InlineKeyboardButton(
            text="✅ Я перевел(а)",
            callback_data=f"paid_{n}_{rub}")],
    ])
    await call.message.answer(
        f"📦 {PACK_LABELS[int(n)]} — {rub} ₽\n{LINE}\n"
        f"💳 Перевод:\n{card}\n\n"
        "После перевода нажмите «Я перевел(а)».\n"
        "Или оплатите Telegram Stars кнопкой выше.",
        reply_markup=kb)
    await call.answer()


@dp.callback_query(F.data.startswith("stars_"))
async def cb_stars(call: CallbackQuery):
    _, n, stars = call.data.split("_")
    await bot.send_invoice(
        chat_id=call.from_user.id,
        title=PACK_LABELS[int(n)],
        description="Пакет запросов для YourAnalysis",
        payload=f"stars_{n}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=PACK_LABELS[int(n)],
                             amount=int(stars))],
    )
    await call.answer()


@dp.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    await q.answer(ok=True)


@dp.message(F.successful_payment)
async def got_payment(message: Message):
    payload = message.successful_payment.invoice_payload
    try:
        n = int(payload.split("_")[1])
    except Exception:
        return
    add_balance(message.from_user.id, n)
    await message.answer(
        f"✅ Оплата получена! Начислено запросов: {n}\n"
        + footer(message.from_user.id))


@dp.callback_query(F.data.startswith("paid_"))
async def cb_paid(call: CallbackQuery):
    _, n, rub = call.data.split("_")
    admin = get_cfg("admin_id")
    if not admin:
        await call.answer("Владелец не назначен", show_alert=True)
        return
    u = call.from_user
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="✅ Подтвердить",
            callback_data=f"appr_{u.id}_{n}"),
        InlineKeyboardButton(
            text="❌ Отклонить",
            callback_data=f"rejc_{u.id}"),
    ]])
    await bot.send_message(
        int(admin),
        f"💰 Заявка на оплату\nПользователь: "
        f"@{u.username or '-'} (ID {u.id})\n"
        f"Пакет: {PACK_LABELS[int(n)]} — {rub} ₽",
        reply_markup=kb)
    await call.message.answer(
        "⏳ Заявка отправлена. Запросы придут после проверки.")
    await call.answer()


@dp.callback_query(F.data.startswith("appr_"))
async def cb_appr(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, uid, n = call.data.split("_")
    add_balance(int(uid), int(n))
    await call.message.edit_text(
        call.message.text + "\n\n✅ Подтверждено")
    try:
        await bot.send_message(
            int(uid),
            f"✅ Оплата подтверждена! Начислено: {n}\n"
            + footer(int(uid)))
    except Exception as e:
        log.warning("notify: %s", e)
    await call.answer()


@dp.callback_query(F.data.startswith("rejc_"))
async def cb_rejc(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    uid = int(call.data.split("_")[1])
    await call.message.edit_text(
        call.message.text + "\n\n❌ Отклонено")
    try:
        await bot.send_message(
            uid, "❌ Оплата не подтверждена. Если это "
                 "ошибка, напишите владельцу.")
    except Exception as e:
        log.warning("notify: %s", e)
    await call.answer()


# ───────────── АДМИН-КОМАНДЫ ─────────────
@dp.message(Command("setadmin"))
async def cmd_setadmin(message: Message):
    cur = get_cfg("admin_id")
    uid = message.from_user.id
    if not cur:
        set_cfg("admin_id", uid)
        await message.answer("👑 Вы назначены владельцем.")
    elif str(uid) == cur:
        await message.answer("Вы уже владелец.")
    else:
        await message.answer("Нет доступа.")


@dp.message(Command("setcard"))
async def cmd_setcard(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Формат: /setcard реквизиты")
        return
    set_cfg("card", parts[1])
    await message.answer("✅ Реквизиты сохранены.")


@dp.message(Command("give"))
async def cmd_give(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split()
    try:
        uid, n = int(parts[1]), int(parts[2])
    except Exception:
        await message.answer("Формат: /give ID количество")
        return
    add_balance(uid, n)
    await message.answer(f"✅ Начислено {n} запр. пользователю {uid}")


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    if not is_admin(message.from_user.id):
        return
    row = db_exec(
        "SELECT COUNT(*), COALESCE(SUM(used),0), "
        "COALESCE(SUM(balance),0) FROM users", fetch="one")
    await message.answer(
        f"📊 Пользователей: {row[0]}\n"
        f"Использовано запросов: {row[1]}\n"
        f"Остатки на балансах: {row[2]}")


# ───────────── ОСНОВНОЙ ОБРАБОТЧИК ─────────────
@dp.message(F.text)
async def handle_text(message: Message):
    uid = message.from_user.id
    text = message.text.strip()
    if text.startswith("/"):
        return
    ensure_user(uid)
    has_link = bool(URL_RE.search(text))

    if not has_link:
        ok, reason = pre_check_user_text(text)
        if not ok:
            await message.answer(reason)
            return

    if not is_admin(uid) and get_balance(uid) <= 0:
        await message.answer(
            "😔 Запросы закончились.\n"
            "💳 Выберите пакет:", reply_markup=shop_kb())
        return

    status = await message.answer(
        "⏳ Проверяю матч, дату и свежие данные...")
    hint = user_sports.get(uid, "авто")
    try:
        ok, result, kind = await process_request(text, hint)
    except Exception as e:
        log.exception("process_request: %s", e)
        ok, result, kind = False, (
            "⚠️ Произошла ошибка. Попробуйте ещё раз.\n"
            "💎 Запрос НЕ списан."), "ERR"
    try:
        await status.delete()
    except Exception:
        pass

    if kind == "LINK_FAIL":
        user_sports[uid] = "авто"

    if not ok:
        await send_long(message, result)
        return

    if not is_admin(uid):
        spend_request(uid)
    await send_long(message, result + "\n" + LINE + "\n"
                    + footer(uid))


async def main():
    init_db()
    log.info("=== СТАРТ БОТА, версия кода: %s ===", BOT_VERSION)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
