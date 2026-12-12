# Personal Finance

A private finance app for your own Mac. One Dock app, four tabs, one set of data:

- **Home:** the only place data comes in. Refresh from Plaid, connect a bank, import bank files, open a bundle, type in balances, back up. It also shows a glance at your numbers and a getting-started checklist.
- **Net Worth:** net worth, where your assets sit, net worth over time, every account, and your cards with APR and due dates.
- **Spending:** spending by month and category, top merchants, recurring charges, and a searchable list of transactions.
- **Retirement:** how long a portfolio lasts, with taxes, Social Security, pensions and a withdrawal order. It starts from the same account balances, and each person's Social Security and pension have their own color.

Everything runs on your computer. Your data is stored in a folder only you can read, and nothing is sent anywhere except to
Plaid, if you choose to connect banks, and to Anthropic, only for a statement you drop to be read. There is no account, no server, and nothing to pay this project for.

Two things for anyone trying it out: **Explore with demo data** (on Home) fills every tab with made-up numbers and blocks imports until you exit, so it is safe to click around; and the **Auto / Light / Dark** control in the top bar follows your computer unless you pick one.

## Install

On a Mac with Chrome, paste this in Terminal:

    curl -fsSL https://raw.githubusercontent.com/skirkman98/personal-finance/main/install/install.command | bash

It installs a **Personal Finance** app into `~/Applications` (drag it to the Dock), a small background service, and a daily refresh. The first
time, macOS may ask to install Apple's free Command Line Tools (they include Python). Run the command again when that finishes. Running
it again later is always safe: it updates in place and never touches your data.

### Keeping it in the Dock with Safari

On Home, open **Put Personal Finance in your Dock** and click **Open in Safari**, then in Safari choose File, then Add to Dock. Safari keeps
Personal Finance as its own app with its own icon, and clicking the Dock icon always brings up the same window. The installed launcher can also
open in Safari instead of Chrome: `python3 -m pipeline browser safari` (or `chrome`, or `browser` for your default browser).

### On your phone

The screens fit a phone (the four tabs sit along the bottom). To open the app on your phone, install Tailscale on the Mac and the phone,
run `tailscale serve --bg 8765` (never `funnel`), then `python3 -m pipeline phone YOUR-MAC.YOUR-TAILNET.ts.net` and restart the app. Only
names ending in `.ts.net` are accepted, and only once you add them; the per-run token and Host and Origin checks still apply. The phone works
while the Mac is on and awake. `python3 -m pipeline phone off` turns it off. Home has the same steps under "Use Personal Finance on your phone".

## Bringing your data in

- **Bank files.** On Home, choose Import bank files. One file can hold one account, or many: pick the Account column and say
  where each account goes. Importing the same history again is harmless, and "only add history older than what I already have" lets you
  load a long export once without overlap. The original files are saved on your computer.
- **Statements (PDF or screenshot).** For an account Plaid cannot reach, drop a statement on Home. Claude reads the accounts, balances and
  transactions, and shows them for you to check: the balance check says whether opening plus the rows equals the closing balance, and you can
  fix or remove any row before importing. This is optional and needs your own Anthropic API key (Home explains how; it is stored in the
  Keychain, never in a file). **The file is sent to Anthropic to read it, and nothing else is.** A statement costs a few cents, the same file
  is never read twice, and the original is kept in `imports/statements`. `python3 -m pipeline extract FILE` previews a reading without importing.
- **Plaid (optional).** Plaid reads balances and transactions from your banks. Each household uses its own free Plaid account:
  sign up at dashboard.plaid.com, then open Personal Finance, choose Set up Plaid, and paste your client ID and secret. They are stored in the
  macOS Keychain. After that, Connect a bank walks you through each login, and Refresh from Plaid updates everything.

## How your history is kept

- One real account is counted once. An account seen by two logins, or typed in and later connected, is left out of the totals
  automatically when the match is certain and suggested on Home when it is only likely. Every choice can be reversed.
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
    app/         the screens (finance.html serves Home, Net Worth and Spending; retirement.html), ui.css, and the shared shell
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
