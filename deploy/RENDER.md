# Testing on Render (free plan)

Use this to try the app before (or alongside) the AWS setup in `deploy/RUNBOOK.md`.
It uses the same Docker image as AWS, in production mode.

## What to expect on the free plan
- **It sleeps** after about 15 minutes without visitors. The next visitor waits ~30–60 s while it wakes.
- **Nothing is kept** across a sleep or redeploy: the Zerodha token, price history and uploaded
  AUM sheet reset. After each wake-up, sign in to `/admin` and click **Connect Zerodha** again.
  The bundled AUM sheet (31 Oct 2026) is loaded automatically on every start.
- One small instance (512 MB). Fine for testing, not for 500–700 viewers all day.

## 1. Remove the old Render service
The old service was built from the previous Python setup and can't be switched to Docker.
In the Render dashboard: open the old **nse-index-screener** service → **Settings** →
**Delete Web Service**. (Its URL is freed, so the new service can reuse the same name.)

## 2. Prepare the values you'll be asked for
| Setting | What to enter |
|---|---|
| `PUBLIC_ORIGIN` | `https://nse-index-screener.onrender.com` (your service's URL, no trailing slash) |
| `KITE_API_KEY`, `KITE_API_SECRET` | From your app on developers.kite.trade |
| `KITE_ALLOWED_USER_IDS` | Your Zerodha client ID, e.g. `AB1234` |
| `TOKEN_ENC_KEY` | Run once on your Mac: `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `ADMIN_BOOTSTRAP_USERNAME` | The admin login name you want, e.g. `admin` |
| `ADMIN_BOOTSTRAP_PASSWORD` | A password of at least 12 characters |

The free plan has no shell, so the app creates this admin itself on every start. It never
changes the password of an admin that already exists. To change the password, change
the setting and redeploy (on the free plan the data resets anyway).

## 3. Create the service from the blueprint
1. Push `main` to GitHub.
2. Render dashboard → **New** → **Blueprint** → pick this repository → Render reads `render.yaml`.
3. Fill in the values from step 2 when asked → **Apply**.
4. Wait for the first deploy to finish. `https://<your-service>.onrender.com/healthz` should
   show `{"ok":true}`.

Render redeploys automatically after every push to `main` once the GitHub Actions tests pass.

## 4. Point Zerodha at Render
On developers.kite.trade → your app → set **Redirect URL** to
`https://<your-service>.onrender.com/admin/kite/callback`.

A Kite app has only one Redirect URL. When you move to AWS, change it to
`https://<your-subdomain>/admin/kite/callback`. (While it points elsewhere, the
"Paste token instead" box on `/admin` still works.)

## 5. Daily use
Open `https://<your-service>.onrender.com/admin` → sign in → **Connect Zerodha** →
Zerodha ID, password, TOTP → you're back on `/admin` with "Connected".
Viewers use `https://<your-service>.onrender.com/`.

## Good to know
- The login rate limit uses the visitor IP that Render forwards. A determined attacker could
  vary it, but the 5-tries-then-15-minute lockout per admin account still applies.
- Email alerts (SNS) are AWS-only; on Render, alerts appear in the service **Logs** tab.
- Your Render URL is public. Only the admin page needs the password; viewers see returns only.
