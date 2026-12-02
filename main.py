import os
import re
import json
import html
import shutil
import asyncio
import logging
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone, date
from urllib.parse import quote
import httpx
from dotenv import load_dotenv
from groq import Groq
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton,
    LabeledPrice, FSInputFile,
    BotCommand, BotCommandScopeChat, BotCommandScopeDefault,
)
BOT_VERSION = "2026-12-02-r13"
load_dotenv()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")
BOT_TOKEN = os.getenv("BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
SERPER_API_KEY = os.getenv("SERPER_API_KEY")
DB_PATH = os.getenv("DB_PATH", "bot_database.db")
MSK = timezone(timedelta(hours=3))
MAX_DAYS_AHEAD = 14
RECENT_DAYS = 75
H2H_DAYS = 1100
LINE = "──────────────"
DISCLAIMER = "⚠️ Анализ — не гарантия выигрыша. 18+"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
API_UA = "YourAnalysisBot/1.0 (sports analysis telegram bot)"
SPORTS = {
    "football": ("⚽", "Футбол"),
    "hockey": ("🏒", "Хоккей"),
    "volleyball": ("🏐", "Волейбол"),
    "esports": ("🎮", "Киберспорт"),
    "basketball": ("🏀", "Баскетбол"),
    "tennis": ("🎾", "Теннис"),
    "mma": ("🥊", "ММА"),
}
SPORT_BTNS = {f"{v[0]} {v[1]}": k for k, v in SPORTS.items()}
PACKS = {
    1: (50, 25, "1 запрос"),
    5: (250, 125, "5 запросов"),
    12: (500, 250, "12 запросов (10+2 🎁)"),
    30: (1000, 500, "30 запросов (25+5 🎁)"),
}
URL_RE = re.compile(r"https?://\S+")
HTTP = None
BUSY = set()
HINTS = {}
PENDING = {}
ASK = "__ASK_SPORT__"
ADMIN_BTN = "🛠 Команды админа"
TAVILY_DEAD = {"v": False}
LAST_DB_ERROR = {"text": ""}
LAST = {
    "title": "", "sport": "", "t1": [], "t2": [], "pair": [],
    "dbg": "", "status": "", "at": "",
}
# ---------------------------------------------------------------
# Сообщения
# ---------------------------------------------------------------
MSG_NO_BALANCE = (
    "😔 Запросы закончились.\n"
    "Нажмите «💳 Купить запросы», чтобы пополнить баланс."
)
MSG_FAKE = (
    "🤔 Не вижу двух реальных команд или спортсменов.\n"
    "Напишите матч так: Спартак - ЦСКА\n"
    "Запрос не списан."
)
MSG_UNSUPPORTED = (
    "🙅 Этот вид спорта я пока не разбираю.\n"
    "Поддерживаю: футбол, хоккей, волейбол, киберспорт, "
    "баскетбол, теннис, ММА.\nЗапрос не списан."
)
MSG_AI_DOWN = (
    "⚠️ ИИ-сервис временно недоступен. Попробуйте через минуту.\n"
    "Запрос не списан."
)
MSG_NO_DATA = (
    "📭 Не нашёл проверенных результатов матчей этих команд. "
    "Анализ был бы пустым.\n"
    "Попробуйте написать полные названия клубов.\n"
    "Запрос не списан."
)
MSG_RESULT_PAGE = (
    "📄 Это страница РЕЗУЛЬТАТОВ, матч уже сыгран.\n"
    "Пришлите ссылку на предстоящий матч или напишите команды "
    "текстом.\nЗапрос не списан."
)
MSG_ENCRYPTED = (
    "🔐 Не смог прочитать команды из ссылки: букмекер прячет их "
    "в скрипте.\nНапишите команды рядом со ссылкой или без неё:\n"
    "Команда 1 - Команда 2\nЗапрос не списан."
)
MSG_BAD = "🚫 Такие сообщения я не принимаю. Напишите матч: Команда 1 - Команда 2"
MSG_SPAM = "🚫 Похоже на спам. Напишите матч: Команда 1 - Команда 2"
MSG_GREET = (
    "👋 Привет! Напишите матч, например: Спартак - ЦСКА\n"
    "Или пришлите ссылку на матч из БК."
)
MSG_NEED_TWO = (
    "✍️ Нужны две команды, например: Спартак - ЦСКА\n"
    "Можно добавить дату и время: Спартак - ЦСКА 05.12 19:30"
)
WELCOME = (
    "👋 Я YourAnalysis — разбираю матчи по свежим данным.\n\n"
    "Как пользоваться:\n"
    "1) Напишите матч: Спартак - ЦСКА\n"
    "2) Можно добавить дату и время по Москве (время через "
    "двоеточие): Спартак - ЦСКА 05.12 19:30\n"
    "3) Или пришлите ссылку на матч из БК. Если БК шифрует ссылку "
    "и я не вижу команды, напишите их рядом со ссылкой.\n"
    "4) Пишите полные названия клубов, например: "
    "Кливленд Кавальерс - Индиана Пэйсерс.\n\n"
    "В каждом прогнозе указана уверенность: чем меньше данных "
    "нашлось, тем осторожнее вывод.\n\n"
    "Виды спорта: футбол, хоккей, волейбол, киберспорт, "
    "баскетбол, теннис, ММА.\n"
    "🎁 2 бесплатных запроса новым пользователям.\n"
    "Запрос списывается только за готовый анализ.\n\n"
    "⚠️ Анализ — не гарантия выигрыша. 18+"
)
ADMIN_HELP = (
    "🛠 КОМАНДЫ АДМИНА\n"
    f"{LINE}\n"
    "📊 Состояние\n"
    "/stats — пользователи, запросы, остатки, кэш, "
    "путь и размер БД, дата создания БД, число запусков\n"
    "/history — 15 последних прогнозов со ставками\n"
    "/diag — проверка источников поиска (Serper, RSS, Wiki)\n"
    "/version — версия кода и дата\n\n"
    "🔬 Диагностика матча\n"
    "/frags — статус последнего запроса (идёт расчёт, готово, "
    "из кэша), что принял бот: принято/отброшено и почему, ниже "
    "сырые фрагменты: ✅ результаты, 🎲 прогнозы, • прочее. "
    "Нажимайте после готового ответа\n"
    "/alias Ханкук = Heungkuk Pink Spiders — задать "
    "английское название команды. Без аргументов показывает "
    "список\n"
    "/clearcache — очистить кэш (после /alias или правок)\n\n"
    "💰 Деньги и пользователи\n"
    "/give ID n — начислить n запросов пользователю "
    "(например /give 123456789 5)\n"
    "/setcard реквизиты — текст реквизитов для ручной оплаты\n"
    "/myid — узнать свой Telegram ID\n\n"
    "💾 База данных\n"
    "/backup — прислать копию БД файлом. Чтобы восстановить, "
    "отправьте этот .db файл боту\n"
    "/setadmin — назначить админа (не работает, если задан "
    "ADMIN_ID)\n\n"
    f"{LINE}\n"
    "Для админа нет списания запросов и нет лимита."
)
ADMIN_MENU = [
    ("admin", "Список команд админа"),
    ("stats", "Статистика и состояние БД"),
    ("history", "15 последних прогнозов"),
    ("frags", "Что принял бот из поиска"),
    ("diag", "Проверка источников"),
    ("alias", "Англ. название команды"),
    ("clearcache", "Очистить кэш"),
    ("give", "Начислить запросы: ID n"),
    ("setcard", "Задать реквизиты"),
    ("backup", "Копия БД файлом"),
    ("version", "Версия кода"),
    ("myid", "Мой Telegram ID"),
    ("start", "Главное меню"),
]
USER_MENU = [
    ("start", "Главное меню"),
    ("myid", "Мой Telegram ID"),
    ("version", "Версия бота"),
]
# ---------------------------------------------------------------
# База данных
# ---------------------------------------------------------------
def db_exec(sql, args=(), fetch=None):
    con = sqlite3.connect(DB_PATH, timeout=10)
    try:
        cur = con.execute(sql, args)
        res = None
        if fetch == "one":
            res = cur.fetchone()
        elif fetch == "all":
            res = cur.fetchall()
        con.commit()
        return res
    finally:
        con.close()
def init_db():
    folder = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(folder, exist_ok=True)
    db_exec(
        "CREATE TABLE IF NOT EXISTS users("
        "user_id INTEGER PRIMARY KEY, "
        "balance INTEGER DEFAULT 2, used INTEGER DEFAULT 0)"
    )
    db_exec("CREATE TABLE IF NOT EXISTS config(key TEXT, value TEXT)")
    db_exec(
        "CREATE TABLE IF NOT EXISTS match_cache("
        "cache_key TEXT, analysis TEXT, created_date TEXT)"
    )
    db_exec(
        "CREATE TABLE IF NOT EXISTS forecasts("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "created TEXT, uid INTEGER, teams TEXT, "
        "mdate TEXT, bet TEXT, level TEXT)"
    )
    if not get_config("db_created"):
        stamp = datetime.now(MSK).strftime("%d.%m.%Y %H:%M")
        set_config("db_created", stamp)
    try:
        n = int(get_config("starts", "0") or 0) + 1
    except ValueError:
        n = 1
    set_config("starts", str(n))
def get_config(key, default=""):
    row = db_exec(
        "SELECT value FROM config WHERE key=?", (key,), "one"
    )
    return row[0] if row else default
def set_config(key, value):
    db_exec("DELETE FROM config WHERE key=?", (key,))
    db_exec("INSERT INTO config(key, value) VALUES(?,?)", (key, value))
def admin_id():
    env = (os.getenv("ADMIN_ID") or "").strip()
    return env or get_config("admin_id")
def is_admin(uid):
    a = admin_id()
    return bool(a) and a == str(uid)
def ensure_user(uid):
    row = db_exec(
        "SELECT balance FROM users WHERE user_id=?", (uid,), "one"
    )
    if row is None:
        db_exec(
            "INSERT INTO users(user_id, balance, used) VALUES(?,2,0)",
            (uid,),
        )
def get_balance(uid):
    row = db_exec(
        "SELECT balance FROM users WHERE user_id=?", (uid,), "one"
    )
    return int(row[0]) if row and row[0] is not None else 0
def get_used(uid):
    row = db_exec(
        "SELECT used FROM users WHERE user_id=?", (uid,), "one"
    )
    return int(row[0]) if row and row[0] is not None else 0
def add_balance(uid, n):
    ensure_user(uid)
    db_exec(
        "UPDATE users SET balance = balance + ? WHERE user_id=?",
        (n, uid),
    )
def spend(uid):
    ensure_user(uid)
    if is_admin(uid):
        db_exec(
            "UPDATE users SET used = used + 1 WHERE user_id=?", (uid,)
        )
    else:
        db_exec(
            "UPDATE users SET balance = balance - 1, used = used + 1 "
            "WHERE user_id=?",
            (uid,),
        )
def footer(uid):
    if is_admin(uid):
        return "👑 Режим Владельца (безлимит)"
    return f"💎 Осталось запросов: {get_balance(uid)}"
def get_cache(key, today_s):
    row = db_exec(
        "SELECT analysis FROM match_cache "
        "WHERE cache_key=? AND created_date=?",
        (key, today_s),
        "one",
    )
    return row[0] if row else None
def set_cache(key, text, today_s):
    db_exec("DELETE FROM match_cache WHERE cache_key=?", (key,))
    db_exec(
        "INSERT INTO match_cache(cache_key, analysis, created_date) "
        "VALUES(?,?,?)",
        (key, text, today_s),
    )
def save_forecast(uid, teams, mdate_s, text, level):
    mm = re.search(r"Основная ставка:\s*(.+)", text)
    bet = mm.group(1).strip() if mm else ""
    now = datetime.now(MSK).strftime("%d.%m %H:%M")
    try:
        db_exec(
            "INSERT INTO forecasts(created, uid, teams, mdate, bet, "
            "level) VALUES(?,?,?,?,?,?)",
            (now, uid, teams, mdate_s, bet, level),
        )
        LAST_DB_ERROR["text"] = ""
        log.info("forecast saved: %s", teams)
    except Exception as e:
        LAST_DB_ERROR["text"] = repr(e)
        log.exception("save_forecast failed")
def db_report():
    try:
        size = os.path.getsize(DB_PATH)
    except OSError:
        size = -1
    users = db_exec(
        "SELECT COUNT(*), COALESCE(SUM(used),0), "
        "COALESCE(SUM(balance),0) FROM users",
        fetch="one",
    )
    fc = db_exec("SELECT COUNT(*) FROM forecasts", fetch="one")[0]
    cc = db_exec("SELECT COUNT(*) FROM match_cache", fetch="one")[0]
    env_adm = "да" if os.getenv("ADMIN_ID") else "нет"
    return (
        f"📊 Пользователей: {users[0]}\n"
        f"Использовано запросов: {users[1]}\n"
        f"Остатки на балансах: {users[2]}\n"
        f"Прогнозов в истории: {fc}\n"
        f"Записей в кэше: {cc}\n"
        f"БД: {os.path.abspath(DB_PATH)}\n"
        f"Размер файла: {size} байт\n"
        f"🗓 БД создана: {get_config('db_created', '?')}\n"
        f"🔁 Запусков бота с тех пор: {get_config('starts', '?')}\n"
        f"ADMIN_ID в переменных: {env_adm}\n"
        f"Версия: {BOT_VERSION}"
    )
def make_backup_file():
    tmp = os.path.join(tempfile.gettempdir(), "bot_backup.db")
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return tmp
async def send_backup(reason):
    adm = admin_id()
    if not adm:
        return
    try:
        path = make_backup_file()
        stamp = datetime.now(MSK).strftime("%d.%m %H:%M")
        await bot.send_document(
            int(adm),
            FSInputFile(path, filename="bot_database_backup.db"),
            caption=f"💾 Копия БД ({reason}, {stamp}). "
            "Для восстановления отправьте этот файл боту.",
        )
    except Exception:
        log.exception("send_backup failed")
# ---------------------------------------------------------------
# Groq
# ---------------------------------------------------------------
groq_client = Groq(api_key=GROQ_API_KEY, http_client=httpx.Client())
PRIORITY = [
    "llama-3.3-70b-versatile",
    "qwen/qwen3-32b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
]
EXCLUDE = (
    "whisper", "guard", "tts", "orpheus", "playai", "embed", "allam",
)
_models = {"list": None}
def get_working_models():
    if _models["list"]:
        return _models["list"]
    ids = []
    try:
        ids = [m.id for m in groq_client.models.list().data]
    except Exception as e:
        log.warning("models.list failed: %s", str(e)[:120])
    ids = [i for i in ids if not any(x in i.lower() for x in EXCLUDE)]
    ordered = [m for m in PRIORITY if m in ids]
    ordered += [i for i in ids if i not in ordered]
    if not ordered:
        return PRIORITY[:]
    _models["list"] = ordered
    return ordered
def llm_sync(messages, max_tokens=1400):
    last = None
    for model in get_working_models():
        mt = max_tokens
        if "qwen3" in model or "gpt-oss" in model:
            mt = max_tokens * 3
        for use_seed in (True, False):
            try:
                kw = dict(
                    model=model,
                    messages=messages,
                    temperature=0.0,
                    max_tokens=mt,
                )
                if use_seed:
                    kw["seed"] = 42
                r = groq_client.chat.completions.create(**kw)
                txt = r.choices[0].message.content or ""
                txt = re.sub(
                    r"<think>.*?</think>", "", txt, flags=re.S
                ).strip()
                if txt:
                    log.info("llm ok: %s", model)
                    return txt
                log.warning("llm empty: %s", model)
                break
            except Exception as e:
                last = e
                log.warning(
                    "model %s failed: %s", model, str(e)[:150]
                )
                if use_seed and "seed" in str(e).lower():
                    continue
                break
    raise RuntimeError(f"LLM failed: {last}")
async def llm(messages, max_tokens=1400):
    return await asyncio.to_thread(llm_sync, messages, max_tokens)
def jparse(s):
    try:
        a = s.index("{")
        b = s.rindex("}")
        return json.loads(s[a:b + 1])
    except Exception:
        return {}
def strip_md(s):
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"`+", "", s)
    s = re.sub(r"(?m)^\s*#{1,6}\s*", "", s)
    return s
CONF = {
    "высокая": "умеренная (по новостным данным)",
    "средняя": "низкая (данных немного)",
    "низкая": "очень низкая (данных мало)",
}
def add_confidence(body, level):
    body = re.sub(r"(?m)^\s*📶[^\n]*\n?", "", body)
    line = "📶 Уверенность: " + CONF.get(level, "низкая")
    new, n = re.subn(
        r"(✅\s*Основная ставка:[^\n]*)",
        lambda m: m.group(1) + "\n" + line,
        body, count=1,
    )
    if n == 0:
        new = body.rstrip() + "\n" + line
    return new
def put_line(body):
    body = re.sub(r"(?m)^\s*─{5,}\s*$\n?", "", body)
    return re.sub(
        r"\n*(🎯)", lambda m: "\n\n" + LINE + "\n" + m.group(1),
        body, count=1,
    )
# ---------------------------------------------------------------
# Даты и время
# ---------------------------------------------------------------
RU_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
EN_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
EN_M = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)"
)
RU_M = "(" + "|".join(RU_MONTHS) + ")"
RE_ISO = re.compile(r"(?<!\d)(20\d{2})-(\d{2})-(\d{2})(?!\d)")
RE_NUM = re.compile(
    r"(?<![\d.])(\d{1,2})[./](\d{1,2})"
    r"(?:[./](\d{4}|\d{2}))?(?!\d)"
)
RE_RU = re.compile(
    r"(?<!\d)(\d{1,2})\s+" + RU_M + r"(?:\s+(\d{4}))?", re.I
)
RE_EN1 = re.compile(
    r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+" + EN_M +
    r"\b\.?(?:,?\s+(\d{4}))?", re.I
)
RE_EN2 = re.compile(
    r"\b" + EN_M + r"\b\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?!\d)(?:,?\s+(\d{4}))?", re.I
)
RE_TIME = re.compile(r"(?<![\d:.])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])")
RE_TIME_DOT = re.compile(
    r"(?<![\d:.])([01]?\d|2[0-3])\.([0-5]\d)(?![\d:.])"
)
def make_date(d, mth, y, today):
    try:
        if y is None:
            res = datetime(today.year, mth, d).date()
            if res < today - timedelta(days=200):
                res = datetime(today.year + 1, mth, d).date()
            return res
        return datetime(y, mth, d).date()
    except ValueError:
        return None
def scan_dates(text, today, allow_short):
    found = []
    for m in RE_ISO.finditer(text):
        d = make_date(int(m[3]), int(m[2]), int(m[1]), today)
        if d:
            found.append((m.start(), m.end(), d))
    for m in RE_NUM.finditer(text):
        if m[3] is None and not allow_short:
            continue
        y = int(m[3]) if m[3] else None
        if y is not None and y < 100:
            y += 2000
        d = make_date(int(m[1]), int(m[2]), y, today)
        if d:
            found.append((m.start(), m.end(), d))
    for m in RE_RU.finditer(text):
        mon = RU_MONTHS[m[2].lower()]
        y = int(m[3]) if m[3] else None
        d = make_date(int(m[1]), mon, y, today)
        if d:
            found.append((m.start(), m.end(), d))
    for m in RE_EN1.finditer(text):
        mon = EN_MONTHS[m[2][:3].lower()]
        y = int(m[3]) if m[3] else None
        d = make_date(int(m[1]), mon, y, today)
        if d:
            found.append((m.start(), m.end(), d))
    for m in RE_EN2.finditer(text):
        mon = EN_MONTHS[m[1][:3].lower()]
        y = int(m[3]) if m[3] else None
        d = make_date(int(m[2]), mon, y, today)
        if d:
            found.append((m.start(), m.end(), d))
    found.sort(key=lambda x: x[0])
    return found
def find_dates(text, today):
    return [d for _, _, d in scan_dates(text, today, False)]
def strip_dates(text, today):
    items = sorted(
        scan_dates(text, today, True), key=lambda x: x[0], reverse=True
    )
    out = text
    limit = len(text)
    for s, e, _ in items:
        if e <= limit:
            out = out[:s] + " " + out[e:]
            limit = s
    return out
def parse_user_date(text, today):
    items = scan_dates(text, today, True)
    if not items:
        return None, text
    s, e, d = items[0]
    cleaned = text[:s] + " " + text[e:]
    cleaned = RE_TIME.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return d, cleaned
def parse_user_time(text):
    m = RE_TIME.search(text)
    if not m:
        return None
    return int(m[1]), int(m[2])
def dot_time(cleaned):
    m = RE_TIME_DOT.search(cleaned)
    if not m:
        return None, cleaned
    out = cleaned[:m.start()] + " " + cleaned[m.end():]
    out = re.sub(r"\s+", " ", out).strip()
    return (int(m[1]), int(m[2])), out
def started_msg(d, utime, now):
    if not utime or d != now.date():
        return None
    start = datetime(
        d.year, d.month, d.day, utime[0], utime[1], tzinfo=MSK
    )
    if now >= start:
        return (
            f"⏰ Матч начался в {utime[0]:02d}:{utime[1]:02d} (МСК), "
            f"сейчас {now:%H:%M}.\n"
            "Предматчевый анализ уже не нужен. Запрос не списан."
        )
    return None
def fmt_date(d):
    return d.strftime("%d.%m.%Y")
# ---------------------------------------------------------------
# Названия, релевантность, качество фрагментов
# ---------------------------------------------------------------
GENERIC = {
    "fc", "fk", "sc", "cf", "ac", "bc", "hc", "club", "team",
    "women", "woman", "the", "de", "la", "ж",
}
def norm_name(s):
    s = re.sub(r"\((ж|w)\)", "", s.lower())
    return re.sub(r"[^a-zа-яё0-9]+", "", s)
def tokens_of(name):
    name = re.sub(r"\((ж|w)\)", " ", name.lower())
    words = re.findall(r"[a-zа-яё0-9]+", name)
    toks = [w for w in words if w not in GENERIC and len(w) >= 3]
    return toks or words
def stem(w):
    return w[:5] if len(w) > 5 else w
def mentions(text_l, variant):
    toks = tokens_of(variant)
    if not toks:
        return False
    if all(stem(t) in text_l for t in toks):
        return True
    longest = max(toks, key=len)
    return len(longest) >= 8 and stem(longest) in text_l
def rel(text, variants):
    t = text.lower()
    return any(mentions(t, v) for v in variants)
def both_in_text(text, v1, v2):
    return rel(text, v1) and rel(text, v2)
SPORT_WORDS = {
    "football": (
        "football", "soccer", "футбол", "la liga", "serie a",
        "bundesliga", "premier league", "uefa", "fifa",
        "лига чемпионов", "чемпионата мира по футболу",
    ),
    "hockey": (
        "hockey", "хоккей", "nhl", "khl", "кхл", "нхл", "шайб",
    ),
    "volleyball": (
        "volleyball", "волейбол", "v-league", "v league",
    ),
    "basketball": (
        "basketball", "баскетбол", "nba", "нба", "wnba",
        "euroleague", "евролиг",
    ),
    "tennis": (
        "tennis", "теннис", "atp", "wta", "wimbledon", "атп",
    ),
    "mma": ("mma", "ufc", "bellator", "единоборств"),
    "esports": (
        "esports", "e-sports", "киберспорт", "cs2", "dota",
        "valorant", "league of legends", "hltv", "liquipedia",
    ),
    "other": (
        "mlb", "nfl", "ncaa", "baseball", "бейсбол", "election",
        "выборы", "republican", "democrat", "senate",
    ),
}
SPORT_RE = {
    k: re.compile(
        r"(?<![a-zа-яё])(?:"
        + "|".join(re.escape(w) for w in v) + ")",
        re.I,
    )
    for k, v in SPORT_WORDS.items()
}
def sport_ok(text, sport):
    if SPORT_RE["other"].search(text):
        return False
    own = SPORT_RE.get(sport)
    if own and own.search(text):
        return True
    for k, rx in SPORT_RE.items():
        if k not in (sport, "other") and rx.search(text):
            return False
    return True
def sport_hits(frags):
    c = Counter()
    for f in frags:
        for k in SPORTS:
            if SPORT_RE[k].search(f):
                c[k] += 1
    return c
TIP_RE = re.compile(
    r"\b(odds|tips?|predictions?|betting|bets?|bookmakers?|parlay)\b"
    r"|прогноз|ставк|коэффициент|кэф|букмекер|экспресс",
    re.I,
)
RESULT_RE = re.compile(
    r"\b(won|wins|beat|beats|defeated|defeats|lost|loses|loss|"
    r"drew|victory|thrashed|edged|downed)\b|draw with"
    r"|побед|обыграл|разгромил|проиграл|поражени|уступил|"
    r"одолел|ничь|выиграл|вничью|переиграл",
    re.I,
)
NOT_REAL_RE = re.compile(
    r"summer league|летн\w+ лиг|pre-?season|предсезон"
    r"|friendl(?:y|ies)|товарищеск|exhibition|all-star"
    r"|матч звезд",
    re.I,
)
NOT_FORM_RE = re.compile(
    r"play-?offs?|плей-?офф|semi-?finals?|полуфинал"
    r"|quarter-?finals?|четвертьфинал|conference finals"
    r"|nba finals|stanley cup final",
    re.I,
)
GOAL_RE = re.compile(r"\(видео\)|\(video\)|^\s*гол\s", re.I)
NEWS_RE = re.compile(
    r"травм|отсутств|не сыграет|дисквалиф|заболе"
    r"|стартов\w* состав|injur|ruled out|suspend|doubtful"
    r"|questionable|lineup|line-up|sidelined",
    re.I,
)
SC_BEF = r"(?<![\d.:/-])"
SC_AFT = r"(?![\d:/-]|\.\d)"
SCORE1 = re.compile(SC_BEF + r"\d\s?[-–:]\s?\d" + SC_AFT)
SCORE2 = re.compile(SC_BEF + r"\d{2,3}\s?[-–]\s?\d{2,3}" + SC_AFT)
SCORE3 = re.compile(
    SC_BEF
    + r"(?:\d{1,3}\s:\s\d{1,3}|\d{3}\s?:\s?\d{2,3}|\d{2}:\d{3})"
    + SC_AFT
)
SCORE_ANY = re.compile(
    SC_BEF + r"(\d{1,3})\s?[-–:]\s?(\d{1,3})" + SC_AFT
)
SCORED = ("football", "hockey", "basketball", "volleyball", "esports")
OUTCOME = ("tennis", "mma")
NO_DRAW = ("basketball", "tennis", "mma", "volleyball", "esports")
SCORE_LIM = {
    "football": (0, 9),
    "hockey": (0, 12),
    "basketball": (50, 200),
    "volleyball": (0, 5),
    "esports": (0, 30),
}
UNIT = {"football": "голов", "hockey": "голов", "basketball": "очков"}
def is_tip(f):
    return bool(TIP_RE.search(f))
def has_result(f):
    today = datetime.now(MSK).date()
    t = strip_dates(f, today)
    if RESULT_RE.search(t):
        return True
    return bool(
        SCORE1.search(t) or SCORE2.search(t) or SCORE3.search(t)
    )
def is_fact(f, sport):
    own = SPORT_RE.get(sport)
    return bool(own and own.search(f)) and has_result(f)
def too_old(f, today):
    ds = find_dates(f, today)
    return bool(ds) and max(ds) < today - timedelta(days=60)
def offseason(f, sport, today):
    if sport not in ("basketball", "hockey"):
        return False
    ds = find_dates(f, today)
    return bool(ds) and all(d.month in (7, 8, 9) for d in ds)
def fresh_key(f, today):
    ds = find_dates(f, today)
    return max(ds) if ds else date.min
def pool_for(frags_all, sport, today):
    out = []
    for f in frags_all:
        if is_tip(f) or GOAL_RE.search(f):
            continue
        if NOT_REAL_RE.search(f) or NOT_FORM_RE.search(f):
            continue
        if too_old(f, today) or offseason(f, sport, today):
            continue
        if not has_result(f):
            continue
        out.append(f)
    out.sort(key=lambda f: fresh_key(f, today), reverse=True)
    return out[:12]
def news_of(frags, today):
    out = []
    for f in frags:
        if is_tip(f) or GOAL_RE.search(f) or NOT_REAL_RE.search(f):
            continue
        if not NEWS_RE.search(f):
            continue
        ds = find_dates(f, today)
        if ds and max(ds) < today - timedelta(days=21):
            continue
        out.append(f[:260])
    return out[:3]
def build_team(raw, en, alt):
    women = bool(re.search(r"\((ж|w)\)", raw.lower()))
    name = re.sub(r"\s*\((ж|w)\)\s*", " ", raw, flags=re.I).strip()
    cyr = bool(re.search(r"[а-яё]", name.lower()))
    ru = name if cyr else ""
    en = (en or "").strip()
    alt = (alt or "").strip()
    if not cyr and not en:
        en = name
    al = get_config("alias:" + norm_name(raw))
    if al:
        en = al
        alt = ""
    vars_ = []
    for v in (name, en, alt):
        if v and v.lower() not in [x.lower() for x in vars_]:
            vars_.append(v)
    return {
        "name": raw, "ru": ru, "en": en, "alt": alt,
        "women": women, "vars": vars_,
    }
# ---------------------------------------------------------------
# Записи о матчах: извлечение и проверка кодом
# ---------------------------------------------------------------
ICON = {"W": "✅", "D": "➖", "L": "❌"}
FLIPRES = {"W": "L", "L": "W", "D": "D"}
def res_of(r, sport):
    if sport in SCORED:
        if r["gf"] > r["ga"]:
            return "W"
        if r["gf"] < r["ga"]:
            return "L"
        return "D"
    return r["res"]
def icon_of(r, sport):
    return ICON.get(res_of(r, sport), "•")
def opp_in(opp, f):
    low = f.lower()
    toks = tokens_of(opp)
    return any(stem(t) in low for t in toks if len(t) >= 3)
def opp_is(opp, T):
    low = opp.lower()
    for v in T["vars"]:
        toks = tokens_of(v)
        if toks and all(stem(t) in low for t in toks):
            return True
    return False
def opp_like(opp, T):
    low = opp.lower()
    for v in T["vars"]:
        for t in tokens_of(v):
            if len(t) >= 5 and stem(t) in low:
                return True
    return False
def same_opp(a, b):
    ca = bool(re.search(r"[а-яё]", a.lower()))
    cb = bool(re.search(r"[а-яё]", b.lower()))
    if ca != cb:
        return True
    sa = {stem(t) for t in tokens_of(a)}
    sb = {stem(t) for t in tokens_of(b)}
    return bool(sa & sb)
def score_pairs(f, today):
    t = strip_dates(f, today)
    return [
        (int(m[1]), int(m[2]), m.start())
        for m in SCORE_ANY.finditer(t)
    ]
def last_pos(seg, toks):
    best = -1
    for t in toks:
        for m in re.finditer(re.escape(stem(t)), seg):
            if m.start() > best:
                best = m.start()
    return best
def first_pos(seg, toks):
    best = -1
    for t in toks:
        i = seg.find(stem(t))
        if i >= 0 and (best < 0 or i < best):
            best = i
    return best
def orient_fix(f, team, opp, gf, ga, today):
    # Первая названная команда получает первое число счёта.
    # Возвращает "ok" или "flip" (счёт записан наоборот).
    if gf == ga:
        return "ok"
    t = strip_dates(f, today)
    low = t.lower()
    tt = []
    for v in team["vars"]:
        tt += tokens_of(v)
    ot = tokens_of(opp)
    for m in SCORE_ANY.finditer(t):
        a, b = int(m[1]), int(m[2])
        if (a, b) not in ((gf, ga), (ga, gf)):
            continue
        s, e = m.start(), m.end()
        base = max(0, s - 70)
        if RESULT_RE.search(t[base:e + 30]):
            continue
        before = low[base:s]
        after = low[e:e + 30]
        pt = last_pos(before, tt)
        po = last_pos(before, ot)
        if pt >= 0 and po >= 0 and pt != po:
            team_first = pt < po
        elif pt >= 0 > po and first_pos(after, ot) >= 0:
            team_first = True
        elif po >= 0 > pt and first_pos(after, tt) >= 0:
            team_first = False
        else:
            continue
        want = a if team_first else b
        return "ok" if gf == want else "flip"
    return "ok"
def rec_date(ds, f, today):
    ds = str(ds or "").strip()
    d = None
    if ds and ds in f:
        its = scan_dates(ds, today, True)
        if its:
            d = its[0][2]
            has_year = bool(
                re.search(r"\d{4}", ds)
                or re.search(r"\d{1,2}[./]\d{1,2}[./]\d{2}\b", ds)
            )
            if not has_year and d > today:
                try:
                    d = d.replace(year=d.year - 1)
                except ValueError:
                    d = None
            if d and d > today:
                return "future"
    if d is None:
        alld = set(find_dates(f, today))
        if len(alld) == 1:
            d = next(iter(alld))
            if d > today:
                d = None
    return d
def check_record(it, frags, team, sport, today):
    try:
        i = int(it.get("i"))
        gf = int(it.get("gf"))
        ga = int(it.get("ga"))
    except Exception:
        return "bad_format"
    if not 1 <= i <= len(frags):
        return "bad_format"
    f = frags[i - 1]
    opp = str(it.get("opp") or "").strip()
    res = str(it.get("res") or "").strip().upper()[:1]
    flipped = False
    if len(opp) < 3:
        return "no_opp"
    if opp_is(opp, team):
        return "self"
    if not opp_in(opp, f):
        return "opp_not_in_text"
    if sport in SCORED:
        lo, hi = SCORE_LIM[sport]
        if not (lo <= gf <= hi and lo <= ga <= hi):
            return "range"
        calc = "W" if gf > ga else ("L" if gf < ga else "D")
        if res != calc:
            return "res_mismatch"
        pairs = score_pairs(f, today)
        okp = any(
            (a, b) in ((gf, ga), (ga, gf)) for a, b, _ in pairs
        )
        if not okp:
            return "no_score_text"
        fx = orient_fix(f, team, opp, gf, ga, today)
        if fx == "flip":
            gf, ga = ga, gf
            res = FLIPRES.get(res, res)
            flipped = True
    else:
        if res not in ("W", "L"):
            return "bad_format"
        if not RESULT_RE.search(f):
            return "no_result_word"
        gf, ga = (1, 0) if res == "W" else (0, 1)
    d = rec_date(it.get("date"), f, today)
    if d == "future":
        return "future"
    if d and d < today - timedelta(days=H2H_DAYS):
        return "old"
    return {
        "gf": gf, "ga": ga, "res": res, "opp": opp, "date": d,
        "flip": flipped,
    }
EX_BASE = (
    "Ты извлекаешь результаты матчей из фрагментов поиска.\n"
    "Верни ТОЛЬКО JSON: "
    '{"m":[{"i":1,"date":"","opp":"","gf":0,"ga":0,"res":"W"}]}\n'
    "i — номер фрагмента. date — дата матча, скопированная из "
    "фрагмента рядом с этим матчем, иначе пустая строка. "
    "opp — соперник так, как написано во фрагменте. "
    "res — W победа, D ничья, L поражение этой команды.\n"
    "Правила: бери только итоговый счёт ЗАВЕРШЁННОГО матча. "
    "Не бери счёт на момент гола, будущие матчи, прогнозы, "
    "статистику сезона, суммы за много матчей. "
    "Если во фрагменте таблица результатов, выпиши каждую строку "
    "с этой командой. Если не уверен, пропусти. Не выдумывай.\n"
)
async def extract_records(frags, team, other, sport, today):
    stats = Counter()
    if not frags:
        return [], stats
    names = ", ".join(team["vars"]) or team["name"]
    ctx = f"Команда: {names}.\n"
    if other is not None:
        ctx += (
            "Нужны только матчи против: "
            + ", ".join(other["vars"]) + ".\n"
        )
    if sport in OUTCOME:
        ctx += (
            "Счёта нет: gf=1, ga=0 при победе команды, "
            "gf=0, ga=1 при её поражении.\n"
        )
    else:
        ctx += (
            "gf — счёт ЭТОЙ команды, ga — счёт соперника.\n"
        )
    lines = [f"[{i}] {f[:380]}" for i, f in enumerate(frags, 1)]
    try:
        out = await llm(
            [
                {"role": "system", "content": EX_BASE + ctx},
                {"role": "user", "content": "\n".join(lines)},
            ],
            900,
        )
    except Exception:
        stats["llm_fail"] += 1
        return [], stats
    j = jparse(out)
    items = j.get("m") if isinstance(j, dict) else None
    if not isinstance(items, list):
        stats["bad_json"] += 1
        return [], stats
    recs = []
    for it in items[:40]:
        if not isinstance(it, dict):
            stats["bad_format"] += 1
            continue
        r = check_record(it, frags, team, sport, today)
        if isinstance(r, str):
            stats[r] += 1
        else:
            if r.get("flip"):
                stats["_flip"] += 1
            recs.append(r)
    return recs, stats
def sort_recs(recs):
    def key(r):
        d = r["date"]
        return (d is None, -(d.toordinal() if d else 0))
    return sorted(recs, key=key)
def merge_records(recs, stats=None):
    recs = sorted(recs, key=lambda r: r["date"] is None)
    out = []
    for r in recs:
        hit = None
        for o in out:
            if sorted((o["gf"], o["ga"])) != sorted((r["gf"], r["ga"])):
                continue
            if o["date"] and r["date"] and o["date"] != r["date"]:
                continue
            if not same_opp(o["opp"], r["opp"]):
                continue
            hit = o
            break
        if hit is None:
            out.append(dict(r))
        elif hit["gf"] != r["gf"]:
            hit["bad"] = True
            if stats is not None:
                stats["conflict"] += 1
    return [o for o in out if not o.get("bad")]
def flip(r, opp_name):
    res = FLIPRES.get(r["res"], r["res"])
    return {
        "gf": r["ga"], "ga": r["gf"], "res": res,
        "opp": opp_name, "date": r["date"],
    }
def build_h2h(rec1, rec2, recp, T1, T2, today):
    allr = []
    for r in rec1:
        if opp_is(r["opp"], T2):
            allr.append(dict(r, opp=T2["name"]))
    for r in rec2:
        if opp_is(r["opp"], T1):
            allr.append(flip(r, T2["name"]))
    for r in recp:
        if opp_is(r["opp"], T2):
            allr.append(dict(r, opp=T2["name"]))
    m = merge_records(allr)
    lim = today - timedelta(days=H2H_DAYS)
    m = [r for r in m if r["date"] is None or r["date"] >= lim]
    return sort_recs(m)
def fill_dates(recs, h2h_all, other):
    # Игра без даты получает дату такой же игры из очных встреч.
    for r in recs:
        if r["date"] is not None or not opp_like(r["opp"], other):
            continue
        for h in h2h_all:
            if not h["date"]:
                continue
            if sorted((h["gf"], h["ga"])) == sorted((r["gf"], r["ga"])):
                r["date"] = h["date"]
                break
def form_of(recs, today):
    lim = today - timedelta(days=RECENT_DAYS)
    use = [r for r in recs if r["date"] is None or r["date"] >= lim]
    return sort_recs(use)[:5]
def eff_count(recs, today):
    lim = today - timedelta(days=RECENT_DAYS)
    dated = sum(1 for r in recs if r["date"] and r["date"] >= lim)
    undated = sum(1 for r in recs if not r["date"])
    return dated + (undated + 1) // 2
def short(s, n=26):
    s = s.strip()
    return s if len(s) <= n else s[:n - 1] + "…"
def fmt_d(d, today):
    if d is None:
        return "без даты"
    if d.year == today.year:
        return d.strftime("%d.%m")
    return d.strftime("%d.%m.%Y")
def rec_line(r, sport, today):
    if sport in SCORED:
        sc = f"{r['gf']}:{r['ga']}"
    else:
        sc = "победа" if r["res"] == "W" else "поражение"
    return (
        f"{icon_of(r, sport)} {fmt_d(r['date'], today)} · "
        f"{short(r['opp'])} {sc}"
    )
def form_sum(form, sport):
    rs = [res_of(r, sport) for r in form]
    w = rs.count("W")
    dr = rs.count("D")
    lo = rs.count("L")
    s = f"Итого: {w}В"
    if dr:
        s += f" {dr}Н"
    s += f" {lo}П"
    if sport in UNIT:
        gf = sum(r["gf"] for r in form)
        ga = sum(r["ga"] for r in form)
        s += f" · забито {gf}, пропущено {ga}"
    return s
def form_section(T1, T2, form1, form2, sport, today):
    out = ["📊 ФОРМА СОПЕРНИКОВ (проверено ботом):"]
    for icon, T, fm in (("🔷", T1, form1), ("🔶", T2, form2)):
        out.append(f"{icon} {T['name']} (первым — счёт команды):")
        if not fm:
            out.append("• нет подтверждённых данных")
        else:
            out += [rec_line(r, sport, today) for r in fm]
            out.append(form_sum(fm, sport))
        out.append("")
    return "\n".join(out).rstrip()
def h2h_line(r, T1, T2, sport):
    if r["date"]:
        d = r["date"].strftime("%d.%m.%Y")
    else:
        d = "без даты"
    if sport in SCORED:
        mid = (
            f"{short(T1['name'], 18)} {r['gf']}:{r['ga']} "
            f"{short(T2['name'], 18)}"
        )
    else:
        win = T1["name"] if r["res"] == "W" else T2["name"]
        mid = f"победа: {short(win, 24)}"
    return f"{icon_of(r, sport)} {d} · {mid}"
def h2h_section(T1, T2, h2h, sport):
    out = [f"⚔️ ОЧНЫЕ ВСТРЕЧИ (значки — для {T1['name']}):"]
    if not h2h:
        out.append("• в найденных данных нет")
    else:
        out += [h2h_line(r, T1, T2, sport) for r in h2h]
    return "\n".join(out)
def stat_lines(T1, T2, form1, form2, h2h, sport):
    if sport not in UNIT:
        return []
    out = []
    for T, fm in ((T1, form1), (T2, form2)):
        n = len(fm)
        if n < 2:
            continue
        gf = sum(r["gf"] for r in fm) / n
        ga = sum(r["ga"] for r in fm) / n
        tot = ""
        if n >= 3:
            tot = f", тотал матча {gf + ga:.1f}"
        out.append(
            f"• {T['name']}: забито {gf:.1f}, пропущено {ga:.1f}"
            f"{tot} (по {n} матчам)"
        )
    if len(h2h) >= 3:
        tot = sum(r["gf"] + r["ga"] for r in h2h) / len(h2h)
        out.append(
            f"• Встречи между ними: тотал {tot:.1f} "
            f"(по {len(h2h)})"
        )
    return out
def dbg_block(label, n_pool, raw_n, recs, stats, sport, today):
    bad = ", ".join(
        f"{k}×{v}" for k, v in stats.items() if not k.startswith("_")
    )
    head = (
        f"{label}: в отбор {n_pool}, принято {raw_n}, "
        f"после склейки {len(recs)}"
    )
    if bad:
        head += f"; отброшено: {bad}"
    fixed = stats.get("_flip", 0)
    if fixed:
        head += f"; порядок счёта исправлен: {fixed}"
    out = [head]
    for r in sort_recs(recs)[:6]:
        out.append("  ✔ " + rec_line(r, sport, today))
    return "\n".join(out)
# ---------------------------------------------------------------
# Проверка ставки кодом
# ---------------------------------------------------------------
DRAW_RE = re.compile(
    r"двойн|ничь|\b1\s?[xх]\b|\b[xх]\s?2\b|\bdraw\b", re.I
)
TOT_RE = re.compile(
    r"(?:тотал|больше|меньше|тб|тм|over|under)"
    r"[^\d\n]{0,25}(\d+(?:[.,]\d+)?)",
    re.I,
)
STRAIGHT_NO = re.compile(r"двойн|ничь|фор[аыуе]|\bили\b", re.I)
PROB_TEXT = {
    "draw": (
        "в этом виде спорта нет ничьей: двойной шанс, ничья, 1X и "
        "X2 запрещены, выбери победу или фору"
    ),
    "line": "линия тотала должна быть вида N.5 (например 2.5)",
    "nototal": (
        "в СТАТИСТИКЕ нет строки с тоталом, числовой тотал "
        "называть нельзя"
    ),
    "weak": (
        "нельзя ставить на победу команды с заметно худшей формой, "
        "выбери осторожный рынок"
    ),
    "lowwin": (
        "при низкой полноте победу называть нельзя, выбери двойной "
        "шанс, фору с плюсом или тотал из СТАТИСТИКИ"
    ),
    "format": "нужна строка «✅ Основная ставка: ...»",
}
def win_rate(fm, sport):
    if not fm:
        return 0.0
    pts = 0.0
    for r in fm:
        x = res_of(r, sport)
        pts += 1 if x == "W" else (0.5 if x == "D" else 0)
    return pts / len(fm)
def bet_issues(body, sport, has_total, T1, T2, form1, form2, level):
    iss = []
    main = re.search(r"Основная ставка:\s*([^\n]+)", body)
    alt = re.search(r"Альтернатива[^:\n]*:\s*([^\n]+)", body)
    if not main:
        return ["format"]
    texts = [main.group(1)]
    if alt:
        texts.append(alt.group(1))
    if sport in NO_DRAW:
        if any(DRAW_RE.search(x) for x in texts):
            iss.append("draw")
    for x in texts:
        for num in TOT_RE.findall(x):
            if not num.replace(",", ".").endswith(".5"):
                if "line" not in iss:
                    iss.append("line")
            elif not has_total and "nototal" not in iss:
                iss.append("nototal")
    ml = main.group(1)
    straight = "побед" in ml.lower() and not STRAIGHT_NO.search(ml)
    if straight:
        n1 = rel(ml, T1["vars"])
        n2 = rel(ml, T2["vars"])
        if n1 != n2 and min(len(form1), len(form2)) >= 2:
            s1 = win_rate(form1, sport)
            s2 = win_rate(form2, sport)
            lead = (s1 - s2) if n1 else (s2 - s1)
            if lead < -0.2:
                iss.append("weak")
        if level == "низкая" and sport not in NO_DRAW:
            iss.append("lowwin")
    return iss
def fallback_block(T1, T2, form1, form2, h2h, sport, level):
    s1 = win_rate(form1, sport)
    s2 = win_rate(form2, sport)
    weak = False
    if abs(s1 - s2) > 0.01:
        first = s1 > s2
    else:
        d1 = sum(r["gf"] - r["ga"] for r in form1)
        d2 = sum(r["gf"] - r["ga"] for r in form2)
        d1 = d1 / len(form1) if form1 else 0
        d2 = d2 / len(form2) if form2 else 0
        if abs(d1 - d2) > 0.01:
            first = d1 > d2
        else:
            hw = sum(1 for r in h2h if res_of(r, sport) == "W")
            hl = sum(1 for r in h2h if res_of(r, sport) == "L")
            if hw != hl:
                first = hw > hl
            else:
                first, weak = True, True
    lean, other = (T1, T2) if first else (T2, T1)
    fl = form1 if first else form2
    fo = form2 if first else form1
    gap = abs(s1 - s2)
    safe = sport not in NO_DRAW and (gap < 0.4 or level == "низкая")
    if safe:
        bet = f"двойной шанс: {lean['name']} или ничья"
    else:
        bet = f"победа {lean['name']}"
    wl = sum(1 for r in fl if res_of(r, sport) == "W")
    wo = sum(1 for r in fo if res_of(r, sport) == "W")
    why = (
        f"по проверенным матчам у {lean['name']} побед {wl} из "
        f"{len(fl)}, у {other['name']} — {wo} из {len(fo)}."
    )
    if weak:
        why += " Явного перевеса нет, выбор слабый."
    else:
        why += " Других данных для более точного вывода нет."
    text = (
        "🎯 ПРОГНОЗ ЭКСПЕРТА:\n"
        f"✅ Основная ставка: {bet}\n"
        f"💡 Обоснование: {why}"
    )
    return text, weak
# ---------------------------------------------------------------
# Источники
# ---------------------------------------------------------------
def clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()
async def fetch(method, url, **kw):
    try:
        return await HTTP.request(method, url, **kw)
    except Exception as e:
        log.info("fetch fail %s: %s", url[:60], repr(e)[:80])
        return None
async def s_serper(q, gl, hl):
    if not SERPER_API_KEY:
        return []
    r = await fetch(
        "POST", "https://google.serper.dev/search",
        headers={
            "X-API-KEY": SERPER_API_KEY,
            "Content-Type": "application/json",
        },
        json={"q": q, "gl": gl, "hl": hl, "num": 8},
    )
    if r is None or r.status_code != 200:
        code = None if r is None else r.status_code
        log.info("serper status %s", code)
        return []
    out = []
    try:
        data = r.json()
    except Exception:
        return []
    for it in data.get("organic", []):
        t = it.get("title", "")
        sn = it.get("snippet", "")
        out.append(clean(f"{t}. {sn}"))
    return out
async def s_tavily(q):
    if TAVILY_DEAD["v"] or not TAVILY_API_KEY:
        return []
    r = await fetch(
        "POST", "https://api.tavily.com/search",
        json={
            "api_key": TAVILY_API_KEY, "query": q, "max_results": 6,
        },
    )
    if r is None:
        return []
    if r.status_code in (401, 403):
        TAVILY_DEAD["v"] = True
        log.warning("tavily %s: отключён до перезапуска", r.status_code)
        return []
    if r.status_code != 200:
        return []
    try:
        res = r.json().get("results", [])
    except Exception:
        return []
    return [
        clean(f"{x.get('title', '')}. {x.get('content', '')}")
        for x in res
    ]
async def s_rss(url):
    r = await fetch("GET", url)
    if r is None or r.status_code != 200:
        return []
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError:
        return []
    out = []
    for it in root.iter("item"):
        t = clean(it.findtext("title") or "")
        d = clean(it.findtext("description") or "")
        out.append(f"{t}. {d}"[:400])
    return out[:12]
async def s_wiki(lang, q):
    r = await fetch(
        "GET", f"https://{lang}.wikipedia.org/w/api.php",
        params={
            "action": "query", "list": "search", "srsearch": q,
            "format": "json", "srlimit": 3,
        },
        headers={"User-Agent": API_UA},
    )
    if r is None or r.status_code != 200:
        return []
    try:
        items = r.json()["query"]["search"]
    except Exception:
        return []
    return [clean(f"{i['title']}. {i['snippet']}") for i in items]
def gnews_url(q, lang):
    if lang == "ru":
        tail = "hl=ru&gl=RU&ceid=RU:ru"
    else:
        tail = "hl=en-US&gl=US&ceid=US:en"
    return f"https://news.google.com/rss/search?q={quote(q)}&{tail}"
def bnews_url(q, lang):
    return (
        f"https://www.bing.com/news/search?q={quote(q)}"
        f"&format=rss&setlang={lang}"
    )
def bweb_url(q, lang):
    return (
        f"https://www.bing.com/search?q={quote(q)}"
        f"&format=rss&setlang={lang}"
    )
def dedupe(frags, limit):
    seen = set()
    out = []
    for f in frags:
        k = re.sub(r"\W+", "", f.lower())[:70]
        if k and k not in seen:
            seen.add(k)
            out.append(f[:450])
        if len(out) >= limit:
            break
    return out
async def gather_team(t, league, sport):
    ru, en, alt = t["ru"], t["en"], t["alt"]
    sp_en = {
        "football": "football", "hockey": "hockey",
        "volleyball": "volleyball", "basketball": "basketball",
        "tennis": "tennis", "mma": "mma", "esports": "esports",
    }.get(sport, "")
    sp_ru = SPORTS[sport][1].lower()
    wm = ""
    if t["women"] and "women" not in en.lower():
        wm = " women"
    jobs = []
    if ru:
        jobs += [
            s_serper(
                f"{ru} {sp_ru} последние матчи результаты", "ru", "ru"
            ),
            s_rss(gnews_url(f"{ru} {sp_ru}", "ru")),
            s_rss(bnews_url(f"{ru} {sp_ru}", "ru")),
            s_wiki("ru", ru),
        ]
    if en:
        q = f"{en}{wm} {sp_en} {league} recent results".strip()
        q2 = f"{en} {sp_en} {league} results".strip()
        jobs += [
            s_serper(q, "us", "en"),
            s_tavily(q),
            s_rss(gnews_url(f"{en} {sp_en}", "en")),
            s_rss(bnews_url(en, "en")),
            s_rss(bweb_url(q2, "en")),
            s_wiki("en", en),
        ]
    if alt and alt.lower() != en.lower():
        jobs += [
            s_serper(f"{alt}{wm} {sp_en} results", "us", "en"),
            s_rss(bnews_url(alt, "en")),
        ]
    res = await asyncio.gather(*jobs, return_exceptions=True)
    frags = []
    for r in res:
        if isinstance(r, list):
            frags += r
    good = [
        f for f in frags
        if rel(f, t["vars"]) and sport_ok(f, sport) and not is_tip(f)
    ]
    uniq = dedupe(good, 40)
    uniq.sort(key=lambda f: not is_fact(f, sport))
    return uniq[:20]
async def gather_pair(t1, t2, league):
    jobs = []
    if t1["ru"] and t2["ru"]:
        a, b = t1["ru"], t2["ru"]
        jobs += [
            s_serper(f"{a} {b} матч", "ru", "ru"),
            s_rss(gnews_url(f"{a} {b}", "ru")),
        ]
    if t1["en"] and t2["en"]:
        a, b = t1["en"], t2["en"]
        jobs += [
            s_serper(f"{a} vs {b} {league}".strip(), "us", "en"),
            s_rss(bweb_url(f"{a} {b} head to head", "en")),
            s_rss(gnews_url(f"{a} {b}", "en")),
        ]
    if not jobs:
        return []
    res = await asyncio.gather(*jobs, return_exceptions=True)
    frags = []
    for r in res:
        if isinstance(r, list):
            frags += r
    keep = [
        f for f in frags
        if both_in_text(f, t1["vars"], t2["vars"])
    ]
    return dedupe(keep, 20)
async def guess_sport(n1, n2):
    res = await asyncio.gather(
        s_serper(f"{n1} {n2} матч", "ru", "ru"),
        s_serper(f"{n1} vs {n2}", "us", "en"),
        return_exceptions=True,
    )
    good = []
    for r in res:
        if isinstance(r, list):
            good += [
                f for f in r if rel(f, [n1]) and rel(f, [n2])
            ]
    top = sport_hits(good).most_common(2)
    if not top:
        return ""
    first = top[0][1]
    second = top[1][1] if len(top) > 1 else 0
    if first >= 2 and first >= 2 * second:
        return top[0][0]
    return ""
def pick_date(frags, today, need=2):
    c = Counter()
    last = today + timedelta(days=MAX_DAYS_AHEAD)
    for f in frags:
        for d in set(find_dates(f, today)):
            if today <= d <= last:
                c[d] += 1
    good = {d: n for d, n in c.items() if n >= need}
    if not good:
        return None
    best = max(good.values())
    return min(d for d, n in good.items() if n == best)
def data_level(r1, r2, rp):
    if r1 + r2 + rp == 0:
        return "none"
    m = min(r1, r2)
    if m == 0:
        return "нет данных по команде"
    if m == 1:
        return "низкая"
    if m < 4:
        return "средняя"
    return "высокая"
# ---------------------------------------------------------------
# ИИ: определение команд, английские названия, анализ
# ---------------------------------------------------------------
IDENT_PROMPT = (
    "Ты проверяешь запрос к спортивному боту.\n"
    "Определи, указаны ли две реальные команды или спортсмена, "
    "которые могут играть друг против друга.\n"
    "Верни ТОЛЬКО JSON: "
    '{"status":"OK","team1":"","team2":"","sport":"",'
    '"ambiguous":false}\n'
    "status: OK или FAKE. FAKE, если это не спорт, названия "
    "бессмысленны или выдуманы, или команд меньше двух.\n"
    "sport: football, hockey, volleyball, esports, basketball, "
    "tennis, mma или other.\n"
    "ambiguous: true, только если в названиях нет клуба или "
    "фамилии, а только город, штат или страна, и вид спорта "
    "нельзя определить однозначно (например Кливленд - Индиана). "
    "Для известных клубов и спортсменов false.\n"
    "Пометку (ж) у женских команд сохрани. Названия оставь как у "
    "пользователя, исправь только очевидные опечатки."
)
LENIENT_ADD = (
    "\nВАЖНО: названия могут быть малоизвестными (корейские, "
    "китайские, японские клубы, женские лиги, киберспорт). "
    "Отвечай FAKE только если запрос явно не про спорт: "
    "приветствие, бессмыслица, оскорбление. Если запрос похож на "
    "«Команда 1 - Команда 2», отвечай OK."
)
SEP_RE = re.compile(r"\s[-–—]\s|\bvs\.?\b|\sпротив\s", re.I)
EN_PROMPT = (
    "Дай английские названия для поиска в зарубежных источниках.\n"
    "Верни ТОЛЬКО JSON: "
    '{"en1":"","alt1":"","en2":"","alt2":"","league":""}\n'
    "en: основное международное написание клуба или игрока "
    "латиницей, как на Flashscore и в Wikipedia.\n"
    "alt: второе известное написание (спонсорское или прежнее "
    "название, другая транслитерация). Для корейских, японских и "
    "китайских клубов дай и официальную романизацию, и спонсорское "
    "название. Если не уверен, оставь пустую строку.\n"
    "league: лига или турнир, только если уверен, иначе пусто.\n"
    "Не выдумывай. Женскую команду пиши с Women."
)
async def ask_ident(text, hint, lenient):
    hint_ru = SPORTS[hint][1] if hint in SPORTS else "не указана"
    prompt = IDENT_PROMPT + (LENIENT_ADD if lenient else "")
    out = await llm(
        [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": f"Подсказка по виду спорта: {hint_ru}\n"
                f"Запрос: {text}",
            },
        ],
        250,
    )
    log.info(
        "ident raw (lenient=%s): %s",
        lenient, out[:200].replace("\n", " "),
    )
    return jparse(out)
async def identify_teams(text, hint):
    try:
        j = await ask_ident(text, hint, False)
        st0 = str(j.get("status", "")).upper()
        if st0 != "OK" and SEP_RE.search(text):
            j2 = await ask_ident(text, hint, True)
            if str(j2.get("status", "")).upper() == "OK":
                j = j2
    except Exception:
        return {"status": "ERROR"}
    if not j:
        return {"status": "ERROR"}
    st = str(j.get("status", "")).upper()
    t1 = str(j.get("team1", "")).strip()
    t2 = str(j.get("team2", "")).strip()
    sport = str(j.get("sport", "")).lower().strip()
    amb = str(j.get("ambiguous", "")).lower() in ("true", "1", "yes")
    if st != "OK" or not t1 or not t2:
        return {"status": "FAKE"}
    if norm_name(t1) == norm_name(t2):
        return {"status": "FAKE"}
    if hint in SPORTS:
        sport = hint
    elif sport not in SPORTS:
        log.info("sport unknown (%s): ask user", sport)
        sport = ""
        amb = True
    return {
        "status": "OK", "t1": t1, "t2": t2,
        "sport": sport, "amb": amb,
    }
async def english_names(t1, t2, sport):
    try:
        out = await llm(
            [
                {"role": "system", "content": EN_PROMPT},
                {
                    "role": "user",
                    "content": f"Вид спорта: {SPORTS[sport][1]}\n"
                    f"Команда 1: {t1}\nКоманда 2: {t2}",
                },
            ],
            250,
        )
    except Exception:
        return "", "", "", "", ""
    j = jparse(out)
    def g(k):
        return str(j.get(k, "") or "").strip()
    return g("en1"), g("alt1"), g("en2"), g("alt2"), g("league")
SYS_ANALYST = (
    "Ты спортивный аналитик. Пиши по-русски, коротко, по делу.\n"
    "Тебе даны РЕЗУЛЬТАТЫ и СТАТИСТИКА, проверенные ботом, "
    "и НОВОСТИ.\n"
    "ЖЁСТКИЕ ПРАВИЛА:\n"
    "1) Используй ТОЛЬКО эти блоки. Не выдумывай счета, фамилии, "
    "травмы, даты, место в таблице, коэффициенты.\n"
    "2) Цифры бери только из блоков. Свои суммы и средние "
    "не считай.\n"
    "3) Блоки ФОРМА и ОЧНЫЕ ВСТРЕЧИ не пиши, их добавит система.\n"
    "4) СОСТАВЫ И КАДРЫ: только из блока НОВОСТИ, с пометкой, "
    "если дата неизвестна. Нет новостей: нет подтверждённых "
    "данных.\n"
    "5) ВСЕГДА давай конкретную основную ставку: победа, фора, "
    "тотал или (только футбол и хоккей) двойной шанс. Слова "
    "«пропустить матч» пиши только если по данным нет вообще "
    "никакого перевеса.\n"
    "6) Победу одной команды называй, только если по РЕЗУЛЬТАТАМ у "
    "неё явно лучше форма и полнота данных не «низкая». Иначе "
    "выбирай осторожный рынок.\n"
    "7) Тотал числом предлагай только если в СТАТИСТИКЕ есть "
    "строка с тоталом. Линия вида N.5 рядом со средним значением. "
    "Иначе тотал числом не называй.\n"
    "8) Если данных по одной из команд нет, прямо напиши это в "
    "обосновании.\n"
    "9) Не упоминай коэффициенты букмекеров.\n"
    "10) Основная ставка должна следовать из обоснования.\n"
    "11) Не пиши строку про уверенность, её добавит система.\n"
    "12) Не используй символы ** и #. Без вступлений и заключений.\n"
    "Формат ответа строго такой:\n"
    "📋 СОСТАВЫ И КАДРЫ:\n"
    "• ...\n\n"
    "⚠️ КЛЮЧЕВЫЕ ФАКТОРЫ:\n"
    "• ... (2-4 пункта, каждый опирается на цифры из блоков)\n\n"
    "🎯 ПРОГНОЗ ЭКСПЕРТА:\n"
    "✅ Основная ставка: ...\n"
    "🔥 Альтернатива / Тотал: ...\n"
    "💡 Обоснование: ..."
)
def block(frags, today):
    if not frags:
        return "- (нет данных)"
    out = []
    for f in frags:
        ds = find_dates(f, today)
        tag = f"[{fmt_date(max(ds))}]" if ds else "[дата не указана]"
        out.append(f"- {tag} {f}")
    return "\n".join(out)
async def generate_analysis(t1, t2, sections, stat, news1, news2,
                            sport, level, mdate_s, today,
                            form1, form2, h2h):
    user = (
        f"МАТЧ: {t1['name']} — {t2['name']}\n"
        f"ВИД СПОРТА: {SPORTS[sport][1]}\n"
        f"ДАТА: {mdate_s}\n"
        f"ПОЛНОТА ДАННЫХ: {level}\n"
    )
    if level == "низкая":
        user += (
            "ВАЖНО: данных мало. Выбери осторожный исход и честно "
            "напиши, что вывод слабый.\n"
        )
    if sport in NO_DRAW:
        user += (
            "ВАЖНО: в этом виде спорта НЕТ ничьей. Двойной шанс, "
            "ничья, 1X и X2 запрещены.\n"
        )
    has_total = any("тотал" in x for x in stat)
    if not has_total:
        user += (
            "ВАЖНО: в СТАТИСТИКЕ нет тотала, числовой тотал "
            "не называй.\n"
        )
    user += "\nРЕЗУЛЬТАТЫ (проверены ботом):\n" + sections + "\n"
    if stat:
        user += (
            "\nСТАТИСТИКА (посчитана ботом):\n"
            + "\n".join(stat) + "\n"
        )
    user += (
        f"\nНОВОСТИ ПО {t1['name']}:\n{block(news1, today)}\n"
        f"\nНОВОСТИ ПО {t2['name']}:\n{block(news2, today)}\n"
    )
    msgs = [
        {"role": "system", "content": SYS_ANALYST},
        {"role": "user", "content": user},
    ]
    body = strip_md(await llm(msgs, 1400))
    probs = bet_issues(
        body, sport, has_total, t1, t2, form1, form2, level
    )
    if probs:
        log.info("bet issues: %s", probs)
        fix = (
            "ИСПРАВЬ ошибки прошлого ответа: "
            + "; ".join(PROB_TEXT[p] for p in probs)
            + ". Перепиши весь ответ в том же формате."
        )
        body2, p2 = body, probs
        try:
            body2 = strip_md(await llm(
                msgs + [
                    {"role": "assistant", "content": body},
                    {"role": "user", "content": fix},
                ],
                1400,
            ))
            p2 = bet_issues(
                body2, sport, has_total, t1, t2, form1, form2, level
            )
        except Exception:
            log.exception("regen failed")
        if p2:
            log.info("bet issues remain: %s, fallback", p2)
            fb, weak = fallback_block(
                t1, t2, form1, form2, h2h, sport, level
            )
            idx = body2.find("🎯")
            head = body2[:idx].rstrip() if idx > 0 else ""
            body = (head + "\n\n" + fb).strip()
            if weak:
                level = "низкая"
        else:
            body = body2
    body = add_confidence(body, level)
    body = put_line(body)
    return body.strip()
# ---------------------------------------------------------------
# Фильтр текста и ссылки
# ---------------------------------------------------------------
BAD_ROOTS = (
    "хуй", "хуе", "хуя", "пизд", "ебат", "ебан", "ебал", "бляд",
    "блят", "сука", "сучк", "залуп", "пидор", "пидар", "мудак",
    "гандон",
)
GREET_EXACT = {"ку", "hi", "йо", "хай", "hey", "yo"}
GREET_PREFIX = (
    "привет", "здравств", "hello", "салют", "здаров", "добрый",
    "доброе", "добрая",
)
def pre_check_user_text(text):
    t = text.strip()
    low = t.lower()
    words = re.findall(r"[\w()]+", low)
    if any(root in low for root in BAD_ROOTS):
        return MSG_BAD
    if re.search(r"(.)\1{5,}", low) or len(t) > 250:
        return MSG_SPAM
    if "@" in low or "t.me/" in low:
        return MSG_SPAM
    if words:
        w0 = words[0]
        if w0 in GREET_EXACT or w0.startswith(GREET_PREFIX):
            if len(words) <= 3:
                return MSG_GREET
    if len(words) < 2:
        return MSG_NEED_TWO
    return None
def page_snippets(page):
    out = []
    pats = (
        r'property="og:title"\s+content="([^"]+)"',
        r'content="([^"]+)"\s+property="og:title"',
        r"<title[^>]*>(.*?)</title>",
        r'name="description"\s+content="([^"]+)"',
        r'property="og:description"\s+content="([^"]+)"',
    )
    for pat in pats:
        mm = re.search(pat, page, re.S | re.I)
        if mm:
            out.append(clean(mm.group(1)))
    return out
def ld_event(page, today):
    names = []
    sdate = None
    pat = r"<script[^>]*ld\+json[^>]*>(.*?)</script>"
    for blob in re.findall(pat, page, re.S | re.I):
        try:
            data = json.loads(blob)
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack += x
            elif isinstance(x, dict):
                if "SportsEvent" in str(x.get("@type", "")):
                    names.append(str(x.get("name", "")))
                    for k in ("homeTeam", "awayTeam"):
                        v = x.get(k)
                        if isinstance(v, dict):
                            names.append(str(v.get("name", "")))
                    sd = str(x.get("startDate", ""))
                    mm = re.match(r"(\d{4})-(\d{2})-(\d{2})", sd)
                    if mm:
                        sdate = make_date(
                            int(mm[3]), int(mm[2]), int(mm[1]), today
                        )
                stack += list(x.values())
    return names, sdate
def next_data_names(page):
    out = []
    mm = re.search(
        r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
        page, re.S,
    )
    if not mm:
        return out
    pat = (
        r'"(?:eventName|matchName|title|name)"\s*:\s*'
        r'"([^"]{5,80}\s(?:-|—|vs)\s[^"]{2,80})"'
    )
    for x in re.findall(pat, mm.group(1))[:3]:
        out.append(x)
    return out
async def parse_bookmaker_link(url, today):
    if re.search(r"/results?/", url.lower()):
        return {"error": MSG_RESULT_PAGE}
    texts = []
    sdate = None
    r = await fetch("GET", url, headers={"User-Agent": UA})
    if r is not None and r.status_code == 200:
        page = r.text[:400000]
        texts += page_snippets(page)
        names, sdate = ld_event(page, today)
        texts += names
        texts += next_data_names(page)
    joined = " | ".join(x for x in texts if x)
    if len(joined) < 25:
        rj = await fetch(
            "GET", "https://r.jina.ai/" + url,
            headers={"User-Agent": UA},
        )
        if rj is not None and rj.status_code == 200:
            joined += " | " + clean(rj.text)[:3000]
    joined = joined[:3500]
    if len(joined.strip()) < 20:
        return {"error": MSG_ENCRYPTED}
    prompt = (
        "Из текста страницы букмекера найди ОДИН матч, на который "
        "ведёт ссылка. Верни ТОЛЬКО JSON: "
        '{"team1":"","team2":""}. Если страница содержит список '
        "многих матчей или матч определить нельзя, верни пустые "
        "строки. Не выдумывай."
    )
    try:
        out = await llm(
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": joined},
            ],
            200,
        )
    except Exception:
        return {"error": MSG_AI_DOWN}
    j = jparse(out)
    a = str(j.get("team1", "")).strip()
    b = str(j.get("team2", "")).strip()
    low = joined.lower()
    ok = a and b and all(
        stem(t) in low for t in tokens_of(a) + tokens_of(b)
    )
    if not ok:
        return {"error": MSG_ENCRYPTED}
    return {"text": f"{a} - {b}", "date": sdate}
# ---------------------------------------------------------------
# Основной конвейер
# ---------------------------------------------------------------
async def process_core(text, hint, uid, confirmed=False):
    now = datetime.now(MSK)
    today = now.date()
    text = (text or "").strip()
    mu = URL_RE.search(text)
    url = mu.group(0) if mu else None
    rest = URL_RE.sub(" ", text).strip()
    if not is_admin(uid) and get_balance(uid) <= 0:
        return MSG_NO_BALANCE, False
    fixed_date = None
    dtag = ""
    utime = None
    if url and len(rest.split()) >= 2:
        bad = pre_check_user_text(rest)
        if bad:
            return bad, False
        raw = rest
        utime = parse_user_time(raw)
    elif url:
        info = await parse_bookmaker_link(url, today)
        if info.get("error"):
            return info["error"], False
        raw = info["text"]
        if info.get("date"):
            fixed_date, dtag = info["date"], "link"
    else:
        bad = pre_check_user_text(text)
        if bad:
            return bad, False
        raw = text
        utime = parse_user_time(raw)
    udate, cleaned = parse_user_date(raw, today)
    if udate:
        fixed_date, dtag = udate, "user"
        if not utime:
            dt, cleaned = dot_time(cleaned)
            if dt:
                utime = dt
    ident = await identify_teams(cleaned, hint)
    st = ident["status"]
    if st == "ERROR":
        return MSG_AI_DOWN, False
    if st == "FAKE":
        return MSG_FAKE, False
    if st == "UNSUPPORTED":
        return MSG_UNSUPPORTED, False
    n1, n2, sport = ident["t1"], ident["t2"], ident["sport"]
    LAST.update(title=f"{n1} — {n2}", sport=sport or "")
    guessed = False
    if not hint and (ident.get("amb") or not sport):
        g = await guess_sport(n1, n2)
        if g:
            sport, guessed = g, True
            LAST["sport"] = sport
            log.info("sport guessed by search: %s", g)
        else:
            PENDING[uid] = {
                "text": text, "suggest": "", "chosen": "",
            }
            return ASK, False
    if fixed_date:
        if fixed_date < today:
            return (
                f"⏰ Матч {fmt_date(fixed_date)} уже прошёл.\n"
                "Пришлите актуальный матч. Запрос не списан.",
                False,
            )
        if fixed_date > today + timedelta(days=MAX_DAYS_AHEAD):
            return (
                f"📆 Матч {fmt_date(fixed_date)} слишком далеко "
                f"(дальше {MAX_DAYS_AHEAD} дней), данные "
                "неактуальны. Запрос не списан.",
                False,
            )
        if dtag == "user":
            smsg = started_msg(fixed_date, utime, now)
            if smsg:
                return smsg, False
    names_key = "|".join(sorted([norm_name(n1), norm_name(n2)]))
    dkey = fixed_date.isoformat() if fixed_date else "auto"
    key = f"{BOT_VERSION}|{sport}|{names_key}|{dkey}"
    today_s = today.isoformat()
    cached = get_cache(key, today_s)
    if cached:
        log.info("cache hit %s", key[:70])
        LAST["status"] = (
            "📦 ответ из кэша, поиск не выполнялся. Для свежего "
            "поиска: /clearcache и повторить запрос"
        )
        lv = re.search(r"Полнота данных:\s*([^\n(]+)", cached)
        save_forecast(
            uid, f"{n1} — {n2} (кэш)", dkey, cached,
            lv.group(1).strip() if lv else "",
        )
        return cached, True
    en1, alt1, en2, alt2, league = await english_names(n1, n2, sport)
    T1 = build_team(n1, en1, alt1)
    T2 = build_team(n2, en2, alt2)
    log.info(
        "resolve %s | %s sport=%s (en/alt %s/%s | %s/%s) league=%s",
        n1, n2, sport, T1["en"], T1["alt"], T2["en"], T2["alt"],
        league,
    )
    f1_all, f2_all, fp_raw = await asyncio.gather(
        gather_team(T1, league, sport),
        gather_team(T2, league, sport),
        gather_pair(T1, T2, league),
    )
    LAST.update(t1=f1_all, t2=f2_all, pair=fp_raw)
    if not confirmed:
        hits = sport_hits(fp_raw)
        others = [(n, k) for k, n in hits.items() if k != sport]
        need = 2 if hint else 1
        if (
            hits.get(sport, 0) == 0 and others
            and max(others)[0] >= need
        ):
            top = max(others)[1]
            log.info("sport conflict: have %s, data says %s",
                     sport, top)
            PENDING[uid] = {
                "text": text, "suggest": top, "chosen": hint,
            }
            return ASK, False
    fp_all = [f for f in fp_raw if sport_ok(f, sport)]
    p1 = pool_for(f1_all, sport, today)
    p2 = pool_for(f2_all, sport, today)
    pp = pool_for(fp_all, sport, today)
    (x1, s1), (x2, s2), (xp, sp0) = await asyncio.gather(
        extract_records(p1, T1, None, sport, today),
        extract_records(p2, T2, None, sport, today),
        extract_records(pp, T1, T2, sport, today),
    )
    LAST["pair"] = fp_all
    if (
        (s1["llm_fail"] or not p1)
        and (s2["llm_fail"] or not p2)
        and (sp0["llm_fail"] or not pp)
        and (s1["llm_fail"] or s2["llm_fail"] or sp0["llm_fail"])
    ):
        return MSG_AI_DOWN, False
    rec1 = merge_records(x1, s1)
    rec2 = merge_records(x2, s2)
    recp = merge_records(xp, sp0)
    h2h_all = build_h2h(rec1, rec2, recp, T1, T2, today)
    fill_dates(rec1, h2h_all, T2)
    fill_dates(rec2, h2h_all, T1)
    h2h = h2h_all[:5]
    form1 = form_of(rec1, today)
    form2 = form_of(rec2, today)
    c1 = eff_count(rec1, today)
    c2 = eff_count(rec2, today)
    LAST["dbg"] = "\n".join([
        dbg_block(T1["name"], len(p1), len(x1), rec1, s1,
                  sport, today),
        dbg_block(T2["name"], len(p2), len(x2), rec2, s2,
                  sport, today),
        dbg_block("Пара", len(pp), len(xp), recp, sp0,
                  sport, today),
        f"Очные встречи после сверки: {len(h2h)}",
    ])
    log.info(
        "records t1=%d t2=%d h2h=%d (eff %d/%d) pool %d/%d/%d",
        len(rec1), len(rec2), len(h2h), c1, c2,
        len(p1), len(p2), len(pp),
    )
    level = data_level(c1, c2, len(h2h))
    admin_tip = "\n\n👑 /frags — что принял бот"
    if level == "none":
        msg = MSG_NO_DATA
        if is_admin(uid):
            msg += admin_tip
        return msg, False
    if level == "нет данных по команде":
        miss = ", ".join(
            n for n, r in ((T1["name"], c1), (T2["name"], c2))
            if r == 0
        )
        msg = (
            f"📭 Не нашёл проверенных свежих результатов матчей: "
            f"«{miss}». Анализ был бы однобоким.\nПопробуйте "
            "написать полное название клуба.\nЗапрос не списан."
        )
        if is_admin(uid):
            msg += admin_tip
            msg += "\n/alias Название = English Name"
        return msg, False
    if not fixed_date:
        pd = pick_date(fp_all, today)
        if pd:
            fixed_date, dtag = pd, "src"
            smsg = started_msg(fixed_date, utime, now)
            if smsg:
                return smsg, False
        elif url:
            dtag = "line"
        else:
            return (
                f"🤷 Не смог надёжно определить дату матча "
                f"«{n1} — {n2}».\n"
                f"Добавьте дату: {n1} - {n2} 05.12\n"
                "Запрос не списан.",
                False,
            )
    mdate_s = fmt_date(fixed_date) if fixed_date else "по линии БК"
    stat = stat_lines(T1, T2, form1, form2, h2h, sport)
    sections = (
        form_section(T1, T2, form1, form2, sport, today)
        + "\n\n" + h2h_section(T1, T2, h2h, sport)
    )
    news1 = news_of(f1_all, today)
    news2 = news_of(f2_all, today)
    try:
        body = await generate_analysis(
            T1, T2, sections, stat, news1, news2,
            sport, level, mdate_s, today, form1, form2, h2h,
        )
    except Exception:
        log.exception("generate_analysis failed")
        return MSG_AI_DOWN, False
    tags = {
        "user": "✍️ Дата указана вами",
        "src": "🔎 Дата из источников, сверьте с БК",
        "link": "🔗 Дата из ссылки, сверьте с БК",
        "line": "❔ Дата: по линии БК (уточните)",
    }
    tline = ""
    if utime:
        tline = (
            f"🕒 Время: {utime[0]:02d}:{utime[1]:02d} МСК "
            "(указано вами)"
        )
    warn = ""
    if fixed_date == today and not utime:
        warn = (
            "⚠️ Матч сегодня, время старта неизвестно. "
            "Если он уже идёт, анализ не нужен."
        )
    lowwarn = ""
    if level != "высокая":
        lowwarn = (
            "⚠️ Данных немного: исход — это уклон, а не уверенный "
            "прогноз."
        )
    icon, sport_ru = SPORTS[sport]
    if hint:
        auto = ""
    elif guessed:
        auto = " (определена по данным поиска)"
    else:
        auto = " (определена автоматически)"
    head = [
        f"🏆 МАТЧ: {n1} — {n2}",
        f"📅 Дата: {mdate_s}",
        tags.get(dtag, ""),
        tline,
        f"{icon} Дисциплина: {sport_ru}{auto}",
        f"📡 Полнота данных: {level} (матчей: {c1} и {c2}, "
        f"личных встреч: {len(h2h)})",
        lowwarn,
        warn,
    ]
    if stat:
        head.append("📈 Цифры (посчитаны ботом):")
        head += stat
    head.append(LINE)
    header = "\n".join(x for x in head if x)
    full = (
        f"{header}\n\n{sections}\n\n{body}\n{LINE}\n{DISCLAIMER}"
    )
    set_cache(key, full, today_s)
    save_forecast(uid, f"{n1} — {n2}", mdate_s, full, level)
    LAST["status"] = "✅ анализ готов"
    return full, True
async def process_request(text, hint, uid, confirmed=False):
    LAST.update(
        title=(text or "")[:60], sport="", t1=[], t2=[], pair=[],
        dbg="", status="⏳ идёт расчёт",
        at=datetime.now(MSK).strftime("%H:%M:%S"),
    )
    out, charged = await process_core(text, hint, uid, confirmed)
    if str(LAST.get("status", "")).startswith("⏳"):
        if out == ASK:
            LAST["status"] = "❓ ждёт выбор вида спорта"
        else:
            brief = out[:70].replace("\n", " ")
            LAST["status"] = "ℹ️ завершён без анализа: " + brief
    return out, charged
# ---------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
def main_kb(uid=None):
    rows = [[
        KeyboardButton(text="👤 Мой баланс"),
        KeyboardButton(text="💳 Купить запросы"),
    ]]
    names = list(SPORT_BTNS)
    for i in range(0, len(names), 2):
        rows.append([KeyboardButton(text=n) for n in names[i:i + 2]])
    if uid is not None and is_admin(uid):
        rows.append([KeyboardButton(text=ADMIN_BTN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)
def ask_kb():
    btns = [
        InlineKeyboardButton(
            text=f"{v[0]} {v[1]}", callback_data=f"sp_{k}"
        )
        for k, v in SPORTS.items()
    ]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)
async def send_long(m, text):
    while text:
        chunk = text[:4000]
        if len(text) > 4000:
            cut = chunk.rfind("\n")
            if cut > 2000:
                chunk = chunk[:cut]
        await m.answer(chunk)
        text = text[len(chunk):].lstrip("\n")
async def run_request(msg, uid, text, hint, confirmed=False):
    if uid in BUSY:
        await msg.answer("⏳ Предыдущий запрос ещё обрабатывается.")
        return
    BUSY.add(uid)
    wait = await msg.answer("🔎 Собираю данные, до минуты...")
    out, charged = "", False
    try:
        out, charged = await asyncio.wait_for(
            process_request(text, hint, uid, confirmed), 170
        )
    except Exception:
        log.exception("process_request crashed")
        LAST["status"] = "⚠️ прервано: ошибка или таймаут"
        out = "⚠️ Что-то пошло не так. Запрос не списан."
        charged = False
    finally:
        BUSY.discard(uid)
    try:
        await wait.delete()
    except Exception:
        pass
    if out == ASK:
        p = PENDING.get(uid, {})
        sg = p.get("suggest")
        ch = p.get("chosen")
        if sg and ch in SPORTS:
            head = (
                f"🤔 Вы выбрали {SPORTS[ch][0]} {SPORTS[ch][1]}, "
                f"но по найденным данным это похоже на "
                f"{SPORTS[sg][0]} {SPORTS[sg][1]}."
            )
        elif sg:
            head = (
                f"🤔 По найденным данным это похоже на "
                f"{SPORTS[sg][0]} {SPORTS[sg][1]}."
            )
        else:
            head = "🤔 По названиям не могу точно понять вид спорта."
        await msg.answer(
            head + "\nВыберите вид спорта, и я продолжу. "
            "Запрос не списан.\n"
            "💡 Для точности пишите полные названия клубов.",
            reply_markup=ask_kb(),
        )
        return
    if charged:
        spend(uid)
        out += "\n" + footer(uid)
    await send_long(msg, out)
@dp.message(CommandStart())
async def cmd_start(m: types.Message):
    uid = m.from_user.id
    ensure_user(uid)
    await m.answer(WELCOME, reply_markup=main_kb(uid))
    await m.answer(footer(uid))
@dp.message(Command("version"))
async def cmd_version(m: types.Message):
    today = datetime.now(MSK).strftime("%d.%m.%Y")
    await m.answer(
        f"🛠 Версия кода: {BOT_VERSION}\nСегодня (МСК): {today}"
    )
@dp.message(Command("myid"))
async def cmd_myid(m: types.Message):
    await m.answer(f"Ваш Telegram ID: {m.from_user.id}")
@dp.message(Command("admin"))
async def cmd_admin(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    await m.answer(ADMIN_HELP)
@dp.message(F.text == ADMIN_BTN)
async def btn_admin(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    await m.answer(ADMIN_HELP)
@dp.message(Command("setadmin"))
async def cmd_setadmin(m: types.Message):
    uid = m.from_user.id
    if os.getenv("ADMIN_ID"):
        await m.answer(
            "Владелец задан переменной ADMIN_ID на хостинге."
        )
        return
    adm = get_config("admin_id")
    if not adm or adm == str(uid):
        set_config("admin_id", str(uid))
        ensure_user(uid)
        await m.answer("👑 Вы назначены владельцем.")
    else:
        await m.answer("Владелец уже назначен.")
@dp.message(Command("setcard"))
async def cmd_setcard(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    parts = (m.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await m.answer("Формат: /setcard реквизиты для перевода")
        return
    set_config("card", parts[1])
    await m.answer("✅ Реквизиты сохранены.")
@dp.message(Command("give"))
async def cmd_give(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    p = (m.text or "").split()
    try:
        uid, n = int(p[1]), int(p[2])
    except Exception:
        await m.answer("Формат: /give ID количество")
        return
    add_balance(uid, n)
    await m.answer(f"✅ Начислено {n} запр. пользователю {uid}.")
    try:
        await bot.send_message(uid, f"🎁 Вам начислено запросов: {n}")
    except Exception:
        pass
    asyncio.ensure_future(send_backup("начисление"))
@dp.message(Command("stats"))
async def cmd_stats(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    try:
        await m.answer(db_report())
    except Exception as e:
        await m.answer(f"Ошибка статистики: {e!r}")
@dp.message(Command("backup"))
async def cmd_backup(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    await send_backup("по запросу")
@dp.message(Command("history"))
async def cmd_history(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    try:
        rows = db_exec(
            "SELECT created, teams, mdate, bet, level FROM forecasts "
            "ORDER BY id DESC LIMIT 15",
            fetch="all",
        )
    except Exception as e:
        await m.answer(f"Ошибка чтения истории: {e!r}")
        return
    out = []
    if LAST_DB_ERROR["text"]:
        out.append("⚠️ Ошибка записи: " + LAST_DB_ERROR["text"])
    if not rows:
        out.append("Прогнозов пока нет.")
    else:
        for c, teams, md, bet, lv in rows:
            out.append(f"{c} · {teams} · {md}\n  ➜ {bet} ({lv})")
    await send_long(m, "\n\n".join(out))
@dp.message(Command("frags"))
async def cmd_frags(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    if not LAST["title"]:
        await m.answer("Пока нет данных. Сделайте запрос матча.")
        return
    sport = LAST["sport"]
    out = [f"🔬 Последний поиск: {LAST['title']} ({sport or '?'})"]
    out.append(
        f"Статус: {LAST.get('status', '')}\n"
        f"Старт запроса: {LAST.get('at', '')} МСК"
    )
    if LAST.get("dbg"):
        out.append("\n🧮 Что принял бот:\n" + LAST["dbg"])
    labels = (
        ("t1", "Команда 1"), ("t2", "Команда 2"), ("pair", "Пара"),
    )
    for k, label in labels:
        items = LAST[k]
        out.append(f"\n{label}: {len(items)}")
        for f in items[:8]:
            if is_fact(f, sport):
                mark = "✅"
            elif is_tip(f):
                mark = "🎲"
            else:
                mark = "•"
            out.append(f"{mark} {f[:160]}")
    out.append("\n✅ результат вида спорта, 🎲 прогноз, • прочее")
    await send_long(m, "\n".join(out))
@dp.message(Command("clearcache"))
async def cmd_clearcache(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    db_exec("DELETE FROM match_cache")
    await m.answer("🧹 Кэш очищен.")
@dp.message(Command("alias"))
async def cmd_alias(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    parts = (m.text or "").split(maxsplit=1)
    if len(parts) < 2 or "=" not in parts[1]:
        rows = db_exec(
            "SELECT key, value FROM config WHERE key LIKE 'alias:%'",
            fetch="all",
        )
        lst = "\n".join(f"{k[6:]} = {v}" for k, v in rows) or "пусто"
        await m.answer(
            "Формат: /alias Ханкук = Heungkuk Pink Spiders\n"
            f"Сейчас:\n{lst}"
        )
        return
    left, right = parts[1].split("=", 1)
    set_config("alias:" + norm_name(left), right.strip())
    await m.answer(f"✅ {left.strip()} → {right.strip()}")
@dp.message(Command("diag"))
async def cmd_diag(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    q1, q2 = "Real Madrid Barcelona", "Спартак ЦСКА"
    tasks = {
        "serper": s_serper(q1, "us", "en"),
        "tavily": s_tavily(q1),
        "rss_ru": s_rss(gnews_url(q2, "ru")),
        "rss_en": s_rss(gnews_url(q1, "en")),
        "bing_web": s_rss(bweb_url(q1, "en")),
        "wiki": s_wiki("en", q1),
    }
    res = await asyncio.gather(*tasks.values(), return_exceptions=True)
    lines = ["🩺 Диагностика источников:"]
    for name, r in zip(tasks, res):
        if isinstance(r, Exception):
            lines.append(f"❌ {name}: {repr(r)[:60]}")
        elif name == "tavily" and TAVILY_DEAD["v"]:
            lines.append("❌ tavily: отключён (403)")
        elif r:
            lines.append(f"✅ {name}: {len(r)} ok")
        else:
            lines.append(f"⚠️ {name}: пусто")
    await m.answer("\n".join(lines))
@dp.message(F.text == "👤 Мой баланс")
async def btn_balance(m: types.Message):
    uid = m.from_user.id
    ensure_user(uid)
    await m.answer(
        f"{footer(uid)}\nИспользовано запросов: {get_used(uid)}"
    )
def shop_kb():
    rows = []
    for n, (rub, stars, label) in PACKS.items():
        rows.append([InlineKeyboardButton(
            text=f"{label} — {rub} ₽ / {stars} ⭐",
            callback_data=f"pack_{n}",
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)
@dp.message(F.text == "💳 Купить запросы")
async def btn_buy(m: types.Message):
    ensure_user(m.from_user.id)
    await m.answer(
        "💳 Выберите пакет. Запросы не сгорают.",
        reply_markup=shop_kb(),
    )
@dp.callback_query(F.data.startswith("pack_"))
async def cb_pack(c: types.CallbackQuery):
    try:
        n = int(c.data.split("_")[1])
        rub, stars, label = PACKS[n]
    except Exception:
        await c.answer("Пакет не найден")
        return
    card = (
        get_config("card") or os.getenv("CARD_INFO")
        or "реквизиты ещё не заданы"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"⭐ Оплатить Stars ({stars})",
            callback_data=f"stars_{n}",
        )],
        [InlineKeyboardButton(
            text="✅ Я перевел(а)", callback_data=f"paid_{n}",
        )],
    ])
    await c.message.answer(
        f"📦 {label}\n💰 {rub} ₽ переводом или {stars} ⭐\n\n"
        f"Реквизиты для перевода:\n{card}\n\n"
        "После перевода нажмите «Я перевел(а)».",
        reply_markup=kb,
    )
    await c.answer()
@dp.callback_query(F.data.startswith("stars_"))
async def cb_stars(c: types.CallbackQuery):
    try:
        n = int(c.data.split("_")[1])
        rub, stars, label = PACKS[n]
    except Exception:
        await c.answer("Пакет не найден")
        return
    await bot.send_invoice(
        chat_id=c.from_user.id,
        title=label,
        description=f"Пакет: {label}",
        payload=f"stars_{n}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=label, amount=stars)],
    )
    await c.answer()
@dp.pre_checkout_query()
async def on_pre_checkout(q: types.PreCheckoutQuery):
    await q.answer(ok=True)
@dp.message(F.successful_payment)
async def on_paid_stars(m: types.Message):
    pay = m.successful_payment.invoice_payload
    try:
        n = int(pay.split("_")[1])
    except Exception:
        n = 0
    if n in PACKS:
        add_balance(m.from_user.id, n)
        await m.answer(f"✅ Оплата получена. Начислено запросов: {n}")
        log.info("stars payment: uid=%s pack=%s", m.from_user.id, n)
        asyncio.ensure_future(send_backup("оплата Stars"))
@dp.callback_query(F.data.startswith("paid_"))
async def cb_paid(c: types.CallbackQuery):
    try:
        n = int(c.data.split("_")[1])
        rub, stars, label = PACKS[n]
    except Exception:
        await c.answer("Пакет не найден")
        return
    adm = admin_id()
    if not adm:
        await c.answer("Владелец не назначен")
        return
    u = c.from_user
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="✅ Подтвердить", callback_data=f"appr_{u.id}_{n}",
        ),
        InlineKeyboardButton(
            text="❌ Отклонить", callback_data=f"rejc_{u.id}",
        ),
    ]])
    await bot.send_message(
        int(adm),
        f"💰 Заявка: {label} ({rub} ₽)\n"
        f"От: {u.full_name} @{u.username} ID {u.id}",
        reply_markup=kb,
    )
    await c.message.answer("⏳ Заявка отправлена, ждите подтверждения.")
    await c.answer()
@dp.callback_query(F.data.startswith("appr_"))
async def cb_appr(c: types.CallbackQuery):
    if not is_admin(c.from_user.id):
        await c.answer("Нет доступа")
        return
    try:
        _, uid, n = c.data.split("_")
        uid, n = int(uid), int(n)
    except Exception:
        await c.answer("Ошибка данных")
        return
    add_balance(uid, n)
    await c.message.edit_text(c.message.text + "\n\n✅ Подтверждено")
    try:
        await bot.send_message(uid, f"✅ Оплата подтверждена. +{n} запр.")
    except Exception:
        pass
    await c.answer()
    asyncio.ensure_future(send_backup("подтверждена оплата"))
@dp.callback_query(F.data.startswith("rejc_"))
async def cb_rejc(c: types.CallbackQuery):
    if not is_admin(c.from_user.id):
        await c.answer("Нет доступа")
        return
    try:
        uid = int(c.data.split("_")[1])
    except Exception:
        await c.answer("Ошибка данных")
        return
    await c.message.edit_text(c.message.text + "\n\n❌ Отклонено")
    try:
        await bot.send_message(
            uid, "❌ Оплата не подтверждена. Напишите владельцу."
        )
    except Exception:
        pass
    await c.answer()
@dp.callback_query(F.data.startswith("sp_"))
async def cb_sport(c: types.CallbackQuery):
    key = c.data[3:]
    uid = c.from_user.id
    p = PENDING.pop(uid, None)
    if key not in SPORTS or not p:
        await c.answer("Запрос устарел, отправьте матч заново")
        return
    await c.answer()
    await run_request(c.message, uid, p["text"], key, True)
@dp.message(F.text.in_(list(SPORT_BTNS)))
async def btn_sport(m: types.Message):
    uid = m.from_user.id
    ensure_user(uid)
    HINTS[uid] = SPORT_BTNS[m.text]
    await m.answer(
        f"{m.text}: пришлите матч или ссылку.\n"
        "Например: Команда 1 - Команда 2"
    )
@dp.message(F.text.startswith("/"))
async def on_unknown_cmd(m: types.Message):
    await m.answer("Неизвестная команда. Нажмите /start")
@dp.message(F.text)
async def on_text(m: types.Message):
    uid = m.from_user.id
    ensure_user(uid)
    hint = HINTS.pop(uid, "")
    await run_request(m, uid, m.text, hint)
@dp.message(F.document)
async def on_document(m: types.Message):
    if not is_admin(m.from_user.id):
        await m.answer("Пришлите матч текстом или ссылкой.")
        return
    doc = m.document
    name = (doc.file_name or "").lower()
    if not name.endswith(".db"):
        await m.answer(
            "Для восстановления пришлите файл .db из копии БД."
        )
        return
    tmp = os.path.join(tempfile.gettempdir(), "bot_restore.db")
    try:
        await bot.download(doc, destination=tmp)
        con = sqlite3.connect(tmp)
        try:
            n = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        finally:
            con.close()
    except Exception as e:
        await m.answer(f"Файл не похож на копию БД: {e!r}")
        return
    try:
        shutil.copyfile(tmp, DB_PATH)
        init_db()
    except Exception as e:
        await m.answer(f"Не удалось восстановить: {e!r}")
        return
    await m.answer(f"✅ БД восстановлена. Пользователей: {n}")
@dp.message()
async def on_other(m: types.Message):
    await m.answer("Пришлите матч текстом или ссылкой.")
async def setup_menus():
    try:
        await bot.set_my_commands(
            [BotCommand(command=c, description=d)
             for c, d in USER_MENU],
            scope=BotCommandScopeDefault(),
        )
        adm = admin_id()
        if adm:
            await bot.set_my_commands(
                [BotCommand(command=c, description=d)
                 for c, d in ADMIN_MENU],
                scope=BotCommandScopeChat(chat_id=int(adm)),
            )
    except Exception:
        log.exception("setup_menus failed")
async def main():
    global HTTP
    HTTP = httpx.AsyncClient(
        timeout=12, follow_redirects=True,
        headers={"User-Agent": UA},
    )
    init_db()
    log.info("=== СТАРТ БОТА, версия кода: %s ===", BOT_VERSION)
    log.info("DB: %s", os.path.abspath(DB_PATH))
    try:
        log.info("DB report: %s", db_report().replace("\n", "; "))
    except Exception:
        log.exception("db_report failed")
    await setup_menus()
    await dp.start_polling(bot)
if __name__ == "__main__":
    asyncio.run(main())
