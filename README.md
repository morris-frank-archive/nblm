<img src="icons/icon.png" align="left" width="160" hspace="16" alt="nblm logo">

<h3>nblm</h3>

<p>
  <sub>A SOILYTIX TOOL · NOTEBOOKLM, EVERY ACCOUNT, ONE FOLDER</sub>
  <br>
  <strong>Syncs NotebookLM notebooks and audio overviews from every Google account in a Chrome profile, plus NotebookLM Enterprise, into one local folder, and creates a notebook from files.</strong>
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

`nblm` is one command. Every run syncs first; paths on the command line add a new notebook
after the sync.

- **Every account in a Chrome profile.** Reads the profile's cookies and walks its account
  switcher (`authuser` 0, 1, ...), so each signed-in Google account's notebooks on
  `notebook.google.com` are synced without listing accounts anywhere. An account whose
  session has expired is reported and skipped.
- **One combined folder.** Each notebook gets `notebook.json`, `artifacts.json` and its
  audio overviews (`.m4a`); `index.json` lists them all. A notebook visible to several
  accounts appears once, listing all of them. Audio already on disk is not fetched again.
- **NotebookLM Enterprise.** Enterprise accounts are synced through the official API
  (`v1alpha`, Pre-GA), as metadata only: the API has no audio GET, and the enterprise web
  RPCs refuse cookie auth.
- **Create from files.** Uploads the given files to the first enterprise account (a folder
  means all its files, recursively, skipping dotfiles), waits for processing, starts an
  audio overview and opens the notebook.

The consumer side uses the web UI's undocumented `batchexecute` RPCs, so a Google release
can break it without notice. It never deletes or edits a remote notebook. Both sides list
"recently viewed" notebooks, the only list call there is.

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
| `-a EMAIL` | enterprise account that creates the notebook (default: the first) |

Output in `notebooks/`: `<notebook-id>/notebook.json`, `artifacts.json`, the audio files,
and `index.json` with title, accounts, backend, source count, audio paths and URL.

## Configuration

Accounts live in `accounts.toml` (gitignored): copy `accounts.example.toml`. A `[[chrome]]`
entry names a Chrome profile directory, and every account in its switcher is synced
(`skip` leaves some out). An `[[enterprise]]` entry is a gcloud account with its project
number and location. Without the file, `nblm` uses the variables below.

| Variable | Default | Consumed by |
|---|---|---|
| `NOTEBOOKLM_CHROME_PROFILE` | `Default` | Chrome profile to sync, without `accounts.toml` |
| `NOTEBOOKLM_PROJECT_NUMBER` | — (no enterprise sync) | enterprise fallback |
| `NOTEBOOKLM_LOCATION` | `global` | enterprise fallback |
| `NOTEBOOKLM_ENDPOINT_LOCATION` | `NOTEBOOKLM_LOCATION` | enterprise fallback |
| `NBLM_ACCOUNTS` | `./accounts.toml` | account list |
| `NBLM_OUT` | `./notebooks` | sync output |

See `.env.example` for the reasoning. No variable is a secret: credentials come from
gcloud and the Chrome cookie store, which macOS unlocks through the Keychain prompt for
"Chrome Safe Storage" on first run.

## Development

`mise run check` is the definition of done: the prek hooks over every file (ruff format,
ruff check, file hygiene, gitleaks), `gitleaks dir`, and `osv-scanner` on `uv.lock`. CI
runs the same task. `AGENTS.md` is the working agreement.
