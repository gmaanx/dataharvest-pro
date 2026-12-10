# DataHarvest Pro — Installation & Customer User Guide

Collect tens of thousands of public web pages and organize validated data into Google Sheets, Excel (`.xlsx`), or CSV — no coding or manual copy-pasting required.

---

## 1. Installation & Launching

### Option A — Portable Windows Desktop Build (No Python Required)
1. Open `dist\DataHarvestPro\DataHarvestPro.exe` (or double-click the **DataHarvest Pro** Desktop / Start Menu shortcut created by `packaging\install_windows.ps1`).
2. *First-run Windows SmartScreen note*: Because this portable build is not signed with a commercial Extended Validation certificate, Windows may display *"Windows protected your PC"*. Click **More info** -> **Run anyway**.

### Option B — Running from Python 3.12 Source
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe run_desktop.py
```
*(Optional: run `.\.venv\Scripts\playwright.exe install chromium` only if you need to extract JavaScript-only Single-Page Applications.)*

---

## 2. Step-by-Step User Guide

1. **Welcome Screen**
   - Click **New extraction** to begin a project, **Resume extraction** if an interrupted run has saved checkpoints, or **Try interactive demo** to preview the entire workflow safely using synthetic local data.
2. **Add Websites** (`Where should we collect your data from?`)
   - Paste one or more public website or sitemap URLs and click **Add website**.
   - DataHarvest Pro automatically checks accessibility and `robots.txt` policies. Restricted pages (`Access restricted`) are respected automatically and never bypassed.
3. **Configure Columns** (`What information do you need?`)
   - Click **14-column profile preset** to apply the exact 14-column profile schema (`Source Website`, `City`, `Profile URL`, `Name`, `Email`, `Phone Number`, `Personal Website`, `OnlyFans Link`, `OnlyFans Likes`, `Instagram Link`, `Instagram Followers`, `Other Social Links`, `Other Profile Data`, `Date Scraped`) in one click, or click **Suggest fields from page** / **Add field** to customize columns and data types (`Text`, `Social count (K/M)`, `Email`, `Phone`, `Decimal / Price`, `Whole number`, `Yes / No`, `Date`, `Web link`).
4. **Preview Sample Data** (`Here's a preview of what we found.`)
   - Inspect a small live sample before starting a large job. Missing or unavailable values remain cleanly empty rather than being fabricated. Double-click any **Source URL** cell to inspect the source page, then click **Looks good, continue**.
5. **Output Destination** (`Where should your data go?`)
   - Select **Google Sheets**, **Excel Workbook (.xlsx)**, **CSV File (.csv)**, or **Local Database Only**.
   - If Google Sheets is selected and temporarily unreachable during final delivery, DataHarvest Pro preserves all pending records for later sync AND automatically exports local `.xlsx` and `.csv` backup files so zero records are ever lost.
6. **Live Extraction Controls** (`We're collecting your data.`)
   - Monitor overall processed pages, speed (`pages/sec`), estimated remaining time, per-source progress bars, successful vs. failed records, sync status, and recoverable errors.
   - Use **Pause** and **Resume** anytime (progress is checkpointed continuously to SQLite WAL), **Retry failed tasks** to re-run recoverable failures without restarting, **Export** to save an immediate Excel/CSV snapshot of collected records, or **Cancel** to stop cleanly while keeping all validated data.
7. **Results Review, Data Explorer & Completion**
   - Review reconciled counts, click **Verify random sample** for an accuracy spot-check, browse/filter/export large datasets in **Data Explorer** (top-right table icon), and click **Deliver and finish**.

---

## 3. Local Storage Locations

By default, projects, SQLite WAL checkpoints, logs, and exports are stored per-user under:
`%LOCALAPPDATA%\DataHarvestPro\` (`C:\Users\<YourName>\AppData\Local\DataHarvestPro\exports`).
