# Call Sheet → Contacts

Turn a film-set call-sheet PDF into clean, deduplicated Apple Contacts —
automatically grouped by the job you worked on together.

Point it at a call sheet, and it will:

1. Read the PDF and extract every name, role, phone, and email.
2. Parse the messy layout into structured data using a local, OpenAI-compatible
   LLM (e.g. Qwen via llama.cpp) — no data leaves your network.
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
- **A reachable LLM server** — an OpenAI-compatible `/v1/chat/completions`
  endpoint (llama.cpp, vLLM, Ollama, LM Studio, ...). Defaults to a local server
  at `http://localhost:8080/v1`; set `LLM_BASE_URL` to point at a remote or
  Tailscale host. The server's API key goes in `LLM_API_KEY`; `setup.sh` prompts
  for both.
- **`pdftotext`** (recommended) via `brew install poppler`.
  Falls back to `PyPDF2` (`pip3 install PyPDF2`) if `pdftotext` is absent.
  (`.txt` call sheets need neither.)

### Configuring the LLM backend

All three are environment variables with sensible defaults — override only if
your server differs:

| Variable       | Default                              | Purpose                          |
| -------------- | ------------------------------------ | -------------------------------- |
| `LLM_BASE_URL` | `http://localhost:8080/v1`           | OpenAI-compatible base URL       |
| `LLM_MODEL`    | `Qwen3.6-35B-A3B-Q8_0.gguf`          | model id the server advertises   |
| `LLM_API_KEY`  | _(none)_                             | bearer token for the server      |

---

## Installation

```bash
git clone <your-repo-url> callsheet-to-contacts
cd callsheet-to-contacts
bash setup.sh
```

`setup.sh` copies the tool to `~/.callsheet-contacts/`, checks dependencies
(offering to `brew install poppler`), **prompts once for your `LLM_API_KEY`**
and saves it to `~/.zshrc`, bundles a dummy call sheet, and runs a live LLM
check. Reload your shell afterward so the key is available:

```bash
source ~/.zshrc
```

---

## Verify it works (before touching your contacts)

**1. Check the LLM backend** — sends a built-in sample call sheet. No PDF, no
PDF toolchain, no Contacts access:

```bash
python3 ~/.callsheet-contacts/callsheet_contacts.py --check-llm
```

You should see structured JSON and `OK — the LLM returned valid JSON ...`.

**2. Dry-run on the bundled dummy sheet** — runs the whole pipeline but writes
nothing:

```bash
python3 ~/.callsheet-contacts/callsheet_contacts.py ~/.callsheet-contacts/docs/sample-callsheet.txt
# or the PDF (needs poppler):
python3 ~/.callsheet-contacts/callsheet_contacts.py ~/.callsheet-contacts/docs/sample-callsheet.pdf
```

**3. Grant Contacts permission** — the self-test only **reads** and exits:

```bash
python3 ~/.callsheet-contacts/callsheet_contacts.py --self-test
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

### Right-click a PDF (Finder Quick Action)

`setup.sh` offers to install a Finder Quick Action. Once installed, right-click
any PDF → **Quick Actions** → **Add Callsheet to Contacts**. It opens Terminal
running the importer, so you still get the dry-run plan and the
safe-by-default confirmation before anything is written.

The action lives at
`~/Library/Services/Add Callsheet to Contacts.workflow`. If it doesn't show up
right away, enable it under **System Settings → Keyboard → Keyboard Shortcuts →
Services → Files and Folders** (or **Privacy & Security → Extensions →
Finder**). To remove it, just delete that `.workflow` bundle.

> The first time you trigger it, macOS will ask permission for the action to
> control Terminal — approve it once.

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
├── callsheet_contacts.py       # the tool
├── setup.sh                    # one-time installer + wrapper command
├── docs/
│   ├── sample-callsheet.txt    # dummy sheet for testing (no poppler needed)
│   └── sample-callsheet.pdf    # dummy sheet as a real PDF
├── README.md
├── LICENSE
└── .gitignore
```

## License

MIT — see [LICENSE](LICENSE).
