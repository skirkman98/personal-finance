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

How history is kept: Plaid rows update or disappear when Plaid says so. CSV and bundle rows are never removed, so card
history older than Plaid's ~90-day backfill survives. A CSV row that Plaid already has (same account and amount, date
within 3 days) is skipped, not double counted. One failing institution no longer stops the others.

Investment transactions (buys, sells, dividends, fees, contributions) are pulled by default into
`investments/transactions.json` and merged by Plaid's id. This matters: some institutions (Vanguard) only return a rolling
window, so the stored history is the only copy of older rows. Set `"investment_transactions": false` in `config.json` to skip.

Deposits (money in: paychecks, refunds, interest) are excluded by default (`include_deposits: false`), matching the original
spend-only history. Planned: capture income, which needs transfer handling so card payments and moves between your own
accounts do not count as income or spending, and a consistent start date because CSV history has no deposits.

Status of the build (see the plan in the conversation that created this repo):
1. Pipeline, stdlib only, config-driven: done. Bundle output is identical to the original pipeline on Sam's data.
2. Ledger and bundle ingest: done. Raw-CSV inbox folder: not yet (the app's CSV importer will post to the service).
3. Local service (serve the app, /refresh, /bundle, Link page, setup screen): next.
4. App: Refresh and Connect buttons, merge on load, retirement reads the bundle: after 3.
5. install.command for other Macs: last.

Tests: `python3 -m unittest discover -s tests`
