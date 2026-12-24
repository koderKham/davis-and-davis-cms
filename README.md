# Casefile

Case management for a small law firm: clients, matters, conflict checks, deadlines, documents, notes, time and invoices.
Python and Flask. Uses Postgres on Heroku and a SQLite file on your own computer.

## Run it on your computer

Needs Python 3.11 or newer.

```
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python scripts/make_keys.py --local
flask migrate
flask seed-demo
flask run
```

Open http://localhost:5000 and sign in as `admin@example.com`, password `demo-password-123`. All demo data is fictional.

Run the tests with `pytest`. To run them against Postgres as Heroku does, create a spare database and set
`TEST_DATABASE_URL=postgresql://localhost/casefile_test`. That database is wiped on every run.

## Deploy to Heroku

Needs a Heroku account with a payment method, [Git](https://git-scm.com) and the
[Heroku CLI](https://devcenter.heroku.com/articles/heroku-cli). Replace `your-firm-cases` with your own app name.
Run these in this folder, with the virtual environment from above active.

**1. Create the app and its database**

```
git init -b main
git add .
git commit -m "Casefile"
heroku login
heroku create your-firm-cases
heroku addons:create heroku-postgresql:essential-1 --app your-firm-cases --wait
```

`heroku create` prints your app's address. You need it in the next step.

**2. Set the keys, once**

```
python scripts/make_keys.py --heroku your-firm-cases --url https://THE-ADDRESS-FROM-STEP-1
```

This prints a `heroku config:set` command. Run that command, then save `DATA_KEY` in your password manager.
Without that key, stored documents cannot be opened. Never set a new one over it.

**3. Deploy**

```
git push heroku main
heroku ps:type basic --app your-firm-cases
heroku run flask create-admin --app your-firm-cases
heroku open --app your-firm-cases
```

The push also creates the database tables. Choose the Basic dyno or larger: Eco dynos go to sleep.

**4. Turn on daily backups**

```
heroku pg:backups:schedule DATABASE_URL --at "02:00 America/New_York" --app your-firm-cases
heroku pg:backups:capture --app your-firm-cases
heroku pg:backups:download --app your-firm-cases
```

Backups include the documents, still encrypted. Names, notes and billing in a downloaded backup are readable, so keep it on an
encrypted disk. Heroku does not tell you when a scheduled backup fails, so look at `heroku pg:backups` every week and download
a copy regularly.

**5. Turn on deadline emails**

Heroku does not send email, so use your email provider's SMTP details.

```
heroku config:set SMTP_HOST=smtp.example.com SMTP_PORT=587 SMTP_USER=you SMTP_PASSWORD=secret MAIL_FROM=cases@yourfirm.com --app your-firm-cases
heroku run "flask send-reminders --force" --app your-firm-cases
heroku addons:create scheduler:standard --app your-firm-cases
heroku addons:open scheduler --app your-firm-cases
```

In the page that opens, add a job with the command `flask send-reminders`, **every hour**. Each reminder is still sent only once.
Hourly runs mean a missed run is caught by the next.

**6. Finish in the app**

Set up two-factor sign-in, fill in **Firm settings**, and add your team under **People**. Add a second administrator, so that
someone can reset your account.

### Your own web address (optional)

```
heroku domains:add cases.yourfirm.com --app your-firm-cases
heroku certs:auto:enable --app your-firm-cases
heroku config:set PUBLIC_URL=https://cases.yourfirm.com --app your-firm-cases
```

Point the name at the DNS target the first command prints.

### Later changes

`git commit`, then `git push heroku main`. Database changes are applied before the new version goes live, and a failed change
cancels the release. Take a backup first: `heroku pg:backups:capture`.

### If something goes wrong

- `heroku logs --tail --app your-firm-cases` shows errors.
- `heroku rollback --app your-firm-cases` returns to the previous version of the code, but not of the data.
- `heroku pg:backups:restore b001 DATABASE_URL --app your-firm-cases` replaces the live database with backup `b001`.

## Before real client data goes in

- Practise a restore into a second, empty Heroku app that has the same `DATA_KEY`, and open a document there.
- Turn on two-factor sign-in for your Heroku account and limit who has access. Anyone with access to the Heroku app can read
  both the database and `DATA_KEY`.
- Check your bar's rules on cloud storage. Heroku keeps `pg:backups` files in the United States.
- Have someone experienced review the setup.

## Limits

- **Documents live in the database**, because Heroku erases anything saved to a dyno's disk. Files can be up to 25 MB, and
  Heroku ends uploads that take too long, so large files need a fast connection. Watch the size with `heroku pg:info`. If you expect
  many gigabytes of video or scans, move documents to S3: only `store()` and `load()` in `views/documents.py` need to change.
- **No trust accounting.** Keep client ledgers and three-way reconciliation in a separate system.
- It does not calculate court deadlines, e-file, sync email or take card payments.

## How it behaves

| Area | Rule |
|---|---|
| Opening a matter | Blocked until an attorney records a conflict decision that covers every current name. Adding a party makes the check out of date. |
| Conflict matching | Finds spelling variants, nicknames, other names and shared last names. It only knows names entered here, so past clients and parties have to be entered first. |
| Limitations date | Entered by you, never calculated. Creates one critical deadline that moves with the date. |
| Reminders | 14, 7, 3 and 1 days ahead, on the day, then daily while overdue. Critical items also start at 30 days and go to the responsible attorney. |
| Restricted matters | Hidden from everyone off the team, administrators included. Conflict searches show only that a restricted match exists and whom to ask. Client records stay visible to the firm. |
| Closing a matter | Blocked while deadlines are open. |
| Invoices | Numbered when issued, then locked. Voiding one returns its work to unbilled. |
| Removed documents | Hidden, not erased. An administrator can restore them. |

| Role | Can also |
|---|---|
| Staff | Record clients, matters, parties, deadlines, documents, notes and their own time |
| Attorney | Decide conflicts, change status, control teams and access, bill |
| Administrator | Manage people and settings, read the audit log |

## Changing it

- `casefile/practice.py`: practice areas, stages, case fields and list choices. No database change needed.
- `casefile/db.py`: add SQL to `MIGRATIONS` to change tables. Never edit `schema.sql` once you have data.
- `casefile/security.py`: any new query that reads matter data must use `visible()` or `get_matter()`, or it will leak restricted matters.
- `casefile/views/`: one file per section of the app.
# davis-and-davis-cms
