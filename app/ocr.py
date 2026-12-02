"""Belge okuma (OCR) — tamamen yerel: hiçbir belge dış servise gönderilmez.

* PDF: önce metin katmanı (pypdfium2); metni olmayan (taranmış) sayfalar görüntüye çevrilip Tesseract ile okunur.
* Görüntü (PNG/JPG/GIF/WEBP): Tesseract (tur+eng).
* Sertifika alanları (standart, numara, kuruluş, tarihler) metinden saf kurallarla çıkarılır.
Tesseract kurulu değilse yalnızca metin katmanlı PDF'ler okunur.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException

from . import auth
from .db import get_db, row

router = APIRouter()
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
OCR_EXT = IMAGE_EXT | {".pdf"}
MAX_PAGES = 30
DPI = 300
MIN_PAGE_TEXT = 25          # bundan az metni olan PDF sayfası taranmış kabul edilir
TIMEOUT = 120               # sayfa başına saniye
MAX_PIXELS = 40_000_000      # görüntü/sayfa başına üst sınır (bellek tüketme saldırısına karşı)
MAC_PATHS = ["/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract", r"C:\Program Files\Tesseract-OCR\tesseract.exe"]


# ------------------------------------------------------------------ motor
def tesseract_path() -> Optional[str]:
    p = os.environ.get("TD_TESSERACT") or shutil.which("tesseract")
    return p or next((x for x in MAC_PATHS if Path(x).is_file()), None)


def engine_status() -> dict:
    p = tesseract_path()
    if not p:
        return {"available": False, "languages": [], "version": None}
    try:
        v = subprocess.run([p, "--version"], capture_output=True, text=True, timeout=10)
        langs = subprocess.run([p, "--list-langs"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "languages": [], "version": None}
    ver = (v.stdout or v.stderr).splitlines()[0] if (v.stdout or v.stderr) else None
    lang = [ln.strip() for ln in langs.stdout.splitlines()[1:] if ln.strip() and ln.strip() != "osd"]
    return {"available": True, "languages": lang, "version": ver}


def _langs(status: dict) -> str:
    have = [x for x in ("tur", "eng") if x in status["languages"]]
    return "+".join(have) or (status["languages"][0] if status["languages"] else "eng")


def ocr_image(path: Path, lang: str) -> str:
    """Tesseract ile tek görüntüyü okur. Testlerde değiştirilebilir."""
    exe = tesseract_path()
    r = subprocess.run([exe, str(path), "stdout", "-l", lang, "--psm", "3"], capture_output=True, timeout=TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[:200])
    return r.stdout.decode("utf-8", errors="replace")


def extract_text(path: Path, ext: str) -> dict:
    """Dosyadan metin çıkarır: {text, method, pages, ocr_pages, warnings}."""
    st = engine_status()
    warnings: list[str] = []
    if ext in IMAGE_EXT:
        if not st["available"]:
            raise HTTPException(503, "Görüntü okumak için sunucuda Tesseract OCR kurulu olmalı (Ayarlar → Belge okuma).")
        from PIL import Image
        try:
            with Image.open(path) as im:
                w, h = im.size
        except (OSError, Image.DecompressionBombError):
            raise HTTPException(422, "Görüntü açılamadı veya çok büyük.")
        if w * h > MAX_PIXELS:
            raise HTTPException(413, f"Görüntü çok büyük ({w}×{h}); en fazla {MAX_PIXELS // 1_000_000} megapiksel okunur.")
        with tempfile.TemporaryDirectory() as td:
            src = path
            if ext in {".gif", ".webp"}:              # Tesseract bu türleri her kurulumda okumaz
                src = Path(td) / "img.png"
                Image.open(path).convert("RGB").save(src)
            text = ocr_image(src, _langs(st))
        return {"text": clean_text(text), "method": "ocr", "pages": 1, "ocr_pages": 1, "warnings": warnings}

    import pypdfium2 as pdfium
    try:
        pdf = pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError:
        raise HTTPException(422, "PDF açılamadı (bozuk veya parola korumalı).")
    n = len(pdf)
    if n > MAX_PAGES:
        warnings.append(f"Belge {n} sayfa; yalnızca ilk {MAX_PAGES} sayfa okundu.")
    parts, ocr_pages = [], 0
    with tempfile.TemporaryDirectory() as td:
        for i in range(min(n, MAX_PAGES)):
            page = pdf[i]
            t = page.get_textpage().get_text_range() or ""
            if len(t.strip()) < MIN_PAGE_TEXT:
                if st["available"]:
                    img = Path(td) / f"p{i}.png"
                    page.render(scale=render_scale(*page.get_size())).to_pil().save(img)
                    t = ocr_image(img, _langs(st))
                    ocr_pages += 1
                elif i == 0 or not warnings or "Tesseract" not in warnings[-1]:
                    warnings.append("Taranmış sayfalar var ama Tesseract kurulu değil; bu sayfalar okunamadı.")
            parts.append(t)
    pdf.close()
    method = "ocr" if ocr_pages == min(n, MAX_PAGES) and ocr_pages else ("karma" if ocr_pages else "pdf-metin")
    return {"text": clean_text("\n\n".join(parts)), "method": method, "pages": min(n, MAX_PAGES), "ocr_pages": ocr_pages,
            "warnings": warnings}


def render_scale(w_pt: float, h_pt: float) -> float:
    """Saf: sayfa 300 DPI'da çizilir; çok büyük sayfalarda piksel sayısı MAX_PIXELS'i aşmayacak şekilde küçültülür."""
    s = DPI / 72
    area = max(w_pt * h_pt, 1.0)
    return min(s, (MAX_PIXELS / area) ** 0.5)


# ------------------------------------------------------------------ saf: metin ve alan çıkarımı
def clean_text(t: str) -> str:
    t = t.replace("\r", "").replace("\x0c", "\n")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n\s*\n\s*\n+", "\n\n", t)
    return t.strip()


MONTHS = {
    "ocak": 1, "şubat": 2, "subat": 2, "mart": 3, "nisan": 4, "mayıs": 5, "mayis": 5, "haziran": 6, "temmuz": 7,
    "ağustos": 8, "agustos": 8, "eylül": 9, "eylul": 9, "ekim": 10, "kasım": 11, "kasim": 11, "aralık": 12, "aralik": 12,
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5, "june": 6,
    "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10,
    "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_RE = re.compile(
    rf"(?P<iso>\b(?P<y1>(?:19|20)\d\d)[-./](?P<m1>\d{{1,2}})[-./](?P<d1>\d{{1,2}})\b)"
    rf"|(?P<dmy>\b(?P<d2>\d{{1,2}})[-./](?P<m2>\d{{1,2}})[-./](?P<y2>(?:19|20)\d\d)\b)"
    rf"|(?P<txt>\b(?P<d3>\d{{1,2}})\.?\s+(?P<mon3>{_MON})\.?,?\s+(?P<y3>(?:19|20)\d\d)\b)"
    rf"|(?P<us>\b(?P<mon4>{_MON})\.?\s+(?P<d4>\d{{1,2}}),?\s+(?P<y4>(?:19|20)\d\d)\b)", re.I)

EXPIRY_KW = re.compile(r"(son\s+geçerlilik|geçerlilik\s+(?:tarihi|süresi|sonu|bitiş)|bitiş\s+tarihi|tarihine\s+kadar|"
                       r"geçerlidir|valid\s+(?:until|through|to|thru)|expir(?:y|ation|es|ing)(?:\s+date)?|"
                       r"date\s+of\s+expiry|gültig\s+bis)", re.I)
ISSUE_KW = re.compile(r"(düzenlenme|düzenleme|veriliş|yayın|ilk\s+belgelendirme|sertifika\s+tarihi|issue[d]?(?:\s+date|\s+on)?|"
                      r"date\s+of\s+(?:issue|certification)|original\s+(?:certification|approval)|effective\s+date)", re.I)
CERT_NO_RE = re.compile(r"(?:sertifika|belge|certificate|cert\.?|registration|reg\.?|kayıt)\s*(?:no|numarası|number|nr|#)\s*[.:]?\s*"
                        r"(?P<no>[A-Z0-9][A-Z0-9 /._-]{1,40})", re.I)


def _cert_no(text: str) -> Optional[str]:
    """Saf: 'Sertifika No: Q5 123456 0012' → 'Q5 123456 0012'. Küçük harf içeren kelimede (sonraki metin) durur."""
    for m in CERT_NO_RE.finditer(text):
        raw = re.split(r"\.\s|[,;]|\s{2,}", m.group("no"))[0]
        words = []
        for w in raw.split():
            if any(ch.islower() for ch in w):
                break
            words.append(w)
        no = " ".join(words).rstrip("./-")
        if len(no.replace(" ", "")) >= 3 and any(ch.isdigit() for ch in no):
            return no
    return None
STANDARDS = [
    (r"ISO\s*/?\s*(?:IEC\s*)?27001", "ISO/IEC 27001"), (r"ISO\s*9001", "ISO 9001"), (r"ISO\s*14001", "ISO 14001"),
    (r"ISO\s*45001", "ISO 45001"), (r"ISO\s*22000", "ISO 22000"), (r"ISO\s*50001", "ISO 50001"), (r"ISO\s*13485", "ISO 13485"),
    (r"ISO\s*/?\s*(?:IEC\s*)?27701", "ISO/IEC 27701"), (r"ISO\s*/?\s*(?:IEC\s*)?20000", "ISO/IEC 20000-1"),
    (r"ISO\s*22301", "ISO 22301"), (r"ISO\s*37001", "ISO 37001"), (r"IATF\s*16949", "IATF 16949"), (r"FSSC\s*22000", "FSSC 22000"),
    (r"OHSAS\s*18001", "OHSAS 18001"), (r"PCI\s*[- ]?DSS", "PCI DSS"), (r"SOC\s*2", "SOC 2"), (r"\bHACCP\b", "HACCP"),
    (r"\bTSE\b|Türk\s+Standardları", "TSE"), (r"\bCE\b\s+(?:belgesi|certificate|marking|işareti)", "CE"),
]
ISSUERS = ["TÜV SÜD", "TÜV NORD", "TÜV Rheinland", "TÜV Austria", "TÜV", "BSI", "Bureau Veritas", "SGS", "DNV", "Intertek", "LRQA",
           "Lloyd's Register", "Kiwa", "DQS", "TÜRCERT", "TSE", "Eurofins", "QMS", "URS", "Applus", "Control Union", "UL",
           "NQA", "Certiquality", "AJA", "Perry Johnson", "TQCSI", "ICS"]


def _mk(y, m, d) -> Optional[dt.date]:
    try:
        return dt.date(int(y), int(m), int(d))
    except (TypeError, ValueError):
        return None


def find_dates(text: str) -> list[tuple[int, dt.date]]:
    """Saf: metindeki tarihleri (konum, tarih) olarak döner. 01.02.2027 gün.ay.yıl kabul edilir (Türkiye/AB)."""
    out = []
    for m in DATE_RE.finditer(text):
        g = m.groupdict()
        if g["iso"]:
            d = _mk(g["y1"], g["m1"], g["d1"])
        elif g["dmy"]:
            d = _mk(g["y2"], g["m2"], g["d2"])
        elif g["txt"]:
            d = _mk(g["y3"], MONTHS.get(g["mon3"].lower()), g["d3"])
        else:
            d = _mk(g["y4"], MONTHS.get(g["mon4"].lower()), g["d4"])
        if d:
            out.append((m.start(), d))
    return out


def _labeled(text: str, kw: re.Pattern, dates: list[tuple[int, dt.date]], window: int = 80) -> Optional[dt.date]:
    """Anahtar kelimenin hemen ardından (veya 'tarihine kadar' gibi hemen önünden) gelen tarihi bulur."""
    for k in kw.finditer(text):
        before = [d for pos, d in dates if k.start() - 40 <= pos < k.start()]
        if before and re.match(r"(tarihine\s+kadar|geçerlidir)", k.group(0), re.I):   # "… 01.06.2028 tarihine kadar"
            return before[-1]
        after = [d for pos, d in dates if k.end() <= pos <= k.end() + window]
        if after:
            return after[0]
    return None


def parse_cert_fields(text: str) -> dict:
    """Saf: OCR metninden sertifika alanlarını çıkarır."""
    dates = find_dates(text)
    expiry = _labeled(text, EXPIRY_KW, dates)
    issue = _labeled(text, ISSUE_KW, dates)
    if not expiry and len(dates) >= 2:          # etiket bulunamadı: en geç tarih bitiş kabul edilir
        expiry = max(d for _, d in dates)
    if expiry and issue and issue >= expiry:
        issue = None
    stds = []
    for pat, name in STANDARDS:
        if re.search(pat, text, re.I) and name not in stds:
            stds.append(name)
    issuer = next((i for i in ISSUERS if re.search(r"(?<!\w)" + re.escape(i) + r"(?!\w)", text, re.I)), None)
    return {
        "standards": stds,
        "certificate_no": _cert_no(text),
        "issuer": issuer,
        "issue_date": issue.isoformat() if issue else None,
        "expiry_date": expiry.isoformat() if expiry else None,
        "expiry_labeled": bool(_labeled(text, EXPIRY_KW, dates)),
        "dates": sorted({d.isoformat() for _, d in dates})[:20],
    }


def _norm(s: str) -> str:
    s = s.lower().translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


STOP = {"a", "s", "as", "ltd", "sti", "san", "tic", "ve", "anonim", "sirketi", "limited", "sanayi", "ticaret", "inc", "llc",
        "gmbh", "co", "the", "ltd.", "corp", "group", "grup", "holding"}


def holder_matches(text: str, supplier_name: str) -> Optional[bool]:
    """Saf: tedarikçi adının ayırt edici kelimeleri belgede geçiyor mu? Ayırt edici kelime yoksa None."""
    words = [w for w in _norm(supplier_name).split() if w not in STOP and len(w) > 2]
    if not words:
        return None
    t = " " + _norm(text) + " "
    hit = sum(1 for w in words if f" {w} " in t)
    return hit >= max(1, (len(words) + 1) // 2)


def checks(fields: dict, recorded_expiry: Optional[str], supplier_name: str, text: str, today: Optional[dt.date] = None) -> list[dict]:
    """Saf: okunan bilgilerle kayıtlı bilgiyi karşılaştırır → uyarılar."""
    today = today or dt.date.today()
    out = []
    if not text.strip():
        out.append({"level": "bad", "msg": "Belgeden metin okunamadı."})
        return out
    exp = fields.get("expiry_date")
    if exp:
        if exp < today.isoformat():
            out.append({"level": "bad", "msg": f"Belgedeki geçerlilik tarihi geçmiş ({exp})."})
        if recorded_expiry and recorded_expiry != exp:
            out.append({"level": "warn", "msg": f"Kayıtlı bitiş tarihi ({recorded_expiry}) belgedekinden ({exp}) farklı."})
        if not fields.get("expiry_labeled"):
            out.append({"level": "warn", "msg": "Bitiş tarihi etiketle bulunamadı; belgedeki en geç tarih varsayıldı, kontrol edin."})
    else:
        out.append({"level": "warn", "msg": "Belgede geçerlilik/bitiş tarihi bulunamadı."})
    hm = holder_matches(text, supplier_name)
    if hm is False:
        out.append({"level": "warn", "msg": f"Belgede tedarikçi adı ({supplier_name}) geçmiyor; başka bir şirkete ait olabilir."})
    return out


# ------------------------------------------------------------------ API
def _load(db, eid: int) -> tuple[dict, Path]:
    from .evidence import _get, storage_dir
    e = _get(db, eid)       # yetki + tedarikçi izolasyonu + sözleşme gizliliği
    stored = db.execute("SELECT stored_name FROM evidence_files WHERE id=?", (eid,)).fetchone()[0]
    return e, storage_dir() / str(e["supplier_id"]) / stored


def _result(e: dict) -> dict:
    fields = json.loads(e["ocr_fields"]) if e.get("ocr_fields") else None
    if not e.get("ocr_at"):
        return {"evidence_id": e["id"], "done": False}
    meta = (fields or {}).pop("_meta", {})
    return {"evidence_id": e["id"], "done": True, "text": e["ocr_text"] or "", "fields": fields, "method": meta.get("method"),
            "pages": meta.get("pages"), "ocr_pages": meta.get("ocr_pages"), "warnings": meta.get("warnings", []),
            "read_at": e["ocr_at"], "expires_at": e["expires_at"], "kind": e["kind"], "title": e["title"],
            "checks": checks(fields or {}, e["expires_at"], e["supplier_name"], e["ocr_text"] or "")}


def run_ocr(eid: int) -> dict:
    with get_db() as db:
        e, path = _load(db, eid)
    ext = Path(e["original_name"]).suffix.lower()
    if ext not in OCR_EXT:
        raise HTTPException(415, "Yalnızca PDF ve görüntü (PNG, JPG, GIF, WEBP) dosyaları okunabilir.")
    if not path.is_file():
        raise HTTPException(410, "Dosya diskte bulunamadı.")
    try:
        r = extract_text(path, ext)
    except (OSError, RuntimeError, subprocess.SubprocessError) as ex:
        raise HTTPException(500, f"Belge okunamadı: {ex}"[:300])
    fields = parse_cert_fields(r["text"])
    fields["_meta"] = {k: r[k] for k in ("method", "pages", "ocr_pages", "warnings")}
    with get_db() as db:
        db.execute("UPDATE evidence_files SET ocr_text=?, ocr_fields=?, ocr_at=datetime('now') WHERE id=?",
                   (r["text"][:500_000], json.dumps(fields, ensure_ascii=False), eid))
        auth.log("evidence.ocr", "evidence", eid, {"method": r["method"], "pages": r["pages"], "chars": len(r["text"])}, db=db)
        if e["kind"] == "sertifika" and not e["expires_at"] and fields["expiry_date"] and fields["expiry_labeled"]:
            db.execute("UPDATE evidence_files SET expires_at=? WHERE id=?", (fields["expiry_date"], eid))
            auth.log("evidence.expiry_from_ocr", "evidence", eid, {"expires_at": fields["expiry_date"]}, db=db)
        e = row(db.execute("SELECT e.*, s.name AS supplier_name FROM evidence_files e JOIN suppliers s ON s.id=e.supplier_id "
                           "WHERE e.id=?", (eid,)).fetchone())
    return _result(e)


def auto_ocr(eid: int) -> None:
    """Yükleme sonrası arka planda: sertifikalar otomatik okunur (hata sessizce kaydedilir)."""
    try:
        with get_db() as db:
            if db.execute("SELECT value FROM settings WHERE key='ocr_auto'").fetchone() == ("0",):
                return
        run_ocr(eid)
    except HTTPException as ex:
        auth.log("evidence.ocr_failed", "evidence", eid, {"error": str(ex.detail)[:200]})


@router.post("/api/evidence/{eid}/ocr")
def ocr_now(eid: int):
    return run_ocr(eid)


@router.get("/api/evidence/{eid}/ocr")
def ocr_get(eid: int):
    with get_db() as db:
        _load(db, eid)
        e = row(db.execute("SELECT e.*, s.name AS supplier_name FROM evidence_files e JOIN suppliers s ON s.id=e.supplier_id "
                           "WHERE e.id=?", (eid,)).fetchone())
    return _result(e)


@router.get("/api/ocr/status")
def status():
    with get_db() as db:
        r = db.execute("SELECT value FROM settings WHERE key='ocr_auto'").fetchone()
    return {**engine_status(), "auto": not (r and r[0] == "0")}


@router.put("/api/ocr/status")
def set_auto(body: dict):
    v = "1" if body.get("auto") else "0"
    with get_db() as db:
        db.execute("INSERT INTO settings (key, value) VALUES ('ocr_auto', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (v,))
        auth.log("settings.ocr", "settings", None, {"auto": v == "1"}, db=db)
    return status()
