<img src="icons/icon.png" align="left" width="128" hspace="16" alt="nblm icon">

<h3>nblm</h3>

<p>
  <sub>SOURCES IN, AUDIO OVERVIEW OUT</sub>
  <br>
  <strong>Every NotebookLM notebook from every signed-in account in one terminal list, and a new notebook with its audio overview from a folder, files or Zotero links.</strong>
  <br>
  <br>
  <a href="https://github.com/morris-frank/nblm/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/morris-frank/nblm/ci.yml?style=flat-square&amp;label=CI&amp;labelColor=16211B&amp;color=1AB172" alt="CI">
  </a>
  <img src="https://img.shields.io/badge/install-brew%20HEAD-8EDE3D?style=flat-square&amp;labelColor=16211B" alt="Installs with brew from HEAD">
  <a href="nblm.py">
    <img src="https://img.shields.io/badge/python-3.13-1AB172?style=flat-square&amp;labelColor=16211B" alt="Python 3.13">
  </a>
  <img src="https://img.shields.io/badge/runs%20on-macOS-8EDE3D?style=flat-square&amp;labelColor=16211B" alt="Runs on macOS">
</p>

<br clear="left">

- [What it does](#what-it-does)
- [Install](#install)
- [Usage](#usage)
- [Configuration](#configuration)
- [Development](#development)

## What it does

One PEP 723 script, run by `uv`, so nothing but `uv` needs installing.

- **One list of every notebook.** Consumer NotebookLM accounts are read with the cookies of a
  Chrome profile; NotebookLM Enterprise accounts through its API with `gcloud`. Notebooks and
  their audio land in one folder with an `index.json`.
- **A TUI on fzf**, newest first: open a notebook, play its audio, open its paper, create one from
  a pasted link.
- **New notebooks from files**: a folder, files, or a Zotero collection or item link (its PDFs).
  It uploads them, waits for processing, starts the audio overview with your focus and opens it.
- **A Zotero queue**: items tagged `nblm` get a notebook; a later run files the audio back as an
  Audio Recording, with its transcript, related to every paper it used. It works the group, and
  your own library too with `personal = true` under `[zotero]`.
- **A Zotero backfill** (`nblm -b`): notebooks whose every source is a paper already in one Zotero
  library get their audio filed the same way, and those papers are tagged `nblm:done`.
- **An unlisted podcast** of the notebooks you mark, published to a bucket with rclone.

It never deletes or edits a remote notebook, except one it just created whose audio hit the daily limit.

## Install

```sh
brew tap morris-frank/nblm https://github.com/morris-frank/nblm
brew install --HEAD morris-frank/nblm/nblm
nblm --setup
```

Or in a Brewfile:

```ruby
tap "morris-frank/nblm", "https://github.com/morris-frank/nblm"
brew "morris-frank/nblm/nblm", args: ["HEAD"]
```

Upgrade with `brew upgrade --fetch-HEAD nblm`. Needs macOS with Google Chrome for consumer
accounts; `gcloud` for Enterprise accounts; `rclone` only to publish; `cappy` only to file
transcripts into Zotero. The first run may raise the Keychain prompt for "Chrome Safe Storage".

## Usage

```sh
nblm                                  # the TUI; ^r syncs every account
nblm ~/papers/amp -t "Antimicrobial peptides" -f "for agronomists: modes of action, field evidence"
nblm "https://www.zotero.org/groups/…/collections/…"   # a Zotero collection's PDFs
nblm -s                               # sync only, no TUI
nblm -q                               # sync, then work the Zotero `nblm` tag queue
nblm -p                               # publish the marked notebooks
```

`-a EMAIL` picks the account that creates the notebook, `-l` the audio language.

## Configuration

`nblm --setup` writes `~/.local/share/nblm/config.toml` step by step, and is offered whenever the
file is missing or broken. Its tables: `[[chrome]]` (a Chrome profile; every account in its
switcher is synced), `[[enterprise]]` (a gcloud account, project number and location),
`[zotero]` and `[publish]`.

| Variable | Default | Consumed by |
|---|---|---|
| `NBLM_HOME` | `~/.local/share/nblm` | config, `notebooks/`, `index.json` and `nblm.log` |
| `ZOTERO_API_KEY` 🔑 | — | Zotero links and the queue, when `[zotero]` has no `key` |

## Development

Needs mise; `mise install` brings uv, ruff, prek and gitleaks and installs the hooks; push runs `tests/`.
`mise run check` is the definition of done and what CI runs. [`AGENTS.md`](AGENTS.md) is the
working agreement.
