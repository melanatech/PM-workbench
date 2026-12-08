#!/usr/bin/env python3
"""Open a rights-protected Excel workbook in the PM's signed-in Excel for Mac and
export what is in it to local CSVs.

Why: workbooks with a sensitivity label / DRM (an OLE container that holds an
EncryptedPackage stream) cannot be read by openpyxl or extract_xlsx.py, and
"Save As" keeps the protection, so there is no decrypted copy. Excel itself, signed
in as the PM, can open them read-only. This script drives Excel through osascript
and writes the contents to disk.

Stdlib only. Needs Microsoft Excel for Mac, signed in, with permission on the file.

Usage:
  open_protected_office.py <workbook> --detect-only
  open_protected_office.py <workbook> --out <dir> [--sheets "A,B"] [--keep-open]

Writes into <dir>/<workbook-stem>/ :
  cells.csv      sheet, address, row, col, formula, value, fill_rgb, row_hidden, col_hidden
                 (one row per non-empty used cell; formula is blank for constants)
  fills.csv      sheet, range, rgb   (every uniform filled block, including empty cells)
  hidden.csv     sheet, kind(row|column), range
  sheets.csv     sheet, state (visible/hidden/very hidden), used_range, rows, cols
  names.csv      name, refers_to, visible
  manifest.json  per-sheet cell counts, formula counts, fill blocks, hidden counts,
                 has_vb_project, macro sheets, and anything that could not be read
Extracts are commercial data: keep <dir> under state/ (gitignored). Do not copy
them into tracked files.

Exit codes:
  0 exported (or --detect-only and the file is protected)
  1 usage / missing file
  2 file is not protected (use scripts/extract_document.sh normally)
  3 Excel opened the file but the export failed or was blocked (message on stderr)
  4 Excel for Mac is not installed or not signed in / cannot open the file. The
    Chrome fallback (Excel Online in the PM's Chrome through the user-chrome-devtools
    MCP namespace) is an agent step, not scriptable from here.

Known limit: VBA module names are not exposed to AppleScript/JXA on Mac. The
manifest records has_vb_project and says so; it does not claim module names.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path

OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
# OLE directory names are UTF-16LE
MARKERS = ("EncryptedPackage", "DRMEncryptedTransform", "DRMContent", "\x06DataSpaces")
MIXED_CI = -2147000000  # Excel returns about -2147352572 for a mixed colour index


def is_protected(path: Path) -> bool:
    data = path.read_bytes()
    if data[:8] != OLE_MAGIC:
        return False
    return any(m.encode("utf-16le") in data for m in MARKERS[:3])


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def col_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def parse_addr(addr: str) -> tuple[int, int, int, int]:
    a = addr.replace("$", "")
    m = re.match(r"^([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?$", a)
    if not m:
        raise ValueError(f"bad address {addr}")
    c1, r1 = col_number(m.group(1)), int(m.group(2))
    c2 = col_number(m.group(3)) if m.group(3) else c1
    r2 = int(m.group(4)) if m.group(4) else r1
    return r1, c1, r2, c2


def osa(script: str, lang: str | None = None, timeout: int = 1800) -> str:
    cmd = ["osascript"]
    if lang:
        cmd += ["-l", lang]
    cmd += ["-e", script] if lang is None else ["-e", script]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or "osascript failed")
    return p.stdout.rstrip("\n")


def excel_installed() -> bool:
    return Path("/Applications/Microsoft Excel.app").exists()


def open_in_excel(path: Path) -> str:
    """Open read-only. Returns the workbook name Excel reports."""
    script = f'''
with timeout of 900 seconds
tell application "Microsoft Excel"
  open workbook workbook file name "{path}" read only true
  return name of active workbook
end tell
end timeout'''
    return osa(script)


def close_workbook(name: str) -> None:
    try:
        osa(f'tell application "Microsoft Excel" to close workbook "{name}" saving no')
    except Exception:
        pass


JXA_SHEETS = r"""
var xl = Application('Microsoft Excel');
var wb = xl.workbooks.byName(%(name)s);
var out = {sheets: [], names: [], hasVb: null, macroSheets: null};
var ws = wb.worksheets();
for (var i = 0; i < ws.length; i++) {
  var s = ws[i], ur = null, rows = 0, cols = 0;
  try { ur = s.usedRange.getAddress(); rows = s.usedRange.rows.length; cols = s.usedRange.columns.length; } catch (e) {}
  out.sheets.push({name: s.name(), state: String(s.visible()), used: ur, rows: rows, cols: cols});
}
try { var ni = wb.namedItems(); for (var j = 0; j < ni.length; j++) { var n = wb.namedItems[j];
  out.names.push([n.name(), n.referenceLocal(), String(n.visible())]); } } catch (e) {}
try { out.hasVb = wb.hasVbProject(); } catch (e) {}
try { out.macroSheets = wb.macroSheets().length; } catch (e) {}
JSON.stringify(out);
"""

JXA_CHUNK = r"""
var xl = Application('Microsoft Excel');
var wb = xl.workbooks.byName(%(name)s);
var s = wb.worksheets.byName(%(sheet)s);
var ur = s.usedRange, F, V;
try { F = ur.formula(); V = ur.value(); }
catch (e) {
  F = []; V = [];
  var n = ur.rows.length;
  for (var i = 0; i < n; i++) { F.push(ur.rows[i].formula()[0]); V.push(ur.rows[i].value()[0]); }
}
JSON.stringify({f: F, v: V});
"""


def jxa(template: str, **kw) -> str:
    fmt = {k: json.dumps(v) for k, v in kw.items()}
    return osa(template % fmt, lang="JavaScript")


AS_FORMAT = r'''
on colL(n)
  set s to ""
  repeat while n > 0
    set r to (n - 1) mod 26
    set s to (character id (65 + r)) & s
    set n to (n - 1 - r) div 26
  end repeat
  return s
end colL

on addr(r1, c1, r2, c2)
  return colL(c1) & r1 & ":" & colL(c2) & r2
end addr

on scanFill(sh, r1, c1, r2, c2)
  tell application "Microsoft Excel"
    set rg to range (my addr(r1, c1, r2, c2)) of sh
    set ci to color index of interior object of rg
  end tell
  set cs to ci as string
  if cs is "color index none" then return ""
  set isMixed to false
  try
    if (ci as real) < -2000000000 then set isMixed to true
  end try
  if isMixed and not (r1 = r2 and c1 = c2) then
    if (r2 - r1) >= (c2 - c1) then
      set m to (r1 + r2) div 2
      return my scanFill(sh, r1, c1, m, c2) & my scanFill(sh, m + 1, c1, r2, c2)
    else
      set m to (c1 + c2) div 2
      return my scanFill(sh, r1, c1, r2, m) & my scanFill(sh, r1, m + 1, r2, c2)
    end if
  end if
  tell application "Microsoft Excel" to set col to color of interior object of rg
  return (my addr(r1, c1, r2, c2)) & tab & (item 1 of col) & "," & (item 2 of col) & "," & (item 3 of col) & linefeed
end scanFill

on scanHidden(sh, kind, i1, i2, c1, c2, r1, r2)
  -- kind "row": i1..i2 are rows, columns fixed to c1; kind "column": i1..i2 are columns, row fixed to r1
  tell application "Microsoft Excel"
    if kind is "row" then
      set rg to range ("A" & i1 & ":A" & i2) of sh
      try
        set h to hidden of entire row of rg
      on error
        set h to missing value
      end try
    else
      set rg to range ((my colL(i1)) & "1:" & (my colL(i2)) & "1") of sh
      try
        set h to hidden of entire column of rg
      on error
        set h to missing value
      end try
    end if
  end tell
  if h is false then return ""
  if h is true then
    if kind is "row" then return "row" & tab & i1 & ":" & i2 & linefeed
    return "column" & tab & (my colL(i1)) & ":" & (my colL(i2)) & linefeed
  end if
  if i1 = i2 then return ""
  set m to (i1 + i2) div 2
  return my scanHidden(sh, kind, i1, m, c1, c2, r1, r2) & my scanHidden(sh, kind, m + 1, i2, c1, c2, r1, r2)
end scanHidden

with timeout of 3000 seconds
  tell application "Microsoft Excel" to set sh to worksheet "%(sheet)s" of workbook "%(name)s"
  set outFill to my scanFill(sh, %(r1)d, %(c1)d, %(r2)d, %(c2)d)
  set outHidRows to my scanHidden(sh, "row", 1, %(r2)d, %(c1)d, %(c2)d, %(r1)d, %(r2)d)
  set outHidCols to my scanHidden(sh, "column", 1, %(c2)d, %(c1)d, %(c2)d, %(r1)d, %(r2)d)
  return "FILL" & linefeed & outFill & "HID" & linefeed & outHidRows & outHidCols
end timeout
'''


def format_scan(name: str, sheet: str, r1: int, c1: int, r2: int, c2: int):
    script = AS_FORMAT % {"sheet": sheet.replace('"', '\\"'), "name": name.replace('"', '\\"'),
                          "r1": r1, "c1": c1, "r2": r2, "c2": c2}
    out = osa(script)
    fills, hidden, mode = [], [], None
    for line in out.splitlines():
        if line == "FILL":
            mode = "f"
        elif line == "HID":
            mode = "h"
        elif line.strip():
            a, b = line.split("\t", 1)
            (fills if mode == "f" else hidden).append((a, b))
    return fills, hidden


def cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float) and v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return str(v)


def export(path: Path, outdir: Path, only: set[str] | None, keep_open: bool, no_fills: bool = False) -> int:
    if not excel_installed():
        print("Microsoft Excel for Mac is not installed. Use the Chrome fallback (Excel Online) "
              "via the user-chrome-devtools namespace; this script cannot drive it.", file=sys.stderr)
        return 4
    try:
        wbname = open_in_excel(path)
    except Exception as e:  # noqa: BLE001
        print(f"Excel could not open {path.name}: {e}\nIf Excel showed a sign-in or permission prompt, "
              "complete it in Excel and re-run. Otherwise use the Chrome fallback (Excel Online).", file=sys.stderr)
        return 4
    dest = outdir / path.stem
    dest.mkdir(parents=True, exist_ok=True)
    manifest = {"file": path.name, "excel_workbook": wbname, "sheets": {}, "unreadable": []}
    try:
        meta = json.loads(jxa(JXA_SHEETS, name=wbname))
        with open(dest / "names.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["name", "refers_to", "visible"])
            w.writerows(meta["names"])
        manifest["named_ranges"] = len(meta["names"])
        manifest["has_vb_project"] = meta["hasVb"]
        manifest["macro_sheets_xl4"] = meta["macroSheets"]
        manifest["vba_module_names"] = "not exposed to AppleScript/JXA on Mac; not read"
        with open(dest / "sheets.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["sheet", "state", "used_range", "rows", "cols"])
            for s in meta["sheets"]:
                w.writerow([s["name"], s["state"], s["used"], s["rows"], s["cols"]])
        cf = open(dest / "cells.csv", "w", newline="")
        ff = open(dest / "fills.csv", "w", newline="")
        hf = open(dest / "hidden.csv", "w", newline="")
        cw, fw, hw = csv.writer(cf), csv.writer(ff), csv.writer(hf)
        cw.writerow(["sheet", "address", "row", "col", "formula", "value", "fill_rgb", "row_hidden", "col_hidden"])
        fw.writerow(["sheet", "range", "rgb"])
        hw.writerow(["sheet", "kind", "range"])
        for s in meta["sheets"]:
            sname = s["name"]
            if only and sname not in only:
                continue
            rec = {"state": s["state"], "used_range": s["used"], "cells_nonempty": 0, "formulas": 0,
                   "fill_blocks": 0, "hidden_rows_ranges": 0, "hidden_col_ranges": 0}
            manifest["sheets"][sname] = rec
            if not s["used"]:
                manifest["unreadable"].append(f"{sname}: no used range")
                continue
            r1, c1, r2, c2 = parse_addr(s["used"])
            # formats first (needs the whole used range)
            try:
                if no_fills:
                    fills, hidden = [], []
                    manifest["unreadable"].append(f"{sname}: fill and hidden scan skipped (--no-fills)")
                else:
                    fills, hidden = format_scan(wbname, sname, r1, c1, r2, c2)
            except Exception as e:  # noqa: BLE001
                fills, hidden = [], []
                manifest["unreadable"].append(f"{sname}: fill/hidden scan failed: {e}")
            fillmap: dict[tuple[int, int], str] = {}
            for rng, rgb in fills:
                fw.writerow([sname, rng, rgb])
                a, b, c, d = parse_addr(rng)
                for rr in range(a, c + 1):
                    for cc in range(b, d + 1):
                        fillmap[(rr, cc)] = rgb
            rowh, colh = set(), set()
            for kind, rng in hidden:
                hw.writerow([sname, kind, rng])
                lo, hi = rng.split(":")
                if kind == "row":
                    rowh.update(range(int(lo), int(hi) + 1))
                    rec["hidden_rows_ranges"] += 1
                else:
                    colh.update(range(col_number(lo), col_number(hi) + 1))
                    rec["hidden_col_ranges"] += 1
            rec["fill_blocks"] = len(fills)
            try:
                d = json.loads(jxa(JXA_CHUNK, name=wbname, sheet=sname))
            except Exception as e:  # noqa: BLE001
                manifest["unreadable"].append(f"{sname}: cell read failed: {e}")
                continue
            F, V = d["f"], d["v"]
            if not isinstance(F, list):  # single cell
                F, V = [[F]], [[V]]
            for i, (frow, vrow) in enumerate(zip(F, V)):
                for j, (fv, vv) in enumerate(zip(frow, vrow)):
                    if (fv in ("", None)) and (vv in ("", None)):
                        continue
                    rr, cc = r1 + i, c1 + j
                    fstr = fv if isinstance(fv, str) and fv.startswith("=") else ""
                    rec["cells_nonempty"] += 1
                    if fstr:
                        rec["formulas"] += 1
                    cw.writerow([sname, f"{col_letter(cc)}{rr}", rr, cc, fstr, cell_text(vv),
                                 fillmap.get((rr, cc), ""), int(rr in rowh), int(cc in colh)])
        cf.close(); ff.close(); hf.close()
    except Exception as e:  # noqa: BLE001
        print(f"Export failed after opening {path.name}: {e}", file=sys.stderr)
        (dest / "manifest.json").write_text(json.dumps(manifest, indent=2))
        if not keep_open:
            close_workbook(wbname)
        return 3
    manifest["totals"] = {
        "sheets": len(manifest["sheets"]),
        "cells_nonempty": sum(s["cells_nonempty"] for s in manifest["sheets"].values()),
        "formulas": sum(s["formulas"] for s in manifest["sheets"].values()),
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2))
    if not keep_open:
        close_workbook(wbname)
    print(dest)
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--out", default="state/protected-office")
    ap.add_argument("--sheets", help="comma-separated sheet names (default all)")
    ap.add_argument("--detect-only", action="store_true")
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--no-fills", action="store_true",
                    help="skip the fill-colour and hidden row/column scan (formulas and values only; much faster on big sheets)")
    a = ap.parse_args(argv)
    p = Path(a.file).expanduser().resolve()
    if not p.is_file():
        print(f"Not a file: {p}", file=sys.stderr)
        return 1
    if not is_protected(p):
        print(f"{p.name} is not rights-protected; use scripts/extract_document.sh.", file=sys.stderr)
        return 2
    if a.detect_only:
        print(f"{p.name}: protected (OLE container with EncryptedPackage/DRM markers)")
        return 0
    only = {s.strip() for s in a.sheets.split(",")} if a.sheets else None
    return export(p, Path(a.out), only, a.keep_open, a.no_fills)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
