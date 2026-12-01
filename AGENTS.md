# Working agreement

1. **One file is the tool.** `nblm.py` stays a single PEP 723 script; dependencies go in its
   header, never in a package or lockfile. The formula installs it as `nblm`.
2. **Read-only on remote notebooks.** Create, sync and download; never delete or edit one.
3. **Accounts are per person.** No email, project number, bucket or Zotero group in the code;
   they live in the config `--setup` writes.
4. **The formula is HEAD-only.** Don't add release tarballs or a version bump workflow unless asked.

Done means `mise run check` is green (ruff, the `tests/` unittests, gitleaks, `--help` runs) and new pure logic has a test. Commit straight to `main`
with Conventional Commits.
