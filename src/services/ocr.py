from __future__ import annotations
import re
from pathlib import Path
from datetime import datetime
from dateutil import parser as dtparser
from pdf2image import convert_from_path
from PIL import Image
import pytesseract

LANGS = "rus+eng+kir+osd"

def ocr_text_from_any(path: str) -> str:
    p = Path(path)
    if not p.exists():
        return ""
    if p.suffix.lower() == ".pdf":
        pages = convert_from_path(str(p), dpi=200)
        text = []
        for pg in pages:
            text.append(pytesseract.image_to_string(pg, lang=LANGS))
        return "\n".join(text)
    else:
        img = Image.open(str(p))
        return pytesseract.image_to_string(img, lang=LANGS)

def extract_amount(text: str):
    t = re.sub(r"\s+", " ", text).lower()
    cur_re = r"(?:сом|kgs|кгс|с|s)"
    money_re = re.compile(r"(?<!\d)(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:%s)?" % cur_re, re.I)
    cands = []
    for m in money_re.finditer(t):
        raw = m.group(1).replace(",", ".")
        try:
            val = float(raw)
        except:
            continue
        if not (0.01 <= val <= 100000):
            continue
        start, end = m.start(), m.end()
        win = t[max(0, start-30):min(len(t), end+30)]
        score = 0
        if any(k in win for k in ["итого","итог","сумма","платеж","оплата","перевод"]): score += 2
        if re.search(cur_re, win): score += 1
        if "-" in t[max(0, start-3):start+1]: score += 1
        cands.append((score, val))
    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return round(cands[0][1], 2)

DATE_REGEXES = [
    r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}[,\s]+\d{1,2}:\d{2}\b",
    r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b",
]

def extract_datetime(text: str):
    t = re.sub(r"\s+"," ", text)
    for pat in DATE_REGEXES:
        m = re.search(pat, t)
        if m:
            s = m.group(0)
            try:
                return dtparser.parse(s, dayfirst=True, fuzzy=True)
            except:
                pass
    try:
        return dtparser.parse(t, dayfirst=True, fuzzy=True)
    except:
        return None

def extract_phone(text: str):
    m = re.search(r"(\d{9})", text)
    return m.group(1) if m else None
