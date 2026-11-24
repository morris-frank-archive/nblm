---
name: nblm
description: Turn whatever the user gives (a topic word, a few URLs, a folder of documents, Zotero links) into a NotebookLM notebook and bring its audio overview back as a local file. Collects the sources into one folder first, then runs the bundled nblm script. Use for "make an audio overview / podcast / NotebookLM episode on X", "nblm this", "turn these links into a listen", "audio brief on antimicrobial peptides". Not for reading text aloud (use a TTS tool) or for syncing alone without a new notebook (run the script bare).
---

# nblm: sources in, audio overview out

The whole tool is one script, [scripts/nblm.py](scripts/nblm.py), run with `uv` so nothing
needs installing. `<skill>` below is this skill's directory.

```sh
NBLM_ACCOUNTS=~/.config/nblm/accounts.toml NBLM_OUT=~/.local/share/nblm/notebooks \
  uv run --script <skill>/scripts/nblm.py [PATH ...] [-t TITLE] [-f FOCUS] [-l LANG] [-a EMAIL]
```

Bare, it syncs every account's notebooks and audio into `$NBLM_OUT`. With paths it syncs, then
uploads the files to a new notebook on consumer NotebookLM (the first Chrome account, or `-a EMAIL`;
an `[[enterprise]]` email uses the Enterprise API), waits for processing, starts the audio overview,
shares a web notebook as "anyone with the link can view" (where the account allows it) and opens it. It never deletes or edits a remote notebook.

## 0. Preflight

Stop and tell the user what is missing; do not work around it.

- `uv` on PATH, macOS with Chrome signed in to notebook.google.com; `gcloud auth login` only for an enterprise account.
- `~/.config/nblm/accounts.toml` exists (or the user's `$NBLM_ACCOUNTS`). Minimal shape:

  ```toml
  [[chrome]]
  profile = "Default"            # dir under ~/Library/Application Support/Google/Chrome

  [[enterprise]]
  email = "you@example.com"      # gcloud account
  project = "123456789012"       # NotebookLM Enterprise project number
  location = "eu"
  # share = ["team@example.com"] # readers; with [zotero] also files the audio back into Zotero

  # [zotero]
  # group = 1234567              # needs ZOTERO_API_KEY
  ```

  Accounts are per person; never write someone's email or project into this skill.

## 1. Read the input as one of four shapes

| Input | Treat it as | Do |
|---|---|---|
| a folder of documents | the corpus | use it as is, or copy the relevant subset into the work folder |
| Zotero item/collection links | the corpus | pass the links straight through as paths; nblm fetches the PDFs |
| one or more URLs | **leads**, not necessarily documents | read each; a paper or report is a source, a review, news piece or search page points at sources: follow it to the primary documents |
| a bare topic ("antimicrobial peptides") | a research brief | sharpen it with memory and project context first (whose angle, which application, what the user already knows), then search for sources |

For a topic or leads, state the sharpened angle in one line before collecting, e.g.
"antimicrobial peptides: soil-microbiome producers, modes of action, agronomic use as biocontrol".

## 2. Collect into a work folder

`~/.local/share/nblm/sources/<YYYY-MM-DD>-<slug>/`, unless the user names a place.

- Prefer primary, citable documents: open-access PDFs of papers, reviews and reports. Save PDFs
  as downloaded, named `Author Year · Short title.pdf`.
- Web pages that are themselves the source: save the readable text as `.md`, with the source URL
  and fetch date as the first line.
- Supported types: pdf, txt, md, docx, pptx, xlsx and common audio/video. Anything else is skipped.
- 5 to 15 sources is the sweet spot; more dilutes the episode. Balance reviews with primary work
  and include at least one source that disagrees or limits the claim when the topic has one.
- Paywalled or failed fetches: list them, do not substitute an abstract page silently.
- Write `.manifest.md` in the folder (dotfiles are not uploaded): one line per source with its
  URL or origin and why it is in. This is the provenance record.

## 3. Confirm, then create

Creating a notebook is a remote write, and a web notebook is shared by link. Show the user
the title, the episode focus and the source list, and run only after they agree (skip the
question only if they already said "just do it").

```sh
NBLM_ACCOUNTS=~/.config/nblm/accounts.toml NBLM_OUT=~/.local/share/nblm/notebooks \
  uv run --script <skill>/scripts/nblm.py ~/.local/share/nblm/sources/<folder> \
  -t "<title>" -f "<one-sentence episode focus: audience, angle, what to weigh>"
```

The first run may raise the macOS Keychain prompt for "Chrome Safe Storage"; the user must allow it.
stderr names the new notebook id; stdout is its URL.

## 4. Fetch the audio

Generation takes roughly 5 to 15 minutes. Run the bare sync in the background after about ten
minutes, and again if the audio is not there yet:

```sh
NBLM_ACCOUNTS=~/.config/nblm/accounts.toml NBLM_OUT=~/.local/share/nblm/notebooks \
  uv run --script <skill>/scripts/nblm.py
```

The audio (and, for web notebooks, `summary.txt`) lands in `$NBLM_OUT/<notebook-id>/` and is listed in `$NBLM_OUT/index.json`. Hand the
user the absolute path to the audio file, the notebook URL and the manifest path.

## Zotero queue

With `[zotero]` set, the user can instead tag a paper (or one PDF attachment) `nblm` in the group
library. `nblm.py -q` syncs, creates a notebook per tagged item and retags it `nblm:pending`; a later
`-q` run files the audio back as a Related Audio Recording and retags it `nblm:done`. The README has
a launchd job that runs it every 20 minutes.
