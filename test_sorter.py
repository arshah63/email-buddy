"""Regression tests for the sorting/flagging logic, using made-up senders.

Run:  python3 test_sorter.py
Uses bins.example.yaml, so it works on a fresh clone without your own bins.yaml.
Each case guards against a bug that actually occurred during development.
"""
import yaml
from sorter import classify_email, determine_action, validate_color

cfg = yaml.safe_load(open("bins.example.yaml"))
BINS, ACT = cfg["bins"], cfg["action"]


def run(domain, subject, snippet="", age=1, cats=()):
    b = classify_email(BINS, domain, subject, set(), set(cats))
    flagged, prio = determine_action(b, domain, "x@" + domain, subject, snippet, "", ACT, age_days=age)
    return b["name"], flagged, prio


# (sender domain, subject, expected bin, expected flagged)
CASES = [
    # A broad keyword bin must not hijack a domain-specific bin
    ("substack.com", "How To Fire Your Job One Bill At A Time", "Substack", False),
    # LinkedIn job alerts are noise, LinkedIn messages from people are not
    ("linkedin.com", "You may be a fit for Acme's Process Engineer role", "Social", False),
    ("linkedin.com", "Jordan just messaged you", "Social", True),
    # Most specific domain wins, regardless of bin order
    ("news.yourbroker.com", "Weekly update", "Newsletters", False),
    ("yourbroker.com", "Your trade confirmations are available", "Brokerage", False),
    ("mkt.yourairline.com", "Book your next getaway", "Promotions", False),
    ("yourairline.com", "Your flight to Springfield is delayed.", "Travel", True),
    # Whole-word keywords: "sale" must not match "Sales"
    ("yournewsletter.com", "Sales Media weekly", "Newsletters", False),
    # Domain matching is on label boundaries, not substrings
    ("notyourbank.com", "hello", "Uncategorized", False),
    # High-stakes mail gets flagged
    ("yourlandlord.com", "A document is ready for your signature", "Housing", True),
    ("yourschool.edu", "Winter Fee Reminder #1", "Housing", True),
    # One-time codes are never flagged
    ("yourhostingprovider.com", "Your security code: 123456", "Dev", False),
    # Application traffic
    ("youremployer.com", "You have been selected for an interview", "Career", False),
    ("yourjobtracker.com", "Your daily job search report", "JobAlerts", False),
    # Gmail storage warning: filed under Promotions by the "%" keyword, but the
    # always_domains rule overrides that bin's exemption and flags it
    ("google.com", "Your Gmail has 0% of storage remaining", "Promotions", True),
]

fails = 0
for dom, subj, want_bin, want_flag in CASES:
    got_bin, got_flag, prio = run(dom, subj)
    ok = got_bin == want_bin and got_flag == want_flag
    fails += not ok
    print(("PASS" if ok else "FAIL"), f"{dom:26} {subj[:44]:44} -> {got_bin}/{got_flag}/{prio}")

# Stale guard: same deadline email is flagged when fresh, ignored at 60 days
assert run("yourbank.com", "Payment due Dec 20", age=2)[1] is True
assert run("yourbank.com", "Payment due Dec 20", age=60)[1] is False
print("PASS stale guard")

# Every configured color must be in Gmail's allowed palette
for b in BINS:
    if b.get("color"):
        assert validate_color(b["color"]), b["name"]
for c in ACT["priority_colors"].values():
    assert validate_color(c)
print("PASS colors")

print("ALL PASSED" if not fails else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
