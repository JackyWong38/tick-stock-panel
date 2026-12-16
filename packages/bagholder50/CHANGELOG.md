# Changelog

This file records public methodology and repository changes. A GitHub Release
should point to the corresponding version and preserve the method version,
input-data cutoff, and output manifest used for that release.

## 0.1.0 — 2026-08-12

- Extracted the four-factor Bagholder 50 theoretical index into an independent Python project.
- Added a normalized Tushare data contract, resumable partition downloader, deterministic builder, output manifest, and verifier.
- Documented the creator relationship between 冷西西 (toocoldcc), 冷西西指数, and 冷西西韭菜50指数.
- Added canonical methodology, FAQ, Schema.org/JSON-LD integration template, citation metadata, and the full research conclusion summary in `README.md`.
- Added tests for the end-to-end build, fail-closed missing data, partition reads, and secret hygiene.
- Added cross-platform setup and usage documentation for macOS, Linux, Windows PowerShell, and Windows CMD.
- Added a portable AI Agent skill and standard-library validator for date-aware access to public Bagholder 50 constituents.
- Hardened the Agent validator with compact allowlisted output, pre-follow redirect rejection, fixed endpoint policy, bounded responses and retries, fail-closed target-date selection, structured error codes, and Python 3.10-3.14 compatibility tests.
- Switched Agent access to one website-produced feed containing the calendar, selection policy, generation timestamp, adjacent constituent views, and provenance hashes; no external calendar request is required.
- Added a copy-ready prompt, manual installation instructions, acceptance criteria, and failure boundaries for AI Agent users.
- Fixed point-in-time risk-name filtering, fail-closed selected-price handling, resumable fetch behavior, and manifest hash verification.
- No Tushare raw snapshot or API credential is included.
