#!/usr/bin/env python3
"""
🤖 AI Notes Telegram Bot — Free Notis.ai Alternative
Powered by: Groq AI (Free) + Notion API + Telegram Bot API
"""

import os
import re
import json
import logging
import tempfile
from datetime import datetime, timedelta
from typing import Optional

from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    ContextTypes, filters
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger
from groq import Groq
from notion_client import Client as NotionClient

# ─────────────────────────────────────────────
# LOGGING
# ─────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# ENV VARS  (set in Railway / .env file)
# ─────────────────────────────────────────────
TELEGRAM_TOKEN      = os.getenv("TELEGRAM_BOT_TOKEN")
GROQ_API_KEY        = os.getenv("GROQ_API_KEY")
NOTION_TOKEN        = os.getenv("NOTION_TOKEN")
NOTION_DATABASE_ID  = os.getenv("NOTION_DATABASE_ID")

# ─────────────────────────────────────────────
# CLIENTS
# ─────────────────────────────────────────────
groq_client = Groq(api_key=GROQ_API_KEY)
notion      = NotionClient(auth=NOTION_TOKEN)
scheduler   = AsyncIOScheduler()


# ═══════════════════════════════════════════════════════════════
# HELPER UTILITIES
# ═══════════════════════════════════════════════════════════════

def ai_chat(system: str, user_message: str) -> str:
    """Call Groq LLaMA — completely free tier."""
    resp = groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {"role": "system",  "content": system},
            {"role": "user",    "content": user_message},
        ],
        temperature=0.7,
        max_tokens=2048,
    )
    return resp.choices[0].message.content


def transcribe_voice(path: str) -> str:
    """Transcribe audio with Groq Whisper — completely free."""
    with open(path, "rb") as f:
        result = groq_client.audio.transcriptions.create(
            file=f,
            model="whisper-large-v3",
        )
    return result.text


def save_to_notion(
    title: str,
    content: str,
    note_type: str,
    tags: list = None,
    summary: str = "",
) -> Optional[str]:
    """Create a new page in the Notion database."""
    try:
        props = {
            "Name":    {"title":     [{"text": {"content": title[:100]}}]},
            "Content": {"rich_text": [{"text": {"content": content[:2000]}}]},
            "Type":    {"select":    {"name": note_type}},
            "Date":    {"date":      {"start": datetime.now().isoformat()}},
        }
        if summary:
            props["Summary"] = {"rich_text": [{"text": {"content": summary[:500]}}]}
        if tags:
            props["Tags"] = {"multi_select": [{"name": t} for t in tags[:5]]}

        page = notion.pages.create(
            parent={"database_id": NOTION_DATABASE_ID},
            properties=props,
        )
        return page["url"]
    except Exception as e:
        logger.error(f"Notion save error: {e}")
        return None


def get_recent_notes(limit: int = 7) -> list:
    """Fetch most recent notes from Notion."""
    try:
        resp = notion.databases.query(
            database_id=NOTION_DATABASE_ID,
            sorts=[{"property": "Date", "direction": "descending"}],
            page_size=limit,
        )
        notes = []
        for page in resp["results"]:
            p = page["properties"]
            title = (p.get("Name", {}).get("title") or [{}])[0].get("text", {}).get("content", "Untitled")
            ntype = (p.get("Type", {}).get("select") or {}).get("name", "Note")
            notes.append({"title": title, "type": ntype, "url": page["url"]})
        return notes
    except Exception as e:
        logger.error(f"Notion fetch error: {e}")
        return []


def parse_time_string(time_str: str) -> Optional[datetime]:
    """Parse natural-language time → datetime."""
    now  = datetime.now()
    s    = time_str.lower().strip()

    # "in X minutes/hours/days"
    m = re.match(r"in (\d+)\s*(minute|minutes|hour|hours|day|days)", s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if "minute" in unit: return now + timedelta(minutes=n)
        if "hour"   in unit: return now + timedelta(hours=n)
        if "day"    in unit: return now + timedelta(days=n)

    # "tomorrow at HH:MM am/pm"
    m = re.match(r"tomorrow at (\d{1,2}):?(\d{2})?\s*(am|pm)?", s)
    if m:
        h, mn, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
        if ap == "pm" and h != 12: h += 12
        if ap == "am" and h == 12: h  = 0
        return (now + timedelta(days=1)).replace(hour=h, minute=mn, second=0, microsecond=0)

    # "at HH:MM am/pm"
    m = re.match(r"at (\d{1,2}):?(\d{2})?\s*(am|pm)?", s)
    if m:
        h, mn, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
        if ap == "pm" and h != 12: h += 12
        if ap == "am" and h == 12: h  = 0
        t = now.replace(hour=h, minute=mn, second=0, microsecond=0)
        if t <= now: t += timedelta(days=1)
        return t

    return None


def safe_json(raw: str) -> dict:
    """Strip markdown fences and parse JSON safely."""
    raw = raw.strip()
    if "```" in raw:
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else parts[0]
        if raw.startswith("json"):
            raw = raw[4:]
    try:
        return json.loads(raw.strip())
    except Exception:
        return {}


async def send_reminder(bot, chat_id: int, message: str):
    await bot.send_message(chat_id=chat_id, text=f"⏰ *Reminder!*\n\n{message}", parse_mode="Markdown")


# ═══════════════════════════════════════════════════════════════
# CORE: PROCESS & SAVE NOTE
# ═══════════════════════════════════════════════════════════════

async def process_note(text: str, note_type: str) -> dict:
    """Run AI on raw text → return structured note dict."""
    raw = ai_chat(
        system="""You are a smart note organizer. Analyze the input and return ONLY valid JSON:
{
  "title":   "concise title, max 80 chars",
  "summary": "2-3 sentence summary",
  "content": "well-formatted, organized version of the note",
  "tags":    ["tag1", "tag2"]
}""",
        user_message=text,
    )
    data = safe_json(raw)
    return {
        "title":   data.get("title",   text[:80]),
        "summary": data.get("summary", ""),
        "content": data.get("content", text),
        "tags":    data.get("tags",    []),
    }


async def process_todo(text: str) -> dict:
    """Run AI on raw text → return structured todo dict."""
    raw = ai_chat(
        system="""Convert the input into an organized to-do list. Return ONLY valid JSON:
{
  "title":   "to-do list title",
  "tasks":   ["task 1", "task 2", "task 3"],
  "summary": "one-line summary"
}""",
        user_message=text,
    )
    data = safe_json(raw)
    tasks = data.get("tasks", [text])
    return {
        "title":   data.get("title",   "To-Do List"),
        "tasks":   tasks,
        "content": "\n".join(tasks),
        "summary": data.get("summary", ""),
    }


# ═══════════════════════════════════════════════════════════════
# COMMAND HANDLERS
# ═══════════════════════════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 *Your AI Notes Bot is ready!*\n\n"
        "I'm your free Notis.ai alternative — powered by Groq AI + Notion.\n\n"
        "*Commands:*\n"
        "📝 /note `<text>` — Save a note\n"
        "✅ /todo `<tasks>` — Create a to-do list\n"
        "⏰ /remind `<time> <message>` — Set a reminder\n"
        "🔍 /research `<topic>` — Deep research\n"
        "📋 /notes — View recent notes\n\n"
        "*Or just send me:*\n"
        "• Any text → I'll organize & save it\n"
        "• A voice message 🎙️ → I'll transcribe & save it",
        parse_mode="Markdown",
    )


async def cmd_note(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/note Your note here`", parse_mode="Markdown")
        return
    text = " ".join(context.args)
    msg  = await update.message.reply_text("⏳ Organizing your note...")
    note = await process_note(text, "Note")
    url  = save_to_notion(note["title"], note["content"], "Note", note["tags"], note["summary"])
    resp = f"✅ *Note saved!*\n\n*{note['title']}*"
    if note["summary"]: resp += f"\n\n_{note['summary']}_"
    if note["tags"]:    resp += f"\n\n🏷️ {' '.join('#'+t for t in note['tags'])}"
    if url:             resp += f"\n\n[📎 View in Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def cmd_todo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: `/todo buy groceries, call dentist, finish report`",
            parse_mode="Markdown",
        )
        return
    text = " ".join(context.args)
    msg  = await update.message.reply_text("⏳ Building your to-do list...")
    todo = await process_todo(text)
    url  = save_to_notion(todo["title"], todo["content"], "Todo", summary=todo["summary"])
    task_lines = "\n".join(f"☐ {t}" for t in todo["tasks"])
    resp = f"✅ *{todo['title']}*\n\n{task_lines}"
    if url: resp += f"\n\n[📎 Saved to Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def cmd_remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text(
            "⏰ *Reminder examples:*\n"
            "`/remind in 30 minutes Call mom`\n"
            "`/remind in 2 hours Team standup`\n"
            "`/remind tomorrow at 9am Review report`\n"
            "`/remind at 3pm Doctor appointment`",
            parse_mode="Markdown",
        )
        return

    args = context.args
    # Determine time boundary
    if args[0].lower() == "in"       and len(args) >= 3: split = 3
    elif args[0].lower() == "tomorrow" and len(args) >= 3: split = 3
    elif args[0].lower() == "at"     and len(args) >= 2: split = 2
    else: split = 2

    time_str = " ".join(args[:split])
    reminder = " ".join(args[split:])

    if not reminder:
        await update.message.reply_text("Please add a reminder message after the time.")
        return

    run_at = parse_time_string(time_str)
    if not run_at:
        await update.message.reply_text(
            "❌ Couldn't understand the time.\nTry: `in 30 minutes`, `at 3pm`, `tomorrow at 9am`",
            parse_mode="Markdown",
        )
        return

    chat_id = update.effective_chat.id
    scheduler.add_job(
        send_reminder,
        trigger=DateTrigger(run_date=run_at),
        args=[context.bot, chat_id, reminder],
        id=f"r_{chat_id}_{datetime.now().timestamp()}",
    )
    save_to_notion(
        f"Reminder: {reminder[:60]}",
        reminder,
        "Reminder",
        summary=f"Scheduled for {run_at.strftime('%Y-%m-%d %H:%M')}",
    )
    await update.message.reply_text(
        f"⏰ *Reminder set!*\n\n📅 {run_at.strftime('%B %d at %I:%M %p')}\n💬 {reminder}",
        parse_mode="Markdown",
    )


async def cmd_research(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: `/research quantum computing`", parse_mode="Markdown")
        return
    query = " ".join(context.args)
    msg   = await update.message.reply_text(f"🔍 Researching *{query}*...", parse_mode="Markdown")
    result = ai_chat(
        system="""You are an expert research assistant. For the given topic provide:
1. Overview & key facts
2. Important data points / statistics
3. Different perspectives
4. Practical takeaways

Use markdown-friendly formatting with bold headers and bullet points.""",
        user_message=f"Research this topic in depth: {query}",
    )
    url   = save_to_notion(f"Research: {query[:70]}", result, "Research", tags=["research"], summary=f"Research: {query}")
    disp  = result[:3500] + ("…" if len(result) > 3500 else "")
    resp  = f"🔍 *Research: {query}*\n\n{disp}"
    if url: resp += f"\n\n[📎 Saved to Notion]({url})"
    await msg.edit_text(resp, parse_mode="Markdown")


async def cmd_notes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg   = await update.message.reply_text("📋 Fetching your notes...")
    notes = get_recent_notes(7)
    if not notes:
        await msg.edit_text("📭 No notes yet! Send me a message or voice note to get started.")
        return
    icons = {"Note":"📝","Todo":"✅","Research":"🔍","Reminder":"⏰","Voice":"🎙️"}
    lines = "\n".join(
        f"{i}. {icons.get(n['type'],'📝')} [{n['title'][:50]}]({n['url']})"
        for i, n in enumerate(notes, 1)
    )
    await msg.edit_text(f"📋 *Recent Notes:*\n\n{lines}", parse_mode="Markdown", disable_web_page_preview=True)


# ═══════════════════════════════════════════════════════════════
# MESSAGE HANDLERS
# ═══════════════════════════════════════════════════════════════

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Route plain text to note or todo flow."""
    text = update.message.text
    is_todo = any(kw in text.lower() for kw in ["todo:", "to do:", "tasks:", "checklist:", "- [ ]"])
    msg = await update.message.reply_text("⏳ Processing...")

    if is_todo:
        todo = await process_todo(text)
        url  = save_to_notion(todo["title"], todo["content"], "Todo", summary=todo["summary"])
        task_lines = "\n".join(f"☐ {t}" for t in todo["tasks"])
        resp = f"✅ *{todo['title']}*\n\n{task_lines}"
        if url: resp += f"\n\n[📎 Saved to Notion]({url})"
    else:
        note = await process_note(text, "Note")
        url  = save_to_notion(note["title"], note["content"], "Note", note["tags"], note["summary"])
        resp = f"✅ *Note saved!*\n\n*{note['title']}*"
        if note["summary"]: resp += f"\n\n_{note['summary']}_"
        if note["tags"]:    resp += f"\n\n🏷️ {' '.join('#'+t for t in note['tags'])}"
        if url:             resp += f"\n\n[📎 View in Notion]({url})"

    await msg.edit_text(resp, parse_mode="Markdown")


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Download voice → transcribe → process → save."""
    msg = await update.message.reply_text("🎙️ Transcribing your voice message...")

    voice_file = await context.bot.get_file(update.message.voice.file_id)
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp_path = tmp.name
    await voice_file.download_to_drive(tmp_path)

    try:
        transcript = transcribe_voice(tmp_path)
        await msg.edit_text(
            f"🎙️ *Transcribed:*\n_{transcript}_\n\n⏳ Organizing...",
            parse_mode="Markdown",
        )
        note = await process_note(transcript, "Voice")
        url  = save_to_notion(note["title"], note["content"], "Voice", note["tags"], note["summary"])
        resp = f"🎙️ *Voice note saved!*\n\n*{note['title']}*"
        if note["summary"]: resp += f"\n\n_{note['summary']}_"
        if note["tags"]:    resp += f"\n\n🏷️ {' '.join('#'+t for t in note['tags'])}"
        if url:             resp += f"\n\n[📎 View in Notion]({url})"
        await msg.edit_text(resp, parse_mode="Markdown")
    except Exception as e:
        logger.error(f"Voice handler error: {e}")
        await msg.edit_text("❌ Couldn't process the voice message. Please try again.")
    finally:
        try: os.unlink(tmp_path)
        except: pass


# ═══════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════

def main():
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

    scheduler.start()
    logger.info("🤖 Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
