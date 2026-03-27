"""
Конфигурация системы Ping Manager.
Читается из config.ini, значения можно переопределить через переменные окружения.
"""
import configparser
import os
from pathlib import Path
from dataclasses import dataclass, field
from typing import List

CONFIG_FILE = Path(__file__).parent / "config.ini"
DEFAULT_CONFIG = """
[monitor]
# Список Excel-файлов через запятую (можно указать имена файлов или полные пути)
excel_files = Camera.xlsx
# Название столбца с IP (если пусто — ищем по ключевым словам ip, IP, адрес)
ip_column =
# Количество потоков для параллельного пинга
threads = 20
# Интервал между циклами проверки (секунды)
cycle_interval = 60
# Длительность одного окна проверки IP (секунды)
ping_window = 10
# Интервал между отдельными ping внутри окна (секунды)
ping_interval = 2

[thresholds]
# Порог числа падений для признания IP проблемным
fail_count_threshold = 3
# Порог суммарного времени недоступности (минуты)
downtime_threshold_minutes = 30
# Минимальный процент нестабильности для статуса НЕСТАБИЛЬНЫЙ (0-100)
instability_threshold_pct = 30

[reports]
# Папка для сохранения отчётов
output_dir = ~/Desktop/PingManager/reports
# Время планового отчёта утром (ЧЧ:ММ)
morning_report_time = 09:00
# Время планового отчёта вечером (ЧЧ:ММ)
evening_report_time = 18:00

[telegram]
# Токен Telegram-бота (оставьте пустым для отключения)
token =
# ID чата/группы для отправки отчётов (можно несколько через запятую)
chat_ids =

[providers]
# Правила определения провайдера: второй октет = название
10.12 = Акнет
10.13 = Кыргыз Телеком
10.14 = Кыргыз Телеком
10.15 = Элкат

"""


@dataclass
class Config:
    # Monitor
    excel_files: List[str] = field(default_factory=lambda: ["Camera.xlsx"])
    ip_column: str = ""
    threads: int = 20
    cycle_interval: int = 60
    ping_window: int = 10
    ping_interval: int = 2

    # Thresholds
    fail_count_threshold: int = 3
    downtime_threshold_minutes: int = 30
    instability_threshold_pct: int = 30

    # Reports
    output_dir: Path = field(default_factory=lambda: Path.home() / "Desktop" / "PingManager" / "reports")
    morning_report_time: str = "09:00"
    evening_report_time: str = "18:00"

    # Telegram
    telegram_token: str = ""
    telegram_chat_ids: List[int] = field(default_factory=list)

    # Providers
    providers: dict = field(default_factory=lambda: {
        "10.12": "Акнет",
        "10.13": "Кыргыз Телеком",
        "10.14": "Кыргыз Телеком",
        "10.15": "Элкат",
    })

    # Database
    db_path: Path = field(default_factory=lambda: Path("storage"))

    @classmethod
    def load(cls) -> "Config":
        """Загружает конфигурацию из config.ini, создаёт файл если отсутствует."""
        if not CONFIG_FILE.exists():
            CONFIG_FILE.write_text(DEFAULT_CONFIG, encoding="utf-8")
            print(f"⚙️  Создан файл конфигурации: {CONFIG_FILE}")
            print("    Отредактируйте его и перезапустите программу.")

        parser = configparser.ConfigParser()
        parser.read(CONFIG_FILE, encoding="utf-8")

        cfg = cls()

        # Monitor
        if parser.has_option("monitor", "excel_files"):
            raw = parser.get("monitor", "excel_files")
            cfg.excel_files = [f.strip() for f in raw.split(",") if f.strip()]
        cfg.ip_column = parser.get("monitor", "ip_column", fallback="").strip()
        cfg.threads = parser.getint("monitor", "threads", fallback=20)
        cfg.cycle_interval = parser.getint("monitor", "cycle_interval", fallback=60)
        cfg.ping_window = parser.getint("monitor", "ping_window", fallback=10)
        cfg.ping_interval = parser.getint("monitor", "ping_interval", fallback=2)

        # Thresholds
        cfg.fail_count_threshold = parser.getint("thresholds", "fail_count_threshold", fallback=3)
        cfg.downtime_threshold_minutes = parser.getint("thresholds", "downtime_threshold_minutes", fallback=30)
        cfg.instability_threshold_pct = parser.getint("thresholds", "instability_threshold_pct", fallback=30)

        # Reports
        raw_dir = parser.get("reports", "output_dir", fallback="~/Desktop/PingManager/reports")
        cfg.output_dir = Path(raw_dir).expanduser()
        cfg.morning_report_time = parser.get("reports", "morning_report_time", fallback="09:00")
        cfg.evening_report_time = parser.get("reports", "evening_report_time", fallback="18:00")

        # Telegram
        cfg.telegram_token = os.environ.get("TELEGRAM_TOKEN") or parser.get("telegram", "token", fallback="").strip()
        raw_chats = parser.get("telegram", "chat_ids", fallback="").strip()
        cfg.telegram_chat_ids = [int(x.strip()) for x in raw_chats.split(",") if x.strip()]

        # Providers
        if parser.has_section("providers"):
            cfg.providers = {}
            for key, val in parser.items("providers"):
                cfg.providers[key.strip()] = val.strip()

        # Database

        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        (Path(__file__).parent / "storage").mkdir(exist_ok=True)
        (Path(__file__).parent / "logs").mkdir(exist_ok=True)

        return cfg