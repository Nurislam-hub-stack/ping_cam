"""
Планировщик плановых отчётов (09:00 и 18:00).
"""
import threading
import time
from datetime import datetime, timedelta

from config import Config
from monitor import PingMonitor
from reporter import ReportGenerator
from logger import get_logger

logger = get_logger("scheduler")


def _next_run_time(time_str: str) -> datetime:
    """Возвращает следующий datetime для строки формата 'ЧЧ:ММ'."""
    hh, mm = map(int, time_str.split(":"))
    now = datetime.now()
    candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


class ReportScheduler:
    def __init__(self, config: Config, monitor: PingMonitor):
        self.config = config
        self.reporter = ReportGenerator(config, monitor)

    def run(self, stop_event: threading.Event):
        logger.info(
            f"Планировщик запущен: отчёты в "
            f"{self.config.morning_report_time} и {self.config.evening_report_time}"
        )
        while not stop_event.is_set():
            now = datetime.now()
            schedule_times = [
                _next_run_time(self.config.morning_report_time),
                _next_run_time(self.config.evening_report_time),
            ]
            next_run = min(schedule_times)
            wait_sec = (next_run - now).total_seconds()
            logger.info(f"Следующий плановый отчёт: {next_run.strftime('%Y-%m-%d %H:%M')} (через {int(wait_sec)}с)")

            # Ждём до следующего времени или stop_event
            while not stop_event.is_set():
                remaining = (next_run - datetime.now()).total_seconds()
                if remaining <= 0:
                    break
                time.sleep(min(10, remaining))

            if stop_event.is_set():
                break

            label = "morning" if next_run.hour < 12 else "evening"
            logger.info(f"⏰ Формируем плановый отчёт ({label})...")
            try:
                path = self.reporter.make_scheduled_report(label=f"plan_{label}")
                logger.info(f"✅ Плановый отчёт готов: {path}")
            except Exception as e:
                logger.error(f"Ошибка формирования планового отчёта: {e}", exc_info=True)
