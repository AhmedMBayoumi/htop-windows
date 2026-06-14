# Htop for Windows

A Windows clone of Linux **htop**, written in Python with Tkinter, plus a
companion **Flow Launcher** plugin. It shows per-core CPU meters, memory and
swap bars, system load and uptime, and a sortable, searchable process table,
all rendered to look like the classic terminal UI but inside a real,
customisable window.

The app reads process data through the native Windows
`NtQuerySystemInformation` API, so it runs without administrator rights
(administrator is only needed to kill or change the priority of processes owned
by other users or the system).

## Download

Prebuilt package (no Python required):

**[Download HtopWindows.zip](https://github.com/AhmedMBayoumi/htop-windows/releases/latest/download/HtopWindows.zip)** — or browse all builds on the [Releases page](https://github.com/AhmedMBayoumi/htop-windows/releases/latest).

The zip contains:

- `app/dist/HtopWindows.exe` — the prebuilt application.
- `installer/` — the one-click PowerShell installer (`Install-HtopWindows.ps1`),
  the uninstaller (`Uninstall-HtopWindows.ps1` / `Uninstall.bat`), and an Inno
  Setup wizard script.
- `flow-launcher-plugin/` — the Flow Launcher plugin (with `psutil` bundled).
- `HOW_TO_RUN.txt` — step-by-step instructions for every install option.
- The full source code.

After unzipping, either run `app/dist/HtopWindows.exe` directly or run
`installer/Install-HtopWindows.ps1` to add Start Menu and Desktop shortcuts.

## Components

| Path | What it is |
|------|------------|
| `app/htop_windows.py` | The application (single file). |
| `app/build_exe.bat` | Builds a standalone `HtopWindows.exe` with PyInstaller. |
| `installer/` | PowerShell one-click installer and an Inno Setup wizard script. |
| `flow-launcher-plugin/` | Flow Launcher plugin (`htop` keyword). |
| `HOW_TO_RUN.txt` | Detailed end-user instructions for every install path. |

## Features

- htop-style layout: per-core CPU meters, memory and swap bars, task/load/uptime
  summary, and a process table (PID, USER, PRI, NI, VIRT, RES, CPU%, MEM, TIME+,
  command).
- Sortable columns. Click a header to sort; click again to reverse. Sort can
  also be cycled from the keyboard.
- Live search/filter. Type to filter the list; the filter can stay applied with
  the search box hidden.
- The selection follows the actual process, not the row position, so the
  highlight stays on the same process as the list refreshes or as you search and
  clear.
- Adjustable memory column: show MEM as a percentage, as a value in MB/GB, or
  both.
- Process actions: kill, force kill, restart, raise/lower priority, and copy a
  process's PID or name from a right-click menu that matches the app theme.
- Custom window frame: a borderless window with its own draggable title bar,
  minimise/maximise/close buttons and a resize grip, or switch back to the
  native Windows frame. Border colour and thickness are configurable.
- Configurable global show/hide hotkey (default `Ctrl+Alt+H`) via the Win32
  `RegisterHotKey` API.
- Extensive theming through the in-app Setup window (tabbed): opacity, colours,
  meter fill character and colour thresholds, table warning/hot thresholds,
  fonts, two-column CPU layout, always-on-top, and a reset-to-defaults button.
  All UI windows (Setup, Help, menus) share the same theme.
- Bundled "Fira Code" font, loaded at runtime, plus a font picker.
- Background-thread sampling so the UI does not block, with a worker pool that
  resolves per-process owner and executable path off the sampling thread. On a
  free-threaded (no-GIL) Python build those lookups run in parallel.
- Flow Launcher plugin: type `htop` for a live CPU/RAM summary, list and kill
  the heaviest processes, or open the full app.

Settings are saved to `%APPDATA%\HtopWindows\config.json`.

## Function keys

```
F1 Help    F2 Setup   F3 Search   F4 Tree   F5 Sort by
F6 Pri -   F7 Pri +   F8 Kill     F9 Quit
```

`F6` / `F7` lower and raise the selected process's priority. The number keys
`1`-`9` mirror `F1`-`F9`, and the labels on the bottom bar are clickable.

## Requirements

- Windows 10 or 11
- Python 3.9 or newer (developed and tested on Python 3.14, including the
  free-threaded build)
- `psutil` (see `app/requirements.txt`)

## Running from source

```bat
cd app
pip install -r requirements.txt
python htop_windows.py
```

## Building a standalone executable

```bat
cd app
build_exe.bat
```

This installs PyInstaller and produces `app/dist/HtopWindows.exe`, which runs on
machines without Python installed. (Build output is not committed to the repo.)

## Installing (Windows)

Run the one-click installer:

```
powershell -ExecutionPolicy Bypass -File installer/Install-HtopWindows.ps1
```

It creates Desktop and Start Menu shortcuts and an entry in "Apps & features".
Add `-StartAtLogin` to start the app at login. Uninstall from "Apps & features",
the Start Menu, or `installer/Uninstall.bat`. See `HOW_TO_RUN.txt` for the Inno
Setup wizard option and full details.

## Flow Launcher plugin

1. Copy the `flow-launcher-plugin` folder into
   `%APPDATA%\FlowLauncher\Plugins\` (rename it, e.g. `Htop`).
2. Run `setup.bat` inside that folder once to install its `psutil` dependency.
3. Restart Flow Launcher.

Then type `htop` in Flow Launcher. Add a name to filter (`htop chrome`), press
Enter on a process to kill it, or open the full app from the summary line.

## License

Released under the MIT License. See [LICENSE](LICENSE).

The bundled Fira Code font is licensed separately under the SIL Open Font
License; see <https://github.com/tonsky/FiraCode>.

Author: Ahmed Bayoumi.
