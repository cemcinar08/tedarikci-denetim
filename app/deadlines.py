"""Süresi yaklaşan işler için e-posta hatırlatmaları (planlı denetim, öz-değerlendirme, CAPA, bulgu, sertifika, sözleşme, risk kabulü).

Her tür için "kaç gün önce" (varsayılan 15) ve alıcı (biz / tedarikçi / ikisi) ayarlanır. "Biz" = ayarlardaki kurum adresleri
(boşsa aktif Yönetici kullanıcılar) + isteğe bağlı tedarikçinin departman sahipleri. Her alıcıya günde tek toplu e-posta gider;
aynı kayıt aynı eşik için bir kez bildirilir (termin değişirse yeniden). Demo ve pasif tedarikçiler atlanır.
"""
from __future__ import annotations

import datetime as dt
import html
import json
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import auth
from .db import get_db, rows

router = APIRouter()
TYPES = {  # tür: (etiket, varsayılan alıcı, tedarikçiye gidebilir mi)
    "audit": ("Planlı denetim", "ikisi", True),
    "self_assessment": ("Öz-değerlendirme son tarihi", "ikisi", True),
    "capa": ("CAPA termini", "ikisi", True),
    "finding": ("Bulgu termini", "biz", True),
    "certificate": ("Sertifika bitişi", "ikisi", True),
    "contract": ("Sözleşme fesih ihbarı / bitişi", "biz", False),
    "waiver": ("Risk kabulü bitişi", "biz", False),
}
DEFAULT_DAYS = [15]
AUDIENCES = ("biz", "tedarikçi", "ikisi")


# ------------------------------------------------------------------ saf kurallar
def default_config() -> dict:
    return {"enabled": True, "internal_emails": "", "include_owners": True,
            "types": {k: {"enabled": True, "days": list(DEFAULT_DAYS), "to": v[1]} for k, v in TYPES.items()}}


def normalize_days(days) -> list[int]:
    """Saf: '30, 15, 7' veya liste -> [30, 15, 7] (tekil, azalan, 0-365, en çok 5)."""
    if isinstance(days, str):
        days = [x for x in days.replace(";", ",").split(",") if x.strip()]
    out = set()
    for d in days or []:
        try:
            n = int(str(d).strip())
        except ValueError:
            raise ValueError(f"Gün sayısı tam sayı olmalı: {d}")
        if not 0 <= n <= 365:
            raise ValueError("Gün sayısı 0 ile 365 arasında olmalı.")
        out.add(n)
    if not out:
        raise ValueError("En az bir gün sayısı girin.")
    if len(out) > 5:
        raise ValueError("En fazla 5 hatırlatma günü girilebilir.")
    return sorted(out, reverse=True)


def merge_config(stored: Optional[dict]) -> dict:
    """Saf: kayıtlı ayarı varsayılanlarla birleştirir (yeni türler varsayılanla gelir, bozuk değerler düzeltilir)."""
    c = default_config()
    s = stored or {}
    for k in ("enabled", "include_owners"):
        if isinstance(s.get(k), bool):
            c[k] = s[k]
    if isinstance(s.get("internal_emails"), str):
        c["internal_emails"] = s["internal_emails"]
    for k, t in (s.get("types") or {}).items():
        if k not in TYPES or not isinstance(t, dict):
            continue
        cur = c["types"][k]
        if isinstance(t.get("enabled"), bool):
            cur["enabled"] = t["enabled"]
        try:
            cur["days"] = normalize_days(t.get("days", cur["days"]))
        except ValueError:
            pass
        if t.get("to") in AUDIENCES:
            cur["to"] = t["to"] if TYPES[k][2] else "biz"
    return c


def pick_threshold(days_left: int, days: list[int], already_sent: set[int]) -> Optional[int]:
    """Saf: bugün gönderilecek eşik. Geçilen en küçük eşik (önceden gönderilmediyse); vadesi geçmişse None.

    Örn. [30, 15, 7] ve 14 gün kaldı -> 15. Sistem ilk kez 5 gün kala çalışırsa yalnızca 7 gönderilir (birikmiş tekrar yok)."""
    if days_left < 0:
        return None
    crossed = [d for d in days if days_left <= d]
    if not crossed:
        return None
    t = min(crossed)
    return None if t in already_sent else t


def audiences_for(to: str) -> list[str]:
    return {"biz": ["biz"], "tedarikçi": ["tedarikçi"], "ikisi": ["biz", "tedarikçi"]}[to]


def when_text(days_left: int) -> str:
    return "bugün" if days_left == 0 else "yarın" if days_left == 1 else f"{days_left} gün sonra"


def tr_date(iso: str) -> str:
    y, m, d = iso[:10].split("-")
    return f"{d}.{m}.{y}"


def render_digest(items: list[dict], audience: str, org: str, base_url: str = "") -> tuple[str, str, str]:
    """Saf: alıcıya gidecek toplu e-postanın konu, metin ve HTML'i. Tedarikçiye giden metinde iç bilgi yer almaz."""
    items = sorted(items, key=lambda x: (x["due"], x["supplier"], x["label"]))
    org = org or "Tedarikçi Denetim"
    soonest = min(i["days_left"] for i in items)
    subject = f"[{org}] Hatırlatma: {len(items)} kaydın süresi yaklaşıyor (en yakını {when_text(soonest)})"
    intro = ("Aşağıdaki kayıtların süresi yaklaşıyor. Lütfen tedarikçi portalından zamanında tamamlayın."
             if audience == "tedarikçi" else "Süresi yaklaşan tedarikçi kayıtları:")
    lines = [f"- {tr_date(i['due'])} ({when_text(i['days_left'])}) · {i['label']}" + ("" if audience == "tedarikçi" else f" · {i['supplier']}")
             + f": {i['title']}" for i in items]
    link = f"\n\nUygulama: {base_url}" if base_url else ""
    text = f"{intro}\n\n" + "\n".join(lines) + link + "\n\nBu e-posta otomatik hatırlatmadır."
    tr = "".join(
        f"<tr><td style='padding:4px 10px 4px 0;white-space:nowrap'><b>{tr_date(i['due'])}</b><br><span style='color:#666'>{html.escape(when_text(i['days_left']))}</span></td>"
        f"<td style='padding:4px 10px 4px 0'>{html.escape(i['label'])}</td>"
        + ("" if audience == "tedarikçi" else f"<td style='padding:4px 10px 4px 0'>{html.escape(i['supplier'])}</td>")
        + f"<td style='padding:4px 0'>{html.escape(i['title'])}</td></tr>" for i in items)
    body = (f"<p>{html.escape(intro)}</p><table style='border-collapse:collapse;font-size:14px'>{tr}</table>"
            + (f"<p><a href='{html.escape(base_url)}'>Uygulamayı aç</a></p>" if base_url else "")
            + "<p style='color:#888;font-size:12px'>Bu e-posta otomatik hatırlatmadır.</p>")
    return subject, text, body


# ------------------------------------------------------------------ veri
def get_config(db) -> dict:
    r = db.execute("SELECT value FROM settings WHERE key='deadline_notices'").fetchone()
    try:
        return merge_config(json.loads(r[0]) if r and r[0] else None)
    except ValueError:
        return default_config()


def upcoming(db, today: dt.date, horizon: int = 366) -> list[dict]:
    """Bugünden itibaren `horizon` gün içinde vadesi gelen tüm kayıtlar (demo/pasif tedarikçiler hariç)."""
    t, end = today.isoformat(), (today + dt.timedelta(days=horizon)).isoformat()
    sup = "JOIN suppliers s ON s.id={}.supplier_id AND s.demo=0 AND s.status!='pasif'"
    out = []

    def add(kind, eid, sid, sname, due, title):
        out.append({"kind": kind, "id": eid, "supplier_id": sid, "supplier": sname, "due": due[:10], "title": title,
                    "label": TYPES[kind][0], "days_left": (dt.date.fromisoformat(due[:10]) - today).days})

    for r in rows(db.execute(f"SELECT a.id, a.supplier_id, s.name, a.audit_date, a.set_names, a.audit_type FROM audits a {sup.format('a')} "
                             "WHERE a.respondent='denetçi' AND a.status IN ('planlandı','devam ediyor') AND a.audit_date BETWEEN ? AND ?", (t, end))):
        add("audit", r["id"], r["supplier_id"], r["name"], r["audit_date"], f"{r['audit_type']} denetim — {', '.join(r['set_names'] or [])}")
    for r in rows(db.execute(f"SELECT a.id, a.supplier_id, s.name, a.due_date, a.set_names FROM audits a {sup.format('a')} WHERE a.respondent='tedarikçi' "
                             "AND a.status IN ('gönderildi','yanıtlanıyor','revizyon istendi') AND a.due_date BETWEEN ? AND ?", (t, end))):
        add("self_assessment", r["id"], r["supplier_id"], r["name"], r["due_date"], f"Öz-değerlendirme anketi — {', '.join(r['set_names'] or [])}")
    for r in rows(db.execute(f"SELECT c.id, c.supplier_id, s.name, c.due_date, c.title FROM capa_items c {sup.format('c')} "
                             "WHERE c.status IN ('açık','reddedildi') AND c.due_date BETWEEN ? AND ?", (t, end))):
        add("capa", r["id"], r["supplier_id"], r["name"], r["due_date"], r["title"])
    for r in rows(db.execute(f"SELECT f.id, f.supplier_id, s.name, f.due_date, f.title FROM findings f {sup.format('f')} "
                             "WHERE f.status IN ('açık','devam ediyor') AND f.due_date BETWEEN ? AND ? "
                             "AND NOT EXISTS (SELECT 1 FROM capa_items c WHERE c.finding_id=f.id)", (t, end))):
        add("finding", r["id"], r["supplier_id"], r["name"], r["due_date"], r["title"])
    for r in rows(db.execute(f"SELECT e.id, e.supplier_id, s.name, e.expires_at, e.title, e.original_name FROM evidence_files e {sup.format('e')} "
                             "WHERE e.kind='sertifika' AND e.expires_at BETWEEN ? AND ?", (t, end))):
        add("certificate", r["id"], r["supplier_id"], r["name"], r["expires_at"], r["title"] or r["original_name"])
    for r in rows(db.execute(f"SELECT c.*, s.name AS sname FROM contracts c {sup.format('c')} WHERE c.end_date >= ?", (t,))):
        notice = (dt.date.fromisoformat(r["end_date"]) - dt.timedelta(days=r["notice_days"] or 0)).isoformat()
        if r["notice_days"] and notice >= t:
            add("contract", r["id"], r["supplier_id"], r["sname"], notice,
                f"{r['title']} — fesih ihbarı son günü (sözleşme bitişi {tr_date(r['end_date'])}{', otomatik yenilenir' if r['auto_renew'] else ''})")
        elif r["end_date"] <= end:
            add("contract", r["id"], r["supplier_id"], r["sname"], r["end_date"], f"{r['title']} — sözleşme bitişi")
    for r in rows(db.execute("SELECT x.id, f.supplier_id, s.name, x.expires_at, f.title FROM finding_exceptions x JOIN findings f ON f.id=x.finding_id "
                             "JOIN suppliers s ON s.id=f.supplier_id AND s.demo=0 AND s.status!='pasif' "
                             "WHERE x.type='risk kabulü' AND x.status='onaylandı' AND x.expires_at BETWEEN ? AND ?", (t, end))):
        add("waiver", r["id"], r["supplier_id"], r["name"], r["expires_at"], f"Risk kabulü sona eriyor — {r['title']}")
    return out


def _emails(value) -> list[str]:
    from .notify import parse_emails
    try:
        return [e.lower() for e in parse_emails(value)]
    except HTTPException:          # bozuk kayıtlı adres tüm görevi durdurmasın
        return []


def internal_recipients(db, conf: dict) -> list[str]:
    lst = _emails(conf["internal_emails"])
    if not lst:
        lst = [r[0].lower() for r in db.execute("SELECT u.email FROM users u JOIN roles r ON r.id=u.role_id WHERE r.name='admin' AND u.active=1 AND u.email NOT LIKE '%@test.local'")]
    return lst


def build_plan(db, conf: dict, today: dt.date) -> list[dict]:
    """Bugün gönderilecek bildirimler: [{to: [..], audience, supplier_id, items: [..]}]"""
    if not conf["enabled"]:
        return []
    sent = {}
    for r in db.execute("SELECT kind, entity_id, due_date, audience, lead_days FROM deadline_notices"):
        sent.setdefault((r[0], r[1], r[2], r[3]), set()).add(r[4])
    internal = internal_recipients(db, conf)
    owners: dict[int, list[str]] = {}
    if conf["include_owners"]:
        for r in db.execute("SELECT supplier_id, owner_email FROM supplier_owners WHERE owner_email IS NOT NULL AND owner_email!=''"):
            owners.setdefault(r[0], []).append(r[1].lower())
    sup_mail = {r[0]: _emails(r[1]) for r in db.execute("SELECT id, notify_emails FROM suppliers WHERE notify_emails IS NOT NULL")}
    per_rcpt: dict[tuple, dict] = {}
    for it in upcoming(db, today, max(max(t["days"]) for t in conf["types"].values())):
        tc = conf["types"][it["kind"]]
        if not tc["enabled"]:
            continue
        for aud in audiences_for(tc["to"] if TYPES[it["kind"]][2] else "biz"):
            th = pick_threshold(it["days_left"], tc["days"], sent.get((it["kind"], it["id"], it["due"], aud), set()))
            if th is None:
                continue
            to = sorted(set(internal + owners.get(it["supplier_id"], []))) if aud == "biz" else sup_mail.get(it["supplier_id"], [])
            for email in to:
                key = (aud, email, it["supplier_id"] if aud == "tedarikçi" else None)
                g = per_rcpt.setdefault(key, {"to": email, "audience": aud, "supplier_id": key[2], "items": []})
                g["items"].append({**it, "lead": th})
    return list(per_rcpt.values())


def run(today: Optional[dt.date] = None, dry: bool = False) -> dict:
    from . import notify
    t = today or dt.date.today()
    with get_db() as db:
        conf = get_config(db)
        s = notify.get_settings(db)
        plan = build_plan(db, conf, t)
    if dry:
        return {"plan": plan, "smtp_ready": notify.smtp_ready(s)}
    if not plan:
        return {"emails": 0, "items": 0}
    if not notify.smtp_ready(s):
        return {"emails": 0, "items": 0, "skipped": "E-posta (SMTP) ayarlanmamış"}
    ok, failed = 0, []
    done: dict[tuple, bool] = {}
    for g in plan:
        subj, text, body = render_digest(g["items"], g["audience"], s["org_name"], s.get("public_base_url") or "")
        try:
            notify.send_email(s, [g["to"]], subj, text, body)
            ok += 1
            success = True
        except Exception as e:
            failed.append(f"{g['to']}: {type(e).__name__}")
            success = False
        for it in g["items"]:
            k = (it["kind"], it["id"], it["due"], g["audience"], it["lead"])
            done[k] = done.get(k, True) and success
    with get_db() as db:
        for (kind, eid, due, aud, lead), success in done.items():
            if success:
                db.execute("INSERT OR IGNORE INTO deadline_notices (kind, entity_id, due_date, audience, lead_days) VALUES (?,?,?,?,?)",
                           (kind, eid, due, aud, lead))
        auth.log("deadline.notify", "settings", None, {"emails": ok, "failed": len(failed)}, db=db)
    return {"emails": ok, "items": sum(1 for v in done.values() if v), **({"failed": failed[:10]} if failed else {})}


# ------------------------------------------------------------------ API (settings:manage)
class TypeIn(BaseModel):
    enabled: bool = True
    days: str | list[int] = Field(default_factory=lambda: list(DEFAULT_DAYS))
    to: Literal["biz", "tedarikçi", "ikisi"] = "biz"


class ConfigIn(BaseModel):
    enabled: bool = True
    internal_emails: str = Field(default="", max_length=2000)
    include_owners: bool = True
    types: dict[str, TypeIn] = {}


def _public(db) -> dict:
    conf = get_config(db)
    return {**conf, "labels": {k: v[0] for k, v in TYPES.items()}, "supplier_allowed": {k: v[2] for k, v in TYPES.items()},
            "internal_resolved": internal_recipients(db, conf)}


@router.get("/api/deadline-notices/config")
def read_config():
    with get_db() as db:
        return _public(db)


@router.put("/api/deadline-notices/config")
def write_config(body: ConfigIn):
    from .notify import EMAIL_RE, parse_emails
    bad = [e for e in body.internal_emails.replace(";", ",").split(",") if e.strip() and not EMAIL_RE.match(e.strip())]
    if bad:
        raise HTTPException(422, f"Geçersiz e-posta: {', '.join(bad[:3])}")
    types = {}
    for k, t in body.types.items():
        if k not in TYPES:
            raise HTTPException(422, f"Bilinmeyen tür: {k}")
        try:
            types[k] = {"enabled": t.enabled, "days": normalize_days(t.days), "to": t.to}
        except ValueError as e:
            raise HTTPException(422, f"{TYPES[k][0]}: {e}")
    stored = {"enabled": body.enabled, "internal_emails": ", ".join(parse_emails(body.internal_emails)),
              "include_owners": body.include_owners, "types": types}
    with get_db() as db:
        db.execute("INSERT INTO settings (key, value) VALUES ('deadline_notices', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (json.dumps(merge_config(stored), ensure_ascii=False),))
        auth.log("settings.deadline_notices", "settings", None, stored, db=db)
        return _public(db)


@router.get("/api/deadline-notices/preview")
def preview():
    return run(dry=True)


@router.post("/api/deadline-notices/run")
def run_now():
    return run()


@router.get("/api/deadline-notices/log")
def log(limit: int = 50):
    with get_db() as db:
        return rows(db.execute("SELECT * FROM deadline_notices ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 500),)))
