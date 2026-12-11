"""Compose the simulated desktop application and lifecycle logging."""

import argparse
from importlib.resources import files
import logging
import os
import sys
from pathlib import Path

from hp_atp import APP_NAME
from hp_atp.core.build_info import build_identity
from hp_atp.core.paths import installed_user_root
from hp_atp.core.config_manager import ConfigError, ConfigManager, backup_invalid_file, write_json
from hp_atp.core.log_manager import create_log_handler
from hp_atp.core.state_machine import StateMachine
from hp_atp.simulation.config import SimulationConfig


def _offer_config_reset(path: Path, error: Exception) -> bool:
    """Offer a GUI recovery path when the user settings file is invalid."""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        return False
    try:
        if QApplication.instance() is None:
            QApplication([])
        box = QMessageBox()
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(APP_NAME)
        box.setText("HP-ATP configuration could not be loaded.")
        box.setInformativeText(f"{path}\n\n{error}")
        reset = box.addButton("Restore defaults and exit", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Exit", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not reset:
            return False
        backup_invalid_file(path)
        ConfigManager(path).restore_defaults()
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def main() -> int:
    if sys.argv[1:] == ["--deployment-health"]:
        from PySide6.QtWidgets import QApplication
        from hp_atp.storage.archive_smoke import check_archive
        from hp_atp.gui.main_window import MainWindow  # noqa: F401

        app = QApplication([])
        check_archive()
        return 0 if app.platformName() else 1

    if getattr(sys, "frozen", False) and os.name == "nt":
        if not os.environ.get("THERMOLAB_SESSION"):
            return 1
        # Resolve relative runtime paths against the user's release data directory.
        user_data = installed_user_root()
        user_data.mkdir(parents=True, exist_ok=True)
        os.chdir(user_data)
    version = build_identity()["software_version"]
    installed_startup_error = 72 if os.environ.get("THERMOLAB_SESSION") else 1
    parser = argparse.ArgumentParser(description=f"HP-ATP {version}")
    parser.add_argument("--config", type=Path, default=Path("runtime/settings.json"))
    parser.add_argument("--import-runtime", type=Path, help="Import a stopped legacy runtime into an unused installation")
    parser.add_argument("--check", action="store_true", help="Run the headless startup check")
    parser.add_argument("--smoke-test", action="store_true", help="Open the dashboard briefly and verify GUI startup")
    parser.add_argument("--archive-smoke-test", action="store_true", help="Verify an isolated offline archive")
    parser.add_argument("--logger-debug", action="store_true", help="Open only the LR8450 debugger")
    parser.add_argument("--reset-config", action="store_true", help="Restore default settings and exit")
    parser.add_argument("--simulation-config", type=Path, default=Path("runtime/simulation.json"))
    args = parser.parse_args()
    if args.import_runtime:
        if not os.environ.get("THERMOLAB_SESSION"):
            return 1
        from hp_atp.deployment.user_files import import_runtime

        try:
            import_runtime(args.import_runtime, installed_user_root() / "runtime")
        except (OSError, ValueError) as error:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, str(error), APP_NAME, 0x10)
            return 1
        return 0
    config_manager = ConfigManager(args.config)
    if args.reset_config:
        try:
            backup_invalid_file(args.config)
            config_manager.restore_defaults()
        except (ConfigError, OSError) as exc:
            print(f"HP-ATP: {exc}", file=sys.stderr)
            return 1
        print(f"HP-ATP: default settings written to {args.config}")
        return 0
    try:
        settings = config_manager.load()
        handler = create_log_handler(settings.logging, Path.cwd())
    except (ConfigError, OSError, ValueError) as exc:
        print(f"HP-ATP: {exc}", file=sys.stderr)
        if not args.check and _offer_config_reset(args.config, exc):
            print("HP-ATP: default settings restored; restart the application.", file=sys.stderr)
        return installed_startup_error

    logger = logging.getLogger("hp_atp")
    logger.setLevel(settings.logging.level_number)
    logger.addHandler(handler)
    shown = False
    try:
        logger.info("HP-ATP %s startup", version)
        if args.archive_smoke_test:
            from hp_atp.storage.archive_smoke import check_archive
            check_archive()
            logger.info("Offline archive smoke check passed")
            return 0
        config = None if args.logger_debug and not args.check else SimulationConfig.load(args.simulation_config)
        if args.check:
            print(f"HP-ATP {version} | {settings.mode} | {StateMachine().state}")
            return 0
        from PySide6.QtCore import QLibraryInfo, QLocale, QTimer, QTranslator
        from PySide6.QtGui import QIcon, QPixmap
        from PySide6.QtWidgets import QApplication

        from hp_atp.communication.mock_client import MockClient
        from hp_atp.core.simulation_session import SimulationSession
        from hp_atp.gui.main_window import MainWindow
        app = QApplication([sys.argv[0]])
        app.setApplicationName(APP_NAME)
        icon = QPixmap()
        icon.loadFromData(files("hp_atp").joinpath("assets", "thermolab.png").read_bytes())
        app.setWindowIcon(QIcon(icon))
        locale = QLocale({"zh": "zh_CN", "ja": "ja_JP", "en": "en_US"}[settings.language])
        QLocale.setDefault(locale)
        translator = QTranslator(app)
        if translator.load(locale, "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(translator)
        if args.logger_debug:
            import json

            if os.environ.get("THERMOLAB_SESSION"):
                write_json(installed_user_root() / "hardware-observed.json", {"hardware_observed": True})

            from hp_atp.communication.profiles import ConnectionProfileStore
            from hp_atp.gui import theme
            from hp_atp.gui.logger_debug import LoggerDebug
            from hp_atp.storage.circuit_layout import CircuitStore

            labels = json.loads(files("hp_atp").joinpath("locales", f"{settings.language}.json").read_text(encoding="utf-8"))
            app.setStyle("Fusion")
            app.setPalette(theme.light_palette())
            app.setStyleSheet(theme.stylesheet(settings.language))
            dialog = LoggerDebug(lambda key: labels.get(key, key), ConnectionProfileStore(Path("runtime/connections.json")),
                                 CircuitStore(Path("runtime/circuits.json")))
            dialog.show()
            return app.exec()
        window = MainWindow(settings, SimulationSession(MockClient(config)), config_manager=config_manager, background=True)
        window.show()
        if ready := os.environ.get("THERMOLAB_READY"):
            QTimer.singleShot(0, lambda: Path(ready).touch())
        shown = True
        if args.smoke_test:
            def finish_smoke_test():
                if not window.isVisible() or not window.engine.snapshot["sequence"]:
                    window.close()
                    app.exit(1)
                elif not window.close():
                    app.exit(1)

            if screenshot_dir := os.environ.get("THERMOLAB_SMOKE_SCREENSHOTS"):
                def capture_deployment_smoke():
                    def capture(name):
                        app.processEvents()
                        destination = target / f"phase-d-windows-{name}.png"
                        if not window.grab().save(str(destination)):
                            raise OSError(f"Could not save {destination}")

                    try:
                        target = Path(screenshot_dir)
                        target.mkdir(parents=True, exist_ok=True)
                        window.resize(1400, 950)
                        window.nav.setCurrentRow(window.pages["settings"])
                        window.settings_hub.show_section("version_management")
                        page = window.version_management
                        page.refresh()
                        stage = os.environ.get("THERMOLAB_SMOKE_STAGE")
                        if stage == "compatibility":
                            page.package = Path(os.environ["THERMOLAB_SMOKE_PACKAGE"])
                            page.validate()
                            if page.verification:
                                page.verification.result(timeout=100)
                            page.refresh()
                            if page.checked is None:
                                raise ValueError(page.message.text())
                            capture(stage)
                        elif stage in ("update-success", "update-failure", "rollback"):
                            capture(stage)
                        else:
                            capture("version-management")
                            window.engine.invoke("recorder_start", {"name": "Synthetic release fixture"},
                                                 origin="SIMULATION")
                            window.consume_runtime()
                            page.refresh()
                            if "記録" not in page.status.text():
                                raise ValueError(page.status.text())
                            capture("recording-block")
                            window.engine.invoke("recorder_stop")
                    except Exception:
                        logger.exception("Deployment screenshot smoke check failed")
                        window.close()
                        app.exit(1)
                    else:
                        finish_smoke_test()

                QTimer.singleShot(1800, capture_deployment_smoke)
            else:
                QTimer.singleShot(200, finish_smoke_test)
        return app.exec()
    except (ImportError, OSError, ValueError, TypeError, KeyError) as exc:
        logger.exception("HP-ATP startup failed")
        print(f"HP-ATP: {exc}", file=sys.stderr)
        return 1 if shown else installed_startup_error
    finally:
        logger.info("HP-ATP shutdown")
        logger.removeHandler(handler)
        handler.close()
