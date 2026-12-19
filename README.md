# Email Buddy

A rule-based Gmail sorter and action-flagger. It reads your inbox through the
Gmail API, files each email into a labeled "bin" (jobs, finances, newsletters,
promotions, and so on), and flags the ones that probably need a reply.

- **No AI, no third parties.** Classification is plain pattern matching that runs
  on your own machine, so email content never leaves your computer.
- **Config-driven.** Bins, colors, and flagging rules live in `bins.yaml`;
  adding a bin needs no code changes.
- **Safe by default.** It dry-runs unless you pass `--apply`, only ever *adds*
  labels, and never archives, deletes, or sends anything.

## How classification works

1. **Sender domain** decides the bin first. Matching is on whole domain labels
   (`yourbank.com` matches `alerts.yourbank.com`, not `notyourbank.com`), and
   the most specific domain across all bins wins, so bin order doesn't matter.
2. If no domain matched, **subject keywords** (whole-word), **headers**, and
   **Gmail's own category** are checked in config order.
3. Anything left goes to the fallback bin.

**Needs Action** is decided separately, in this order: exact-sender override,
age guard (old mail is never flagged), domain override (optionally gated by
subject), never-flag phrases such as one-time codes, exempt bins, urgent
phrases, then keywords / reply threads / dates. Flagged mail gets an
`Act/High`, `Act/Medium` or `Act/Low` label.

## Setup

1. **Enable the Gmail API** in the [Google Cloud Console](https://console.cloud.google.com/):
   create a project, enable "Gmail API", configure the OAuth consent screen
   (External; add your own address as a test user), then create an
   **OAuth client ID of type Desktop app** and download it as `credentials.json`
   into this folder.
2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
3. **Create your config.** The example uses placeholder domains; replace each
   `your...` entry with real senders from your inbox:
   ```bash
   cp bins.example.yaml bins.yaml
   ```
   `bins.yaml`, `credentials.json` and `token.json` are git-ignored, so your
   real senders and credentials are never committed.

## Usage

```bash
python sorter.py                  # dry run: prints what it would do, changes nothing
python sorter.py --apply          # create labels and apply them in Gmail
python sorter.py --days 7         # only look at the last 7 days (0 = no limit)
python sorter.py --max-results 2000   # scan up to 2000 messages (pages past 500)
python sorter.py --cleanup        # list/delete labels no longer in bins.yaml (asks first)
python sorter.py --apply --yes    # skip the "create new labels?" prompt (for scheduled runs)
```

The first run opens a browser to authorize access and writes `token.json`.
Start with a dry run and read the output; anything landing in `Uncategorized`
is a hint about which sender to add to `bins.yaml`.

## Running it automatically (macOS)

`com.example.emailbuddy.sorter.plist.example` is a `launchd` template that runs
the sorter every 30 minutes. Replace `YOUR_USERNAME`, copy it to
`~/Library/LaunchAgents/` (without the `.example` suffix), and load it:

```bash
launchctl load ~/Library/LaunchAgents/com.example.emailbuddy.sorter.plist
```

Note: while your Google OAuth consent screen is in "Testing" status, Google
expires the refresh token after 7 days; delete `token.json` and re-run to
re-authorize.

## Tests

```bash
python3 test_sorter.py
```

Replays regression cases (made-up senders) against `bins.example.yaml`. Run it
after editing the rules.

## Security notes

- Requests the `gmail.modify` scope, which Google's consent screen words as
  including send/compose. The script only calls read and label endpoints. The
  narrower `gmail.readonly` + `gmail.labels` scopes cannot apply labels to
  messages, which is why `gmail.modify` is needed.
- `credentials.json` and `token.json` grant access to your mailbox. Never commit
  or share them.
