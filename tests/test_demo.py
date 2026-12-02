"""Demo veri üretimi: saf plan kuralları, üretim/silme, yetki."""
import datetime as dt
import random

from app import demo
from conftest import PW


def test_plan_is_deterministic_and_consistent():
    today = dt.date(2026, 12, 2)
    p1, p2 = demo.build_plan(42, today), demo.build_plan(42, today)
    assert p1 == p2 and len(p1) == len(demo.COMPANIES)
    assert sorted(x["status"] for x in p1 if x["status"] != "aktif") == ["aday", "askıda", "çıkış sürecinde"]
    for x in p1:
        assert (x["status"] == "aday") == (not x["audits"])
        assert all(a["date"] < today.isoformat() and set(a["sets"]) <= set(x["sets"]) for a in x["audits"])
        assert [a["date"] for a in x["audits"]] == sorted(a["date"] for a in x["audits"])
        assert all(5 <= v <= 98 for vals in x["ratings"].values() for v in vals)


def test_answers_and_capa_fate():
    rng = random.Random(1)
    good = demo.random_answers([f"q{i}" for i in range(400)], "güçlü", rng)
    weak = demo.random_answers([f"q{i}" for i in range(400)], "zayıf", rng)
    bad = lambda a: sum(v == "uygun değil" for v in a.values())
    assert bad(good) < bad(weak)
    old = [demo.capa_fate(300, rng) for _ in range(300)]
    new = [demo.capa_fate(10, rng) for _ in range(300)]
    assert old.count("onaylandı") > 200 and "onaylandı" not in new


def test_generate_and_remove(admin, login):
    r = admin.post("/api/demo-data", json={"seed": 7})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["suppliers"] == len(demo.COMPANIES) and d["audits"] > 0 and d["findings"] > 0 and d["capa"] > 0
    sups = admin.get("/api/suppliers").json()
    assert {s["name"] for s in sups} == {c[0] for c in demo.COMPANIES} and all(s["demo"] for s in sups)
    df = next(s for s in sups if s["name"] == "DeFacto")
    full = admin.get(f"/api/suppliers/{df['id']}").json()
    assert "DEMO" in full["notes"] and full["owners"] and full["domains"] == ["defacto.com.tr"]
    assert not full["email"]                                            # gerçek firmaya bildirim gitmesin
    assert admin.get(f"/api/evidence?supplier_id={df['id']}&kind=sertifika").json()
    assert admin.get("/api/dashboard").status_code == 200 and admin.get("/api/capa").json()
    # elle eklenen tedarikçi demo silmeden etkilenmez
    mine = admin.post("/api/suppliers", json={"name": "Gerçek Tedarikçi"}).json()
    assert admin.post("/api/demo-data", json={"seed": 8}).json()["replaced"] == len(demo.COMPANIES)   # yeniden üretim çoğaltmaz
    assert len(admin.get("/api/suppliers").json()) == len(demo.COMPANIES) + 1
    assert admin.delete("/api/demo-data").json()["removed"] == len(demo.COMPANIES)
    assert [s["id"] for s in admin.get("/api/suppliers").json()] == [mine["id"]]
    assert admin.get("/api/demo-data").json()["count"] == 0


def test_demo_requires_user_manage(admin, login):
    admin.post("/api/users", json={"name": "d", "email": "d@x.com", "role": "auditor", "password": PW})
    d = login("d@x.com")
    assert d.get("/api/demo-data").status_code == 403
    assert d.post("/api/demo-data", json={}).status_code == 403
    assert d.delete("/api/demo-data").status_code == 403
