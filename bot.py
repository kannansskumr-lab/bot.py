#!/usr/bin/env python3
import os, re, json, asyncio, logging, tempfile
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

groq_client = Groq(api_key=GROQ_API_KEY)
notion      = NotionClient(auth=NOTION_TOKEN)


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


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 *Your AI Notes Bot is ready!*\n\n"
        "*Commands:*\n"
        "📝 /note `<text>` — Save a note\n"
        "✅ /todo `<tasks>` — Create a to-do list\n"
        "⏰ /remind `<time> <message>` — Save a reminder\n"
        "🔍 /research `<topic>` — Deep research\n"
        "📋 /notes — View recent notes\n\n"
        "*Or just send any text or voice message!*",
        parse_mode="Markdown",
    )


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
        await update.message.reply_text("Usage: `/remind tomorrow at 9am Call mom`", parse_mode="Markdown")
        return
    text = " ".join(context.args)
    url  = save_to_notion(f"Reminder: {text[:60]}", text, "Reminder")
    await update.message.reply_text(
        f"⏰ *Reminder saved to Notion!*\n\n💬 {text}\n\n_(Check Notion for your reminders)_",
        parse_mode="Markdown")


async def cmd_research(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/research your topic`", parse_mode="Markdown")
        return
    query  = " ".join(context.args)
    msg    = await update.message.reply_text(f"🔍 Researching *{query}*...", parse_mode="Markdown")
    result = ai_chat(
        system="You are an expert researcher. Give a thorough overview with key facts, data, perspectives and takeaways. Use markdown.",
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
    lines = "\n".join(f"{i}. {icons.get(n['type'],'📝')} [{n['title'][:50]}]({n['url']})" for i, n in enumerate(notes, 1))
    await msg.edit_text(f"📋 *Recent Notes:*\n\n{lines}", parse_mode="Markdown", disable_web_page_preview=True)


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
    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("help",     cmd_start))
    app.add_handler(CommandHandler("note",     cmd_note))
    app.add_handler(CommandHandler("todo",     cmd_todo))
    app.add_handler(CommandHandler("remind",   cmd_remind))
    app.add_handler(CommandHandler("research", cmd_research))
    app.add_handler(CommandHandler("notes",    cmd_notes))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    logger.info("🤖 Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
