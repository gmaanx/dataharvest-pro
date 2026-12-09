# Troubleshooting Guide

Every message in DataHarvest Pro is designed to tell you what happened, confirm that your saved data is safe, and show what to do next.

---

### "This website needs us to slow down. We'll wait and try again."
- **Why it happens**: The website returned a temporary rate-limit signal (`HTTP 429`).
- **Is my data safe?**: Yes — all collected records are already saved.
- **What to do**: Nothing! DataHarvest Pro automatically slows its pace to respect the website's limits. You can also lower **Safe default request rate** in **Settings**.

### "This website restricts automated access (robots.txt, sign-in, or human verification)."
- **Why it happens**: The page is disallowed in the website's `robots.txt` file, requires logging in, or displays a CAPTCHA / anti-bot screen.
- **Is my data safe?**: Yes — permitted public pages continue normally.
- **What to do**: DataHarvest Pro never bypasses login walls, CAPTCHAs, or `robots.txt` rules. Check whether the website offers a public feed, sitemap, or API instead.

### "This website may have changed. Review the extraction fields before continuing."
- **Why it happens**: Several pages loaded normally (`HTTP 200`), but none of the configured selectors matched valid records.
- **Is my data safe?**: Yes — previously collected records remain untouched.
- **What to do**: Click **Back** to **What information do you need?**, click **Suggest fields from page**, and verify with **Preview sample data**.

### "Your Google Sheets connection needs attention."
- **Why it happens**: Either the Service Account JSON file path moved, the Google Sheets API isn't enabled on that Google Cloud project, or the target spreadsheet hasn't been shared with the Service Account's `client_email`.
- **Is my data safe?**: Yes — all validated records remain in your local database. You can click **Save Excel (.xlsx) copy** or **Export CSV** immediately while fixing Google Sheets permissions.

### "This website requires browser rendering, and the optional Chromium engine is not installed yet."
- **Why it happens**: Most websites work through fast lightweight HTTP, so the portable package avoids bundling a 300+ MB browser unless needed.
- **What to do**: If one of your websites relies entirely on client-side JavaScript rendering, run `playwright install chromium` once in your environment to enable headless browser rendering.

### Sharing Safe Technical Diagnostics
If you contact technical support, open **Settings -> Open safe diagnostics** and click **Copy to clipboard**. Private keys, tokens, and authorization headers are redacted automatically.
