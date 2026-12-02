"""Tedarikçi sahipliği: kurum içi departman → birim ağacı ve tedarikçi başına sahiplik kayıtları.

* Departman/birim listesi elle yönetilir (iki seviye: departman ve altındaki birimler).
* Bir tedarikçinin birden çok sahibi olabilir (ör. iş sahibi Satın Alma, teknik sorumlu BT › Altyapı); biri "birincil".
* Sahiplik bilgisi kurum içidir; tedarikçi kullanıcıları göremez.
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import auth
from .auth import ensure_supplier_access, is_supplier_user
from .db import get_db, row, rows

router = APIRouter()
ROLES = ("iş sahibi", "teknik sorumlu", "bütçe sahibi", "kullanıcı birim", "diğer")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ------------------------------------------------------------------ saf kurallar
def _fold(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip()).casefold().replace("i̇", "i")


def validate_unit(name: str, parent: Optional[dict], siblings: list[dict], self_id: Optional[int] = None,
                  has_children: bool = False) -> str:
    """Saf: departman/birim adını ve hiyerarşiyi doğrular, temizlenmiş adı döner.
    parent=None → departman; parent bir departman olmalı (en fazla iki seviye)."""
    clean = re.sub(r"\s+", " ", (name or "").strip())
    if not 2 <= len(clean) <= 80:
        raise ValueError("Ad 2-80 karakter olmalı.")
    if parent is not None:
        if parent.get("parent_id"):
            raise ValueError("Birim yalnızca bir departmanın altına eklenebilir (en fazla iki seviye).")
        if self_id is not None and parent["id"] == self_id:
            raise ValueError("Bir kayıt kendi altına taşınamaz.")
        if has_children:
            raise ValueError("Altında birim olan bir departman başka bir departmanın altına taşınamaz.")
    if any(_fold(s["name"]) == _fold(clean) and s["id"] != self_id for s in siblings):
        raise ValueError(f"'{clean}' zaten var.")
    return clean


def unit_key(name: str, parent_name: Optional[str]) -> tuple[str, str]:
    """Saf: büyük/küçük harf ve boşluktan bağımsız karşılaştırma anahtarı."""
    return (_fold(parent_name or ""), _fold(name))


def ensure_unit(db, dept_name: str, unit_name: Optional[str] = None) -> int:
    """Departmanı (ve verilmişse altındaki birimi) bulur, yoksa oluşturur; birimin (yoksa departmanın) id'sini döner."""
    def find_or_create(name: str, parent_id: Optional[int]) -> int:
        name = re.sub(r"\s+", " ", name.strip())[:80]
        for r in db.execute("SELECT id, name FROM org_units WHERE parent_id IS ?", (parent_id,)):
            if _fold(r["name"]) == _fold(name):
                return r["id"]
        uid = db.execute("INSERT INTO org_units (name, parent_id) VALUES (?,?)", (name, parent_id)).lastrowid
        auth.log("org_unit.create", "org_unit", uid, {"name": name, "parent_id": parent_id, "source": "içe aktarma"}, db=db)
        return uid
    dep = find_or_create(dept_name, None)
    return find_or_create(unit_name, dep) if unit_name else dep


def unit_label(unit_name: str, dept_name: Optional[str]) -> str:
    return f"{dept_name} › {unit_name}" if dept_name else unit_name


def order_owners(owners: list[dict]) -> list[dict]:
    """Saf: birincil sahip önce, sonra rol sırası, sonra ad."""
    return sorted(owners, key=lambda o: (not o.get("is_primary"), ROLES.index(o["role"]) if o["role"] in ROLES else 99,
                                         o.get("label") or ""))


def departments_of(owners: list[dict]) -> list[str]:
    """Saf: sahiplik kayıtlarındaki tekil departman adları (sıralı)."""
    seen = []
    for o in order_owners(owners):
        d = o.get("department") or o.get("unit")
        if d and d not in seen:
            seen.append(d)
    return seen


# ------------------------------------------------------------------ yardımcılar
def _internal_only():
    if is_supplier_user():
        raise HTTPException(403, "Sahiplik bilgisi yalnızca kurum kullanıcılarına açıktır.")


OWNER_SELECT = ("SELECT o.*, u.name AS unit, u.parent_id, d.id AS department_id, d.name AS department "
                "FROM supplier_owners o JOIN org_units u ON u.id=o.unit_id LEFT JOIN org_units d ON d.id=u.parent_id")


def _decorate(o: dict) -> dict:
    o["is_primary"] = bool(o["is_primary"])
    if not o["parent_id"]:                       # doğrudan departmana bağlı sahiplik
        o["department_id"], o["department"] = o["unit_id"], o["unit"]
    o["label"] = unit_label(o["unit"], o["department"] if o["parent_id"] else None)
    return o


def owners_by_supplier(db, supplier_ids: Optional[list[int]] = None) -> dict[int, list[dict]]:
    """Tek sorguda tedarikçi → sahiplik listesi (liste ekranları için; N+1 yok)."""
    q, p = OWNER_SELECT, []
    if supplier_ids is not None:
        if not supplier_ids:
            return {}
        q += f" WHERE o.supplier_id IN ({','.join('?' * len(supplier_ids))})"
        p = supplier_ids
    out: dict[int, list[dict]] = {}
    for o in rows(db.execute(q, p).fetchall()):
        out.setdefault(o["supplier_id"], []).append(_decorate(o))
    return {k: order_owners(v) for k, v in out.items()}


# ------------------------------------------------------------------ departman / birim
class UnitIn(BaseModel):
    name: str = Field(max_length=200)
    parent_id: Optional[int] = None
    active: bool = True


def _units(db) -> list[dict]:
    return rows(db.execute(
        "SELECT u.*, (SELECT COUNT(*) FROM supplier_owners o WHERE o.unit_id=u.id) AS owner_count, "
        "(SELECT COUNT(DISTINCT o.supplier_id) FROM supplier_owners o JOIN org_units x ON x.id=o.unit_id "
        " WHERE x.id=u.id OR x.parent_id=u.id) AS supplier_count FROM org_units u ORDER BY u.name COLLATE NOCASE").fetchall())


@router.get("/api/org-units")
def list_units():
    """Departmanlar ve altlarındaki birimler (ağaç)."""
    _internal_only()
    with get_db() as db:
        all_ = _units(db)
    for u in all_:
        u["active"] = bool(u["active"])
    depts = [u for u in all_ if not u["parent_id"]]
    for d in depts:
        d["units"] = [u for u in all_ if u["parent_id"] == d["id"]]
    return depts


def _validate(db, body: UnitIn, self_id: Optional[int] = None) -> str:
    parent = None
    if body.parent_id is not None:
        parent = row(db.execute("SELECT * FROM org_units WHERE id=?", (body.parent_id,)).fetchone())
        if not parent:
            raise HTTPException(404, "Üst departman bulunamadı")
    sib = rows(db.execute("SELECT id, name FROM org_units WHERE parent_id IS ?", (body.parent_id,)).fetchall())
    kids = bool(self_id and db.execute("SELECT 1 FROM org_units WHERE parent_id=?", (self_id,)).fetchone())
    try:
        return validate_unit(body.name, parent, sib, self_id, kids)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.post("/api/org-units", status_code=201)
def create_unit(body: UnitIn):
    _internal_only()
    with get_db() as db:
        name = _validate(db, body)
        uid = db.execute("INSERT INTO org_units (name, parent_id, active) VALUES (?,?,?)",
                         (name, body.parent_id, int(body.active))).lastrowid
        auth.log("org_unit.create", "org_unit", uid, {"name": name, "parent_id": body.parent_id}, db=db)
        return row(db.execute("SELECT * FROM org_units WHERE id=?", (uid,)).fetchone())


@router.put("/api/org-units/{uid}")
def update_unit(uid: int, body: UnitIn):
    _internal_only()
    with get_db() as db:
        if not db.execute("SELECT 1 FROM org_units WHERE id=?", (uid,)).fetchone():
            raise HTTPException(404, "Kayıt bulunamadı")
        name = _validate(db, body, uid)
        db.execute("UPDATE org_units SET name=?, parent_id=?, active=? WHERE id=?", (name, body.parent_id, int(body.active), uid))
        auth.log("org_unit.update", "org_unit", uid, {"name": name, "parent_id": body.parent_id, "active": body.active}, db=db)
        return row(db.execute("SELECT * FROM org_units WHERE id=?", (uid,)).fetchone())


@router.delete("/api/org-units/{uid}", status_code=204)
def delete_unit(uid: int):
    _internal_only()
    with get_db() as db:
        u = row(db.execute("SELECT * FROM org_units WHERE id=?", (uid,)).fetchone())
        if not u:
            raise HTTPException(404, "Kayıt bulunamadı")
        if db.execute("SELECT 1 FROM org_units WHERE parent_id=?", (uid,)).fetchone():
            raise HTTPException(409, "Altında birim olan departman silinemez; önce birimleri silin veya taşıyın.")
        n = db.execute("SELECT COUNT(*) FROM supplier_owners WHERE unit_id=?", (uid,)).fetchone()[0]
        if n:
            raise HTTPException(409, f"{n} tedarikçi sahipliğinde kullanılıyor; silmek yerine pasifleştirin.")
        db.execute("DELETE FROM org_units WHERE id=?", (uid,))
        auth.log("org_unit.delete", "org_unit", uid, {"name": u["name"]}, db=db)


# ------------------------------------------------------------------ tedarikçi sahiplikleri
class OwnerIn(BaseModel):
    unit_id: int
    role: Literal[ROLES] = "iş sahibi"  # type: ignore[valid-type]
    owner_name: Optional[str] = Field(default=None, max_length=120)
    owner_email: Optional[str] = Field(default=None, max_length=254)
    is_primary: bool = False
    note: Optional[str] = Field(default=None, max_length=1000)


def _clean_owner(db, body: OwnerIn) -> dict:
    u = db.execute("SELECT active FROM org_units WHERE id=?", (body.unit_id,)).fetchone()
    if not u:
        raise HTTPException(404, "Departman/birim bulunamadı")
    d = body.model_dump()
    d["owner_name"] = (d["owner_name"] or "").strip() or None
    d["owner_email"] = (d["owner_email"] or "").strip().lower() or None
    d["note"] = (d["note"] or "").strip() or None
    if d["owner_email"] and not EMAIL_RE.match(d["owner_email"]):
        raise HTTPException(422, "Geçersiz e-posta adresi")
    return d


def _get_owner(db, oid: int) -> dict:
    o = row(db.execute(OWNER_SELECT + " WHERE o.id=?", (oid,)).fetchone())
    if not o:
        raise HTTPException(404, "Sahiplik kaydı bulunamadı")
    ensure_supplier_access(o["supplier_id"])
    return _decorate(o)


def _save(db, sid: int, d: dict, oid: Optional[int] = None) -> int:
    dup = db.execute("SELECT id FROM supplier_owners WHERE supplier_id=? AND unit_id=? AND role=? AND id IS NOT ?",
                     (sid, d["unit_id"], d["role"], oid)).fetchone()
    if dup:
        raise HTTPException(409, "Bu birim bu rolle zaten ekli.")
    first = not db.execute("SELECT 1 FROM supplier_owners WHERE supplier_id=? AND id IS NOT ?", (sid, oid)).fetchone()
    primary = d["is_primary"] or first                     # ilk sahiplik otomatik birincil
    if primary:
        db.execute("UPDATE supplier_owners SET is_primary=0 WHERE supplier_id=?", (sid,))
    vals = (d["unit_id"], d["role"], d["owner_name"], d["owner_email"], int(primary), d["note"])
    if oid is None:
        return db.execute("INSERT INTO supplier_owners (unit_id, role, owner_name, owner_email, is_primary, note, supplier_id, created_by) "
                          "VALUES (?,?,?,?,?,?,?,?)", (*vals, sid, auth.current_user().get("name"))).lastrowid
    db.execute("UPDATE supplier_owners SET unit_id=?, role=?, owner_name=?, owner_email=?, is_primary=?, note=?, "
               "updated_at=datetime('now') WHERE id=?", (*vals, oid))
    return oid


@router.get("/api/suppliers/{sid}/owners")
def list_owners(sid: int):
    _internal_only()
    ensure_supplier_access(sid)
    with get_db() as db:
        if not db.execute("SELECT 1 FROM suppliers WHERE id=?", (sid,)).fetchone():
            raise HTTPException(404, "Tedarikçi bulunamadı")
        return owners_by_supplier(db, [sid]).get(sid, [])


@router.post("/api/suppliers/{sid}/owners", status_code=201)
def add_owner(sid: int, body: OwnerIn):
    _internal_only()
    ensure_supplier_access(sid)
    with get_db() as db:
        if not db.execute("SELECT 1 FROM suppliers WHERE id=?", (sid,)).fetchone():
            raise HTTPException(404, "Tedarikçi bulunamadı")
        d = _clean_owner(db, body)
        oid = _save(db, sid, d)
        o = _get_owner(db, oid)
        auth.log("supplier.owner_add", "supplier", sid, {"unit": o["label"], "role": o["role"], "owner": o["owner_name"]}, db=db)
        return o


@router.put("/api/supplier-owners/{oid}")
def update_owner(oid: int, body: OwnerIn):
    _internal_only()
    with get_db() as db:
        cur = _get_owner(db, oid)
        d = _clean_owner(db, body)
        _save(db, cur["supplier_id"], d, oid)
        o = _get_owner(db, oid)
        auth.log("supplier.owner_update", "supplier", cur["supplier_id"], {"unit": o["label"], "role": o["role"]}, db=db)
        return o


@router.delete("/api/supplier-owners/{oid}", status_code=204)
def delete_owner(oid: int):
    _internal_only()
    with get_db() as db:
        o = _get_owner(db, oid)
        db.execute("DELETE FROM supplier_owners WHERE id=?", (oid,))
        if o["is_primary"]:                               # birincil silinirse kalan ilk kayıt birincil olur
            nxt = db.execute("SELECT id FROM supplier_owners WHERE supplier_id=? ORDER BY id LIMIT 1", (o["supplier_id"],)).fetchone()
            if nxt:
                db.execute("UPDATE supplier_owners SET is_primary=1 WHERE id=?", (nxt[0],))
        auth.log("supplier.owner_delete", "supplier", o["supplier_id"], {"unit": o["label"], "role": o["role"]}, db=db)
