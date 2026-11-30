# Personal Finance (pipeline)

Public code, no personal data. Each household keeps its own data folder (`$HOUSEHOLD_DATA`, default
`~/Library/Application Support/Household`): Plaid tokens, the transaction ledger, balance history and bundles.

Plaid sync runs on the household's own Mac with its own Plaid account. The pipeline is **standard library only**
(Python 3.9+, which macOS provides with the Command Line Tools). No venv, no pip.

    python3 -m pipeline setup           # Plaid client id + secret -> macOS Keychain
    python3 -m pipeline refresh         # Plaid sync -> ledger -> categorize -> finance bundle
    python3 -m pipeline export          # rebuild the bundle from disk
    python3 -m pipeline ingest FILE     # add a finance bundle's transactions to the ledger
    python3 -m pipeline import-legacy ~/Code/personal-finance   # one-time, Sam's data

How history is kept (guarantees, enforced in `pipeline/ledger.py` and tested in `tests/test_invariants.py`):
- **Manual data is never deleted.** CSV and bundle rows stay in the ledger forever. When Plaid covers the same transaction
  (same account, same amount, date within 3 days, one to one), the manual row is marked `superseded_by` and left out of
  totals, exports and the app. Nothing is removed, so a wrong match is recoverable.
- **Self-healing.** Markers are recomputed from scratch on every run. If Plaid later removes the row that covered a CSV
  row (a pending charge replaced under a new id), the CSV row counts again.
- **Plaid history persists.** Rows Plaid has returned stay after its rolling window moves on. They go only when Plaid
  reports them removed. Genuine repeats (two $3 swipes) are all kept.
- **Append-only archive.** Every manual row ever ingested is also in `ledger/manual_archive.json`. Saving refuses to
  write a ledger that is missing any archived row, and a dated backup of the ledger is kept for 60 days.
- **No double counting between sources**, including a re-linked bank: Plaid rows from a replaced Item are covered by the
  new Item's rows the same way.
- Original CSV files need not be kept: the rows are the record.
One failing institution does not stop the others, and a failed integrity check is reported as an error.

Investment transactions (buys, sells, dividends, fees, contributions) are pulled by default into
`investments/transactions.json` and merged by Plaid's id. This matters: some institutions (Vanguard) only return a rolling
window, so the stored history is the only copy of older rows. Set `"investment_transactions": false` in `config.json` to skip.

Deposits (money in: paychecks, refunds, interest) are excluded by default (`include_deposits: false`), matching the original
spend-only history. Planned: capture income, which needs transfer handling so card payments and moves between your own
accounts do not count as income or spending, and a consistent start date because CSV history has no deposits.

Running it (Sam's Mac, set up 2026-11-29)
- Plaid keys are in the Keychain (`python3 -m pipeline keys` shows presence, never the value).
- `com.household.refresh` runs `python3 -m pipeline refresh` at 06:00, 13:00 and 20:00. `com.household.service` keeps the app at
  http://127.0.0.1:8765. Plists are in `~/Library/LaunchAgents`; logs in `~/Library/Logs/household-*.log`.
- Data folder: `~/Library/Application Support/Household` (shortcut `~/Code/personal-finance-data`). Source files are in `imports/`.
- `python3 -m pipeline items` checks each bank connection. `tools/import_empower.py` and `tools/import_venmo.py` load history.

Status of the build
1. Pipeline, stdlib only, config-driven: done. Bundle output matches the original pipeline on Sam's data.
2. Ledger, CSV and bundle ingest, history imports: done.
3. Local service (serves the app, refresh, import, Plaid Link page, setup page): done.
4. App service mode (Refresh from Plaid, imports through the service): done. Investment transactions view, retirement module and a
   single app shell: not started (paused).
5. install.command for other Macs: not started.
Cutover from the first private pipeline (now `~/Code/personal-finance-old`): schedule and service switched 2026-11-29; the old
folder is deprecated and still holds personal documents until they move.

Tests: `python3 -m unittest discover -s tests`
