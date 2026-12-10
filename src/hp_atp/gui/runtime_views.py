"""Desktop read views over the latest immutable runtime snapshot."""

from types import SimpleNamespace


class RuntimeView:
    def __init__(self, engine, field):
        self.engine, self.field = engine, field

    @property
    def values(self):
        return self.engine.snapshot[self.field] or {}

    def __getattr__(self, key):
        try:
            return self.values[key]
        except KeyError as exc:
            raise AttributeError(key) from exc


class SessionView(RuntimeView):
    def __init__(self, engine, config):
        super().__init__(engine, "session")
        self.config = config

    @property
    def safety(self):
        return SimpleNamespace(thresholds={key: dict(value) for key, value in self.thresholds.items()})


class RecorderView(RuntimeView):
    def __init__(self, engine, reader):
        super().__init__(engine, "record")
        self.reader = reader

    @property
    def files(self):
        return SimpleNamespace(directory=self.path, queue_length=self.queue) if self.path else None

    def history(self):
        # Directory enumeration only. The desktop owns this filesystem read.
        return self.reader.history()

    def start(self, metadata, _session, **kwargs):
        return self.engine.invoke("recorder_start", metadata, **kwargs)

    def pause(self, _session):
        self.engine.invoke("recorder_pause")

    def stop(self):
        self.engine.invoke("recorder_stop")


class PropertyView(RuntimeView):
    def configure(self, config):
        return self.engine.invoke("property_configure", config)

    def test_connection(self, config):
        return self.engine.invoke("property_configure", config, test=True)


class TestView(RuntimeView):
    def conditions(self):
        return self.values["conditions"]

    def set_input(self, key, value):
        self.engine.invoke("test_input", "set_input", key, value)

    def restore(self, sensor=None):
        self.engine.invoke("test_input", "restore", sensor)

    @property
    def link_fault(self):
        return self.values.get("link_fault", False)

    @link_fault.setter
    def link_fault(self, state):
        self.engine.invoke("test_input", "link", state)
