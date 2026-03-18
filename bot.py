#!/usr/bin/env python3
import os, json, asyncio, logging, tempfile
import urllib.request, urllib.parse
from datetime import datetime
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
USER_CITY          = os.getenv("USER_CITY", "Kollam")
USER_CHAT_ID       = os.getenv("USER_CHAT_ID", "")
MORNING_HOUR       = int(os.getenv("MORNING_HOUR", "7"))
MORNING_MINUTE     = int(os.getenv("MORNING_MINUTE", "0"))

groq_client = Groq(api_key=GROQ_API_KEY)
notion      = NotionClient(auth=NOTION_TOKEN)


def http_get(url):
    try:
        req  = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        logger.error(f"HTTP error: {e}")
        return {}


def fetch_news_headlines(category="general", country="us", page_size=10):
    url = (f"https://newsapi.org/v2/top-headlines"
           f"?country={country}&category={category}"
           f"&pageSize={page_size}&apiKey={NEWS_API_KEY}")
    data     = http_get(url)
    articles = data.get("articles", [])
    if not articles:
        return ["❌ No news found."]
    return [
        f"{i+1}. *{a['title']}*\n   _{a.get('source',{}).get('name','')}_"
        for i, a in enumerate(articles[:10]) if a.get("title")
    ]


def fetch_india_news():
    url = (f"https://newsapi.org/v2/top-headlines"
           f"?country=in&pageSize=10&apiKey={NEWS_API_KEY}")
    data     = http_get(url)
    articles = data.get("articles", [])
    if not articles:
        return ["❌ No India news found."]
    return [
        f"{i+1}. *{a['title']}*\n   _{a.get('source',{}).get('name','')}_"
        for i, a in enumerate(articles[:10]) if a.get("title")
    ]


def fetch_kerala_news():
    q   = urllib.parse.quote("Kerala")
    url = (f"https://newsapi.org/v2/top-headlines"
           f"?q={q}&country=in&pageSize=10&apiKey={NEWS_API_KEY}")
    data     = http_get(url)
    articles = data.get("articles", [])
    if not articles:
        # fallback
        url2     = f"https://newsapi.org/v2/everything?q={q}&language=en&sortBy=publishedAt&pageSize=10&apiKey={NEWS_API_KEY}"
        data     = http_get(url2)
        articles = data.get("articles", [])
    if not articles:
        return ["❌ No Kerala news found."]
    return [
        f"{i+1}. *{a['title']}*\n   _{a.get('source',{}).get('name','')}_"
        for i, a in enumerate(articles[:10]) if a.get("title")
    ]


def fetch_weather(city):
    url  = (f"https://api.weatherapi.com/v1/current.json"
            f"?key={WEATHER_API_KEY}&q={urllib.parse.quote(city)}&aqi=no")
    data = http_get(url)
    if not data or "current" not in data:
        return f"❌ Weather not found for *{city}*. Check WEATHER\\_API\\_KEY or city name."
    loc  = data["location"]
    cur  = data["current"]
    name = loc.get("name", city)
    reg  = loc.get("region", "")
    temp = cur["temp_c"]
    feel = cur["feelslike_c"]
    desc = cur["condition"]["text"]
    humi = cur["humidity"]
    wind = cur["wind_kph"]
    uv   = cur.get("uv", "-")
    return (f"🌤️ *Weather in {name}, {reg}*\n\n"
            f"🌡️ {temp}°C (feels like {feel}°C)\n"
            f"☁️ {desc}\n"
            f"💧 Humidity: {humi}%\n"
            f"💨 Wind: {wind} km/h\n"
            f"🔆 UV Index: {uv}")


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
        resp  = notion.databases.query(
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
        raw   = parts[1] if len(parts) > 1 else parts[0]
        if raw.startswith("json"): raw = raw[4:]
    try:    return json.loads(raw.strip())
    except: return {}


async def process_note(text):
    raw  = ai_chat(
        system='Return ONLY valid JSON: {"title":"short title","summary":"2-3 sentences","content":"organized note","tags":["tag1"]}',
        user_message=text,
    )
    data = safe_json(raw)
    return {"title": data.get("title", text[:80]), "summary": data.get("summary", ""),
            "content": data.get("content", text), "tags": data.get("tags", [])}


async def process_todo(text):
    raw   = ai_chat(
        system='Return ONLY valid JSON: {"title":"list title","tasks":["task1","task2"],"summary":"one line"}',
        user_message=text,
    )
    data  = safe_json(raw)
    tasks = data.get("tasks", [text])
    return {"title": data.get("title", "To-Do List"), "tasks": tasks,
            "content": "\n".join(tasks), "summary": data.get("summary", "")}


async def send_morning_briefing(context):
    if not USER_CHAT_ID: return
    date_str = datetime.now().strftime("%A, %B %d %Y")
    await context.bot.send_message(chat_id=USER_CHAT_ID,
        text=f"🌅 *Good Morning!*\n_{date_str}_", parse_mode="Markdown")
    await context.bot.send_message(chat_id=USER_CHAT_ID,
        text=fetch_weather(USER_CITY), parse_mode="Markdown")
    world = fetch_news_headlines(country="us")
    await context.bot.send_message(chat_id=USER_CHAT_ID,
        text="🌍 *Top 10 World News:*\n\n" + "\n\n".join(world),
        parse_mode="Markdown")
    india = fetch_india_news()
    await context.bot.send_message(chat_id=USER_CHAT_ID,
        text="🇮🇳 *Top 10 India News:*\n\n" + "\n\n".join(india),
        parse_mode="Markdown")
    kerala = fetch_kerala_news()
    await context.bot.send_message(chat_id=USER_CHAT_ID,
        text="🌴 *Top 10 Kerala News:*\n\n" + "\n\n".join(kerala),
        parse_mode="Markdown")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 *Personal AI Intern*\n\n"
        "*📰 News & Weather:*\n"
        "/news — Full morning briefing\n"
        "/weather — Today's weather\n"
        "/worldnews — Top 10 world news\n"
        "/indianews — Top 10 India news\n"
        "/keralanews — Top 10 Kerala news\n\n"
        "*📝 Notes:*\n"
        "/note `<text>` — Save a note\n"
        "/todo `<tasks>` — To-do list\n"
        "/remind `<message>` — Save reminder\n"
        "/research `<topic>` — Deep research\n"
        "/notes — View recent notes\n\n"
        "_Just send any text or voice message to save a note!_",
        parse_mode="Markdown")


async def cmd_news(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(fetch_weather(USER_CITY), parse_mode="Markdown")
    world = fetch_news_headlines(country="us")
    await update.message.reply_text("🌍 *Top 10 World News:*\n\n" + "\n\n".join(world), parse_mode="Markdown")
    india = fetch_india_news()
    await update.message.reply_text("🇮🇳 *Top 10 India News:*\n\n" + "\n\n".join(india), parse_mode="Markdown")
    kerala = fetch_kerala_news()
    await update.message.reply_text("🌴 *Top 10 Kerala News:*\n\n" + "\n\n".join(kerala), parse_mode="Markdown")


async def cmd_weather(update: Update, context: ContextTypes.DEFAULT_TYPE):
    city = " ".join(context.args) if context.args else USER_CITY
    await update.message.reply_text(fetch_weather(city), parse_mode="Markdown")


async def cmd_worldnews(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("🌍 Fetching...")
    items = fetch_news_headlines(country="us")
    await msg.edit_text("🌍 *Top 10 World News:*\n\n" + "\n\n".join(items), parse_mode="Markdown")


async def cmd_indianews(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("🇮🇳 Fetching...")
    items = fetch_india_news()
    await msg.edit_text("🇮🇳 *Top 10 India News:*\n\n" + "\n\n".join(items), parse_mode="Markdown")


async def cmd_keralanews(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("🌴 Fetching...")
    items = fetch_kerala_news()
    await msg.edit_text("🌴 *Top 10 Kerala News:*\n\n" + "\n\n".join(items), parse_mode="Markdown")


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
        await update.message.reply_text("Usage: `/todo task1, task2`", parse_mode="Markdown")
        return
    msg  = await update.message.reply_text("⏳ Building list...")
    todo = await process_todo(" ".join(context.args))
    url  = save_to_notion(todo["title"], todo["content"], "Todo", summary=todo["summary"])
    resp = f"✅ *{todo['title']}*\n\n" + "\n".join(f"☐ {t}" for t in todo["tasks"])
    if url: resp += f"\n\n[📎 Saved to Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def cmd_remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/remind Call mom tomorrow`", parse_mode="Markdown")
        return
    text = " ".join(context.args)
    save_to_notion(f"Reminder: {text[:60]}", text, "Reminder")
    await update.message.reply_text(f"⏰ *Reminder saved!*\n\n💬 {text}", parse_mode="Markdown")


async def cmd_research(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/research topic`", parse_mode="Markdown")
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
    msg   = await update.message.reply_text("📋 Fetching...")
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


if __name__ == "__main__":
    app = Application.builder().token(TELEGRAM_TOKEN).build()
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

    if USER_CHAT_ID:
        import datetime as dt
        app.job_queue.run_daily(
            send_morning_briefing,
            time=dt.time(hour=MORNING_HOUR, minute=MORNING_MINUTE, second=0),
        )

    logger.info("🤖 Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
