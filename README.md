# CDIPD Asset Management System

FastAPI-based demo implementation of the asset management and compliance product described in the BRD and technical design documents.

## What is included

- Role-based login for `super_admin`, `hardware_admin`, `hr_admin`, `employee`, `director`, and `auditor`
- Responsive dashboards
- User management and master data pages
- Asset inventory with QR generation and CSV bulk upload
- Allocation workflow with HR approval and employee OTP signing
- Signed PDF generation with SHA-256 hash capture
- Maintenance, replacement, travel approval, return/exit clearance
- Reports and append-only audit ledger
- Local SQLite database and local file storage for demo use
- Optional Supabase/PostgreSQL database support through `DATABASE_URL`

## Demo credentials

All seeded users use password `password`.

- `superadmin@cdipd.local`
- `hardware@cdipd.local`
- `hr@cdipd.local`
- `employee@cdipd.local`
- `director@cdipd.local`
- `auditor@cdipd.local`

## Run locally

```bash
python -m uvicorn app:app --reload
```

Open `http://127.0.0.1:8000`.

## Notes

- By default the app uses local SQLite and local `/storage` for a self-contained demo.
- If `DATABASE_URL` is set, the app will use that database instead. Supabase PostgreSQL works with this.
- Demo OTP mode is enabled by default. Generated OTPs are written into the audit log for easy demonstration.

## Supabase database setup

1. Create a Supabase project.
2. Open `Project Settings -> Database`.
3. Copy the connection string.
4. Set `DATABASE_URL` before running the app.

PowerShell example:

```powershell
$env:DATABASE_URL="postgresql://postgres:<PASSWORD>@db.<PROJECT-REF>.supabase.co:5432/postgres"
python -m uvicorn app:app --reload
```

Recommended direct format for this app:

```powershell
$env:DATABASE_URL="postgresql+psycopg://postgres:<PASSWORD>@db.<PROJECT-REF>.supabase.co:5432/postgres?sslmode=require"
```

If you use the plain Supabase `postgresql://...` format, the app automatically rewrites it to the `psycopg` SQLAlchemy driver format.

## Install/update dependencies

```bash
python -m pip install -r requirements.txt
```
