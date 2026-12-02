"""IT / İç Denetim / Hukuk departmanları için Yönetici ve Sorumlu test hesapları ile yetki testleri."""
import pytest
from fastapi.testclient import TestClient

from app import auth

ACCOUNTS = auth.test_accounts()
MANAGERS = [a for a in ACCOUNTS if a["title"] == "Yönetici"]
STAFF = [a for a in ACCOUNTS if a["title"] == "Sorumlu"]


def _client(app, email, pw):
    c = TestClient(app)
    c.__enter__()
    r = c.post("/api/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, (email, r.text)
    return c


@pytest.fixture
def env(admin, app_db):
    r = admin.post("/api/test-accounts")
    assert r.status_code == 200
    pw = r.json()["password"]
    sup = admin.post("/api/suppliers", json={"name": "Deneme Tedarikçi"}).json()
    sup["set"] = admin.get("/api/question-sets").json()[0]["id"]
    clients = {a["email"]: _client(app_db, a["email"], pw) for a in ACCOUNTS}
    yield {"pw": pw, "sup": sup, "c": clients}
    for c in clients.values():
        c.__exit__(None, None, None)


def test_account_definitions():
    assert len(ACCOUNTS) == 6
    assert {(a["department"], a["title"]) for a in ACCOUNTS} == {(d, t) for d in ("IT", "İç Denetim", "Hukuk") for t in ("Yönetici", "Sorumlu")}
    assert all(a["email"].endswith("@test.local") for a in ACCOUNTS) and len({a["email"] for a in ACCOUNTS}) == 6


def test_accounts_created_with_departments(env, admin):
    lst = admin.get("/api/test-accounts").json()
    assert all(x["user"] and x["user"]["active"] for x in lst)
    assert {x["user"]["role"] for x in lst if x["title"] == "Yönetici"} == {"admin"}
    assert {x["user"]["role"] for x in lst if x["title"] == "Sorumlu"} == {"auditor"}
    assert {"IT", "İç Denetim", "Hukuk"} <= {d["name"] for d in admin.get("/api/org-units").json()}
    for a in ACCOUNTS:
        me = env["c"][a["email"]].get("/api/me").json()
        assert me["email"] == a["email"] and me["name"] == a["name"]


@pytest.mark.parametrize("a", MANAGERS, ids=[a["department"] for a in MANAGERS])
def test_manager_permissions(env, a):
    c, sid = env["c"][a["email"]], env["sup"]["id"]
    assert c.get("/api/users").status_code == 200
    assert c.get("/api/audit-logs").status_code == 200
    assert c.get("/api/settings").status_code == 200
    assert c.get("/api/test-accounts").status_code == 200
    assert c.get("/api/integrations/sso").status_code == 200
    assert c.post("/api/suppliers", json={"name": f"{a['department']} yeni tedarikçi"}).status_code == 201
    assert c.post(f"/api/suppliers/{sid}/audits", json={"audit_date": "2026-12-10", "question_set_ids": [env["sup"]["set"]]}).status_code == 201
    assert c.post("/api/findings", json={"supplier_id": sid, "title": "Bulgu", "severity": "orta"}).status_code == 201
    unit = next(d for d in c.get("/api/org-units").json() if d["name"] == a["department"])
    assert c.post(f"/api/suppliers/{sid}/owners", json={"unit_id": unit["id"], "role": "iş sahibi",
                                                         "owner_name": a["name"]}).status_code == 201


@pytest.mark.parametrize("a", STAFF, ids=[a["department"] for a in STAFF])
def test_staff_permissions(env, a):
    c, sid = env["c"][a["email"]], env["sup"]["id"]
    # yönetim ekranları kapalı
    for url in ("/api/users", "/api/audit-logs", "/api/test-accounts", "/api/integrations/sso", "/api/scheduler"):
        assert c.get(url).status_code == 403, url
    assert c.put("/api/settings", json={}).status_code == 403
    assert c.post("/api/users", json={"name": "x", "email": "x@x.com", "role": "admin", "password": "parola1234"}).status_code == 403
    assert c.post("/api/test-accounts").status_code == 403
    # günlük iş açık
    assert c.get("/api/suppliers").status_code == 200 and c.get("/api/dashboard").status_code == 200
    a_id = c.post(f"/api/suppliers/{sid}/audits", json={"audit_date": "2026-12-11", "question_set_ids": [env["sup"]["set"]]}).json()["id"]
    assert c.get(f"/api/audits/{a_id}").status_code == 200
    f = c.post("/api/findings", json={"supplier_id": sid, "title": f"{a['department']} bulgusu", "severity": "yüksek"})
    assert f.status_code == 201
    assert c.put(f"/api/findings/{f.json()['id']}", json={"status": "devam ediyor"}).status_code == 200
    unit = next(d for d in c.get("/api/org-units").json() if d["name"] == a["department"])
    assert c.post(f"/api/suppliers/{sid}/owners", json={"unit_id": unit["id"], "role": "teknik sorumlu"}).status_code == 201
    # kendi parolasını değiştirebilir, başkasının hesabına dokunamaz
    assert c.put("/api/users/1", json={"name": "x", "email": "admin@test.com", "role": "viewer"}).status_code == 403


def test_staff_cannot_approve_own_risk_acceptance(env):
    it_s = env["c"]["it.sorumlu@test.local"]
    hk_y = env["c"]["hukuk.yonetici@test.local"]
    f = it_s.post("/api/findings", json={"supplier_id": env["sup"]["id"], "title": "Risk kabulü denemesi", "severity": "orta"}).json()
    ex = it_s.post(f"/api/findings/{f['id']}/exceptions", json={"type": "risk kabulü", "reason": "Telafi edici kontrol var",
                                                                  "expires_at": "2027-06-30"})
    assert ex.status_code == 201, ex.text
    eid = ex.json()["id"]
    assert it_s.post(f"/api/exceptions/{eid}/decide", json={"decision": "approve"}).status_code in (403, 422)
    r = hk_y.post(f"/api/exceptions/{eid}/decide", json={"decision": "approve", "comment": "Hukuk onayı"})
    assert r.status_code == 200, r.text


def test_disable_and_reset(env, admin, app_db):
    assert admin.delete("/api/test-accounts").json()["disabled"] == 6
    c = TestClient(app_db)
    assert c.post("/api/auth/login", json={"email": "hukuk.sorumlu@test.local", "password": env["pw"]}).status_code == 401
    assert env["c"]["it.yonetici@test.local"].get("/api/me").status_code == 401        # oturumlar kapandı
    new_pw = admin.post("/api/test-accounts").json()["password"]
    assert new_pw != env["pw"]
    assert c.post("/api/auth/login", json={"email": "hukuk.sorumlu@test.local", "password": env["pw"]}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "hukuk.sorumlu@test.local", "password": new_pw}).status_code == 200
    assert len([u for u in admin.get("/api/users").json() if u["email"].endswith("@test.local")]) == 6   # yinelenmez
