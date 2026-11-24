# AGENTS.md

Working agreement for `nblm`, for humans and agents.

## Golden rules

1. **One file, one command.** `nblm.py` is the whole tool (it lives in the skill, see Layout). Bare `nblm` syncs; paths add a
   create after the sync. New behaviour is a flag on that command, not a subcommand,
   until there is a second real verb.
2. **Sync is read-only on NotebookLM.** It may write anything under `$NBLM_OUT`, never delete
   or modify a remote notebook; create is the only NotebookLM write. With `[zotero]` set, sync
   shares the notebook with the `share` readers and files its audio in Zotero: one Audio
   Recording item (audio + transcript) Related to each source paper, recorded in `zotero.json`
   so it is never added twice. It only adds items and Related links; it never deletes a Zotero item.
3. **One failure never stops the others.** An account, notebook or audio fetch that fails
   is reported on stderr and skipped.
4. **Accounts are data.** Per-user identities live in the gitignored `accounts.toml`;
   never hard-code an email, project number or Chrome profile in code. Chrome accounts are
   discovered from the switcher, not listed.
5. **The web side is unofficial.** Everything that touches `notebook.google.com` goes through
   `Session` and the `sync_web`/`web_audio` parsers; note the date of any observed payload
   layout next to the code that parses it.

## Layout

| Path | Holds |
|---|---|
| `skills/nblm/scripts/nblm.py` | the CLI: accounts, web session (Chrome), enterprise API client, sync, create; PEP 723 header so the skill runs it with `uv run --script` |
| `nblm.py` | symlink to the above, so the package and `./accounts.toml` keep working from the repo root |
| `skills/nblm/SKILL.md` | the agent skill: input to source folder to notebook to audio (`npx skills add`) |
| `.claude-plugin/` | Claude Code plugin + marketplace manifests wrapping the skill |
| `accounts.example.toml` | shape of `accounts.toml` |
| `.env.example` | every environment variable |
| `osv-scanner.toml` | the scoped `cryptography` suppression and why |
| `notebooks/` | synced output, gitignored |

## Workflow

- `mise install`: cold start (tools, `uv sync --frozen`, git hook).
- `mise run check`: everything CI runs.
- Deps only via `uv add`; commit `uv.lock`.

## Definition of done

`mise run check` is green, `nblm` still syncs against a real account, and new remote calls
are on the `v1alpha` paths documented by Google or reuse the web UI's own RPC ids. Logic that can be checked without the network
gets a stdlib `unittest` in `tests/` (run by `mise run check`).
