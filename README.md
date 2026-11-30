# Household

A private finance app for a household's own Mac. One Dock app opens three screens that share the same data:

- **Home:** net worth at a glance, and one button to refresh from your banks.
- **Personal Finance:** net worth over time, spending by month and category, card due dates, recurring charges, and importing bank files.
- **Retirement Cash Flow:** how long a portfolio lasts, with taxes, Social Security, pension and a withdrawal order. It starts from the same account balances.

Everything runs on your computer. Your data is stored in a folder only you can read, and nothing is sent anywhere except to
Plaid, if you choose to connect banks. There is no account, no server, and nothing to pay this project for.

## Install

On a Mac with Chrome, paste this in Terminal:

    curl -fsSL https://raw.githubusercontent.com/skirkman98/personal-finance/main/install/install.command | bash

It installs a **Household** app into `~/Applications` (drag it to the Dock), a small background service, and a daily refresh. The first
time, macOS may ask to install Apple's free Command Line Tools (they include Python). Run the command again when that finishes. Running
it again later is always safe: it updates in place and never touches your data.

### Keeping it in the Dock with Safari

On Home, open **Put Household in your Dock** and click **Open in Safari**, then in Safari choose File, then Add to Dock. Safari keeps
Household as its own app with its own icon, and clicking the Dock icon always brings up the same window. The installed launcher can also
open in Safari instead of Chrome: `python3 -m pipeline browser safari` (or `chrome`, or `browser` for your default browser).

## Bringing your data in

- **Bank files.** In Personal Finance, choose Import bank CSV. One file can hold one account, or many: pick the Account column and say
  where each account goes. Importing the same history again is harmless, and "only add history older than what I already have" lets you
  load a long export once without overlap. The original files are saved on your computer.
- **Plaid (optional).** Plaid reads balances and transactions from your banks. Each household uses its own free Plaid account:
  sign up at dashboard.plaid.com, then open Household, choose Set up Plaid, and paste your client ID and secret. They are stored in the
  macOS Keychain. After that, Connect a bank walks you through each login, and Refresh from Plaid updates everything.

## How your history is kept

- A row you imported yourself is **never deleted**. If Plaid later reports the same transaction, your row is kept but counted once.
- Every imported row is also copied to an append-only archive, and saving refuses to run if any archived row would be missing.
- Daily backups of the ledger are kept for 60 days.
- Plaid rows are kept after Plaid stops returning them, and only go away when Plaid says they were removed.

## Privacy and security

- Data lives in `~/Library/Application Support/Household`, readable only by you. Plaid keys are in the Keychain, never in a file.
- The app is served on `127.0.0.1` only. It checks the Host header, refuses cross-site requests, sends no CORS headers, and requires a
  per-run token on every API call, so a web page you visit cannot read your data or trigger a refresh.
- No response ever contains a Plaid access token or secret.
- Updates come from tagged releases of this repository, not whatever is on the main branch.
- Uninstall: `python3 -m pipeline uninstall` from `~/Library/Application Support/Household-App/current`. It removes the app and the
  background jobs, and leaves your data folder alone.

## Layout

    pipeline/    the Python service and tools (standard library only, Python 3.9+)
    app/         the three screens (home, finance, retirement) and the shared shell
    install/     install.command
    tools/       history importers (Empower exports, Venmo statements) and the release script
    tests/       python tests, JavaScript logic tests, and a browser test of the real screens

## Development

    python3 -m unittest discover -s tests                  # service, ledger, installer, update
    osascript -l JavaScript tests/js/finance_core.js       # money logic (no Node needed)
    osascript -l JavaScript tests/js/retirement_core.js    # retirement and tax logic
    python3 tests/e2e_browser.py                           # drives the real screens in headless Chrome
    tools/release.sh v0.2.0                                # test, tag, publish

Plaid access happens through `pipeline/plaid_api.py`, which talks to Plaid's REST API directly with the standard library.
Run `python3 -m pipeline` for the command list.

Not financial advice: the retirement figures are a planning model with stated assumptions (see its Assumptions tab), not a forecast.
