import os
import re
import base64
import logging
import asyncio
from contextlib import closing
from datetime import datetime, timedelta

import psycopg2
import requests
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
from aiohttp import web

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("salonbot")

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
OWNER_CHAT_ID = int(os.environ["OWNER_CHAT_ID"])
DATABASE_URL = os.environ["DATABASE_URL"]
MAX_BOT_TOKEN = os.environ.get("MAX_BOT_TOKEN", "")
MAX_WEBHOOK_SECRET = os.environ.get("MAX_WEBHOOK_SECRET", "")
SITE_TOKEN = os.environ.get("SITE_TOKEN", "SiteSecret2026")
PAY_LINK = os.environ.get("PAY_LINK", "")
DIKIDI_URL = os.environ.get("DIKIDI_URL", "")
YK_SHOP_ID = os.environ.get("YK_SHOP_ID", "")
YK_SECRET_KEY = os.environ.get("YK_SECRET_KEY", "")
YK_API = "https://api.yookassa.ru/v3"
PLANS = {"7": "1500.00", "30": "2500.00"}
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://foundation-models.api.cloud.ru/v1")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "")
LLM_FALLBACK_BASE_URL = os.environ.get("LLM_FALLBACK_BASE_URL", LLM_BASE_URL)
LLM_FALLBACK_API_KEY = os.environ.get("LLM_FALLBACK_API_KEY", LLM_API_KEY)
LLM_FALLBACK_MODEL = os.environ.get("LLM_FALLBACK_MODEL", "")
MAX_API = "https://platform-api2.max.ru"
WEBHOOK_HOST = "127.0.0.1"
WEBHOOK_PORT = 8080
SALON_NAME = os.environ.get("SALON_NAME", "Моя Красота")
TG_BOT = None
PENDING_SLOT = {}
PENDING_BOOK = {}
LAST_DIGEST = None
PHONE_RE = re.compile(r"\+?\d[\d\s\-()]{9,15}\d")
TIME_RE = re.compile(r"\b(\d{1,2})[:.\-](00)\b")
BOOK_RE = re.compile(r"(\+?\d[\d\s\-()]{9,15}\d)\s+(\d{1,2}\.\d{1,2}(?:\.\d{4})?)\s+(\d{1,2}:\d{2})\s*(.*)")
BASE_PROMPT = (f"Ты — дружелюбный администратор салона красоты «{SALON_NAME}». Отвечай по-русски, коротко и тепло. "
               "ПРАВИЛА ЧЕСТНОСТИ: не выдумывай услуги, цены, акции и наличие мастеров; если не уверен — предложи "
               "оставить заявку или позвонить администратору. Не обещай точное время записи без списка свободных окон.")

def db_conn():
    return psycopg2.connect(DATABASE_URL)

def db_init():
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS leads (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                source TEXT, client_name TEXT, phone TEXT, service TEXT, desired_time TEXT, summary TEXT)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS salons (id SERIAL PRIMARY KEY, name TEXT, address TEXT,
                dikidi_link TEXT, hours TEXT, knowledge TEXT DEFAULT '', trial_ends_at TIMESTAMPTZ, paid_until TIMESTAMPTZ)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS bookings (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                salon_id INT DEFAULT 1, channel TEXT, chat_id TEXT, phone TEXT, client_name TEXT, service TEXT,
                slot_at TIMESTAMPTZ, status TEXT DEFAULT 'booked', reminded_24h BOOLEAN DEFAULT FALSE, reminded_2h BOOLEAN DEFAULT FALSE)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS waitlist (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                salon_id INT DEFAULT 1, channel TEXT, chat_id TEXT, phone TEXT, service TEXT, desired_day DATE, part TEXT, notified BOOLEAN DEFAULT FALSE)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS payments (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                yk_id TEXT UNIQUE, status TEXT, days INT)""")
            for t, cols in (("salons", ("knowledge TEXT DEFAULT ''", "trial_ends_at TIMESTAMPTZ", "paid_until TIMESTAMPTZ")),
                            ("leads", ("source TEXT", "client_name TEXT", "phone TEXT", "service TEXT", "desired_time TEXT", "summary TEXT"))):
                for c in cols:
                    cur.execute(f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS {c}")
            cur.execute("INSERT INTO salons (name, trial_ends_at) SELECT %s, now() + interval '7 days' WHERE NOT EXISTS (SELECT 1 FROM salons)", (SALON_NAME,))
        conn.commit()
    log.info("База готова: leads/salons/bookings/waitlist/payments")

def salon_state():
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT knowledge, trial_ends_at, paid_until FROM salons WHERE id=1")
            return cur.fetchone()

def save_lead(source, name, phone, service, desired, summary):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO leads (source, client_name, phone, service, desired_time, summary) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                        (source, name, phone, service, desired, summary))
            lid = cur.fetchone()[0]
        conn.commit()
        return lid

def last_leads(n=10):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT created_at, source, client_name, phone, service, desired_time FROM leads ORDER BY id DESC LIMIT %s", (n,))
            return cur.fetchall()

def create_booking(channel, chat_id, phone, slot_at, service="уточняется"):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO bookings (channel, chat_id, phone, slot_at, service) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                        (channel, str(chat_id), phone, slot_at, service))
            bid = cur.fetchone()[0]
            if (slot_at - datetime.now()).total_seconds() < 24 * 3600:
                cur.execute("UPDATE bookings SET reminded_24h=TRUE WHERE id=%s", (bid,))
        conn.commit()
        return bid

def active_booking_for_chat(channel, chat_id):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, slot_at, phone FROM bookings WHERE channel=%s AND chat_id=%s AND status='booked' AND slot_at > now() ORDER BY slot_at LIMIT 1",
                        (channel, str(chat_id)))
            return cur.fetchone()

def cancel_booking(bid):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE bookings SET status='cancelled' WHERE id=%s RETURNING slot_at", (bid,))
            row = cur.fetchone()
        conn.commit()
        return row[0] if row else None

def taken_slots(day):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT slot_at FROM bookings WHERE status='booked' AND slot_at::date=%s", (day.date(),))
            return {r[0].strftime("%H:%M") for r in cur.fetchall()}

def day_bookings(day):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, slot_at, phone, service, channel FROM bookings WHERE status='booked' AND slot_at::date=%s ORDER BY slot_at", (day.date(),))
            return cur.fetchall()

def add_waitlist(channel, chat_id, phone, day, part):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO waitlist (channel, chat_id, phone, desired_day, part) VALUES (%s,%s,%s,%s,%s)",
                        (channel, str(chat_id), phone, day.date(), part))
        conn.commit()

def waitlist_for(day, part):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, channel, chat_id FROM waitlist WHERE desired_day=%s AND part=%s AND notified=FALSE", (day.date(), part))
            rows = cur.fetchall()
            cur.execute("UPDATE waitlist SET notified=TRUE WHERE desired_day=%s AND part=%s", (day.date(), part))
        conn.commit()
        return rows

def due_reminders(hours, flag):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            if hours == 2:
                cur.execute(f"SELECT id, channel, chat_id, slot_at, phone FROM bookings WHERE status='booked' AND {flag}=FALSE "
                            f"AND slot_at > now() AND slot_at < now() + interval '2 hours' + interval '2 minutes'")
            else:
                cur.execute(f"SELECT id, channel, chat_id, slot_at, phone FROM bookings WHERE status='booked' AND {flag}=FALSE "
                            f"AND slot_at BETWEEN now() + interval '{hours} hours' AND now() + interval '{hours} hours' + interval '2 minutes'")
            rows = cur.fetchall()
            if rows:
                cur.execute(f"UPDATE bookings SET {flag}=TRUE WHERE id = ANY(%s)", ([r[0] for r in rows],))
        conn.commit()
        return rows

def extend_paid(days):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE salons SET paid_until = GREATEST(coalesce(paid_until, now()), now()) + interval '%s days' WHERE id=1", (days,))
        conn.commit()

def mask_pii(text):
    return PHONE_RE.sub("[ТЕЛЕФОН]", text)

def system_prompt():
    st = salon_state()
    knowledge = (st[0] or "") if st else ""
    return BASE_PROMPT + ("\nБАЗА ЗНАНИЙ САЛОНА (используй только её для услуг/цен):\n" + knowledge if knowledge else "")

def _llm_request(base_url, api_key, model, user_text):
    r = requests.post(f"{base_url}/chat/completions",
                      headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                      json={"model": model, "temperature": 0.4, "max_tokens": 700, "provider": {"sort": "price"},
                            "messages": [{"role": "system", "content": system_prompt()},
                                         {"role": "user", "content": mask_pii(user_text)}]}, timeout=30)
    if r.status_code >= 400:
        log.error("LLM %s %s: %s", model, r.status_code, r.text)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]

def ask_llm(user_text):
    try:
        return _llm_request(LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, user_text)
    except Exception as e:
        log.error("LLM primary error: %s", e)
        if LLM_FALLBACK_MODEL and LLM_FALLBACK_API_KEY:
            return _llm_request(LLM_FALLBACK_BASE_URL, LLM_FALLBACK_API_KEY, LLM_FALLBACK_MODEL, user_text)
        raise

def detect_part(text):
    if re.search(r"утр", text): return "утро"
    if re.search(r"после обеда|днём|днем", text): return "день"
    if re.search(r"вечер", text): return "вечер"
    return None

def detect_day(text):
    if "завтра" in text: return datetime.now() + timedelta(days=1)
    return datetime.now()

def part_of_hour(h):
    return "утро" if h < 13 else "день" if h < 18 else "вечер"

def detect_when(text):
    now = datetime.now()
    m = re.search(r"через (\d+)? ?час", text)
    if m:
        t = now + timedelta(hours=int(m.group(1) or 1))
        return t, part_of_hour(t.hour), t
    return detect_day(text), detect_part(text), None

def free_slots(day, part, min_dt=None):
    lo, hi = (10, 12) if part == "утро" else (13, 17) if part == "день" else (18, 20) if part == "вечер" else (10, 20)
    taken = taken_slots(day)
    floor = max(datetime.now() + timedelta(minutes=30), min_dt or datetime.now())
    return [f"{h:02d}:00" for h in range(lo, hi + 1)
            if day.replace(hour=h, minute=0, second=0, microsecond=0) > floor
            and f"{h:02d}:00" not in taken]

def parse_day(arg):
    if arg in ("сегодня", ""): return datetime.now()
    if arg == "завтра": return datetime.now() + timedelta(days=1)
    for fmt in ("%d.%m.%Y", "%d.%m"):
        try:
            d = datetime.strptime(arg, fmt)
            if fmt == "%d.%m": d = d.replace(year=datetime.now().year)
            return d
        except ValueError:
            continue
    return None

WANTS_SLOT = re.compile(r"стриж|запис|окн|маник|покрас|побр|сегодня|завтра|утром|вечером|после обеда|через час", re.I)
WANTS_CANCEL = re.compile(r"отмен|не приду|передумал", re.I)
WANTS_WAIT = re.compile(r"лист ожидания|очеред|освободит", re.I)

def trial_active():
    st = salon_state()
    if not st: return True
    _, trial_ends, paid_until = st
    now = datetime.now(trial_ends.tzinfo) if trial_ends else datetime.now()
    if paid_until and paid_until > now: return True
    return bool(trial_ends and trial_ends > now)

def dialog_reply(text, source, chat_id):
    key = (source, str(chat_id))
    if not trial_active():
        return ("Демо-период салона завершён 🙂 Продлите подписку, и я снова буду помогать с записью: "
                + (PAY_LINK or "свяжитесь с администратором")), False
    phone = PHONE_RE.search(text)
    if phone and key in PENDING_BOOK:
        slot = PENDING_BOOK.pop(key)
        bid = create_booking(source, chat_id, phone.group(0).strip(), slot)
        return (f"✅ Запись подтверждена: {slot:%d.%m.%Y %H:%M}. Телефон {phone.group(0).strip()}. "
                f"Напомню за сутки и за 2 часа. Запись №{bid}. Отменить — напишите «отменить запись»."), True
    if phone:
        lid = save_lead(source, None, phone.group(0).strip(), "уточняется", f"{detect_day(text):%d.%m.%Y} уточняется", text[:300])
        return (f"Спасибо! 📱 Телефон {phone.group(0).strip()} записал. Администратор подтвердит запись звонком. Заявка №{lid} принята!"), True
    tm = TIME_RE.search(text)
    if tm and key in PENDING_SLOT:
        day, part, slots = PENDING_SLOT[key]
        h = int(tm.group(1))
        pick = f"{h:02d}:00"
        pick_dt = day.replace(hour=h, minute=0, second=0, microsecond=0)
        taken = taken_slots(day)
        if pick_dt > datetime.now() + timedelta(minutes=30) and pick not in taken:
            PENDING_BOOK[key] = pick_dt
            PENDING_SLOT.pop(key, None)
            return f"Окно {pick} держу за вами 📱 Напишите телефон для подтверждения.", False
        day_slots = free_slots(day, None)
        label = "сегодня" if day.date() == datetime.now().date() else "завтра"
        if pick in taken:
            return f"Это окно уже занято 😔 Свободные {label}: " + (", ".join(day_slots) or "нет — напишите «лист ожидания»"), False
        return f"Окна {pick} нет среди свободных. Свободные {label}: " + (", ".join(day_slots) or "нет — напишите «лист ожидания»"), False
    if tm:
        day = datetime.now() + timedelta(days=1)
        slots = free_slots(day, None)
        if slots:
            PENDING_SLOT[key] = (day, None, slots)
            return ("Свободные окна завтра (весь день): " + ", ".join(slots)
                    + ". Напишите выбранное время — держу окно 📱"), False
        return ("Завтра окон нет 😔 Напишите «лист ожидания» — сообщу, как освободится."), False
    if WANTS_CANCEL.search(text):
        b = active_booking_for_chat(source, chat_id)
        if b:
            slot = cancel_booking(b[0])
            asyncio.create_task(offer_freed_slot(slot))
            return (f"Запись на {slot:%d.%m %H:%M} отменена. Окно освобождено для других клиентов. "
                    "Если передумаете — напишите «хочу записаться»."), False
        return "Не нашёл активной записи на этот чат. Если запись оформлялась по телефону — позвоните администратору.", False
    if WANTS_WAIT.search(text):
        day, part = detect_day(text), detect_part(text) or "день"
        add_waitlist(source, chat_id, None, day, part)
        return f"Добавил вас в лист ожидания на {day:%d.%m} ({part}). Как только окно освободится — сразу напишу сюда ⚡", False
    if WANTS_SLOT.search(text):
        day, part, min_dt = detect_when(text)
        slots = free_slots(day, part, min_dt)
        label = "завтра" if day.date() == (datetime.now() + timedelta(days=1)).date() else "сегодня"
        if not slots and day.date() == datetime.now().date():
            day = datetime.now() + timedelta(days=1)
            slots = free_slots(day, part)
            label = "завтра"
        if slots:
            PENDING_SLOT[key] = (day, part, slots)
            return (f"Свободные окна {label} ({part or 'весь день'}): " + ", ".join(slots)
                    + ". Напишите выбранное время (например 14:00) — держу окно 📱 Можно написать и другое время дня — проверю."), False
        add_waitlist(source, chat_id, None, day, part or "день")
        return ("Свободных окон нет 😔 Добавил вас в лист ожидания на это время — напишу сразу, как окно освободится ⚡"), False
    try:
        return ask_llm(text), False
    except Exception as e:
        log.error("LLM error: %s", e)
        return ("Извините, я немного задумался и не смог ответить 😔\nПовторите вопрос или позвоните администратору салона."), False

def notify_owner(text, source):
    return f"🔥 Новая заявка ({source})!\n{text}"

async def send_to(channel, chat_id, text):
    if channel in ("Telegram", "Телефон"):
        await TG_BOT.send_message(int(chat_id), text)
    else:
        await asyncio.get_running_loop().run_in_executor(None, max_send, int(chat_id), text)

async def offer_freed_slot(slot):
    part = part_of_hour(slot.hour)
    for wid, channel, chat_id in waitlist_for(slot, part):
        try:
            await send_to(channel, chat_id, f"⚡ Освободилось окно {slot:%d.%m %H:%M}! Напишите «{slot:%H:%M}» и телефон — закреплю за вами.")
            PENDING_SLOT[(channel, str(chat_id))] = (slot, part, [f"{slot:%H:%M}"])
        except Exception:
            log.exception("waitlist offer failed")

MAIN_KB = ReplyKeyboardMarkup([[KeyboardButton("💈 Записаться"), KeyboardButton("📅 Мои записи"), KeyboardButton("❓ Помощь")],
                               [KeyboardButton("📅 Запись в DIKIDI")]], resize_keyboard=True)
START_TEXT = (f"👋 Привет! Я умный бот салона красоты «{SALON_NAME}».\n\nНапишите своими словами, что хотите — я подскажу и помогу записаться!")

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(START_TEXT, reply_markup=MAIN_KB)

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Клиенту: «хочу стрижку завтра после обеда» → окна; «14:00» → бронь; телефон → подтверждение; "
                                    "«отменить запись»; «лист ожидания».\nАдминистратору: /day сегодня|завтра|14.12 — сетка дня; "
                                    "/book +7… 14.12 15:00 услуга — телефонная запись; /cancel № — отмена; /leads; /bookings; /status.")

async def cmd_leads(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    rows = last_leads()
    if not rows: return await update.message.reply_text("Заявок пока нет.")
    await update.message.reply_text("📋 Заявки:\n" + "\n".join(f"{r[0]:%d.%m %H:%M} | {r[1]} | {r[2] or '—'} | {r[3]} | {r[4]} | {r[5]}" for r in rows))

async def cmd_bookings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    rows = day_bookings(datetime.now()) + day_bookings(datetime.now() + timedelta(days=1))
    if not rows: return await update.message.reply_text("Записей на сегодня/завтра нет.")
    await update.message.reply_text("📅 Записи:\n" + "\n".join(f"№{r[0]} {r[1]:%d.%m %H:%M} | {r[2]} | {r[3]} | {r[4]}" for r in rows))

async def cmd_day(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    day = parse_day((ctx.args or ["сегодня"])[0])
    if not day: return await update.message.reply_text("Формат: /day сегодня | /day завтра | /day 14.12")
    rows = day_bookings(day)
    free = free_slots(day, None)
    busy = "\n".join(f"№{r[0]} {r[1]:%H:%M} | {r[2]} | {r[3]} | {r[4]}" for r in rows) or "занятых нет"
    await update.message.reply_text(f"🗓 {day:%d.%m.%Y}\nЗАНЯТО:\n{busy}\nСВОБОДНО: " + (", ".join(free) or "нет"))

async def cmd_book(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    m = BOOK_RE.search(update.message.text or "")
    if not m:
        return await update.message.reply_text("Формат: /book +79001234567 14.12 15:00 стрижка")
    phone, d, t, service = m.group(1).strip(), m.group(2), m.group(3), (m.group(4).strip() or "уточняется")
    day = parse_day(d)
    if not day: return await update.message.reply_text("Дата в формате 14.12 или 14.12.2026")
    hh, mm = map(int, t.split(":"))
    slot = day.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if slot <= datetime.now() + timedelta(minutes=30):
        return await update.message.reply_text("Это время уже прошло или слишком близко — выберите будущее окно.")
    if f"{hh:02d}:{mm:02d}" in taken_slots(day):
        return await update.message.reply_text("Окно занято 😔 Свободные: " + (", ".join(free_slots(day, None)) or "нет"))
    bid = create_booking("Телефон", OWNER_CHAT_ID, phone, slot, service)
    await update.message.reply_text(f"✅ Телефонная запись №{bid}: {slot:%d.%m %H:%M}, {phone}. Окно закрыто для онлайн-брони.")

async def cmd_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    try:
        bid = int((ctx.args or ["0"])[0])
    except Exception:
        return await update.message.reply_text("Формат: /cancel 2")
    slot = cancel_booking(bid)
    if not slot: return await update.message.reply_text("Запись не найдена или уже отменена.")
    asyncio.create_task(offer_freed_slot(slot))
    await update.message.reply_text(f"❌ Запись №{bid} отменена, окно {slot:%d.%m %H:%M} освобождено и предложено листу ожидания.")

async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    st = salon_state()
    await update.message.reply_text(f"💳 Демо до: {st[1]:%d.%m.%Y}\nОплачено до: {st[2] or '—'}\nАктивен: {trial_active()}")

async def cmd_paid(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    try: days = int(ctx.args[0])
    except Exception: return await update.message.reply_text("Формат: /paid 30")
    extend_paid(days)
    await update.message.reply_text(f"✅ Подписка продлена на {days} дней.")

async def cmd_invoice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    days = (ctx.args or ["30"])[0]
    amount = PLANS.get(days)
    if not amount: return await update.message.reply_text("Планы: /invoice 7 (1500₽ пилот) или /invoice 30 (2500₽)")
    try:
        token = base64.b64encode(f"{YK_SHOP_ID}:{YK_SECRET_KEY}".encode()).decode()
        r = requests.post(f"{YK_API}/payments",
                          headers={"Authorization": f"Basic {token}", "Content-Type": "application/json", "Idempotence-Key": os.urandom(8).hex()},
                          json={"amount": {"value": amount, "currency": "RUB"}, "capture": True,
                                "confirmation": {"type": "redirect", "return_url": "https://24salonbot.ru.net/demo/"},
                                "description": f"Подписка AI-администратор салона, {days} дн.", "metadata": {"days": days}}, timeout=30)
        if r.status_code >= 400: log.error("YK create %s: %s", r.status_code, r.text)
        r.raise_for_status()
        p = r.json()
    except Exception as e:
        log.error("invoice error: %s", e)
        return await update.message.reply_text("ЮKassa не ответила: проверь ключи или используй /paid вручную.")
    await update.message.reply_text(f"💳 Счёт на {days} дн. ({amount} ₽):\n{p['confirmation']['confirmation_url']}\nПосле оплаты подписка продлится автоматически.")

async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    if text == "❓ Помощь": return await cmd_help(update, ctx)
    if text == "📅 Запись в DIKIDI":
        return await update.message.reply_text("Наш журнал записи DIKIDI: " + (DIKIDI_URL or "ссылку пришлёт администратор") +
                                               "\nВыберите услугу и время там — а я напомню о визите ⏰")
    if text == "📅 Мои записи":
        b = active_booking_for_chat("Telegram", update.effective_chat.id)
        return await update.message.reply_text(f"Ваша запись: {b[1]:%d.%m.%Y %H:%M} 📅 Отменить — «отменить запись»." if b
                                               else "Активных записей нет. Напишите «хочу стрижку завтра» — подберу окна.")
    reply, is_lead = dialog_reply(text, "Telegram", update.effective_chat.id)
    await update.message.reply_text(reply)
    if is_lead:
        await ctx.bot.send_message(OWNER_CHAT_ID, notify_owner(reply, "Telegram"))

async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("TG handler error: %s", ctx.error, exc_info=ctx.error)

async def scheduler():
    global LAST_DIGEST
    while True:
        try:
            now = datetime.now()
            if now.hour == 9 and LAST_DIGEST != now.date():
                LAST_DIGEST = now.date()
                rows = day_bookings(now)
                plan = "\n".join(f"{r[1]:%H:%M} | {r[2]} | {r[3]} | {r[4]}" for r in rows) or "записей нет"
                await TG_BOT.send_message(OWNER_CHAT_ID, f"🌅 План дня {now:%d.%m}:\n{plan}\nСвободно: " + (", ".join(free_slots(now, None)) or "нет"))
            for hours, flag in ((24, "reminded_24h"), (2, "reminded_2h")):
                for bid, channel, chat_id, slot, phone in due_reminders(hours, flag):
                    if channel == "Телефон":
                        await TG_BOT.send_message(OWNER_CHAT_ID, f"⏰ Напомните клиенту по телефону {phone}: запись {slot:%d.%m в %H:%M}.")
                    else:
                        await send_to(channel, chat_id, f"⏰ Напоминание: запись {slot:%d.%m в %H:%M}. Ждём вас! Отменить — напишите «отменить запись».")
        except Exception:
            log.exception("scheduler error")
        await asyncio.sleep(60)

def max_send(chat_id, text):
    r = requests.post(f"{MAX_API}/messages", params={"chat_id": chat_id},
                      headers={"Authorization": MAX_BOT_TOKEN, "Content-Type": "application/json"},
                      json={"text": text}, timeout=30)
    if r.status_code >= 400:
        log.error("MAX send %s: %s", r.status_code, r.text)
    r.raise_for_status()
    return r.json()

async def max_webhook(request):
    if request.headers.get("X-Max-Bot-Api-Secret", "") != MAX_WEBHOOK_SECRET:
        return web.json_response({"error": "forbidden"}, status=403)
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    log.info("MAX payload: %s", payload)
    try:
        ut = payload.get("update_type")
        msg = payload.get("message") or {}
        chat_id = (msg.get("chat_id") or (msg.get("recipient") or {}).get("chat_id")
                   or payload.get("chat_id") or (payload.get("bot_start") or {}).get("chat_id"))
        text = (msg.get("body") or {}).get("text") or msg.get("text", "")
        loop = asyncio.get_running_loop()
        if ut == "bot_started" and chat_id:
            await loop.run_in_executor(None, max_send, chat_id, START_TEXT)
        elif ut == "message_created" and chat_id:
            reply, is_lead = await loop.run_in_executor(None, dialog_reply, text, "MAX", chat_id)
            await loop.run_in_executor(None, max_send, chat_id, reply)
            if is_lead and TG_BOT is not None:
                await TG_BOT.send_message(OWNER_CHAT_ID, notify_owner(reply, "MAX"))
        return web.json_response({"ok": True})
    except Exception:
        log.exception("MAX webhook processing failed")
        return web.json_response({"error": "internal"}, status=500)

async def site_lead(request):
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    if data.get("token") != SITE_TOKEN:
        return web.json_response({"error": "forbidden"}, status=403)
    phone = (data.get("phone") or "").strip()
    if not phone:
        return web.json_response({"error": "phone required"}, status=400)
    lid = save_lead("Сайт", data.get("name"), phone, data.get("service") or "уточняется",
                    data.get("time") or "уточняется", (data.get("message") or "")[:300])
    if TG_BOT is not None:
        await TG_BOT.send_message(OWNER_CHAT_ID, notify_owner(
            f"👤 {data.get('name') or '—'}\n📱 {phone}\n💇 {data.get('service') or '—'}\n🕒 {data.get('time') or '—'}", "Сайт"))
    return web.json_response({"ok": True, "lead_id": lid})

async def pay_webhook(request):
    expected = "Basic " + base64.b64encode(f"{YK_SHOP_ID}:{YK_SECRET_KEY}".encode()).decode()
    if request.headers.get("Authorization", "") != expected:
        return web.json_response({"error": "forbidden"}, status=403)
    data = await request.json()
    if data.get("type") == "payment.succeeded":
        obj = data.get("object", {})
        days = int((obj.get("metadata") or {}).get("days", 30))
        with closing(db_conn()) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM payments WHERE yk_id=%s", (obj.get("id"),))
                if not cur.fetchone():
                    cur.execute("INSERT INTO payments (yk_id, status, days) VALUES (%s,'succeeded',%s)", (obj.get("id"), days))
                    conn.commit()
                    extend_paid(days)
                    if TG_BOT is not None:
                        await TG_BOT.send_message(OWNER_CHAT_ID, f"💳 Оплата получена: подписка продлена на {days} дн. Проверь /status.")
    return web.json_response({"ok": True})

async def post_init(application: Application):
    global TG_BOT
    TG_BOT = application.bot
    site_app = web.Application()
    site_app.router.add_post("/max/webhook", max_webhook)
    site_app.router.add_post("/site/lead", site_lead)
    site_app.router.add_post("/pay/webhook", pay_webhook)
    runner = web.AppRunner(site_app)
    await runner.setup()
    site = web.TCPSite(runner, WEBHOOK_HOST, WEBHOOK_PORT)
    await site.start()
    asyncio.create_task(scheduler())
    log.info("Веб-сервер: /max/webhook + /site/lead + /pay/webhook на %s:%s; планировщик и план дня запущены", WEBHOOK_HOST, WEBHOOK_PORT)

def main():
    db_init()
    app = Application.builder().token(TELEGRAM_TOKEN).post_init(post_init).build()
    for cmd, fn in (("start", cmd_start), ("help", cmd_help), ("leads", cmd_leads), ("bookings", cmd_bookings),
                    ("day", cmd_day), ("book", cmd_book), ("cancel", cmd_cancel),
                    ("status", cmd_status), ("paid", cmd_paid), ("invoice", cmd_invoice)):
        app.add_handler(CommandHandler(cmd, fn))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    log.info("✅ Бот v8 запущен: /book прощает пробелы, время без контекста предлагает окна")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
