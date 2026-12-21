# TRACE

TRACE is a Flask-based bug tracking and quality assurance application for reporting, assigning, verifying, and discussing software defects.

## Project team

- Muhammad Ihtesham — [ihtesham267](https://github.com/ihtesham267)
- Atizaz — [atizazmalik91](https://github.com/atizazmalik91)
- Ghazal — [ghazalk350](https://github.com/ghazalk350)

The project requirements are in `Docs/Requirements.md`, the change history is in `Docs/ChangeLog`, and the product backlog is in `planning/PRODUCT_BACKLOG.md`.

## Features

- Role-based access for Admin, Developer, and Tester
- Detailed bug reports with severity and priority
- PNG image attachments on bug descriptions (up to 5 images, 5 MB each), stored in the configured database
- On-demand Smart Error Search for developers and admins
- Bug assignment and lifecycle status updates
- Developer assignment capped at three active bugs (Open, In Progress, Reopened)
- Ticket comments
- Dashboard statistics
- Supabase PostgreSQL database support
- Password hashing with Werkzeug

## Smart Error Search

On a bug detail page, developers and admins can search Stack Overflow, GitHub issues, and official documentation. Searches run only when requested. TRACE prioritizes exception text and selected safe context keywords from the description, then adds recognized technology names; it sends a short, sanitized query rather than the full report or credentials. Stack Exchange and GitHub use their public APIs; official documentation results are found through DuckDuckGo's public HTML search and restricted to a fixed allowlist of documentation domains. No API keys or database changes are required. Results are cached in memory per application process for ten minutes. Public source availability and unauthenticated API rate limits may vary; unavailable sources are reported in the interface.

## Setup

1. Create a virtual environment and install dependencies:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env`, set `SECRET_KEY` to a unique random value, and set `DATABASE_URL` to your Supabase PostgreSQL connection URL. The example uses `psycopg2` and requires SSL. Keep `.env` private and never commit database credentials. Existing SQLite data in `instance/trace.db` is not migrated automatically. In local development, TRACE creates missing tables and applies its compatibility schema updates on startup. PNG image bytes are stored in the configured database. Demo accounts are disabled by default; set `SEED_DEMO_USERS=true` only for a local presentation database.

3. Start the application:

   ```powershell
   python app.py
   ```

Open `http://127.0.0.1:5000`.

## Deploying to Vercel

Vercel supports Flask applications exported as a top-level `app` from the root `app.py`; the existing `requirements.txt` supplies the Python dependencies. Import TRACE's `app` from Vercel's Python runtime.

Configure these values in the Vercel project's environment settings, not in Git:

- `SECRET_KEY`: a unique, randomly generated value
- `DATABASE_URL`: the Supabase PostgreSQL connection URL with SSL enabled
- `SEED_DEMO_USERS`: `false`
- `TRACE_INITIALIZE_DATABASE`: `false`

Vercel sets `VERCEL=1`, which disables automatic database initialization by default and enables secure session cookies. The schema must already exist before deploying; TRACE must not create or alter Supabase tables during serverless startup. Uploaded PNG bytes are stored in PostgreSQL rather than Vercel's temporary filesystem.

## Demo accounts

These known credentials are created only when `SEED_DEMO_USERS=true` and the database has no users. Never enable demo seeding on a shared or production database.

| Role | Email | Password |
|---|---|---|
| Admin | admin@trace.local | admin123 |
| Tester | tester@trace.local | tester123 |
| Developer | dev@trace.local | dev123 |

## Tests

```powershell
pytest -q
```
