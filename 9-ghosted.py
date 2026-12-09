#!/usr/bin/env python3
"""ghosted - your job applications, dug out of Gmail, with a ghost detector.

Point it at a Gmail account (or a JSON export of one) and it builds the
tracker you would otherwise keep by hand: company, role, the date you
applied, where the application stands right now, and how long the silence
has been.

    python ghosted.py demo                       # runs on bundled fake data
    python ghosted.py scan --gmail               # reads your inbox
    python ghosted.py scan --inbox-json box.json # offline mode
    python ghosted.py scan --gmail --csv tracker.csv --md tracker.md

Nothing leaves your machine: the only network calls are to Google's Gmail
API, made with your own OAuth credentials.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Iterable, Optional

DEFAULT_THRESHOLD_DAYS = 21
DEFAULT_LOOKBACK_DAYS = 180
DEFAULT_MAX_MESSAGES = 600

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO_INBOX = os.path.join(HERE, "sample_inbox.json")

# --------------------------------------------------------------------------
# Vocabulary
# --------------------------------------------------------------------------

# Applicant tracking systems and job boards. Mail from these addresses is
# about a company, not from it, so the company has to be dug out of the text.
ATS_DOMAINS = {
    "greenhouse.io": "Greenhouse",
    "greenhouse-mail.io": "Greenhouse",
    "hire.lever.co": "Lever",
    "lever.co": "Lever",
    "myworkdayjobs.com": "Workday",
    "myworkday.com": "Workday",
    "workday.com": "Workday",
    "ashbyhq.com": "Ashby",
    "smartrecruiters.com": "SmartRecruiters",
    "workable.com": "Workable",
    "jobvite.com": "Jobvite",
    "icims.com": "iCIMS",
    "taleo.net": "Taleo",
    "successfactors.com": "SuccessFactors",
    "breezy.hr": "Breezy",
    "recruitee.com": "Recruitee",
    "teamtailor.com": "Teamtailor",
    "applytojob.com": "JazzHR",
    "bamboohr.com": "BambooHR",
    "wellfound.com": "Wellfound",
    "instahyre.com": "Instahyre",
    "hirist.com": "Hirist",
    "hirist.tech": "Hirist",
    "naukri.com": "Naukri",
    "cutshort.in": "Cutshort",
    "indeed.com": "Indeed",
    "linkedin.com": "LinkedIn",
    "monsterindia.com": "Monster",
    "foundit.in": "Foundit",
    "shine.com": "Shine",
    "timesjobs.com": "TimesJobs",
    "weekday.works": "Weekday",
}

# Job boards send submission receipts and digests. They never reject you or
# hire you, so their mail can only ever mean "applied".
PORTAL_DOMAINS = {
    "naukri.com", "hirist.com", "hirist.tech", "instahyre.com", "wellfound.com",
    "cutshort.in", "shine.com", "monsterindia.com", "foundit.in", "indeed.com",
    "linkedin.com", "timesjobs.com", "weekday.works",
}

# Words that mean a captured "company" is really a job title.
ROLE_WORDS = {
    "developer", "engineer", "manager", "designer", "analyst", "intern",
    "consultant", "scientist", "architect", "lead", "director", "specialist",
    "executive", "associate", "recruiter", "trainee", "programmer",
    "administrator", "officer", "head", "vp", "president", "role", "position",
}

# Status rules, strongest signal first. A message is classified by the first
# rule that matches it, so a rejection that also says "thanks for applying"
# still lands on rejected.
STATUS_RULES: list[tuple[str, list[str]]] = [
    (
        "offer",
        [
            r"\boffer letter\b",
            r"\boffer of employment\b",
            r"\bjob offer\b",
            r"(?:pleased|delighted|happy|excited|thrilled) to (?:offer|extend)",
            r"we would like to offer you",
        ],
    ),
    (
        "rejected",
        [
            r"\bunfortunately\b",
            r"not (?:be )?(?:moving|move) forward",
            r"decided (?:not )?to (?:proceed|move forward|continue)",
            r"will not be (?:progressing|moving forward|advancing)",
            r"(?:other|another) candidates?",
            r"regret to inform",
            r"not (?:been )?(?:selected|shortlisted)",
            r"\bunsuccessful\b",
            r"position has been (?:filled|closed)",
            r"no longer (?:under consideration|considering)",
            r"going with another",
            r"not a (?:good )?(?:fit|match)",
            r"keep your (?:resume|details|cv) on file",
            r"(?:won't|will not) be (?:taking|proceeding)",
            r"(?:unable|cannot|can't|not able) to (?:offer|extend)",
        ],
    ),
    (
        "interview",
        [
            r"\binterview\b",
            r"schedule (?:a|an|your|some) (?:call|chat|conversation|interview|time|slot)",
            r"your availability",
            r"availability (?:for|on|to|this)",
            r"hiring manager",
            r"technical (?:round|interview|discussion|screen)",
            r"\bpanel\b",
            r"speak (?:with|to) you",
            r"book (?:a|your) (?:slot|time|call)",
            r"calendly\.com|cal\.com|zoom\.us|meet\.google\.com|teams\.microsoft\.com",
            r"next round",
        ],
    ),
    (
        "screening",
        [
            r"coding (?:challenge|assessment|test|exercise)",
            r"\btake[- ]home\b",
            r"\bassessment\b",
            r"\bquestionnaire\b",
            r"recruiter (?:screen|call|chat)",
            r"(?:intro|introductory) call",
            r"phone screen",
            r"pre-?screen",
            r"short (?:questionnaire|form|exercise)",
        ],
    ),
    (
        "applied",
        [
            r"thank(?:s| you) for (?:applying|your application|your interest)",
            r"application (?:has been |was |is )?(?:received|submitted)",
            r"we(?:'ve| have) received your application",
            r"your application (?:to|for|at|with)\b",
            r"successfully (?:applied|submitted)",
            r"(?:under|being) review",
            r"received your (?:application|candidate profile|details)",
            r"application (?:confirmation|submitted|received)",
        ],
    ),
]

STATUS_RANK = {"applied": 1, "screening": 2, "interview": 3, "offer": 4, "rejected": 5}
LIVE_STATUSES = {"applied", "screening", "interview"}

COMPILED_RULES = [(name, [re.compile(p, re.I) for p in pats]) for name, pats in STATUS_RULES]

# Words that mean a captured "company" is really boilerplate.
STOPWORDS = {
    "we", "our", "the", "your", "you", "this", "that", "please", "hello",
    "dear", "thanks", "thank", "application", "applications", "interview",
    "hi", "team", "hr", "no", "reply", "notification", "notifications",
    "careers", "recruiting", "talent", "jobs", "job", "system", "mail",
    "mailer", "admin", "support", "info", "candidate", "candidates", "update",
    "updates", "all", "any", "new", "re", "fwd",
}

COMPANY_SUFFIXES = re.compile(
    r"\b(inc|llc|ltd|limited|pvt|private|technologies|technology|labs|solutions|"
    r"systems|corp|corporation|gmbh|plc|co|company)\b\.?",
    re.I,
)

TRAILING_NOISE = re.compile(
    r"\s+(careers|recruiting|talent team|talent|hiring team|hiring|people team|"
    r"jobs|team|hr)$",
    re.I,
)

CUT_AT = re.compile(
    r"\s+(?:for|role|position|application|opening|opportunity|team|is|has|have|"
    r"successfully|submitted|was|were|will)\b.*$",
    re.I,
)


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------


@dataclass
class Message:
    id: str = ""
    thread_id: str = ""
    sender: str = ""
    sender_name: str = ""
    subject: str = ""
    body: str = ""
    when: Optional[datetime] = None
    labels: list[str] = field(default_factory=list)

    @property
    def domain(self) -> str:
        if "@" not in self.sender:
            return ""
        return self.sender.rsplit("@", 1)[1].lower().strip(">").strip()

    @property
    def is_outbound(self) -> bool:
        return "SENT" in self.labels

    @property
    def text(self) -> str:
        return f"{self.subject}\n{self.body}"


@dataclass
class Application:
    company: str
    role: str
    applied_on: Optional[date]
    last_reply: Optional[date]
    status: str
    days_silent: int
    ghosted: bool
    source: str
    threads: list[str] = field(default_factory=list)
    evidence: str = ""


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def clean(text: str) -> str:
    """Collapse whitespace and strip a bit of HTML if it slipped through."""
    if not text:
        return ""
    if "<" in text and ">" in text:
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<br\s*/?>|</p>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = (
            text.replace("&nbsp;", " ")
            .replace("&amp;", "&")
            .replace("&#39;", "'")
            .replace("&quot;", '"')
            .replace("&lt;", "<")
            .replace("&gt;", ">")
        )
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


def parse_when(msg: Message) -> Optional[datetime]:
    if msg.when:
        return msg.when
    return None


def to_date(dt: Optional[datetime]) -> Optional[date]:
    return dt.date() if dt else None


def normalize_company(name: str) -> str:
    n = (name or "").lower()
    n = re.sub(r"[^a-z0-9 ]+", " ", n)
    n = COMPANY_SUFFIXES.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip()


def tidy_company(raw: str) -> str:
    """Turn a captured string into something worth printing."""
    cand = (raw or "").strip(" .,-–—:|")
    cand = CUT_AT.sub("", cand)
    cand = TRAILING_NOISE.sub("", cand)
    cand = cand.strip(" .,-–—:|")
    if not cand:
        return ""
    words = cand.split()
    if len(words) > 5:
        return ""
    if words[0].lower() in STOPWORDS:
        return ""
    if any(w.lower().strip(".,") in ROLE_WORDS for w in words):
        return ""
    if not re.match(r"[A-Za-z0-9]", cand):
        return ""
    # Title-case only if the source was shouting.
    if cand.isupper():
        cand = " ".join(w.capitalize() for w in words)
    return cand


def company_from_name(name: str) -> str:
    if not name:
        return ""
    m = re.match(r"^(?P<c>.+?)\s+(?:via|through)\s+[\w .]+$", name, re.I)
    if m:
        return tidy_company(m.group("c"))
    m = re.match(
        r"^(?P<c>.+?)\s+(?:careers|recruiting|talent team|talent|hiring team|hiring|"
        r"people team|jobs|hr|notifications?|no-?reply)$",
        name,
        re.I,
    )
    if m:
        return tidy_company(m.group("c"))
    return ""


SUBJECT_COMPANY_PATTERNS = [
    re.compile(r"application successful[:\s|\-]+(?P<c>[^-|]+?)\s*[-|]", re.I),
    re.compile(r"(?:application|applying|applied)[^.\n]{0,60}?\b(?:to|at|with)\s+(?P<c>[A-Z0-9][^,|–\-()]{1,40})", re.I),
    re.compile(r"^(?P<c>[A-Z][\w&.'\- ]{1,40}?)\s*[-–—:|]\s*(?:application|interview|update|next steps|your)", re.I),
    re.compile(r"(?:interview|update|application|chat)[^.\n]{0,30}?\b(?:at|with)\s+(?P<c>[A-Z][^,|–\-()]{1,40})", re.I),
    re.compile(r"(?P<c>[A-Z][\w&.'\- ]{1,40}?)\s+(?:has|have)\s+received your application", re.I),
]

BODY_COMPANY_PATTERNS = [
    re.compile(
        r"appl(?:ication|ying|ied)[^.\n]{0,60}?\b(?:to|at|with)\s+"
        r"(?P<c>[A-Z][A-Za-z0-9&.'\- ]{1,40}?)(?=\s+(?:for|as|and|in|is|has|to)\b|[,!.\n]|$)",
        re.I,
    ),
    re.compile(r"(?P<c>[A-Z][A-Za-z0-9&.'\- ]{1,40}?)\s+(?:has|have)\s+received your application", re.I),
    re.compile(r"(?:join(?:ing)?|from)\s+(?P<c>[A-Z][A-Za-z0-9&.'\- ]{1,40}?)\s+(?:team|careers|recruiting)", re.I),
]

ROLE_SUBJECT_PATTERNS = [
    re.compile(r"application successful[:\s|\-]+[^-|]+?\s*-\s*(?P<r>[^(]{2,60})", re.I),
    re.compile(r"(?:application|applying|applied)[^\n]{0,20}?\bto\s+(?P<r>.{2,60}?)\s+at\s+", re.I),
    re.compile(r"for the\s+(?P<r>[\w/+.\-& ]{2,60}?)\s+(?:role|position|opening)", re.I),
    re.compile(
        r"application for\s+(?:the\s+)?(?P<r>[\w/+.\-& ]{2,60}?)(?:\s+(?:role|position))?"
        r"\s*(?:at|with|,|\.|$|[-–—])",
        re.I,
    ),
    re.compile(r"[-–—:|]\s*(?P<r>[A-Z][\w/+.\-& ]{2,60}?)\s*$"),
    re.compile(r"(?:interview|challenge|assessment|update)\s*[-–—:]\s*(?P<r>[\w/+.\-& ]{2,60})", re.I),
    re.compile(r"(?P<r>[\w/+.\-& ]{2,60}?)\s+(?:role|position)\b", re.I),
]

ROLE_BODY_PATTERNS = [
    re.compile(r"for the\s+(?P<r>[\w/+.\-& ]{2,60}?)\s+(?:role|position|opening)", re.I),
    re.compile(
        r"application for\s+(?:the\s+)?(?P<r>[\w/+.\-& ]{2,60}?)(?:\s+(?:role|position))?"
        r"\s*(?:at|with|,|\.|$)",
        re.I,
    ),
]

ROLE_STOPWORDS = {
    "we", "your", "you", "our", "this", "that", "the", "a", "an", "thank",
    "thanks", "please", "hi", "hello", "dear", "re", "fwd", "application",
    "update", "next", "step", "steps", "interview", "offer", "good", "quick",
    "perfect", "position", "positions", "role", "roles", "opening", "openings",
    "opportunity", "if", "are", "not", "selected", "successfully", "submitted",
}

SOURCE_RANK = {"sender name": 4, "subject": 3, "body": 2, "sender domain": 1, "unknown": 0}


def company_key(name: str) -> str:
    """Grouping key: ignores spacing, punctuation and corporate suffixes."""
    return re.sub(r"[^a-z0-9]+", "", normalize_company(name))


def _tidy_role(raw: str) -> str:
    role = (raw or "").strip(" .,-–—:|")
    role = re.split(r"[.;!?]\s", role)[0]
    role = re.sub(r"\s*\([^)]*(?:yr|year|exp)[^)]*\)\s*$", "", role, flags=re.I)
    role = re.sub(r"\s+", " ", role)
    role = re.sub(r"^(?:the|a|an)\s+", "", role, flags=re.I)
    if not (2 <= len(role) <= 70):
        return ""
    words = role.split()
    if len(words) > 8:
        return ""
    if words[0].lower() in ROLE_STOPWORDS:
        return ""
    return role


def find_role(msg: Message) -> str:
    for pattern in ROLE_SUBJECT_PATTERNS:
        m = pattern.search(msg.subject or "")
        if m:
            role = _tidy_role(m.group("r"))
            if role:
                return role
    for pattern in ROLE_BODY_PATTERNS:
        m = pattern.search((msg.body or "")[:3000])
        if m:
            role = _tidy_role(m.group("r"))
            if role:
                return role
    return ""


ATS_BRANDS = {
    "workday", "greenhouse", "greenhouse-mail", "lever", "ashby", "ashbyhq",
    "smartrecruiters", "jobvite", "icims", "taleo", "workable", "breezy",
    "recruitee", "teamtailor", "linkedin", "hirist", "naukri", "wellfound",
    "monster", "foundit", "indeed", "shine", "cutshort", "mail", "careers",
}

FREE_MAIL = {
    "gmail", "outlook", "yahoo", "hotmail", "icloud", "protonmail",
    "googlemail", "live", "aol",
}


def domain_matches(domain: str, table) -> bool:
    if not domain:
        return False
    if domain in table:
        return True
    return any(domain.endswith("." + d) for d in table)


def strip_ats_brand(name: str) -> str:
    out = name
    for brand in sorted(ATS_BRANDS, key=len, reverse=True):
        out = re.sub(r"[\s\-|,/]+" + re.escape(brand) + r"$", "", out, flags=re.I)
    return out.strip(" -|,/")


def company_from_domain(domain: str) -> str:
    if not domain or domain_matches(domain, ATS_DOMAINS):
        return ""
    parts = domain.split(".")
    if len(parts) < 2:
        return ""
    label = parts[-2]
    if label in FREE_MAIL or len(label) < 2:
        return ""
    return label.replace("-", " ").replace("_", " ").title()


def find_company(msg: Message) -> tuple[str, str]:
    """Return (company, where the name came from)."""
    domain = msg.domain
    is_portal = domain_matches(domain, PORTAL_DOMAINS)
    is_ats = domain_matches(domain, ATS_DOMAINS)

    # On an ATS domain the display name is usually the hiring company itself.
    if is_ats and not is_portal and msg.sender_name:
        cand = company_from_name(msg.sender_name) or tidy_company(strip_ats_brand(msg.sender_name))
        if cand:
            return cand, "sender name"

    if not is_portal:
        explicit = company_from_name(msg.sender_name)
        if explicit:
            return explicit, "sender name"

    if not is_ats:
        domain_company = company_from_domain(domain)
        if domain_company:
            return domain_company, "sender domain"

    for pattern in SUBJECT_COMPANY_PATTERNS:
        m = pattern.search(msg.subject or "")
        if m:
            cand = tidy_company(m.group("c"))
            if cand:
                return cand, "subject"

    if re.search(r"appl(?:ication|ying|ied)|successful", msg.body or "", re.I):
        for pattern in BODY_COMPANY_PATTERNS:
            m = pattern.search((msg.body or "")[:4000])
            if m:
                cand = tidy_company(m.group("c"))
                if cand:
                    return cand, "body"

    return "", "unknown"


# Too weak to trust in a body: "our interview process" shows up in plenty of
# plain confirmation mails.
WEAK_IN_BODY = {r"\binterview\b", r"\bpanel\b", r"speak (?:with|to) you"}


def classify_text(text: str) -> Optional[str]:
    full = (text or "")[:8000]
    subject, _, body = full.partition("\n")
    for status, patterns in COMPILED_RULES:
        # Offers and rejections are the decisions that matter, so they have to
        # show up early in the mail rather than in a footer or a signature.
        body_hay = body[:1200] if status in ("offer", "rejected") else body
        for pattern in patterns:
            if pattern.pattern in WEAK_IN_BODY:
                if pattern.search(subject):
                    return status
                continue
            if pattern.search(subject) or pattern.search(body_hay):
                return status
    return None


CODE_MAIL = re.compile(r"(?:security|verification|one[- ]time|login) code", re.I)


def message_status(msg: Message) -> Optional[str]:
    if msg.is_outbound:
        return None
    if CODE_MAIL.search(msg.subject or ""):
        return None
    status = classify_text(msg.text)
    if domain_matches(msg.domain, PORTAL_DOMAINS) and status in ("offer", "interview", "screening", "rejected"):
        # A job board receipt is a submission, not a rejection or a hire.
        return "applied" if re.search(r"successfully|submitted|received|applied", msg.text, re.I) else None
    return status


# --------------------------------------------------------------------------
# Building the tracker
# --------------------------------------------------------------------------


def build_applications(
    messages: Iterable[Message],
    threshold_days: int = DEFAULT_THRESHOLD_DAYS,
    now: Optional[date] = None,
) -> list[Application]:
    now = now or datetime.now(timezone.utc).date()

    groups: dict[str, list[Message]] = {}
    for msg in messages:
        if not msg.when:
            continue
        if message_status(msg) is None:
            continue
        company, _source = find_company(msg)
        if not company:
            continue
        groups.setdefault(company_key(company), []).append(msg)

    apps: list[Application] = []
    for msgs in groups.values():
        msgs.sort(key=lambda m: m.when)

        # The tidiest name in the group wins: a real name on the sender line
        # beats a domain guessed from an address.
        named = [(find_company(m), m) for m in msgs]
        best, _ = max(named, key=lambda pair: SOURCE_RANK.get(pair[0][1], 0))
        company = best[0]

        role = next((find_role(m) for m in msgs if find_role(m)), "")

        status = "applied"
        last_status_msg = msgs[0]
        for msg in msgs:
            signal = message_status(msg)
            if signal is None:
                continue
            if signal in ("rejected", "offer"):
                status = signal
                last_status_msg = msg
            elif STATUS_RANK.get(signal, 0) > STATUS_RANK.get(status, 0):
                status = signal
                last_status_msg = msg

        applied_on = to_date(msgs[0].when)
        inbound = [m for m in msgs if not m.is_outbound]
        last_reply = to_date(inbound[-1].when) if inbound else None
        reference = last_reply or applied_on
        days_silent = max((now - reference).days, 0) if reference else 0
        ghosted = status in LIVE_STATUSES and days_silent > threshold_days

        apps.append(
            Application(
                company=company,
                role=role or "-",
                applied_on=applied_on,
                last_reply=last_reply,
                status=status,
                days_silent=days_silent,
                ghosted=ghosted,
                source=best[1],
                threads=sorted({m.thread_id for m in msgs if m.thread_id}),
                evidence=last_status_msg.subject,
            )
        )

    apps.sort(key=lambda a: (not a.ghosted, -a.days_silent, a.company.lower()))
    return apps

# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------


def message_from_dict(raw: dict) -> Message:
    when: Optional[datetime] = None
    if raw.get("date"):
        try:
            when = parsedate_to_datetime(raw["date"])
        except (TypeError, ValueError):
            try:
                when = datetime.fromisoformat(str(raw["date"]).replace("Z", "+00:00"))
            except ValueError:
                when = None
    if when is None and raw.get("internal_date_ms"):
        when = datetime.fromtimestamp(int(raw["internal_date_ms"]) / 1000, tz=timezone.utc)
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)

    labels = raw.get("labels") or []
    return Message(
        id=str(raw.get("id", "")),
        thread_id=str(raw.get("thread_id", "")),
        sender=str(raw.get("from", "")),
        sender_name=str(raw.get("from_name", "")),
        subject=clean(str(raw.get("subject", ""))),
        body=clean(str(raw.get("body", "") or raw.get("body_text", ""))),
        when=when,
        labels=[str(x) for x in labels],
    )


def load_inbox_json(path: str) -> list[Message]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    rows = data.get("messages", data) if isinstance(data, dict) else data
    return [message_from_dict(row) for row in rows]


def gmail_query(lookback_days: int) -> str:
    ats = " OR ".join(sorted(ATS_DOMAINS))
    return (
        "("
        'subject:(application OR applying OR applied OR interview OR "next steps" '
        'OR assessment OR offer OR "your application") '
        f"OR from:({ats})"
        f") -in:spam -in:trash newer_than:{lookback_days}d"
    )


def gmail_service(credentials_path: str, token_path: str, interactive: bool):
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError:
        sys.exit(
            "Gmail mode needs the Google client libraries:\n"
            "    pip install -r requirements.txt\n"
            "Offline mode needs nothing:  python ghosted.py demo"
        )

    scopes = ["https://www.googleapis.com/auth/gmail.readonly"]
    creds = None
    if os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, scopes)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        if not interactive:
            sys.exit("No usable token. Run: python ghosted.py auth")
        if not os.path.exists(credentials_path):
            sys.exit(
                f"Missing OAuth client file at {credentials_path}\n"
                "See the README: Google Cloud -> Gmail API -> OAuth client (Desktop app) -> "
                "download the JSON here."
            )
        flow = InstalledAppFlow.from_client_secrets_file(credentials_path, scopes)
        creds = flow.run_local_server(port=0)
    with open(token_path, "w", encoding="utf-8") as fh:
        fh.write(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _extract_body(payload: dict) -> str:
    import base64

    def decode(data: str) -> str:
        padded = data + "=" * (-len(data) % 4)
        return base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8", "replace")

    def walk(part: dict, acc: list[str]) -> None:
        mime = part.get("mimeType", "")
        body = part.get("body", {}) or {}
        if mime == "text/plain" and body.get("data"):
            acc.append(decode(body["data"]))
        elif mime == "text/html" and body.get("data") and not acc:
            acc.append(decode(body["data"]))
        for child in part.get("parts", []) or []:
            walk(child, acc)

    chunks: list[str] = []
    walk(payload or {}, chunks)
    return "\n".join(chunks)


def fetch_gmail(
    service, lookback_days: int, max_messages: int, query: Optional[str] = None
) -> list[Message]:
    q = query or gmail_query(lookback_days)
    messages: list[Message] = []
    page_token = None
    while len(messages) < max_messages:
        resp = (
            service.users()
            .messages()
            .list(userId="me", q=q, maxResults=min(100, max_messages - len(messages)), pageToken=page_token)
            .execute()
        )
        for stub in resp.get("messages", []) or []:
            full = (
                service.users()
                .messages()
                .get(userId="me", id=stub["id"], format="full")
                .execute()
            )
            payload = full.get("payload", {}) or {}
            headers = {h["name"].lower(): h["value"] for h in payload.get("headers", []) or []}
            sender = headers.get("from", "")
            name, _, addr = sender.partition("<")
            labels = full.get("labelIds", []) or []
            when = None
            if full.get("internalDate"):
                when = datetime.fromtimestamp(int(full["internalDate"]) / 1000, tz=timezone.utc)
            messages.append(
                Message(
                    id=full.get("id", ""),
                    thread_id=full.get("threadId", ""),
                    sender=addr.strip().rstrip(">") or sender,
                    sender_name=clean(name.strip().strip('"')),
                    subject=clean(headers.get("subject", "")),
                    body=clean(_extract_body(payload)),
                    when=when,
                    labels=labels,
                )
            )
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return messages


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")

STATUS_LABEL = {
    "applied": "applied",
    "screening": "screening",
    "interview": "interview",
    "offer": "offer",
    "rejected": "rejected",
}


def paint(text: str, code: str) -> str:
    if not USE_COLOR:
        return text
    return f"\033[{code}m{text}\033[0m"


def status_cell(app: Application) -> str:
    label = STATUS_LABEL.get(app.status, app.status)
    if app.ghosted:
        return f"{label} (ghosted)"
    return label


def render_table(apps: list[Application], width: int = 0) -> str:
    if not apps:
        return "No applications found. Try --lookback-days 365 or --query '<gmail query>'."

    headers = ["COMPANY", "ROLE", "APPLIED", "LAST REPLY", "STATUS", "SILENT"]
    rows = []
    for app in apps:
        rows.append(
            [
                app.company[:32],
                app.role[:36],
                app.applied_on.isoformat() if app.applied_on else "-",
                app.last_reply.isoformat() if app.last_reply else "-",
                status_cell(app),
                f"{app.days_silent}d",
            ]
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    out = [line(headers), "  ".join("-" * w for w in widths)]
    for app, row in zip(apps, rows):
        text = line(row)
        out.append(paint(text, "1") if app.ghosted else text)
    return "\n".join(out)


def render_summary(apps: list[Application], threshold_days: int) -> str:
    if not apps:
        return ""
    counts = {}
    for app in apps:
        counts[app.status] = counts.get(app.status, 0) + 1
    ghosts = [a for a in apps if a.ghosted]
    parts = [f"{len(apps)} applications"]
    for status in ("offer", "interview", "screening", "applied", "rejected"):
        if counts.get(status):
            parts.append(f"{counts[status]} {STATUS_LABEL[status]}")
    lines = [" | ".join(parts)]

    if ghosts:
        lines.append("")
        lines.append(f"Ghosted (silent for more than {threshold_days} days):")
        for app in ghosts:
            lines.append(f"  {app.company} - {app.role} - {app.days_silent} days of nothing")
    else:
        lines.append("")
        lines.append(f"Nobody has ghosted you past {threshold_days} days. Yet.")
    return "\n".join(lines)


def write_csv(apps: list[Application], path: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["company", "role", "applied", "last_reply", "status", "days_silent", "ghosted", "threads"]
        )
        for app in apps:
            writer.writerow(
                [
                    app.company,
                    app.role,
                    app.applied_on.isoformat() if app.applied_on else "",
                    app.last_reply.isoformat() if app.last_reply else "",
                    app.status,
                    app.days_silent,
                    "yes" if app.ghosted else "no",
                    " ".join(app.threads),
                ]
            )


def write_markdown(apps: list[Application], path: str, threshold_days: int) -> None:
    lines = ["# Job application tracker", ""]
    lines.append(f"Generated {datetime.now(timezone.utc).date().isoformat()} by ghosted.")
    lines.append("")
    lines.append("| Company | Role | Applied | Last reply | Status | Silent |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for app in apps:
        status = status_cell(app)
        lines.append(
            f"| {app.company} | {app.role} | "
            f"{app.applied_on.isoformat() if app.applied_on else '-'} | "
            f"{app.last_reply.isoformat() if app.last_reply else '-'} | "
            f"{status} | {app.days_silent}d |"
        )
    ghosts = [a for a in apps if a.ghosted]
    lines.append("")
    lines.append(f"**{len(ghosts)} of {len(apps)}** applications have been silent for more than {threshold_days} days.")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def apps_to_json(apps: list[Application]) -> list[dict]:
    return [
        {
            "company": app.company,
            "role": app.role,
            "applied": app.applied_on.isoformat() if app.applied_on else None,
            "last_reply": app.last_reply.isoformat() if app.last_reply else None,
            "status": app.status,
            "days_silent": app.days_silent,
            "ghosted": app.ghosted,
            "threads": app.threads,
        }
        for app in apps
    ]


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def parse_now(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    return date.fromisoformat(value)


def cmd_scan(args: argparse.Namespace) -> int:
    if args.demo:
        messages = load_inbox_json(args.inbox_json or DEMO_INBOX)
    elif args.inbox_json:
        messages = load_inbox_json(args.inbox_json)
    elif args.gmail:
        service = gmail_service(args.credentials, args.token, interactive=False)
        messages = fetch_gmail(service, args.lookback_days, args.max_messages, args.query)
    else:
        print("Pick a source: --gmail, --inbox-json FILE, or --demo", file=sys.stderr)
        return 2

    apps = build_applications(messages, args.threshold_days, parse_now(args.now))
    if args.status:
        apps = [a for a in apps if a.status == args.status]
    if args.only_ghosted:
        apps = [a for a in apps if a.ghosted]

    if args.json:
        print(json.dumps({"count": len(apps), "applications": apps_to_json(apps)}, indent=2))
    else:
        print(render_table(apps))
        print()
        print(render_summary(apps, args.threshold_days))

    if args.csv:
        write_csv(apps, args.csv)
        if not args.json:
            print(f"\nCSV written to {args.csv}")
    if args.md:
        write_markdown(apps, args.md, args.threshold_days)
        if not args.json:
            print(f"Markdown tracker written to {args.md}")
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    gmail_service(args.credentials, args.token, interactive=True)
    print(f"Authorised. Token saved to {args.token}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Dump the messages ghosted would look at, so parsing can be replayed offline."""
    service = gmail_service(args.credentials, args.token, interactive=False)
    messages = fetch_gmail(service, args.lookback_days, args.max_messages, args.query)
    payload = {
        "messages": [
            {
                "id": m.id,
                "thread_id": m.thread_id,
                "from": m.sender,
                "from_name": m.sender_name,
                "subject": m.subject,
                "body": m.body,
                "date": m.when.isoformat() if m.when else None,
                "labels": m.labels,
            }
            for m in messages
        ]
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    print(f"Wrote {len(messages)} messages to {args.out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghosted",
        description="Build a job-application tracker from Gmail and find out who ghosted you.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--threshold-days", type=int, default=DEFAULT_THRESHOLD_DAYS,
                       help=f"days of silence before an application counts as ghosted (default {DEFAULT_THRESHOLD_DAYS})")
        p.add_argument("--now", help="pretend today is this date (YYYY-MM-DD), handy for demos")
        p.add_argument("--json", action="store_true", help="machine-readable output")

    scan = sub.add_parser("scan", help="build the tracker")
    scan.add_argument("--gmail", action="store_true", help="read your Gmail (needs auth first)")
    scan.add_argument("--inbox-json", help="read a JSON export instead of Gmail")
    scan.add_argument("--demo", action="store_true", help="run on the bundled fake inbox")
    scan.add_argument("--credentials", default=os.environ.get("GHOSTED_CREDENTIALS", "credentials.json"),
                      help="OAuth client JSON (default credentials.json)")
    scan.add_argument("--token", default=os.environ.get("GHOSTED_TOKEN", "token.json"),
                      help="where the cached token lives (default token.json)")
    scan.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS)
    scan.add_argument("--max-messages", type=int, default=DEFAULT_MAX_MESSAGES)
    scan.add_argument("--query", help="override the Gmail search query")
    scan.add_argument("--status", choices=sorted(STATUS_LABEL), help="only show one status")
    scan.add_argument("--only-ghosted", action="store_true", help="only show ghosted applications")
    scan.add_argument("--csv", help="write a CSV tracker here")
    scan.add_argument("--md", help="write a Markdown tracker here")
    common(scan)
    scan.set_defaults(func=cmd_scan)

    auth = sub.add_parser("auth", help="authorise Gmail access once")
    auth.add_argument("--credentials", default=os.environ.get("GHOSTED_CREDENTIALS", "credentials.json"))
    auth.add_argument("--token", default=os.environ.get("GHOSTED_TOKEN", "token.json"))
    auth.set_defaults(func=cmd_auth)

    export = sub.add_parser("export", help="dump matching messages to JSON for offline runs")
    export.add_argument("--out", default="inbox.json")
    export.add_argument("--credentials", default=os.environ.get("GHOSTED_CREDENTIALS", "credentials.json"))
    export.add_argument("--token", default=os.environ.get("GHOSTED_TOKEN", "token.json"))
    export.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS)
    export.add_argument("--max-messages", type=int, default=DEFAULT_MAX_MESSAGES)
    export.add_argument("--query")
    export.set_defaults(func=cmd_export)

    demo = sub.add_parser("demo", help="alias for scan --demo")
    demo.add_argument("--threshold-days", type=int, default=DEFAULT_THRESHOLD_DAYS)
    demo.add_argument("--now")
    demo.add_argument("--json", action="store_true")
    demo.set_defaults(func=lambda a: cmd_scan(argparse.Namespace(
        demo=True, inbox_json=None, gmail=False, credentials="credentials.json",
        token="token.json", lookback_days=DEFAULT_LOOKBACK_DAYS,
        max_messages=DEFAULT_MAX_MESSAGES, query=None, status=None,
        only_ghosted=False, csv=None, md=None, threshold_days=a.threshold_days,
        now=a.now, json=a.json)))

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
