# AWS S3 cloud storage - setup (one time)

The app uploads to ONE bucket, into these folders:
`logos/  profiles/  reports/  documents/  archives/  backups/`

## 1. AWS console
1. S3 > Create bucket (Region: Asia Pacific (Mumbai) ap-south-1). Keep **Block all public access = ON**. Default encryption stays on.
2. IAM > Policies > Create policy > JSON (replace `YOUR-BUCKET`). It can only add files, not read or delete:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": ["s3:PutObject"], "Resource": "arn:aws:s3:::YOUR-BUCKET/*" }
  ]
}
```
3. IAM > Users > Create user `crusher-uploader` > attach that policy > Security credentials > Create access key.
   If the key is ever lost or stolen, the most it can do is upload files; delete the key in IAM.

## 2. This PC
```powershell
cd C:\Crusher\Jaw-Crusher-Monitor
.\venv\Scripts\pip install boto3        # or your Python: pip install -r requirements.txt
notepad .env
```
Add to `.env`:
```
S3_BUCKET=YOUR-BUCKET
S3_REGION=ap-south-1
AWS_ACCESS_KEY_ID=AKIA...
AWS_SECRET_ACCESS_KEY=...
```
Restart the app. Profile > Cloud storage (AWS S3) shows the status; "Sync now" uploads at once.
Log line to look for: `S3 cloud storage: uploading to s3://...` in `logs\backend.log`.

## 3. What goes where
| Folder | Content | When |
|---|---|---|
| logos/ | company-logo.png | when changed in Profile |
| profiles/ | admin-photo.png, profile.json (no passwords) | when changed |
| reports/ | every PDF / Excel / CSV / camera photo | within seconds of saving |
| documents/ | audit-log-YYYY-MM.csv | when new audit rows appear |
| archives/ | `<table>/<day>.jsonl.gz` for data older than 30 days | hourly check, 10 days per round |
| backups/ | crusher_data-YYYY-MM-DD.db.gz | once a day |

Nothing is deleted from the PC unless `S3_ARCHIVE_DELETE=true`.

## 4. Optional cost saving (S3 lifecycle rules)
- `archives/` and `backups/`: move to Glacier Instant Retrieval after 90 days; delete backups after 1 year.
- Prefix `S3_PREFIX=plant-001/` if the same bucket will hold more plants.

## Local copy on this PC (no AWS needed)
The same six folders are always kept inside the project:
`storage\logos  storage\profiles  storage\reports  storage\documents  storage\archives  storage\backups`
(e.g. `C:\Crusher\Jaw-Crusher-Monitor\storage\profiles\admin-photo.png`). Change the place with `STORAGE_DIR=` in `.env`.
Local backups keep the newest 14 (`LOCAL_BACKUP_KEEP`). Profile > Storage & cloud > Sync now refreshes them at once.
