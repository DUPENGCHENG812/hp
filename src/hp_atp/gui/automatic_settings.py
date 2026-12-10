"""Form-first automatic-control settings with a JSON escape hatch."""

from dataclasses import asdict
import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from hp_atp.core.config_manager import write_json
from hp_atp.core.control_settings import ControlSettings
from hp_atp.core.protection import HARD_CEILINGS
from hp_atp.gui import theme
from hp_atp.simulation.config import SimulationConfig

KELVIN = 273.15
MEGA = 1_000_000.0

# title, actuator unit, measured quantity label, measured unit
LOOP_LABELS = {
    "compressor": ("圧縮機ループ（SA 温度制御）", "Hz", "SA 温度", "°C"),
    "eev": ("膨張弁ループ（SH 過熱度制御）", "pulse", "SH 過熱度", "K"),
}


def template():
    loop = dict(algorithm="PI", target=None, kp=None, ki=None, kd=None, period=None,
                lower=None, upper=None, rate=None, direction=None)
    return dict(startup=dict(compressor=None, eev=None, seconds=None, compressor_rate=None,
                             eev_rate=None, switch="elapsed", coefficients=[]),
                loops={"compressor": loop, "eev": loop},
                warning={"high": None, "discharge": None}, limit={"high": None, "discharge": None})


def default_document(actuators):
    """Simulation-oriented starting point; commissioning values stay the operator's responsibility."""
    compressor, eev = actuators["compressor"], actuators["eev"]
    return dict(
        startup=dict(compressor=compressor.initial, eev=eev.initial, seconds=30.0,
                     compressor_rate=compressor.rate or 1.0, eev_rate=eev.rate or 1.0,
                     switch="elapsed", coefficients=[]),
        loops={
            "compressor": dict(algorithm="PI", target=285.15, kp=2.0, ki=0.1, kd=0.0, period=1.0,
                               lower=compressor.min, upper=compressor.max,
                               rate=compressor.rate or 1.0, direction=1),
            "eev": dict(algorithm="PI", target=5.0, kp=20.0, ki=2.0, kd=0.0, period=1.0,
                        lower=eev.min, upper=eev.max, rate=eev.rate or 1.0, direction=1),
        },
        warning=dict(high=9.0e6, discharge=383.15),
        limit=dict(high=10.0e6, discharge=393.15),
    )


def describe_error(error):
    """Turn SI-oriented validation messages into operator-facing guidance."""
    text = str(error)
    if "exclude the current output" in text:
        return "現在の出力が新しい上下限の外にあるため適用できません。先に制御を停止してください。"
    if text.startswith("Invalid protection ordering"):
        high = HARD_CEILINGS["high"] / MEGA
        discharge = HARD_CEILINGS["discharge"] - KELVIN
        return f"保護しきい値が不正です。警告 < 制限 < 固定上限（{high:g} MPa / {discharge:g} °C）の順にしてください。"
    if text.startswith("Invalid output bounds"):
        return "出力範囲が不正です。実行器の範囲内で「下限 ≦ 起動出力 ≦ 上限」にしてください。"
    if text.startswith("Invalid startup settings"):
        return "起動設定が不正です。起動出力・秒数・変化率を確認してください（0 以下は不可）。"
    if text.startswith("Invalid feedback settings"):
        return "ループ設定が不正です。制御方式・周期・変化率・上下限と方向を確認してください。"
    return text


def _spin(minimum, maximum, step, decimals, unit=""):
    box = QDoubleSpinBox()
    box.setRange(minimum, maximum)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    if unit:
        box.setSuffix(f" {unit}")
    box.setKeyboardTracking(False)
    box.setAlignment(Qt.AlignmentFlag.AlignLeft)
    box.setMaximumWidth(190)
    return box


def _combo(items, width=280):
    box = QComboBox()
    for label, data in items:
        box.addItem(label, data)
    box.setMinimumWidth(190)
    box.setMaximumWidth(width)
    return box


def _group_box(title):
    group = QGroupBox(title)
    group.setStyleSheet(
        "QGroupBox { margin-top: 16px; }"
        "QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; padding: 0 4px; }"
    )
    return group


def _grid(group, pairs, note=None):
    """Two label/field pairs per row keeps each page short enough to scan at a glance."""
    layout = QGridLayout(group)
    layout.setHorizontalSpacing(10)
    layout.setVerticalSpacing(6)
    for index, (label, widget) in enumerate(pairs):
        row, column = divmod(index, 2)
        layout.addWidget(QLabel(label), row, column * 2)
        layout.addWidget(widget, row, column * 2 + 1)
    layout.setColumnStretch(4, 1)
    if note is not None:
        layout.addWidget(note, (len(pairs) + 1) // 2, 0, 1, 4)
    return layout


class ControlForm:
    """Field-by-field editor that always yields a complete SI document."""

    def __init__(self, actuators, document=None) -> None:
        self.actuators = actuators
        self.coefficients = []
        self.fields = {}
        main = QWidget()
        layout = QVBoxLayout(main)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self._startup_group())
        for key in ("compressor", "eev"):
            layout.addWidget(self._loop_group(key))
        layout.addStretch(1)
        protection = QWidget()
        protection_layout = QVBoxLayout(protection)
        protection_layout.setContentsMargins(0, 0, 0, 0)
        protection_layout.addWidget(self._protection_group())
        protection_layout.addStretch(1)
        # Keep the routine page free of scrolling by moving protection thresholds to their own tab.
        self.pages = (("かんたん設定", main), ("保護しきい値", protection))
        self.set_document(document if document is not None else default_document(actuators))

    def widgets(self):
        found = []
        for _, page in self.pages:
            found.extend(page.findChildren(QDoubleSpinBox))
            found.extend(page.findChildren(QComboBox))
        return found

    def _startup_group(self):
        group = _group_box("起動シーケンス（FF）")
        compressor, eev = self.actuators["compressor"], self.actuators["eev"]
        self.startup_compressor = _spin(compressor.min, compressor.max, compressor.step, 0, compressor.unit)
        self.startup_eev = _spin(eev.min, eev.max, eev.step, 0, eev.unit)
        self.startup_seconds = _spin(1, 3600, 5, 0, "s")
        self.startup_compressor_rate = _spin(0.001, 10000, 1, 2, f"{compressor.unit}/s")
        self.startup_eev_rate = _spin(0.001, 10000, 1, 2, f"{eev.unit}/s")
        self.startup_switch = _combo([("時間経過で FB へ", "elapsed"),
                                      ("両方の目標到達で FB へ", "targets_reached")])
        _grid(group, [
            ("起動時の圧縮機出力", self.startup_compressor),
            ("起動時の膨張弁開度", self.startup_eev),
            ("起動時間", self.startup_seconds),
            ("FB への切替条件", self.startup_switch),
            ("圧縮機の変化率", self.startup_compressor_rate),
            ("膨張弁の変化率", self.startup_eev_rate),
        ])
        return group

    def _loop_group(self, key):
        title, actuator_unit, measured, measured_unit = LOOP_LABELS[key]
        actuator = self.actuators[key]
        group = _group_box(title)
        fields = self.fields.setdefault(key, {})
        target_range = (-20, 120) if key == "compressor" else (-20, 50)
        fields["target"] = _spin(*target_range, 0.5, 2, measured_unit)
        fields["algorithm"] = _combo([("PI", "PI"), ("PID", "PID")])
        fields["kp"] = _spin(0, 10000, 0.5, 3, f"{actuator_unit}/{measured_unit}")
        fields["ki"] = _spin(0, 10000, 0.1, 4, f"{actuator_unit}/({measured_unit}·s)")
        fields["kd"] = _spin(0, 10000, 0.1, 4, f"{actuator_unit}·s/{measured_unit}")
        fields["period"] = _spin(0.01, 60, 0.5, 2, "s")
        fields["lower"] = _spin(actuator.min, actuator.max, actuator.step, 0, actuator_unit)
        fields["upper"] = _spin(actuator.min, actuator.max, actuator.step, 0, actuator_unit)
        fields["rate"] = _spin(0.001, 10000, 1, 2, f"{actuator_unit}/s")
        fields["direction"] = _combo([("測定値が低い → 出力を増やす", 1),
                                      ("測定値が高い → 出力を増やす", -1)])
        fields["direction"].setToolTip("direction: +1 = 測定値が目標より低いと出力を増やす / -1 = 逆方向")
        hint = QLabel("0 のゲインでは制御しません。実機の応答を確認して値を決めてください。")
        hint.setObjectName("caption")
        hint.setWordWrap(True)
        _grid(group, [
            (f"目標 {measured}", fields["target"]),
            ("制御方式", fields["algorithm"]),
            ("比例ゲイン Kp", fields["kp"]),
            ("積分ゲイン Ki", fields["ki"]),
            ("微分ゲイン Kd", fields["kd"]),
            ("制御周期", fields["period"]),
            ("出力下限", fields["lower"]),
            ("出力上限", fields["upper"]),
            ("出力変化率", fields["rate"]),
            ("制御方向", fields["direction"]),
        ], hint)
        return group

    def _protection_group(self):
        group = _group_box("保護しきい値（実測値で判定）")
        ceiling_mpa = HARD_CEILINGS["high"] / MEGA
        ceiling_celsius = HARD_CEILINGS["discharge"] - KELVIN
        self.warning_high = _spin(0.1, ceiling_mpa, 0.1, 3, "MPa")
        self.warning_discharge = _spin(-50, ceiling_celsius - 0.1, 5, 2, "°C")
        self.limit_high = _spin(0.1, ceiling_mpa, 0.1, 3, "MPa")
        self.limit_discharge = _spin(-50, ceiling_celsius - 0.1, 5, 2, "°C")
        note = QLabel(f"警告 < 制限 < 固定上限（{ceiling_mpa:g} MPa / {ceiling_celsius:g} °C）。"
                      "警告は記録のみ、制限では出力の増加を禁止、固定上限では停止します。")
        note.setObjectName("caption")
        note.setWordWrap(True)
        _grid(group, [
            ("警告: 高圧", self.warning_high),
            ("警告: 吐出温度", self.warning_discharge),
            ("制限: 高圧", self.limit_high),
            ("制限: 吐出温度", self.limit_discharge),
        ], note)
        return group

    def set_document(self, document) -> None:
        startup = document["startup"]
        self.startup_compressor.setValue(float(startup["compressor"]))
        self.startup_eev.setValue(float(startup["eev"]))
        self.startup_seconds.setValue(float(startup["seconds"]))
        self.startup_compressor_rate.setValue(float(startup["compressor_rate"]))
        self.startup_eev_rate.setValue(float(startup["eev_rate"]))
        self.startup_switch.setCurrentIndex(self.startup_switch.findData(startup.get("switch", "elapsed")))
        self.coefficients = list(startup.get("coefficients") or [])
        for key, fields in self.fields.items():
            values = document["loops"][key]
            fields["target"].setValue(float(values["target"]) - KELVIN if key == "compressor" else float(values["target"]))
            fields["algorithm"].setCurrentIndex(fields["algorithm"].findData(values["algorithm"]))
            for name in ("kp", "ki", "kd", "period", "lower", "upper", "rate"):
                fields[name].setValue(float(values[name]))
            fields["direction"].setCurrentIndex(fields["direction"].findData(int(values["direction"])))
        self.warning_high.setValue(float(document["warning"]["high"]) / MEGA)
        self.warning_discharge.setValue(float(document["warning"]["discharge"]) - KELVIN)
        self.limit_high.setValue(float(document["limit"]["high"]) / MEGA)
        self.limit_discharge.setValue(float(document["limit"]["discharge"]) - KELVIN)

    def document(self):
        loops = {}
        for key, fields in self.fields.items():
            target = fields["target"].value()
            loops[key] = dict(
                algorithm=fields["algorithm"].currentData(),
                target=target + KELVIN if key == "compressor" else target,
                kp=fields["kp"].value(),
                ki=fields["ki"].value(),
                kd=fields["kd"].value(),
                period=fields["period"].value(),
                lower=fields["lower"].value(),
                upper=fields["upper"].value(),
                rate=fields["rate"].value(),
                direction=int(fields["direction"].currentData()),
            )
        return dict(
            startup=dict(
                compressor=self.startup_compressor.value(),
                eev=self.startup_eev.value(),
                seconds=self.startup_seconds.value(),
                compressor_rate=self.startup_compressor_rate.value(),
                eev_rate=self.startup_eev_rate.value(),
                switch=self.startup_switch.currentData(),
                coefficients=list(self.coefficients),
            ),
            loops=loops,
            warning=dict(high=self.warning_high.value() * MEGA,
                         discharge=self.warning_discharge.value() + KELVIN),
            limit=dict(high=self.limit_high.value() * MEGA,
                       discharge=self.limit_discharge.value() + KELVIN),
        )


def _actuators(parent):
    session = getattr(parent, "session", None)
    actuators = getattr(getattr(session, "config", None), "actuators", None)
    return actuators if actuators else SimulationConfig.load().actuators


class AutomaticSettingsDialog(QDialog):
    """Guided form for routine changes plus an editable JSON tab for advanced work."""

    def __init__(self, settings, apply, parent=None):
        super().__init__(parent)
        self.apply_settings = apply
        self.actuators = _actuators(parent)
        self.setWindowTitle("自動制御設定")
        self.resize(820, 840)
        document = asdict(settings) if settings is not None else default_document(self.actuators)
        layout = QVBoxLayout(self)
        hint = QLabel("確認して「検証して保存・適用」を押してください。初期値はシミュレーション用の目安です。"
                      "実機では現場で承認された値に置き換えてください。保護しきい値はタブで設定します。")
        hint.setObjectName("caption")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tabs = QTabWidget()
        self.form = ControlForm(self.actuators, document)
        for title, page in self.form.pages:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(page)
            self.tabs.addTab(scroll, title)
        self.tabs.addTab(self._json_page(document), "JSON（上級）")
        layout.addWidget(self.tabs, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QHBoxLayout()
        reset = QPushButton("初期値に戻す")
        reset.clicked.connect(self.reset_defaults)
        buttons.addWidget(reset)
        buttons.addStretch(1)
        cancel = QPushButton("キャンセル")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.apply_button = QPushButton("検証して保存・適用")
        self.apply_button.setDefault(True)
        self.apply_button.clicked.connect(self.save)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)
        for widget in self.form.widgets():
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self.refresh)
            else:
                widget.valueChanged.connect(self.refresh)
        self.refresh()

    def _json_page(self, document):
        page = QWidget()
        layout = QVBoxLayout(page)
        note = QLabel("上級者向け: 設定を JSON で編集できます。変更は「フォームへ反映」を押したときだけ反映されます。")
        note.setObjectName("caption")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.json_editor = QPlainTextEdit(json.dumps(document, indent=2, ensure_ascii=False))
        layout.addWidget(self.json_editor, 1)
        row = QHBoxLayout()
        for label, action in (("JSON 読込", self.load_json_file), ("JSON 出力", self.export_json),
                              ("フォームへ反映", self.json_to_form), ("フォームを JSON に更新", self.form_to_json)):
            button = QPushButton(label)
            button.clicked.connect(action)
            row.addWidget(button)
        layout.addLayout(row)
        return page

    def validate(self, document):
        try:
            ControlSettings.from_document(document, self.actuators)
        except (KeyError, TypeError, ValueError) as exc:
            return False, describe_error(exc)
        return True, "設定は有効です。"

    def refresh(self, *_):
        ok, message = self.validate(self.form.document())
        self.apply_button.setEnabled(ok)
        self.message.setText(("✓ " if ok else "") + message)
        self.message.setStyleSheet(f"color: {theme.SUCCESS if ok else theme.DANGER}")
        return ok

    def reset_defaults(self):
        self.form.set_document(default_document(self.actuators))
        self.form_to_json()
        self.refresh()

    def save(self):
        document = self.form.document()
        if not self.refresh():
            self.tabs.setCurrentIndex(0)
            return
        try:
            self.apply_settings(document)
        except (OSError, TypeError, ValueError, KeyError, AttributeError) as exc:
            self.message.setText(describe_error(exc))
            self.message.setStyleSheet(f"color: {theme.DANGER}")
            return
        self.accept()

    def load_json_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "JSON 読込", "", "JSON (*.json)")
        if not path:
            return
        try:
            self.json_editor.setPlainText(Path(path).read_text(encoding="utf-8"))
        except OSError as exc:
            self.message.setText(str(exc))
            self.message.setStyleSheet(f"color: {theme.DANGER}")
            return
        self.json_to_form()

    def export_json(self):
        path, _ = QFileDialog.getSaveFileName(self, "JSON 出力", "automatic-control.json", "JSON (*.json)")
        if not path:
            return
        try:
            write_json(Path(path), json.loads(self.json_editor.toPlainText()))
        except (OSError, ValueError) as exc:
            self.message.setText(str(exc))
            self.message.setStyleSheet(f"color: {theme.DANGER}")

    def json_to_form(self):
        try:
            document = json.loads(self.json_editor.toPlainText())
        except ValueError as exc:
            self.message.setText(f"JSON を解析できません: {exc}")
            self.message.setStyleSheet(f"color: {theme.DANGER}")
            return
        try:
            self.form.set_document(document)
        except (KeyError, TypeError, ValueError) as exc:
            self.message.setText(f"JSON の内容が設定項目と一致しません: {exc}")
            self.message.setStyleSheet(f"color: {theme.DANGER}")
            return
        self.refresh()

    def form_to_json(self):
        self.json_editor.setPlainText(json.dumps(self.form.document(), indent=2, ensure_ascii=False))
