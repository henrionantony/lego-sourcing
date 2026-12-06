"""Passage de l'application LEGO HQ, lancé par GitHub toutes les 30 minutes (aucune
session Claude) : applique les gestes faits dans l'application, recopie les comptages
d'inventaire, puis recalcule l'état affiché. Tout passe par la table app_docs.

Usage : python3 app_github.py
"""
import datetime as dt
import json
import tempfile
from pathlib import Path

import appliquer_actions
import base
import etat_app
import figs_sets
import inventaire
import parts_associes


def gestes() -> str:
    docs = base.docs("actions/")
    if docs is None:
        raise RuntimeError("lecture des gestes impossible")
    a_faire = [{**d["data"], "id": d["chemin"].removeprefix("actions/")} for d in docs
               if not d["data"].get("fait")]
    if not a_faire:
        return "0 geste"
    r = appliquer_actions.appliquer(a_faire)
    for a in a_faire:
        if a["id"] in r["faites"]:
            base.doc_ecrire("actions/" + a["id"], {**{k: v for k, v in a.items() if k != "id"}, "fait": True})
        elif a["id"] in r["erreurs"]:
            base.doc_ecrire("actions/" + a["id"], {**{k: v for k, v in a.items() if k != "id"},
                                                   "erreur": r["erreurs"][a["id"]][:300]})
    return f"{len(r['faites'])} geste(s) appliqué(s), {len(r['erreurs'])} en erreur"


def comptes():
    docs = base.docs("comptes/") or []
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / "comptes").mkdir()
        for d in docs:
            (Path(t) / "comptes" / (d["chemin"].removeprefix("comptes/") + ".json")).write_text(json.dumps(d["data"]))
        inventaire.main(t)


PLEIN_H = 3  # recalcul complet au moins toutes les 3 h (lignes modifiées à la main dans Supabase, dates)


def rien_de_change(depuis: dict) -> bool:
    """06/12 (plan gratuit) : vrai si aucune écriture, aucun geste ni comptage depuis la fin du
    dernier recalcul, et si ce recalcul a moins de PLEIN_H heures (même jour à Paris)."""
    if not depuis.get("t"):
        return False
    maintenant = dt.datetime.now(dt.timezone.utc)
    dernier = dt.datetime.fromisoformat(depuis["t"])
    paris = dt.timezone(dt.timedelta(hours=1))
    if (maintenant - dernier > dt.timedelta(hours=PLEIN_H)
            or maintenant.astimezone(paris).date() != dernier.astimezone(paris).date()):
        return False
    r = base._appel("GET", "app_docs?select=maj&order=maj.desc&limit=1"
                           "&or=(chemin.like.actions/*,chemin.like.comptes/*,chemin.eq.meta/ecriture)")
    if not r:
        return False
    return dt.datetime.fromisoformat(r[0]["maj"]) <= dernier


def main():
    if base._appel("GET", "app_docs?select=chemin&limit=1") is None:
        print("table app_docs absente ou base injoignable : rien à faire")
        return
    depuis = base._appel("GET", "app_docs?select=data&chemin=eq.meta/app_refresh") or [{}]
    if rien_de_change((depuis[0] or {}).get("data") or {}):
        print("rien de changé depuis le dernier recalcul")
        return
    base.MEMO = True
    ide = base.debut_execution("application")
    try:
        resume = gestes()
        comptes()
        try:
            parts_associes.main()
        except Exception as e:  # la part à rendre sera ajoutée au passage suivant
            print("parts associés :", type(e).__name__)
        try:
            figs_sets.main()
        except Exception as e:  # la liste Part-out attendra le passage suivant
            print("part-out :", type(e).__name__)
        etat_app.main()
        for nom in ("principal", "historique"):
            f = etat_app.SORTIE if nom == "principal" else etat_app.SORTIE.parent / "historique.json"
            if not base.doc_ecrire("etat/" + nom, json.loads(f.read_text())):
                raise RuntimeError(f"écriture de etat/{nom} refusée")
        base.doc_ecrire("meta/app_refresh", {"t": dt.datetime.now(dt.timezone.utc).isoformat()})
        base.fin_execution(ide, True, resume)
    except BaseException as e:
        base.fin_execution(ide, False, erreur=repr(e))
        raise


if __name__ == "__main__":
    main()
