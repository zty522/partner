# Partner

English | [中文](README.zh.md)

Partner is an open-source, local-first general-purpose agent harness. One `partner` process on your machine runs the agent loop, workspace tools, desktop (CUA) actions, sub-agents and persistent event-flow jobs; the web console at `http://127.0.0.1:8765/` is the only user entry.

Documentation: [docs/README.md](docs/README.md)

## Developer preview

Partner is in _developer preview_ and iterating rapidly. **THERE WILL BE COMPATIBILITY-BREAKING CHANGES.**

Review [AGENTS.md](AGENTS.md) and the security notes in `docs/` before running the project. Never commit API keys, tokens, internal addresses or personal identifiers: local private data (`docs-local/`, `benchmark/local/`, `config/`) is never tracked.

## Run

### Install with one command

Requires **Git** and **Python 3.10+**. The installer creates an isolated `.venv`; no sudo or administrator rights are needed.

Linux / macOS:

```sh
curl -fsSL https://raw.githubusercontent.com/zty522/partner/main/scripts/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/zty522/partner/main/scripts/install.ps1 | iex
```

Start the local core and open the console:

```sh
partner
```

Open <http://127.0.0.1:8765/>. On first use click **API Settings** next to the message box and fill in `base_url`, `model` and the API key; settings are saved to `<workspace>/config/api.json` and are never committed. Run `partner --help` for ports, workspaces, `--status` and `--stop`.

On Windows the installer also installs the desktop shell (`<install>\app\PartnerApp.exe`) and creates a **Partner** shortcut on the Desktop and in the Start Menu: double-click it to start the core and open the app window (closing the window stops the core). On Linux/macOS use the browser page above.

### Run from source

```sh
git clone https://github.com/zty522/partner.git
cd partner
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
partner
```

`partner` is the console script installed by `pip install -e .`; see `scripts/install.sh` / `scripts/install.ps1` for the packaged install path.

## Install locations

| OS | Install dir (code + `.venv`) | `partner` command | Workspace (config, state, logs) |
|---|---|---|---|
| Linux / macOS | `~/.partner` | `~/.local/bin/partner` | `~/.local/share/partner-desktop/workspace` |
| Windows | `%USERPROFILE%\.partner` | `%USERPROFILE%\.partner\partner.cmd` | `%LOCALAPPDATA%\Partner\workspace` |

Change the install paths with `--dir` / `-InstallDir` and `--bin-dir` / `-BinDir`; move the workspace with
`--workspace <dir>` or `PARTNER_WORKSPACE=<dir>`. The desktop data root (`%LOCALAPPDATA%\Partner` on
Windows, `~/.local/share/partner-desktop` elsewhere) also holds `config/`, `run/` and `logs/`.
API keys live in `<workspace>/config/api.json` and never leave your machine. On Windows the desktop shell lives in `<install>\app\` (see `desktop/windows/app/README.md`).

## Community and support

- Submit feedback or bug reports through [GitHub Issues](https://github.com/zty522/partner/issues).

## Contributing

See [AGENTS.md](AGENTS.md) for the working contract and verification rules.

## Development

Start with the [documentation index](docs/README.md) and [AGENTS.md](AGENTS.md).

`bash scripts/ci.sh` runs the full check suite (compileall, pytest, frontend tests, docs check, benchmark fast suite, flow definitions, field wiring, release and architecture checks). Frontend work lives in `partner/web/frontend_src` (`npm test -- --run`, `npm run build`).

`docs/` is tracked; `docs-local/` and `benchmark/local/` stay local-only. Before every push run `scripts/security/prepush_check.sh`.

## License

[Apache-2.0](LICENSE)
