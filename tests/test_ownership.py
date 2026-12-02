"""Tedarikçi departman/birim sahipliği."""
import pytest

from app import importer, ownership
from conftest import PW


# ------------------------------------------------------------------ saf kurallar
def test_validate_unit_rules():
    v = ownership.validate_unit
    assert v("  Bilgi   Teknolojileri ", None, []) == "Bilgi Teknolojileri"
    with pytest.raises(ValueError, match="zaten var"):
        v("bilgi teknolojileri", None, [{"id": 1, "name": "Bilgi Teknolojileri"}])
    assert v("Bilgi Teknolojileri", None, [{"id": 1, "name": "Bilgi Teknolojileri"}], self_id=1) == "Bilgi Teknolojileri"
    with pytest.raises(ValueError, match="iki seviye"):
        v("Ağ", {"id": 5, "parent_id": 1}, [])                   # birimin altına birim olmaz
    with pytest.raises(ValueError, match="kendi altına"):
        v("BT", {"id": 3, "parent_id": None}, [], self_id=3)
    with pytest.raises(ValueError, match="Altında birim"):
        v("BT", {"id": 4, "parent_id": None}, [], self_id=3, has_children=True)
    with pytest.raises(ValueError):
        v("x", None, [])


def test_order_and_departments():
    owners = [{"role": "teknik sorumlu", "is_primary": False, "label": "BT › Altyapı", "department": "BT", "unit": "Altyapı"},
              {"role": "bütçe sahibi", "is_primary": False, "label": "Finans", "department": "Finans", "unit": "Finans"},
              {"role": "iş sahibi", "is_primary": True, "label": "Satın Alma", "department": "Satın Alma", "unit": "Satın Alma"},
              {"role": "iş sahibi", "is_primary": False, "label": "BT › Yazılım", "department": "BT", "unit": "Yazılım"}]
    assert [o["label"] for o in ownership.order_owners(owners)] == ["Satın Alma", "BT › Yazılım", "BT › Altyapı", "Finans"]
    assert ownership.departments_of(owners) == ["Satın Alma", "BT", "Finans"]
    assert ownership.unit_key(" Altyapı ", "BT") == ownership.unit_key("altyapı", "bt")


# ------------------------------------------------------------------ API
def test_units_and_owners_flow(world, admin):
    den, sa = world["den"], world["sa"]
    a = world["a"]["id"]
    bt = den.post("/api/org-units", json={"name": "Bilgi Teknolojileri"}).json()
    alt = den.post("/api/org-units", json={"name": "Altyapı", "parent_id": bt["id"]}).json()
    sat = den.post("/api/org-units", json={"name": "Satın Alma"}).json()
    assert den.post("/api/org-units", json={"name": "altyapı", "parent_id": bt["id"]}).status_code == 422
    assert den.post("/api/org-units", json={"name": "Ağ", "parent_id": alt["id"]}).status_code == 422
    tree = den.get("/api/org-units").json()
    assert [d["name"] for d in tree] == ["Bilgi Teknolojileri", "Satın Alma"] and tree[0]["units"][0]["name"] == "Altyapı"

    o1 = den.post(f"/api/suppliers/{a}/owners", json={"unit_id": alt["id"], "role": "teknik sorumlu", "owner_name": "Ali Veli",
                                                       "owner_email": "ALI@sirket.com"}).json()
    assert o1["is_primary"] and o1["label"] == "Bilgi Teknolojileri › Altyapı" and o1["owner_email"] == "ali@sirket.com"
    o2 = den.post(f"/api/suppliers/{a}/owners", json={"unit_id": sat["id"], "role": "iş sahibi", "is_primary": True}).json()
    assert o2["is_primary"] and o2["department"] == "Satın Alma"
    assert den.post(f"/api/suppliers/{a}/owners", json={"unit_id": sat["id"], "role": "iş sahibi"}).status_code == 409
    assert den.post(f"/api/suppliers/{a}/owners", json={"unit_id": sat["id"], "role": "patron"}).status_code == 422
    assert den.post(f"/api/suppliers/{a}/owners", json={"unit_id": sat["id"], "role": "diğer", "owner_email": "yok"}).status_code == 422
    lst = den.get(f"/api/suppliers/{a}/owners").json()
    assert [o["id"] for o in lst] == [o2["id"], o1["id"]] and not lst[1]["is_primary"]

    # listelerde ve detayda görünür
    sup = next(s for s in den.get("/api/suppliers").json() if s["id"] == a)
    assert [o["label"] for o in sup["owners"]] == ["Satın Alma", "Bilgi Teknolojileri › Altyapı"]
    assert next(x for x in den.get("/api/dashboard").json()["ranking"] if x["id"] == a)["owners"][0]["role"] == "iş sahibi"
    assert len(den.get(f"/api/suppliers/{a}").json()["owners"]) == 2

    # silme kuralları
    assert den.delete(f"/api/org-units/{bt['id']}").status_code == 409          # altında birim var
    assert den.delete(f"/api/org-units/{alt['id']}").status_code == 409         # kullanımda
    assert den.put(f"/api/org-units/{alt['id']}", json={"name": "Altyapı ve Ağ", "parent_id": bt["id"], "active": False}).status_code == 200
    assert den.get(f"/api/suppliers/{a}/owners").json()[1]["unit"] == "Altyapı ve Ağ"
    assert den.delete(f"/api/supplier-owners/{o2['id']}").status_code == 204
    assert den.get(f"/api/suppliers/{a}/owners").json()[0]["is_primary"]        # kalan kayıt birincil oldu

    # tedarikçi kullanıcısı sahiplik bilgisini görmez / değiştiremez
    assert sa.get(f"/api/suppliers/{a}/owners").status_code == 403
    assert sa.get("/api/org-units").status_code == 403
    assert "owners" not in sa.get(f"/api/suppliers/{a}").json()
    assert all("owners" not in s for s in sa.get("/api/suppliers").json())
    assert sa.post(f"/api/suppliers/{a}/owners", json={"unit_id": sat["id"]}).status_code == 403
    assert sa.delete(f"/api/supplier-owners/{o1['id']}").status_code == 403


def test_viewer_reads_only(admin, login):
    admin.post("/api/users", json={"name": "v", "email": "v@x.com", "role": "viewer", "password": PW})
    v = login("v@x.com")
    s = admin.post("/api/suppliers", json={"name": "Acme"}).json()
    u = admin.post("/api/org-units", json={"name": "Finans"}).json()
    admin.post(f"/api/suppliers/{s['id']}/owners", json={"unit_id": u["id"]})
    assert v.get(f"/api/suppliers/{s['id']}/owners").status_code == 200 and v.get("/api/org-units").status_code == 200
    assert v.post("/api/org-units", json={"name": "X departmanı"}).status_code == 403
    assert v.post(f"/api/suppliers/{s['id']}/owners", json={"unit_id": u["id"], "role": "diğer"}).status_code == 403


def test_import_with_department(admin):
    admin.post("/api/org-units", json={"name": "Satın Alma"})
    t = [["Firma adı", "Departman", "Birim", "İş sahibi", "İş sahibi e-posta"],
         ["Acme", "satın alma", "Lojistik", "Ayşe", "ayse@x.com"],
         ["Beta", "", "Pazarlama", "", ""],
         ["Gama", "Finans", "", "", "bozuk"]]
    recs = importer.parse_rows(t, {}, set())
    assert (recs[0]["department"], recs[0]["unit"], recs[0]["owner_name"]) == ("satın alma", "Lojistik", "Ayşe")
    assert recs[1]["department"] == "Pazarlama" and recs[1]["unit"] is None and recs[1]["warnings"]
    assert recs[2]["errors"]
    csv = "\n".join(";".join(r) for r in t).encode()
    prev = admin.post("/api/import/suppliers", files={"file": ("t.csv", csv)}, data={"commit": "false"}).json()
    w = " ".join(" ".join(r["warnings"]) for r in prev["rows"])
    assert "Yeni birim eklenecek: satın alma › Lojistik" in w and "Yeni departman eklenecek: Pazarlama" in w
    assert "Yeni departman eklenecek: satın alma" not in w                        # mevcut departman eşleşti
    r = admin.post("/api/import/suppliers", files={"file": ("t.csv", csv)}, data={"commit": "true"}).json()
    assert r["created"] == 2
    tree = {d["name"]: [u["name"] for u in d["units"]] for d in admin.get("/api/org-units").json()}
    assert tree == {"Pazarlama": [], "Satın Alma": ["Lojistik"]}
    acme = next(s for s in admin.get("/api/suppliers").json() if s["name"] == "Acme")
    assert acme["owners"][0]["label"] == "Satın Alma › Lojistik" and acme["owners"][0]["owner_name"] == "Ayşe"
