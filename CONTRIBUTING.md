# Developer workflow

Plain-language rules for working on Apex Dash.

## Branches

- **`main` is what members get.** It only changes when a release is published. Don't commit straight to `main`.
- **`dev` is where work in progress goes.** Make changes on `dev`, test them, and commit there.

```
git switch dev          # start working
...edit and test...
git add -A              # personal settings and backups are ignored, so they won't be added
git commit -m "What changed"
git push origin dev
```

## Releasing

When `dev` is tested and ready, publish it with one command from the Dash folder:

```
powershell -ExecutionPolicy Bypass -File tools\release.ps1 -Version 0.5.1-beta -NotesFile notes.md
```

The script brings `dev` into `main`, checks that no personal settings, backups, webhook links or keys
would be published, sets the `VERSION` file, builds `Apex-Dash-Playtest.zip`, publishes the GitHub
Release and prints its link. Add `-Prerelease` to mark it as a pre-release, or `-DryRun` to run all
the checks and build the zip without publishing anything.

## Updating

- **Members** (installed from the zip): start the Dash, then click **UPDATE DASH** in the small
  **Apex Dash** window. It downloads the latest release, keeps every personal setting, and restarts
  the Dash. **ROLL BACK LAST UPDATE** puts the previous version back.
- **This PC** (a git copy): **UPDATE DASH** runs `git pull --ff-only` on the current branch. If files
  were changed and not committed, it stops and says so instead of overwriting anything.

## Files that never go to GitHub

Personal settings (`qrf.json`, `betty.json`, `keybinds.json`, ...), `.venv`, `edge-profile`, logs,
and hand-made backups (`*.bak-*`, `_deploy-backup-*`). Old backups can be moved out of the folder
instead of deleted.
