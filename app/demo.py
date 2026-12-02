"""Demo veri: gerçek firma adlarıyla, rastgele ama tutarlı denetim içeriği üretir (yalnızca görünüm/deneme amaçlı).

Üretilen her tedarikçi `demo=1` ile işaretlenir ve notlarında "DEMO" yazar; tek uçla topluca silinir.
Belgeler gerçek sertifika değildir: içinde "DEMO" yazan yer tutucu metin dosyalarıdır. Dış istihbarat taraması
uydurulmaz; domain'ler tanımlıdır, tarama kullanıcı isterse arayüzden gerçek (pasif) olarak yapılır.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import shutil
import uuid
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from . import auth, evidence, lifecycle, ownership
from .auth import current_user
from .db import get_db

router = APIRouter()
DEMO_NOTE = "DEMO VERİ — gerçek bir denetim sonucu değildir; sistemi denemek için rastgele üretilmiştir."

# ad, kategori, domain, kritiklik, soru setleri (key), departman sahipliği
COMPANIES = [
    ("DeFacto", "Hazır giyim / özel marka üretim", "defacto.com.tr", "yüksek", ["genel", "iso-9001-2015", "iso-14001-2015"], ("Satın Alma", "Tekstil Satın Alma")),
    ("Penti", "Hazır giyim / iç giyim", "penti.com", "orta", ["genel", "iso-9001-2015"], ("Satın Alma", "Tekstil Satın Alma")),
    ("Boyner", "Perakende / mağaza ağı", "boyner.com.tr", "orta", ["genel", "kvkk"], ("Pazarlama", "Mağaza Operasyonları")),
    ("LC Waikiki", "Hazır giyim / özel marka üretim", "lcw.com", "yüksek", ["genel", "iso-9001-2015", "iso-45001-2018"], ("Satın Alma", "Tekstil Satın Alma")),
    ("Koton", "Hazır giyim", "koton.com", "orta", ["genel", "iso-9001-2015"], ("Satın Alma", "Tekstil Satın Alma")),
    ("Mavi", "Denim üretim", "mavi.com", "orta", ["genel", "iso-14001-2015"], ("Satın Alma", "Tekstil Satın Alma")),
    ("Trendyol", "E-ticaret pazaryeri", "trendyol.com", "yüksek", ["iso-27001-2022", "kvkk", "pci-dss-4"], ("Pazarlama", "Dijital Pazarlama")),
    ("Hepsiburada", "E-ticaret pazaryeri", "hepsiburada.com", "yüksek", ["iso-27001-2022", "kvkk"], ("Pazarlama", "Dijital Pazarlama")),
    ("Yurtiçi Kargo", "Kargo / lojistik", "yurticikargo.com", "yüksek", ["genel", "kvkk", "iso-45001-2018"], ("Satın Alma", "Lojistik Satın Alma")),
    ("Aras Kargo", "Kargo / lojistik", "araskargo.com.tr", "orta", ["genel", "kvkk"], ("Satın Alma", "Lojistik Satın Alma")),
    ("Turkcell", "Telekom / bağlantı hizmeti", "turkcell.com.tr", "yüksek", ["iso-27001-2022", "nis2"], ("Bilgi Teknolojileri", "Altyapı")),
    ("Logo Yazılım", "ERP yazılımı / SaaS", "logo.com.tr", "yüksek", ["iso-27001-2022", "kvkk", "soc2"], ("Bilgi Teknolojileri", "Uygulama Geliştirme")),
]
SECOND_OWNERS = [("Bilgi Teknolojileri", "Bilgi Güvenliği", "teknik sorumlu"), ("Hukuk", "Sözleşmeler", "kullanıcı birim"),
                 ("Finans", "Bütçe ve Raporlama", "bütçe sahibi"), ("İç Denetim", None, "diğer")]
FIRST = ["Ayşe", "Mehmet", "Zeynep", "Can", "Elif", "Burak", "Selin", "Emre", "Deniz", "Gökhan", "Ebru", "Kerem", "Pınar", "Onur"]
LAST = ["Yılmaz", "Kaya", "Demir", "Şahin", "Çelik", "Aydın", "Öztürk", "Arslan", "Doğan", "Kurt", "Koç", "Aksoy"]
AUDITORS = ["İç Denetim Ekibi", "Bilgi Güvenliği Ekibi", "Kalite Güvence Ekibi", "Tedarikçi Geliştirme Ekibi"]
ROOT_CAUSES = ["Prosedür güncel değildi ve sahadaki ekip yeni sürümden habersizdi.",
               "Görev tanımında sorumluluk net değildi; kontrol kimse tarafından yapılmıyordu.",
               "Yoğun sezon nedeniyle periyodik kontrol atlanmış.",
               "Kullanılan araç otomatik kayıt tutmuyordu, manuel takip eksik kaldı.",
               "Yeni açılan lokasyonda süreç henüz devreye alınmamıştı."]
ACTIONS = ["Prosedür revize edildi, ilgili personele eğitim verildi ve katılım kayıtları eklendi.",
           "Kontrol aylık takvime bağlandı; sorumlu atandı ve ilk kontrol kaydı yüklendi.",
           "Eksik kayıtlar tamamlandı, otomatik hatırlatma kuruldu.",
           "Sistem yapılandırması düzeltildi; ekran görüntüleri kanıt olarak eklendi."]
REJECTS = ["Kanıt yetersiz, uygulamanın sahada yapıldığını gösteren kayıt ekleyin.",
           "Kök neden yüzeysel; neden tekrar ettiğini açıklayın.", "Önleyici faaliyet eksik."]
CERTS = {"iso-9001-2015": ("ISO 9001 sertifikası", "TSE"), "iso-14001-2015": ("ISO 14001 sertifikası", "Bureau Veritas"),
         "iso-45001-2018": ("ISO 45001 sertifikası", "TÜV SÜD"), "iso-27001-2022": ("ISO 27001 sertifikası", "BSI"),
         "pci-dss-4": ("PCI DSS uyum belgesi", "QSA"), "soc2": ("SOC 2 Tip II raporu", "Bağımsız denetçi"),
         "kvkk": ("KVKK VERBİS kaydı", "KVKK"), "nis2": ("Siber güvenlik politikası", "İç belge")}
PROFILES = {  # uygun, kısmen, uygun değil, na olasılıkları
    "güçlü": (0.90, 0.06, 0.01, 0.03), "orta": (0.79, 0.11, 0.06, 0.04), "zayıf": (0.60, 0.18, 0.18, 0.04)}


# ------------------------------------------------------------------ saf kurallar
def random_answers(qids: list[str], profile: str, rng: random.Random) -> dict[str, str]:
    """Saf: profile göre rastgele denetim cevapları."""
    w = PROFILES[profile]
    return {q: rng.choices(["uygun", "kısmen", "uygun değil", "na"], weights=w)[0] for q in qids}


def capa_fate(age_days: int, rng: random.Random) -> str:
    """Saf: denetimin üzerinden geçen süreye göre CAPA'nın bugünkü durumu (eski denetimlerde çoğu kapanmış)."""
    if age_days > 150:
        opts, w = ["onaylandı", "onay bekliyor", "açık"], [0.9, 0.07, 0.03]
    elif age_days > 45:
        opts, w = ["onaylandı", "onay bekliyor", "reddedildi", "açık"], [0.5, 0.25, 0.1, 0.15]
    else:
        opts, w = ["açık", "onay bekliyor", "reddedildi"], [0.6, 0.3, 0.1]
    return rng.choices(opts, weights=w)[0]


def build_plan(seed: int, today: dt.date) -> list[dict]:
    """Saf: hangi firmaya ne üretileceğinin planı (aynı seed => aynı plan)."""
    rng = random.Random(seed)
    out = []
    statuses = ["aktif"] * len(COMPANIES)
    special = rng.sample(range(len(COMPANIES)), 3)
    statuses[special[0]], statuses[special[1]], statuses[special[2]] = "aday", "askıda", "çıkış sürecinde"
    for i, (name, cat, domain, crit, sets, owner) in enumerate(COMPANIES):
        st = statuses[i]
        profile = "zayıf" if st == "askıda" else rng.choice(["güçlü", "güçlü", "orta", "orta", "zayıf"])
        n_audits = 0 if st == "aday" else rng.choice([1, 2, 2, 3])
        ages = sorted(rng.sample(range(15, 560), n_audits), reverse=True)
        audits = [{"date": (today - dt.timedelta(days=a)).isoformat(), "age": a,
                   "sets": rng.sample(sets, k=min(len(sets), rng.choice([1, 2, len(sets)]))),
                   "profile": profile if j == n_audits - 1 else rng.choice(["orta", "zayıf", profile])}
                  for j, a in enumerate(ages)]
        out.append({
            "name": name, "category": cat, "domain": domain, "criticality": crit, "status": st, "sets": sets,
            "profile": profile, "owner": owner, "audits": audits,
            "planned": (today + dt.timedelta(days=rng.randint(10, 120))).isoformat() if st == "aktif" and rng.random() < 0.6 else None,
            "self_assess": rng.choice([None, None, "gönderildi", "incelemede"]) if st == "aktif" else None,
            "ratings": {d: [max(5, min(98, round(rng.gauss({"güçlü": 80, "orta": 66, "zayıf": 48}[profile], 9))))
                            for _ in range(rng.choice([1, 2, 3]))] for d in ("financial", "esg", "reputation")},
            "contract_end": (today + dt.timedelta(days=rng.choice([-20, 25, 50, 200, 400, 700]))).isoformat(),
            "cert_days": [rng.choice([-30, 20, 45, 120, 300, 600]) for _ in range(rng.choice([1, 2, 3]))],
        })
    return out


# ------------------------------------------------------------------ uygulama
def _name(rng):
    return f"{rng.choice(FIRST)} {rng.choice(LAST)}"


def _placeholder(db, sid: int, title: str, kind: str, user: dict, expires_at=None, audit_id=None, question_id=None, capa_id=None):
    text = f"DEMO BELGE — gerçek bir belge değildir.\n{title}\nBu dosya, sistemi denemek için otomatik oluşturuldu.\n".encode()
    d = evidence.storage_dir() / str(sid)
    d.mkdir(parents=True, exist_ok=True)
    stored = f"{uuid.uuid4().hex}.txt"
    (d / stored).write_bytes(text)
    fname = evidence.safe_name(title.replace(" ", "_") + "_demo.txt")
    db.execute("INSERT INTO evidence_files (supplier_id, audit_id, question_id, capa_id, kind, title, original_name, stored_name, mime, size, "
               "sha256, expires_at, uploaded_by, uploaded_by_name) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (sid, audit_id, question_id, capa_id, kind, title, fname, stored, "text/plain", len(text),
                hashlib.sha256(text).hexdigest(), expires_at, user.get("id"), user.get("name")))


def _age_capas(db, aid: int, age: int, rng: random.Random, user: dict) -> None:
    """Denetimden bugüne geçen süreyi CAPA ve bulgulara yansıtır."""
    for c in db.execute("SELECT id, finding_id, severity FROM capa_items WHERE audit_id=?", (aid,)).fetchall():
        fate = capa_fate(age, rng)
        if fate == "açık":
            continue
        sub_day = min(age - 1, rng.randint(7, 40))
        sub = f"datetime('now', '-{age - sub_day} day')"
        rc, ca = rng.choice(ROOT_CAUSES), rng.choice(ACTIONS)
        rounds = 2 if fate == "reddedildi" and rng.random() < 0.3 else 1
        db.execute(f"UPDATE capa_items SET status=?, root_cause=?, corrective_action=?, preventive_action=?, round=?, submitted_at={sub} "
                   "WHERE id=?", ("onay bekliyor" if fate == "onay bekliyor" else fate, rc, ca,
                                  "Kontrol periyodik iç denetim planına eklendi.", rounds, c["id"]))
        db.execute(f"INSERT INTO capa_events (capa_id, actor, action, from_status, to_status, created_at) VALUES (?,?,?,?,?,{sub})",
                   (c["id"], "Tedarikçi yetkilisi (demo)", "gönderildi", "açık", "onay bekliyor"))
        if c["finding_id"]:
            db.execute("UPDATE findings SET status='devam ediyor', supplier_status='aksiyon planlandı', supplier_comment=?, "
                       "supplier_updated_at=datetime('now') WHERE id=?", (ca, c["finding_id"]))
        if fate in ("onaylandı", "reddedildi"):
            rev = f"datetime('now', '-{max(0, age - sub_day - rng.randint(2, 10))} day')"
            comment = None if fate == "onaylandı" else rng.choice(REJECTS)
            db.execute(f"UPDATE capa_items SET reviewed_at={rev}, reviewed_by=?, review_comment=?, "
                       f"closed_at=CASE WHEN ?='onaylandı' THEN {rev} END WHERE id=?", (user.get("id"), comment, fate, c["id"]))
            db.execute(f"INSERT INTO capa_events (capa_id, actor, action, from_status, to_status, comment, created_at) VALUES (?,?,?,?,?,?,{rev})",
                       (c["id"], rng.choice(AUDITORS), fate, "onay bekliyor", fate, comment))
            if fate == "onaylandı" and c["finding_id"]:
                db.execute(f"UPDATE findings SET status='kapandı', closed_at={rev}, supplier_status='giderildi' WHERE id=?", (c["finding_id"],))
            if fate == "onaylandı" and rng.random() < 0.5:
                _placeholder(db, db.execute("SELECT supplier_id FROM capa_items WHERE id=?", (c["id"],)).fetchone()[0],
                             "Düzeltici faaliyet kanıtı", "kanıt", user, capa_id=c["id"])


def generate(seed: Optional[int] = None) -> dict:
    from . import main as m
    seed = seed if seed is not None else random.randrange(1_000_000)
    today = dt.date.today()
    rng = random.Random(seed + 1)
    user = current_user() or {}
    plan = build_plan(seed, today)
    with get_db() as db:
        set_ids = {r["key"]: r["id"] for r in db.execute("SELECT id, key FROM audit_templates WHERE key IS NOT NULL")}
        tier_ids = {r["level"]: r["id"] for r in db.execute("SELECT id, level FROM supplier_tiers")}
    counts = {"suppliers": 0, "audits": 0, "findings": 0, "capa": 0}
    for p in plan:
        level = {"yüksek": 1, "orta": 2, "düşük": 3}[p["criticality"]]
        s = m.create_supplier(m.SupplierIn(name=p["name"], category=p["category"], country="Türkiye", criticality=p["criticality"],
                                           status=p["status"], domains=[p["domain"]], tier_id=tier_ids.get(level),
                                           contact_name="Tedarikçi İlişkileri (demo)", notes=DEMO_NOTE))
        sid = s["id"]
        counts["suppliers"] += 1
        with get_db() as db:
            db.execute("UPDATE suppliers SET demo=1, created_at=datetime('now', ?) WHERE id=?",
                       (f"-{(p['audits'][0]['age'] if p['audits'] else 5) + 30} day", sid))
            # doğal risk (kabul formu)
            ans = {"data": rng.choice(["dahili", "kisisel", "hassas"]) if level == 1 else rng.choice(["yok", "dahili", "kisisel"]),
                   "access": rng.choice(["uzak", "ag", "yetkili"]) if level == 1 else rng.choice(["yok", "uzak"]),
                   "criticality": {1: "yuksek", 2: "orta", 3: "dusuk"}[level], "substitute": rng.choice(["kolay", "orta", "zor"]),
                   "spend": rng.choice(["orta", "yuksek"]), "location": "yurtici"}
            r = lifecycle.inherent_risk(ans, [])
            db.execute("INSERT INTO supplier_intake (supplier_id, answers, regulations, score, tier_level, templates, created_by) "
                       "VALUES (?,?,?,?,?,?,?)", (sid, json.dumps(ans), json.dumps(r["regulations"]), r["score"], r["tier_level"],
                                                  json.dumps(r["templates"]), user.get("name")))
            # sahiplik
            uid = ownership.ensure_unit(db, *p["owner"])
            db.execute("INSERT INTO supplier_owners (supplier_id, unit_id, role, owner_name, is_primary, created_by) VALUES (?,?,?,?,1,?)",
                       (sid, uid, "iş sahibi", _name(rng), user.get("name")))
            for dept, unit, role in rng.sample(SECOND_OWNERS, rng.choice([1, 2])):
                db.execute("INSERT INTO supplier_owners (supplier_id, unit_id, role, owner_name, created_by) VALUES (?,?,?,?,?)",
                           (sid, ownership.ensure_unit(db, dept, unit), role, _name(rng), user.get("name")))
            # sözleşme
            end = dt.date.fromisoformat(p["contract_end"])
            db.execute("INSERT INTO contracts (supplier_id, title, contract_no, start_date, end_date, auto_renew, notice_days, value, currency, "
                       "sla, has_dpa, has_nda, has_security_clause, owner, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (sid, f"{p['category'].split(' /')[0]} hizmet sözleşmesi", f"SZL-{today.year}-{rng.randint(100, 999)}",
                        (end - dt.timedelta(days=730)).isoformat(), p["contract_end"], int(rng.random() < 0.4), rng.choice([30, 60, 90]),
                        rng.choice([450_000, 1_200_000, 3_800_000, 12_500_000]), "TRY", "%99,5 erişilebilirlik / 48 saat teslim",
                        int(rng.random() < 0.7), 1, int(rng.random() < 0.6), _name(rng), DEMO_NOTE))
            # finansal / ESG / itibar puanları
            for dom, vals in p["ratings"].items():
                for k, v in enumerate(vals):
                    db.execute("INSERT INTO risk_ratings (supplier_id, domain, score, source, notes, assessed_at, assessed_by) VALUES (?,?,?,?,?,?,?)",
                               (sid, dom, v, {"financial": "Findeks (demo)", "esg": "EcoVadis (demo)", "reputation": "Basın taraması (demo)"}[dom],
                                DEMO_NOTE, (today - dt.timedelta(days=60 + 180 * (len(vals) - 1 - k))).isoformat(), user.get("name")))
            # sertifikalar
            for k, days in enumerate(p["cert_days"]):
                title, issuer = CERTS[p["sets"][k % len(p["sets"])] if p["sets"][k % len(p["sets"])] in CERTS else "iso-9001-2015"]
                _placeholder(db, sid, f"{title} ({issuer})", "sertifika", user, expires_at=(today + dt.timedelta(days=days)).isoformat())
            if p["status"] == "çıkış sürecinde":
                db.execute("INSERT INTO offboarding (supplier_id, reason, items, started_by) VALUES (?,?,?,?)",
                           (sid, "Sözleşme yenilenmeyecek (demo)", json.dumps(lifecycle.new_checklist(), ensure_ascii=False), user.get("name")))

        # denetimler
        for a in p["audits"]:
            ids = [set_ids[k] for k in a["sets"] if k in set_ids]
            au = m.create_audit(sid, m.AuditIn(question_set_ids=ids, audit_date=a["date"], auditor=rng.choice(AUDITORS),
                                               audit_type=rng.choice(["yerinde", "uzaktan", "doküman"]), notes=DEMO_NOTE))
            qids = [q["id"] for sec in au["checklist"] for q in sec["questions"]]
            answers = random_answers(qids, a["profile"], rng)
            body = {q: m.AnswerIn(answer=v, note="Kanıt sunulamadı" if v == "uygun değil" else None) for q, v in answers.items()}
            m.update_audit(au["id"], m.AuditUpdate(status="tamamlandı", answers=body))
            counts["audits"] += 1
            with get_db() as db:
                age = a["age"]
                db.execute("UPDATE audits SET completed_at=datetime(audit_date, '+17 hours'), created_at=datetime(audit_date, '-7 day') WHERE id=?", (au["id"],))
                db.execute("UPDATE findings SET created_at=datetime('now', ?), due_date=date(due_date, ?) WHERE audit_id=?",
                           (f"-{age} day", f"-{age} day", au["id"]))
                db.execute("UPDATE capa_items SET created_at=datetime('now', ?), due_date=date(due_date, ?) WHERE audit_id=?",
                           (f"-{age} day", f"-{age} day", au["id"]))
                db.execute("UPDATE capa_events SET created_at=datetime('now', ?) WHERE capa_id IN (SELECT id FROM capa_items WHERE audit_id=?)",
                           (f"-{age} day", au["id"]))
                _age_capas(db, au["id"], age, rng, user)
                for c in db.execute("SELECT id, finding_id FROM capa_items WHERE audit_id=? AND status!='onaylandı' AND due_date<?",
                                    (au["id"], today.isoformat())).fetchall():
                    if rng.random() < 0.65:          # termin uzatılmış
                        new_due = (today + dt.timedelta(days=rng.randint(5, 75))).isoformat()
                        db.execute("UPDATE capa_items SET due_date=? WHERE id=?", (new_due, c["id"]))
                        db.execute("UPDATE findings SET due_date=? WHERE id=?", (new_due, c["finding_id"]))
                for q in rng.sample(qids, min(2, len(qids))):
                    _placeholder(db, sid, "Denetim kanıtı", "kanıt", user, audit_id=au["id"], question_id=q)
                counts["findings"] += db.execute("SELECT COUNT(*) FROM findings WHERE audit_id=?", (au["id"],)).fetchone()[0]
                counts["capa"] += db.execute("SELECT COUNT(*) FROM capa_items WHERE audit_id=?", (au["id"],)).fetchone()[0]

        with get_db() as db:
            # istisnalar: açık bir bulgu için risk kabulü / itiraz
            open_f = [r[0] for r in db.execute("SELECT id FROM findings WHERE supplier_id=? AND status IN ('açık','devam ediyor')", (sid,))]
            if open_f and rng.random() < 0.45:
                fid = rng.choice(open_f)
                kind = rng.choice(["risk kabulü", "risk kabulü", "itiraz"])
                st = rng.choice(["beklemede", "onaylandı"]) if kind == "risk kabulü" else "beklemede"
                db.execute("INSERT INTO finding_exceptions (finding_id, type, reason, compensating_controls, expires_at, status, requested_by_name, "
                           "requested_by_role, decided_by_name, decided_at, decision_comment) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (fid, kind, "Sistem önümüzdeki dönemde değiştirilecek; geçiş süresince risk kabul ediliyor (demo)." if kind == "risk kabulü"
                            else "Bu madde bizim hizmet kapsamımızda değil (demo).",
                            "Ek izleme ve aylık kontrol" if kind == "risk kabulü" else None,
                            (today + dt.timedelta(days=rng.randint(60, 300))).isoformat() if kind == "risk kabulü" else None,
                            st, _name(rng), "auditor", user.get("name") if st == "onaylandı" else None,
                            dt.datetime.now().isoformat(" ", "seconds") if st == "onaylandı" else None,
                            "Süreli kabul (demo)" if st == "onaylandı" else None))
                if st == "onaylandı":
                    db.execute("UPDATE findings SET status='risk kabul edildi' WHERE id=?", (fid,))
            # yerinde manuel bulgu
            if p["audits"] and rng.random() < 0.35:
                db.execute("INSERT INTO findings (supplier_id, source, title, severity, description, due_date, status, owner) VALUES (?,?,?,?,?,?,?,?)",
                           (sid, "manuel", rng.choice(["Depoda yangın tüpü kontrol etiketleri güncel değil", "Ziyaretçi kayıt defteri eksik tutulmuş",
                                                       "Kimyasal depolama alanında etiketleme eksik", "Sunucu odası erişim listesi gözden geçirilmemiş"]),
                            rng.choice(["orta", "düşük", "yüksek"]), DEMO_NOTE, (today + dt.timedelta(days=rng.randint(-10, 60))).isoformat(),
                            "açık", "Tedarikçi kalite sorumlusu"))
                counts["findings"] += 1

        if p["planned"]:
            ids = [set_ids[k] for k in p["sets"][:2] if k in set_ids]
            m.create_audit(sid, m.AuditIn(question_set_ids=ids, audit_date=p["planned"], auditor=rng.choice(AUDITORS), notes=DEMO_NOTE))
        if p["self_assess"]:
            key = "kvkk" if "kvkk" in p["sets"] else p["sets"][0]
            sa = m.create_audit(sid, m.AuditIn(question_set_ids=[set_ids[key]], audit_date=today.isoformat(), audit_type="öz-değerlendirme",
                                               notes="Yıllık öz-değerlendirme (demo)"))
            with get_db() as db:
                db.execute("UPDATE audits SET respondent='tedarikçi', status=?, due_date=?, sent_at=datetime('now','-6 day'), auditor=? WHERE id=?",
                           (p["self_assess"], (today + dt.timedelta(days=rng.randint(5, 20))).isoformat(), user.get("name"), sa["id"]))
                if p["self_assess"] == "incelemede":
                    qids = [q["id"] for sec in sa["checklist"] for q in sec["questions"]]
                    for q, v in random_answers(qids, p["profile"], rng).items():
                        db.execute("INSERT INTO audit_answers (audit_id, question_id, answer) VALUES (?,?,?)", (sa["id"], q, v))
                    db.execute("UPDATE audits SET submitted_at=datetime('now','-1 day'), submitted_by='Tedarikçi yetkilisi (demo)' WHERE id=?", (sa["id"],))
    with get_db() as db:
        auth.log("demo.generate", "supplier", None, {"seed": seed, **counts}, db=db)
    return {"seed": seed, **counts}


def remove() -> int:
    with get_db() as db:
        ids = [r[0] for r in db.execute("SELECT id FROM suppliers WHERE demo=1")]
        for sid in ids:
            db.execute("DELETE FROM suppliers WHERE id=?", (sid,))
        if ids:
            auth.log("demo.remove", "supplier", None, {"count": len(ids)}, db=db)
    for sid in ids:
        shutil.rmtree(evidence.storage_dir() / str(sid), ignore_errors=True)
    return len(ids)


# ------------------------------------------------------------------ API (yalnızca yönetici: user:manage)
class GenerateIn(BaseModel):
    seed: Optional[int] = Field(default=None, ge=0, le=10**9)


@router.get("/api/demo-data")
def status():
    with get_db() as db:
        n = db.execute("SELECT COUNT(*) FROM suppliers WHERE demo=1").fetchone()[0]
    return {"count": n, "companies": [c[0] for c in COMPANIES]}


@router.post("/api/demo-data")
def create(body: GenerateIn = GenerateIn()):
    removed = remove()
    return {**generate(body.seed), "replaced": removed}


@router.delete("/api/demo-data")
def delete():
    return {"removed": remove()}
