"""
Хранение истории в Excel-файлах (вместо SQLite).

Файлы хранилища (папка storage/):
  - ip_registry.xlsx     : реестр всех IP с провайдером
  - ping_history.xlsx    : история каждой проверки
  - downtime_log.xlsx    : журнал падений и восстановлений
"""
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from logger import get_logger

logger = get_logger("storage")

STORAGE_DIR = Path(__file__).parent / "storage"
STORAGE_DIR.mkdir(exist_ok=True)

IP_REGISTRY_FILE  = STORAGE_DIR / "ip_registry.xlsx"
PING_HISTORY_FILE = STORAGE_DIR / "ping_history.xlsx"
DOWNTIME_LOG_FILE = STORAGE_DIR / "downtime_log.xlsx"

# Схемы столбцов
IP_REGISTRY_COLS = ["ip", "raw_ip", "provider", "source_file"]
PING_HISTORY_COLS = ["ip", "checked_at", "status", "success_count", "total_count"]
DOWNTIME_LOG_COLS = ["id", "ip", "fell_at", "recovered_at", "duration_seconds"]


def _read(path: Path, cols: list) -> pd.DataFrame:
    """Читает Excel, возвращает пустой DataFrame с нужными колонками если файл отсутствует."""
    if path.exists():
        try:
            return pd.read_excel(path, dtype=str)
        except Exception as e:
            logger.error(f"Ошибка чтения {path.name}: {e}")
    return pd.DataFrame(columns=cols)


def _write(df: pd.DataFrame, path: Path):
    """Сохраняет DataFrame в Excel."""
    try:
        df.to_excel(path, index=False)
    except Exception as e:
        logger.error(f"Ошибка записи {path.name}: {e}")


from dataclasses import dataclass


@dataclass
class IPRecord:
    ip: str
    raw_ip: str
    provider: str
    source_file: str


@dataclass
class PingEvent:
    ip: str
    checked_at: datetime
    status: str
    success_count: int
    total_count: int


@dataclass
class DowntimeRecord:
    ip: str
    fell_at: datetime
    recovered_at: Optional[datetime]
    duration_seconds: Optional[float]


class Database:
    """Excel-хранилище. Потокобезопасное через RLock."""

    def __init__(self, db_path: Path = None):
        # db_path игнорируется — используем STORAGE_DIR
        self._lock = threading.RLock()
        self._next_id = self._load_next_id()

    def _load_next_id(self) -> int:
        df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
        if df.empty or "id" not in df.columns:
            return 1
        try:
            return int(df["id"].dropna().astype(float).max()) + 1
        except Exception:
            return 1

    # ── IP Registry ──────────────────────────────────────────────────────────

    def upsert_ips(self, records: List[IPRecord]):
        with self._lock:
            df = _read(IP_REGISTRY_FILE, IP_REGISTRY_COLS)
            new_rows = pd.DataFrame([
                {"ip": r.ip, "raw_ip": r.raw_ip, "provider": r.provider, "source_file": r.source_file}
                for r in records
            ])
            # Убираем старые записи для этих IP и добавляем новые
            if not df.empty:
                df = df[~df["ip"].isin(new_rows["ip"])]
            df = pd.concat([df, new_rows], ignore_index=True)
            _write(df, IP_REGISTRY_FILE)

    def get_all_ips(self) -> List[IPRecord]:
        with self._lock:
            df = _read(IP_REGISTRY_FILE, IP_REGISTRY_COLS)
            result = []
            for _, row in df.iterrows():
                result.append(IPRecord(
                    ip=str(row.get("ip", "")),
                    raw_ip=str(row.get("raw_ip", "")),
                    provider=str(row.get("provider", "Не определён")),
                    source_file=str(row.get("source_file", "")),
                ))
            return result

    # ── Ping Events ──────────────────────────────────────────────────────────

    def insert_ping_events(self, events: List[PingEvent]):
        with self._lock:
            df = _read(PING_HISTORY_FILE, PING_HISTORY_COLS)
            new_rows = pd.DataFrame([
                {
                    "ip": e.ip,
                    "checked_at": e.checked_at.strftime("%Y-%m-%d %H:%M:%S"),
                    "status": e.status,
                    "success_count": e.success_count,
                    "total_count": e.total_count,
                }
                for e in events
            ])
            df = pd.concat([df, new_rows], ignore_index=True)
            _write(df, PING_HISTORY_FILE)

    def get_latest_statuses(self) -> Dict[str, str]:
        """Последний статус каждого IP из истории."""
        with self._lock:
            df = _read(PING_HISTORY_FILE, PING_HISTORY_COLS)
            if df.empty:
                return {}
            df["checked_at"] = pd.to_datetime(df["checked_at"], errors="coerce")
            idx = df.groupby("ip")["checked_at"].idxmax()
            latest = df.loc[idx]
            return dict(zip(latest["ip"], latest["status"]))

    # ── Downtime Log ─────────────────────────────────────────────────────────

    def record_fall(self, ip: str, fell_at: datetime):
        with self._lock:
            df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
            # Закрываем незакрытые падения для этого IP
            mask = (df["ip"] == ip) & (df["recovered_at"].isna() | (df["recovered_at"] == ""))
            df.loc[mask, "duration_seconds"] = "0"
            df.loc[mask, "recovered_at"] = fell_at.strftime("%Y-%m-%d %H:%M:%S")
            # Добавляем новое
            new_row = pd.DataFrame([{
                "id": self._next_id,
                "ip": ip,
                "fell_at": fell_at.strftime("%Y-%m-%d %H:%M:%S"),
                "recovered_at": "",
                "duration_seconds": "",
            }])
            self._next_id += 1
            df = pd.concat([df, new_row], ignore_index=True)
            _write(df, DOWNTIME_LOG_FILE)

    def record_recovery(self, ip: str, recovered_at: datetime):
        with self._lock:
            df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
            if df.empty:
                return
            mask = (df["ip"] == ip) & (df["recovered_at"].isna() | (df["recovered_at"] == ""))
            if not mask.any():
                return
            idx = df[mask].index[-1]
            fell_str = df.at[idx, "fell_at"]
            try:
                fell_at = datetime.strptime(str(fell_str), "%Y-%m-%d %H:%M:%S")
                duration = (recovered_at - fell_at).total_seconds()
            except Exception:
                duration = 0
            df.at[idx, "recovered_at"] = recovered_at.strftime("%Y-%m-%d %H:%M:%S")
            df.at[idx, "duration_seconds"] = str(duration)
            _write(df, DOWNTIME_LOG_FILE)

    def get_downtime_since(self, since: datetime) -> List[DowntimeRecord]:
        with self._lock:
            df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
            if df.empty:
                return []
            df["fell_at"] = pd.to_datetime(df["fell_at"], errors="coerce")
            df = df[df["fell_at"] >= since]
            result = []
            for _, row in df.iterrows():
                rec_raw = row.get("recovered_at", "")
                rec_dt = None
                if rec_raw and str(rec_raw).strip() not in ("", "nan", "NaT"):
                    try:
                        rec_dt = datetime.strptime(str(rec_raw), "%Y-%m-%d %H:%M:%S")
                    except Exception:
                        pass
                dur_raw = row.get("duration_seconds", "")
                dur = None
                try:
                    dur = float(dur_raw) if dur_raw and str(dur_raw).strip() not in ("", "nan") else None
                except Exception:
                    pass
                result.append(DowntimeRecord(
                    ip=str(row["ip"]),
                    fell_at=row["fell_at"].to_pydatetime(),
                    recovered_at=rec_dt,
                    duration_seconds=dur,
                ))
            return result

    def get_fall_count_since(self, ip: str, since: datetime) -> int:
        with self._lock:
            df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
            if df.empty:
                return 0
            df["fell_at"] = pd.to_datetime(df["fell_at"], errors="coerce")
            return int(((df["ip"] == ip) & (df["fell_at"] >= since)).sum())

    def get_total_downtime_seconds_since(self, ip: str, since: datetime) -> float:
        with self._lock:
            df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
            if df.empty:
                return 0.0
            df["fell_at"] = pd.to_datetime(df["fell_at"], errors="coerce")
            filtered = df[(df["ip"] == ip) & (df["fell_at"] >= since)]
            total = 0.0
            for _, row in filtered.iterrows():
                try:
                    v = row.get("duration_seconds", "")
                    if v and str(v).strip() not in ("", "nan"):
                        total += float(v)
                except Exception:
                    pass
            return total

    def get_all_falls_since(self, since: datetime) -> Dict[str, int]:
        with self._lock:
            df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
            if df.empty:
                return {}
            df["fell_at"] = pd.to_datetime(df["fell_at"], errors="coerce")
            df = df[df["fell_at"] >= since]
            return df.groupby("ip").size().to_dict()

    def get_open_downtime_ips(self) -> List[str]:
        with self._lock:
            df = _read(DOWNTIME_LOG_FILE, DOWNTIME_LOG_COLS)
            if df.empty:
                return []
            mask = df["recovered_at"].isna() | (df["recovered_at"].astype(str).str.strip() == "")
            return df[mask]["ip"].unique().tolist()

    def cleanup_old_events(self, keep_days: int = 30):
        """Удаляет записи старше keep_days дней из истории пингов."""
        with self._lock:
            cutoff = (datetime.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d %H:%M:%S")
            df = _read(PING_HISTORY_FILE, PING_HISTORY_COLS)
            if not df.empty:
                df["checked_at"] = pd.to_datetime(df["checked_at"], errors="coerce")
                df = df[df["checked_at"].astype(str) >= cutoff]
                _write(df, PING_HISTORY_FILE)
            logger.info(f"Очистка хранилища: удалены записи старше {keep_days} дней")
