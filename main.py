"""
Ping Manager v4.0 — точка входа
"""
import asyncio
import threading
import signal
import sys
from config import Config
from monitor import PingMonitor
from scheduler import ReportScheduler
from bot import TelegramBot
from logger import get_logger

logger = get_logger("main")


def main():
    print("\n" + "=" * 60)
    print("📡  PING MANAGER v4.0")
    print("    Мониторинг доступности IP-адресов")
    print("=" * 60)

    config = Config.load()

    # Инициализация монитора (хранит состояние всех IP)
    monitor = PingMonitor(config)

    # Планировщик отчётов (09:00 и 18:00)
    scheduler = ReportScheduler(config, monitor)

    # Telegram-бот
    bot = TelegramBot(config, monitor)

    # Graceful shutdown
    stop_event = threading.Event()

    def shutdown(signum, frame):
        logger.info("Получен сигнал завершения, останавливаемся...")
        stop_event.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # Запускаем мониторинг в фоновом потоке
    monitor_thread = threading.Thread(target=monitor.run, args=(stop_event,), daemon=True, name="monitor")
    monitor_thread.start()

    # Запускаем планировщик в фоновом потоке
    scheduler_thread = threading.Thread(target=scheduler.run, args=(stop_event,), daemon=True, name="scheduler")
    scheduler_thread.start()

    # Запускаем Telegram-бот (asyncio в отдельном потоке)
    if config.telegram_token:
        bot_thread = threading.Thread(target=bot.start, args=(stop_event,), daemon=True, name="bot")
        bot_thread.start()
        logger.info("Telegram-бот запущен")
    else:
        logger.warning("Telegram-токен не задан — бот отключён")

    logger.info("Система запущена. Нажмите Ctrl+C для остановки.")

    try:
        stop_event.wait()
    except KeyboardInterrupt:
        stop_event.set()

    logger.info("Система остановлена.")


if __name__ == "__main__":
    main()
