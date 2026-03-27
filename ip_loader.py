"""
Загрузка и нормализация IP-адресов из Excel-файлов.
"""
import re
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

from config import Config
from database import Database, IPRecord
from logger import get_logger

logger = get_logger("ip_loader")

# Ключевые слова для поиска столбца с IP
IP_COLUMN_KEYWORDS = ["ip", "ip-адрес", "ip адрес", "адрес", "address"]


def _find_ip_column(df: pd.DataFrame, hint: str = "") -> Optional[str]:
    """Находит столбец с IP: сначала по подсказке из конфига, потом по ключевым словам."""
    if hint:
        for col in df.columns:
            if hint.lower() in str(col).lower():
                return col
    for col in df.columns:
        col_lower = str(col).lower()
        if any(kw in col_lower for kw in IP_COLUMN_KEYWORDS):
            return col
    return None


def is_valid_ip(ip: str) -> bool:
    """Проверяет что строка — валидный IPv4."""
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False


def normalize_ip(raw: str) -> Optional[str]:
    """
    Нормализует IP:
    - Уже полный 4-октетный → возвращаем как есть (если валидный)
    - 3-октетный → добавляем '10.' спереди
    - Всё остальное → None
    """
    raw = raw.strip()
    parts = raw.split(".")
    if len(parts) == 4 and is_valid_ip(raw):
        return raw
    if len(parts) == 3:
        candidate = "10." + raw
        if is_valid_ip(candidate):
            return candidate
    return None


def get_provider(ip: str, providers: dict) -> str:
    """Определяет провайдера по первым двум октетам IP."""
    parts = ip.split(".")
    if len(parts) >= 2:
        prefix = f"{parts[0]}.{parts[1]}"
        if prefix in providers:
            return providers[prefix]
    return "Не определён"


def load_ips_from_files(config: Config, db: Database) -> List[IPRecord]:
    """
    Читает все Excel-файлы из конфига, нормализует IP и записывает в БД.
    Возвращает список IPRecord.
    """
    records: List[IPRecord] = []
    seen: set = set()

    script_dir = Path(__file__).parent

    for file_entry in config.excel_files:
        file_path = Path(file_entry)
        if not file_path.is_absolute():
            file_path = script_dir / file_path
        if not file_path.exists():
            logger.warning(f"Файл не найден: {file_path}")
            continue

        logger.info(f"Читаем файл: {file_path.name}")
        try:
            df = pd.read_excel(file_path)
        except Exception as e:
            logger.error(f"Ошибка чтения {file_path}: {e}")
            continue

        ip_col = _find_ip_column(df, config.ip_column)
        if ip_col is None:
            logger.warning(f"Столбец IP не найден в {file_path.name}, используем первый столбец")
            ip_col = df.columns[0]
        else:
            logger.info(f"  Столбец IP: '{ip_col}'")

        raw_list = df[ip_col].dropna().astype(str).str.strip().tolist()
        fixed = invalid = 0

        for raw in raw_list:
            ip = normalize_ip(raw)
            if ip is None:
                logger.debug(f"  Невалидный IP пропущен: {raw!r}")
                invalid += 1
                continue
            if ip in seen:
                continue
            seen.add(ip)
            was_raw = (raw != ip)
            if was_raw:
                fixed += 1
            provider = get_provider(ip, config.providers)
            records.append(IPRecord(
                ip=ip,
                raw_ip=raw,
                provider=provider,
                source_file=file_path.name,
            ))

        logger.info(
            f"  Итог: загружено {len(records)} | исправлено: {fixed} | пропущено: {invalid}"
        )

    # Сохраняем/обновляем в БД
    if records:
        db.upsert_ips(records)
        logger.info(f"Всего уникальных IP загружено в БД: {len(records)}")
    else:
        logger.warning("Ни одного валидного IP не найдено!")

    return records
