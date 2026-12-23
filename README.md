# Simple PID Controller

A Home Assistant integration that runs a PID controller on any numeric entity, with live tuning and diagnostics in the UI. It is built on [simple-pid](https://simple-pid.readthedocs.io/en/latest/user_guide.html).

![Example of the PID output following a setpoint](assets/pid_example_graph.png)

- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [Sending the output to a device](#sending-the-output-to-a-device)
- [Setting the output yourself](#setting-the-output-yourself)
- [Tuning](#tuning)
- [Unit of measurement](#unit-of-measurement)

## Installation

Requires Home Assistant 2026.2 or newer.

<!-- ha-marketplace:exclude-start -->
**Marketplace (Home Assistant 2026.11+):** open **Settings > Marketplace**, search for **Simple PID Controller** and select **Install**. An existing HACS installation is migrated automatically.

**HACS (2026.10 and older):** search for **Simple PID Controller** in HACS, download it and restart Home Assistant.

**Manual:** copy `custom_components/simple_pid_controller` to `/config/custom_components/` and restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

**Removal:** go to **Settings > Devices & Services > Simple PID Controller** and delete the entry. After a manual installation, also delete the folder and restart.

## Configuration

Go to **Settings > Devices & Services > Add Integration > Simple PID Controller** and enter:

- **Name**, for example "Heater controller".
- **Input entity (PV)**: the measured value to control, such as `sensor.living_room_temperature`. A `sensor`, `number` or `input_number` with a numeric state; entities of a PID controller itself cannot be used.
- **Minimum/Maximum Input Range**: the range of `Setpoint`.
- **Minimum/Maximum Output Range**: the range of `Output Min`, `Output Max` and `Startup Value`.

The ranges default to 0–100. Change them, the input entity or the step size of each number later with **Configure**; this restarts the controller in its start mode.

## Entities

| Entity | Purpose |
|---|---|
| `PID Output` | The calculated output (CV, *u*) |
| `Setpoint` | Target for the input (SP, *w*). A new controller starts with the measured value, so it does nothing until you choose a target |
| `Kp`, `Ki`, `Kd` | Gains. Use negative gains when a higher output lowers the input, as with cooling |
| `Output Min`, `Output Max` | Limits of the output |
| `Sample Time` | Seconds between calculations, 10 by default |
| `Auto Mode` | Off: the output holds its value |
| `PID Start Mode`, `Startup Value` | Where the output starts when the controller starts or `Auto Mode` is switched on: `Zero start`, `Last known value` or `Startup value`, within the limits |
| `Proportional on Measurement` | Bases the P term on the change of the input instead of on the error |
| `Windup Protection` | Keeps the integral within the output limits |
| `P/I/D contribution`, `I delta`, `Error`, `Actual Sample Time` | Diagnostics, disabled by default. `Error` shows input − setpoint, the opposite of the usual control error *e = w − y* |

The controller calculates every `Sample Time`, and also when one of its settings changes. When the input is unavailable or not a number, `PID Output` becomes unavailable and the calculation resumes once the input is back.

## Sending the output to a device

The controller only calculates; it does not drive a device. This automation blueprint passes the output on to a `number`, `input_number` or `climate` entity:

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fbvweerd%2Fsimple_pid_controller%2Fblob%2Fdev%2Fblueprints%2Fautomation%2Fsimple_pid_controller%2Fpid_output_to_entity.yaml)

Or import it by URL:

```
https://github.com/bvweerd/simple_pid_controller/blob/dev/blueprints/automation/simple_pid_controller/pid_output_to_entity.yaml
```

Create an automation from it and choose the sensor ending in `_pid_output` and the target entity. It sends every change, clamped to the target's own minimum and maximum, and sends nothing while the output is unknown or the target unavailable.

> [!WARNING]
> When the input sensor fails, nothing is sent and **the device keeps its last value**: a heater at 100 % stays at 100 %. If that can do harm, add an automation that switches the device to a safe value when `PID Output` becomes unavailable, and rely on the device's own protection. A sensor that hangs on an old value is not detected either.

For a climate entity the output becomes the target temperature, so the thermostat's own control loop still runs underneath (cascade control). Only thermostats with a single target temperature are supported, not `heat_cool` mode.

## Setting the output yourself

The action `simple_pid_controller.set_output` takes one PID Output sensor, and either a `value` between `Output Min` and `Output Max` or a `preset`: `zero_start`, `last_known_value` or `startup_value`.

```yaml
action: simple_pid_controller.set_output
target:
  entity_id: sensor.heater_controller_pid_output
data:
  value: 20
```

With `Auto Mode` on, the controller continues from this value; with it off, the output stays there.

## Tuning

**P** reacts to the present error, **I** removes the error that remains, **D** damps fast changes.

**By trial and error**

1. Set `Ki` and `Kd` to 0 and start with a small `Kp`, such as 1.
2. Raise `Kp` until the input oscillates, then halve it.
3. Raise `Ki` until the remaining error disappears.
4. Add some `Kd` if it overshoots.

**Ziegler–Nichols:** with `Ki` and `Kd` at 0, raise `Kp` until the oscillation is sustained. With that gain *Ku* and the period *Pu* in seconds: `Kp = 0.6 × Ku`, `Ki = 1.2 × Ku / Pu`, `Kd = 0.075 × Ku × Pu`.

**The I term seems stuck at a limit.** With windup protection the integral stays within `Output Min` and `Output Max`, also at the start: with a minimum of 3 it cannot be below 3, and with `Ki = 0` it stays there. That is expected. For a device with a minimum above zero, such as an EV charger that needs 6 A, use a modest `Kp` and a small, non-zero `Ki`.

## Unit of measurement

`PID Output` has no unit, because it depends on the application. Set one in `customize.yaml`:

```yaml
sensor.heater_controller_pid_output:
  device_class: temperature
  unit_of_measurement: "°C"
```

Or make a separate template sensor:

```yaml
template:
  - sensor:
      - name: "Heater output"
        unit_of_measurement: "°C"
        device_class: temperature
        state_class: measurement
        state: "{{ states('sensor.heater_controller_pid_output') }}"
        availability: "{{ has_value('sensor.heater_controller_pid_output') }}"
```

## Support

[Report a bug or request a feature](https://github.com/bvweerd/simple_pid_controller/issues). Download the diagnostics from the integration page and attach them.
