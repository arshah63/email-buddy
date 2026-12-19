#!/usr/bin/env python3
"""
Gmail Auto-Sorter & Action-Flagger
----------------------------------
Rule-based (no AI, no external API calls beyond Gmail itself) email sorter.

Usage:
    python sorter.py                # dry run (default) - prints what it WOULD do
    python sorter.py --apply        # actually applies labels in Gmail
    python sorter.py --days 30      # override how many days back to scan (default 30)
    python sorter.py --config other_bins.yaml
    python sorter.py --cleanup      # find/delete orphaned Bins/Needs Action labels
                                     # that no longer match your current bins.yaml
                                     # (e.g. after renaming or removing a bin)

Setup required before first run — see README.md.
"""

import argparse
import base64
import os
import re
import sys
import time
from datetime import datetime

import yaml
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# NOTE: gmail.readonly + gmail.labels is NOT sufficient — that combination
# lets you manage label *definitions* but not attach labels to messages.
# messages.modify (which is what actually applies a label to an email)
# requires gmail.modify. Google's consent screen displays gmail.modify as
# also granting compose/send, but this script never calls those endpoints —
# that's just how Google bundles the scope's permissions.
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

CREDENTIALS_FILE = "credentials.json"
TOKEN_FILE = "token.json"


# ------------------------------------------------------------------
# Auth
# ------------------------------------------------------------------
def get_gmail_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDENTIALS_FILE):
                sys.exit(
                    f"Missing {CREDENTIALS_FILE}. Download it from Google Cloud "
                    f"Console (OAuth client, Desktop app type) and place it here. "
                    f"See README.md."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as token_file:
            token_file.write(creds.to_json())

    return build("gmail", "v1", credentials=creds)


# ------------------------------------------------------------------
# Config
# ------------------------------------------------------------------
def load_config(path):
    with open(path, "r") as f:
        cfg = yaml.safe_load(f)

    bins = cfg.get("bins", [])
    fallback_bins = [b for b in bins if b.get("match", {}).get("fallback")]
    if len(fallback_bins) != 1:
        sys.exit("bins.yaml must define exactly one bin with 'fallback: true'.")

    return cfg


# ------------------------------------------------------------------
# Gmail label helpers
# ------------------------------------------------------------------
# Only these exact hex values are accepted by the Gmail API for label colors.
# (Source: Gmail API users.labels reference — arbitrary hex codes are rejected.)
ALLOWED_LABEL_COLORS = {
    "#000000", "#434343", "#666666", "#999999", "#cccccc", "#efefef", "#f3f3f3", "#ffffff",
    "#fb4c2f", "#ffad47", "#fad165", "#16a766", "#43d692", "#4a86e8", "#a479e2", "#f691b3",
    "#f6c5be", "#ffe6c7", "#fef1d1", "#b9e4d0", "#c6f3de", "#c9daf8", "#e4d7f5", "#fcdee8",
    "#efa093", "#ffd6a2", "#fce8b3", "#89d3b2", "#a0eac9", "#a4c2f4", "#d0bcf1", "#fbc8d9",
    "#e66550", "#ffbc6b", "#fcda83", "#44b984", "#68dfa9", "#6d9eeb", "#b694e8", "#f7a7c0",
    "#cc3a21", "#eaa041", "#f2c960", "#149e60", "#3dc789", "#3c78d8", "#8e63ce", "#e07798",
    "#ac2b16", "#cf8933", "#d5ae49", "#0b804b", "#2a9c68", "#285bac", "#653e9b", "#b65775",
    "#822111", "#a46a21", "#aa8831", "#076239", "#1a764d", "#1c4587", "#41236d", "#83334c",
    "#464646", "#e7e7e7", "#0d3472", "#b6cff5", "#0d3b44", "#98d7e4", "#3d188e", "#e3d7ff",
    "#711a36", "#fbd3e0", "#8a1c0a", "#f2b2a8", "#7a2e0b", "#ffc8af", "#7a4706", "#ffdeb5",
    "#594c05", "#fbe983", "#684e07", "#fdedc1", "#0b4f30", "#b3efd3", "#04502e", "#a2dcc1",
    "#c2c2c2", "#4986e7", "#2da2bb", "#b99aff", "#994a64", "#f691b2", "#ff7537", "#ffad46",
    "#662e37", "#ebdbde", "#cca6ac", "#094228", "#42d692", "#16a765",
}


def validate_color(color):
    """color is {'background': '#hex', 'text': '#hex'} or None. Returns the
    Gmail API shape {'backgroundColor': ..., 'textColor': ...}, or None if
    invalid/missing (with a warning printed so a typo doesn't silently vanish)."""
    if not color:
        return None
    bg = color.get("background", "").lower()
    text = color.get("text", "").lower()
    if bg not in ALLOWED_LABEL_COLORS or text not in ALLOWED_LABEL_COLORS:
        print(f"  ! Ignoring invalid label color {color} — not in Gmail's allowed palette.")
        return None
    return {"backgroundColor": bg, "textColor": text}


def get_or_create_label(service, label_name, cache, color=None):
    gmail_color = validate_color(color)

    if label_name in cache:
        return cache[label_name]

    resp = service.users().labels().list(userId="me").execute()
    for lbl in resp.get("labels", []):
        if lbl["name"] == label_name:
            cache[label_name] = lbl["id"]
            # Keep an existing label's color in sync with config, if one is set.
            if gmail_color and lbl.get("color") != gmail_color:
                try:
                    service.users().labels().patch(
                        userId="me", id=lbl["id"], body={"color": gmail_color}
                    ).execute()
                except HttpError as e:
                    print(f"  ! Failed to update color for '{label_name}': {e}")
            return lbl["id"]

    body = {
        "name": label_name,
        "labelListVisibility": "labelShow",
        "messageListVisibility": "show",
    }
    if gmail_color:
        body["color"] = gmail_color

    new_label = service.users().labels().create(userId="me", body=body).execute()
    cache[label_name] = new_label["id"]
    return new_label["id"]


# ------------------------------------------------------------------
# Cleanup — find/delete labels no longer referenced by the current config
# ------------------------------------------------------------------
def compute_expected_labels(cfg):
    """Returns (expected_bin_labels: set, expected_action_labels: set, action_label_name: str)."""
    bins = cfg.get("bins", [])
    expected_bin_labels = {b["label"] for b in bins}

    action_cfg = cfg.get("action", {})
    action_label_name = action_cfg.get("label", "Needs Action")
    default_priority = action_cfg.get("default_priority", "Medium")

    priorities = {default_priority}
    for entry in action_cfg.get("always_domains", []):
        priorities.add(entry.get("priority", default_priority))
    for entry in action_cfg.get("always_senders", []):
        priorities.add(entry.get("priority", default_priority))
    for entry in action_cfg.get("priority_bins", []):
        priorities.add(entry.get("priority", default_priority))

    expected_action_labels = {f"{action_label_name}/{p}" for p in priorities}
    return expected_bin_labels, expected_action_labels, action_label_name


def find_orphaned_labels(service, cfg):
    """
    Finds Gmail labels under the bin-label namespace (any label whose name
    matches one of the bin "label" prefixes, e.g. "Bins/") or the action-label
    namespace (e.g. "Needs Action/") that are NOT referenced by the current
    bins.yaml. Only ever looks at labels in these two namespaces — anything
    else in your Gmail account is left untouched.
    """
    expected_bin_labels, expected_action_labels, action_label_name = compute_expected_labels(cfg)

    # Namespace prefixes = the part before the last "/" in each expected bin
    # label (e.g. "Bins" from "Bins/LinkedIn"), plus the action label name.
    bin_namespaces = {lbl.rsplit("/", 1)[0] for lbl in expected_bin_labels if "/" in lbl}

    all_labels = service.users().labels().list(userId="me").execute().get("labels", [])

    orphaned = []
    for lbl in all_labels:
        name = lbl["name"]
        in_bin_namespace = any(name == ns or name.startswith(ns + "/") for ns in bin_namespaces)
        in_action_namespace = name == action_label_name or name.startswith(action_label_name + "/")

        if in_bin_namespace and name not in expected_bin_labels:
            orphaned.append(lbl)
        elif in_action_namespace and name not in expected_action_labels:
            orphaned.append(lbl)

    return orphaned


def run_cleanup(service, cfg):
    orphaned = find_orphaned_labels(service, cfg)

    if not orphaned:
        print("No orphaned labels found — everything in Gmail matches your current bins.yaml.")
        return

    print(f"Found {len(orphaned)} label(s) in Gmail that no longer match anything in bins.yaml:\n")
    for lbl in orphaned:
        print(f"  - {lbl['name']}")

    print(
        "\nDeleting a label only removes the label itself — it does NOT delete, "
        "move, or archive the emails that had it."
    )
    confirm = input(f"\nDelete these {len(orphaned)} label(s)? [y/N]: ").strip().lower()

    if confirm != "y":
        print("Cancelled — no labels were deleted.")
        return

    for lbl in orphaned:
        try:
            service.users().labels().delete(userId="me", id=lbl["id"]).execute()
            print(f"  Deleted: {lbl['name']}")
        except HttpError as e:
            print(f"  ! Failed to delete {lbl['name']}: {e}")

    print("\nCleanup complete.")


# ------------------------------------------------------------------
# Message parsing
# ------------------------------------------------------------------
def get_header(headers, name):
    for h in headers:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def extract_sender_domain(from_header):
    match = re.search(r"@([\w.-]+)", from_header)
    return match.group(1).lower() if match else ""


def extract_sender_email(from_header):
    match = re.search(r"[\w.+-]+@[\w.-]+", from_header)
    return match.group(0).lower() if match else ""


# ------------------------------------------------------------------
# Classification
# ------------------------------------------------------------------
def domain_match_length(bin_cfg, sender_domain):
    """Length of the longest from_domains entry that matches, or 0 for no match.

    Matching is on whole domain labels: "yourbank.com" matches
    "alerts.yourbank.com" but "bank.com" does NOT match "mybank.com"
    (the old substring match could). Returning the length lets classify_email
    pick the MOST SPECIFIC domain across all bins, so e.g.
    "news.yourbroker.com" (Newsletters) beats "yourbroker.com" (Brokerage)
    without caring which bin is listed first in bins.yaml.
    """
    best = 0
    for d in bin_cfg.get("match", {}).get("from_domains", []):
        d = d.lower()
        if sender_domain == d or sender_domain.endswith("." + d):
            best = max(best, len(d))
    return best


def keyword_in_text(keyword, text_lower):
    """Whole-word keyword match, so "sale" no longer matches "Sales Media" and
    "apply" no longer matches "applying". Keywords with no letters/digits
    (e.g. "%") fall back to a plain substring check."""
    kw = keyword.lower()
    if not any(ch.isalnum() for ch in kw):
        return kw in text_lower
    return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text_lower) is not None


def other_criteria_match(bin_cfg, subject, header_names_present, label_ids):
    match = bin_cfg.get("match", {})

    if "subject_keywords" in match:
        subj_lower = subject.lower()
        if any(keyword_in_text(kw, subj_lower) for kw in match["subject_keywords"]):
            return True

    if "header_contains" in match:
        for header_name in match["header_contains"]:
            if header_name.lower() in header_names_present:
                return True

    if "gmail_category" in match:
        if match["gmail_category"] in label_ids:
            return True

    return False


def classify_email(bins, sender_domain, subject, header_names_present, label_ids):
    fallback_bin = None
    non_fallback_bins = []
    for bin_cfg in bins:
        if bin_cfg.get("match", {}).get("fallback"):
            fallback_bin = bin_cfg
        else:
            non_fallback_bins.append(bin_cfg)

    # Pass 1: domain matches always win, regardless of where the bin sits
    # in the config — this prevents a broad keyword bin (e.g. "Career"
    # matching the word "job") from hijacking an email that clearly belongs
    # to a domain-specific bin (e.g. Substack) just because it's listed first.
    # Among all bins whose domains match, the most specific (longest) domain
    # wins; ties go to whichever bin is listed first.
    best_bin, best_len = None, 0
    for bin_cfg in non_fallback_bins:
        length = domain_match_length(bin_cfg, sender_domain)
        if length > best_len:
            best_bin, best_len = bin_cfg, length
    if best_bin:
        return best_bin

    # Pass 2: no domain matched anything — fall back to keyword/header/category,
    # in config order.
    for bin_cfg in non_fallback_bins:
        if other_criteria_match(bin_cfg, subject, header_names_present, label_ids):
            return bin_cfg

    return fallback_bin


def determine_action(bin_cfg, sender_domain, sender_email, subject, snippet,
                      in_reply_to, action_cfg, age_days=None):
    """Returns (flagged: bool, priority: str | None).

    Order of evaluation (first rule that decides wins):
      1. always_senders      exact address -> always flag (ignores age)
      2. stale guard         older than max_age_days -> never flag
      3. always_domains      domain -> flag; an entry may carry
                             only_if_subject_contains to flag just some of that
                             domain's mail (e.g. LinkedIn messages, not job alerts)
      4. suppress_keywords   one-time codes etc. -> never flag
      5. exempt_bins         newsletters/promos -> never flag
      6. high_priority_keywords -> High
      7. keywords / reply thread / date pattern in priority_bins
    """
    bin_name = bin_cfg.get("name") if bin_cfg else None
    default_priority = action_cfg.get("default_priority", "Medium")
    subj_lower = subject.lower()
    text = f"{subject} {snippet}".lower()

    # 1. Exact sender override.
    for entry in action_cfg.get("always_senders", []):
        if entry.get("address", "").lower() == sender_email:
            return True, entry.get("priority", default_priority)

    # 2. Stale guard: a "deadline" in 3-month-old mail is history, not a to-do.
    max_age = action_cfg.get("max_age_days")
    if max_age is not None and age_days is not None and age_days > max_age:
        return False, None

    # 3. Sender domain override (optionally gated by subject keywords).
    for entry in action_cfg.get("always_domains", []):
        domain = entry.get("domain", "").lower()
        if not domain or not (sender_domain == domain or sender_domain.endswith("." + domain)):
            continue
        gate = entry.get("only_if_subject_contains")
        if gate and not any(keyword_in_text(k, subj_lower) for k in gate):
            continue
        return True, entry.get("priority", default_priority)

    # 4. Never-flag phrases (security codes, receipts, ...).
    if any(keyword_in_text(k, text) for k in action_cfg.get("suppress_keywords", [])):
        return False, None

    # 5. Bin exemption.
    if bin_name in action_cfg.get("exempt_bins", []):
        return False, None

    priority_bins = {pb["name"]: pb.get("priority", default_priority)
                      for pb in action_cfg.get("priority_bins", [])}

    # 6. Phrases that are urgent by themselves.
    if any(keyword_in_text(k, text) for k in action_cfg.get("high_priority_keywords", [])):
        return True, "High"

    # 7a. Generic keyword match.
    if any(keyword_in_text(k, text) for k in action_cfg.get("keywords", [])):
        return True, priority_bins.get(bin_name, default_priority)

    # 7b. Direct reply thread.
    if in_reply_to:
        return True, priority_bins.get(bin_name, default_priority)

    # 7c. Date-like pattern, only for bins listed in priority_bins.
    if bin_name in priority_bins:
        date_pattern = r"\b(\d{1,2}/\d{1,2}(/\d{2,4})?|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2})\b"
        if re.search(date_pattern, text, re.IGNORECASE):
            return True, priority_bins[bin_name]

    return False, None


# ------------------------------------------------------------------
# Main
# ------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Rule-based Gmail sorter")
    parser.add_argument("--apply", action="store_true", help="Actually apply labels (default: dry run)")
    parser.add_argument("--days", type=int, default=30,
                         help="How many days back to scan (default: 30). Use 0 for no date "
                              "restriction (scans by recency only, up to --max-results).")
    parser.add_argument("--config", default="bins.yaml", help="Path to bins config file")
    parser.add_argument("--max-results", type=int, default=500,
                         help="Max emails to process per run (default: 500; pages through Gmail results as needed)")
    parser.add_argument("--cleanup", action="store_true",
                         help="Find labels in Gmail that no longer match bins.yaml (e.g. after a rename) and, "
                              "with confirmation, delete them. Does not touch emails, only labels.")
    parser.add_argument("--yes", "-y", action="store_true",
                         help="Skip the 'create new label?' confirmation prompt. Required for unattended/"
                              "scheduled runs (e.g. cron, launchd) since there's no one there to answer it.")
    args = parser.parse_args()

    cfg = load_config(args.config)

    if args.cleanup:
        service = get_gmail_service()
        run_cleanup(service, cfg)
        return

    run_sort(args, cfg)


def confirm_new_labels(service, cfg, auto_confirm=False):
    """
    Before writing anything to Gmail, shows which labels from the current
    config DON'T exist yet (would be newly created) vs. which already exist
    and will simply be reused. Returns True to proceed, False to abort.
    This is the safeguard against accidental duplicate/renamed labels —
    a typo or unintended rename in bins.yaml shows up here BEFORE anything
    is created, not after.

    auto_confirm=True skips the interactive prompt (for scheduled/unattended
    runs) and proceeds automatically — the label list is still printed to
    the log either way, so nothing happens silently.
    """
    expected_bin_labels, expected_action_labels, _ = compute_expected_labels(cfg)
    all_labels = service.users().labels().list(userId="me").execute().get("labels", [])
    existing_names = {lbl["name"] for lbl in all_labels}

    all_expected = expected_bin_labels | expected_action_labels
    already_exist = sorted(all_expected & existing_names)
    would_create = sorted(all_expected - existing_names)

    print(f"{len(already_exist)} label(s) already exist and will be reused as-is (no duplicates):")
    for name in already_exist:
        print(f"    {name}")

    if not would_create:
        print("\nNo new labels need to be created — proceeding.")
        return True

    print(f"\n{len(would_create)} label(s) do NOT exist yet and will be created:")
    for name in would_create:
        print(f"  + {name}")

    if auto_confirm:
        print("\n--yes passed — proceeding without prompting.")
        return True

    confirm = input("\nCreate these new label(s) and proceed? [y/N]: ").strip().lower()
    return confirm == "y"


def run_sort(args, cfg):
    dry_run = not args.apply
    bins = cfg["bins"]
    action_cfg = cfg.get("action", {})
    action_label_name = action_cfg.get("label", "Needs Action")

    service = get_gmail_service()

    if not dry_run:
        if not confirm_new_labels(service, cfg, auto_confirm=args.yes):
            print("Aborted — no changes were made.")
            return

    label_cache = {}

    if args.days > 0:
        query = f"in:inbox newer_than:{args.days}d"
        scope_desc = f"the last {args.days} day(s)"
    else:
        query = "in:inbox"
        scope_desc = "your inbox (no date restriction)"

    # Gmail returns at most 500 ids per request, so follow nextPageToken until
    # we have --max-results messages (or run out of mail).
    messages = []
    page_token = None
    while len(messages) < args.max_results:
        results = (
            service.users()
            .messages()
            .list(userId="me", q=query, pageToken=page_token,
                  maxResults=min(500, args.max_results - len(messages)))
            .execute()
        )
        messages.extend(results.get("messages", []))
        page_token = results.get("nextPageToken")
        if not page_token:
            break

    if not messages:
        print(f"No messages found in {scope_desc}.")
        return

    print(f"{'DRY RUN — ' if dry_run else ''}Scanning {len(messages)} message(s) from {scope_desc}...\n")

    bin_counts = {}
    action_count = 0
    priority_counts = {}

    for msg_meta in messages:
        msg = (
            service.users()
            .messages()
            .get(userId="me", id=msg_meta["id"], format="metadata",
                 metadataHeaders=["From", "Subject", "List-Unsubscribe", "In-Reply-To"])
            .execute()
        )

        headers = msg["payload"].get("headers", [])
        header_names_present = {h["name"].lower() for h in headers}
        sender = get_header(headers, "From")
        subject = get_header(headers, "Subject")
        in_reply_to = get_header(headers, "In-Reply-To")
        snippet = msg.get("snippet", "")
        label_ids = set(msg.get("labelIds", []))
        sender_domain = extract_sender_domain(sender)
        sender_email = extract_sender_email(sender)

        matched_bin = classify_email(bins, sender_domain, subject, header_names_present, label_ids)
        bin_label_name = matched_bin["label"] if matched_bin else "Bins/Uncategorized"
        bin_counts[bin_label_name] = bin_counts.get(bin_label_name, 0) + 1

        internal_ms = int(msg.get("internalDate", 0) or 0)
        age_days = (time.time() - internal_ms / 1000) / 86400 if internal_ms else None

        flag_action, priority = determine_action(
            matched_bin, sender_domain, sender_email, subject, snippet, in_reply_to, action_cfg,
            age_days=age_days,
        )
        if flag_action:
            action_count += 1
            priority_counts[priority] = priority_counts.get(priority, 0) + 1

        action_tag = f"  [NEEDS ACTION - {priority}]" if flag_action else ""
        print(f"- {sender_domain:30s} | {subject[:60]:60s} -> {bin_label_name}{action_tag}")

        if not dry_run:
            bin_color = matched_bin.get("color") if matched_bin else None
            label_ids_to_add = [get_or_create_label(service, bin_label_name, label_cache, color=bin_color)]
            if flag_action:
                priority_label = f"{action_label_name}/{priority}"
                priority_color = action_cfg.get("priority_colors", {}).get(priority)
                label_ids_to_add.append(
                    get_or_create_label(service, priority_label, label_cache, color=priority_color)
                )
            try:
                service.users().messages().modify(
                    userId="me",
                    id=msg_meta["id"],
                    body={"addLabelIds": label_ids_to_add},
                ).execute()
            except HttpError as e:
                print(f"  ! Failed to label message {msg_meta['id']}: {e}")

    print("\n--- Summary ---")
    for bin_name, count in sorted(bin_counts.items(), key=lambda x: -x[1]):
        print(f"{bin_name}: {count}")
    print(f"\nNeeds Action total: {action_count}")
    for priority, count in sorted(priority_counts.items(), key=lambda x: -x[1]):
        print(f"  {priority}: {count}")

    if dry_run:
        print("\nThis was a DRY RUN — no labels were applied. Re-run with --apply to make changes.")


if __name__ == "__main__":
    main()
