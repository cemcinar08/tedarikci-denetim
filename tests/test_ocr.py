"""Yerel belge okuma (OCR) — kurallar ve uçtan uca (Tesseract kuruluysa)."""
import datetime as dt
import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from app import ocr
from conftest import PW

FONT = str(Path(ocr.__file__).parent / "reports" / "fonts" / "DejaVuSans.ttf")
HAS_TESS = ocr.engine_status()["available"]
TR_CERT = """TÜV SÜD Belgelendirme
SERTİFİKA
Marmara Ambalaj Sanayi ve Ticaret A.Ş.
ISO 9001:2015 Kalite Yönetim Sistemi
Sertifika No: Q5 123456 0012
Düzenlenme tarihi: 15.03.2024
Geçerlilik tarihi: 14.03.2027"""


# ------------------------------------------------------------------ saf kurallar
def test_find_dates_formats():
    t = "2026-01-05 / 7.2.2027 / 12 Mart 2028 / March 3, 2029 / 4 Sept 2030 / 31.02.2027 / 1.234"
    assert [d.isoformat() for _, d in ocr.find_dates(t)] == ["2026-01-05", "2027-02-07", "2028-03-12", "2029-03-03", "2030-09-04"]


def test_parse_turkish_certificate():
    f = ocr.parse_cert_fields(TR_CERT)
    assert f["standards"] == ["ISO 9001"] and f["issuer"] == "TÜV SÜD" and f["certificate_no"] == "Q5 123456 0012"
    assert f["issue_date"] == "2024-03-15" and f["expiry_date"] == "2027-03-14" and f["expiry_labeled"]


def test_parse_english_and_fallbacks():
    f = ocr.parse_cert_fields("BSI certifies ISO/IEC 27001:2022. Certificate Number: IS 765432. "
                              "Original certification: 2 May 2021. Expiry date: 1 May 2027.")
    assert f["standards"] == ["ISO/IEC 27001"] and f["issuer"] == "BSI" and f["certificate_no"] == "IS 765432"
    assert (f["issue_date"], f["expiry_date"]) == ("2021-05-02", "2027-05-01")
    g = ocr.parse_cert_fields("Bu belge 01.06.2028 tarihine kadar geçerlidir. Tarih 01.06.2025")
    assert g["expiry_date"] == "2028-06-01" and g["expiry_labeled"]
    h = ocr.parse_cert_fields("Belge 01.01.2024 ve 01.01.2027")       # etiketsiz: en geç tarih
    assert h["expiry_date"] == "2027-01-01" and not h["expiry_labeled"]
    assert ocr.parse_cert_fields("tarih yok")["expiry_date"] is None


def test_holder_and_checks():
    assert ocr.holder_matches(TR_CERT, "Marmara Ambalaj San. Tic. A.Ş.") is True
    assert ocr.holder_matches(TR_CERT, "Ege Lojistik Ltd. Şti.") is False
    assert ocr.holder_matches(TR_CERT, "A.Ş.") is None
    f = ocr.parse_cert_fields(TR_CERT)
    today = dt.date(2026, 1, 1)
    assert ocr.checks(f, "2027-03-14", "Marmara Ambalaj", TR_CERT, today) == []
    msgs = " ".join(c["msg"] for c in ocr.checks(f, "2026-12-31", "Ege Lojistik", TR_CERT, today))
    assert "farklı" in msgs and "tedarikçi adı" in msgs
    assert any("geçmiş" in c["msg"] for c in ocr.checks(f, None, "Marmara", TR_CERT, dt.date(2028, 1, 1)))
    assert ocr.checks({}, None, "x", "  ")[0]["level"] == "bad"


# ------------------------------------------------------------------ uçtan uca
def _png(text: str) -> bytes:
    font = ImageFont.truetype(FONT, 34)
    img = Image.new("RGB", (1500, 80 + 60 * len(text.splitlines())), "white")
    d = ImageDraw.Draw(img)
    for i, ln in enumerate(text.splitlines()):
        d.text((60, 40 + 60 * i), ln, fill="black", font=font)
    b = io.BytesIO(); img.save(b, "PNG"); return b.getvalue()


def _pdf(text: str, scanned: bool) -> bytes:
    from fpdf import FPDF
    p = FPDF(); p.add_page()
    if scanned:
        p.image(io.BytesIO(_png(text)), x=10, y=10, w=190)
    else:
        p.add_font("D", "", FONT); p.set_font("D", size=12)
        for ln in text.splitlines():
            p.cell(0, 8, ln, new_x="LMARGIN", new_y="NEXT")
    return bytes(p.output())


def test_text_pdf_without_tesseract(world, monkeypatch):
    monkeypatch.setattr(ocr, "tesseract_path", lambda: None)
    sa, den = world["sa"], world["den"]
    e = sa.post("/api/evidence", data={"kind": "sertifika", "supplier_id": world["a"]["id"], "title": "ISO 9001"},
                files={"file": ("iso.pdf", _pdf(TR_CERT, scanned=False))}).json()
    r = den.get(f"/api/evidence/{e['id']}/ocr").json()          # yüklemede otomatik okundu
    assert r["done"] and r["method"] == "pdf-metin" and r["fields"]["expiry_date"] == "2027-03-14"
    assert den.get(f"/api/evidence/{e['id']}").json()["expires_at"] == "2027-03-14"   # boş tarih belgeden dolduruldu
    img = den.post("/api/evidence", data={"audit_id": world["audit"]["id"]}, files={"file": ("foto.png", _png("x"))}).json()
    assert den.post(f"/api/evidence/{img['id']}/ocr").status_code == 503
    assert sa.get(f"/api/evidence?supplier_id={world['a']['id']}").json()[0]["ocr_done"] in (True, False)


@pytest.mark.skipif(not HAS_TESS, reason="Tesseract kurulu değil")
def test_scanned_pdf_and_image_ocr(world):
    den = world["den"]
    e = den.post("/api/evidence", data={"kind": "sertifika", "supplier_id": world["a"]["id"], "expires_at": "2027-03-14"},
                 files={"file": ("tarama.pdf", _pdf(TR_CERT, scanned=True))}).json()
    r = den.get(f"/api/evidence/{e['id']}/ocr").json()
    assert r["method"] == "ocr" and r["ocr_pages"] == 1
    assert "ISO 9001" in r["fields"]["standards"] and r["fields"]["expiry_date"] == "2027-03-14"
    assert "Geçerlilik" in r["text"]
    img = den.post("/api/evidence", data={"audit_id": world["audit"]["id"]}, files={"file": ("foto.jpg", _png(TR_CERT))}).json()
    r2 = den.post(f"/api/evidence/{img['id']}/ocr").json()
    assert r2["fields"]["issuer"] == "TÜV SÜD" and r2["fields"]["issue_date"] == "2024-03-15"


def test_ocr_permissions_and_isolation(world, admin, login):
    den, sb = world["den"], world["sb"]
    e = den.post("/api/evidence", data={"audit_id": world["audit"]["id"]}, files={"file": ("not.txt", b"metin")}).json()
    assert den.post(f"/api/evidence/{e['id']}/ocr").status_code == 415
    assert sb.get(f"/api/evidence/{e['id']}/ocr").status_code == 404          # başka tedarikçinin dosyası
    assert sb.post(f"/api/evidence/{e['id']}/ocr").status_code == 404
    admin.post("/api/users", json={"name": "v", "email": "v@x.com", "role": "viewer", "password": PW})
    v = login("v@x.com")
    assert v.post(f"/api/evidence/{e['id']}/ocr").status_code == 403
    assert v.get("/api/ocr/status").status_code == 200 and v.put("/api/ocr/status", json={"auto": False}).status_code == 403
    assert admin.put("/api/ocr/status", json={"auto": False}).json()["auto"] is False
