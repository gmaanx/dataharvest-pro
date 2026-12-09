# Google Sheets Setup Guide (Plain English)

DataHarvest Pro uses a **Google Cloud Service Account** so it can write organized tabs directly into spreadsheets you explicitly share with it — without ever accessing the rest of your Google Drive.

---

## Step 1 — Create a Service Account Key (One-Time Setup, ~3 Minutes)

1. Sign in to [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Open **APIs & Services -> Library**, search for **Google Sheets API**, and click **Enable**.
3. Open **IAM & Admin -> Service Accounts** and click **Create Service Account**.
   - Give it a clear name such as `dataharvest-sheets-writer` and click **Create and Continue** -> **Done**.
4. Click your newly created Service Account, open the **Keys** tab, and choose **Add Key -> Create new key -> JSON**.
5. Save the downloaded `.json` key file in a private folder on your PC (for example, `C:\Users\<YourName>\Documents\PrivateKeys\`). **Never email or publish this file.**

---

## Step 2 — Share Your Target Google Sheet

1. Open the downloaded `.json` file in Notepad and copy the `client_email` address (it looks like `dataharvest-sheets-writer@your-project.iam.gserviceaccount.com`).
2. Open your target Google Sheet in your browser, click **Share** (top-right), paste that `client_email` address with **Editor** permission, and click **Send**.

---

## Step 3 — Connect Inside DataHarvest Pro

1. On the **Where should your data go?** screen, select **Google Sheets**.
2. Click **Choose key file...** and select your `.json` key file.
3. Paste your Google Sheet's full browser URL (or Spreadsheet ID) into the spreadsheet box.
4. Click **Test connection**. Once the badge shows **Verified**, you are ready to collect and synchronize!

---

## How DataHarvest Pro Protects Your Spreadsheet

- **Zero Duplicate Rows**: Every record carries a deterministic `record_uid` in Column A plus a local synchronization ledger. Re-running or resuming after a dropped internet connection updates existing rows in place and never appends duplicates.
- **Existing Data Preserved**: Unrelated tabs and existing rows are never deleted or overwritten.
- **Formula Safety**: Untrusted website text starting with `=`, `+`, `-`, or `@` is automatically neutralized so scraped text cannot execute spreadsheet formulas.
- **Automatic Overflow Protection**: Workbooks approaching Google Sheets' 10-million-cell limit are caught before writing, and very large tables automatically split across overflow worksheets (`_Part2`, `_Part3`) or can be saved directly to Excel (`.xlsx`) / CSV.
