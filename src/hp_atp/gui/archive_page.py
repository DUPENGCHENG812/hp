"""Experiment project, history, conditions and archive maintenance workspace."""

import json
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from math import isfinite
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QDateTime, QItemSelectionModel, Qt, QTimer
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
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from hp_atp.storage.archive import Archive, atomic_json, utc
from hp_atp.storage.archive_analysis import recalculate_formula
from hp_atp.storage.archive_maintenance import (
    backup,
    import_legacy,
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

    def __post_init__(self):
        if not isinstance(self.root, str) or not self.root.strip():
            raise ValueError("保管先を設定してください。")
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


class ArchivePage(QWidget):
    def __init__(self, preferences_path, fallback, runtime):
        super().__init__()
        self.preferences_path, self.runtime = preferences_path, runtime
        self.preferences = ArchivePreferences.load(preferences_path, fallback)
        self.root = Path(self.preferences.root).expanduser().resolve()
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
        layout.addWidget(self.message)

        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.poll)
        self.backup_timer = QTimer(self, interval=60_000)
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
        self.runs = table(("実験", "モード", "開始（ローカル）", "継続", "条件数", "データ量", "記録", "完全性"),
                          extended=True)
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
        splitter.addWidget(self.context)
        splitter.setSizes([360, 200])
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
        controls.addWidget(button("トレンド", self.history_plot))
        controls.addStretch()
        controls.addWidget(QLabel("出力時間幅"))
        controls.addWidget(self.bucket)
        controls.addWidget(button("CSV・Excel・Parquet 出力", self.save_export))
        layout.addLayout(controls)
        self.output = QTabWidget()
        self.preview = table(("観測時刻", "実験 ID", "条件 ID", "構成 ID", "測定 ID", "機器", "値", "単位", "出所",
                              "有効", "理由"))
        self.plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem(orientation="bottom")})
        self.plot.setBackground("w")
        self.plot.showGrid(x=True, y=True, alpha=.12)
        for name in ("left", "bottom"):
            axis = self.plot.getAxis(name)
            axis.setPen("#748398")
            axis.setTextPen("#3e526a")
        self.plot.getAxis("left").setWidth(94)
        self.plot.addLegend(labelTextColor="#334761")
        self.output.addTab(self.preview, "検索結果")
        self.output.addTab(self.plot, "履歴トレンド")
        layout.addWidget(self.output, 1)
        return page

    def maintenance_panel(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.storage = QLabel(str(self.root))
        self.storage.setWordWrap(True)
        layout.addWidget(self.storage)
        self.auto_status = QLabel()
        self.auto_status.setWordWrap(True)
        layout.addWidget(self.auto_status)
        for label, handler in (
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
        if refresh_after and self.isVisible():
            self.refresh()

    def cancel(self):
        if self.token:
            self.token.cancel()

    def refresh(self):
        project = self.project.currentData()

        def read(_):
            archive = Archive(self.root)
            count = {}
            for condition in archive.list("conditions"):
                run_id = condition["run_id"]
                count[run_id] = count.get(run_id, 0) + 1
            sizes, statuses = {}, {}
            for segment in archive.list("segments"):
                run_id = segment["run_id"]
                size = segment.get("csv_bytes")
                if size is None:
                    spool = archive.path(segment["csv"])
                    try:
                        size = spool.stat().st_size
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
            return archive.list("projects"), rows, archive.capacity()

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
            self.storage.setText(f"{self.root}\n空き {free / 2**30:.2f} GiB · アーカイブ保管 "
                                 f"{capacity['archived_bytes'] / 2**20:.1f} MiB · 残り目安 {estimate}{alert}")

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
            set_rows(self.preview, [(None, (local_time(portable(row[0])), *row[1:])) for row in rows[:500]])
            self.output.setCurrentIndex(0)
            self.message.setText("最初の 500 件を表示中" if len(rows) > 500 else f"{len(rows)} 件")

        self.launch(query, render, refresh_after=False)

    def history_plot(self):
        selection = self.selection()
        if not selection.measurements or not selection.start or not selection.end:
            self.message.setText("測定 ID と時間範囲を指定してください。")
            return
        width = (datetime.fromisoformat(selection.end) - datetime.fromisoformat(selection.start)).total_seconds()
        bucket = max(1, int(width * 1000 / 1000))

        def query(token):
            with token.database() as db:
                return trend_query(db, Archive(self.root), selection, bucket).fetchall()

        def render(rows):
            self.plot.clear()
            groups = {}
            for run, channel, stamp, value, unit, valid, _ in rows:
                x, y = groups.setdefault((run, channel, unit), ([], []))
                x.append(datetime.fromisoformat(portable(stamp)).timestamp())
                y.append(value if valid and value is not None else float("nan"))
            units = {unit for _, _, unit in groups}
            self.plot.setLabel("left", text=next(iter(units)) if len(units) == 1 else "")
            colors = ("#146abd", "#bd4a1b", "#137d65", "#855ac9", "#8a5e18", "#b93a65")
            for index, ((run, channel, unit), (x, y)) in enumerate(groups.items()):
                self.plot.plot(x, y, name=f"{channel} {unit or ''} · {run[:8]}",
                               pen=pg.mkPen(colors[index % len(colors)], width=1.6), connect="finite")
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
        values = edit_values(self, "実験データ保管設定", {
            "root": "ローカル保管先（再起動で反映）", "seconds": "分割秒数", "megabytes": "暫定 CSV 分割 MiB",
            "backup_directory": "承認済みバックアップ先", "backup_automatically": "自動バックアップ（1 / 0）",
        }, {**asdict(self.preferences), "backup_automatically": int(self.preferences.backup_automatically)})
        if not values:
            return
        try:
            root = values.get("root", "").strip()
            if not root or root.startswith(("//", "\\\\")):
                raise ValueError("ローカルディスクのフォルダーを指定してください。")
            options = replace(self.preferences, root=root, backup_directory=values.get("backup_directory", ""),
                              backup_automatically=values.get("backup_automatically") == "1",
                              seconds=int(values["seconds"]), megabytes=int(values["megabytes"]))
            atomic_json(self.preferences_path, asdict(options))
        except (OSError, ValueError, KeyError) as exc:
            self.message.setText(str(exc))
            return
        self.preferences = options
        self.runtime_action("archive_options", options.project_id, options.rotation)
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
            self.launch(lambda token: restore(source, destination, check=token.check))

    def set_progress(self, done, total):
        self.progress = done, total

    def auto_backup(self):
        directory = self.preferences.backup_directory
        if self.work or not directory or not self.preferences.backup_automatically:
            return

        def automatic(token):
            return mirror_sealed(Archive(self.root), directory, check=token.check, progress=self.set_progress)

        self.launch(automatic, lambda result: self.auto_status.setText(f"自動バックアップ完了 · {result}") if result else None,
                    refresh_after=False, display=False)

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
