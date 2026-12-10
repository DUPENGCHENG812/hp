import json
from pathlib import Path

from hp_atp.communication.profiles import ConnectionProfileStore, ConnectionProfiles
from hp_atp.core.config_manager import backup_invalid_file
from hp_atp.storage.circuit_layout import CircuitStore


def test_backup_invalid_file_keeps_original_bytes(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{broken", encoding="utf-8")
    backup = backup_invalid_file(path)
    assert backup is not None and backup.exists()
    assert backup.read_text(encoding="utf-8") == "{broken"
    assert not path.exists()


def test_circuit_store_can_replace_a_corrupt_library(tmp_path):
    path = tmp_path / "circuits.json"
    path.write_text("{not json", encoding="utf-8")
    store = CircuitStore(path)
    diagram = store.reset_to_template()
    restored = store.load()
    assert restored.active is not None
    assert restored.active.id == diagram.id
    assert restored.active.name == "Default"
    assert list(tmp_path.glob("circuits.json.invalid-*"))


def test_connection_store_can_replace_a_corrupt_profile(tmp_path):
    path = tmp_path / "connections.json"
    path.write_text("[]", encoding="utf-8")
    store = ConnectionProfileStore(path)
    store.reset()
    assert store.load() == ConnectionProfiles()
    assert list(tmp_path.glob("connections.json.invalid-*"))


def test_settings_backup_uses_valid_json_copy(tmp_path):
    path = tmp_path / "settings.json"
    document = {"schema_version": 2}
    path.write_text(json.dumps(document), encoding="utf-8")
    backup = backup_invalid_file(path)
    assert backup is not None
    assert json.loads(Path(backup).read_text(encoding="utf-8")) == document
