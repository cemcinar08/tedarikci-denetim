"""Güvenlik sertleştirmeleri: başlıklar, CSRF, giriş kısıtlama, SSRF, CSV enjeksiyonu, OCR sınırları, IDOR taraması."""
import asyncio
import re

import pytest

from app import auth, netguard, ocr
from app.reports.csv_export import csv_safe
from conftest import PW


# ------------------------------------------------------------------ saf kurallar
def test_origin_allowed():
    hosts = {"localhost:8000", "denetim.abc.com"}
    assert auth.origin_allowed(None, hosts)                              # sunucudan sunucuya
    assert auth.origin_allowed("http://localhost:8000", hosts)
    assert auth.origin_allowed("https://denetim.abc.com", hosts)
    assert not auth.origin_allowed("https://kotu.site", hosts)
    assert not auth.origin_allowed("http://localhost:9999", hosts)
    assert not auth.origin_allowed("null", hosts)


def test_throttle_window_and_cleanup():
    f = {}
    for i in range(5):
        assert not auth.throttled(f, "x", 5, 1000.0 + i)
        auth._note_fail(f, "x", 1000.0 + i)
    assert auth.throttled(f, "x", 5, 1010.0)
    assert not auth.throttled(f, "x", 5, 1000.0 + auth.FAIL_WINDOW + 10) and "x" not in f


def test_ip_forbidden():
    for ip in ("127.0.0.1", "::1", "169.254.169.254", "0.0.0.0", "224.0.0.1", "::ffff:127.0.0.1", "fe80::1", "bozuk"):
        assert netguard.ip_forbidden(ip), ip
    assert not netguard.ip_forbidden("10.1.2.3") and netguard.ip_forbidden("10.1.2.3", allow_private=False)
    assert not netguard.ip_forbidden("8.8.8.8", allow_private=False)


def test_assert_safe_url():
    with pytest.raises(ValueError):
        asyncio.run(netguard.assert_safe_url("http://127.0.0.1:8000/api/users"))
    with pytest.raises(ValueError):
        asyncio.run(netguard.assert_safe_url("http://localhost/"))
    with pytest.raises(ValueError):
        asyncio.run(netguard.assert_safe_url("file:///etc/passwd"))


def test_csv_safe():
    assert csv_safe("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")"
    assert csv_safe("  +1+1") == "'  +1+1" and csv_safe("@SUM(A1)").startswith("'") and csv_safe("-2") == "'-2"
    assert csv_safe("Normal metin") == "Normal metin" and csv_safe(5) == 5


def test_ocr_render_scale_caps_pixels():
    assert ocr.render_scale(595, 842) == pytest.approx(300 / 72)        # A4: tam çözünürlük
    s = ocr.render_scale(14400, 14400)                                  # 200 inç sayfa
    assert (14400 * s) ** 2 <= ocr.MAX_PIXELS * 1.001


# ------------------------------------------------------------------ HTTP
def test_security_headers(admin):
    for url in ("/", "/api/me", "/static/app.js"):
        h = admin.get(url).headers
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert admin.get("/api/me").headers["cache-control"] == "no-store"


def test_csrf_origin_check(admin):
    bad = admin.post("/api/suppliers", json={"name": "X"}, headers={"Origin": "https://kotu.site"})
    assert bad.status_code == 403
    ok = admin.post("/api/suppliers", json={"name": "X"}, headers={"Origin": "http://testserver"})
    assert ok.status_code == 201
    assert admin.post("/api/auth/login", json={"email": "a@b.com", "password": "x"},
                      headers={"Origin": "https://kotu.site"}).status_code == 403


def test_login_throttle_per_ip(app_db, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(auth, "_FAILS", {}); monkeypatch.setattr(auth, "_IP_FAILS", {})
    monkeypatch.setattr(auth, "MAX_IP_FAILS", 6)
    with TestClient(app_db) as c:
        c.post("/api/auth/setup", json={"name": "A", "email": "admin@test.com", "password": PW})
        c.post("/api/auth/logout")
        codes = [c.post("/api/auth/login", json={"email": f"u{i}@x.com", "password": "yanlis-parola"}).status_code for i in range(7)]
        assert codes[:6] == [401] * 6 and codes[6] == 429                 # farklı e-postalarla parola püskürtme
        assert c.post("/api/auth/login", json={"email": "admin@test.com", "password": "x" * 300}).status_code == 422


def test_password_change_revokes_other_sessions(admin, login):
    other = login("admin@test.com")
    assert other.get("/api/me").status_code == 200
    assert admin.put("/api/me/password", json={"current": PW, "new": "yeni-parola-123"}).status_code == 200
    assert other.get("/api/me").status_code == 401 and admin.get("/api/me").status_code == 200


def test_viewer_cannot_see_webhook_secret(admin, login):
    s = admin.post("/api/suppliers", json={"name": "Acme", "webhook_url": "https://hooks.acme.com/x", "webhook_secret": "cok-gizli"}).json()
    admin.post("/api/users", json={"name": "v", "email": "v@x.com", "role": "viewer", "password": PW})
    v = login("v@x.com")
    assert "cok-gizli" not in v.get(f"/api/suppliers/{s['id']}").text and "cok-gizli" not in v.get("/api/suppliers").text
    assert admin.get(f"/api/suppliers/{s['id']}").json()["webhook_secret"] == "cok-gizli"


def test_ssrf_webhook_blocked(admin):
    s = admin.post("/api/suppliers", json={"name": "Acme", "webhook_url": "http://127.0.0.1:8000/api/users"}).json()
    r = admin.post(f"/api/suppliers/{s['id']}/webhook-test")
    assert r.status_code == 502 and "iç/yerel" in r.json()["detail"]


def test_idor_sweep_supplier_b_cannot_read_supplier_a(world, admin):
    """Tedarikçi B kullanıcısı, A'ya ait hiçbir kaydı id ile okuyamamalı."""
    den, sb = world["den"], world["sb"]
    a = world["a"]
    f = den.post("/api/findings", json={"supplier_id": a["id"], "title": "GIZLI-A-BULGU", "severity": "yüksek"}).json()
    den.post("/api/evidence", data={"audit_id": world["audit"]["id"]}, files={"file": ("a.pdf", b"%PDF-1.4 GIZLI-A")})
    den.post(f"/api/suppliers/{a['id']}/contracts", json={"title": "GIZLI-A-SOZLESME"})
    paths = sorted({r.path for r in admin.app.routes if getattr(r, "methods", None) and "GET" in r.methods and "{" in r.path
                    and r.path.startswith("/api/") and "public" not in r.path})
    leaks = []
    for p in paths:
        for i in range(1, 6):
            url = re.sub(r"\{[^}]+\}", str(i), p)
            r = sb.get(url)
            if r.status_code == 200 and ("GIZLI-A" in r.text or '"name":"A"' in r.text.replace(" ", "")):
                leaks.append(url)
    assert leaks == [], leaks
    assert sb.get(f"/api/findings/{f['id']}").status_code in (403, 404)
