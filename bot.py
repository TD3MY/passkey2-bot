import asyncio
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = 5497607248

CODE = "2KfYqtitp9iv24zZhyBURFhNWQ=="
PROMPT = "Enter the passkey number"

BACKUP_EVERY = timedelta(hours=24)  # فاصله فایل روزانه

# حافظه ربات
users = {}  # {"user_id": {"name":..., "username":..., "joined":...}}
state = {"last_msg_id": None, "saved_at": None}
backup_lock = asyncio.Lock()


def now_utc():
    return datetime.now(timezone.utc)


# ---------- ذخیره و بارگذاری (حافظه = پیام پین‌شده در چت ادمین) ----------

async def load_pinned(bot):
    """فایل پین‌شده را می‌خواند و کاربرها را با حافظه فعلی ترکیب می‌کند."""
    async with backup_lock:
        chat = await bot.get_chat(ADMIN_ID)
        msg = chat.pinned_message
        if not msg or not msg.document:
            return
        if msg.message_id == state["last_msg_id"]:
            return  # قبلاً همین را خوانده‌ایم
        tg_file = await bot.get_file(msg.document.file_id)
        raw = await tg_file.download_as_bytearray()
        data = json.loads(bytes(raw).decode("utf-8"))
        for uid, info in data.get("users", {}).items():
            users.setdefault(uid, info)
        state["last_msg_id"] = msg.message_id
        saved = data.get("saved_at")
        if saved:
            t = datetime.fromisoformat(saved)
            if state["saved_at"] is None or t > state["saved_at"]:
                state["saved_at"] = t
        print(f"Loaded backup: {len(users)} users")


async def send_backup(bot, reason):
    """فایل جدید را می‌فرستد، پین می‌کند و فایل قبلی را پاک می‌کند."""
    async with backup_lock:
        ts = now_utc()
        raw = json.dumps(
            {"saved_at": ts.isoformat(), "users": users},
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        old_id = state["last_msg_id"]

        msg = await bot.send_document(
            chat_id=ADMIN_ID,
            document=raw,
            filename="users.json",
            caption=f"Backup ({reason}) - {len(users)} users",
        )
        state["last_msg_id"] = msg.message_id
        state["saved_at"] = ts

        try:
            await bot.pin_chat_message(
                chat_id=ADMIN_ID, message_id=msg.message_id, disable_notification=True
            )
        except Exception as e:
            print("pin failed:", e)

        if old_id and old_id != msg.message_id:
            try:
                await bot.delete_message(chat_id=ADMIN_ID, message_id=old_id)
            except Exception as e:
                print("delete old failed:", e)


# ---------- کارهای پس‌زمینه ----------

async def watch_pinned(bot):
    """۲ دقیقه اول بعد از بالا آمدن: اگر نسخه قبلی فایل آخرش را فرستاد، ترکیبش کن."""
    for _ in range(24):
        await asyncio.sleep(5)
        try:
            await load_pinned(bot)
        except Exception as e:
            print("watch error:", e)


async def daily_loop(bot):
    while True:
        await asyncio.sleep(600)
        try:
            last = state["saved_at"]
            if last is None or now_utc() - last >= BACKUP_EVERY:
                await send_backup(bot, "daily")
        except Exception as e:
            print("daily backup error:", e)


async def post_init(app: Application):
    try:
        await load_pinned(app.bot)
    except Exception as e:
        print("initial load failed:", e)
    app.bot_data["tasks"] = [
        asyncio.create_task(watch_pinned(app.bot)),
        asyncio.create_task(daily_loop(app.bot)),
    ]


async def post_stop(app: Application):
    """موقع خاموش شدن (مثلاً دیپلوی جدید): فایل آخر را بفرست."""
    for t in app.bot_data.get("tasks", []):
        t.cancel()
    try:
        await asyncio.wait_for(send_backup(app.bot, "shutdown"), timeout=20)
    except Exception as e:
        print("shutdown backup failed:", e)


# ---------- هندلرها ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    key = str(user.id)
    if key in users:
        await update.message.reply_text(PROMPT)
        return

    users[key] = {
        "name": user.full_name,
        "username": user.username,
        "joined": now_utc().isoformat(),
    }
    await update.message.reply_text(f"{CODE}\n{PROMPT}")

    username = f"@{user.username}" if user.username else "None"
    report = (
        "New user from xbot\n"
        f"ID: {user.id}\n"
        f"Name: {user.full_name}\n"
        f"Username: {username}"
    )
    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=report)
    except Exception:
        pass


async def backup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("Wrong passkey.")
        return
    await send_backup(context.bot, "manual")


async def wrong(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Wrong passkey.")


async def on_error(update, context: ContextTypes.DEFAULT_TYPE):
    print("error:", context.error)


# ---------- سرور سلامت‌سنجی برای Render ----------

class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def run_health_server():
    port = int(os.environ.get("PORT", "10000"))
    HTTPServer(("0.0.0.0", port), Health).serve_forever()


def main():
    threading.Thread(target=run_health_server, daemon=True).start()
    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .post_init(post_init)
        .post_stop(post_stop)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("backup", backup_cmd))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, wrong))
    app.add_error_handler(on_error)
    app.run_polling()


if __name__ == "__main__":
    main()
