# Partner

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

Open <http://127.0.0.1:8765/>. On first use click **API Settings** next to the message box (or **Settings** at the bottom of the sidebar) and fill in `base_url`, `model` and the API key; settings are saved to `<workspace>/config/api.json` and are never committed. Run `partner --help` for ports, workspaces, `--status` and `--stop`.

On Windows the installer also installs the desktop shell (`<install>\app\PartnerApp.exe`) and creates a **Partner** shortcut on the Desktop and in the Start Menu: double-click it to start the core and open the app window (closing the window stops the core). On Linux/macOS use the browser page above.

### Settings and where your data lives

The sidebar has one entry at the bottom — **Settings**. It has three sections:

- **Remote server** (optional): connect the console to a Partner core running on another machine over an SSH tunnel (`ssh -N -L 8766:127.0.0.1:8765 user@host`). Remote is a feature, not a requirement — without it Partner runs fully locally.
- **API configuration**: the same form as the composer's API Settings (default provider, models, keys). Keys are write-only and stored in `<workspace>/config/api.json`.
- **Install & locations**: install dir, workspace, desktop data root and the conversation folder, with copy / open-folder buttons (open-folder needs a desktop session on the machine running the core).

Conversations are stored as JSON files under `<workspace>/conversations/` — `%LOCALAPPDATA%\Partner\workspace\conversations` on Windows, `~/partner_workspace/conversations` on a server. The sidebar lists them newest first and opens one on demand.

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

## Computer Use (CUA)

Computer Use is opt-in: `<workspace>/config/cua.json` must set `"enabled": true` and list the allowed apps. The default CUA engine is the Freefall-style line-command planner: the model streams short command lines (`screenshot`, `click X Y`, `type "text"`, `press ctrl+l`, ...), and each line is validated and executed through the normal `computer_use` approval, audit and bridge path. Set `"engine": "tool"` to fall back to the original tool-calling agent loop.

`engine_mode` selects the behavior: `drive` executes, `dry_run` plans and records without dispatching, and `guide` only explains and points (no action commands). `stream`, `max_seconds` (default 1800) and the step budget bound a run. A deterministic risk gate in `partner/cua/safety.py` gates sensitive actions: message sending, deletion/overwrite, payments, credentials, exit/close, system/registry commands and destructive shell text. A `confirm` action is always shown as a manual approval, even in automatic approval mode; an unrecoverable `deny` is refused before dispatch.

Instant commands such as `open notepad`, `screenshot`, `type "hello"` or `scroll down 2` can run through the opt-in CUA entry fast path (`"instant": true`, `engine_mode: "drive"`) without a model call, through the same service, hooks, approval and risk gate. The authenticated internal `/cua-live` page shows the latest frame, action timeline, model/mode and cancellation controls; frame pushes remain an optional Windows bridge-side contract. `planner_model` can select an independent Freefall model (empty follows the chat model). `scripts/cua_bench.py` provides deterministic fake-bridge/scripted-model scenarios and does not claim provider latency unless an explicit live run records it. See [docs/rsi/interfaces/web-cua.md](docs/rsi/interfaces/web-cua.md) for details and the Windows bridge-side contract.

## External literature research

The knowledge layer can search arXiv, Crossref, OpenAlex and Semantic Scholar (with
an optional generic web adapter that is **off by default**) through
`partner.knowledge.search_external` / `searcher.search_external`. Results are
deduplicated into one record shape with citation formatting, per-source rate
limits, bounded retries/timeouts, an optional bounded cache and explicit offline
fallbacks. Pass `sources=("web",)` only with a configured
`PARTNER_WEB_SEARCH_URL`; this search adapter does not fetch arbitrary result
URLs. Pass `allow_network=False` for a cache-only read. `PARTNER_EXTERNAL_SEARCH_LIVE=1`
enables the opt-in live test, not normal operation. Provider availability is
best-effort (arXiv/Semantic Scholar may be throttled), and cached/degraded
results are labeled rather than presented as fresh. Page retrieval and prompt
handling remain subject to the bounded fetch path and documented follow-ups;
this is not a claim of SSRF isolation or full-text retrieval. The research flow
uses the client as a last literature fallback. See
[docs/rsi/interfaces/research-external.md](docs/rsi/interfaces/research-external.md)
and [ADR 0123](docs/rsi/adr/0123-external-research-adapters.md).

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
