"""
Ядро мониторинга: 10-секундное окно ping, определение статуса, запись событий.
"""
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from config import Config
from database import Database, IPRecord, PingEvent
from ip_loader import load_ips_from_files
from logger import get_logger

logger = get_logger("monitor")

STATUS_ONLINE = "ОНЛАЙН"
STATUS_OFFLINE = "ОФФЛАЙН"
STATUS_UNSTABLE = "НЕСТАБИЛЬНЫЙ"


def _single_ping(ip: str, timeout: int = 2) -> bool:
    """Один ICMP ping. Возвращает True если хост ответил."""
    try:
        param = "-n" if os.name == "nt" else "-c"
        result = subprocess.run(
            ["ping", param, "1", "-W", str(timeout), ip],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout + 1,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    except Exception:
        return False


def check_ip_window(ip: str, window_seconds: int, interval: int) -> Tuple[int, int]:
    """
    Проверяет IP в течение `window_seconds` секунд, делая ping каждые `interval` с.
    Возвращает (успешных, всего).
    """
    success = 0
    total = 0
    deadline = time.monotonic() + window_seconds
    while time.monotonic() < deadline:
        ok = _single_ping(ip)
        total += 1
        if ok:
            success += 1
        remaining = deadline - time.monotonic()
        if remaining > interval:
            time.sleep(interval)
        elif remaining > 0:
            time.sleep(remaining)
    return success, total


def determine_status(success: int, total: int, instability_pct: int) -> str:
    """Определяет статус IP по результатам окна проверки."""
    if total == 0:
        return STATUS_OFFLINE
    ratio = success / total * 100
    if ratio == 0:
        return STATUS_OFFLINE
    if ratio == 100:
        return STATUS_ONLINE
    if ratio >= (100 - instability_pct):
        return STATUS_ONLINE
    if ratio <= instability_pct:
        return STATUS_OFFLINE
    return STATUS_UNSTABLE


class IPState:
    """Состояние одного IP-адреса в памяти."""
    __slots__ = ("ip", "status", "last_checked", "lock")

    def __init__(self, ip: str):
        self.ip = ip
        self.status: Optional[str] = None
        self.last_checked: Optional[datetime] = None
        self.lock = threading.Lock()


class PingMonitor:
    """
    Основной цикл мониторинга.
    - Загружает IP при старте и при каждом перечитывании конфига
    - Проверяет каждый IP в 10-секундном окне параллельно
    - Отслеживает переходы онлайн ↔ оффлайн
    - Пишет всё в БД
    """

    def __init__(self, config: Config):
        self.config = config
        self.db = Database(config.db_path)
        self._states: Dict[str, IPState] = {}
        self._lock = threading.Lock()
        self._records: List[IPRecord] = []
        self._reload_ips()

    def _reload_ips(self):
        records = load_ips_from_files(self.config, self.db)
        with self._lock:
            self._records = records
            for r in records:
                if r.ip not in self._states:
                    self._states[r.ip] = IPState(r.ip)
        logger.info(f"IP загружены: {len(records)} адресов")

    def get_all_records(self) -> List[IPRecord]:
        with self._lock:
            return list(self._records)

    def get_current_statuses(self) -> Dict[str, str]:
        """Возвращает текущий in-memory статус каждого IP."""
        with self._lock:
            return {ip: state.status or STATUS_OFFLINE for ip, state in self._states.items()}

    def _check_one(self, ip: str) -> PingEvent:
        success, total = check_ip_window(
            ip,
            self.config.ping_window,
            self.config.ping_interval,
        )
        status = determine_status(success, total, self.config.instability_threshold_pct)
        return PingEvent(
            ip=ip,
            checked_at=datetime.now(),
            status=status,
            success_count=success,
            total_count=total,
        )

    def _process_state_change(self, ip: str, new_status: str, checked_at: datetime):
        state = self._states.get(ip)
        if state is None:
            return
        with state.lock:
            old_status = state.status
            state.status = new_status
            state.last_checked = checked_at

            # Переход онлайн → оффлайн/нестабильный
            if old_status == STATUS_ONLINE and new_status in (STATUS_OFFLINE, STATUS_UNSTABLE):
                self.db.record_fall(ip, checked_at)
                logger.warning(f"⬇️  ПАДЕНИЕ: {ip} [{new_status}]")

            # Переход оффлайн/нестабильный → онлайн
            elif old_status in (STATUS_OFFLINE, STATUS_UNSTABLE, None) and new_status == STATUS_ONLINE:
                if old_status is not None:
                    self.db.record_recovery(ip, checked_at)
                    logger.info(f"⬆️  ВОССТАНОВЛЕНИЕ: {ip}")

    def run_cycle(self) -> List[PingEvent]:
        """Один полный цикл проверки всех IP."""
        with self._lock:
            ips = [r.ip for r in self._records]

        if not ips:
            logger.warning("Нет IP для проверки")
            return []

        logger.info(f"▶ Цикл: проверяем {len(ips)} IP (потоков: {self.config.threads})")
        start = time.monotonic()
        events: List[PingEvent] = []

        with ThreadPoolExecutor(max_workers=self.config.threads) as executor:
            future_to_ip = {executor.submit(self._check_one, ip): ip for ip in ips}
            for future in as_completed(future_to_ip):
                ip = future_to_ip[future]
                try:
                    event = future.result(timeout=self.config.ping_window + 5)
                    events.append(event)
                    self._process_state_change(ip, event.status, event.checked_at)
                except Exception as e:
                    logger.error(f"Ошибка проверки {ip}: {e}")
                    events.append(PingEvent(
                        ip=ip,
                        checked_at=datetime.now(),
                        status=STATUS_OFFLINE,
                        success_count=0,
                        total_count=1,
                    ))

        self.db.insert_ping_events(events)

        elapsed = time.monotonic() - start
        online = sum(1 for e in events if e.status == STATUS_ONLINE)
        logger.info(
            f"✅ Цикл завершён за {elapsed:.1f}с | "
            f"Онлайн: {online}/{len(events)}"
        )
        return events

    def run(self, stop_event: threading.Event):
        """Основной бесконечный цикл (24/7)."""
        logger.info("🚀 Мониторинг запущен (24/7)")
        cycle_num = 0
        while not stop_event.is_set():
            cycle_num += 1
            logger.info(f"=== Цикл #{cycle_num} | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===")
            try:
                self.run_cycle()
            except Exception as e:
                logger.error(f"Критическая ошибка в цикле: {e}", exc_info=True)

            # Чистим старые данные раз в 100 циклов
            if cycle_num % 100 == 0:
                try:
                    self.db.cleanup_old_events(keep_days=30)
                except Exception:
                    pass

            # Ждём до следующего цикла
            wait_left = self.config.cycle_interval
            while wait_left > 0 and not stop_event.is_set():
                time.sleep(min(1, wait_left))
                wait_left -= 1

        logger.info("Мониторинг остановлен.")
