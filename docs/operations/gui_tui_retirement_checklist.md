# GUI / TUI retirement checklist (2026-09-17)

**Status:** `static_implemented` (no runtime started, no test executed).

The user-approved scope was: remove the desktop GUI and the textual TUI
in favour of the new Web workbench + the ``partner_submit`` CLI, while
keeping the QQ bot, the application service, and the management CLI.

## Moved to archive

The following paths were moved to
``shells/archive/retired_frontend_20260917/`` (preserved verbatim per
AGENTS.md "preserve user changes and historical records"):

| Original | Archive location |
|---|---|
| ``shells/frontend/desktop_gui/`` | ``shells/archive/retired_frontend_20260917/desktop_gui/`` |
| ``shells/frontend/tui/`` | ``shells/archive/retired_frontend_20260917/tui/`` |
| ``shells/partner_gui_entry.py`` | ``shells/archive/retired_frontend_20260917/partner_gui_entry.py`` |
| ``shells/partner_installer.iss`` | ``shells/archive/retired_frontend_20260917/partner_installer.iss`` |
| ``shells/partner_windows.spec`` | ``shells/archive/retired_frontend_20260917/partner_windows.spec`` |
| ``shells/build_windows_gui.ps1`` | ``shells/archive/retired_frontend_20260917/build_windows_gui.ps1`` |
| ``shells/build_windows_gui_simple.bat`` | ``shells/archive/retired_frontend_20260917/build_windows_gui_simple.bat`` |
| ``shells/launch_partner.bat`` | ``shells/archive/retired_frontend_20260917/launch_partner.bat`` |

## pyproject.toml changes

Removed:

* ``textual>=0.70`` (TUI runtime)
* ``PySide6>=6.7; platform_system == 'Windows'`` (GUI runtime)
* ``desktop = ["PySide6>=6.7"]`` extras definition
* ``"frontend/desktop_gui/assets/*"`` package data

The GUI/TUI packages were **not** removed from ``package_data`` /
``include`` because ``desktop_gui`` no longer exists in the package
hierarchy; if any references remain they will surface in the next
verification pass.

## What was kept

* ``shells/frontend/qq_bot/`` — production QQ bot adapter
* ``shells/frontend/__init__.py`` — refreshed to point at the Web /
  CLI surface
* ``shells/bot_startup.sh``, ``shells/install.sh``, ``shells/release.sh``
* The Python `partner.cli` / `partner.__main__` entry points

## What was NOT done

* The QQ bot's transport code is unchanged. Live bot delivery / ACK
  cannot be verified until a future run.
* Web frontend (React/TypeScript) is **not** implemented; the
  ``partner/web/`` package contains a Python HTTP API skeleton only
  (see ``docs/operations/web_qq_architecture.md``).

## Verification commands (next run, not tonight)

```bash
# Ensure no remaining imports of the retired modules
python -m pyflakes partner 2>&1 | grep -E "desktop_gui|textual|PySide6" || echo "clean"

# Confirm no leftover package data lines
grep -nE "desktop_gui|textual|PySide6" pyproject.toml && echo "FAIL" || echo "clean"

# Confirm the archive is complete
ls shells/archive/retired_frontend_20260917/
```
