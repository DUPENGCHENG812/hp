# ThermoLab GUI acceptance screenshots

## Phase 2 runtime and device communications

Actual Qt captures on Linux at 1366×768, 100% scaling / 96 logical DPI. The Hardware display is backed by the loopback synthetic LR8450 server. The fixture does not contact real instruments. The three captures use temporary settings and synthetic channel values.

| File | View |
|---|---|
| [phase2-device-state.png](phase2-device-state.png) | Device and live LR8450 reception state |
| [phase2-system-diagnostics.png](phase2-system-diagnostics.png) | Background queue, timing and polling diagnostics |
| [phase2-multichannel-trends.png](phase2-multichannel-trends.png) | 64-channel acquisition with six primary Y axes |

## Phase 1 performance and diagnostics

Captured from the running Qt application at commit `42af933`, using a fresh synthetic profile on a Linux virtual screen. Both captures use 1366×768 at 100% / 96 logical DPI.

| File | Run mode and view |
|---|---|
| [phase1-simulation-multiaxis.png](phase1-simulation-multiaxis.png) | Simulation, recording with six primary axes and a secondary trend |
| [phase1-system-diagnostics.png](phase1-system-diagnostics.png) | Simulation, performance sampling enabled in Settings |

## Dashboard information density

The dashboard density update is based on `09e69df`. Both captures show the running virtual device in manual mode, with ten content-width indicators and synthetic fan calibrations. The measurement layout is adaptive, with one pane at 1366×768 and two panes at 1920×1080.

| File | Screen | Scaling / logical DPI | Run mode |
|---|---:|---:|---|
| [density-home-1366x768.png](density-home-1366x768.png) | 1366×768 | 100% / 96 | Simulation, manual |
| [density-home-1920x1080.png](density-home-1920x1080.png) | 1920×1080 | 100% / 96 | Simulation, manual |

Captures are from the running Qt application on Linux virtual screens with a temporary profile, using synthetic values. Both resolutions were also exercised at 125% and 150% scaling.

## Fan airflow and multi-axis trend

Version: fan airflow and multi-axis trend update, based on `cdce4e2`. The captures are checked in with the source used to produce them.

The application ran in Japanese on Qt virtual screens under Linux, using a fresh temporary setup and the built-in simulated device. The calibrations and measurements pictured are synthetic acceptance fixtures. No equipment, site configurations, credentials, internal addresses or experiment records were used.

| File | Screen | Scaling / logical DPI | Run mode and view |
|---|---:|---:|---|
| [home-1366x768.png](home-1366x768.png) | 1366×768 | 100% / 96 | Simulation selected, virtual device disconnected |
| [home-1920x1080.png](home-1920x1080.png) | 1920×1080 | 100% / 96 | Simulation selected, virtual device disconnected |
| [simulation-running.png](simulation-running.png) | 1920×1080 | 100% / 96 | Simulation running, both fan airflow signals plotted |
| [actuator-manual-control.png](actuator-manual-control.png) | 1920×1080 | 100% / 96 | Simulation running, manual SA fan request acknowledged |
| [airflow-formula-settings.png](airflow-formula-settings.png) | 1920×1080 | 100% / 96 | Simulation running, cropped to the calibration dialog with synthetic previews |
| [trend-multi-axis.png](trend-multi-axis.png) | 1920×1080 | 100% / 96 | Simulation running, four Y axes including a logarithmic speed axis with Shift cursor readout |
| [trend-axis-settings.png](trend-axis-settings.png) | 1920×1080 | 100% / 96 | Simulation running, cropped to the axis and curve assignment dialog |

The shots validate the Qt layouts and simulated interactions. Licensed REFPROP was unavailable in this environment.
