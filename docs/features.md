# Features

The last column shows what Boreas uses on Linux for each feature.

| Feature | Boreas | Linux interface |
|---|---|---|
| Silent / Balanced / Turbo | ✓ | `platform_profile` |
| Custom modes (Custom 1, 2, ...) | ✓ | based on a built-in mode (same `platform_profile`) |
| Per-mode fan curves | ✓ (CPU, GPU, mid) | `asus_custom_fan_curve` hwmon |
| CPU Boost mode (per mode) | ✓ (see notes) | `cpufreq/boost`, `energy_performance_preference` |
| Power profile (per mode) | ✓ (see notes) | `cpufreq/scaling_governor` |
| Power limits (SPL/SPPT/FPPT) | ✓ (per mode, separate limits on AC and battery) | asus-armoury `ppt_*` |
| NVIDIA Dynamic Boost / temp target | ✓ | asus-armoury `nv_*` |
| CPU temperature target (75-95 °C, per mode) | ✓ | Software feedback through asus-armoury |
| The CPU's own temperature ceiling (SMU, AMD Ryzen) | ✓ (see notes) | Boreas's own `boreas_smu` kernel module (DKMS) |
| Auto mode on battery / AC | ✓ | `power_supply` |
| GPU modes | ✓ (see notes) | `dgpu_disable`, `gpu_mux_mode`, cardwire D-Bus |
| Refresh rate: lowest, max or Auto | ✓ (KDE only) | `kscreen-doctor` |
| Panel overdrive | ✓ | `panel_overdrive` |
| Keyboard Aura effects | ✓ (see notes) | hidraw, report 0x5D (output report) |
| Per-key keyboard colors (Strix G713 / G733P layout) | ✓ | Aura USB HID, `0x5D 0xBC` direct packets |
| Keyboard color that follows the CPU temperature, GPU mode or battery | ✓ | hidraw, written by the service |
| Keyboard color on TUF models without an Aura USB device | ✓ (one color, no zones) | `asus::kbd_backlight/kbd_rgb_mode` |
| Keyboard brightness | ✓ | `asus::kbd_backlight` |
| ROG key: open Boreas or next mode | ✓ | evdev `KEY_PROG1` from the N-KEY HID device; `KEY_PROG3` from asus-nb-wmi |
| Fan key: next mode when the kernel does not switch it | ✓ | evdev `KEY_PROG4` from the N-KEY HID device; `KEY_FN_F5` from asus-nb-wmi |
| Fan key color follows performance mode with static, per-key and sensor-driven lighting | ✓ (supported per-key layouts) | Aura USB HID direct packets |
| Charge limit | ✓ | `charge_control_end_threshold` |
| Fn+F5 | ✓ | the service watches `platform_profile` and re-applies the mode's settings |
| Re-apply after sleep | ✓ | systemd-sleep hook |

## Notes

**CPU Boost mode.** The policies are:

- Default
- Disabled
- Efficient
- Balanced
- Aggressive
- Max

**Power profile.** The choices are Default, Power saver and Performance.
It sets the CPU frequency governor.
The desktop power menu did this before Boreas masked power-profiles-daemon.

**The CPU's own temperature ceiling.** It is on by default.
It needs `\_SB.AM00` in the BIOS, except on Renoir, Lucienne and Cezanne (Ryzen 4000 and 5000 mobile).
There the BIOS writes the SMU mailbox without a lock, so the module uses its own lock only.

**GPU modes.** Eco, Standard, Optimized and Ultimate. cardwire adds Smart.

- Firmware Eco and Optimized need an NVIDIA dGPU.
- cardwire has no Optimized.
- Radeon with cardwire is untested.

**Refresh rate.** Auto also turns panel overdrive on and off with AC.

**Keyboard Aura effects.**

- All keyboards: static, breathe with two colors, cycle and strobe.
- Rainbow: all keyboards except single-zone ones.
- Per-key keyboards also get Star, Rain, Highlight, Laser, Ripple, Comet and Flash.
- Four-zone keyboards: a color for each zone.

**Per-key keyboard colors.** On a per-key controller with the Strix 17 (G713 / G733P)
body, choose **Per-key colors**, then **Edit key colors…**. Select keys, choose a
color or Off, and press Apply; the editor stays open. Unset keys are off. Backspace,
Enter, right Shift, Space, right Alt and the lightbar each control all their LED segments together.
Brightness stays under the existing keyboard brightness control. Colors are restored at
boot and after sleep. Other bodies need their own verified layout before this mode is offered.

`boreasctl aura-key esc '#ff0000' w '#ffffff'` sets individual keys and switches to
per-key colors. Additional key/color pairs update the saved colors; `off` turns a key
off. `boreasctl aura keys` switches to the saved colors. Key IDs are in
[`boreas/keylayout.py`](../boreas/keylayout.py). Quote hex colors so the shell does
not treat `#` as a comment.

**Keyboard color on TUF models.** Without an Aura USB device, Boreas uses the firmware path.
It offers static, breathe, cycle and strobe with one color, and the colors that follow the machine.

**ROG and fan keys.** Choose their actions in the Keyboard card, or use `boreasctl rog-key open|next|none`
and `boreasctl fan-key next|none`. The fan key waits one second and switches modes only if the kernel
has left `platform_profile` unchanged. The ROG key opens the running tray app, including when it was
started with `boreas --hidden`; keep the tray app running (Start at login) to use this action.
The service finds input devices again after reconnect or resume and leaves the keys available to the desktop.

## Not yet

- AniMe/Slash matrix
- GPU clock offsets
- AMD Ryzen CPU undervolt (Curve Optimizer)
- peripherals (mouse, headset)
- fan hysteresis
- keyboard light sleep/shutdown settings (Aura power)
- separate keyboard brightness for AC/battery
- one-time 100 % charge
- boot sound (`boot_sound`)
- USB-C charging mode

## How it is built

Boreas is written from scratch for Linux in Python and Qt, with a small C kernel module.
The optional cardwire backend uses the official daemon over D-Bus. Boreas does not bundle cardwire code.
Hardware references from other projects are listed in the [third-party notices](../THIRD_PARTY_NOTICES.md).
