# ghosted

Your job search, pulled out of Gmail: every application you sent, where each one stands, and which companies have gone quiet on you.

![ghosted running on the demo inbox](demo.png)

You apply to a lot of places. The confirmations pile up, a couple of interviews happen, and eight weeks later you cannot remember whether Northwind ever replied or whether you just imagined applying. ghosted reads your inbox and answers that in one command.

## What it does

- Finds job-application mail in Gmail: confirmations, take-homes, interview invites, rejections, offers
- Groups it into one row per application: company, role, date applied, date of last reply
- Classifies each one as applied, screening, interview, offer or rejected
- Flags applications that have gone silent past a threshold you choose (21 days by default)
- Prints a table, and exports CSV or a Markdown tracker you can commit and update

No web UI, no account, no server, no API keys beyond your own Gmail read scope. One Python file.

## Try it on fake data first

```
python ghosted.py demo
```

No credentials, no network, no setup. `sample_inbox.json` is a synthetic inbox: twelve invented companies, invented recruiters, invented addresses.

```
COMPANY            ROLE                       APPLIED     LAST REPLY  STATUS               SILENT
-----------------  -------------------------  ----------  ----------  -------------------  ------
Copperline Labs    AI Engineer                2026-09-15  2026-09-15  applied (ghosted)    86d
Voxel Labs         Senior Backend Engineer    2026-09-28  2026-09-28  applied (ghosted)    73d
Northwind Voice    Voice AI Engineer          2026-10-14  2026-10-20  interview (ghosted)  51d
Tidewater AI       SDE 2                      2026-10-20  2026-10-20  applied (ghosted)    51d
Signal Foundry     Founding Engineer          2026-10-28  2026-11-08  interview (ghosted)  32d
Atlas Freight      Backend Developer          2026-11-10  2026-11-16  screening (ghosted)  24d
Blue Harbor Tech   Python Engineer            2026-10-01  2026-10-20  rejected             51d
Cobalt Systems     Platform Engineer          2026-11-02  2026-11-28  rejected             12d
Kestrel Analytics  Data Engineer              2026-12-01  2026-12-01  applied              9d
Lumen Health       Machine Learning Engineer  2026-11-24  2026-12-05  interview            5d
Meridian Grid      Software Engineer          2026-12-07  2026-12-07  applied              3d
Pinewood Robotics  Backend Engineer           2026-11-19  2026-12-08  offer                2d

12 applications | 1 offer | 3 interview | 1 screening | 5 applied | 2 rejected

Ghosted (silent for more than 21 days):
  Copperline Labs - AI Engineer - 86 days of nothing
  Voxel Labs - Senior Backend Engineer - 73 days of nothing
  Northwind Voice - Voice AI Engineer - 51 days of nothing
  Tidewater AI - SDE 2 - 51 days of nothing
  Signal Foundry - Founding Engineer - 32 days of nothing
  Atlas Freight - Backend Developer - 24 days of nothing
```

## Run it on your own Gmail

ghosted talks to Gmail with your own Google Cloud OAuth client, read-only. Your mail never leaves your machine, and nothing is uploaded anywhere.

1. Open [console.cloud.google.com](https://console.cloud.google.com/) and create a project (any name).
2. **APIs and Services > Library**, search for **Gmail API**, enable it.
3. **APIs and Services > OAuth consent screen**: choose External, fill in an app name and your email. While the app sits in "Testing", add your own Gmail address under **Test users** or Google will refuse the sign-in.
4. **Credentials > Create credentials > OAuth client ID > Desktop app**. Download the JSON.
5. Save that JSON next to `ghosted.py` as `credentials.json`.

Then:

```
pip install -r requirements.txt
python ghosted.py auth          # opens a browser once, writes token.json
python ghosted.py scan --gmail
```

`credentials.json` and `token.json` are gitignored, and neither is sent anywhere except Google.

## Usage

```
python ghosted.py scan --gmail                          # the tracker
python ghosted.py scan --gmail --only-ghosted           # just the silence
python ghosted.py scan --gmail --threshold-days 14      # tighter patience
python ghosted.py scan --gmail --csv tracker.csv --md TRACKER.md
python ghosted.py scan --gmail --json                   # for scripts
python ghosted.py scan --gmail --lookback-days 365 --max-messages 1500
python ghosted.py scan --gmail --query 'from:greenhouse.io newer_than:60d'
python ghosted.py scan --inbox-json inbox.json          # offline replay
```

`--now YYYY-MM-DD` pretends today is another day, which is how the demo output above stays stable.

Want to tune the rules without hammering the API? Dump the matching messages once and replay them:

```
python ghosted.py export --out inbox.json
python ghosted.py scan --inbox-json inbox.json
```

## How it decides

Statuses, strongest first. Each message is classified by the first rule that matches, and an application takes the furthest status any of its messages reached, unless a rejection or an offer arrives later:

| Status | What it means | Typical mail |
| --- | --- | --- |
| `offer` | They want you | "we are pleased to offer you", offer letter |
| `rejected` | Closed, no | "unfortunately", "other candidates", "not moving forward" |
| `interview` | Talking to a human | "schedule a call", Calendly links, hiring manager, technical round |
| `screening` | Test or recruiter step | take-home, coding assessment, questionnaire, phone screen |
| `applied` | Confirmation only | "thanks for applying", "application received" |

**Ghosted** means the application is still in applied, screening or interview, and the company has not written to you in more than `--threshold-days` days (21 by default). Rejections and offers are never counted as ghosting, and an application is dated from the last inbound mail, not the last time you thought about it.

Company and role are extracted from sender names, subjects and a handful of sentence patterns ("thanks for applying to X", "your application for the Y role"). It is a heuristic, not a database.

Limits worth knowing:

- It only sees mail. Applications made through a portal that never emailed you will not appear.
- Two roles at the same company collapse into one row.
- A recruiter writing from their personal Gmail looks like a different company unless the address domain matches.
- Aggregator mail (job alerts, digests) is ignored, because it carries no application status.
- Gmail search is capped per run; raise `--max-messages` and `--lookback-days` if you have a long history.

## Tests

```
python -m unittest -v
```

The tests run on the synthetic inbox, so they need no credentials either.

## Privacy

Everything runs locally. The only network calls go to Google's Gmail API with your token. No analytics, no telemetry, no server, no third party.

This repository contains no real inbox data. Every message in `sample_inbox.json` is invented.

## License

MIT, see [LICENSE](LICENSE).
