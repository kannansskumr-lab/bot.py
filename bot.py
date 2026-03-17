#!/usr/bin/env python3
import os, re, json, asyncio, logging, tempfile, requests
from datetime import datetime, timedelta
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

from groq import Groq
from notion_client import Client as NotionClient

logging.basicConfig(format="%(asctime)s | %(levelname)s | %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

TELEGRAM_TOKEN     = os.getenv("TELEGRAM_BOT_TOKEN")
GROQ_API_KEY       = os.getenv("GROQ_API_KEY")
NOTION_TOKEN       = os.getenv("NOTION_TOKEN")
NOTION_DATABASE_ID = os.getenv("NOTION_DATABASE_ID")
NEWS_API_KEY       = os.getenv("NEWS_API_KEY")
WEATHER_API_KEY    = os.getenv("WEATHER_API_KEY")
USER_CITY          = os.getenv("USER_CITY", "Kochi")
USER_CHAT_ID       = os.getenv("USER_CHAT_ID", "")
MORNING_HOUR       = int(os.getenv("MORNING_HOUR", "7"))
MORNING_MINUTE     = int(os.getenv("MORNING_MINUTE", "0"))

groq_client = Groq(api_key=GROQ_API_KEY)
notion      = NotionClient(auth=NOTION_TOKEN)


# ═══════════════════════════════
# AI + NOTION HELPERS
# ═══════════════════════════════

def ai_chat(system, user_message):
    resp = groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user_message}],
        temperature=0.7, max_tokens=2048,
    )
    return resp.choices[0].message.content


def transcribe_voice(path):
    with open(path, "rb") as f:
        result = groq_client.audio.transcriptions.create(file=f, model="whisper-large-v3")
    return result.text


def save_to_notion(title, content, note_type, tags=None, summary=""):
    try:
        props = {
            "Name":    {"title":     [{"text": {"content": title[:100]}}]},
            "Content": {"rich_text": [{"text": {"content": content[:2000]}}]},
            "Type":    {"select":    {"name": note_type}},
            "Date":    {"date":      {"start": datetime.now().isoformat()}},
        }
        if summary: props["Summary"] = {"rich_text": [{"text": {"content": summary[:500]}}]}
        if tags:    props["Tags"]    = {"multi_select": [{"name": t} for t in tags[:5]]}
        page = notion.pages.create(parent={"database_id": NOTION_DATABASE_ID}, properties=props)
        return page["url"]
    except Exception as e:
        logger.error(f"Notion error: {e}")
        return None


def get_recent_notes(limit=7):
    try:
        resp = notion.databases.query(
            database_id=NOTION_DATABASE_ID,
            sorts=[{"property": "Date", "direction": "descending"}],
            page_size=limit,
        )
        notes = []
        for page in resp["results"]:
            p     = page["properties"]
            title = (p.get("Name", {}).get("title") or [{}])[0].get("text", {}).get("content", "Untitled")
            ntype = (p.get("Type", {}).get("select") or {}).get("name", "Note")
            notes.append({"title": title, "type": ntype, "url": page["url"]})
        return notes
    except Exception as e:
        logger.error(f"Notion fetch error: {e}")
        return []


def safe_json(raw):
    raw = raw.strip()
    if "```" in raw:
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else parts[0]
        if raw.startswith("json"): raw = raw[4:]
    try:    return json.loads(raw.strip())
    except: return {}


# ═══════════════════════════════
# NEWS HELPER
# ═══════════════════════════════

def fetch_news(query, country=None, page_size=10):
    try:
        if country:
            url = (f"https://newsapi.org/v2/top-headlines"
                   f"?country={country}&pageSize={page_size}&apiKey={NEWS_API_KEY}")
        else:
            url = (f"https://newsapi.org/v2/everything"
                   f"?q={query}&sortBy=publishedAt&language=en"
                   f"&pageSize={page_size}&apiKey={NEWS_API_KEY}")
        resp = requests.get(url, timeout=10)
        data = resp.json()
        articles = data.get("articles", [])
        return [
            f"{i+1}. *{a['title']}*\n   _{a.get('source',{}).get('name','')}_{' — ' + a['url'] if a.get('url') else ''}"
            for i, a in enumerate(articles[:10]) if a.get("title")
        ]
    except Exception as e:
        logger.error(f"News error: {e}")
        return ["❌ Could not fetch news right now."]


def fetch_weather(city):
    try:
        url  = (f"https://api.openweathermap.org/data/2.5/weather"
                f"?q={city}&appid={WEATHER_API_KEY}&units=metric")
        data = requests.get(url, timeout=10).json()
        name = data.get("name", city)
        temp = data["main"]["temp"]
        feel = data["main"]["feels_like"]
        desc = data["weather"][0]["description"].title()
        humi = data["main"]["humidity"]
        wind = data["wind"]["speed"]
        return (f"🌤️ *Weather in {name}*\n\n"
                f"🌡️ {temp}°C (feels like {feel}°C)\n"
                f"☁️ {desc}\n"
                f"💧 Humidity: {humi}%\n"
                f"💨 Wind: {wind} m/s")
    except Exception as e:
        logger.error(f"Weather error: {e}")
        return "❌ Could not fetch weather."


# ═══════════════════════════════
# MORNING BRIEFING
# ═══════════════════════════════

async def send_morning_briefing(context):
    chat_id = USER_CHAT_ID
    if not chat_id:
        logger.warning("USER_CHAT_ID not set — can't send morning briefing")
        return

    date_str = datetime.now().strftime("%A, %B %d %Y")
    await context.bot.send_message(chat_id=chat_id,
        text=f"🌅 *Good Morning! Daily Briefing*\n_{date_str}_", parse_mode="Markdown")

    # Weather
    weather = fetch_weather(USER_CITY)
    await context.bot.send_message(chat_id=chat_id, text=weather, parse_mode="Markdown")

    # World news
    world = fetch_news(query="world news", country=None, page_size=10)
    world_text = "🌍 *Top 10 World News:*\n\n" + "\n\n".join(world)
    await context.bot.send_message(chat_id=chat_id, text=world_text[:4000], parse_mode="Markdown", disable_web_page_preview=True)

    # India news
    india = fetch_news(query="India", country="in", page_size=10)
    india_text = "🇮🇳 *Top 10 India News:*\n\n" + "\n\n".join(india)
    await context.bot.send_message(chat_id=chat_id, text=india_text[:4000], parse_mode="Markdown", disable_web_page_preview=True)

    # Kerala news
    kerala = fetch_news(query="Kerala", page_size=10)
    kerala_text = "🌴 *Top 10 Kerala News:*\n\n" + "\n\n".join(kerala)
    await context.bot.send_message(chat_id=chat_id, text=kerala_text[:4000], parse_mode="Markdown", disable_web_page_preview=True)

    logger.info("Morning briefing sent!")


# ═══════════════════════════════
# NOTE PROCESSING
# ═══════════════════════════════

async def process_note(text):
    raw = ai_chat(
        system='Return ONLY valid JSON: {"title":"short title","summary":"2-3 sentences","content":"organized note","tags":["tag1"]}',
        user_message=text,
    )
    data = safe_json(raw)
    return {"title": data.get("title", text[:80]), "summary": data.get("summary", ""),
            "content": data.get("content", text), "tags": data.get("tags", [])}


async def process_todo(text):
    raw = ai_chat(
        system='Return ONLY valid JSON: {"title":"list title","tasks":["task1","task2"],"summary":"one line"}',
        user_message=text,
    )
    data  = safe_json(raw)
    tasks = data.get("tasks", [text])
    return {"title": data.get("title", "To-Do List"), "tasks": tasks,
            "content": "\n".join(tasks), "summary": data.get("summary", "")}


# ═══════════════════════════════
# COMMAND HANDLERS
# ═══════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 *Your Personal AI Intern is ready!*\n\n"
        "*📰 News & Weather:*\n"
        "/news — Full morning briefing now\n"
        "/weather — Today's weather\n"
        "/worldnews — Top 10 world news\n"
        "/indianews — Top 10 India news\n"
        "/keralanews — Top 10 Kerala news\n\n"
        "*📝 Notes:*\n"
        "/note `<text>` — Save a note\n"
        "/todo `<tasks>` — Create to-do list\n"
        "/remind `<message>` — Save a reminder\n"
        "/research `<topic>` — Deep research\n"
        "/notes — View recent notes\n\n"
        "*Or just send any text or voice message!*\n\n"
        "💡 _Morning briefing sent daily at "
        f"{MORNING_HOUR}:{MORNING_MINUTE:02d} AM_",
        parse_mode="Markdown",
    )


async def cmd_news(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("📰 Fetching your morning briefing...")
    date_str = datetime.now().strftime("%A, %B %d %Y")

    weather = fetch_weather(USER_CITY)
    await update.message.reply_text(weather, parse_mode="Markdown")

    world  = fetch_news(query="world news", page_size=10)
    await update.message.reply_text(
        "🌍 *Top 10 World News:*\n\n" + "\n\n".join(world),
        parse_mode="Markdown", disable_web_page_preview=True)

    india  = fetch_news(query="India", country="in", page_size=10)
    await update.message.reply_text(
        "🇮🇳 *Top 10 India News:*\n\n" + "\n\n".join(india),
        parse_mode="Markdown", disable_web_page_preview=True)

    kerala = fetch_news(query="Kerala", page_size=10)
    await update.message.reply_text(
        "🌴 *Top 10 Kerala News:*\n\n" + "\n\n".join(kerala),
        parse_mode="Markdown", disable_web_page_preview=True)

    await msg.delete()


async def cmd_weather(update: Update, context: ContextTypes.DEFAULT_TYPE):
    city = " ".join(context.args) if context.args else USER_CITY
    await update.message.reply_text(fetch_weather(city), parse_mode="Markdown")


async def cmd_worldnews(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("🌍 Fetching world news...")
    items = fetch_news(query="world breaking news", page_size=10)
    await msg.edit_text("🌍 *Top 10 World News:*\n\n" + "\n\n".join(items),
                        parse_mode="Markdown", disable_web_page_preview=True)


async def cmd_indianews(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("🇮🇳 Fetching India news...")
    items = fetch_news(query="India", country="in", page_size=10)
    await msg.edit_text("🇮🇳 *Top 10 India News:*\n\n" + "\n\n".join(items),
                        parse_mode="Markdown", disable_web_page_preview=True)


async def cmd_keralanews(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("🌴 Fetching Kerala news...")
    items = fetch_news(query="Kerala", page_size=10)
    await msg.edit_text("🌴 *Top 10 Kerala News:*\n\n" + "\n\n".join(items),
                        parse_mode="Markdown", disable_web_page_preview=True)


async def cmd_note(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/note Your note here`", parse_mode="Markdown")
        return
    msg  = await update.message.reply_text("⏳ Organizing...")
    note = await process_note(" ".join(context.args))
    url  = save_to_notion(note["title"], note["content"], "Note", note["tags"], note["summary"])
    resp = f"✅ *Note saved!*\n\n*{note['title']}*"
    if note["summary"]: resp += f"\n\n_{note['summary']}_"
    if note["tags"]:    resp += f"\n\n🏷️ {' '.join('#'+t for t in note['tags'])}"
    if url:             resp += f"\n\n[📎 View in Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def cmd_todo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/todo task1, task2, task3`", parse_mode="Markdown")
        return
    msg  = await update.message.reply_text("⏳ Building list...")
    todo = await process_todo(" ".join(context.args))
    url  = save_to_notion(todo["title"], todo["content"], "Todo", summary=todo["summary"])
    resp = f"✅ *{todo['title']}*\n\n" + "\n".join(f"☐ {t}" for t in todo["tasks"])
    if url: resp += f"\n\n[📎 Saved to Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def cmd_remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/remind Call mom tomorrow at 9am`", parse_mode="Markdown")
        return
    text = " ".join(context.args)
    url  = save_to_notion(f"Reminder: {text[:60]}", text, "Reminder")
    await update.message.reply_text(
        f"⏰ *Reminder saved!*\n\n💬 {text}",
        parse_mode="Markdown")


async def cmd_research(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/research your topic`", parse_mode="Markdown")
        return
    query  = " ".join(context.args)
    msg    = await update.message.reply_text(f"🔍 Researching *{query}*...", parse_mode="Markdown")
    result = ai_chat(
        system="You are an expert researcher. Give thorough overview with key facts, data, perspectives and takeaways. Use markdown.",
        user_message=f"Research in depth: {query}",
    )
    url  = save_to_notion(f"Research: {query[:70]}", result, "Research", tags=["research"])
    resp = f"🔍 *{query}*\n\n{result[:3500]}"
    if url: resp += f"\n\n[📎 Saved to Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def cmd_notes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("📋 Fetching notes...")
    notes = get_recent_notes(7)
    if not notes:
        await msg.edit_text("📭 No notes yet!")
        return
    icons = {"Note":"📝","Todo":"✅","Research":"🔍","Reminder":"⏰","Voice":"🎙️"}
    lines = "\n".join(f"{i}. {icons.get(n['type'],'📝')} [{n['title'][:50]}]({n['url']})"
                      for i, n in enumerate(notes, 1))
    await msg.edit_text(f"📋 *Recent Notes:*\n\n{lines}",
                        parse_mode="Markdown", disable_web_page_preview=True)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text    = update.message.text
    is_todo = any(kw in text.lower() for kw in ["todo:", "to do:", "tasks:", "checklist:"])
    msg     = await update.message.reply_text("⏳ Processing...")
    if is_todo:
        todo = await process_todo(text)
        url  = save_to_notion(todo["title"], todo["content"], "Todo", summary=todo["summary"])
        resp = f"✅ *{todo['title']}*\n\n" + "\n".join(f"☐ {t}" for t in todo["tasks"])
        if url: resp += f"\n\n[📎 Saved to Notion]({url})"
    else:
        note = await process_note(text)
        url  = save_to_notion(note["title"], note["content"], "Note", note["tags"], note["summary"])
        resp = f"✅ *Note saved!*\n\n*{note['title']}*"
        if note["summary"]: resp += f"\n\n_{note['summary']}_"
        if note["tags"]:    resp += f"\n\n🏷️ {' '.join('#'+t for t in note['tags'])}"
        if url:             resp += f"\n\n[📎 View in Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg        = await update.message.reply_text("🎙️ Transcribing...")
    voice_file = await context.bot.get_file(update.message.voice.file_id)
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp_path = tmp.name
    await voice_file.download_to_drive(tmp_path)
    try:
        transcript = transcribe_voice(tmp_path)
        await msg.edit_text(f"🎙️ *Transcribed:*\n_{transcript}_\n\n⏳ Saving...", parse_mode="Markdown")
        note = await process_note(transcript)
        url  = save_to_notion(note["title"], note["content"], "Voice", note["tags"], note["summary"])
        resp = f"🎙️ *Voice note saved!*\n\n*{note['title']}*"
        if note["summary"]: resp += f"\n\n_{note['summary']}_"
        if url:             resp += f"\n\n[📎 View in Notion]({url})"
        await msg.edit_text(resp, parse_mode="Markdown")
    except Exception as e:
        logger.error(f"Voice error: {e}")
        await msg.edit_text("❌ Couldn't process voice message. Try again.")
    finally:
        try: os.unlink(tmp_path)
        except: pass


# ═══════════════════════════════
# MAIN
# ═══════════════════════════════

if __name__ == "__main__":
    from telegram.ext import JobQueue
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    # Register handlers
    app.add_handler(CommandHandler("start",      cmd_start))
    app.add_handler(CommandHandler("help",       cmd_start))
    app.add_handler(CommandHandler("news",       cmd_news))
    app.add_handler(CommandHandler("weather",    cmd_weather))
    app.add_handler(CommandHandler("worldnews",  cmd_worldnews))
    app.add_handler(CommandHandler("indianews",  cmd_indianews))
    app.add_handler(CommandHandler("keralanews", cmd_keralanews))
    app.add_handler(CommandHandler("note",       cmd_note))
    app.add_handler(CommandHandler("todo",       cmd_todo))
    app.add_handler(CommandHandler("remind",     cmd_remind))
    app.add_handler(CommandHandler("research",   cmd_research))
    app.add_handler(CommandHandler("notes",      cmd_notes))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))

    # Schedule morning briefing using PTB built-in job queue
    if USER_CHAT_ID and NEWS_API_KEY and WEATHER_API_KEY:
        app.job_queue.run_daily(
            send_morning_briefing,
            time=datetime.now().replace(
                hour=MORNING_HOUR, minute=MORNING_MINUTE, second=0, microsecond=0
            ).timetz(),
        )
        logger.info(f"Morning briefing scheduled at {MORNING_HOUR}:{MORNING_MINUTE:02d}")

    logger.info("🤖 Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
