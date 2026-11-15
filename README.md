<img src="icons/icon.png" align="left" width="160" hspace="16" alt="nblm logo">

<h3>nblm</h3>

<p>
  <sub>A SOILYTIX TOOL · NOTEBOOKLM ENTERPRISE, EVERY ACCOUNT, ONE FOLDER</sub>
  <br>
  <strong>Syncs NotebookLM Enterprise notebooks and audio overviews from several Google accounts into one local folder, and creates a notebook from files.</strong>
  <br>
  <br>
  <img src="https://img.shields.io/badge/status-pre--release-8EDE3D?style=flat-square&amp;labelColor=16211B" alt="Pre-release">
  <a href=".python-version">
    <img src="https://img.shields.io/badge/python-3.13-1AB172?style=flat-square&amp;labelColor=16211B" alt="Python 3.13">
  </a>
  <img src="https://img.shields.io/badge/surfaces-cli-8EDE3D?style=flat-square&amp;labelColor=16211B" alt="Surfaces: CLI">
</p>

<br clear="left">

- [What it does](#what-it-does)
- [Install](#install)
- [Usage](#usage)
- [Configuration](#configuration)
- [Development](#development)

## What it does

`nblm` is one command over the NotebookLM Enterprise API (Pre-GA, `v1alpha`). Every run
syncs first; paths on the command line add a new notebook after the sync.

- **Sync across accounts.** Lists each account's notebooks, writes `notebook.json` per
  notebook and one merged `index.json`. A notebook visible to several accounts appears
  once, listing all of them. An account that fails is skipped, not fatal.
- **Audio overviews.** Downloads each notebook's audio once, through the web UI's
  undocumented `batchexecute` RPC with Chrome's cookies. This can break without notice,
  and is currently broken: it returns HTTP 400.
- **Create from files.** Uploads the given files (a folder means all its files,
  recursively, skipping dotfiles), waits for processing, starts an audio overview and
  opens the notebook.

It never deletes or edits a remote notebook. The list call is `listRecentlyViewed`, the
only one the API has, so a notebook nobody opened recently may be missing.

## Install

Needs mise and a signed-in `gcloud` (`gcloud auth login` per account). Everything else
comes from `mise.toml`.

```sh
git clone <this repo> && cd notebooklm
mise install
```

## Usage

| Command | Does |
|---|---|
| `nblm` | sync every account into `notebooks/` |
| `nblm PATH [PATH ...]` | sync, then create a notebook from the files |
| `-t TITLE` | notebook title (default: the folder or file name) |
| `-f FOCUS` | audio overview episode focus |
| `-l LANG` | audio language code (default: `en`) |
| `-a EMAIL` | account that creates the notebook (default: the first) |

Output in `notebooks/`: `<notebook-id>/notebook.json`, `audio-overview.json`, the audio
file, and `index.json` with title, accounts, source count, audio path and URL.

## Configuration

Accounts live in `accounts.toml` (gitignored): copy `accounts.example.toml`, one
`[[account]]` per Google identity with its project number, location, Chrome profile and
`authuser` index. Without it, `nblm` uses the active gcloud account and the variables below.

| Variable | Default | Consumed by |
|---|---|---|
| `NOTEBOOKLM_PROJECT_NUMBER` | — (required without `accounts.toml`) | single-account fallback |
| `NOTEBOOKLM_LOCATION` | `global` | single-account fallback |
| `NOTEBOOKLM_ENDPOINT_LOCATION` | `NOTEBOOKLM_LOCATION` | single-account fallback |
| `NOTEBOOKLM_CHROME_PROFILE` | `Default` | audio download |
| `NBLM_ACCOUNTS` | `./accounts.toml` | account list |
| `NBLM_OUT` | `./notebooks` | sync output |

See `.env.example` for the reasoning. No variable is a secret: credentials come from
gcloud and the Chrome cookie store.

## Development

`mise run check` is the definition of done: the prek hooks over every file (ruff format,
ruff check, file hygiene, gitleaks), `gitleaks dir`, and `osv-scanner` on `uv.lock`. CI
runs the same task. `AGENTS.md` is the working agreement.
