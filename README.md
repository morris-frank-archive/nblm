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
- **NotebookLM Enterprise.** Notebooks are listed through the official API (`v1alpha`,
  Pre-GA); their audio comes from the enterprise web app with the Chrome profile's cookies,
  since the API has no audio GET. Enterprise audio is WAV, about 65 MB for 20 minutes.
- **Create from files or Zotero.** Creates the notebook on consumer NotebookLM
  (`notebook.google.com`) as the first Chrome account, or as `-a EMAIL` (a signed-in Chrome
  account, or an `[[enterprise]]` email for the Enterprise API). Uploads the files (a folder
  means all its files, recursively, skipping dotfiles), waits for processing, starts an audio
  overview, prints the notebook URL and opens it. A web notebook is then shared as "anyone with
  the link can view", where the account allows it (Workspace admins can forbid link sharing).
  A zotero.org item or collection link (or `zotero://select/...`) stands for its stored PDFs,
  uploaded as `KEY · Author Year · Title.pdf`.
- **Notebook summary.** Sync stores each web notebook's generated summary (the box at the top of
  its chat) as `summary.txt`.
- **Audio back into Zotero.** When `[zotero]` is configured, sync files each audio overview
  (web or enterprise) as an Audio Recording item: its URL is the notebook, its abstract is
  "AI-generated NotebookLM audio overview, not a publication." followed by the notebook's own
  summary, its label is "NotebookLM" or "NotebookLM Enterprise", its children are the audio
  (enterprise WAV becomes a 64 kbit/s AAC copy via macOS `afconvert`) and a speaker-labelled
  transcript from `cappy recording transcribe`, as a plain PDF (typst) that Zotero's reader opens, and it is Related both ways to every paper the
  notebook used. `zotero.json` in the notebook folder, and else a Zotero lookup of a recording with
  the same title and notebook URL, keep it from being filed twice. Needs `cappy`; the notebook is
  first shared (web: anyone with the link; enterprise: the `share` list) so the link opens for the
  team. Only sources named with a Zotero key map back, and on the web only notebooks nblm created
  (listed in `created.json` under `$NBLM_OUT`): hand-made notebooks are never filed or shared.
- **Zotero tag queue (`-q`).** Tag a paper `nblm` in the group library (or tag one PDF
  attachment to choose it); `nblm -q` creates its notebook and retags it `nblm:pending`, and a
  later `nblm -q`, once the audio is filed, retags it `nblm:done`. Of a paper's PDFs the
  largest is used unless it is over 50 MB and a smaller one exists. Re-tagging a done paper
  only retags it. Plain `nblm` never creates notebooks.

The consumer side uses the web UI's undocumented `batchexecute` RPCs, so a Google release
can break it without notice. It never deletes or edits a remote notebook. Both sides list
"recently viewed" notebooks, the only list call there is.

## Install

Needs mise and a signed-in `gcloud` (`gcloud auth login` per account). Everything else
comes from `mise.toml`.

```sh
git clone git@github.com:morris-frank/nblm.git && cd nblm
mise install
```

**As an agent skill** (no clone, no package): the `nblm` skill bundles the script and runs it with
`uv run --script`, collecting sources for a topic, URLs or a folder before creating the notebook.

```sh
npx skills add morris-frank/nblm                       # any skills-aware agent
claude plugin marketplace add morris-frank/nblm        # Claude Code plugin, for a team or org
claude plugin install nblm@nblm
```

The skill reads accounts from `~/.config/nblm/accounts.toml` and writes to `~/.local/share/nblm/`;
each person still needs their own accounts file and `gcloud auth login`.

## Usage

| Command | Does |
|---|---|
| `nblm` | sync every account into `notebooks/` |
| `nblm PATH [PATH ...]` | sync, then create a notebook from the files or Zotero links |
| `-t TITLE` | notebook title (default: the folder or file name) |
| `-f FOCUS` | audio overview episode focus |
| `-l LANG` | audio language code (default: `en`) |
| `-a EMAIL` | account that creates the notebook: a signed-in Chrome account or an `[[enterprise]]` email (default: the first Chrome account) |
| `-q` | sync, then work the Zotero tag queue (`nblm` → `nblm:pending` → `nblm:done`); `-a` picks the creating account |
| `-r` | browse the last sync's roster in fzf (no sync): enter opens the notebook, ctrl-p plays its audio, ctrl-z opens its Zotero paper, ctrl-s marks it for publishing (`publish.json`) |
| `-p` | publish the marked notebooks (no sync) as an unlisted podcast: page, transcript pages and RSS feed into `[publish] site`/podcast/ (committed and pushed only when changed), audio and transcript PDFs copied to the bucket with `rclone copy`; never deletes |

Output in `notebooks/`: `<notebook-id>/notebook.json`, `artifacts.json`, `summary.txt` (web), the audio files,
and `index.json` with title, accounts, backend, source count, audio paths and URL;
`queue.json` maps each queued Zotero item to its notebook.

To work the queue every 20 minutes on a Mac, run `mise run schedule`: it writes
`~/Library/LaunchAgents/com.soilytix.nblm.plist` for this checkout, (re)loads it when it differs,
and prints the job's state; rerun it any time to check or repair the install. Log:
`/tmp/nblm-queue.log`. Stop with `launchctl bootout gui/$UID/com.soilytix.nblm`. Run `nblm -q`
once by hand first, so the Keychain prompt for Chrome's cookies is answered.

## Configuration

Accounts live in `accounts.toml` (gitignored): copy `accounts.example.toml`. A `[[chrome]]`
entry names a Chrome profile directory, and every account in its switcher is synced
(`skip` leaves some out). An `[[enterprise]]` entry is a gcloud account with its project
number and location. `[zotero] group` names the Zotero group library to read from and
write audio back to. Without the file, `nblm` uses the variables below.

| Variable | Default | Consumed by |
|---|---|---|
| `NOTEBOOKLM_CHROME_PROFILE` | `Default` | Chrome profile to sync, without `accounts.toml` |
| `NOTEBOOKLM_PROJECT_NUMBER` | — (no enterprise sync) | enterprise fallback |
| `NOTEBOOKLM_LOCATION` | `global` | enterprise fallback |
| `NOTEBOOKLM_ENDPOINT_LOCATION` | `NOTEBOOKLM_LOCATION` | enterprise fallback |
| `ZOTERO_API_KEY` | — | Zotero read and write-back (SECRET) |
| `ZOTERO_GROUP_ID` | — | Zotero group, without `accounts.toml` |
| `NBLM_ACCOUNTS` | `./accounts.toml` | account list |
| `NBLM_OUT` | `./notebooks` | sync output |

See `.env.example` for the reasoning. Only `ZOTERO_API_KEY` is a secret: Google credentials come from
gcloud and the Chrome cookie store, which macOS unlocks through the Keychain prompt for
"Chrome Safe Storage" on first run.

## Development

`mise run check` is the definition of done: the prek hooks over every file (ruff format,
ruff check, file hygiene, gitleaks), `gitleaks dir`, and `osv-scanner` on `uv.lock`. CI
runs the same task. `AGENTS.md` is the working agreement.
