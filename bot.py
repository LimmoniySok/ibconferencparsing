# bot.py — Telegram-бот-кнопка для запуска парсера через GitHub Actions
import os
import httpx
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes,
)

# --- КОНФИГ ---
TG_BOT_TOKEN = os.environ["TG_BOT_TOKEN"]
TG_CHAT_ID = int(os.environ["TG_CHAT_ID"])                      # куда приходит отчёт
ADMIN_CHAT_ID = int(os.environ.get("TG_ADMIN_CHAT_ID", TG_CHAT_ID))  # кто может нажимать кнопку

GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]
GITHUB_REPO = os.environ["GITHUB_REPO"]                         # "username/repo"
GITHUB_WORKFLOW_FILE = os.environ.get("GITHUB_WORKFLOW_FILE", "daily-ib-parser.yml")
GITHUB_REF = os.environ.get("GITHUB_REF", "main")

GH_HEADERS = {
    "Authorization": f"Bearer {GITHUB_TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


async def trigger_workflow() -> tuple[bool, str]:
    """Запускает workflow_dispatch. Возвращает (успех, ссылка_или_ошибка)."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{GITHUB_WORKFLOW_FILE}/dispatches"
    try:
        r = httpx.post(url, headers=GH_HEADERS, json={"ref": GITHUB_REF}, timeout=15)
        if r.status_code != 204:
            return False, f"HTTP {r.status_code}: {r.text[:200]}"
    except Exception as e:
        return False, f"network: {e}"

    # Пытаемся получить ссылку на только что созданный запуск
    try:
        r2 = httpx.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{GITHUB_WORKFLOW_FILE}/runs",
            headers=GH_HEADERS,
            params={"event": "workflow_dispatch", "per_page": 1},
            timeout=10,
        )
        runs = r2.json().get("workflow_runs", [])
        if runs:
            return True, runs[0]["html_url"]
    except Exception:
        pass
    return True, ""


def parse_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Запустить парсер", callback_data="parse")]])


async def do_parse(message):
    await message.reply_text("⏳ Отправляю сигнал в GitHub Actions...")
    ok, info = await trigger_workflow()
    if not ok:
        await message.reply_text(f"❌ Не удалось запустить: {info}")
        return
    if info.startswith("http"):
        await message.reply_text(
            f"✅ Парсер запущен.\nОтчёт придёт в этот чат, когда закончит (обычно 3–6 минут).\n"
            f"<a href=\"{info}\">Открыть лог выполнения</a>",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    else:
        await message.reply_text("✅ Парсер запущен. Жди отчёт.")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != ADMIN_CHAT_ID:
        return
    await update.message.reply_text(
        "👋 Я запускаю парсер конференций. Нажми кнопку или отправь /parse.",
        reply_markup=parse_keyboard(),
    )


async def cmd_parse(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != ADMIN_CHAT_ID:
        return
    await do_parse(update.message)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.message.chat.id != ADMIN_CHAT_ID:
        return
    if q.data == "parse":
        await do_parse(q.message)


async def on_any(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != ADMIN_CHAT_ID:
        return
    await update.message.reply_text("Жми кнопку 👇", reply_markup=parse_keyboard())


def main():
    app = Application.builder().token(TG_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("parse", cmd_parse))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_any))
    print("🤖 Бот запущен. Слушаю Telegram...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
