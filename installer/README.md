# Apex Dash installer

`Apex-Dash-Setup.exe` is a per-user Windows installer built with Inno Setup.

* Installs into `%LOCALAPPDATA%\Programs\Apex Dash`. No admin prompt.
* Includes a private Python 3.13 (python-build-standalone, with tkinter) in `python\`, plus every
  package the Dash uses (bridge, native window, ore/signature OCR). Members do not install Python.
* Adds **Apex Dash** shortcuts to the desktop and Start menu. Both start `python\pythonw.exe launcher.pyw`.
* Writes `apex-install.json` (`{"kind": "installer"}`). The updater uses it to update with Setup.exe.
* Settings stay next to the program, as in zip installs. Upgrades overwrite program files only.
* Before an upgrade or uninstall, Setup closes only this install's Dash (`apex_userdata.py close`).
* First install: offers to copy settings from an old zip folder (auto-detected, or pick it).
  `/IMPORTFROM=<folder>` does the same for silent installs.
* Silent update from the Dash: `/SILENT /RELAUNCHDASH=1` installs and starts the Dash again.
* Uninstall asks whether to keep settings. Silent uninstall keeps them unless `/REMOVESETTINGS=1`.

## Build

    python tools/build_installer.py [--worktree] [--out dist]

Needs `uv` or pip for the Windows wheels, and Inno Setup 6.3+ (ISCC.exe), or Inno Setup under Wine on Linux.
Output: `dist/Apex-Dash-Setup.exe` and `dist/Apex-Dash-Setup.exe.sha256`.

Without `--worktree`, the app files come from the last commit (HEAD).

## Release

* `tools/release.ps1` attaches `dist/Apex-Dash-Setup.exe` when it exists, and always publishes as Latest.
* Or publish the release, and the **Build installer** GitHub Actions workflow builds Setup.exe on
  windows-latest and attaches it to that release.
* Keep attaching `Apex-Dash-Playtest.zip` too, so zip installs can still update.
