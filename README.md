# corne_psp v2 — ZMK config

A handwired 6×3 + 3 split keyboard (Crkbd-style) built on two **nice!nano v2**
(`nice_nano@2.0.0//zmk`) with a **PSP analog joystick** on the right thumb as a
mouse / scroll input. Host layout: **Finnish (SFS-5966)**.

> Convention in this repo: left half = **central** (BLE host), right half =
> **peripheral** and owns the ADC the joystick is wired to.

## Hardware

| What | Where |
|---|---|
| Matrix | 4 rows × 7 cols per half, handwired, 1N4148 DO-35, `col2row` (band → row) |
| Rows | r0 D2/P0.17, r1 D3/P0.20, r2 D4/P0.22, r3 D5/P0.24 |
| Cols | c0 D6/P1.00, c1 D7/P0.11, c2 D8/P1.04, c3 D9/P1.06, c4 D10/P0.09, c5 D16/P0.10, **c6 D21/P0.31** |
| OLED | SSD1306 0.96" 128×64 on I²C0 — SDA D1/P0.06, SCL D0/P0.08 |
| Joystick | right half only: X = D19/P0.02 (AIN0), Y = D20/P0.29 (AIN5), `sampling-hz = <30>`, scale 1/80 |

> **⚠️ The 7th column pin is an assumption.** The hardware notes only listed six
> column pins for seven columns. `c6` is assigned to the spare `D21 / P0.31`
> (AIN7), chosen because the joystick already occupies `P0.02` and `P0.29`.
> If keys in the innermost column do nothing, this is the pin to check first.
>
> **⚠️ `i2c0` pins are overridden** in `corne_psp.dtsi`: nice!nano defaults I²C0
> to SDA P0.17 / SCL P0.20, which are matrix rows r0/r1 here. Do not remove the
> `i2c0_default` / `i2c0_sleep` overrides when merging new shield defaults.

## Files

| Path | Purpose |
|---|---|
| `config/corne_psp.keymap` | Layers, joystick/scroll wiring (`&js_listener`) |
| `config/boards/shields/corne_psp/corne_psp.dtsi` | Shared matrix, transform, I²C, OLED, input listener |
| `…/corne_psp_left.overlay` / `_right.overlay` | Per-half kscan, col-offset, analog-input (right) |
| `…/corne_psp_left.conf` / `_right.conf` | Per-half Kconfig (central vs peripheral, display, pointing) |
| `…/corne_psp_display.c` | LVGL canvas status widget (layer name, WPM, battery, BLE, spinner) |
| `build.yaml` | Three CI artifacts: `corne_psp_left`, `corne_psp_right`, `settings_reset` |
| `config/west.yml` | ZMK + `badjeff/zmk-analog-input-driver`, **pinned to commit SHAs** |
| `tools/lint_zmk_config.py` | Offline static linter (no toolchain needed) |
| `.github/workflows/lint.yml` | CI job that runs that linter on every push/PR |

Bumping ZMK: change the SHA in **both** `config/west.yml` and
`.github/workflows/build.yml` (they must match), and re-check the analog-input
driver revision in the same commit.

## Layers

| # | Name | How to reach | Notes |
|---|---|---|---|
| 0 | BASE | — | Finnish/SFS-5966 typing |
| 1 | ALT | hold left thumb `r3 c1` | numbers 1–0, symbols, `; : _` |
| 2 | ALT+ | ALT then Shift | shifted symbols / AltGr |
| 3 | NAV | hold right thumb `r3 c5` | BT, arrows/edit, media, `&bootloader` |
| 4 | FN | ALT + NAV (either order) | F1–F12 on the number slots |

Joystick: **pointer** on BASE/FN, **scroll** while **NAV or ALT** is held
(`scroller { layers = <1 3>; }`). Mouse clicks are on the left hand while NAV
is held — `left r3 c0 = MCLK`, `left r3 c5 = RCLK`, `left r3 c6 = LCLK` — so the
right thumb is free to push the stick. `left r0 c0` on NAV is `&sys_reset`.

The OLED battery percentage is drawn with a trailing `+` while USB power is
present (`usb_present` from ZMK's battery state) — on a nice!nano that usually
means charging.

## Static checks

`tools/lint_zmk_config.py` cross-checks the matrix transform against the keymap
binding counts, every `&behavior` / keycode against the *pinned* ZMK tree, the
layer graph, the shield wiring and the display constants:

```sh
git clone --depth 1 https://github.com/zmkfirmware/zmk /tmp/zmk   # at the SHA in west.yml
python3 tools/lint_zmk_config.py . /tmp/zmk
```

Exit status 1 means at least one FAIL finding; warnings never fail. The same
command runs in `.github/workflows/lint.yml`, which sparse-checks-out only
`app/dts`, `app/include`, `app/src` and `app/module` of the pinned ZMK revision
(the subtrees the symbol checks read - ~4 MB, no west build).

## Build & flash

1. Push to this repo (or run *Build ZMK firmware* manually in Actions).
2. Download the artifacts.
3. Flash with the reset button held + drag-and-drop of the `.uf2`:
   - `corne_psp_left.uf2` → **left** half (central) first, then
   - `corne_psp_right.uf2` → right half.
4. Odd behaviour after a big change (stuck layers, split not pairing)?
   Flash `settings_reset.uf2` to **both** halves, then re-flash 1–3 above.
5. Wipe bonds for a fresh pairing: `&bt BT_CLR` on NAV.

## Known caveats / open work

- **Battery vs. joystick (nRF52840 SAADC):** `nice_nano@2.0.0` reports battery via
  `zmk,battery-nrf-vddh`, which sets SAADC `oversampling = 4`; the analog-input
  driver README notes that this can stall analog reads. If the joystick dies
  after ~1 minute of uptime, that is the cause.
- The stick pots sit across 3.3 V permanently, so expect idle drain on the right
  half. `sampling-hz` is already downshifted to 30 Hz (was 50 Hz), cutting the
  SAADC wake-ups by ~40 %; the remaining win would be a GPIO-switched rail on the stick's
  VCC (see the analog-input driver README's pointer to
  `analog-axis-hires-input-zephyr-module`).
- No `README`-level keymap diagram for the 7th column yet — see the transform in
  `corne_psp.dtsi`.
