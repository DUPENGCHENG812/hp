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
        self._events = deque(maxlen=128)
        self.dropped_view_frames = 0
        self._urgent = None
        self._emergency = False
        self._closing = False
        self._snapshot = model.snapshot()
        self._thread = Thread(target=self._run, name="experiment-runtime", daemon=True)
        self._thread.start()

    @property
    def snapshot(self):
        with self._condition:
            return self._snapshot

    def submit(self, operation, *args, **kwargs):
        with self._condition:
            if self._closing or self._emergency or self._urgent or len(self._requests) >= self.capacity:
                raise ValueError("runtime_busy")
            future = Future()
            self._requests.append((future, operation, args, kwargs))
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

    def stop_now(self, operation, *, emergency=False):
        with self._condition:
            if self._closing:
                return
            for future, *_ in self._requests:
                future.cancel()
            self._requests.clear()
            if not self._emergency:
                self._urgent = operation
                self._emergency = emergency
            self._condition.notify()

    def take_events(self):
        with self._condition:
            events = tuple(self._events)
            self._events.clear()
            return events

    def _cancel_control_requests(self):
        keep = deque()
        for request in self._requests:
            future, operation, *_ = request
            if operation in ("setpoint", "control_action"):
                future.cancel()
            else:
                keep.append(request)
        self._requests = keep

    def _publish(self, *, event=False):
        snapshot = self.model.snapshot()
        with self._condition:
            old_state = self._snapshot.get("session", {}).get("state")
            state = snapshot.get("session", {}).get("state")
            if self._snapshot.get("epoch") != snapshot.get("epoch") or (
                old_state != state and state in (SystemState.FAULT, SystemState.EMERGENCY_STOP)
            ):
                self._cancel_control_requests()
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
                           and not self._requests and monotonic() < deadline):
                        self._condition.wait(deadline - monotonic())
                    if self._closing:
                        break
                    urgent, self._urgent = self._urgent, None
                    tick = monotonic() >= deadline
                    request = self._requests.popleft() if not urgent and not tick and self._requests else None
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
            for future, *_ in self._requests:
                future.cancel()
            self._requests.clear()
            self._condition.notify()
        self._thread.join()

    @property
    def queue_length(self):
        with self._condition:
            return len(self._requests)
