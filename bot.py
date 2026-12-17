import os
import re
import json
import base64
import logging
import asyncio
from string import Template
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
PUBLIC_BASE = os.environ.get("PUBLIC_BASE", "https://24salonbot.ru.net")
BOT_TG_LINK = os.environ.get("BOT_TG_LINK", "https://t.me/my_salon_test_igor_bot")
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

DEFAULT_CONFIG = {
    "phone": "", "address": "[город, улица, дом — заменить]",
    "hours": "Ежедневно 10:00–20:00", "hero": "/demo/img/hero.jpg", "accent": "#e0218a",
    "services": [["Женская стрижка", "60 мин · консультация и укладка", "1500 ₽"],
                 ["Мужская стрижка", "45 мин · машинка / ножницы", "1000 ₽"],
                 ["Окрашивание", "от 120 мин · сложные техники", "от 3500 ₽"],
                 ["Маникюр", "60 мин · гель-лак", "1200 ₽"],
                 ["Педикюр", "90 мин · аппаратный", "1800 ₽"],
                 ["Укладка", "40 мин · вечерние образы", "900 ₽"]],
    "masters": [["Анна", "Стилист-колорист · 8 лет", "/demo/img/m1.jpg"],
                ["Мария", "Маникюр и педикюр · 6 лет", "/demo/img/m2.jpg"],
                ["Елена", "Брови и lash · 5 лет", "/demo/img/m3.jpg"]],
    "works": [["/demo/img/w1.jpg", "Скульптурный пучок", "вечерний образ"],
              ["/demo/img/w2.jpg", "Голливудская волна", "укладка"],
              ["/demo/img/w3.jpg", "Геометрическое каре", "стрижка"],
              ["/demo/img/w4.jpg", "Балаяж", "окрашивание"],
              ["/demo/img/w5.jpg", "Розовый melt", "креативный цвет"],
              ["/demo/img/w6.jpg", "Коса-корона", "плетение"],
              ["/demo/img/w7.jpg", "Хром-маникюр", "nail-арт"],
              ["/demo/img/w8.jpg", "Lash-макро", "ресницы"]],
    "reviews": [["Записалась через бота за минуту, напомнили за сутки — очень удобно.", "Ольга · клиент 2 года"],
                ["Окно освободилось — бот сам предложил его мне. Сервис уровня.", "Ирина · клиент 1 год"],
                ["Цены как на сайте, без сюрпризов на кассе. Доверяю.", "Марина · клиент 3 года"]],
}

SITE_TEMPLATE = Template("""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" type="image/svg+xml" href="/demo/img/icon.svg">
<title>${name} — салон красоты · запись онлайн</title>
<link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:wght@500;600;700&family=Marck+Script&family=Manrope:wght@400;500;700&display=swap" rel="stylesheet">
<style>
:root{--bg:#0a0a0c;--panel:#141419;--acc:${accent};--ink:#f4f2f3;--mut:#a09aa2;--glow:0 0 24px ${accent}59}
*{box-sizing:border-box;margin:0;padding:0}html{scroll-behavior:smooth}
body{font-family:Manrope,system-ui,sans-serif;background:var(--bg);color:var(--ink);line-height:1.65;overflow-x:hidden}
.wrap{max-width:1100px;margin:0 auto;padding:0 22px}
h1,h2,h3{font-family:'Cormorant Garamond',Georgia,serif;font-weight:600}
.script{font-family:'Marck Script',cursive;color:var(--acc);text-shadow:0 0 18px ${accent}73}
nav{position:sticky;top:0;z-index:50;backdrop-filter:blur(12px);background:#0a0a0ccc;border-bottom:1px solid #ffffff10}
nav .wrap{display:flex;justify-content:space-between;align-items:center;padding:14px 22px}
.logo{font-family:'Marck Script',cursive;font-size:26px;color:var(--acc)}
nav a.nl{color:var(--mut);text-decoration:none;margin-left:18px;font-size:14px;transition:color .25s}
nav a.nl:hover{color:var(--ink)}
.hero{position:relative;min-height:82vh;display:flex;align-items:center;overflow:hidden}
.hero-bg{position:absolute;inset:-6%;background:url('${hero}') center/cover no-repeat,radial-gradient(60% 80% at 70% 30%,#3a1226 0%,#0a0a0c 70%);animation:kb 26s ease-in-out infinite alternate}
@keyframes kb{from{transform:scale(1)}to{transform:scale(1.12) translate(-2%,-3%)}}
.hero-shade{position:absolute;inset:0;background:linear-gradient(90deg,#0a0a0cf2 0%,#0a0a0cb8 45%,#0a0a0c33 100%),linear-gradient(0deg,#0a0a0c 0%,transparent 30%)}
.hero .wrap{position:relative;z-index:2;padding:60px 22px}
.hero h1{font-size:52px;line-height:1.1;margin:10px 0 16px}
.hero .script{font-size:38px;display:block}
.hero p{color:var(--mut);max-width:520px;font-size:17px;margin-bottom:26px}
.btn{position:relative;display:inline-block;overflow:hidden;background:linear-gradient(135deg,var(--acc),#5a1236);color:#fff;border:0;border-radius:999px;padding:15px 34px;font-size:15px;font-weight:600;cursor:pointer;text-decoration:none;transition:transform .25s,box-shadow .25s}
.btn:hover{transform:translateY(-3px);box-shadow:var(--glow)}
.btn.ghost{background:transparent;border:1px solid var(--acc);color:var(--acc);margin-left:12px}
section{padding:56px 0;border-top:1px solid #ffffff0c}
.kicker{color:var(--acc);letter-spacing:.22em;font-size:12px;text-transform:uppercase;margin-bottom:10px}
h2{font-size:36px;margin-bottom:14px}
.sub{color:var(--mut);max-width:640px;margin-bottom:24px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:16px}
.card{background:linear-gradient(160deg,var(--panel),#101014);border:1px solid #ffffff12;border-radius:18px;padding:22px;transition:transform .3s,border-color .3s,box-shadow .3s}
.card:hover{transform:translateY(-7px);border-color:${accent}66;box-shadow:var(--glow)}
.card h3{font-size:21px;margin:8px 0 6px}.card p{color:var(--mut);font-size:14px}
.price{color:var(--acc);font-weight:700;font-size:17px}
.master{text-align:center}.master .ph{position:relative;height:280px;border-radius:14px;overflow:hidden;margin-bottom:14px;background:radial-gradient(70% 70% at 50% 30%,#3a1226,#141419)}
.master .ph .ava{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-family:'Cormorant Garamond',serif;font-size:64px;color:${accent}88}
.master img{position:relative;z-index:1;width:100%;height:100%;object-fit:cover;transition:transform .5s}
.master:hover img{transform:scale(1.07)}
.ring-stage{position:relative;height:430px;perspective:2500px;margin:10px auto 0;max-width:900px;cursor:grab;touch-action:pan-y}
.ring-tilt{position:absolute;inset:0;transform:rotateX(-5deg);transform-style:preserve-3d}
.ring{position:absolute;left:50%;top:50%;width:0;height:0;transform-style:preserve-3d}
.rc{position:absolute;left:-110px;top:-150px;width:220px;height:300px;border-radius:12px;overflow:hidden;background:radial-gradient(70% 70% at 50% 30%,#3a1226,#141419);border:1px solid #ffffff18;backface-visibility:hidden}
.rc img{position:relative;z-index:1;width:100%;height:100%;object-fit:cover}
.rc .fb{position:absolute;inset:0;z-index:0;display:flex;align-items:center;justify-content:center;font-size:40px;color:${accent}77}
.rc figcaption{position:absolute;left:0;right:0;bottom:0;padding:10px 12px;font-size:13px;background:linear-gradient(0deg,#0a0a0ce6,transparent)}
.ring-glow{position:absolute;left:50%;top:55%;width:520px;height:180px;transform:translate(-50%,-50%);background:radial-gradient(50% 50% at 50% 50%,${accent}2e,transparent 70%);filter:blur(10px)}
.cap{text-align:center;margin-top:8px;color:var(--mut);font-size:14px}
.cap b{color:var(--ink);font-family:'Cormorant Garamond',serif;font-size:20px;display:block}
.review q{quotes:'❝' '❞';font-family:'Cormorant Garamond',serif;font-size:18px}
.review .who{color:var(--mut);font-size:13px;margin-top:10px}
.contact{display:grid;grid-template-columns:1fr 1fr;gap:26px;align-items:start}
.info p{color:var(--mut);margin:8px 0}
iframe.form{width:100%;height:620px;border:0;border-radius:18px;box-shadow:var(--glow)}
footer{border-top:1px solid #ffffff10;padding:26px 0;color:var(--mut);font-size:13px;text-align:center}
footer .powered{display:inline-flex;align-items:center;gap:8px;margin-top:10px;color:var(--mut);text-decoration:none}
footer .powered:hover{color:var(--ink)}
footer .powered img{width:22px;height:22px}
.reveal{opacity:0;transform:translateY(26px);transition:opacity .7s,transform .7s}.reveal.in{opacity:1;transform:none}
@media(max-width:860px){.hero h1{font-size:36px}.contact{grid-template-columns:1fr}.ring-stage{height:330px;transform:scale(.72);transform-origin:top center}}
</style></head><body>
<nav><div class="wrap"><div class="logo">${name}</div>
<div><a class="nl" href="#services">Услуги</a><a class="nl" href="#works">Работы</a><a class="nl" href="#masters">Мастера</a><a class="nl" href="#contact">Запись</a></div></div></nav>
<header class="hero"><div class="hero-bg"></div><div class="hero-shade"></div>
<div class="wrap"><span class="script">красота, которой доверяют</span>
<h1>Салон «${name}»<br>оригинальные стрижки и уход</h1>
<p>${hours}. Онлайн-запись за 30 секунд: администратор-бот подберёт окно, подтвердит визит и напомнит о нём.</p>
<a class="btn" href="#contact">Записаться онлайн</a><a class="btn ghost" href="#works">Смотреть работы</a></div></header>
<section id="services"><div class="wrap reveal"><div class="kicker">❖ услуги</div><h2>Услуги и цены</h2><div class="grid">${services}</div></div></section>
<section id="works"><div class="wrap reveal"><div class="kicker">✧ портфолио</div><h2>Примеры работ</h2>
<p class="sub">Кольцо работ: тяните мышью или пальцем, крутите колесом, кликните карточку — она повернётся лицом.</p>
<div class="ring-stage" id="stage"><div class="ring-glow"></div><div class="ring-tilt"><div class="ring" id="ring"></div></div></div>
<div class="cap"><b id="capT"></b><span id="capS"></span></div></div></section>
<section id="masters"><div class="wrap reveal"><div class="kicker">◆ команда</div><h2>Наши мастера</h2><div class="grid">${masters}</div></div></section>
<section id="reviews"><div class="wrap reveal"><div class="kicker">✦ отзывы</div><h2>Говорят клиенты</h2><div class="grid">${reviews}</div></div></section>
<section id="contact"><div class="wrap reveal"><div class="kicker">➤ запись</div><h2>Контакты и запись</h2>
<div class="contact"><div class="info"><p>📍 ${address}</p><p>🕒 ${hours}</p><p>${phone_line}</p>
<p style="font-size:13px;margin-top:14px">Отмена — не позднее чем за 2 часа. Опоздание более 15 минут может сократить время услуги.</p></div>
<iframe class="form" src="/demo/form.html" title="Онлайн-запись"></iframe></div></div></section>
<footer>Салон «${name}» · © 2026<br><a class="powered" href="https://zefirot75-art.github.io/-/"><img src="/demo/img/icon.svg" alt="">Онлайн-запись работает на «Мой Салон Бот»</a></footer>
<script src="/demo/widget.js" defer></script>
<script>
const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting){e.target.classList.add('in');io.unobserve(e.target)}}),{threshold:.12});
document.querySelectorAll('.reveal').forEach(el=>io.observe(el));
const WORKS=${works_json};
const N=WORKS.length,STEP=360/N,R=300,ring=document.getElementById('ring'),stage=document.getElementById('stage');
WORKS.forEach((w,i)=>{const f=document.createElement('figure');f.className='rc';f.style.transform=`rotateY(${i*STEP}deg) translateZ(${R}px)`;
f.innerHTML=`<div class="fb">✦</div><img src="${w[0]}" alt="${w[1]}" onerror="this.style.display='none'"><figcaption>${w[1]}</figcaption>`;
f.addEventListener('click',()=>{snap=-i*STEP});ring.appendChild(f)});
const cards=[...ring.children];let ang=0,vel=14,drag=false,lx=0,snap=null,hover=false,last=performance.now();
stage.addEventListener('pointerenter',()=>hover=true);stage.addEventListener('pointerleave',()=>hover=false);
stage.addEventListener('pointerdown',e=>{drag=true;lx=e.clientX;snap=null;stage.setPointerCapture(e.pointerId)});
stage.addEventListener('pointermove',e=>{if(!drag)return;const dx=e.clientX-lx;lx=e.clientX;ang+=dx*.3;vel=dx*.3*60});
stage.addEventListener('pointerup',()=>drag=false);
stage.addEventListener('wheel',e=>{e.preventDefault();ang+=e.deltaY*.06;snap=null},{passive:false});
function tick(now){const dt=Math.min(.05,(now-last)/1000);last=now;
if(!drag){if(snap!==null){const d=snap-ang;ang+=d*Math.min(1,dt*6);vel=0;if(Math.abs(d)<.2){ang=snap;snap=null}}
else if(hover){vel*=.9}else{vel=vel*.95+14*.05}ang+=vel*dt}
ring.style.transform=`rotateY(${ang}deg)`;
cards.forEach((c,i)=>{const depth=Math.cos((i*STEP+ang)*Math.PI/180);c.style.opacity=(.35+.65*(depth+1)/2).toFixed(2);c.style.zIndex=Math.round(depth*100)+100});
const front=((Math.round(-ang/STEP)%N)+N)%N;
document.getElementById('capT').textContent=WORKS[front][1];document.getElementById('capS').textContent=WORKS[front][2]+' · '+(front+1)+' / '+N;
requestAnimationFrame(tick)}
requestAnimationFrame(tick);
</script></body></html>""")

def db_conn():
    return psycopg2.connect(DATABASE_URL)

def db_init():
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS leads (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                source TEXT, client_name TEXT, phone TEXT, service TEXT, desired_time TEXT, summary TEXT)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS salons (id SERIAL PRIMARY KEY, name TEXT, address TEXT,
                dikidi_link TEXT, hours TEXT, knowledge TEXT DEFAULT '', trial_ends_at TIMESTAMPTZ, paid_until TIMESTAMPTZ,
                phone TEXT DEFAULT '', tg TEXT DEFAULT '@Zefirot')""")
            cur.execute("""CREATE TABLE IF NOT EXISTS bookings (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                salon_id INT DEFAULT 1, channel TEXT, chat_id TEXT, phone TEXT, client_name TEXT, service TEXT,
                slot_at TIMESTAMPTZ, status TEXT DEFAULT 'booked', reminded_24h BOOLEAN DEFAULT FALSE, reminded_2h BOOLEAN DEFAULT FALSE)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS waitlist (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                salon_id INT DEFAULT 1, channel TEXT, chat_id TEXT, phone TEXT, service TEXT, desired_day DATE, part TEXT, notified BOOLEAN DEFAULT FALSE)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS payments (id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(),
                yk_id TEXT UNIQUE, status TEXT, days INT)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS sites (id SERIAL PRIMARY KEY, slug TEXT UNIQUE, name TEXT,
                config TEXT, custom_html TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT now())""")
            for t, cols in (("salons", ("knowledge TEXT DEFAULT ''", "trial_ends_at TIMESTAMPTZ", "paid_until TIMESTAMPTZ",
                                       "phone TEXT DEFAULT ''", "tg TEXT DEFAULT '@Zefirot'")),
                            ("leads", ("source TEXT", "client_name TEXT", "phone TEXT", "service TEXT", "desired_time TEXT", "summary TEXT"))):
                for c in cols:
                    cur.execute(f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS {c}")
            cur.execute("INSERT INTO salons (name, trial_ends_at) SELECT %s, now() + interval '7 days' WHERE NOT EXISTS (SELECT 1 FROM salons)", (SALON_NAME,))
            cur.execute("INSERT INTO sites (slug, name, config) SELECT 'moya-krasota', %s, %s WHERE NOT EXISTS (SELECT 1 FROM sites WHERE slug='moya-krasota')",
                        (SALON_NAME, json.dumps(DEFAULT_CONFIG, ensure_ascii=False)))
        conn.commit()
    log.info("База готова: leads/salons/bookings/waitlist/payments/sites")

def salon_state():
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT knowledge, trial_ends_at, paid_until FROM salons WHERE id=1")
            return cur.fetchone()

def contacts_state():
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT phone, tg FROM salons WHERE id=1")
            return cur.fetchone() or ("", "@Zefirot")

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
    if not trial_active() and str(chat_id) != str(OWNER_CHAT_ID):
        return ("Салон сейчас не принимает онлайн-записи через бота 🙏 Позвоните администратору или напишите ему в чат — он подберёт время вручную."), False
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
                                    "«отменить запись»; «лист ожидания».\nАдминистратору: /day сегодня|завтра|14.12; /book +7… 14.12 15:00 услуга; "
                                    "/cancel №; /leads; /bookings; /status; /site; /contacts +7… [@ник]; /paid N — продлить подписку.")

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
    if not m: return await update.message.reply_text("Формат: /book +79001234567 14.12 15:00 стрижка")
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
    digits = re.sub(r"\D", "", (ctx.args or [""])[0])
    if not digits: return await update.message.reply_text("Формат: /cancel 2 или /cancel №2")
    slot = cancel_booking(int(digits))
    if not slot: return await update.message.reply_text("Запись не найдена или уже отменена.")
    asyncio.create_task(offer_freed_slot(slot))
    await update.message.reply_text(f"❌ Запись №{digits} отменена, окно {slot:%d.%m %H:%M} освобождено и предложено листу ожидания.")

async def cmd_site(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT slug, name FROM sites ORDER BY id")
            rows = cur.fetchall()
    if not rows: return await update.message.reply_text("Сайтов пока нет.")
    await update.message.reply_text("🌐 Сайты салонов:\n" + "\n".join(f"{r[1]}: {PUBLIC_BASE}/s/{r[0]}" for r in rows))

async def cmd_contacts(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != OWNER_CHAT_ID: return await update.message.reply_text("Это служебная команда 🙂")
    args = ctx.args or []
    if not args:
        ph, tg = contacts_state()
        return await update.message.reply_text(f"Текущие контакты сайта:\nТелефон: {ph or 'не задан'}\nTelegram: {tg}\nЗадать: /contacts +79001234567 @ник")
    m = PHONE_RE.search(" ".join(args))
    if not m: return await update.message.reply_text("Формат: /contacts +79001234567 @ник")
    phone = m.group(0).strip()
    tg = next((a for a in args if a.startswith("@")), None)
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            if tg:
                cur.execute("UPDATE salons SET phone=%s, tg=%s WHERE id=1", (phone, tg))
            else:
                cur.execute("UPDATE salons SET phone=%s WHERE id=1", (phone,))
        conn.commit()
    await update.message.reply_text(f"✅ Контакты обновлены: {phone}" + (f", {tg}" if tg else "") + ". Сайт подтянет их сам.")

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
                                "confirmation": {"type": "redirect", "return_url": f"{PUBLIC_BASE}/demo/"},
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

async def contacts_json(request):
    ph, tg = contacts_state()
    return web.json_response({"phone": ph, "tg": tg, "brand": "Мой Салон Бот",
                              "demo": f"{PUBLIC_BASE}/demo/", "bot_tg": BOT_TG_LINK,
                              "max_hint": "бот «Моя Красота» в поиске MAX"},
                             headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})

async def site_page(request):
    slug = request.match_info["slug"]
    with closing(db_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, config, custom_html FROM sites WHERE slug=%s", (slug,))
            row = cur.fetchone()
    if not row:
        return web.Response(text="Сайт не найден", status=404, content_type="text/html")
    name, cfg_raw, custom = row
    if custom:
        return web.Response(text=custom, content_type="text/html")
    cfg = dict(DEFAULT_CONFIG)
    try:
        cfg.update(json.loads(cfg_raw or "{}"))
    except Exception:
        pass
    services = "".join(f'<div class="card"><h3>{s[0]}</h3><p>{s[1]}</p><span class="price">{s[2]}</span></div>' for s in cfg["services"])
    masters = "".join(f'<div class="card master"><div class="ph"><div class="ava">{m[0][0]}</div><img src="{m[2]}" alt="{m[0]}" onerror="this.style.display=\'none\'"></div><h3>{m[0]}</h3><p>{m[1]}</p></div>' for m in cfg["masters"])
    reviews = "".join(f'<div class="card review"><q>{r[0]}</q><div class="who">{r[1]}</div></div>' for r in cfg["reviews"])
    phone = cfg.get("phone") or ""
    phone_line = (f'📞 <a href="tel:{re.sub(r"\D", "", phone)}" style="color:var(--acc)">{phone}</a>'
                  if len(re.sub(r"\D", "", phone)) >= 11 else "📞 Телефон салона — у администратора в боте")
    html = SITE_TEMPLATE.safe_substitute(name=name, accent=cfg["accent"], hero=cfg["hero"], hours=cfg["hours"],
                                         address=cfg["address"], phone_line=phone_line,
                                         services=services, masters=masters, reviews=reviews,
                                         works_json=json.dumps(cfg["works"], ensure_ascii=False))
    return web.Response(text=html, content_type="text/html")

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
    site_app.router.add_get("/contacts.json", contacts_json)
    site_app.router.add_get("/s/{slug}", site_page)
    runner = web.AppRunner(site_app)
    await runner.setup()
    site = web.TCPSite(runner, WEBHOOK_HOST, WEBHOOK_PORT)
    await site.start()
    asyncio.create_task(scheduler())
    log.info("Веб-сервер: /max/webhook + /site/lead + /pay/webhook + /contacts.json + /s/{slug} на %s:%s", WEBHOOK_HOST, WEBHOOK_PORT)

def main():
    db_init()
    app = Application.builder().token(TELEGRAM_TOKEN).post_init(post_init).build()
    for cmd, fn in (("start", cmd_start), ("help", cmd_help), ("leads", cmd_leads), ("bookings", cmd_bookings),
                    ("day", cmd_day), ("book", cmd_book), ("cancel", cmd_cancel), ("site", cmd_site),
                    ("contacts", cmd_contacts), ("status", cmd_status), ("paid", cmd_paid), ("invoice", cmd_invoice)):
        app.add_handler(CommandHandler(cmd, fn))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    log.info("✅ Бот v11 запущен: owner не блокируется гейтом, клиент видит человеческое сообщение при истёкшем демо")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
