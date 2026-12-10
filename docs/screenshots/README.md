# ThermoLab GUI acceptance screenshots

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
