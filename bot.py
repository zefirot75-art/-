import os
import re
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

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://foundation-models.api.cloud.ru/v1")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "GigaChat/GigaChat-4-708B-A41")
LLM_FALLBACK_BASE_URL = os.environ.get("LLM_FALLBACK_BASE_URL", LLM_BASE_URL)
LLM_FALLBACK_API_KEY = os.environ.get("LLM_FALLBACK_API_KEY", LLM_API_KEY)
LLM_FALLBACK_MODEL = os.environ.get("LLM_FALLBACK_MODEL", "GigaChat/GigaChat3-10B-A1.8B")

MAX_API = "https://platform-api2.max.ru"
WEBHOOK_HOST = "127.0.0.1"
WEBHOOK_PORT = 8080
SALON_NAME = "Моя"
TG_BOT = None

PHONE_RE = re.compile(r"\+?\d[\d\s\-()]{9,15}\d")

SYSTEM_PROMPT = (
    f"Ты — дружелюбный администратор салона красоты «{SALON_NAME}». "
    "Отвечай по-русски, коротко и тепло. ПРАВИЛА ЧЕСТНОСТИ: не выдумывай услуги, цены, "
    "акции и наличие мастеров; если не уверен — предложи оставить заявку или позвонить "
    "администратору салона. Не обещай точное время записи без списка свободных окон."
)

# ---------- База данных (коммит обязателен!) ----------

def db_conn():
    return psycopg2.connect(DATABASE_URL)

def db_init():
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS leads (
                id SERIAL PRIMARY KEY,
                created_at TIMESTAMPTZ DEFAULT now(),
                source TEXT, client_name TEXT, phone TEXT,
                service TEXT, desired_time TEXT, summary TEXT)""")
            for col in ("source", "client_name", "phone", "service", "desired_time", "summary"):
                cur.execute(f"ALTER TABLE leads ADD COLUMN IF NOT EXISTS {col} TEXT")
            cur.execute("""CREATE TABLE IF NOT EXISTS salons (
                id SERIAL PRIMARY KEY, name TEXT, address TEXT,
                dikidi_link TEXT, hours TEXT)""")
        conn.commit()
    log.info("База данных готова (схема мигрирована, коммит выполнен)")

def save_lead(source, name, phone, service, desired, summary):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO leads (source, client_name, phone, service, desired_time, summary) "
                "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                (source, name, phone, service, desired, summary))
            lead_id = cur.fetchone()[0]
        conn.commit()
        return lead_id

def last_leads(n=10):
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT created_at, source, client_name, phone, service, desired_time "
                        "FROM leads ORDER BY id DESC LIMIT %s", (n,))
            return cur.fetchall()

# ---------- Мозг: cloud.ru GigaChat, маскировка ПД ----------

def mask_pii(text):
    return PHONE_RE.sub("[ТЕЛЕФОН]", text)

def _llm_request(base_url, api_key, model, user_text):
    r = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"model": model, "temperature": 0.4, "max_tokens": 700,
              "provider": {"sort": "price"},
              "messages": [
                  {"role": "system", "content": SYSTEM_PROMPT},
                  {"role": "user", "content": mask_pii(user_text)}]},
        timeout=30)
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
            return _llm_request(LLM_FALLBACK_BASE_URL, LLM_FALLBACK_API_KEY,
                                LLM_FALLBACK_MODEL, user_text)
        raise

# ---------- Свободные окна ----------

def free_slots(day: datetime, part: str):
    lo, hi = (10, 12) if part == "утро" else (13, 17) if part == "день" else (18, 20)
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT desired_time FROM leads WHERE desired_time LIKE %s",
                        (f"{day:%d.%m.%Y}%",))
            taken = {row[0] for row in cur.fetchall()}
    return [f"{h:02d}:00" for h in range(lo, hi + 1)
            if f"{day:%d.%m.%Y} {h:02d}:00" not in taken]

def detect_part(text):
    if re.search(r"утр", text): return "утро"
    if re.search(r"после обеда|днём|днем", text): return "день"
    if re.search(r"вечер", text): return "вечер"
    return "день"

def detect_day(text):
    if "завтра" in text: return datetime.now() + timedelta(days=1)
    return datetime.now()

WANTS_SLOT = re.compile(r"стриж|запис|окн|маник|покрас|сегодня|завтра|утром|вечером|после обеда", re.I)

# ---------- Диалог (общий для Telegram и MAX) ----------

def dialog_reply(text, source):
    phone = PHONE_RE.search(text)
    if phone:
        day = detect_day(text)
        lead_id = save_lead(source, None, phone.group(0).strip(),
                            "уточняется", f"{day:%d.%m.%Y} уточняется", text[:300])
        return (f"Спасибо! 📱 Телефон {phone.group(0).strip()} записал. "
                f"Администратор салона подтвердит запись звонком. Заявка №{lead_id} принята!"), True
    if WANTS_SLOT.search(text):
        day = detect_day(text)
        part = detect_part(text)
        slots = free_slots(day, part)
        if slots:
            return ("Свободные окна " + ("завтра" if "завтра" in text else "сегодня") +
                    f" ({part}): " + ", ".join(slots) +
                    ". Напишите телефон — и я забронирую выбранное 📱"), False
        return ("Пока не вижу свободных окон в это время. Оставьте телефон — "
                "администратор подберёт ближайшее 📱"), False
    try:
        return ask_llm(text), False
    except Exception as e:
        log.error("LLM error: %s", e)
        return ("Извините, я немного задумался и не смог ответить 😔\n"
                "Повторите вопрос или позвоните администратору салона."), False

def notify_owner(text, source):
    return f"🔥 Новая заявка ({source})!\n{text}"

# ---------- Telegram ----------

MAIN_KB = ReplyKeyboardMarkup(
    [[KeyboardButton("💈 Записаться"), KeyboardButton("📅 Мои записи"), KeyboardButton("❓ Помощь")]],
    resize_keyboard=True)

START_TEXT = (f"👋 Привет! Я умный бот салона красоты «{SALON_NAME}».\n\n"
              "Напишите своими словами, что хотите — я подскажу и помогу записаться!")

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(START_TEXT, reply_markup=MAIN_KB)

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Я подбираю окна записи и принимаю заявки. Напишите, например: "
        "«Хочу стрижку завтра после обеда» — и оставьте телефон для брони.")

async def cmd_leads(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID:
        return await update.message.reply_text("Это служебная команда 🙂")
    rows = last_leads()
    if not rows:
        return await update.message.reply_text("Заявок пока нет.")
    lines = [f"{r[0]:%d.%m %H:%M} | {r[1]} | {r[2] or '—'} | {r[3]} | {r[4]} | {r[5]}" for r in rows]
    await update.message.reply_text("📋 Последние заявки:\n" + "\n".join(lines))

async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    if text == "❓ Помощь": return await cmd_help(update, ctx)
    if text == "📅 Мои записи":
        return await update.message.reply_text("Покажу ваши записи, как только база клиентов подключится к профилю 🙂")
    reply, is_lead = dialog_reply(text, "Telegram")
    await update.message.reply_text(reply)
    if is_lead:
        await ctx.bot.send_message(OWNER_CHAT_ID, notify_owner(reply, "Telegram"))

async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("TG handler error: %s", ctx.error, exc_info=ctx.error)

# ---------- MAX ----------

def max_send(chat_id, text):
    r = requests.post(f"{MAX_API}/messages",
                      headers={"Authorization": MAX_BOT_TOKEN, "Content-Type": "application/json"},
                      json={"chat_id": chat_id, "text": text}, timeout=30)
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
            reply, is_lead = await loop.run_in_executor(None, dialog_reply, text, "MAX")
            await loop.run_in_executor(None, max_send, chat_id, reply)
            if is_lead and TG_BOT is not None:
                await TG_BOT.send_message(OWNER_CHAT_ID, notify_owner(reply, "MAX"))
        return web.json_response({"ok": True})
    except Exception:
        log.exception("MAX webhook processing failed")
        return web.json_response({"error": "internal"}, status=500)

async def post_init(application: Application):
    global TG_BOT
    TG_BOT = application.bot
    site_app = web.Application()
    site_app.router.add_post("/max/webhook", max_webhook)
    runner = web.AppRunner(site_app)
    await runner.setup()
    site = web.TCPSite(runner, WEBHOOK_HOST, WEBHOOK_PORT)
    await site.start()
    log.info("MAX webhook server listening on %s:%s", WEBHOOK_HOST, WEBHOOK_PORT)

# ---------- Старт ----------

def main():
    db_init()
    app = Application.builder().token(TELEGRAM_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("leads", cmd_leads))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    log.info("✅ Бот запущен: Telegram + MAX webhook на :8080!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
