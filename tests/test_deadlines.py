"""Süresi yaklaşan işler için e-posta hatırlatmaları."""
import datetime as dt

import pytest

from app import deadlines, notify
from conftest import PW

D = lambda n: (dt.date.today() + dt.timedelta(days=n)).isoformat()


# ------------------------------------------------------------------ saf kurallar
def test_normalize_days():
    assert deadlines.normalize_days("30, 15;7, 15") == [30, 15, 7]
    assert deadlines.normalize_days([0]) == [0]
    for bad in ("", "abc", "400", "-1", "1,2,3,4,5,6"):
        with pytest.raises(ValueError):
            deadlines.normalize_days(bad)


def test_default_and_merge_config():
    c = deadlines.default_config()
    assert all(t["days"] == [15] and t["enabled"] for t in c["types"].values())
    m = deadlines.merge_config({"types": {"capa": {"days": "30,3", "to": "tedarikçi"}, "contract": {"to": "ikisi"},
                                          "certificate": {"days": "bozuk"}, "yok": {}}, "enabled": "evet"})
    assert m["types"]["capa"] == {"enabled": True, "days": [30, 3], "to": "tedarikçi"}
    assert m["types"]["contract"]["to"] == "biz"                 # iç bilgi tedarikçiye gitmez
    assert m["types"]["certificate"]["days"] == [15] and "yok" not in m["types"] and m["enabled"] is True


def test_pick_threshold():
    p = deadlines.pick_threshold
    assert p(20, [15], set()) is None
    assert p(15, [15], set()) == 15 and p(3, [15], set()) == 15
    assert p(3, [15], {15}) is None
    assert p(14, [30, 15, 7], {30}) == 15
    assert p(5, [30, 15, 7], set()) == 7                       # birikmiş eski eşikler gönderilmez
    assert p(-1, [15], set()) is None                          # vadesi geçen: gecikme hatırlatması ayrı
    assert p(0, [15, 0], {15}) == 0


def test_render_digest_hides_internal_for_supplier():
    items = [{"due": D(10), "days_left": 10, "label": "CAPA termini", "supplier": "Acme", "title": "Yedekleme"},
             {"due": D(1), "days_left": 1, "label": "Sertifika bitişi", "supplier": "Acme", "title": "ISO 9001"}]
    subj, text, body = deadlines.render_digest(items, "tedarikçi", "ABC A.Ş.", "https://x.com")
    assert subj.startswith("[ABC A.Ş.]") and "2 kaydın" in subj and "yarın" in subj
    assert deadlines.tr_date("2026-12-09") == "09.12.2026" and deadlines.tr_date(D(1)) in text
    assert "Acme" not in text and text.index("ISO 9001") < text.index("Yedekleme") and "https://x.com" in body
    _, text2, _ = deadlines.render_digest(items, "biz", "", "")
    assert "Acme" in text2


# ------------------------------------------------------------------ uçtan uca
@pytest.fixture
def mails(admin, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda s, to, subj, text, html: sent.append({"to": to, "subject": subj, "text": text}))
    assert admin.put("/api/settings", json={"smtp_host": "smtp.x.com", "smtp_from": "denetim@kurum.com"}).status_code == 200
    return sent


def test_run_sends_once_to_right_people(admin, mails):
    s = admin.post("/api/suppliers", json={"name": "Acme", "notify_emails": "kalite@acme.com"}).json()
    sid = s["id"]
    u = admin.post("/api/org-units", json={"name": "Satın Alma"}).json()
    admin.post(f"/api/suppliers/{sid}/owners", json={"unit_id": u["id"], "owner_name": "Ayşe", "owner_email": "ayse@kurum.com"})
    admin.post("/api/capa", json={"supplier_id": sid, "title": "Yedekleme testi", "due_date": D(10)})
    admin.post("/api/capa", json={"supplier_id": sid, "title": "Uzak CAPA", "due_date": D(40)})          # henüz değil
    admin.post(f"/api/suppliers/{sid}/contracts", json={"title": "Hizmet sözleşmesi", "end_date": D(70), "notice_days": 60})
    admin.post("/api/evidence", data={"supplier_id": sid, "kind": "sertifika", "expires_at": D(15)}, files={"file": ("c.pdf", b"%PDF-1.4 x")})
    demo = admin.post("/api/suppliers", json={"name": "Demo", "notify_emails": "d@demo.com"}).json()
    from app.db import get_db
    with get_db() as db:
        db.execute("UPDATE suppliers SET demo=1 WHERE id=?", (demo["id"],))
    admin.post("/api/capa", json={"supplier_id": demo["id"], "title": "Demo CAPA", "due_date": D(3)})

    prev = admin.get("/api/deadline-notices/preview").json()
    assert prev["smtp_ready"] and {g["to"] for g in prev["plan"]} == {"admin@test.com", "ayse@kurum.com", "kalite@acme.com"}

    r = admin.post("/api/deadline-notices/run").json()
    assert r["emails"] == 3 and "failed" not in r
    by = {m["to"][0]: m for m in mails}
    internal = by["admin@test.com"]["text"]
    assert "Yedekleme testi" in internal and "fesih ihbarı" in internal and "Acme" in internal and "Uzak CAPA" not in internal
    assert "Demo CAPA" not in internal
    sup = by["kalite@acme.com"]["text"]
    assert "Yedekleme testi" in sup and "c.pdf" in sup and "sözleşme" not in sup.lower()    # sözleşme iç bilgi
    assert "Acme" in by["ayse@kurum.com"]["text"]

    mails.clear()
    assert admin.post("/api/deadline-notices/run").json()["emails"] == 0 and not mails       # aynı hatırlatma tekrar gitmez
    assert len(admin.get("/api/deadline-notices/log").json()) >= 4


def test_config_api_and_disable(admin, mails):
    sid = admin.post("/api/suppliers", json={"name": "Acme", "notify_emails": "k@acme.com"}).json()["id"]
    admin.post("/api/capa", json={"supplier_id": sid, "title": "CAPA-1", "due_date": D(25)})
    c = admin.get("/api/deadline-notices/config").json()
    assert c["types"]["capa"]["days"] == [15] and c["internal_resolved"] == ["admin@test.com"]
    assert admin.post("/api/deadline-notices/run").json()["emails"] == 0                       # 25 gün > 15
    r = admin.put("/api/deadline-notices/config", json={"internal_emails": "ekip@kurum.com", "types": {"capa": {"days": "30, 7", "to": "biz"}}})
    assert r.status_code == 200 and r.json()["types"]["capa"]["days"] == [30, 7]
    assert admin.post("/api/deadline-notices/run").json()["emails"] == 1 and mails[-1]["to"] == ["ekip@kurum.com"]
    assert admin.put("/api/deadline-notices/config", json={"types": {"capa": {"days": "abc"}}}).status_code == 422
    assert admin.put("/api/deadline-notices/config", json={"internal_emails": "bozuk"}).status_code == 422
    admin.put("/api/deadline-notices/config", json={"enabled": False})
    admin.post("/api/capa", json={"supplier_id": sid, "title": "CAPA-2", "due_date": D(2)})
    assert admin.get("/api/deadline-notices/preview").json()["plan"] == []


def test_no_smtp_does_not_mark_sent(admin, monkeypatch):
    sid = admin.post("/api/suppliers", json={"name": "Acme"}).json()["id"]
    admin.post("/api/capa", json={"supplier_id": sid, "title": "CAPA", "due_date": D(5)})
    assert "SMTP" in admin.post("/api/deadline-notices/run").json()["skipped"]
    assert admin.get("/api/deadline-notices/log").json() == []


def test_scheduler_runs_deadlines(admin, mails):
    sid = admin.post("/api/suppliers", json={"name": "Acme"}).json()["id"]
    admin.post("/api/capa", json={"supplier_id": sid, "title": "CAPA", "due_date": D(5)})
    r = admin.post("/api/scheduler/run").json()
    assert r["ran"]["deadlines"]["emails"] == 1 and r["jobs"]["deadlines"]["last_run"]


def test_permissions(admin, login):
    admin.post("/api/users", json={"name": "d", "email": "d@x.com", "role": "auditor", "password": PW})
    d = login("d@x.com")
    for m, url in (("get", "/api/deadline-notices/config"), ("get", "/api/deadline-notices/preview"), ("post", "/api/deadline-notices/run"),
                   ("get", "/api/deadline-notices/log")):
        assert getattr(d, m)(url).status_code == 403, url
    assert d.put("/api/deadline-notices/config", json={}).status_code == 403
