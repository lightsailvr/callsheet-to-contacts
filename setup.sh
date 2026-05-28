#!/bin/bash
# setup.sh — one-time setup on your Mac for the call-sheet importer.
# Run:  bash setup.sh

set -e

INSTALL_DIR="$HOME/.callsheet-contacts"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
PROFILE="$HOME/.zshrc"
DEFAULT_BASE_URL="http://localhost:8080/v1"

echo "Installing call-sheet contact importer to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR/docs"
cp "$SRC_DIR/callsheet_contacts.py" "$INSTALL_DIR/"
# Bundle the dummy call sheet so you can test before touching real contacts.
[ -f "$SRC_DIR/docs/sample-callsheet.pdf" ] && cp "$SRC_DIR/docs/sample-callsheet.pdf" "$INSTALL_DIR/docs/"
[ -f "$SRC_DIR/docs/sample-callsheet.txt" ] && cp "$SRC_DIR/docs/sample-callsheet.txt" "$INSTALL_DIR/docs/"

# --- Dependencies -----------------------------------------------------------
echo
echo "Checking dependencies..."
if python3 --version >/dev/null 2>&1; then
  echo "  python3: OK"
else
  echo "  python3 not found — install it (it normally ships with macOS)."
  exit 1
fi

if command -v pdftotext >/dev/null 2>&1; then
  echo "  pdftotext: OK"
else
  echo "  pdftotext: not found (needed to read PDFs; .txt sheets work without it)."
  if command -v brew >/dev/null 2>&1; then
    read -r -p "  Install poppler with Homebrew now? [y/N] " yn
    if [ "$yn" = "y" ] || [ "$yn" = "Y" ]; then
      brew install poppler
    else
      echo "  Skipped. Run 'brew install poppler' later, or use .txt call sheets."
    fi
  else
    echo "  Homebrew not found. Install poppler later (brew install poppler)."
  fi
fi

# --- LLM server / API key ---------------------------------------------------
echo
echo "LLM backend: any OpenAI-compatible /v1 server (llama.cpp, vLLM, Ollama, LM Studio...)."
if [ -n "$LLM_BASE_URL" ] || grep -q "LLM_BASE_URL" "$PROFILE" 2>/dev/null; then
  echo "  LLM_BASE_URL already configured — leaving it as is."
else
  read -r -p "  LLM server base URL [$DEFAULT_BASE_URL]: " URL
  URL="${URL:-$DEFAULT_BASE_URL}"
  if [ "$URL" != "$DEFAULT_BASE_URL" ]; then
    printf '\n# call-sheet importer: LLM server base URL\nexport LLM_BASE_URL=%q\n' "$URL" >> "$PROFILE"
    export LLM_BASE_URL="$URL"
    echo "  Saved LLM_BASE_URL to $PROFILE"
  fi
fi
if [ -n "$LLM_API_KEY" ] || grep -q "LLM_API_KEY" "$PROFILE" 2>/dev/null; then
  echo "  LLM_API_KEY already configured — leaving it as is."
else
  echo "  This server requires an API key."
  read -r -s -p "  Paste your LLM_API_KEY (input hidden, leave blank to skip): " KEY
  echo
  if [ -n "$KEY" ]; then
    printf '\n# call-sheet importer: local LLM server key\nexport LLM_API_KEY=%q\n' "$KEY" >> "$PROFILE"
    export LLM_API_KEY="$KEY"
    echo "  Saved to $PROFILE"
  else
    echo "  No key entered. Set LLM_API_KEY before running, e.g.:"
    echo "    echo 'export LLM_API_KEY=\"...\"' >> $PROFILE && source $PROFILE"
  fi
fi

# --- Wrapper command --------------------------------------------------------
cat > "$INSTALL_DIR/import-callsheet" <<'EOF'
#!/bin/bash
# Wrapper: dry-run first, then ask before committing.
PDF="$1"
[ -z "$PDF" ] && { echo "Usage: import-callsheet <file.pdf>"; exit 1; }
python3 "$HOME/.callsheet-contacts/callsheet_contacts.py" "$PDF"
echo
read -p "Apply these changes to Apple Contacts? [y/N] " ok
if [ "$ok" = "y" ] || [ "$ok" = "Y" ]; then
  python3 "$HOME/.callsheet-contacts/callsheet_contacts.py" "$PDF" --commit
fi
EOF
chmod +x "$INSTALL_DIR/import-callsheet"

# --- Finder Quick Action (right-click menu) ---------------------------------
# Builds an Automator service in ~/Library/Services so you can right-click a
# PDF in Finder -> Quick Actions -> "Add Callsheet to Contacts". The action
# opens Terminal running the wrapper, so you still see the plan and the
# safe-by-default confirmation before anything is written.
echo
read -r -p "Add the Finder right-click 'Add Callsheet to Contacts' Quick Action? [Y/n] " qa
if [ "$qa" != "n" ] && [ "$qa" != "N" ]; then
  QA_CONTENTS="$HOME/Library/Services/Add Callsheet to Contacts.workflow/Contents"
  rm -rf "$HOME/Library/Services/Add Callsheet to Contacts.workflow"
  mkdir -p "$QA_CONTENTS"

  cat > "$QA_CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>NSServices</key>
	<array>
		<dict>
			<key>NSMenuItem</key>
			<dict>
				<key>default</key>
				<string>Add Callsheet to Contacts</string>
			</dict>
			<key>NSMessage</key>
			<string>runWorkflowAsService</string>
			<key>NSRequiredContext</key>
			<dict>
				<key>NSApplicationIdentifier</key>
				<string>com.apple.finder</string>
			</dict>
			<key>NSSendFileTypes</key>
			<array>
				<string>com.adobe.pdf</string>
			</array>
		</dict>
	</array>
</dict>
</plist>
PLIST

  cat > "$QA_CONTENTS/document.wflow" <<'WFLOW'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>AMApplicationBuild</key>
	<string>521</string>
	<key>AMApplicationVersion</key>
	<string>2.10</string>
	<key>AMDocumentVersion</key>
	<string>2</string>
	<key>actions</key>
	<array>
		<dict>
			<key>action</key>
			<dict>
				<key>AMAccepts</key>
				<dict>
					<key>Container</key>
					<string>List</string>
					<key>Optional</key>
					<true/>
					<key>Types</key>
					<array>
						<string>com.apple.cocoa.string</string>
					</array>
				</dict>
				<key>AMActionVersion</key>
				<string>2.0.3</string>
				<key>AMApplication</key>
				<array>
					<string>Automator</string>
				</array>
				<key>AMParameterProperties</key>
				<dict>
					<key>COMMAND_STRING</key>
					<dict/>
					<key>CheckedForUserDefaultShell</key>
					<dict/>
					<key>inputMethod</key>
					<dict/>
					<key>shell</key>
					<dict/>
					<key>source</key>
					<dict/>
				</dict>
				<key>AMProvides</key>
				<dict>
					<key>Container</key>
					<string>List</string>
					<key>Types</key>
					<array>
						<string>com.apple.cocoa.string</string>
					</array>
				</dict>
				<key>ActionBundlePath</key>
				<string>/System/Library/Automator/Run Shell Script.action</string>
				<key>ActionName</key>
				<string>Run Shell Script</string>
				<key>ActionParameters</key>
				<dict>
					<key>COMMAND_STRING</key>
					<string>TOOL="$HOME/.callsheet-contacts/import-callsheet"
for f in "$@"; do
  /usr/bin/osascript \
    -e 'on run {toolPath, p}' \
    -e 'tell application "Terminal"' \
    -e 'activate' \
    -e 'do script "clear; " &amp; quoted form of toolPath &amp; " " &amp; quoted form of p' \
    -e 'end tell' \
    -e 'end run' \
    "$TOOL" "$f"
done</string>
					<key>CheckedForUserDefaultShell</key>
					<true/>
					<key>inputMethod</key>
					<integer>1</integer>
					<key>shell</key>
					<string>/bin/bash</string>
					<key>source</key>
					<string></string>
				</dict>
				<key>BundleIdentifier</key>
				<string>com.apple.RunShellScript</string>
				<key>CFBundleVersion</key>
				<string>2.0.3</string>
				<key>CanShowSelectedItemsWhenRun</key>
				<false/>
				<key>CanShowWhenRun</key>
				<true/>
				<key>Category</key>
				<array>
					<string>AMCategoryUtilities</string>
				</array>
				<key>Class Name</key>
				<string>RunShellScriptAction</string>
				<key>InputUUID</key>
				<string>11111111-1111-1111-1111-111111111111</string>
				<key>Keywords</key>
				<array>
					<string>Shell</string>
					<string>Script</string>
					<string>Command</string>
					<string>Run</string>
					<string>Unix</string>
				</array>
				<key>OutputUUID</key>
				<string>22222222-2222-2222-2222-222222222222</string>
				<key>UUID</key>
				<string>33333333-3333-3333-3333-333333333333</string>
				<key>UnlocalizedApplications</key>
				<array>
					<string>Automator</string>
				</array>
				<key>arguments</key>
				<dict>
					<key>0</key>
					<dict>
						<key>default value</key>
						<integer>0</integer>
						<key>name</key>
						<string>inputMethod</string>
						<key>required</key>
						<string>0</string>
						<key>type</key>
						<string>0</string>
						<key>uuid</key>
						<string>0</string>
					</dict>
					<key>3</key>
					<dict>
						<key>default value</key>
						<string></string>
						<key>name</key>
						<string>COMMAND_STRING</string>
						<key>required</key>
						<string>0</string>
						<key>type</key>
						<string>0</string>
						<key>uuid</key>
						<string>3</string>
					</dict>
					<key>4</key>
					<dict>
						<key>default value</key>
						<string>/bin/sh</string>
						<key>name</key>
						<string>shell</string>
						<key>required</key>
						<string>0</string>
						<key>type</key>
						<string>0</string>
						<key>uuid</key>
						<string>4</string>
					</dict>
				</dict>
				<key>isViewVisible</key>
				<integer>1</integer>
				<key>location</key>
				<string>309.000000:253.000000</string>
				<key>nibPath</key>
				<string>/System/Library/Automator/Run Shell Script.action/Contents/Resources/Base.lproj/main.nib</string>
			</dict>
			<key>isViewVisible</key>
			<integer>1</integer>
		</dict>
	</array>
	<key>connectors</key>
	<dict/>
	<key>workflowMetaData</key>
	<dict>
		<key>applicationBundleIDsByPath</key>
		<dict/>
		<key>applicationPaths</key>
		<array/>
		<key>inputTypeIdentifier</key>
		<string>com.apple.Automator.fileSystemObject</string>
		<key>outputTypeIdentifier</key>
		<string>com.apple.Automator.nothing</string>
		<key>presentationMode</key>
		<integer>11</integer>
		<key>processesInput</key>
		<integer>0</integer>
		<key>serviceApplicationBundleID</key>
		<string>com.apple.finder</string>
		<key>serviceApplicationPath</key>
		<string>/System/Library/CoreServices/Finder.app</string>
		<key>serviceInputTypeIdentifier</key>
		<string>com.apple.Automator.fileSystemObject</string>
		<key>serviceOutputTypeIdentifier</key>
		<string>com.apple.Automator.nothing</string>
		<key>serviceProcessesInput</key>
		<integer>0</integer>
		<key>systemImageName</key>
		<string>NSActionTemplate</string>
		<key>useAutomaticInputType</key>
		<integer>0</integer>
		<key>workflowTypeIdentifier</key>
		<string>com.apple.Automator.servicesMenu</string>
	</dict>
</dict>
</plist>
WFLOW

  # Register the new service so it shows up without a logout.
  /System/Library/CoreServices/pbs -flush 2>/dev/null || true
  echo "  Installed Quick Action: right-click a PDF -> Quick Actions ->"
  echo "  \"Add Callsheet to Contacts\"."
  echo "  (If it doesn't appear, enable it under System Settings ->"
  echo "   Keyboard -> Keyboard Shortcuts -> Services -> Files and Folders,"
  echo "   or Privacy & Security -> Extensions -> Finder.)"
fi

# --- Live LLM smoke test ----------------------------------------------------
echo
echo "Verifying the LLM backend (sends a built-in sample; touches no contacts)..."
if [ -n "$LLM_API_KEY" ]; then
  python3 "$INSTALL_DIR/callsheet_contacts.py" --check-llm \
    || echo "  LLM check failed — see the message above. Fix and re-run --check-llm."
else
  echo "  Skipped (no LLM_API_KEY in this shell)."
fi

# --- Next steps -------------------------------------------------------------
echo
echo "Setup complete. Recommended order:"
echo
echo "  1) Reload your shell so the key is available everywhere:"
echo "       source $PROFILE"
echo
echo "  2) Verify the LLM (no contacts touched):"
echo "       python3 $INSTALL_DIR/callsheet_contacts.py --check-llm"
echo
echo "  3) Dry-run on the bundled dummy call sheet (no contacts touched):"
echo "       python3 $INSTALL_DIR/callsheet_contacts.py $INSTALL_DIR/docs/sample-callsheet.txt"
echo "       (PDF version: $INSTALL_DIR/docs/sample-callsheet.pdf — needs poppler)"
echo
echo "  4) Grant Contacts permission (reads only, writes nothing):"
echo "       python3 $INSTALL_DIR/callsheet_contacts.py --self-test"
echo
echo "  5) When you're happy, import for real — from Terminal:"
echo "       $INSTALL_DIR/import-callsheet ~/Desktop/callsheet.pdf"
echo "     ...or just right-click a PDF in Finder ->"
echo "       Quick Actions -> \"Add Callsheet to Contacts\"."
