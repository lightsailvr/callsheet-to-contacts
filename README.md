# Call Sheet → Contacts

Turn a film-set call-sheet PDF into clean, deduplicated Apple Contacts —
automatically grouped by the job you worked on together.

Point it at a call sheet, and it will:

1. Read the PDF and extract every name, role, phone, and email.
2. Parse the messy layout into structured data using the Claude API.
3. Match each person against your existing Apple Contacts.
4. **Merge** new info into people you already know (you work with the same
   crew a lot) instead of creating duplicates.
5. Add everyone to a Contacts **group named after the job**.

It is **safe by default**: every run is a dry run that prints exactly what it
would do. Nothing is written to your address book until you pass `--commit`.

---

## Requirements

- **macOS** — writing to Contacts uses AppleScript, which is Mac-only.
- **Python 3.9+** (ships with macOS).
- **An Anthropic API key** — set as `ANTHROPIC_API_KEY`.
- **`pdftotext`** (recommended) via `brew install poppler`.
  Falls back to `PyPDF2` (`pip3 install PyPDF2`) if `pdftotext` is absent.

---

## Installation

```bash
git clone <your-repo-url> callsheet-to-contacts
cd callsheet-to-contacts
bash setup.sh
```

`setup.sh` copies the tool to `~/.callsheet-contacts/`, checks dependencies,
and creates an `import-callsheet` helper command.

Add your API key to your shell profile:

```bash
echo 'export ANTHROPIC_API_KEY="sk-ant-..."' >> ~/.zshrc
source ~/.zshrc
```

### Grant Contacts permission (one time)

Run the self-test. It only **reads** your contacts and exits:

```bash
python3 ~/.callsheet-contacts/callsheet_contacts.py --self-test dummy.pdf
```

macOS will prompt to let your terminal control Contacts. Approve it. You'll
see something like `Contacts bridge OK. Read 412 existing contacts.`

---

## Usage

### Quick way (recommended)

```bash
~/.callsheet-contacts/import-callsheet ~/Desktop/callsheet.pdf
```

This prints the plan, then asks before applying anything.

### Manual control

```bash
# Dry run — shows the plan, writes nothing
python3 ~/.callsheet-contacts/callsheet_contacts.py callsheet.pdf

# Apply changes (prompts you on any uncertain name-only matches)
python3 ~/.callsheet-contacts/callsheet_contacts.py callsheet.pdf --commit

# Override the group name instead of using the one detected on the sheet
python3 ~/.callsheet-contacts/callsheet_contacts.py callsheet.pdf --job "Acme S2 Reshoots" --commit
```

### Make it tappable (Quick Action)

1. Open **Shortcuts** → new shortcut.
2. Set it to **Receive PDFs from Quick Actions**.
3. Add a **Run Shell Script** action:
   `$HOME/.callsheet-contacts/import-callsheet "$1"`
4. Enable **Use as Quick Action** and **Finder**.

Now right-click any call-sheet PDF → **Quick Actions** → your shortcut.

> Note: Shortcuts can't show the interactive confirmation prompt. For a true
> one-tap flow, point the Quick Action at the script with `--commit` once you
> trust it, or keep using Terminal when you want the per-match prompts.

---

## How matching works

A person on the sheet is considered the **same** as an existing contact when:

- **Definitive** — they share a normalized phone number or email address.
  These are merged automatically.
- **Name-only** — same surname plus a matching first name or initial, but no
  shared phone/email. These are **flagged for your confirmation** at commit
  time, so two different people are never silently merged.
- **No match** — created as a new contact.

Phone numbers are normalized US-style (a leading country `1` is dropped), so
`+1 (555) 123-4567`, `555.123.4567`, and `15551234567` all compare equal.

### What "merge" changes

When merging into an existing card, the tool only **adds**:

- a new phone or email not already present, and
- the role/company appended to the **Notes** field (e.g. `Gaffer; Best Boy`),
  building a history of how you've worked with someone across jobs.

It never overwrites or deletes existing data.

---

## Roadmap / ideas

- International phone normalization (currently US-centric).
- Option to write role to a custom field instead of Notes.
- CSV/vCard export alongside the direct Contacts write.
- Optional review UI for name-only matches.

---

## Project layout

```
callsheet-to-contacts/
├── callsheet_contacts.py   # the tool
├── setup.sh                # one-time installer + wrapper command
├── README.md
├── LICENSE
└── .gitignore
```

## License

MIT — see [LICENSE](LICENSE).
