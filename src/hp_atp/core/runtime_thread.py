"""Single-owner deadline and message loop for experiment state."""

from collections import deque
from concurrent.futures import CancelledError, Future
from threading import Condition, Thread
from time import perf_counter as monotonic

from hp_atp.core.state_machine import SystemState


class RuntimeThread:
    def __init__(self, model, interval, *, capacity=64):
        self.model, self.interval, self.capacity = model, interval, capacity
        self._condition = Condition()
        self._requests = deque()
        self._controls = deque()
        self._events = deque(maxlen=128)
        self.dropped_view_frames = 0
        self._urgent = None
        self._emergency = False
        self._closing = False
        self._maintenance = False
        self._snapshot = model.snapshot()
        self._thread = Thread(target=self._run, name="experiment-runtime", daemon=True)
        self._thread.start()

    @property
    def snapshot(self):
        with self._condition:
            return self._snapshot

    def submit(self, operation, *args, **kwargs):
        with self._condition:
            queue = self._controls if operation in ("setpoint", "control_action", "switch") else self._requests
            if self._closing or self._maintenance or self._emergency or self._urgent or len(queue) >= self.capacity:
                raise ValueError("runtime_busy")
            future = Future()
            queue.append((future, operation, args, kwargs))
            self._condition.notify()
            return future

    def invoke(self, operation, *args, **kwargs):
        future = self.submit(operation, *args, **kwargs)
        # Operations finish locally in the runtime. A timed-out queued action
        # is cancelled before it reaches the instrument/session.
        try:
            return future.result(timeout=4)
        except (TimeoutError, CancelledError) as exc:
            future.cancel()
            raise ValueError("runtime_busy") from exc

    def reserve_maintenance(self):
        self.invoke("maintenance_check", reserve=True)

    def release_maintenance(self):
        with self._condition:
            self._maintenance = False
            self._condition.notify()

    def stop_now(self, operation, *, emergency=False):
        with self._condition:
            if self._closing:
                return
            self._cancel(self._controls)
            self._cancel(self._requests)
            if not self._emergency:
                self._urgent = operation
                self._emergency = emergency
            self._condition.notify()

    def take_events(self):
        with self._condition:
            events = tuple(self._events)
            self._events.clear()
            return events

    @staticmethod
    def _cancel(requests):
        for future, *_ in requests:
            future.cancel()
        requests.clear()

    def _publish(self, *, event=False):
        snapshot = self.model.snapshot()
        with self._condition:
            old_state = self._snapshot.get("session", {}).get("state")
            state = snapshot.get("session", {}).get("state")
            if self._snapshot.get("epoch") != snapshot.get("epoch") or (
                old_state != state and state in (SystemState.FAULT, SystemState.EMERGENCY_STOP)
            ):
                self._cancel(self._controls)
            self._snapshot = snapshot
            if event and snapshot["observed_at"] is not None:
                if len(self._events) == self._events.maxlen:
                    self.dropped_view_frames += 1
                self._events.append(tuple(snapshot[key] for key in
                    ("epoch", "frame", "roles", "monitor", "observed_at", "control_status")))

    def _run(self):
        deadline = monotonic()
        try:
            while True:
                with self._condition:
                    while (not self._closing and self._urgent is None
                           and not self._controls and not self._requests and monotonic() < deadline):
                        self._condition.wait(deadline - monotonic())
                    if self._closing:
                        break
                    urgent, self._urgent = self._urgent, None
                    if self._maintenance and not urgent:
                        self._condition.wait()
                        continue
                    tick = monotonic() >= deadline
                    queue = self._controls or self._requests
                    request = queue.popleft() if not urgent and not tick and queue else None
                if urgent:
                    self._run_cycle(urgent)
                    with self._condition:
                        self._emergency = False
                elif tick:
                    started = monotonic()
                    deadline += self.interval
                    if started >= deadline:
                        deadline = started + self.interval
                    self._run_cycle(self.model.step, event=True)
                elif request:
                    future, operation, args, kwargs = request
                    if future.set_running_or_notify_cancel():
                        try:
                            if operation == "maintenance_check":
                                with self._condition:
                                    if self._controls or self._requests or self._urgent or self._emergency:
                                        raise ValueError("保留中の実行要求があります。")
                                    value = self.model.maintenance_check()
                                    self._maintenance = kwargs.get("reserve", False)
                            else:
                                value = getattr(self.model, operation)(*args, **kwargs)
                            self._publish()
                        except Exception as exc:
                            future.set_exception(exc)
                        else:
                            future.set_result(value)
        finally:
            self.model.close()

    def _run_cycle(self, operation, *, event=False):
        try:
            if isinstance(operation, str):
                getattr(self.model, operation)()
            else:
                operation()
        except Exception as exc:
            self.model.fail(exc)
        self._publish(event=event)

    def close(self):
        with self._condition:
            self._closing = True
            self._cancel(self._controls)
            self._cancel(self._requests)
            self._condition.notify()
        self._thread.join()

    @property
    def queue_length(self):
        with self._condition:
            return len(self._requests) + len(self._controls)
