#!/usr/bin/env python3
"""Make an ASCII copy of an arXiv list without silently discarding characters."""
import argparse
from pathlib import Path
import unicodedata

TABLE = {
    "ß": "ss", "ẞ": "SS", "ł": "l", "Ł": "L", "ø": "o", "Ø": "O",
    "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
    "×": "x", "±": "+/-", "−": "-", "–": "-", "—": "--",
    "θ": "theta", "π": "pi", "ℤ": "Z",
    "‘": "'", "’": "'", "“": '"', "”": '"', "…": "...", "\u00ad": "-",
}
TRANS = str.maketrans(TABLE)

def ascii_text(text):
    text = unicodedata.normalize("NFKD", text.translate(TRANS))
    out = []
    for char in text:
        value = ord(char)
        if char in "\t\n\r" or 32 <= value <= 126:
            out.append(char)
        elif unicodedata.combining(char) and out and len(out[-1]) == 1 and (
            "a" <= out[-1].lower() <= "z" or
            (out[-1].isascii() and out[-1].isalpha())
        ):
            continue
        elif value <= 0xFF:
            out.append(f"\\x{value:02x}")
        elif value <= 0xFFFF:
            out.append(f"\\u{value:04x}")
        else:
            out.append(f"\\U{value:08x}")
    return "".join(out)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("destination", type=Path)
    p.add_argument("--encoding", default="utf-8-sig",
                   help="known input encoding (default: UTF-8, optional BOM)")
    a = p.parse_args()
    try:
        text = a.source.read_bytes().decode(a.encoding, errors="strict")
        data = ascii_text(text).encode("ascii")
        with a.destination.open("xb") as out:
            out.write(data)
    except (OSError, UnicodeError, LookupError) as error:
        p.exit(1, f"{p.prog}: {error}\n")
    print(f"Wrote {len(data)} ASCII bytes: {a.destination}")

if __name__ == "__main__":
    main()
