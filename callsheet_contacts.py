#!/usr/bin/env python3
"""
callsheet_contacts.py
---------------------
Parse a film-set call-sheet PDF and import its contacts into Apple Contacts,
deduplicating and merging against the existing address book, and grouping
everyone under the job name.

Pipeline:
  1. Extract text from the PDF (pdftotext if available, else PyPDF2 fallback).
  2. Send text to the Claude API, which returns structured JSON contacts.
  3. For each parsed contact, query Apple Contacts (AppleScript) for matches
     on normalized phone / email, or a high-confidence name match.
  4. Merge new info into existing cards, or create new cards.
  5. Ensure a group named after the job exists; add everyone to it.

Safe by default: runs in DRY-RUN mode and only prints intended changes.
Pass --commit to actually write to Contacts.

Requires: macOS (for the Contacts write step), python3, ANTHROPIC_API_KEY env var.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
import urllib.error

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------

API_URL = "https://api.anthropic.com/v1/messages"
MODEL = "claude-opus-4-20250514"  # high accuracy for messy call-sheet layouts
ANTHROPIC_VERSION = "2023-06-01"


# ----------------------------------------------------------------------------
# Normalization helpers (shared between parsing and matching)
# ----------------------------------------------------------------------------

def normalize_phone(raw):
    """Reduce a phone string to comparable digits. US-centric: drops a leading
    country '1' so +1 555..., 1-555..., and 555... compare equal."""
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def normalize_email(raw):
    return raw.strip().lower() if raw else ""


def normalize_name(raw):
    if not raw:
        return ""
    return re.sub(r"\s+", " ", raw).strip().lower()


def name_parts(full):
    """Split into (first, last) lowercased. Last token is the surname."""
    n = normalize_name(full)
    if not n:
        return ("", "")
    toks = n.split(" ")
    if len(toks) == 1:
        return (toks[0], "")
    return (toks[0], toks[-1])


# ----------------------------------------------------------------------------
# Step 1: PDF text extraction
# ----------------------------------------------------------------------------

def extract_pdf_text(path):
    if not os.path.isfile(path):
        sys.exit(f"PDF not found: {path}")
    # Prefer pdftotext (poppler) — best layout fidelity for tabular call sheets.
    try:
        out = subprocess.run(
            ["pdftotext", "-layout", path, "-"],
            capture_output=True, text=True, check=True
        )
        if out.stdout.strip():
            return out.stdout
    except (FileNotFoundError, subprocess.CalledProcessError):
        pass
    # Fallback: PyPDF2.
    try:
        import PyPDF2
        text = []
        with open(path, "rb") as fh:
            reader = PyPDF2.PdfReader(fh)
            for page in reader.pages:
                text.append(page.extract_text() or "")
        return "\n".join(text)
    except ImportError:
        sys.exit("Need either `pdftotext` (brew install poppler) or PyPDF2 "
                 "(pip3 install PyPDF2) to read the PDF.")


# ----------------------------------------------------------------------------
# Step 2: Claude API — structured extraction
# ----------------------------------------------------------------------------

EXTRACTION_SYSTEM = (
    "You extract crew/cast contact info from film production call sheets. "
    "Return ONLY a JSON object, no prose, no markdown fences. Schema:\n"
    '{"job": "<production / job name or empty>", '
    '"contacts": [{"name": "", "role": "", "phone": "", "email": "", '
    '"company": ""}]}\n'
    "Rules: one object per person. Use the production title / project name for "
    '"job" (often top of the sheet). Omit a field with an empty string if "'
    "absent. Do not invent data. Keep phone numbers as written. If the same "
    "person appears twice, include them once."
)


def call_claude_extract(pdf_text, api_key):
    body = {
        "model": MODEL,
        "max_tokens": 4096,
        "system": EXTRACTION_SYSTEM,
        "messages": [
            {"role": "user",
             "content": "Call sheet text follows:\n\n" + pdf_text[:120000]}
        ],
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        sys.exit(f"Claude API error {e.code}: {e.read().decode('utf-8')}")
    except urllib.error.URLError as e:
        sys.exit(f"Network error reaching Claude API: {e}")

    text = "".join(
        block.get("text", "")
        for block in data.get("content", [])
        if block.get("type") == "text"
    ).strip()
    # Strip accidental code fences.
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        sys.exit("Claude did not return valid JSON. Raw output:\n" + text)
    return parsed


# ----------------------------------------------------------------------------
# Step 3 & 4: Apple Contacts bridge via AppleScript
# ----------------------------------------------------------------------------

def run_osascript(script):
    """Run an AppleScript and return stdout. Raises on macOS-only absence."""
    if not os.path.exists("/usr/bin/osascript"):
        sys.exit("This step requires macOS (osascript not found). "
                 "Run this tool on your Mac.")
    proc = subprocess.run(
        ["/usr/bin/osascript", "-e", script],
        capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip())
    return proc.stdout.strip()


# A unique field separator unlikely to appear in contact data.
SEP = "\x1f"
REC = "\x1e"


def dump_existing_contacts():
    """Return a list of dicts for all people: {id, name, phones[], emails[]}.
    Uses AppleScript to emit a delimited stream we parse in Python."""
    script = f'''
    set out to ""
    tell application "Contacts"
        repeat with p in people
            set pid to id of p
            set pname to (name of p as text)
            set phs to ""
            repeat with ph in phones of p
                set phs to phs & (value of ph as text) & "{SEP}"
            end repeat
            set ems to ""
            repeat with em in emails of p
                set ems to ems & (value of em as text) & "{SEP}"
            end repeat
            set out to out & pid & "{SEP}" & pname & "{SEP}" & phs & "{SEP}" & ems & "{REC}"
        end repeat
    end tell
    return out
    '''
    raw = run_osascript(script)
    people = []
    for rec in raw.split(REC):
        if not rec.strip():
            continue
        fields = rec.split(SEP)
        # fields: id, name, phone..., "", email..., "" (variable length)
        # We split deliberately: id, name, then phones up to an empty, then emails.
        pid = fields[0] if len(fields) > 0 else ""
        pname = fields[1] if len(fields) > 1 else ""
        rest = fields[2:]
        # Collect all non-empty tokens, classify by '@' (email) vs not (phone).
        phones, emails = [], []
        for tok in rest:
            tok = tok.strip()
            if not tok:
                continue
            if "@" in tok:
                emails.append(tok)
            else:
                phones.append(tok)
        people.append({
            "id": pid,
            "name": pname,
            "phones": [normalize_phone(x) for x in phones],
            "emails": [normalize_email(x) for x in emails],
            "raw_name": pname,
        })
    return people


def find_match(contact, existing):
    """Return (matched_person | None, confidence). Phone/email = 'definitive';
    name-only = 'name'."""
    cphone = normalize_phone(contact.get("phone", ""))
    cemail = normalize_email(contact.get("email", ""))
    cfirst, clast = name_parts(contact.get("name", ""))

    # Definitive: shared phone or email.
    for p in existing:
        if cphone and cphone in p["phones"]:
            return p, "definitive"
        if cemail and cemail in p["emails"]:
            return p, "definitive"

    # High-confidence name match: same surname + first name equal or initial.
    if clast:
        for p in existing:
            pf, pl = name_parts(p["raw_name"])
            if pl == clast and pf and cfirst and (
                pf == cfirst or pf[0] == cfirst[0]
            ):
                return p, "name"
    return None, None


def applescript_quote(s):
    """Escape a Python string for embedding in AppleScript double quotes."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def create_contact(contact):
    name = applescript_quote(contact.get("name", "").strip())
    first, last = "", ""
    parts = contact.get("name", "").strip().split()
    if len(parts) == 1:
        first = parts[0]
    elif len(parts) > 1:
        first, last = parts[0], " ".join(parts[1:])
    role = contact.get("role", "")
    company = contact.get("company", "")
    note_bits = [b for b in [role, company] if b]
    note = applescript_quote("; ".join(note_bits))
    phone = applescript_quote(contact.get("phone", "").strip())
    email = applescript_quote(contact.get("email", "").strip())

    lines = [f'set newP to make new person with properties {{first name:"{applescript_quote(first)}", last name:"{applescript_quote(last)}"}}']
    if company:
        lines.append(f'set organization of newP to "{applescript_quote(company)}"')
    if note:
        lines.append(f'set note of newP to "{note}"')
    if phone:
        lines.append(f'make new phone at end of phones of newP with properties {{label:"work", value:"{phone}"}}')
    if email:
        lines.append(f'make new email at end of emails of newP with properties {{label:"work", value:"{email}"}}')
    body = "\n        ".join(lines)
    script = f'''
    tell application "Contacts"
        {body}
        set theId to id of newP
        save
        return theId
    end tell
    '''
    return run_osascript(script)


def merge_into_contact(person_id, contact):
    """Add any new phone/email and append role to the note of an existing card."""
    phone = normalize_phone(contact.get("phone", ""))
    email = normalize_email(contact.get("email", ""))
    role = contact.get("role", "")
    actions = []
    raw_phone = applescript_quote(contact.get("phone", "").strip())
    raw_email = applescript_quote(contact.get("email", "").strip())

    cond = []
    if raw_phone:
        cond.append(f'''
        set hasPhone to false
        repeat with ph in phones of thePerson
            if my digitsOnly(value of ph as text) is "{phone}" then set hasPhone to true
        end repeat
        if not hasPhone then make new phone at end of phones of thePerson with properties {{label:"work", value:"{raw_phone}"}}''')
    if raw_email:
        cond.append(f'''
        set hasEmail to false
        repeat with em in emails of thePerson
            if (value of em as text) is "{raw_email}" then set hasEmail to true
        end repeat
        if not hasEmail then make new email at end of emails of thePerson with properties {{label:"work", value:"{raw_email}"}}''')
    if role:
        rq = applescript_quote(role)
        cond.append(f'''
        set existingNote to (note of thePerson as text)
        if existingNote does not contain "{rq}" then
            if existingNote is "" then
                set note of thePerson to "{rq}"
            else
                set note of thePerson to existingNote & "; {rq}"
            end if
        end if''')
    body = "\n".join(cond)
    script = f'''
    on digitsOnly(s)
        set d to ""
        repeat with c in characters of s
            if c is in "0123456789" then set d to d & c
        end repeat
        if (count of d) is 11 and (character 1 of d) is "1" then set d to text 2 thru 11 of d
        return d
    end digitsOnly
    tell application "Contacts"
        set thePerson to first person whose id is "{applescript_quote(person_id)}"
        {body}
        save
    end tell
    '''
    return run_osascript(script)


def ensure_group_and_add(job, person_ids):
    """Create the group if missing, then add the given people to it."""
    g = applescript_quote(job)
    adds = "\n".join(
        f'''        try
            set thePerson to first person whose id is "{applescript_quote(pid)}"
            add thePerson to theGroup
        end try''' for pid in person_ids
    )
    script = f'''
    tell application "Contacts"
        if (count of (groups whose name is "{g}")) is 0 then
            set theGroup to make new group with properties {{name:"{g}"}}
        else
            set theGroup to first group whose name is "{g}"
        end if
{adds}
        save
    end tell
    '''
    return run_osascript(script)


# ----------------------------------------------------------------------------
# Orchestration
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Import a call-sheet PDF into Apple Contacts with dedup/merge.")
    ap.add_argument("pdf", help="Path to the call-sheet PDF")
    ap.add_argument("--job", help="Override job/group name (else taken from sheet)")
    ap.add_argument("--commit", action="store_true", help="Actually write to Contacts (default is dry-run)")
    ap.add_argument("--self-test", action="store_true", help="Verify the Contacts bridge can be read, then exit")
    args = ap.parse_args()

    if args.self_test:
        existing = dump_existing_contacts()
        print(f"Contacts bridge OK. Read {len(existing)} existing contacts.")
        return

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit("Set ANTHROPIC_API_KEY in your environment first.")

    print("Reading PDF...")
    pdf_text = extract_pdf_text(args.pdf)
    print("Parsing with Claude...")
    parsed = call_claude_extract(pdf_text, api_key)
    contacts = parsed.get("contacts", [])
    job = args.job or parsed.get("job") or "Untitled Job"
    print(f"Job: {job}")
    print(f"Parsed {len(contacts)} contacts from the sheet.\n")

    if not contacts:
        sys.exit("No contacts found. Try a different sheet or check the PDF.")

    print("Reading existing Apple Contacts for matching...")
    existing = dump_existing_contacts()
    print(f"({len(existing)} existing contacts loaded)\n")

    to_create, to_merge, needs_review = [], [], []
    for c in contacts:
        match, conf = find_match(c, existing)
        if conf == "definitive":
            to_merge.append((match, c))
        elif conf == "name":
            needs_review.append((match, c))
        else:
            to_create.append(c)

    print("=== PLAN ===")
    print(f"NEW contacts to create: {len(to_create)}")
    for c in to_create:
        print(f"  + {c.get('name','?')}  [{c.get('role','')}]  {c.get('phone','')} {c.get('email','')}")
    print(f"\nMERGE into existing (phone/email match): {len(to_merge)}")
    for m, c in to_merge:
        print(f"  ~ {c.get('name','?')} -> existing '{m['raw_name']}'  (+{c.get('phone','')} {c.get('email','')} role:{c.get('role','')})")
    print(f"\nNAME-ONLY matches needing your review: {len(needs_review)}")
    for m, c in needs_review:
        print(f"  ? sheet '{c.get('name','?')}' might be existing '{m['raw_name']}'  ({c.get('phone','')} {c.get('email','')})")
    print(f"\nAll of the above will be added to group: '{job}'")
    print("============\n")

    if not args.commit:
        print("DRY RUN — nothing was written. Re-run with --commit to apply.")
        if needs_review:
            print("Tip: name-only matches are treated as NEW unless you confirm. "
                  "Re-run with --commit and you'll be prompted for each.")
        return

    affected_ids = []

    # Handle name-only matches interactively at commit time.
    for m, c in needs_review:
        ans = input(f"Merge sheet '{c.get('name')}' into existing '{m['raw_name']}'? [y/N] ").strip().lower()
        if ans == "y":
            to_merge.append((m, c))
        else:
            to_create.append(c)

    for c in to_create:
        try:
            pid = create_contact(c)
            affected_ids.append(pid)
            print(f"Created: {c.get('name')}")
        except RuntimeError as e:
            print(f"FAILED to create {c.get('name')}: {e}")

    for m, c in to_merge:
        try:
            merge_into_contact(m["id"], c)
            affected_ids.append(m["id"])
            print(f"Merged into: {m['raw_name']}")
        except RuntimeError as e:
            print(f"FAILED to merge {c.get('name')}: {e}")

    try:
        ensure_group_and_add(job, affected_ids)
        print(f"\nGroup '{job}' updated with {len(affected_ids)} contacts.")
    except RuntimeError as e:
        print(f"FAILED to update group: {e}")

    print("\nDone.")


if __name__ == "__main__":
    main()
