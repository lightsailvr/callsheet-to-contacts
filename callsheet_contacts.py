#!/usr/bin/env python3
"""
callsheet_contacts.py
---------------------
Parse a film-set call-sheet PDF and import its contacts into Apple Contacts,
deduplicating and merging against the existing address book, and grouping
everyone under the job name.

Pipeline:
  1. Extract text from the PDF (pdftotext if available, else PyPDF2 fallback).
  2. Send text to a local OpenAI-compatible LLM (e.g. Qwen via llama.cpp),
     which returns structured JSON contacts.
  3. For each parsed contact, query Apple Contacts (AppleScript) for matches
     on normalized phone / email, or a high-confidence name match.
  4. Merge new info into existing cards, or create new cards.
  5. Ensure a group named after the job exists; add everyone to it.

Safe by default: runs in DRY-RUN mode and only prints intended changes.
Pass --commit to actually write to Contacts.

Requires: macOS (for the Contacts write step), python3, and a reachable
LLM server. Configure it with the LLM_BASE_URL / LLM_MODEL / LLM_API_KEY
environment variables (run setup.sh to set these up once).
"""

import argparse
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------

# LLM backend — any OpenAI-compatible /chat/completions endpoint (llama.cpp,
# vLLM, Ollama, LM Studio, ...). Defaults to a local server on localhost; point
# LLM_BASE_URL at a remote/Tailscale host if yours lives elsewhere. Override any
# of these via environment variables; nothing here is secret except
# LLM_API_KEY, which must come from the environment.
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:8080/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "Qwen3.6-35B-A3B-Q8_0.gguf")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_TIMEOUT = int(os.environ.get("LLM_TIMEOUT", "300"))  # local 35B can be slow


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
        sys.exit(f"File not found: {path}")
    # Plain-text call sheets: read directly. Handy for testing the pipeline
    # without a PDF toolchain installed.
    if path.lower().endswith(".txt"):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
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
# Step 2: LLM — structured extraction (OpenAI-compatible chat completions)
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
    "person appears twice, include them once.\n"
    # Soft switch that tells Qwen 3 to skip its <think> monologue. Belt and
    # suspenders alongside chat_template_kwargs below, in case the server's
    # template doesn't honor that flag.
    "/no_think"
)

# A tiny built-in call sheet used by --check-llm to verify the backend end to
# end without needing a PDF, a PDF toolchain, or Contacts access.
SAMPLE_CALLSHEET = """\
PRODUCTION: Neon Harbor - Day 14 of 28
Shoot Date: 2026-06-02   Location: Pier 70, San Francisco

CREW
Director ............ Maya Lindqvist   415-555-0142    maya@neonharbor.tv
1st AD .............. Tom Boyd          (415) 555-0178  tboyd@neonharbor.tv
DP .................. Raj Patel         +1 415 555 0199 raj.patel@lenswork.co
Gaffer .............. Chris O'Donnell   4155550133
Sound Mixer ......... Dana Whitfield    415.555.0150    dana@clearaudio.io
"""


class _Progress:
    """A 'still working' indicator for the blocking LLM request. A local 35B
    model can take many seconds, so we poll a spinner + elapsed clock on its own
    thread. Animates only on a TTY; everything goes to stderr so piped stdout
    (e.g. the --check-llm JSON) stays clean."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, message, done_label=None):
        self.message = message
        # Printed on success as "{done_label} in Xs"; nothing if None.
        self.done_label = done_label
        self._stop = threading.Event()
        self._thread = None
        self._start = 0.0

    def __enter__(self):
        self._start = time.monotonic()
        if sys.stderr.isatty():
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        else:
            sys.stderr.write(self.message + "...\n")
            sys.stderr.flush()
        return self

    def _run(self):
        for frame in itertools.cycle(self.FRAMES):
            if self._stop.is_set():
                return
            elapsed = int(time.monotonic() - self._start)
            sys.stderr.write(f"\r{frame} {self.message}... {elapsed}s")
            sys.stderr.flush()
            self._stop.wait(0.12)

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        if self._thread:
            self._thread.join()
            sys.stderr.write("\r\033[K")  # clear the spinner line
            sys.stderr.flush()
        if exc_type is None and self.done_label:
            sys.stderr.write(f"{self.done_label} in {time.monotonic() - self._start:.1f}s\n")
            sys.stderr.flush()
        return False


def _strip_to_json(text):
    """Pull a JSON object out of a raw model reply. Local models are messier
    than a hosted API: they may wrap output in <think>...</think> reasoning
    blocks (Qwen), fence it in markdown, or add stray prose around it."""
    if not text:
        sys.exit("LLM returned an empty response.")
    # Drop Qwen-style reasoning blocks, then markdown code fences.
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"```(?:json)?", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Fallback: take the outermost { ... } span.
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    sys.exit("LLM did not return valid JSON. Raw output:\n" + text)


def call_llm_extract(pdf_text):
    if not LLM_API_KEY:
        sys.exit("Set LLM_API_KEY in your environment first "
                 "(run setup.sh to configure it once).")
    body = {
        "model": LLM_MODEL,
        "max_tokens": 8192,
        "temperature": 0,
        # Disable Qwen 3 "thinking": its <think> monologue can eat the whole
        # token budget and leave `content` empty. llama.cpp reads this when
        # started with --jinja; harmless (ignored) otherwise.
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": EXTRACTION_SYSTEM},
            {"role": "user",
             "content": "Call sheet text follows:\n\n" + pdf_text[:120000]},
        ],
    }
    req = urllib.request.Request(
        LLM_BASE_URL + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "authorization": "Bearer " + LLM_API_KEY,
        },
        method="POST",
    )
    try:
        with _Progress("Waiting for the LLM", done_label="LLM responded"):
            with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        sys.exit(f"LLM server error {e.code}: {detail}")
    except urllib.error.URLError as e:
        sys.exit(f"Could not reach LLM server at {LLM_BASE_URL} ({e}).\n"
                 "Is Tailscale up and the server running? Check with:\n"
                 f"  curl {LLM_BASE_URL}/models")
    try:
        choice = data["choices"][0]
        msg = choice["message"]
    except (KeyError, IndexError, TypeError):
        sys.exit("Unexpected response shape from LLM server:\n"
                 + json.dumps(data)[:2000])
    # Prefer the normal answer; some servers route a model's reasoning into a
    # separate `reasoning_content` field, so fall back to it if content is bare.
    text = (msg.get("content") or "").strip() or (msg.get("reasoning_content") or "")
    if not text.strip() and choice.get("finish_reason") == "length":
        sys.exit("LLM hit its token limit before answering — it was probably "
                 "'thinking'. This tool asks the server to disable thinking; if "
                 "yours ignores that, raise the server's output token limit.")
    return _strip_to_json(text)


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

    Performance note: the obvious approach — loop over `people` and read each
    person's id/name/phones/emails — costs one Apple Event PER property access,
    i.e. thousands of round-trips on a real address book, which can take minutes
    and is why this step looked hung. Instead we fetch each field in BULK
    (`id of every person`, `value of phones of every person`, …): a handful of
    Apple Events total. Stitching the parallel lists into the delimited stream
    happens inside AppleScript but in-process (no round-trips), so it's fast.

    We grab a quick count first (to show scale + force the permission prompt at
    the cheap step) and run the heavy fetch under a live elapsed timer."""
    try:
        count = run_osascript('tell application "Contacts" to get count of people')
    except RuntimeError:
        count = "?"
    label = count if count.isdigit() else "all"
    # Bulk-fetch each field, sanity-check the lists line up per person, then zip
    # them into `id SEP name SEP phone… SEP email…` rows joined by REC. The
    # missing-value guards cover org-only cards (no name) and people with no
    # phones/emails, which would otherwise break the `as text` coercion.
    script = f'''
    tell application "Contacts"
        set theIds to id of every person
        set theNames to name of every person
        set thePhones to value of phones of every person
        set theEmails to value of emails of every person
    end tell
    set n to count of theIds
    if (count of theNames) is not n or (count of thePhones) is not n or (count of theEmails) is not n then
        error "contacts bulk read misaligned"
    end if
    set rowList to {{}}
    set AppleScript's text item delimiters to "{SEP}"
    repeat with i from 1 to n
        set nm to item i of theNames
        if nm is missing value then set nm to ""
        set phs to item i of thePhones
        if phs is missing value then set phs to {{}}
        set ems to item i of theEmails
        if ems is missing value then set ems to {{}}
        set tokenList to {{(item i of theIds) as text, nm as text}} & phs & ems
        set end of rowList to (tokenList as text)
    end repeat
    set AppleScript's text item delimiters to "{REC}"
    return rowList as text
    '''
    with _Progress(f"Reading {label} Apple Contacts (large address books take a bit)",
                   done_label=f"Read {label} Apple Contacts"):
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


def create_contact(contact, job):
    """Create a new person and add them to the job group in one pass. Returns
    (id, in_group). The contact data is saved BEFORE the group add, so a
    cross-account group-add failure never loses the created card."""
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
    g = applescript_quote(job)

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
    # Save the card first, THEN add to the group. The group lives in the default
    # Contacts account; adding a person from a different account silently can't
    # be done, so we wrap it in a try and report INGROUP/GROUPFAIL instead of
    # hiding the outcome (this is the bug that left most of a group empty).
    script = f'''
    tell application "Contacts"
        {body}
        set theId to id of newP
        save
        set grp to "GROUPFAIL"
        try
            add newP to (first group whose name is "{g}")
            save
            set grp to "INGROUP"
        end try
        return theId & "{SEP}" & grp
    end tell
    '''
    out = run_osascript(script)
    pid, _, status = out.partition(SEP)
    return pid, (status == "INGROUP")


def merge_into_contact(person_id, contact, job):
    """Add any new phone/email and append role to the note of an existing card,
    then add them to the job group. Returns in_group (bool). Data is saved
    before the group add so a cross-account group-add failure can't lose it."""
    phone = normalize_phone(contact.get("phone", ""))
    email = normalize_email(contact.get("email", ""))
    role = contact.get("role", "")
    g = applescript_quote(job)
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
        set grp to "GROUPFAIL"
        try
            add thePerson to (first group whose name is "{g}")
            save
            set grp to "INGROUP"
        end try
        return grp
    end tell
    '''
    return run_osascript(script) == "INGROUP"


def ensure_group(job):
    """Create the job group if it doesn't exist yet (idempotent, matched by
    name). Created in the default Contacts account — AppleScript can't target a
    specific account, so group membership only works for people in that same
    account."""
    g = applescript_quote(job)
    script = f'''
    tell application "Contacts"
        if (count of (groups whose name is "{g}")) is 0 then
            make new group with properties {{name:"{g}"}}
        end if
        save
    end tell
    '''
    run_osascript(script)


def group_member_count(job):
    """How many people are actually in the job group (for post-commit verify)."""
    g = applescript_quote(job)
    script = f'''
    tell application "Contacts"
        if (count of (groups whose name is "{g}")) is 0 then return "0"
        return (count of people of (first group whose name is "{g}")) as text
    end tell
    '''
    return run_osascript(script)


# ----------------------------------------------------------------------------
# Orchestration
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Import a call-sheet PDF into Apple Contacts with dedup/merge.")
    ap.add_argument("pdf", nargs="?", help="Path to the call-sheet PDF (or .txt)")
    ap.add_argument("--job", help="Override job/group name (else taken from sheet)")
    ap.add_argument("--commit", action="store_true", help="Actually write to Contacts (default is dry-run)")
    ap.add_argument("--self-test", action="store_true", help="Verify the Contacts bridge can be read, then exit")
    ap.add_argument("--check-llm", action="store_true", help="Verify the LLM backend on a built-in sample (no PDF/Contacts), then exit")
    args = ap.parse_args()

    if args.check_llm:
        print(f"Endpoint: {LLM_BASE_URL}/chat/completions")
        print(f"Model:    {LLM_MODEL}")
        print("Sending a built-in sample call sheet "
              "(no PDF, no Contacts access)...\n")
        parsed = call_llm_extract(SAMPLE_CALLSHEET)
        print(json.dumps(parsed, indent=2, ensure_ascii=False))
        n = len(parsed.get("contacts", []))
        print(f"\nOK — the LLM returned valid JSON with {n} contacts. "
              "The backend is working.")
        return

    if args.self_test:
        existing = dump_existing_contacts()
        print(f"Contacts bridge OK. Read {len(existing)} existing contacts.")
        return

    if not args.pdf:
        ap.error("a call-sheet PDF (or .txt) path is required")

    print("Reading PDF...")
    pdf_text = extract_pdf_text(args.pdf)
    print(f"Parsing with local LLM ({LLM_MODEL})...")
    parsed = call_llm_extract(pdf_text)
    contacts = parsed.get("contacts", [])
    job = args.job or parsed.get("job") or "Untitled Job"
    print(f"Job: {job}")
    print(f"Parsed {len(contacts)} contacts from the sheet.\n")

    if not contacts:
        sys.exit("No contacts found. Try a different sheet or check the PDF.")

    existing = dump_existing_contacts()
    print()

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

    # Create the group up front so create/merge can add to it inline.
    try:
        ensure_group(job)
    except RuntimeError as e:
        sys.exit(f"Couldn't create group '{job}': {e}")

    not_grouped = []
    for c in to_create:
        try:
            pid, grouped = create_contact(c, job)
            affected_ids.append(pid)
            if not grouped:
                not_grouped.append(c.get("name", "?"))
            print(f"Created: {c.get('name')}"
                  + ("" if grouped else "   (NOT added to group — different account)"))
        except RuntimeError as e:
            print(f"FAILED to create {c.get('name')}: {e}")

    for m, c in to_merge:
        try:
            grouped = merge_into_contact(m["id"], c, job)
            affected_ids.append(m["id"])
            if not grouped:
                not_grouped.append(c.get("name", "?"))
            print(f"Merged into: {m['raw_name']}"
                  + ("" if grouped else "   (NOT added to group — different account)"))
        except RuntimeError as e:
            print(f"FAILED to merge {c.get('name')}: {e}")

    # Verify against the live group rather than trusting per-add bookkeeping.
    try:
        print(f"\nGroup '{job}' now has {group_member_count(job)} member(s).")
    except RuntimeError as e:
        print(f"\n(Couldn't read back group membership: {e})")
    if not_grouped:
        print(f"\n{len(not_grouped)} contact(s) were saved but could NOT be added "
              f"to the group: {', '.join(not_grouped)}")
        print("This happens when a contact lives in a different Contacts account "
              "than the group. AppleScript always creates the group in your "
              "DEFAULT account, so to group everyone, set Contacts → Settings → "
              "General → Default Account to the account holding these contacts "
              "(usually iCloud), then re-run.")

    print("\nDone.")


if __name__ == "__main__":
    main()
