"""Local deployment actions and maintenance admission."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import BadZipFile

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QFileDialog, QFormLayout, QLabel, QMessageBox, QPushButton, QWidget

from hp_atp.core.build_info import build_identity
from hp_atp.core.config_manager import write_json
from hp_atp.core.paths import installed_user_root
from hp_atp.deployment.install import Installation
from hp_atp.deployment.package import check_package, version_id
from hp_atp.deployment.user_files import backup_configuration

PACKAGE_ERRORS = (OSError, ValueError, KeyError, TypeError, BadZipFile, RuntimeError)


class VersionManagement(QWidget):
    def __init__(self, window, config, data):
        super().__init__()
        self.window, self.config, self.data = window, config.resolve(), data.resolve()
        self.installation = None
        self.package = None
        self.checked = None
        self.verification = None
        self.form = QFormLayout(self)
        self.message = QLabel()
        self.message.setWordWrap(True)
        root = os.environ.get("THERMOLAB_INSTALL")
        if root and os.environ.get("THERMOLAB_SESSION"):
            try:
                self.installation = Installation(Path(root))
                history = self.installation.state()["history"]
                if history:
                    last = history[-1]
                    labels = {"failed": "更新処理に失敗しました", "update": "更新が完了しました",
                              "rollback": "以前のバージョンに戻しました", "startup recovery": "起動に失敗したため復元しました",
                              "full install": "フルインストール"}
                    message = labels.get(last["action"], last["action"])
                    self.message.setText(f"{message} · {last['version'] or last['detail']}")
            except PACKAGE_ERRORS as error:
                self.message.setText(str(error))
        build = build_identity()
        for label, value in (
            ("現在のバージョン", build["software_version"]), ("Git Commit", build["git_commit"]),
            ("ビルド日時", build.get("built_at")), ("実行環境", build.get("python")),
            ("依存関係 SHA256", build.get("lock_sha256")), ("設定構造", build.get("config_schema")),
            ("データ構造", build.get("data_schema")), ("インストール先", root),
            ("設定保存先", self.config), ("データ保存先", self.data),
        ):
            field = QLabel(str(value) if value is not None else "—")
            field.setWordWrap(True)
            field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            field.setToolTip(str(value) if value is not None else "")
            self.form.addRow(label, field)
        self.build_values = build
        self.build_copy = self.button("ビルド情報をコピー", self.copy_build)
        self.path_copy = self.button("パスをコピー", self.copy_paths)
        self.archive_directory = QLabel()
        self.archive_directory.setWordWrap(True)
        self.form.addRow("長期データ保存先", self.archive_directory)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.previous = QLabel()
        self.updated = QLabel()
        self.form.addRow("更新可否・更新不可の理由", self.status)
        self.form.addRow("復元可能なバージョン", self.previous)
        self.form.addRow("最終更新日時", self.updated)
        self.form.addRow(self.message)
        self.choose = self.button("更新パッケージを選択", self.select)
        self.verify = self.button("互換性チェック", self.validate)
        self.update = self.button("更新を実行", lambda: self.maintain("update"))
        self.rollback = self.button("以前のバージョンに戻す", lambda: self.maintain("rollback"))
        self.button("データフォルダーを開く", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.window.archive_page.root))))
        self.button("設定をバックアップ", self.backup)
        self.button("更新履歴", self.history)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1500)

    def copy_build(self):
        build = self.build_values
        text = "\n".join(str(build.get(key) or "—") for key in
                         ("software_version", "git_commit", "built_at", "python", "lock_sha256"))
        QGuiApplication.clipboard().setText(text)
        self.message.setText("ビルド情報をコピーしました。")

    def copy_paths(self):
        archive = self.window.archive_page.root if self.window.archive_page else "—"
        text = "\n".join(str(path) for path in (self.config, self.data, archive))
        QGuiApplication.clipboard().setText(text)
        self.message.setText("保存先をコピーしました。")

    def button(self, title, action):
        button = QPushButton(title)
        button.clicked.connect(action)
        self.form.addRow(button)
        return button

    def select(self):
        filename, _ = QFileDialog.getOpenFileName(self, "更新パッケージを選択", filter="ZIP (*.zip)")
        if filename:
            self.package, self.checked = Path(filename), None
            self.message.setText(filename)
            self.refresh()

    def validate(self):
        self.checked = None
        self.message.setText("署名・互換性・ファイルを検証中…")
        try:
            current = self.installation.state()["current"]
            publisher = self.installation.publisher()
            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="update-verification")
            self.verification = executor.submit(check_package, self.package, current, publisher)
            executor.shutdown(wait=False)
        except PACKAGE_ERRORS as error:
            self.message.setText(str(error))
        self.refresh()

    def admission(self, reserve=False):
        application_root = self.installation.root.resolve()
        for path in (self.config, self.data, self.window.archive_page.root):
            if path.resolve().is_relative_to(application_root):
                raise ValueError("設定とデータをインストール先の外に保存してください。")
        if self.window.logger_debug or self.window.test_dialog or self.window.archive_page.work:
            raise ValueError("診断またはデータ処理が完了していません。")
        engine = self.window.engine
        if not engine:
            raise ValueError("バックグラウンド実行状態を確認できません。")
        if reserve:
            engine.reserve_maintenance()
        else:
            engine.invoke("maintenance_check")

    def refresh(self):
        if not self.isVisible():
            return
        self.archive_directory.setText(str(self.window.archive_page.root))
        if self.verification is not None and self.verification.done():
            try:
                self.checked = self.verification.result()
                self.message.setText(f"検証済み · {self.checked['software_version']}")
            except PACKAGE_ERRORS as error:
                self.message.setText(str(error))
            finally:
                self.verification = None
        verifying = self.verification is not None
        ready, update_ready, previous = False, False, None
        self.updated.setText("—")
        try:
            if not self.installation:
                raise ValueError("インストール版の Launcher から起動してください。")
            state = self.installation.state()
            if state["previous"]:
                try:
                    previous = self.installation.rollback_target(state)
                except (OSError, ValueError):
                    previous = None
            history = [event for event in state["history"] if event["action"] in ("update", "rollback", "startup recovery", "full install")]
            if history:
                self.updated.setText(history[-1]["at"] or "—")
            self.admission()
            ready = True
            update_ready = self.installation.publisher() is not None
            self.status.setText("更新可能" if update_ready else "信頼済み発行者が未設定です。フルインストーラーを使用してください。")
        except PACKAGE_ERRORS as error:
            self.status.setText(str(error))
        self.previous.setText(previous["software_version"] if previous else "—")
        self.choose.setEnabled(self.installation is not None and not verifying)
        self.verify.setEnabled(self.installation is not None and self.package is not None and not verifying)
        self.update.setEnabled(update_ready and self.checked is not None)
        self.rollback.setEnabled(ready and previous is not None and not verifying)

    def backup(self):
        try:
            root = installed_user_root() if self.installation else self.config.parent
            path = backup_configuration(self.config, root / "backups")
            self.message.setText(f"バックアップ完了 · {path}")
        except PACKAGE_ERRORS as error:
            self.message.setText(str(error))

    def history(self):
        try:
            events = self.installation.state()["history"] if self.installation else []
            text = "\n".join(f"{item['at']} · {item['action']} · {item['version'] or ''} {item['detail']}"
                             for item in reversed(events))
            QMessageBox.information(self, "更新履歴", text or "履歴はありません。")
        except PACKAGE_ERRORS as error:
            self.message.setText(str(error))

    def maintain(self, action):
        if QMessageBox.question(self, "ThermoLab", "設定をバックアップし、ソフトウェアを終了して処理を続けますか？",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        reserved = False
        try:
            state = self.installation.state()
            if action == "rollback":
                self.installation.rollback_target(state)
            self.admission(reserve=True)
            reserved = True
            backup_configuration(self.config, installed_user_root() / "backups")
            write_json(self.installation.request, {
                "action": action, "current": version_id(state["current"]),
                "token": os.environ["THERMOLAB_SESSION"],
                "package": str(self.package) if self.package else None,
            })
            if not self.window.close():
                raise ValueError("ソフトウェアを終了できませんでした。")
        except PACKAGE_ERRORS as error:
            if reserved:
                self.installation.request.unlink(missing_ok=True)
                self.window.engine.release_maintenance()
            self.message.setText(str(error))
