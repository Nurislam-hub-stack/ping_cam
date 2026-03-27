"""
Telegram-бот для Ping Manager.
Кнопки: «Отчёт за сутки» и «Отчёт на текущий момент».
Использует python-telegram-bot v20+ (asyncio).
"""
import asyncio
import threading
from pathlib import Path

from config import Config
from monitor import PingMonitor
from reporter import ReportGenerator
from logger import get_logger

logger = get_logger("bot")


class TelegramBot:
    def __init__(self, config: Config, monitor: PingMonitor):
        self.config = config
        self.reporter = ReportGenerator(config, monitor)
        self._loop: asyncio.AbstractEventLoop = None

    def start(self, stop_event: threading.Event):
        """Запускается в отдельном потоке."""
        if not self.config.telegram_token:
            logger.warning("Telegram-токен не задан — бот не запущен")
            return

        try:
            from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
            from telegram.ext import (
                Application,
                CommandHandler,
                CallbackQueryHandler,
                ContextTypes,
            )
        except ImportError:
            logger.error("Пакет python-telegram-bot не установлен. Выполните: pip install python-telegram-bot")
            return

        async def start_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
            keyboard = [
                [InlineKeyboardButton("📊 Отчёт за сутки", callback_data="daily")],
                [InlineKeyboardButton("🔍 Отчёт на текущий момент", callback_data="current")],
            ]
            markup = InlineKeyboardMarkup(keyboard)
            await update.message.reply_text(
                "👋 Ping Manager Bot\nВыберите действие:",
                reply_markup=markup,
            )

        async def button_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
            query = update.callback_query
            await query.answer()
            action = query.data

            await query.edit_message_text(f"⏳ Формирую отчёт ({action})...")

            try:
                if action == "daily":
                    path = await asyncio.get_event_loop().run_in_executor(
                        None, self.reporter.make_daily_report
                    )
                    label = "Отчёт за сутки"
                else:
                    path = await asyncio.get_event_loop().run_in_executor(
                        None, self.reporter.make_current_report
                    )
                    label = "Отчёт на текущий момент"

                summary = self.reporter.get_summary_text()
                chat_id = query.message.chat_id

                # Отправляем текстовое резюме
                await ctx.bot.send_message(
                    chat_id=chat_id,
                    text=summary,
                    parse_mode="Markdown",
                )

                # Отправляем файл
                with open(path, "rb") as f:
                    await ctx.bot.send_document(
                        chat_id=chat_id,
                        document=f,
                        filename=path.name,
                        caption=f"📄 {label}",
                    )

                await query.edit_message_text(f"✅ {label} отправлен!")
                logger.info(f"Telegram: отправлен отчёт '{label}' в чат {chat_id}")

            except Exception as e:
                logger.error(f"Ошибка отправки отчёта в Telegram: {e}", exc_info=True)
                await query.edit_message_text(f"❌ Ошибка: {e}")

        app = (
            Application.builder()
            .token(self.config.telegram_token)
            .build()
        )
        app.add_handler(CommandHandler("start", start_cmd))
        app.add_handler(CallbackQueryHandler(button_handler))

        async def run():
            async with app:
                await app.start()
                await app.updater.start_polling(drop_pending_updates=True)
                logger.info("Telegram-бот запущен, ожидаем команды...")
                # Ждём пока не попросят остановиться
                while not stop_event.is_set():
                    await asyncio.sleep(1)
                await app.updater.stop()
                await app.stop()

        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(run())
        except Exception as e:
            logger.error(f"Ошибка Telegram-бота: {e}", exc_info=True)
        finally:
            self._loop.close()
