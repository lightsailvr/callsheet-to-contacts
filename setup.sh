#!/bin/bash
# setup.sh — one-time setup on your Mac for the call-sheet importer.
# Run:  bash setup.sh

set -e

INSTALL_DIR="$HOME/.callsheet-contacts"
echo "Installing call-sheet contact importer to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
cp callsheet_contacts.py "$INSTALL_DIR/"

# --- Dependencies -----------------------------------------------------------
echo
echo "Checking dependencies..."
if ! command -v pdftotext >/dev/null 2>&1; then
  echo "  pdftotext not found. Install with:  brew install poppler"
  echo "  (or the tool will fall back to PyPDF2: pip3 install PyPDF2)"
else
  echo "  pdftotext: OK"
fi
python3 --version >/dev/null 2>&1 && echo "  python3: OK"

# --- API key ----------------------------------------------------------------
echo
if [ -z "$ANTHROPIC_API_KEY" ]; then
  echo "IMPORTANT: add your API key to your shell profile, e.g.:"
  echo '  echo '"'"'export ANTHROPIC_API_KEY="sk-ant-..."'"'"' >> ~/.zshrc'
  echo "  then: source ~/.zshrc"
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

echo
echo "Setup complete."
echo "Run the self-test (grants Contacts permission, reads only):"
echo "  python3 $INSTALL_DIR/callsheet_contacts.py --self-test dummy.pdf"
echo
echo "Then import a sheet:"
echo "  $INSTALL_DIR/import-callsheet ~/Desktop/callsheet.pdf"
echo
echo "To make it tappable, see the Shortcuts/Quick Action instructions."
