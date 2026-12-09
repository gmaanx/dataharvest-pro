# DataHarvest Pro — Customer Quick-Start Guide

Collect thousands of public web pages and organize validated data into Google Sheets or Excel — no coding, terminal commands, or manual copy-pasting required.

---

## 1. Opening DataHarvest Pro

1. Double-click **DataHarvest Pro** on your Desktop (or `DataHarvestPro.exe` in your portable folder).
2. *First-time Windows note*: Because this portable build is not yet signed with a paid Microsoft Extended Validation certificate, Windows SmartScreen may show *"Windows protected your PC"*. Click **More info** -> **Run anyway**.
3. Want to see how everything works first? Click **Try interactive demo** on the Welcome screen. It runs a safe, clearly labeled synthetic simulation on your PC without touching real websites or spreadsheets.

---

## 2. Your 6-Step Extraction Workflow

1. **Add Websites** (`Where should we collect your data from?`)
   - Paste one or more public website addresses and click **Add website**.
   - Wait a moment for the status badge to show **Ready**. Pages blocked by `robots.txt`, login screens, or CAPTCHAs show **Access restricted** and are automatically respected.
2. **Choose Columns** (`What information do you need?`)
   - Click **Suggest fields from page** to scan a sample page automatically, or adjust column names, types (Text, Price, Date, Yes/No, Link), and **Required** checkboxes.
3. **Preview Sample Data** (`Here's a preview of what we found.`)
   - Review a small live sample of rows before running the full job.
   - Double-click any **Source URL** cell to compare against the original web page. Optionally expand **Rename or hide output columns**, then click **Looks good, continue**.
4. **Choose Output Destination** (`Where should your data go?`)
   - Pick **Google Sheets**, **Excel Workbook (.xlsx)**, **CSV File (.csv)**, or **Local Database Only**.
5. **Review & Start** (`Ready when you are.`)
   - Check the summary and click **Start extraction**.
   - Need a break? Click **Pause** anytime — your progress is saved to disk automatically and can be resumed even after restarting your PC.
6. **Review Results & Open Organized Data** (`Everything is organized.`)
   - Review validated row counts, click **Verify random sample** for an accuracy spot-check, retry any temporarily failed pages, and click **Open Google Sheets** or **Open exported file**.

---

## 3. Where Your Files Live

By default, DataHarvest Pro stores your saved projects, checkpoints, and exported files in your personal Windows user folder:
`%LOCALAPPDATA%\DataHarvestPro\` (`C:\Users\<YourName>\AppData\Local\DataHarvestPro\exports`).
