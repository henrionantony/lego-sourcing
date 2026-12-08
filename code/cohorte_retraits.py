"""Suivi d'une cohorte de sets retirés (par défaut : retirés au 31/12/2026).

Photographie au jour J les exemplaires scellés en stock dont le set est retiré
à la date donnée (fichier ../stock/app/cohorte_<date>.json, écrit une seule fois),
puis compte chaque mois combien ont été vendus, combien restent, et le net encaissé
(prix × 0,79 − coût). Usage : python3 cohorte_retraits.py [AAAA-MM-JJ]
"""
import csv, json, sys, datetime
from pathlib import Path
import base

ICI = Path(__file__).resolve().parent
DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-12-31"
F = ICI.parent / "stock" / "app" / f"cohorte_{DATE}.json"
ref = {r["base"]: r for r in csv.DictReader(open(ICI.parent / "data" / "referentiel.csv"))}


def retrait(s):
    r = ref.get(s) or {}
    return (r.get("retrait_croise") or r.get("retrait") or "")[:10]


def photo():
    rows = base.lire("stock", "select=*&reste=gt.0&limit=2000")
    out = []
    for r in rows:
        s = str(r["id_set"]).split("-")[0].removesuffix(".0")
        if retrait(s) != DATE or str(r.get("strategie") or "").startswith("LOT"):
            continue
        q = max(1, int(r.get("quantite") or 1))
        cout = float(r.get("prix_achat") or 0) / (float(r.get("quote_part") or 1) or 1) / q
        out.append({"article": r["id"], "set": s, "reste": int(r["reste"]), "cout": round(cout, 2)})
    return {"le": datetime.date.today().isoformat(), "lignes": out}


if not F.exists():
    F.write_text(json.dumps(photo(), ensure_ascii=False, indent=1))
c = json.loads(F.read_text())
arts = {l["article"]: l for l in c["lignes"]}
total = sum(l["reste"] for l in c["lignes"])
ventes = []
off = 0
while True:
    b = base.lire("ventes", f"select=article_id,date_vente,prix_vente,id_minifig&date_vente=gte.{c['le']}&id_minifig=is.null&order=id.asc&limit=1000&offset={off}")
    ventes += b
    off += 1000
    if len(b) < 1000:
        break
mois = {}
for v in ventes:
    a = arts.get(v["article_id"])
    if not a:
        continue
    m = v["date_vente"][:7]
    n, ca, net = mois.get(m, (0, 0.0, 0.0))
    mois[m] = (n + 1, ca + float(v["prix_vente"]), net + float(v["prix_vente"]) * 0.79 - a["cout"])
print(f"Cohorte retirés {DATE} : {total} exemplaires au {c['le']}")
cumul = 0
for m in sorted(mois):
    n, ca, net = mois[m]
    cumul += n
    print(f"{m} : {n} vendus, {ca:.0f} € CA, {net:.0f} € net | cumul {cumul} ({100*cumul/total:.0f} %), restent {total-cumul}")
