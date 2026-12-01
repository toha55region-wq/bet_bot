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

BOT_VERSION = "2026-11-28-r6"

BOT_TOKEN = os.getenv("BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
SERPER_API_KEY = os.getenv("SERPER_API_KEY")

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
DISCLAIMER = "⚠️ Анализ — не гарантия выигрыша. 18+"
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
API_UA = {
    "User-Agent": "YourAnalysisBot/1.0 "
                  "(Telegram sports analytics bot)",
    "Accept": "application/json",
}
BK_DOMAINS = [
    "pari.ru", "winline.ru", "fon.bet", "betboom.ru",
    "ligastavok.ru", "marathonbet.ru", "championat.com",
    "sports.ru", "flashscore.ru", "khl.ru",
]
INTL_DOMAINS = [
    "flashscore.com", "sofascore.com", "espn.com",
    "oddsportal.com", "livescore.com", "fiba.basketball",
    "volleyball.world", "volleybox.net", "eurohoops.net",
    "hltv.org", "liquipedia.net", "tennisexplorer.com",
    "sherdog.com", "tapology.com", "transfermarkt.com",
    "wikipedia.org", "bbc.com", "eurosport.com",
    "sports.ru", "championat.com", "khl.ru",
]

SPORTS = {
    "Футбол": "⚽", "Хоккей": "🏒", "Волейбол": "🏐",
    "Киберспорт": "🎮", "Баскетбол": "🏀", "Теннис": "🎾",
    "ММА": "🥊",
}
SPORT_EN = {
    "Футбол": "football soccer", "Хоккей": "ice hockey",
    "Волейбол": "volleyball", "Киберспорт": "esports",
    "Баскетбол": "basketball", "Теннис": "tennis",
    "ММА": "MMA",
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
SRC_ERR = {}
TAVILY_DEAD = {"v": False}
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
    db_exec(
        "CREATE TABLE IF NOT EXISTS predictions("
        "created TEXT, uid INTEGER, match TEXT, "
        "mdate TEXT, bet TEXT, level TEXT)"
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


def log_prediction(uid, match, mdate, bet, level):
    db_exec("INSERT INTO predictions VALUES(?,?,?,?,?,?)",
            (datetime.now(MSK).strftime("%d.%m %H:%M"),
             uid, match, mdate, bet, level))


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
EN_MON = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5,
    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
    "nov": 11, "dec": 12,
}
MONTH_RE = "|".join(MONTHS.keys())
EN_M = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|"
        r"apr(?:il)?|may|june?|july?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)")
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
RE_EN1 = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + EN_M + r")\b", re.I)
RE_EN2 = re.compile(
    r"\b(" + EN_M + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)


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
    found = []
    rxs = [RE_WORD_DATE, RE_NUM_FULL]
    if allow_short:
        rxs.append(RE_NUM_SHORT)
    for rx in rxs:
        for m in rx.finditer(text):
            d, t = _match_date(m, rx, today)
            if d:
                found.append((d, t))
    for m in RE_EN1.finditer(text):
        mon = EN_MON[m.group(2)[:3].lower()]
        d = make_date(m.group(1), mon, None, today)
        if d:
            found.append((d, None))
    for m in RE_EN2.finditer(text):
        mon = EN_MON[m.group(1)[:3].lower()]
        d = make_date(m.group(2), mon, None, today)
        if d:
            found.append((d, None))
    return found


def parse_date_from_text(text, today):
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


# ───────────── ИСТОЧНИКИ ПОИСКА ─────────────
def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def base_name(n):
    return clean(re.sub(r"\([^)]*\)", " ", n or ""))


def is_women(*names):
    pat = r"\((ж|w|women)\)"
    return any(re.search(pat, n or "", re.I) for n in names)


def stem(name):
    words = re.findall(r"[\wёЁ]+", base_name(name).lower())
    if not words:
        return ""
    w = max(words, key=len)
    return w[:max(4, len(w) - 2)]


def both_in_text(text, t1, t2):
    low = text.lower()
    s1, s2 = stem(t1), stem(t2)
    return bool(s1 and s2 and s1 in low and s2 in low)


def rel(text, *names):
    low = text.lower()
    for n in names:
        s = stem(n)
        if s and s in low:
            return True
    return False


def merge(results):
    seen, out = set(), []
    for r in results:
        if isinstance(r, Exception) or not r:
            continue
        for s in r:
            k = s[:80]
            if s and k not in seen:
                seen.add(k)
                out.append(s)
    return out


def http_json(url, key, params=None, headers=None,
              method="get", payload=None):
    """JSON-запрос с понятной записью ошибки в SRC_ERR."""
    try:
        if method == "post":
            r = httpx.post(url, json=payload, headers=headers,
                           timeout=12)
        else:
            r = httpx.get(url, params=params, headers=headers,
                          timeout=12, follow_redirects=True)
    except Exception as e:
        SRC_ERR[key] = "сеть: " + str(e)[:80]
        return None
    if r.status_code != 200:
        SRC_ERR[key] = "HTTP %s %s" % (
            r.status_code, clean(r.text)[:60])
        return None
    try:
        return r.json()
    except Exception:
        SRC_ERR[key] = "не JSON: " + clean(r.text)[:60]
        return None


def tavily_search(query, domains=None):
    if not tavily:
        SRC_ERR["tavily"] = "нет клиента/ключа"
        return []
    if TAVILY_DEAD["v"]:
        return []
    try:
        kw = dict(query=query, max_results=6,
                  search_depth="basic")
        if domains:
            kw["include_domains"] = domains
        res = tavily.search(**kw)
        SRC_ERR["tavily"] = "ok"
        return [clean(r.get("title", "") + ". "
                      + r.get("content", ""))
                for r in res.get("results", [])]
    except Exception as e:
        msg = str(e)
        SRC_ERR["tavily"] = msg[:90]
        if "403" in msg or "401" in msg:
            TAVILY_DEAD["v"] = True
            SRC_ERR["tavily"] = "отключён до перезапуска: " \
                + msg[:60]
        log.warning("Tavily: %s", e)
        return []


def serper_search(query, gl="us", hl="en"):
    if not SERPER_API_KEY:
        SRC_ERR["serper"] = "нет SERPER_API_KEY"
        return []
    data = http_json(
        "https://google.serper.dev/search", "serper",
        headers={"X-API-KEY": SERPER_API_KEY,
                 "Content-Type": "application/json"},
        method="post",
        payload={"q": query, "gl": gl, "hl": hl, "num": 8})
    if not data:
        return []
    out = []
    for r in (data.get("organic") or [])[:8]:
        out.append(clean("%s. %s %s" % (
            r.get("title", ""), r.get("snippet", ""),
            r.get("date", ""))))
    SRC_ERR["serper"] = "ok" if out else "пусто"
    return out


def parse_rss(content):
    out = []
    root = ET.fromstring(content)
    for item in root.iter("item"):
        title = item.findtext("title") or ""
        desc = html.unescape(item.findtext("description") or "")
        desc = re.sub(r"<[^>]+>", " ", desc)
        out.append(clean(title + ". " + desc))
    return out


def rss_search(query, lang="ru"):
    key = "rss_" + lang
    out = []
    if lang == "ru":
        g = ("https://news.google.com/rss/search?q="
             + quote(query + " when:14d")
             + "&hl=ru&gl=RU&ceid=RU:ru")
    else:
        g = ("https://news.google.com/rss/search?q="
             + quote(query + " when:14d")
             + "&hl=en-US&gl=US&ceid=US:en")
    b = ("https://www.bing.com/news/search?q="
         + quote(query) + "&format=rss")
    errs = []
    for url in (g, b):
        try:
            r = httpx.get(url, headers=UA, timeout=10,
                          follow_redirects=True)
            if r.status_code != 200:
                errs.append("HTTP %s" % r.status_code)
                continue
            out += parse_rss(r.content)
        except Exception as e:
            errs.append(str(e)[:50])
    SRC_ERR[key] = "ok" if out else "; ".join(errs) or "пусто"
    return out[:14]


def bing_web(query):
    url = ("https://www.bing.com/search?q=" + quote(query)
           + "&format=rss&count=10")
    try:
        r = httpx.get(url, headers=UA, timeout=10,
                      follow_redirects=True)
        if r.status_code != 200:
            SRC_ERR["bing_web"] = "HTTP %s" % r.status_code
            return []
        out = parse_rss(r.content)
        SRC_ERR["bing_web"] = "ok" if out else "пусто"
        return out[:10]
    except Exception as e:
        SRC_ERR["bing_web"] = str(e)[:80]
        return []


def wiki_search(query, lang="en"):
    url = "https://%s.wikipedia.org/w/api.php" % lang
    params = {
        "action": "query", "generator": "search",
        "gsrsearch": query, "gsrlimit": 3,
        "prop": "extracts", "exintro": 1, "explaintext": 1,
        "exchars": 700, "format": "json",
    }
    data = http_json(url, "wiki", params=params,
                     headers=API_UA)
    if not data:
        return []
    pages = (data.get("query") or {}).get("pages") or {}
    out = [clean(p.get("title", "") + ". "
                 + p.get("extract", ""))
           for p in pages.values()]
    SRC_ERR["wiki"] = "ok" if out else "пусто"
    return out


def alt_or_empty(alt, base):
    a = base_name(alt)
    if not a or a in ("-", "—"):
        return ""
    if a.lower() == base_name(base).lower():
        return ""
    return a


async def english_names(t1, t2, sport):
    """Возвращает (en1, alt1, en2, alt2, league)."""
    system = (
        "Переведи названия спортивных команд или спортсменов "
        "на английский так, как их пишут в международных "
        "источниках (Flashscore, Sofascore, Wikipedia).\n"
        "Для каждой команды дай основное написание (EN) и "
        "ОДНО альтернативное (ALT): официальное полное "
        "название клуба или другая транслитерация. Если "
        "альтернативы нет - пиши '-'.\n"
        "Пометку (ж) отбрасывай. Назови лигу или турнир, где "
        "играют команды (если знаешь), иначе '-'.\n"
        "Ответ строго:\nEN1: ...\nALT1: ...\nEN2: ...\n"
        "ALT2: ...\nЛИГА: ..."
    )
    user = "Спорт: %s\n1: %s\n2: %s" % (sport, t1, t2)
    ans = await ask_groq(system, user, 150)
    e1, e2 = base_name(t1), base_name(t2)
    a1 = a2 = league = ""
    if ans:
        def grab(tag):
            mm = re.search(tag + r":\s*(.+)", ans)
            return clean(mm.group(1)) if mm else ""
        e1 = grab("EN1") or e1
        e2 = grab("EN2") or e2
        a1 = alt_or_empty(grab("ALT1"), e1)
        a2 = alt_or_empty(grab("ALT2"), e2)
        league = grab("ЛИГА")
        if league in ("-", "—"):
            league = ""
    return e1, a1, e2, a2, league


async def gather_team(ru, en, alt, sport, women, league):
    rb, eb = base_name(ru), base_name(en)
    sp = SPORT_EN.get(sport, sport)
    w = " women" if women else ""
    wr = " женщины" if women else ""
    jobs = [
        asyncio.to_thread(wiki_search, eb + " " + sp, "en"),
        asyncio.to_thread(
            serper_search,
            eb + w + " " + sp + " recent results form"),
        asyncio.to_thread(
            serper_search,
            rb + wr + " " + sport + " последние матчи",
            "ru", "ru"),
        asyncio.to_thread(
            tavily_search,
            eb + w + " " + sp + " recent results injuries",
            INTL_DOMAINS),
        asyncio.to_thread(
            bing_web, eb + w + " " + sp + " results"),
        asyncio.to_thread(rss_search, eb + w + " " + sp, "en"),
        asyncio.to_thread(
            rss_search, rb + wr + " " + sport, "ru"),
    ]
    if alt:
        jobs.append(asyncio.to_thread(
            serper_search,
            alt + w + " " + sp + " results schedule"))
        jobs.append(asyncio.to_thread(
            wiki_search, alt + " " + sp, "en"))
    if league:
        jobs.append(asyncio.to_thread(
            serper_search,
            eb + " " + league + w + " standings results"))
    res = await asyncio.gather(*jobs, return_exceptions=True)
    return merge(res)


async def gather_pair(t1, t2, e1, e2, a1, a2, sport, women):
    r1, r2 = base_name(t1), base_name(t2)
    b1, b2 = base_name(e1), base_name(e2)
    sp = SPORT_EN.get(sport, sport)
    w = " women" if women else ""
    jobs = [
        asyncio.to_thread(
            serper_search,
            b1 + " vs " + b2 + w + " " + sp
            + " head to head preview"),
        asyncio.to_thread(
            serper_search,
            r1 + " " + r2 + " расписание матч дата",
            "ru", "ru"),
        asyncio.to_thread(
            tavily_search,
            r1 + " " + r2 + " расписание матч дата начала",
            BK_DOMAINS),
        asyncio.to_thread(
            tavily_search,
            b1 + " vs " + b2 + w + " " + sp
            + " prediction h2h",
            INTL_DOMAINS),
        asyncio.to_thread(
            bing_web, b1 + " vs " + b2 + w + " " + sp),
        asyncio.to_thread(
            rss_search, b1 + " " + b2 + w + " " + sp, "en"),
        asyncio.to_thread(
            rss_search, r1 + " " + r2 + " " + sport, "ru"),
    ]
    if a1 or a2:
        jobs.append(asyncio.to_thread(
            serper_search,
            (a1 or b1) + " vs " + (a2 or b2) + w + " " + sp
            + " odds prediction"))
    res = await asyncio.gather(*jobs, return_exceptions=True)
    return merge(res)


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


def data_level(n1, n2, npair):
    if n1 + n2 + npair < 3 or (n1 == 0 and n2 == 0):
        return "none"
    if n1 >= 3 and n2 >= 3 and npair >= 1:
        return "высокая"
    if n1 >= 2 and n2 >= 2:
        return "средняя"
    return "низкая"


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
        "организации, сборные или спортсмены) и вид спорта.\n"
        "Вид спорта определяй ПО САМИМ КОМАНДАМ. Кнопка "
        "пользователя - лишь подсказка на случай неясности.\n"
        "Пометку (ж) у женских команд СОХРАНЯЙ в названии.\n"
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
    user = "Запрос: %s\nКнопка пользователя: %s" % (text, hint)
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
    blobs = re.findall(
        r"<script[^>]*(?:ld\+json|__NEXT_DATA__)[^>]*>"
        r"(.*?)</script>", raw, re.I | re.S)
    blobs = [b[:1500] for b in blobs[:3]]
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw,
                  flags=re.I | re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    head = " ".join(title + metas[:10] + blobs)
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
        "матчей, общая страница сайта или надёжно определить "
        "нельзя - ответь UNKNOWN. Ничего не придумывай.\n"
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


# ───────────── ПРОВЕРКА МАТЧА И ДАННЫХ ─────────────
async def resolve_match(t1, t2, sport, u_date, u_time,
                        page, from_link):
    today = today_msk()
    limit = today + timedelta(days=MAX_DAYS_AHEAD)
    if u_date:
        if u_date < today:
            return {"status": "PAST", "date": u_date}
        if u_date > limit:
            return {"status": "FAR", "date": u_date}

    e1, a1, e2, a2, league = await english_names(t1, t2, sport)
    women = is_women(t1, t2)
    d1, d2, dp = await asyncio.gather(
        gather_team(t1, e1, a1, sport, women, league),
        gather_team(t2, e2, a2, sport, women, league),
        gather_pair(t1, t2, e1, e2, a1, a2, sport, women),
    )
    team1 = [s for s in d1 if rel(s, t1, e1, a1)]
    team2 = [s for s in d2 if rel(s, t2, e2, a2)]
    pair = [s for s in dp
            if both_in_text(s, t1, t2)
            or both_in_text(s, e1, e2)
            or both_in_text(s, a1 or e1, a2 or e2)]
    if page:
        pair += windows_around(page, t1, t2)
    level = data_level(len(team1), len(team2), len(pair))
    d, t = pick_date(pair, today)
    log.info("resolve %s | %s (%s/%s | %s/%s | %s): t1=%d t2=%d "
             "pair=%d level=%s search_date=%s user_date=%s",
             t1, t2, e1, a1, e2, a2, league, len(team1),
             len(team2), len(pair), level, d, u_date)
    log.info("sources: %s", SRC_ERR)

    base = {"team1": team1, "team2": team2, "pair": pair,
            "level": level}
    if level == "none":
        return dict(base, status="NO_DATA")
    if u_date:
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
            + t1 + " - " + t2 + " 30 ноября 18:30\n"
            "Можно и так: завтра, 30.11, 30.11.26")


# ───────────── АНАЛИЗ ─────────────
def build_header(t1, t2, sport, d, t, source, level):
    icon = SPORTS.get(sport, "🏅")
    lines = ["🏆 МАТЧ: %s — %s" % (t1, t2)]
    if d:
        ds = fmt_date(d) + (", %s МСК" % t if t else "")
        lines.append("📅 Дата: " + ds)
        if source == "user":
            lines.append("✍️ Дата указана вами")
        elif source == "search":
            lines.append("🔎 Дата из источников, сверьте с БК")
    else:
        lines.append("📅 Дата: по линии БК (уточните)")
    lines.append("%s Дисциплина: %s" % (icon, sport))
    lines.append("📡 Полнота данных: " + level)
    lines.append(LINE)
    return "\n".join(lines)


def fmt_block(items, n=7, w=320):
    return "\n".join("- " + s[:w] for s in items[:n]) \
        or "(данных нет)"


async def generate_analysis(t1, t2, sport, d, res):
    date_s = fmt_date(d) if d else "не указана"
    system = (
        "Ты спортивный аналитик. Пиши по-русски, коротко, "
        "для экрана телефона.\n"
        "Используй ТОЛЬКО факты из блоков ДАННЫЕ (часть "
        "данных на английском - переводи). Форму оценивай по "
        "результатам последних матчей, если они есть.\n"
        "Если по отдельному пункту фактов нет - пиши коротко "
        "'нет подтверждённых данных', но остальные пункты "
        "заполняй.\n"
        "НЕ выдумывай фамилии, травмы, счета и даты. "
        "Дата матча: " + date_s + ". Других дат не пиши.\n"
        "Полнота данных: " + res["level"] + ". Если данных "
        "мало или силы команд равны - пиши в основной ставке "
        "'пропустить матч' и объясни почему.\n"
        "Не обещай выигрыш.\n"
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
    user = (
        "Матч: %s — %s\nСпорт: %s\n\n"
        "ДАННЫЕ О КОМАНДЕ 1 (%s):\n%s\n\n"
        "ДАННЫЕ О КОМАНДЕ 2 (%s):\n%s\n\n"
        "ДАННЫЕ ОБ ОБЕИХ / H2H:\n%s"
    ) % (t1, t2, sport, t1, fmt_block(res["team1"]),
         t2, fmt_block(res["team2"]),
         fmt_block(res["pair"]))
    return await ask_groq(system, user, 1500)


# ───────────── ГЛАВНЫЙ КОНВЕЙЕР ─────────────
async def process_request(text, hint, uid):
    """Возвращает (ok, текст, kind). ok=False: без списания."""
    today = today_msk()
    m = URL_RE.search(text)
    page = ""
    from_link = bool(m)
    nocharge = "\n\n💎 Запрос с баланса НЕ списан."

    if m:
        url = m.group(0).rstrip(").,")
        extra = text.replace(m.group(0), " ")
        u_date, u_time, extra_clean = parse_date_from_text(
            extra, today)
        words = re.findall(r"[\wёЁ]+", extra_clean)
        if len(words) >= 2 and len(extra_clean) >= 5:
            from_link = False
            info = await identify_teams(
                extra_clean, hint, False)
        else:
            if re.search(r"/results?/", url, re.I):
                return False, (
                    "📜 Это страница РЕЗУЛЬТАТОВ, а не "
                    "предстоящего матча.\n\n"
                    "✍️ Пришлите ссылку из «Линии» или "
                    "добавьте названия в сообщение:\n"
                    "ссылка + Команда1 - Команда2"
                    + nocharge), "LINK_FAIL"
            name, page = await parse_bookmaker_link(url)
            if not name:
                return False, (
                    "🔗 Не смог прочитать матч по ссылке: БК "
                    "подгружает названия скриптом и не отдаёт "
                    "их ботам.\n\n"
                    "✍️ Два быстрых способа:\n"
                    "1) Ссылка и названия в одном сообщении:\n"
                    "https://... Команда1 - Команда2 2 декабря\n"
                    "2) Просто текстом:\n"
                    "Команда1 - Команда2 2 декабря"
                    + nocharge), "LINK_FAIL"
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
            "⏪ Матч %s — %s (%s) на %s уже прошёл. Прогноз "
            "делаю только на предстоящие матчи."
            % (t1, t2, sport, fmt_date(res["date"]))
            + nocharge), "PAST"
    if st == "FAR":
        return False, (
            "📆 Дата %s слишком далеко. Анализирую матчи в "
            "пределах %d дней."
            % (fmt_date(res["date"]), MAX_DAYS_AHEAD)
            + nocharge), "FAR"
    if st == "NO_DATA":
        return False, (
            "🔎 По матчу %s — %s (%s) я не нашёл достаточно "
            "данных ни в российских, ни в зарубежных "
            "источниках. Чтобы не выдумывать, анализ не "
            "делаю.\n\n"
            "Попробуйте написать названия иначе (например, "
            "как в БК или по-английски)." % (t1, t2, sport)
            + nocharge), "NO_DATA"
    if st in ("NO_MATCH", "NO_DATE"):
        return False, (
            "🕒 Команды %s — %s (%s) существуют, но дату "
            "матча в открытых источниках подтвердить не "
            "удалось.\n\n" % (t1, t2, sport)
            + hint_text(t1, t2) + nocharge), st

    d, t = res.get("date"), res.get("time")
    key = make_match_cache_key(t1, t2, d)
    cached = cache_get(key, today)
    if cached:
        return True, cached, "OK"

    body = await generate_analysis(t1, t2, sport, d, res)
    if not body:
        return False, ("⚠️ Не удалось получить анализ. "
                       "Попробуйте позже." + nocharge), "ERR"
    header = build_header(t1, t2, sport, d, t,
                          res["source"], res["level"])
    full = header + "\n\n" + body
    cache_put(key, full, today)
    mb = re.search(r"Основная ставка:\s*(.+)", body)
    bet = clean(mb.group(1))[:120] if mb else ""
    log_prediction(uid, "%s — %s" % (t1, t2),
                   fmt_date(d) if d else "-", bet,
                   res["level"])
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
            text="%s — %s ₽" % (PACK_LABELS[n], rub),
            callback_data="pack_%s_%s_%s" % (n, rub, stars))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def footer(uid):
    if is_admin(uid):
        return "👑 Режим Владельца (безлимит)"
    return "💎 Осталось запросов: %s" % get_balance(uid)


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
        + LINE + "\n"
        "Пришлите матч текстом:\n"
        "Команда1 - Команда2\n\n"
        "🔗 Или ссылку на матч из БК. Если БК скрывает "
        "названия, добавьте их текстом в то же сообщение.\n\n"
        "📅 Можно указать дату:\n"
        "Сибирь - Металлург Мг 30 ноября\n\n"
        "🌍 Источники: российские и зарубежные.\n"
        "Виды спорта: футбол, хоккей, волейбол, киберспорт, "
        "баскетбол, теннис, ММА.\n"
        + LINE + "\n"
        "🎁 2 бесплатных запроса новичкам.\n"
        "♾ Запросы не сгорают.\n"
        "Если матча, команд или данных нет, запрос не "
        "списывается.\n\n" + DISCLAIMER,
        reply_markup=main_kb())


@dp.message(Command("version"))
async def cmd_version(message: Message):
    await message.answer(
        "🛠 Версия кода: %s\nСегодня (МСК): %s"
        % (BOT_VERSION, fmt_date(today_msk())))


@dp.message(Command("diag"))
async def cmd_diag(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Команда только для владельца.")
        return
    await message.answer("⏳ Проверяю источники...")
    q = "Real Madrid Barcelona football"
    tests = [
        ("serper", serper_search, (q,)),
        ("tavily", tavily_search, (q, INTL_DOMAINS)),
        ("rss_ru", rss_search, ("Реал Мадрид Барселона", "ru")),
        ("rss_en", rss_search, (q, "en")),
        ("bing_web", bing_web, (q,)),
        ("wiki", wiki_search, (q, "en")),
    ]
    lines = []
    for name, fn, args in tests:
        try:
            res = await asyncio.to_thread(fn, *args)
        except Exception as e:
            res = []
            SRC_ERR[name] = str(e)[:80]
        mark = "✅" if res else "❌"
        lines.append("%s %s: %d | %s" % (
            mark, name, len(res), SRC_ERR.get(name, "")))
    page = await fetch_page_text("https://www.pari.ru/")
    lines.append("🔗 страница pari.ru: %d симв." % len(page))
    await message.answer("🔧 Диагностика (%s):\n%s"
                         % (BOT_VERSION, "\n".join(lines)))


@dp.message(Command("history"))
async def cmd_history(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer(
            "Команда только для владельца. Ваш ID: %s"
            % message.from_user.id)
        return
    try:
        rows = db_exec(
            "SELECT created, match, mdate, bet, level "
            "FROM predictions ORDER BY rowid DESC LIMIT 15",
            fetch="all") or []
        if not rows:
            await message.answer("Прогнозов пока нет.")
            return
        out = ["📒 Последние прогнозы:"]
        for c, mt, md, bet, lv in rows:
            out.append("%s | %s | %s\n  ➜ %s (%s)"
                       % (c, mt, md, bet, lv))
        await send_long(message, "\n".join(out))
    except Exception as e:
        log.exception("history: %s", e)
        await message.answer("Ошибка /history: %s"
                             % str(e)[:200])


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
        "%s\n\nВведите матч, например:\n%s\n\n"
        "Можно добавить дату: %s завтра\n"
        "Или пришлите ссылку из БК." % (
            message.text, example, example))


@dp.callback_query(F.data.startswith("pack_"))
async def cb_pack(call: CallbackQuery):
    _, n, rub, stars = call.data.split("_")
    card = get_cfg("card") or "Реквизиты ещё не заданы"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="⭐ Оплатить %s Stars" % stars,
            callback_data="stars_%s_%s" % (n, stars))],
        [InlineKeyboardButton(
            text="✅ Я перевел(а)",
            callback_data="paid_%s_%s" % (n, rub))],
    ])
    await call.message.answer(
        "📦 %s — %s ₽\n%s\n💳 Перевод:\n%s\n\n"
        "После перевода нажмите «Я перевел(а)».\n"
        "Или оплатите Telegram Stars кнопкой выше." % (
            PACK_LABELS[int(n)], rub, LINE, card),
        reply_markup=kb)
    await call.answer()


@dp.callback_query(F.data.startswith("stars_"))
async def cb_stars(call: CallbackQuery):
    _, n, stars = call.data.split("_")
    await bot.send_invoice(
        chat_id=call.from_user.id,
        title=PACK_LABELS[int(n)],
        description="Пакет запросов для YourAnalysis",
        payload="stars_%s" % n,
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
        "✅ Оплата получена! Начислено запросов: %s\n%s"
        % (n, footer(message.from_user.id)))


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
            callback_data="appr_%s_%s" % (u.id, n)),
        InlineKeyboardButton(
            text="❌ Отклонить",
            callback_data="rejc_%s" % u.id),
    ]])
    await bot.send_message(
        int(admin),
        "💰 Заявка на оплату\nПользователь: @%s (ID %s)\n"
        "Пакет: %s — %s ₽" % (
            u.username or "-", u.id,
            PACK_LABELS[int(n)], rub),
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
            "✅ Оплата подтверждена! Начислено: %s\n%s"
            % (n, footer(int(uid))))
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
    await message.answer(
        "✅ Начислено %s запр. пользователю %s" % (n, uid))


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    if not is_admin(message.from_user.id):
        return
    row = db_exec(
        "SELECT COUNT(*), COALESCE(SUM(used),0), "
        "COALESCE(SUM(balance),0) FROM users", fetch="one")
    await message.answer(
        "📊 Пользователей: %s\n"
        "Использовано запросов: %s\n"
        "Остатки на балансах: %s" % (row[0], row[1], row[2]))


# ───────────── ОСНОВНОЙ ОБРАБОТЧИК ─────────────
@dp.message(F.text)
async def handle_text(message: Message):
    uid = message.from_user.id
    text = message.text.strip()
    if text.startswith("/"):
        await message.answer(
            "Неизвестная команда. Отправьте матч текстом: "
            "Команда1 - Команда2")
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
        "⏳ Ищу данные в российских и зарубежных "
        "источниках (до 40 сек)...")
    hint = user_sports.get(uid, "авто")
    try:
        ok, result, kind = await process_request(
            text, hint, uid)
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
    await send_long(
        message,
        result + "\n" + LINE + "\n" + DISCLAIMER
        + "\n" + footer(uid))


async def main():
    init_db()
    log.info("=== СТАРТ БОТА, версия кода: %s ===", BOT_VERSION)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
