"""Mode transitions are fail-closed and never enable a real command sink."""

from enum import StrEnum


class RunMode(StrEnum):
    SIMULATION = "Simulation"
    HARDWARE = "Hardware"
    TEST = "Test"


class RunModeManager:
    def __init__(self):
        self.mode = RunMode.SIMULATION

    def switch(self, mode, *, stop_recording, disconnect, clear):
        if mode == self.mode:
            return
        stop_recording()
        disconnect()
        clear()
        self.mode = mode
