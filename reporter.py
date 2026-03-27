"""
Генератор Excel-отчётов.
Типы отчётов:
  - current   : текущий статус всех IP
  - daily     : статистика за сутки
  - scheduled : плановый (за период между отчётами)
"""
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from config import Config
from database import Database, DowntimeRecord, IPRecord
from monitor import PingMonitor, STATUS_ONLINE, STATUS_OFFLINE, STATUS_UNSTABLE
from logger import get_logger

logger = get_logger("reporter")

# Цвета Excel
COLOR_GREEN = "#C6EFCE"
COLOR_RED = "#FFC7CE"
COLOR_YELLOW = "#FFEB9C"
COLOR_HEADER = "#D9E1F2"
COLOR_PROBLEM = "#FCE4D6"


def _fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h}ч {m}м {sec}с"
    if m > 0:
        return f"{m}м {sec}с"
    return f"{sec}с"


def _is_problematic(ip: str, db: Database, cfg: Config, since: datetime) -> bool:
    falls = db.get_fall_count_since(ip, since)
    downtime = db.get_total_downtime_seconds_since(ip, since)
    if falls >= cfg.fail_count_threshold:
        return True
    if downtime >= cfg.downtime_threshold_minutes * 60:
        return True
    return False


class ReportGenerator:
    def __init__(self, config: Config, monitor: PingMonitor):
        self.config = config
        self.monitor = monitor
        self.db = monitor.db
        self._lock = threading.Lock()

    # ── Public API ────────────────────────────────────────────────────────────

    def make_current_report(self) -> Path:
        """Отчёт на текущий момент."""
        return self._build_report(
            report_type="current",
            since=datetime.now() - timedelta(hours=24),
        )

    def make_daily_report(self) -> Path:
        """Отчёт за сутки."""
        since = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        return self._build_report(report_type="daily", since=since)

    def make_scheduled_report(self, label: str = "scheduled") -> Path:
        """Плановый отчёт (за период с прошлого планового)."""
        since = datetime.now() - timedelta(hours=9)  # примерно между 09:00 и 18:00
        return self._build_report(report_type=label, since=since)

    # ── Internal builder ──────────────────────────────────────────────────────

    def _build_report(self, report_type: str, since: datetime) -> Path:
        # Автоматически создаём папку если не существует
        self.config.output_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            records = self.db.get_all_ips()
            current_statuses = self.monitor.get_current_statuses()
            downtime_records = self.db.get_downtime_since(since)
            falls_map = self.db.get_all_falls_since(since)

            # Группируем downtime по IP
            downtime_by_ip: Dict[str, List[DowntimeRecord]] = {}
            for d in downtime_records:
                downtime_by_ip.setdefault(d.ip, []).append(d)

            rows = []
            for rec in records:
                ip = rec.ip
                status = current_statuses.get(ip, STATUS_OFFLINE)
                falls = falls_map.get(ip, 0)
                total_down = self.db.get_total_downtime_seconds_since(ip, since)
                problematic = _is_problematic(ip, self.db, self.config, since)

                # Последнее падение и восстановление
                ip_downs = downtime_by_ip.get(ip, [])
                last_fall = max((d.fell_at for d in ip_downs), default=None)
                last_recovery = None
                for d in sorted(ip_downs, key=lambda x: x.fell_at, reverse=True):
                    if d.recovered_at:
                        last_recovery = d.recovered_at
                        break

                rows.append({
                    "IP": ip,
                    "Исходное значение": rec.raw_ip,
                    "Провайдер": rec.provider,
                    "Источник": rec.source_file,
                    "Статус": status,
                    "Кол-во падений": falls,
                    "Последнее падение": last_fall.strftime("%Y-%m-%d %H:%M:%S") if last_fall else "—",
                    "Последнее восстановление": last_recovery.strftime("%Y-%m-%d %H:%M:%S") if last_recovery else "—",
                    "Суммарный простой": _fmt_duration(total_down) if total_down else "—",
                    "Проблемный": "ДА" if problematic else "нет",
                })

            df_main = pd.DataFrame(rows)

            # Лист сводной статистики
            df_summary = self._build_summary(df_main, records)

            # Лист журнала событий
            df_events = self._build_event_log(downtime_records)

            # Лист по провайдерам
            df_providers = self._build_providers(df_main)

            # Сохраняем
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"{report_type}_{ts}.xlsx"
            out_path = self.config.output_dir / filename

            try:
                with pd.ExcelWriter(out_path, engine="xlsxwriter") as writer:
                    wb = writer.book

                    # Форматы
                    fmt_header = wb.add_format({"bold": True, "bg_color": COLOR_HEADER, "border": 1, "align": "center"})
                    fmt_green = wb.add_format({"bg_color": COLOR_GREEN, "border": 1})
                    fmt_red = wb.add_format({"bg_color": COLOR_RED, "border": 1})
                    fmt_yellow = wb.add_format({"bg_color": COLOR_YELLOW, "border": 1})
                    fmt_problem = wb.add_format({"bg_color": COLOR_PROBLEM, "bold": True, "border": 1})
                    fmt_normal = wb.add_format({"border": 1})
                    fmt_title = wb.add_format({"bold": True, "font_size": 14})

                    # === Лист 1: Основной ===
                    df_main.to_excel(writer, index=False, sheet_name="Статус", startrow=2)
                    ws = writer.sheets["Статус"]
                    ws.write(0, 0, f"Отчёт: {report_type.upper()} | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", fmt_title)
                    ws.write(1, 0, f"Период с: {since.strftime('%Y-%m-%d %H:%M')} | IP всего: {len(rows)}")

                    # Ширина столбцов
                    col_widths = [16, 18, 18, 16, 14, 14, 20, 22, 16, 12]
                    for i, w in enumerate(col_widths):
                        ws.set_column(i, i, w)

                    # Заголовки
                    for col_num, col_name in enumerate(df_main.columns):
                        ws.write(2, col_num, col_name, fmt_header)

                    # Строки с цветом
                    status_col = list(df_main.columns).index("Статус")
                    prob_col = list(df_main.columns).index("Проблемный")
                    for row_num, row in enumerate(df_main.itertuples(index=False), start=3):
                        status = row[status_col]
                        problem = row[prob_col]
                        for col_num, val in enumerate(row):
                            if problem == "ДА":
                                fmt = fmt_problem
                            elif col_num == status_col:
                                if status == STATUS_ONLINE:
                                    fmt = fmt_green
                                elif status == STATUS_OFFLINE:
                                    fmt = fmt_red
                                elif status == STATUS_UNSTABLE:
                                    fmt = fmt_yellow
                                else:
                                    fmt = fmt_normal
                            else:
                                fmt = fmt_normal
                            ws.write(row_num, col_num, val, fmt)

                    # === Лист 2: Сводка ===
                    df_summary.to_excel(writer, index=False, sheet_name="Сводка")
                    ws2 = writer.sheets["Сводка"]
                    ws2.set_column(0, len(df_summary.columns) - 1, 20)
                    for col_num, col_name in enumerate(df_summary.columns):
                        ws2.write(0, col_num, col_name, fmt_header)

                    # === Лист 3: Журнал событий ===
                    df_events.to_excel(writer, index=False, sheet_name="Журнал событий")
                    ws3 = writer.sheets["Журнал событий"]
                    ws3.set_column(0, len(df_events.columns) - 1, 22)
                    for col_num, col_name in enumerate(df_events.columns):
                        ws3.write(0, col_num, col_name, fmt_header)

                    # === Лист 4: По провайдерам ===
                    df_providers.to_excel(writer, index=False, sheet_name="Провайдеры")
                    ws4 = writer.sheets["Провайдеры"]
                    ws4.set_column(0, len(df_providers.columns) - 1, 20)
                    for col_num, col_name in enumerate(df_providers.columns):
                        ws4.write(0, col_num, col_name, fmt_header)

            except Exception as e:
                logger.error(f"Ошибка форматирования Excel: {e}", exc_info=True)
                df_main.to_excel(out_path, index=False)

            logger.info(f"📄 Отчёт сохранён: {out_path}")
            return out_path

    def _build_summary(self, df: pd.DataFrame, records: List[IPRecord]) -> pd.DataFrame:
        total = len(df)
        online = (df["Статус"] == STATUS_ONLINE).sum()
        offline = (df["Статус"] == STATUS_OFFLINE).sum()
        unstable = (df["Статус"] == STATUS_UNSTABLE).sum()
        problems = (df["Проблемный"] == "ДА").sum()
        rows = [
            {"Параметр": "Дата/время отчёта", "Значение": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
            {"Параметр": "Всего IP", "Значение": total},
            {"Параметр": "Онлайн", "Значение": online},
            {"Параметр": "Оффлайн", "Значение": offline},
            {"Параметр": "Нестабильных", "Значение": unstable},
            {"Параметр": "Проблемных", "Значение": problems},
            {"Параметр": "% доступности", "Значение": f"{online / total * 100:.1f}%" if total else "—"},
        ]
        return pd.DataFrame(rows)

    def _build_event_log(self, downtime_records: List[DowntimeRecord]) -> pd.DataFrame:
        rows = []
        for d in sorted(downtime_records, key=lambda x: x.fell_at, reverse=True):
            rows.append({
                "IP": d.ip,
                "Время падения": d.fell_at.strftime("%Y-%m-%d %H:%M:%S"),
                "Время восстановления": d.recovered_at.strftime("%Y-%m-%d %H:%M:%S") if d.recovered_at else "Ещё оффлайн",
                "Длительность простоя": _fmt_duration(d.duration_seconds),
            })
        return pd.DataFrame(rows) if rows else pd.DataFrame(columns=["IP", "Время падения", "Время восстановления", "Длительность простоя"])

    def _build_providers(self, df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return pd.DataFrame()
        grouped = df.groupby("Провайдер").agg(
            Всего=("IP", "count"),
            Онлайн=("Статус", lambda x: (x == STATUS_ONLINE).sum()),
            Оффлайн=("Статус", lambda x: (x == STATUS_OFFLINE).sum()),
            Нестабильных=("Статус", lambda x: (x == STATUS_UNSTABLE).sum()),
            Проблемных=("Проблемный", lambda x: (x == "ДА").sum()),
        ).reset_index()
        grouped["% доступности"] = grouped.apply(
            lambda r: f"{r['Онлайн'] / r['Всего'] * 100:.1f}%" if r["Всего"] else "—", axis=1
        )
        return grouped

    def get_summary_text(self) -> str:
        """Краткое текстовое резюме для Telegram."""
        records = self.db.get_all_ips()
        statuses = self.monitor.get_current_statuses()
        since_today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

        total = len(records)
        online = sum(1 for r in records if statuses.get(r.ip) == STATUS_ONLINE)
        offline = sum(1 for r in records if statuses.get(r.ip) == STATUS_OFFLINE)
        unstable = sum(1 for r in records if statuses.get(r.ip) == STATUS_UNSTABLE)
        problems = sum(1 for r in records if _is_problematic(r.ip, self.db, self.config, since_today))

        # По провайдерам
        prov_stats: Dict[str, Dict] = {}
        for rec in records:
            p = rec.provider
            prov_stats.setdefault(p, {"total": 0, "online": 0})
            prov_stats[p]["total"] += 1
            if statuses.get(rec.ip) == STATUS_ONLINE:
                prov_stats[p]["online"] += 1

        prov_lines = "\n".join(
            f"  • {p}: {v['online']}/{v['total']}"
            for p, v in sorted(prov_stats.items())
        )

        return (
            f"📊 *Состояние на {datetime.now().strftime('%Y-%m-%d %H:%M')}*\n"
            f"Всего IP: {total}\n"
            f"✅ Онлайн: {online}\n"
            f"❌ Оффлайн: {offline}\n"
            f"⚠️ Нестабильных: {unstable}\n"
            f"🔴 Проблемных: {problems}\n\n"
            f"*По провайдерам (онлайн/всего):*\n{prov_lines}"
        )