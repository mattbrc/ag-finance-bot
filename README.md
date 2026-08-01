# ag-auto-finance

Deterministic monthly finance automation for Acid Gambit.

## V1 scope

- Pull prior-month Stripe data
- Filter to successful charge activity
- Produce a local monthly summary artifact
- Keep the pipeline simple before adding Google Sheets or scheduling

## Setup

1. Create a virtual environment.
2. Install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3. Create `.env` from `.env.example` and set:
   - `STRIPE_STUDIO_API_KEY`
   - `STRIPE_BASE_API_KEY`
4. Add your Google Sheets values:
   - `GOOGLE_SHEET_ID`
   - `GOOGLE_SHEET_TAB`
   - `GOOGLE_SERVICE_ACCOUNT_FILE`
5. To enable email notifications, add:
   - `RESEND_API_KEY`
   - `RESEND_FROM_EMAIL`

## First commands

Check Stripe auth:

```bash
python3 -m src.main test-connection --account studio
```

Generate last month's summary:

```bash
python3 -m src.main summary --account studio
```

Generate a specific month:

```bash
python3 -m src.main summary --account studio --month 2026-02
```

Test Google Sheets auth with a small read:

```bash
python3 -m src.main test-sheets
```

Write a single test cell and read it back:

```bash
python3 -m src.main write-cell --cell D5 --value 280.00
```

Sync both Stripe accounts into the configured sheet:

```bash
python3 -m src.main sync-studio-sheet
```

Sync a specific month:

```bash
python3 -m src.main sync-studio-sheet --month 2026-03
```

Inspect the exact Stripe charges included for a month:

```bash
python3 -m src.main debug-charges --account studio --month 2026-03
```

Inspect the coaching/base Stripe account with its classification rule:

```bash
python3 -m src.main debug-charges --account base --month 2026-03
```

Run the monthly sync through the VPS wrapper:

```bash
./scripts/run_monthly_sync.sh
```

Outputs are written to `data/YYYY-MM-ACCOUNT-summary.json`.

## VPS Automation

Cron does support running on the first of the month.

This cron expression:

```cron
0 8 1 * *
```

means:

- minute `0`
- hour `8`
- day-of-month `1`
- every month
- every day-of-week

So it runs at `8:00` on the `1st` of every month.

### Recommended VPS setup

1. Clone the repo onto the VPS, for example into `/opt/ag-auto-finance`.
2. Create the virtualenv and install dependencies:

```bash
cd /opt/ag-auto-finance
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3. Create the `.env` file in the repo root with:

```env
STRIPE_STUDIO_API_KEY=...
STRIPE_BASE_API_KEY=...
GOOGLE_SHEET_ID=...
GOOGLE_SHEET_TAB=...
GOOGLE_SERVICE_ACCOUNT_FILE=/opt/ag-auto-finance/secrets/google-service-account.json
RESEND_API_KEY=...
RESEND_FROM_EMAIL=...
```

4. Put the Google service account JSON at the path referenced by `GOOGLE_SERVICE_ACCOUNT_FILE`.
5. Create a log directory:

```bash
mkdir -p /opt/ag-auto-finance/logs
```

6. Make the wrapper executable:

```bash
chmod +x /opt/ag-auto-finance/scripts/run_monthly_sync.sh
```

7. Test it manually before scheduling:

```bash
cd /opt/ag-auto-finance
./scripts/run_monthly_sync.sh --month 2026-03
```

### Cron setup

Edit the crontab:

```bash
crontab -e
```

If you want the job to run on America/Chicago time, add:

```cron
CRON_TZ=America/Chicago
0 8 1 * * cd /opt/ag-auto-finance && ./scripts/run_monthly_sync.sh >> /opt/ag-auto-finance/logs/monthly-sync.log 2>&1
```

That runs on the first day of every month at 8:00 AM America/Chicago time.

### Manual reruns

You can rerun any month at any time:

```bash
cd /opt/ag-auto-finance
./scripts/run_monthly_sync.sh --month 2026-03
```

### Recommended rollout

Start by running it manually for a month or two.
Then enable cron once you trust the numbers and the email notifications.

## Notes

- This starter uses Stripe charges first because it is the simplest path to validate account access and monthly totals.
- Successful charges are expanded with their related `balance_transaction` so the monthly output includes gross revenue, Stripe fees, and net revenue.
- The CLI is account-aware for both `studio` and `base`.
- Stripe month selection uses UTC month boundaries so the API matches Stripe exports that use `Created date (UTC)`.
- `sync-studio-sheet` defaults to the prior UTC month, so a run on April 1, 2026 targets March 2026 unless you override it with `--month`.
- The next likely step is switching the calculation layer to balance transactions if payroll should be based on net funds after fees/refunds.
- Google Sheets auth uses a service account JSON file shared as an editor on the spreadsheet.
- If `RESEND_API_KEY` and `RESEND_FROM_EMAIL` are set, the monthly sync sends success/failure email notifications to `director@acidgambit.com` and cc's `lee@acidgambit.com` with the sheet link.
- Start sheet writes with a single explicit A1 cell test before adding any row/column lookup logic.
- The monthly sheet sync locates the month column by the month header text and writes:
  `App` from studio gross revenue, `Substack` from base charges that are not `199/299/349/399`, `Lee Coaching` from base charges that are exactly `199/299/349/399`, and `process. fees` from the combined Stripe fees across both accounts.
