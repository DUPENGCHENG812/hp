"""Experiment project, history, conditions and archive maintenance workspace."""

import json
import os
import shutil
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from math import isfinite
from pathlib import Path

from PySide6.QtCore import QDateTime, QItemSelectionModel, QSettings, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from hp_atp.gui.trend import TrendPage
from hp_atp.gui.trend_axes import convert_checked
from hp_atp.storage.archive import RETENTION_MODES, Archive, atomic_json, utc
from hp_atp.storage.archive_analysis import recalculate_formula
from hp_atp.storage.archive_maintenance import (
    backup,
    import_legacy,
    mirror_location,
    mirror_sealed,
    rebuild_archive,
    recover_archive,
    restore,
)
from hp_atp.storage.archive_query import (
    Cancellation,
    HistoryFilter,
    export,
    filter_document,
    portable,
    raw_query,
    trend_query,
)
from hp_atp.storage.archive_retention import (
    backup_state,
    cleanup_candidates,
    cleanup_staging,
    cloud_receipt,
    onedrive_warning,
    validate_locations,
)
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, Rotation

ROLE = Qt.ItemDataRole.UserRole
COLUMNS = ("observed_at", "run_id", "condition_id", "config_id", "measurement_id",
           "device_id", "value_si", "unit_si", "source", "valid", "reason")
CONDITION_FIELDS = {
    "name": "条件名", "oa_temperature_c": "OA 温度 °C", "oa_humidity_percent": "OA 湿度 %RH",
    "ra_temperature_c": "RA 温度 °C", "ra_humidity_percent": "RA 湿度 %RH",
    "target_sa_temperature_c": "SA 目標温度 °C", "target_sh_k": "SH 目標 K",
    "target_sa_airflow_m3h": "SA 目標風量 m³/h", "target_ea_airflow_m3h": "EA 目標風量 m³/h",
    "compressor_hz": "圧縮機周波数 Hz", "compressor_mode": "圧縮機制御モード",
    "ev_opening": "EV 開度", "ev_mode": "EV 制御モード",
    "charge_kg": "冷媒充填量 kg", "equipment": "装置仕様", "notes": "備考",
}


@dataclass(frozen=True, slots=True)
class ArchivePreferences:
    root: str
    backup_directory: str = ""
    backup_automatically: bool = False
    seconds: int = 3600
    megabytes: int = 128
    project_id: str = DEFAULT_PROJECT
    apparatus: dict = field(default_factory=dict)
    retention_mode: str = "full"
    retention_days: int | None = None
    backup_minutes: int = 1
    onedrive: bool = False

    def __post_init__(self):
        if not isinstance(self.root, str) or not self.root.strip():
            raise ValueError("保管先を設定してください。")
        if self.retention_mode not in RETENTION_MODES:
            raise ValueError("保管モードが不正です。")
        if self.retention_days is not None and self.retention_days < 1:
            raise ValueError("保持日数は正数または永久保管を指定してください。")
        if not 1 <= self.backup_minutes <= 1440:
            raise ValueError("バックアップ間隔は 1–1440 分です。")
        if self.backup_automatically and not self.backup_directory:
            raise ValueError("バックアップ先を指定してください。")
        if self.seconds < 1 or self.megabytes < 1:
            raise ValueError("分割時間とファイルサイズは正数を指定してください。")

    @property
    def rotation(self):
        return Rotation(seconds=self.seconds, bytes=self.megabytes * 1024**2)

    @classmethod
    def load(cls, path, fallback):
        try:
            return cls(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return cls(str(fallback))


def button(label, handler):
    control = QPushButton(label)
    control.clicked.connect(handler)
    return control


def table(headers, *, extended=False):
    item = QTableWidget(0, len(headers))
    item.setHorizontalHeaderLabels(headers)
    item.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    item.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if extended
                          else QAbstractItemView.SelectionMode.SingleSelection)
    item.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    item.verticalHeader().hide()
    item.verticalHeader().setDefaultSectionSize(23)
    item.horizontalHeader().setStretchLastSection(True)
    return item


def local_time(stamp):
    return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M:%S") if stamp else "—"


def set_rows(view, rows):
    previous = set(get_selection(view)) - {None}
    view.setUpdatesEnabled(False)
    try:
        view.clearSelection()
        view.setRowCount(len(rows))
        for row, (identifier, cells) in enumerate(rows):
            for column, value in enumerate(cells):
                rendered = "—" if value is None else str(value)
                item = QTableWidgetItem(rendered)
                item.setToolTip(rendered)
                if not column:
                    item.setData(ROLE, identifier)
                view.setItem(row, column, item)
            if identifier in previous:
                view.selectionModel().select(view.model().index(row, 0),
                                             QItemSelectionModel.SelectionFlag.Select |
                                             QItemSelectionModel.SelectionFlag.Rows)
    finally:
        view.setUpdatesEnabled(True)


def get_selection(view):
    return tuple(view.item(index.row(), 0).data(ROLE) for index in view.selectionModel().selectedRows())


def edit_values(parent, title, labels, values=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    form = QFormLayout(dialog)
    edits = {}
    values = values or {}
    for key, label in labels.items():
        edits[key] = QLineEdit(str(values.get(key, "")))
        form.addRow(label, edits[key])
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return {key: edit.text().strip() for key, edit in edits.items() if edit.text().strip()}
    return None


PRESSURE_ROLES = {"high", "low", "suction", "discharge", "eev_in", "hx_out"}
DELTA_ROLES = {"sh", "sc", "approach", "superheat", "subcool"}
EVENT_CATEGORY = {"start": "run", "stop": "run", "pause": "run", "resume": "run", "manual": "user",
                  "condition_change": "control", "configuration_change": "control"}


def history_display(channel, unit, meta=None):
    """Use the unit converter shared with live trends; unknown pairs keep the source unit."""
    name = channel.rsplit(":", 1)[-1].strip().lower()
    source = unit or ""
    display = (meta or {}).get("unit") or ""
    delta = bool((meta or {}).get("delta"))
    if not display:
        if source == "Pa" and name in PRESSURE_ROLES:
            display = "MPa(a)"
        elif source == "K" and name in DELTA_ROLES:
            display, delta = "K", True
        elif source == "K":
            display = "°C"
        elif source == "m³/s":
            display = "m³/h"
        else:
            display = source
    if display != source and convert_checked(0.0, source, display, difference=delta) is None:
        display = source
    return display, (lambda value: convert_checked(value, source, display, difference=delta)
                     if source != display else value), delta


def history_label(channel, meta=None):
    return (meta or {}).get("name") or channel.rsplit(":", 1)[-1]


def history_metadata(archive, run_ids):
    """Read measurement names/units per run and configuration version."""
    metadata = {}
    for run_id in run_ids:
        for config in archive.list("configs", run_id=run_id):
            if not isinstance(config, dict) or not isinstance(config.get("values"), dict):
                continue
            registry = config["values"].get("registry") or {}
            config_id = config.get("id")
            for item in registry.get("items", ()):
                metadata[(run_id, config_id, item.get("id"))] = {
                    "name": item.get("name"),
                    "unit": item.get("display_unit") or item.get("unit"),
                    "kind": item.get("kind"),
                    "delta": item.get("kind") in ("sh", "sc", "approach", "temperature_difference"),
                }
            for formula in (registry.get("analysis") or {}).get("formulas", ()):
                metadata[(run_id, config_id, formula.get("key"))] = {
                    "name": formula.get("name"), "unit": formula.get("unit"),
                    "kind": "formula", "delta": bool(formula.get("difference")),
                }
    return metadata


def history_series(rows):
    """Group archive rows by run and configuration version, keeping invalid spans as NaN."""
    grouped = {}
    for run, config, channel, stamp, value, unit, valid, _ in rows:
        moment = datetime.fromisoformat(portable(stamp)).timestamp()
        grouped.setdefault((run, config, channel, unit), []).append(
            (moment, value if valid and value is not None else float("nan")))
    return grouped


def history_bucket_ms(width_seconds):
    """Downsample a history range to roughly 1200 pixels, never below one second."""
    return max(1000, int(float(width_seconds) * 1000 / 1200))


def history_gap_seconds(bucket_ms):
    """Missing-span threshold in seconds derived from the millisecond bucket size."""
    return max(2.0, float(bucket_ms) / 1000.0 * 3)


def history_append(buffer, key, points, gap):
    """Append points and insert NaN rows whenever the gap exceeds the threshold."""
    previous = None
    for stamp, value in sorted(points):
        if previous is not None and stamp - previous > gap:
            buffer.append(key, stamp, float("nan"))
        buffer.append(key, stamp, value)
        previous = stamp


def history_capacity(groups, gap):
    """Ring capacity must include the NaN rows inserted for missing spans."""
    capacity = 1
    for points in groups.values():
        stamps = sorted(stamp for stamp, _ in points)
        gaps = sum(1 for a, b in zip(stamps, stamps[1:]) if b - a > gap)
        capacity = max(capacity, len(stamps) + gaps)
    return capacity + 2


def human_bytes(value):
    value = float(value or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(value) < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{value:.0f} B"
        value /= 1024


def storage_statistics(page):
    """Aggregate archive capacities from segment metadata instead of walking the whole tree."""
    archive = Archive(page.root)
    segments = archive.list("segments") or []
    parquet = staging = 0
    pending = 0
    throughput = []
    for item in segments:
        parquet += int(item.get("bytes") or 0)
        csv_path = archive.path(item["csv"]) if item.get("csv") else None
        size = int(item.get("csv_bytes") or 0)
        if csv_path is not None and csv_path.exists():
            staging += size
        if item.get("status") != "verified":
            pending += 1
        first, last = item.get("first_at"), item.get("last_at")
        if first and last and size:
            start = datetime.fromisoformat(first)
            end = datetime.fromisoformat(last)
            seconds = (end - start).total_seconds()
            if seconds > 0:
                throughput.append((end.timestamp(), size, seconds))
    throughput.sort()
    recent = throughput[-10:]
    rate = sum(item[1] for item in recent) / sum(item[2] for item in recent) if recent else 0.0
    free = shutil.disk_usage(page.root).free
    legacy = 0
    if Path(page.legacy_root).exists():
        for base, _, files in os.walk(page.legacy_root):
            for name in files:
                if name.lower().endswith(".csv"):
                    try:
                        legacy += os.path.getsize(os.path.join(base, name))
                    except OSError:
                        continue
    preferences = page.preferences
    backup = "未設定"
    if preferences.onedrive and preferences.backup_directory:
        try:
            state, detail = backup_state(archive, Path(preferences.backup_directory).expanduser(),
                                         onedrive=True)
            backup = f"{state} · {detail}" if detail else state
        except (OSError, ValueError) as exc:
            backup = f"確認失敗 · {exc}"
    cleanable = 0
    if preferences.retention_mode != "full" and preferences.backup_directory and preferences.retention_days:
        try:
            candidates = cleanup_candidates(archive, Path(preferences.backup_directory).expanduser(),
                                            preferences.retention_days, mode=preferences.retention_mode)
            cleanable = sum(int(item.get("csv_bytes") or 0) for item in candidates)
        except (OSError, ValueError):
            cleanable = 0
    return {
        "parquet": parquet, "staging": staging, "legacy": legacy, "free": free,
        "rate": rate, "remaining": free / rate if rate > 0 else None,
        "pending": pending, "backup": backup,
        "cleanable": cleanable, "retention": preferences.retention_mode,
        "total": len(segments),
    }


class MeasurementPicker(QDialog):
    """Searchable, grouped, multi-select measurement chooser with persistent favorites."""

    def __init__(self, parent, metadata, current, favorites_path):
        super().__init__(parent)
        self.setWindowTitle("測点選択")
        self.resize(520, 560)
        self.metadata = metadata
        self.checked = set(current)
        self.settings = QSettings(str(favorites_path), QSettings.Format.IniFormat)
        self.favorites = set(self.settings.value("favorites", [], type=list))
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("名称・単位・ID で検索")
        self.search.textChanged.connect(self.populate)
        layout.addWidget(self.search)
        self.listing = QListWidget()
        self.listing.itemChanged.connect(self.item_changed)
        self.listing.itemDoubleClicked.connect(self.toggle_favorite)
        layout.addWidget(self.listing, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        clear = buttons.addButton("選択をクリア", QDialogButtonBox.ButtonRole.ResetRole)
        clear.clicked.connect(self.clear_selection)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.populate()

    def populate(self, text=""):
        self.listing.blockSignals(True)
        self.listing.clear()
        for identifier, meta in sorted(self.metadata.items(),
                                       key=lambda pair: (str(pair[1].get("kind")), pair[0])):
            label = f"{meta.get('name') or identifier} [{meta.get('unit') or '—'}] · {identifier}"
            if text and text.casefold() not in label.casefold():
                continue
            item = QListWidgetItem(("★ " if identifier in self.favorites else "") + label)
            item.setData(Qt.ItemDataRole.UserRole, identifier)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if identifier in self.checked else Qt.CheckState.Unchecked)
            item.setToolTip(str(meta.get("kind") or ""))
            self.listing.addItem(item)
        self.listing.blockSignals(False)

    def item_changed(self, item):
        identifier = item.data(Qt.ItemDataRole.UserRole)
        (self.checked.add if item.checkState() == Qt.CheckState.Checked else self.checked.discard)(identifier)

    def toggle_favorite(self, item):
        identifier = item.data(Qt.ItemDataRole.UserRole)
        (self.favorites.discard if identifier in self.favorites else self.favorites.add)(identifier)
        self.settings.setValue("favorites", sorted(self.favorites))
        text = item.text()
        item.setText(text[2:] if text.startswith("★ ") else "★ " + text)

    def clear_selection(self):
        self.checked.clear()
        self.listing.blockSignals(True)
        for row in range(self.listing.count()):
            self.listing.item(row).setCheckState(Qt.CheckState.Unchecked)
        self.listing.blockSignals(False)

    def chosen(self):
        return sorted(self.checked)


class ArchivePage(QWidget):
    def __init__(self, preferences_path, fallback, runtime, *, legacy_root=None, tr=None):
        super().__init__()
        self.tr = tr or (lambda key: key)
        self.preferences_path, self.runtime = preferences_path, runtime
        self.preferences = ArchivePreferences.load(preferences_path, fallback)
        self.root = Path(self.preferences.root).expanduser().resolve()
        self.legacy_root = Path(legacy_root or Path(fallback).parent).resolve()
        self.location_error = ""
        try:
            validate_locations((self.root, self.legacy_root),
                               self.preferences.backup_directory if self.preferences.onedrive else "")
        except ValueError as exc:
            self.location_error = str(exc)
        self.backup_job = False
        self.cloud_problem = ""
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="archive-workspace")
        self.work = None
        self.projects = {}
        self.token = None
        self.progress = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        actions = QHBoxLayout()
        self.project = QComboBox()
        self.project.addItem("全プロジェクト", "")
        self.project.currentIndexChanged.connect(self.project_changed)
        actions.addWidget(QLabel("プロジェクト"))
        actions.addWidget(self.project, 1)
        actions.addWidget(button("新規プロジェクト", self.new_project))
        actions.addWidget(button("名称・備考の編集", self.edit_project))
        actions.addWidget(button("更新", self.refresh))
        actions.addWidget(button("処理を取消", self.cancel))
        layout.addLayout(actions)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.history_panel(), "実験履歴・運転条件")
        self.tabs.addTab(self.query_panel(), "データ検索・エクスポート")
        self.tabs.addTab(self.maintenance_panel(), "保管・バックアップ")
        layout.addWidget(self.tabs)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setText(self.location_error)
        layout.addWidget(self.message)

        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.poll)
        self.backup_timer = QTimer(self, interval=self.preferences.backup_minutes * 60_000)
        self.backup_timer.timeout.connect(self.auto_backup)
        self.backup_timer.start()

    def history_panel(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        commands = QHBoxLayout()
        commands.addWidget(button("選択プロジェクトで記録", self.activate_project))
        commands.addWidget(button("記録中の条件を切替", self.new_condition))
        commands.addWidget(button("定常区間を追加・修正", self.new_interval))
        commands.addWidget(button("保存済み演算式を再計算", self.recalculate))
        commands.addStretch()
        layout.addLayout(commands)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        self.runs = table(("実験", "モード", "開始（ローカル）", "継続", "条件数", "データ量", "記録", "完全性"),
                          extended=True)
        self.runs.setMinimumHeight(90)
        for index, width in enumerate((245, 104, 165, 75, 70, 104, 120)):
            self.runs.setColumnWidth(index, width)
        self.runs.itemSelectionChanged.connect(self.read_run)
        splitter.addWidget(self.runs)
        self.context = QTabWidget()
        self.conditions = table(("運転条件", "開始（ローカル）", "終了（ローカル）", "設定・備考"), extended=True)
        self.intervals = table(("判定方法", "開始（ローカル）", "終了（ローカル）", "修正元・判定パラメータ"),
                               extended=True)
        self.configs = table(("構成バージョン", "有効時刻（ローカル）", "変更元"), extended=True)
        for panel in (self.conditions, self.intervals):
            for index, width in enumerate((180, 165, 165)):
                panel.setColumnWidth(index, width)
        for index, width in enumerate((280, 165)):
            self.configs.setColumnWidth(index, width)
        self.context.addTab(self.conditions, "運転条件")
        self.context.addTab(self.intervals, "定常区間")
        self.configs.itemDoubleClicked.connect(lambda *_: self.read_config())
        self.context.addTab(self.configs, "構成バージョン")
        self.context.setMinimumHeight(90)
        splitter.addWidget(self.context)
        splitter.setSizes([220, 160])
        layout.addWidget(splitter)
        return page

    def query_panel(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        grid = QGridLayout()
        self.filters = {title: QLineEdit() for title in ("測定 ID", "機器 ID", "データ出所")}
        for col, (title, widget) in enumerate(self.filters.items()):
            grid.addWidget(QLabel(title), 0, col)
            widget.setPlaceholderText("複数はカンマ区切り")
            grid.addWidget(widget, 1, col)
        self.time_limited = QCheckBox("時間範囲")
        self.start, self.end = self.time_editor(), self.time_editor()
        self.start.setDateTime(QDateTime.currentDateTime().addDays(-1))
        grid.addWidget(self.time_limited, 2, 0)
        grid.addWidget(self.start, 2, 1)
        grid.addWidget(self.end, 2, 2)
        self.kind = QComboBox()
        for label, value in (("全分類", ""), ("原始測定", "raw"), ("演算", "calculated"),
                             ("制御", "control"), ("イベント", "events"), ("無効遷移", "status")):
            self.kind.addItem(label, value)
        self.valid = QComboBox()
        for label, value in (("有効性すべて", None), ("有効のみ", True), ("無効のみ", False)):
            self.valid.addItem(label, value)
        self.stable_only = QCheckBox("定常区間のみ")
        grid.addWidget(self.kind, 3, 0)
        grid.addWidget(self.valid, 3, 1)
        grid.addWidget(self.stable_only, 3, 2)
        layout.addLayout(grid)

        controls = QHBoxLayout()
        self.bucket = QComboBox()
        for label, value in (("生データ", None), ("500 ms", 500), ("1 秒", 1000), ("5 秒", 5000),
                             ("10 秒", 10000), ("1 分", 60000), ("任意幅", -1)):
            self.bucket.addItem(label, value)
        controls.addWidget(button("検索", self.search))
        controls.addWidget(button("測点選択", self.choose_measurements))
        controls.addWidget(button("トレンド", self.history_plot))
        controls.addStretch()
        controls.addWidget(QLabel("出力時間幅"))
        controls.addWidget(self.bucket)
        controls.addWidget(button("CSV・Excel・Parquet 出力", self.save_export))
        layout.addLayout(controls)
        self.output = QTabWidget()
        self.preview = table(("観測時刻", "実験 ID", "条件 ID", "構成 ID", "測定 ID", "機器", "値", "単位", "出所",
                              "有効", "理由"))
        self.preview.itemDoubleClicked.connect(self.show_preview_details)
        self.history_host = QWidget()
        self.history_layout = QVBoxLayout(self.history_host)
        self.history_layout.setContentsMargins(0, 0, 0, 0)
        self.history_trend = None
        self.output.addTab(self.preview, "検索結果")
        self.output.addTab(self.history_host, "履歴トレンド")
        layout.addWidget(self.output, 1)
        return page

    def refresh_storage_stats(self):
        self.storage_stats.setText("容量を集計中…")
        self.launch(lambda token: storage_statistics(self), self.show_storage_stats, refresh_after=False)

    def show_storage_stats(self, stats):
        remaining = (f"{stats['remaining'] / 3600:.1f} 時間" if stats["remaining"] is not None
                     else "算出不可（記録実績なし）")
        self.storage_stats.setText(
            f"Parquet: {human_bytes(stats['parquet'])} / 暫定CSV: {human_bytes(stats['staging'])} / "
            f"旧CSV: {human_bytes(stats['legacy'])}\n"
            f"空き容量: {human_bytes(stats['free'])} / 記録速度: {human_bytes(stats['rate'])}/s / "
            f"記録可能(暫定CSV速度基準): {remaining}\n"
            f"待封存ブロック: {stats['pending']} / {stats['total']} / 保留方針: {stats['retention']}\n"
            f"OneDrive バックアップ: {stats['backup']} / 整理可能CSV: {human_bytes(stats['cleanable'])}"
        )

    def maintenance_panel(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.storage = QLabel(str(self.root))
        self.storage.setWordWrap(True)
        layout.addWidget(self.storage)
        self.storage_stats = QLabel("容量統計は未取得です。")
        self.storage_stats.setWordWrap(True)
        self.storage_stats.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.storage_stats)
        layout.addWidget(button("容量統計を更新", self.refresh_storage_stats),
                         alignment=Qt.AlignmentFlag.AlignLeft)
        self.auto_status = QLabel("バックアップ待ち")
        self.auto_status.setWordWrap(True)
        layout.addWidget(self.auto_status)
        for label, handler in (
            ("今すぐ封存ブロックをバックアップ", lambda: self.auto_backup(force=True)),
            ("OneDrive から取得したバックアップを検証", self.verify_cloud),
            ("OneDrive クライアントの同期エラーを記録", self.note_cloud_problem),
            ("検証済み暫定 CSV の整理", self.cleanup),
            ("装置・熱交換器・圧力基準の記録設定", self.apparatus),
            ("保管先・分割・自動バックアップ設定", self.settings),
            ("実験の検証済みバックアップを作成", self.make_backup),
            ("バックアップを新しいローカルフォルダーに復元", self.restore_backup),
            ("中断した記録を検査・復旧", lambda: self.launch(lambda _: recover_archive(self.root))),
            ("保存ファイルから索引を再構築", lambda: self.launch(lambda token: rebuild_archive(self.root, check=token.check))),
            ("旧 CSV 実験フォルダーを取り込む", self.legacy),
        ):
            control = button(label, handler)
            layout.addWidget(control, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return page

    @staticmethod
    def time_editor():
        edit = QDateTimeEdit(QDateTime.currentDateTime(), calendarPopup=True)
        edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        return edit

    def start_recovery(self):
        self.launch(lambda _: recover_archive(self.root),
                    lambda messages: self.message.setText(f"復旧結果 {len(messages)} 件 · recovery.json") if messages else None,
                    refresh_after=True, display=False)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.work:
            self.refresh()

    def launch(self, task, handler=None, *, refresh_after=True, display=True):
        if self.location_error:
            self.message.setText(self.location_error)
            return
        if self.work:
            if display:
                self.message.setText("別のデータ処理を実行中です。")
            return
        self.token = Cancellation()
        self.progress = None
        self.work = self.executor.submit(task, self.token), handler, refresh_after
        self.timer.start()
        if display:
            self.message.setText("データ処理中…")

    def poll(self):
        if not self.work:
            return
        future, callback, refresh_after = self.work
        if not future.done():
            if self.progress:
                done, total = self.progress
                self.message.setText(f"バックアップ中 {done} / {total}")
            return
        self.work = self.token = None
        self.timer.stop()
        try:
            result = future.result()
            if callback:
                callback(result)
            else:
                self.message.setText("完了" + (f" · {result}" if result else ""))
        except CancelledError:
            self.message.setText("処理を取り消しました。")
        except Exception as exc:
            self.message.setText(str(exc))
            if self.backup_job:
                self.auto_status.setText(f"バックアップ異常 · {exc}")
        self.backup_job = False
        if refresh_after and self.isVisible():
            self.refresh()

    def cancel(self):
        if self.token:
            self.token.cancel()

    def refresh(self):
        project = self.project.currentData()
        preferences, legacy_root = self.preferences, self.legacy_root

        def read(_):
            archive = Archive(self.root)
            count = {}
            for condition in archive.list("conditions"):
                run_id = condition["run_id"]
                count[run_id] = count.get(run_id, 0) + 1
            sizes, statuses = {}, {}
            for segment in archive.list("segments"):
                run_id = segment["run_id"]
                try:
                    size = archive.path(segment["csv"]).stat().st_size
                except FileNotFoundError:
                    size = 0
                sizes[run_id] = sizes.get(run_id, 0) + segment.get("bytes", 0) + size
                statuses.setdefault(run_id, set()).add(segment["status"])
            rows = []
            for run in sorted(archive.list("runs", project_id=project), key=lambda item: item["start"], reverse=True):
                identifier = run["id"]
                duration = int((datetime.fromisoformat(run["end"] or utc()) -
                                datetime.fromisoformat(run["start"])).total_seconds())
                rows.append((identifier, (run["name"], run["mode"], local_time(run["start"]), f"{duration:,} s",
                                          count.get(identifier, 0), f"{sizes.get(identifier, 0) / 1048576:.1f} MiB",
                                          run["status"], ", ".join(sorted(statuses.get(identifier, set()))) or "—")))
            backup_folder = (mirror_location(archive, preferences.backup_directory)
                             if preferences.backup_directory else None)
            return archive.list("projects"), rows, archive.capacity(
                legacy_root=legacy_root, backup_root=backup_folder, legacy_output=preferences.retention_mode != "parquet",
            )

        def finished(data):
            projects, records, capacity = data
            self.projects = {item["id"]: item for item in projects}
            self.project.blockSignals(True)
            self.project.clear()
            self.project.addItem("全プロジェクト", "")
            for item in projects:
                self.project.addItem(item["name"], item["id"])
            self.project.setCurrentIndex(max(0, self.project.findData(project)))
            self.project.blockSignals(False)
            self.runs.blockSignals(True)
            set_rows(self.runs, records)
            self.runs.blockSignals(False)
            remaining = capacity["remaining_hours"]
            estimate = f"{remaining:.0f} 時間（終了済み実験から推定）" if remaining else "—"
            free = capacity["free_bytes"]
            alert = " · 空き容量注意" if free < 2 * self.preferences.rotation.reserve else ""
            sizes = " · ".join(f"{label} {capacity[key] / 2**20:.1f} MiB" for label, key in (
                ("旧 CSV", "legacy_bytes"), ("暫定 CSV", "staging_bytes"), ("Parquet", "parquet_bytes"),
                ("出力・結果", "export_bytes"), ("バックアップ", "backup_bytes"),
            ))
            self.storage.setText(f"{self.root}\n空き {free / 2**30:.2f} GiB · 残り目安 {estimate}{alert}\n{sizes}")

        self.launch(read, finished, refresh_after=False, display=False)

    def project_changed(self):
        if self.isVisible():
            self.refresh()

    def new_project(self):
        values = edit_values(self, "新規プロジェクト", {"name": "名称", "notes": "備考"})
        if values and values.get("name"):
            self.launch(lambda _: Archive(self.root).project(values["name"], values.get("notes", "")),
                        lambda item: self.message.setText(f"{item['name']} を作成しました。"))

    def edit_project(self):
        identifier = self.project.currentData()
        if not identifier or identifier not in self.projects:
            self.message.setText("プロジェクトを 1 件選択してください。")
            return
        values = edit_values(self, "プロジェクトの編集", {"name": "名称", "notes": "備考"},
                             self.projects[identifier])
        if values and values.get("name"):
            self.launch(lambda _: Archive(self.root).rename_project(identifier, values["name"], values.get("notes", "")),
                        lambda project: self.message.setText(f"{project['name']} を更新しました。"))

    def activate_project(self):
        runtime = self.runtime()
        if runtime:
            identifier = self.project.currentData() or DEFAULT_PROJECT
            if self.runtime_action("archive_options", identifier, self.preferences.rotation):
                self.preferences = replace(self.preferences, project_id=identifier)
                atomic_json(self.preferences_path, asdict(self.preferences))

    def new_condition(self):
        values = edit_values(self, "記録中の運転条件を切替", CONDITION_FIELDS)
        if values and values.get("name"):
            try:
                for key in ("oa_temperature_c", "oa_humidity_percent", "ra_temperature_c",
                            "ra_humidity_percent", "target_sa_temperature_c", "target_sh_k",
                            "target_sa_airflow_m3h", "target_ea_airflow_m3h", "compressor_hz", "charge_kg"):
                    if key in values:
                        value = float(values[key])
                        if not isfinite(value) or "humidity" in key and not 0 <= value <= 100:
                            raise ValueError(f"{CONDITION_FIELDS[key]} の数値が不正です。")
                        values[key] = value
            except ValueError as exc:
                self.message.setText(str(exc))
                return
            self.runtime_action("archive_condition", values)

    def runtime_action(self, name, *args):
        runtime = self.runtime()
        if runtime:
            try:
                runtime.invoke(name, *args)
                self.message.setText("設定を適用しました。")
                return True
            except (OSError, ValueError) as exc:
                self.message.setText(str(exc))
        else:
            self.message.setText("実験エンジンが起動していません。")
        return False

    def read_run(self):
        ids = get_selection(self.runs)
        if not ids:
            return

        def load(_):
            archive = Archive(self.root)
            tables = ("conditions", "intervals", "configs")
            return [[item for identifier in ids for item in archive.list(table_name, run_id=identifier)]
                    for table_name in tables]

        def render(data):
            if ids != get_selection(self.runs):
                self.read_run()
                return
            conditions, intervals, configs = data
            set_rows(self.conditions, [(item["id"], (item["values"].get("name"), local_time(item["start"]),
                     local_time(item["end"]), json.dumps(item["values"], ensure_ascii=False))) for item in conditions])
            set_rows(self.intervals, [(item["id"], (item["method"], local_time(item["start"]), local_time(item["end"]),
                     f"{item.get('revises') or ''} {json.dumps(item['parameters'], ensure_ascii=False)}"))
                     for item in intervals])
            set_rows(self.configs, [(item["id"], (item["id"], local_time(item["effective"]), item["previous"]))
                                    for item in configs])

        self.launch(load, render, refresh_after=False, display=False)

    def read_config(self):
        identifiers = get_selection(self.configs)
        if not identifiers:
            return

        def load(_):
            archive = Archive(self.root)
            current = archive.get("configs", identifiers[0])
            previous = archive.get("configs", current["previous"]) if current["previous"] else None
            return current, previous

        def render(data):
            current, previous = data
            dialog = QDialog(self)
            dialog.setWindowTitle("構成バージョンの詳細")
            layout = QVBoxLayout(dialog)
            text = QPlainTextEdit(json.dumps({"current": current, "previous": previous}, ensure_ascii=False, indent=2))
            text.setReadOnly(True)
            layout.addWidget(text)
            dialog.resize(700, 480)
            dialog.exec()

        self.launch(load, render, refresh_after=False)

    def recalculate(self):
        runs, configs = get_selection(self.runs), get_selection(self.configs)
        if len(runs) != 1 or len(configs) != 1:
            self.message.setText("実験と構成バージョンを各 1 件選択してください。")
            return
        key, accepted = QInputDialog.getText(self, "保存済み演算式を再計算", "演算式の ID")
        if accepted and key.strip():
            selection = self.selection()
            self.launch(lambda token: recalculate_formula(Archive(self.root), runs[0], configs[0], key.strip(),
                                                          selection, cancel=token),
                        lambda result: self.message.setText(f"{result['settings']['valid_rows']:,} 件を再計算 · {result['path']}"),
                        refresh_after=False)

    def new_interval(self):
        runs, intervals = get_selection(self.runs), get_selection(self.intervals)
        if len(runs) != 1:
            self.message.setText("実験を 1 件選択してください。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("定常区間の登録・修正")
        form = QFormLayout(dialog)
        start, end = self.time_editor(), self.time_editor()
        start.setDateTime(end.dateTime().addSecs(-60))
        note = QLineEdit()
        form.addRow("開始（ローカル）", start)
        form.addRow("終了（ローカル）", end)
        form.addRow("備考", note)
        confirm = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        confirm.accepted.connect(dialog.accept)
        confirm.rejected.connect(dialog.reject)
        form.addRow(confirm)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            first, last = (utc(field.dateTime().toPython().astimezone()) for field in (start, end))
            details = {"notes": note.text()}

            def save(_):
                archive = Archive(self.root)
                return archive.interval(archive.get("runs", runs[0]), first, last, "manual", details,
                                        revises=intervals[0] if len(intervals) == 1 else None)

            self.launch(save, lambda _: self.read_run(), refresh_after=False)

    def selection(self):
        values = [tuple(entry.strip() for entry in widget.text().split(",") if entry.strip())
                  for widget in self.filters.values()]
        project, kind = self.project.currentData(), self.kind.currentData()
        start, end = (tuple(utc(field.dateTime().toPython().astimezone()) for field in (self.start, self.end))
                      if self.time_limited.isChecked() else (None, None))
        return HistoryFilter(project_ids=(project,) if project else (), run_ids=get_selection(self.runs),
                             condition_ids=get_selection(self.conditions), config_ids=get_selection(self.configs),
                             interval_ids=get_selection(self.intervals) if self.stable_only.isChecked() else (),
                             measurements=values[0], device_ids=values[1], sources=values[2],
                             kinds=(kind,) if kind else (), start=start, end=end,
                             stable_only=self.stable_only.isChecked(), valid=self.valid.currentData())

    def search(self):
        selection = self.selection()

        def query(token):
            with token.database() as db:
                return raw_query(db, Archive(self.root), selection, COLUMNS, limit=501).fetchall()

        def render(rows):
            self._preview_rows = rows[:500]
            display = []
            for row in self._preview_rows:
                values = list(row)
                values[0] = local_time(portable(values[0]))
                display.append((None, tuple(values)))
            set_rows(self.preview, display)
            for index, row in enumerate(self._preview_rows):
                for column in (1, 2, 3):
                    item = self.preview.item(index, column)
                    if item is not None:
                        item.setText(str(row[column])[:8])
                        item.setToolTip(str(row[column]))
            self.output.setCurrentIndex(0)
            self.message.setText("最初の 500 件を表示中" if len(rows) > 500 else f"{len(rows)} 件")

        self.launch(query, render, refresh_after=False)

    def choose_measurements(self):
        selection = self.selection()
        if not selection.run_ids:
            self.message.setText("先に実験を選択してください。")
            return
        metadata = {}
        for (run, config, measurement), meta in history_metadata(Archive(self.root), selection.run_ids).items():
            metadata.setdefault(measurement, meta)
        if not metadata:
            self.message.setText("選択した実験の構成情報に測点がありません。")
            return
        current = {item.strip() for item in self.filters["測定 ID"].text().split(",") if item.strip()}
        picker = MeasurementPicker(self, metadata, current,
                                   Path(self.preferences_path).with_suffix(".favorites.ini"))
        if picker.exec() == QDialog.DialogCode.Accepted:
            chosen = picker.chosen()
            self.filters["測定 ID"].setText(",".join(chosen))
            self.message.setText(f"{len(chosen)} 測点を選択しました。" if chosen else "測点の選択をクリアしました。")
        picker.deleteLater()

    def show_preview_details(self, row, _column=0):
        rows = getattr(self, "_preview_rows", [])
        if not (0 <= row < len(rows)):
            return
        values = rows[row]
        text = "\n".join(f"{title}: {value}" for title, value in zip(COLUMNS, values))
        dialog = QDialog(self)
        dialog.setWindowTitle("測定行の詳細")
        dialog.resize(520, 420)
        layout = QVBoxLayout(dialog)
        body = QPlainTextEdit(text)
        body.setReadOnly(True)
        layout.addWidget(body)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy = buttons.addButton("全体をコピー", QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(text))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    def history_plot(self):
        selection = self.selection()
        if not selection.measurements or not selection.start or not selection.end:
            self.message.setText("測定 ID と時間範囲を指定してください。")
            return
        width = (datetime.fromisoformat(selection.end) - datetime.fromisoformat(selection.start)).total_seconds()
        bucket_ms = history_bucket_ms(width)

        def query(token):
            archive = Archive(self.root)
            with token.database() as db:
                rows = trend_query(db, archive, selection, bucket_ms).fetchall()
                event_selection = replace(selection, kinds=("events",), measurements=())
                events = raw_query(db, archive, event_selection,
                                   ("run_id", "measurement_id", "observed_at", "payload", "reason")).fetchall()
            all_intervals = [item for run in selection.run_ids
                             for item in archive.list("intervals", run_id=run)]
            superseded = {item["revises"] for item in all_intervals if item.get("revises")}
            intervals = [item for item in all_intervals
                         if item["id"] not in superseded
                         and item["start"] < selection.end and item["end"] > selection.start]
            return rows, events, intervals, history_metadata(archive, selection.run_ids)

        def render(result):
            rows, events, intervals, metadata = result
            groups = history_series(rows)
            while self.history_layout.count():
                item = self.history_layout.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            self.history_trend = None
            if not groups:
                self.message.setText("指定範囲にデータがありません。")
                self.output.setCurrentIndex(0)
                return
            variables, difference_keys, keys = {}, set(), {}
            versions = {}
            for run, config, channel, unit in groups:
                versions[(run, channel)] = versions.get((run, channel), 0) + 1
            for index, (run, config, channel, unit) in enumerate(groups):
                meta = metadata.get((run, config, channel))
                display_unit, transform, delta = history_display(channel, unit, meta)
                key = f"{index}:{run}:{config}:{channel}"
                suffix = f" · {config[:8]}" if versions.get((run, channel), 0) > 1 else ""
                variables[key] = (f"{history_label(channel, meta)} [{display_unit}] · {run[:8]}{suffix}",
                                  display_unit, transform)
                keys[(run, config, channel, unit)] = key
                if delta:
                    difference_keys.add(key)

            def appended(points):
                ordered = sorted(points)
                stamps = [stamp for stamp, _ in ordered]
                steps = sorted(b - a for a, b in zip(stamps, stamps[1:]) if b > a)
                gap = max(2.0, steps[len(steps) // 2] * 3) if steps else 2.0
                gaps = sum(1 for a, b in zip(stamps, stamps[1:]) if b - a > gap)
                return len(ordered) + gaps

            gap = history_gap_seconds(bucket_ms)
            capacity = history_capacity(groups, gap)
            trend = TrendPage(self.tr, variables, capacity=capacity, initial=tuple(variables),
                              difference_keys=difference_keys)
            trend.span.setCurrentIndex(max(0, trend.span.findData(0)))
            for group, points in groups.items():
                history_append(trend.buffer, keys[group], points, gap)
            self.history_trend = trend
            self.history_layout.addWidget(trend)
            for run, name, stamp, payload, reason in events:
                detail = reason or ""
                if payload:
                    try:
                        body = json.loads(payload)
                        detail = (body.get("note") or body.get("reason") or payload
                                  if isinstance(body, dict) else str(payload))
                    except (TypeError, ValueError):
                        detail = str(payload)
                trend.events.add(datetime.fromisoformat(portable(stamp)).timestamp(),
                                 EVENT_CATEGORY.get(name, "control"), name, detail)
            for interval in intervals:
                start = datetime.fromisoformat(portable(interval["start"])).timestamp()
                end = datetime.fromisoformat(portable(interval["end"])).timestamp()
                trend.events.add(start, "stability", "定常区間 開始", interval.get("method", ""))
                trend.events.add(end, "stability", "定常区間 終了", "")
            trend.set_channels(tuple(variables))
            trend.graph.event_signature = None
            trend.draw()
            self.output.setCurrentIndex(1)
            self.message.setText(f"{len(rows):,} 点 · バケット内の極値を表示")

        self.launch(query, render, refresh_after=False)

    def save_export(self):
        selection = self.selection()
        interval = self.bucket.currentData()
        if interval == -1:
            interval, ok = QInputDialog.getInt(self, "時間幅", "ミリ秒", 1000, 1, 86_400_000)
            if not ok:
                return
        if interval and not selection.measurements:
            self.message.setText("横表には測定 ID を指定してください。")
            return
        path, selected_format = QFileDialog.getSaveFileName(self, "データ出力", "",
                                                            "CSV (*.csv);;Excel (*.xlsx);;Parquet (*.parquet)")
        if not path:
            return
        destination = Path(path)
        if not destination.suffix:
            destination = destination.with_suffix(selected_format.split("*", 1)[1].rstrip(")"))

        def save(token):
            archive = Archive(self.root)
            scope = {"filter": filter_document(selection), "interval_ms": interval, "format": destination.suffix}
            count = export(archive, selection, destination, channels=selection.measurements,
                           interval_ms=interval, cancel=token)
            for run_id in selection.run_ids:
                archive.result(archive.get("runs", run_id), {**scope, "rows": count}, destination.name)
            return count

        self.launch(save, lambda count: self.message.setText(f"{count:,} 行を出力しました。"), refresh_after=False)

    def settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("実験データ保管設定")
        form = QFormLayout(dialog)
        old = self.preferences
        root, destination = QLineEdit(old.root), QLineEdit(old.backup_directory)
        seconds, megabytes = QLineEdit(str(old.seconds)), QLineEdit(str(old.megabytes))
        interval = QLineEdit(str(old.backup_minutes))
        retention = QLineEdit(str(old.retention_days or ""))
        retention.setPlaceholderText("空欄は永久保管 · 例 1 / 3 / 7")
        mode = QComboBox()
        for code, label in (("full", "完全保管"), ("parquet", "Parquet 正式保管"),
                            ("parquet_csv", "Parquet 正式保管 ＋ 旧 CSV 互換出力")):
            mode.addItem(label, code)
        mode.setCurrentIndex(mode.findData(old.retention_mode))
        enabled, onedrive = QCheckBox(), QCheckBox()
        enabled.setChecked(old.backup_automatically)
        onedrive.setChecked(old.onedrive)
        for label, widget in (
            ("ローカル保管先（再起動で反映）", root), ("分割秒数", seconds), ("暫定 CSV 分割 MiB", megabytes),
            ("保管モード", mode), ("暫定 CSV の最低保持日数", retention),
            ("承認済みバックアップ先", destination), ("OneDrive 同期先として使用", onedrive),
            ("自動バックアップ", enabled), ("バックアップ間隔（分）", interval),
        ):
            form.addRow(label, widget)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        controls.accepted.connect(dialog.accept)
        controls.rejected.connect(dialog.reject)
        form.addRow(controls)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            options = replace(old, root=root.text().strip(), backup_directory=destination.text().strip(),
                              backup_automatically=enabled.isChecked(), onedrive=onedrive.isChecked(),
                              seconds=int(seconds.text()), megabytes=int(megabytes.text()),
                              retention_mode=mode.currentData(), backup_minutes=int(interval.text()),
                              retention_days=int(retention.text()) if retention.text().strip() else None)
            validate_locations((options.root, self.legacy_root),
                               options.backup_directory if options.onedrive else "")
            if options.backup_directory and not Path(options.backup_directory).expanduser().is_dir():
                raise ValueError("既存のバックアップフォルダーを指定してください。")
            if (options.rotation, options.retention_mode) != (old.rotation, old.retention_mode):
                if not self.runtime_action("archive_options", options.project_id, options.rotation, options.retention_mode):
                    return
            atomic_json(self.preferences_path, asdict(options))
        except (OSError, ValueError) as exc:
            self.message.setText(str(exc))
            return
        self.preferences = options
        self.backup_timer.start(options.backup_minutes * 60_000)
        self.message.setText("保存しました。保管先の変更は再起動後に反映されます。")

    def apparatus(self):
        labels = {"apparatus_id": "装置番号", "apparatus_version": "装置バージョン", "heat_exchangers": "熱交換器仕様",
                  "passes": "Pass 構成", "pressure_reference": "圧力基準・単位", "notes": "装置備考"}
        values = edit_values(self, "実験装置の記録設定", labels, self.preferences.apparatus)
        if values is not None and self.runtime_action("archive_apparatus", values):
            self.preferences = replace(self.preferences, apparatus=values)
            atomic_json(self.preferences_path, asdict(self.preferences))

    def make_backup(self):
        directory = QFileDialog.getExistingDirectory(self, "承認済みバックアップ先",
                                                      self.preferences.backup_directory)
        if directory:
            ids = get_selection(self.runs)
            self.launch(lambda token: backup(Archive(self.root), directory, ids, check=token.check,
                                            progress=self.set_progress))

    def restore_backup(self):
        source = QFileDialog.getExistingDirectory(self, "検証済みバックアップを選択")
        if not source:
            return
        destination, accepted = QInputDialog.getText(self, "ローカル復元先", "新規フォルダーのパス")
        if accepted and destination:
            try:
                validate_locations((destination,), self.preferences.backup_directory if self.preferences.onedrive else "")
            except ValueError as exc:
                self.message.setText(str(exc))
                return
            self.launch(lambda token: restore(source, destination, check=token.check))

    def set_progress(self, done, total):
        self.progress = done, total

    def auto_backup(self, *, force=False):
        options = self.preferences
        directory = options.backup_directory
        if self.location_error or self.work or not directory or not (options.backup_automatically or force):
            if force:
                self.message.setText("バックアップ先と現在の処理状態を確認してください。")
            return

        def automatic(token):
            if not Path(directory).expanduser().is_dir():
                raise OSError("バックアップ先が利用できません。")
            archive = Archive(self.root)
            warning = onedrive_warning() if options.onedrive else ""
            mirror_sealed(archive, Path(directory).expanduser(), check=token.check, progress=self.set_progress,
                          recheck=force)
            state, _ = backup_state(archive, Path(directory).expanduser(), onedrive=options.onedrive)
            return state, warning

        def completed(result):
            state, warning = result
            labels = {"pending": "バックアップ待ち（封存ブロックなし）", "local": "ローカルコピー完了",
                      "cloud_pending": "ローカルコピー完了 · クラウド同期の確認待ち",
                      "verified": "OneDrive バックアップ検証済み"}
            details = " / ".join(filter(None, (warning, self.cloud_problem)))
            self.auto_status.setText(labels[state] + (f" · バックアップ異常 {details}" if details else ""))
            self.message.clear()

        self.auto_status.setText("バックアップ待ち · 封存ブロックを検査中")
        self.backup_job = True
        self.launch(automatic, completed, refresh_after=False, display=False)

    def note_cloud_problem(self):
        issue, accepted = QInputDialog.getText(self, "OneDrive 同期エラー",
                                               "クライアントが表示したエラー（空欄で解除）", text=self.cloud_problem)
        if accepted:
            self.cloud_problem = issue.strip()
            self.auto_status.setText(f"バックアップ異常 · {self.cloud_problem}" if self.cloud_problem
                                     else "クラウド同期の確認待ち")

    def verify_cloud(self):
        options = self.preferences
        if not options.onedrive or not options.backup_directory:
            self.message.setText("OneDrive のバックアップ先を設定してください。")
            return
        download = QFileDialog.getExistingDirectory(self, "OneDrive Web から取得したバックアップを選択")
        if not download:
            return
        confirmation = "このフォルダーは OneDrive Web から別のローカルフォルダーに取得したものですか？"
        if QMessageBox.question(self, "クラウドバックアップの出所を確認", confirmation,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.launch(lambda token: cloud_receipt(Archive(self.root), options.backup_directory, download,
                                                   check=token.check),
                        self.cloud_verified, refresh_after=False)

    def cloud_verified(self, _):
        self.cloud_problem = ""
        self.message.clear()
        self.auto_status.setText("OneDrive バックアップ検証済み")

    def cleanup(self):
        options = self.preferences
        if options.retention_mode == "full" or not options.onedrive or not options.retention_days:
            self.message.setText("Parquet 正式保管・保持日数・OneDrive バックアップを設定してください。")
            return
        runtime = self.runtime()
        if runtime and (runtime.snapshot["record"]["state"] != "idle" or runtime.snapshot["record"]["finalizing"]):
            self.message.setText("記録と封存の終了後に整理できます。")
            return

        def review(items):
            if not items:
                self.message.setText("整理できる検証済みの暫定 CSV はありません。")
                return
            size = sum(item["csv_bytes"] for item in items) / 2**20
            question = (f"確認済み OneDrive コピーと検証済み Parquet がある暫定 CSV {len(items)} 件"
                        f"（{size:.1f} MiB）を、このコンピューターから削除しますか？")
            if QMessageBox.question(self, "暫定 CSV の削除を承認", question,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                self.message.setText("整理を取り消しました。")
                return
            identifiers = tuple(item["id"] for item in items)
            self.launch(lambda token: cleanup_staging(Archive(self.root), options.backup_directory,
                                                       options.retention_days, identifiers,
                                                       mode=options.retention_mode, authorized=True,
                                                       check=token.check),
                        lambda count: self.message.setText(f"暫定 CSV {count} 件を整理しました。"))

        self.launch(lambda _: cleanup_candidates(Archive(self.root), options.backup_directory, options.retention_days,
                                                  mode=options.retention_mode), review, refresh_after=False)

    def legacy(self):
        source = QFileDialog.getExistingDirectory(self, "旧 ThermoLab 実験フォルダー")
        if source:
            project = self.project.currentData() or DEFAULT_PROJECT
            self.launch(lambda token: import_legacy(Archive(self.root), source, project,
                                                    check=token.check),
                        lambda result: self.message.setText(f"{result['name']} を取り込みました。"))

    def close_worker(self):
        self.cancel()
        self.executor.shutdown(wait=False, cancel_futures=True)
