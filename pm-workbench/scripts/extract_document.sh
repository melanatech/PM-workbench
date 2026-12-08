#!/usr/bin/env bash
# Extract plain text from a document into a sibling .txt file.
#
# Usage: scripts/extract_document.sh <path> [--formulas]
# Output: <path-without-ext>.extracted.txt (printed as the last line on success)
#
# Supported (best-effort, macOS-first):
#   .txt .md .csv .tsv     — copy through
#   .doc .docx .rtf .rtfd .odt — textutil
#   .html .htm             — visible text + static JS data fallback
#   .pdf                  — pdftotext if installed, else PDFKit via swift
#   .xlsx .xlsm           — scripts/extract_xlsx.py (stdlib; cell text as TSV per sheet)
#                         — pass --formulas to also dump formula text + cached values
#   .vtt                  — scripts/stream_transcript_parse.py (WebVTT → speaker lines)
#
# Charts / image-only slides are NOT in the text output. For those, also run:
#   scripts/rasterize_pdf.sh <path.pdf>   → <stem>.pages/page-NN.png
# process-inbox and internal-docs-reader Read those PNGs with vision.
# Legacy .xls (BIFF) and password-protected workbooks: re-export as .csv/.xlsx/.pdf.
# Rights-protected .xlsx/.xlsm (sensitivity label, EncryptedPackage): routed to
#   scripts/open_protected_office.py, which opens the file read-only in the PM's signed-in
#   Excel for Mac and writes formulas, values, fills and hidden state under
#   state/protected-office/ (override with PROTECTED_EXTRACT_DIR). Needs Excel running and
#   signed in; large workbooks take minutes.
#
# Exit codes:
#   0 success (path printed)
#   1 usage / missing file
#   2 unsupported or empty extraction — use re-export/paste (message on stderr)
#   3 tool failure (encrypted sensitivity label, corrupt file, etc.)
#
# Do not invent alternate extractors when this returns 0. On 2/3, prefer
# re-export/paste over spinning up new one-off scripts unless the PM asks.
#
set -euo pipefail

FILE="${1:-}"
shift || true
XLSX_EXTRA=()
for arg in "$@"; do
  case "$arg" in
    --formulas) XLSX_EXTRA+=(--formulas) ;;
    -h|--help)
      echo "Usage: $0 <path-to-file> [--formulas]" >&2
      exit 1
      ;;
    *)
      echo "Unknown option: $arg (supported: --formulas)" >&2
      exit 1
      ;;
  esac
done

if [[ -z "$FILE" ]]; then
  echo "Usage: $0 <path-to-file> [--formulas]" >&2
  exit 1
fi
if [[ ! -f "$FILE" ]]; then
  echo "Not a file: $FILE" >&2
  exit 1
fi

abs="$(cd "$(dirname "$FILE")" && pwd)/$(basename "$FILE")"
base="${abs%.*}"
# Avoid clobbering an existing .txt sibling that might be the source itself
out="${base}.extracted.txt"
ext="$(printf '%s' "${abs##*.}" | tr '[:upper:]' '[:lower:]')"

copy_through() {
  cp "$abs" "$out"
  echo "$out"
  exit 0
}

extract_textutil() {
  if ! command -v textutil >/dev/null 2>&1; then
    echo "textutil not found (macOS only for this path)." >&2
    return 3
  fi
  # textutil writes the output path we give it
  if ! textutil -convert txt "$abs" -output "$out" 2>/tmp/pmwb-extract-err.$$; then
    echo "textutil failed for $abs:" >&2
    cat /tmp/pmwb-extract-err.$$ >&2 || true
    rm -f /tmp/pmwb-extract-err.$$
    return 3
  fi
  rm -f /tmp/pmwb-extract-err.$$
  if [[ ! -s "$out" ]]; then
    echo "textutil produced empty text (encrypted/sensitivity-labelled Office files often fail here). Re-export as .txt/.pdf without protection, or paste." >&2
    rm -f "$out"
    return 3
  fi
  echo "$out"
  return 0
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

extract_html() {
  if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 required for HTML extraction. Re-export as .txt/.pdf or paste." >&2
    return 2
  fi
  set +e
  python3 "$SCRIPT_DIR/extract_html.py" "$abs" "$out" 2>/tmp/pmwb-extract-err.$$
  code=$?
  set -e
  if [[ "$code" -ne 0 ]]; then
    cat /tmp/pmwb-extract-err.$$ >&2 || true
    rm -f /tmp/pmwb-extract-err.$$ "$out"
    if [[ "$code" -eq 2 ]]; then
      return 2
    fi
    return 3
  fi
  rm -f /tmp/pmwb-extract-err.$$
  echo "$out"
  return 0
}

extract_protected_xlsx() {
  # Extracts stay under state/ (gitignored): they are commercial data.
  local outdir="${PROTECTED_EXTRACT_DIR:-$SCRIPT_DIR/../state/protected-office}"
  mkdir -p "$outdir"
  set +e
  dest="$(python3 "$SCRIPT_DIR/open_protected_office.py" "$abs" --out "$outdir" 2>/tmp/pmwb-extract-err.$$ | tail -1)"
  code=${PIPESTATUS[0]}
  set -e
  if [[ "$code" -ne 0 ]]; then
    cat /tmp/pmwb-extract-err.$$ >&2 || true
    rm -f /tmp/pmwb-extract-err.$$
    if [[ "$code" -eq 3 ]]; then return 3; fi
    return 2
  fi
  rm -f /tmp/pmwb-extract-err.$$
  python3 -c '
import csv, sys
from pathlib import Path
d, out = Path(sys.argv[1]), Path(sys.argv[2])
csv.field_size_limit(10**9)
cur, lines = None, []
with open(d / "cells.csv", newline="") as f:
    for r in csv.DictReader(f):
        if r["sheet"] != cur:
            cur = r["sheet"]
            lines += ["", "### Sheet: " + cur]
        lines.append(r["address"] + "\t" + r["formula"] + "\t" + r["value"])
out.write_text("\n".join(lines).lstrip("\n") + "\n", encoding="utf-8")
' "$dest" "$out"
  echo "Protected workbook exported through Excel; fills, hidden rows/columns, names and a manifest are in $dest" >&2
  echo "$out"
  return 0
}

extract_xlsx() {
  if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 required for .$ext extract. Re-export as .csv/.pdf or paste." >&2
    return 2
  fi
  # Rights-protected workbook (OLE + EncryptedPackage): open it in the PM's signed-in
  # Excel instead of rejecting it.
  if python3 "$SCRIPT_DIR/open_protected_office.py" "$abs" --detect-only >/dev/null 2>&1; then
    extract_protected_xlsx
    return $?
  fi
  set +e
  # With set -u, an empty array expands unbound — expand only when set.
  python3 "$SCRIPT_DIR/extract_xlsx.py" "$abs" "$out" ${XLSX_EXTRA[@]+"${XLSX_EXTRA[@]}"} 2>/tmp/pmwb-extract-err.$$
  code=$?
  set -e
  if [[ "$code" -ne 0 ]]; then
    cat /tmp/pmwb-extract-err.$$ >&2 || true
    rm -f /tmp/pmwb-extract-err.$$ "$out"
    # extract_xlsx.py uses 2 empty/unsupported, 3 corrupt — pass through
    if [[ "$code" -eq 2 || "$code" -eq 3 ]]; then
      return "$code"
    fi
    return 3
  fi
  rm -f /tmp/pmwb-extract-err.$$
  if [[ ! -s "$out" ]]; then
    echo "Excel extract produced empty text. Re-export as .csv/.pdf or paste." >&2
    rm -f "$out"
    return 2
  fi
  echo "$out"
  return 0
}

extract_vtt() {
  if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 required for .vtt extract. Paste the transcript or re-export." >&2
    return 2
  fi
  set +e
  EXTRACT_SRC="$abs" EXTRACT_DST="$out" PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" \
    python3 -c '
import os, sys
from pathlib import Path
import stream_transcript_parse as stp
src = Path(os.environ["EXTRACT_SRC"])
dst = Path(os.environ["EXTRACT_DST"])
text = src.read_text(encoding="utf-8", errors="replace")
body = stp.parse_vtt(text)
if not body.strip():
    sys.stderr.write("VTT extract produced empty text.\n")
    sys.exit(2)
dst.write_text(body + "\n", encoding="utf-8")
' 2>/tmp/pmwb-extract-err.$$
  code=$?
  set -e
  if [[ "$code" -ne 0 ]]; then
    cat /tmp/pmwb-extract-err.$$ >&2 || true
    rm -f /tmp/pmwb-extract-err.$$ "$out"
    if [[ "$code" -eq 2 || "$code" -eq 3 ]]; then
      return "$code"
    fi
    return 3
  fi
  rm -f /tmp/pmwb-extract-err.$$
  echo "$out"
  return 0
}

extract_pdf() {
  if command -v pdftotext >/dev/null 2>&1; then
    if pdftotext -layout "$abs" "$out" 2>/tmp/pmwb-extract-err.$$; then
      rm -f /tmp/pmwb-extract-err.$$
      if [[ -s "$out" ]]; then
        echo "$out"
        return 0
      fi
    fi
    rm -f /tmp/pmwb-extract-err.$$
  fi
  if ! command -v swift >/dev/null 2>&1; then
    echo "No pdftotext (brew install poppler) and no swift/PDFKit. Re-export PDF text or paste." >&2
    return 2
  fi
  # PDFKit — same approach previously used as a one-off; now kit-owned
  if ! EXTRACT_SRC="$abs" EXTRACT_DST="$out" swift -e '
import Foundation
import PDFKit
let src = ProcessInfo.processInfo.environment["EXTRACT_SRC"]!
let dst = ProcessInfo.processInfo.environment["EXTRACT_DST"]!
guard let doc = PDFDocument(url: URL(fileURLWithPath: src)) else {
  fputs("PDFKit could not open file (encrypted or corrupt?). Re-export or paste.\n", stderr)
  exit(3)
}
var text = ""
for i in 0..<doc.pageCount {
  if let page = doc.page(at: i), let s = page.string {
    text += s
    text += "\n"
  }
}
guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
  fputs("PDFKit extracted no text (scan/image-only PDF?). Use OCR export or paste.\n", stderr)
  exit(3)
}
try text.write(to: URL(fileURLWithPath: dst), atomically: true, encoding: .utf8)
' 2>/tmp/pmwb-extract-err.$$; then
    echo "PDF extract failed for $abs:" >&2
    cat /tmp/pmwb-extract-err.$$ >&2 || true
    rm -f /tmp/pmwb-extract-err.$$ "$out"
    return 3
  fi
  rm -f /tmp/pmwb-extract-err.$$
  echo "$out"
  return 0
}

case "$ext" in
  txt|md|csv|tsv|json|log)
    copy_through
    ;;
  doc|docx|rtf|rtfd|odt|webarchive)
    extract_textutil
    exit $?
    ;;
  html|htm)
    extract_html
    exit $?
    ;;
  pdf)
    extract_pdf
    exit $?
    ;;
  xlsx|xlsm)
    extract_xlsx
    exit $?
    ;;
  vtt)
    extract_vtt
    exit $?
    ;;
  ppt|pptx|xls|key|pages|numbers)
    echo "Unsupported in-kit extract for .$ext. Re-export as .txt/.csv/.pdf (or paste), then re-run process-inbox." >&2
    exit 2
    ;;
  *)
    echo "Unknown extension .$ext. Try re-export as .txt/.pdf or paste." >&2
    exit 2
    ;;
esac
