"""Annonces eBay « à choix multiples » pour les séries de minifigures (03/12, demande du vendeur).

Une annonce par série : l'acheteur choisit le personnage (et la quantité) dans un menu.
API Inventory d'eBay : une fiche par personnage (SKU LHQS-<série>-<code>), un groupe
(LHQS-<série>) qui les réunit sur le caractère « Personnage », une offre par fiche, puis
publication du groupe. Rien ne part sans validation (ebay/series[<série>].valide).

Documents (base privée) :
  ebay/series           {série: {nom, article, figs: [{code, nom, prix, qte, cote, src}], valide, ...}}
  ebay/series_annonces  {série: {listing, offres: {code: offre}, qte: {code: n}, prix: {code: p}, le}}

Usage :
  python3 ebay_series.py preparer 71052 71053   (local : personnages Brickset, stock, prix)
  python3 ebay_series.py liste
  python3 ebay_series.py valider 71052          (après l'OK du vendeur)
  python3 ebay_series.py publier [--essai]      (GitHub, après ebay_annonces.py)
"""
import datetime as dt
import html
import json
import math
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import base

ICI = Path(__file__).resolve().parent
PAR_CARTON = 36
# Page Brickset de chaque série (liste des personnages et codes BrickLink)
BRICKSET = {"71052": "Series-29-Minifigures", "71053": "Shrek", "71051": "Series-28-Minifigures",
            "71050": "Super-Heroes-Spider-Man-Across-the-Spider-Verse", "71047": "Dungeons-Dragons",
            "71049": None}   # F1 : petites voitures (sets 71049-1 à 12), pas de figurines
NOMS = {"71052": "Série 29", "71053": "Shrek", "71051": "Série 28", "71050": "Spider-Man Across the Spider-Verse",
        "71047": "Donjons et Dragons", "71049": "F1 voitures de course"}
NOMS_EN = {"71052": "Series 29", "71053": "Shrek Series", "71051": "Series 28", "71050": "Spider-Verse Series",
           "71047": "Dungeons & Dragons", "71049": "F1 Race Cars"}
USD_EUR = 0.86
PORT = {"fr": 4.0, "ue": None, "uk": None, "kg": 0.1, "lettre": True, "add": 1.0, "groupe": 1}


# --- Préparation (local) -------------------------------------------------------------------

def personnages(serie: str) -> list:
    if BRICKSET.get(serie) is None:   # série de petits sets (F1) : un « personnage » = un set 71049-N
        h = urllib.request.urlopen(urllib.request.Request(f"https://brickset.com/sets?query={serie}&pageSize=50",
                                   headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read().decode()
        vus = {}
        for n, nom in re.findall(r"/sets/%s-(\d+)/([^\"'?]+)" % serie, h):
            if 1 <= int(n) <= 12:
                vus[int(n)] = urllib.parse.unquote(nom).replace("-", " ")
        return [{"code": f"{serie}-{n}", "nom": vus[n], "usd": None, "num": n} for n in sorted(vus)]
    u = f"https://brickset.com/minifigs/subcategory-{BRICKSET[serie]}?pageSize=50"
    h = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read().decode()
    out = []
    for blk in h.split("<article")[1:]:
        m = re.search(r"<h1><a href='/minifigs/([a-z0-9]+)/[^']*'>([^<]+)</a>", blk)
        if not m:
            continue
        v = re.search(r"Value new</dt><dd><a[^>]*>~\$([\d.]+)", blk)
        n = re.findall(r"href='/sets/%s-(\d+)'" % serie, blk)
        num = next((int(x) for x in n if x != "13"), 99)
        out.append({"code": m.group(1), "nom": html.unescape(m.group(2)).split(",")[0].strip(),
                    "usd": float(v.group(1)) if v else None, "num": num})
    # Seulement les personnages de la série (pas les variantes promo ni les accessoires)
    # Une boîte = un numéro : accessoires (trophée) écartés, deux figurines d'une même boîte réunies
    par_num = {}
    for f in sorted(out, key=lambda f: (f["num"], f["code"])):
        if f["num"] == 99 or not f["code"].startswith("col"):
            continue
        if f["num"] in par_num:
            g = par_num[f["num"]]
            g["nom"] += " & " + f["nom"]
            g["usd"] = round((g["usd"] or 0) + (f["usd"] or 0), 2)
        else:
            par_num[f["num"]] = dict(f)
    return [par_num[n] for n in sorted(par_num)]


def prix_grille(cote: float, cout: float) -> float:
    """Grille des figurines (07/11) : cote ≤ 4 € → 7 € ; < 15 € → cote + 3 ; sinon cote + 5 ;
    jamais sous +40 % du coût d'une boîte."""
    if cote is None:
        p = 7
    elif cote <= 4:
        p = 7
    elif cote < 15:
        p = math.ceil(cote + 3)
    else:
        p = math.ceil(cote + 5)
    return float(max(p, 7, math.ceil(cout * 1.4)))


def ventes_serie(ids) -> tuple:
    """Figurines vendues par code, et séries complètes vendues (vente sans code de figurine)."""
    vendues, series_vendues = {}, 0
    for v in base.lire("ventes", "select=id_minifig&article_id=in.(" + ",".join(str(i) for i in ids) + ")") or []:
        if v.get("id_minifig"):
            vendues[v["id_minifig"]] = vendues.get(v["id_minifig"], 0) + 1
        else:
            series_vendues += 1
    return vendues, series_vendues


def ventes_depuis(e: dict) -> tuple:
    """Ventes saisies depuis l'inventaire dicté (articles de la série) : par personnage (code ou nom
    dans le titre de la vente) et séries complètes (titre « série complète »)."""
    vendues, sv = {}, 0
    for v in base.lire("ventes", "select=id_minifig,nom_article&date_vente=gte." + e["inventaire_le"] + "&article_id=in.("
                       + ",".join(str(i) for i in e["articles"]) + ")") or []:
        t = (v.get("nom_article") or "").upper()
        if "COMPL" in t and ("SERIE" in t or "SÉRIE" in t):
            sv += 1
            continue
        for x in e["figs"]:
            if (v.get("id_minifig") or "").lower() == x["code"].lower() or x["code"].upper() in t \
                    or x["nom"].upper() in t or any(a.upper() in t for a in x.get("alias", [])):
                vendues[x["code"]] = vendues.get(x["code"], 0) + 1
                break
    return vendues, sv


def stock_a_jour(e: dict):
    """Quantités recalculées depuis les ventes saisies (avant chaque publication)."""
    if e.get("surprise"):
        # Stock dicté (surprise), moins les ventes saisies depuis
        n = len(base.lire("ventes", f"select=id&date_vente=gte.{e['inventaire_le']}&article_id=in.("
                          + ",".join(str(i) for i in e["articles"]) + ")") or [])
        e["qte_surprise"] = max(0, int(e["surprise"]) - n)
        return
    if e.get("inventaire"):
        # Stock dicté par le vendeur (03/12), moins ce qui s'est vendu depuis
        vendues, sv = ventes_depuis(e)
        for x in e["figs"]:
            x["qte"] = max(0, int(e["inventaire"].get(x["code"], 0)) - sv - vendues.get(x["code"], 0))
        return
    vendues, sv = ventes_serie(e["articles"])
    par_fig = e["cartons"] * PAR_CARTON // max(1, len(e["figs"]))
    for x in e["figs"]:
        # La série gardée pour Vinted, une fois vendue, compte dans sv (pas deux fois)
        x["qte"] = max(0, par_fig - max(sv, int(e.get("reserve") or 0)) - vendues.get(x["code"], 0))


def preparer(series: list):
    doc = base.doc("ebay/series") or {}
    be = {}
    f = ICI.parent / "data" / "cache" / "brickeconomy_figurines.json"
    if f.exists():
        be = json.loads(f.read_text())
    for s in series:
        arts = [a for a in base.lire("stock", f"select=id,quantite,reste,prix_achat,designation&id_set=eq.{s}") or []
                if (a.get("reste") or 0) > 0]
        if not arts:
            print(f"{s} : aucun carton en stock")
            continue
        # « 2X36 BOX » = 2 cartons ; une ligne de 36 boîtes = 1 carton
        cartons = sum(int(a["quantite"]) if int(a["quantite"]) <= 4 else int(a["quantite"]) / PAR_CARTON for a in arts)
        cout = sum(float(a["prix_achat"]) for a in arts) / (cartons * PAR_CARTON)
        figs = personnages(s)
        vendues, series_vendues = ventes_serie([a["id"] for a in arts])
        ancien = {x["code"]: x for x in (doc.get(s) or {}).get("figs", [])}
        # Séries complètes gardées pour Vinted / Leboncoin (« reserve » dans ebay/series) : pas sur eBay
        reserve = int((doc.get(s) or {}).get("reserve") or 0)
        par_fig = cartons * PAR_CARTON // max(1, len(figs))
        lignes = []
        for x in figs:
            b = be.get(x["code"]) or {}
            cote, src = (b.get("valeur_neuf"), "BrickEconomy") if b.get("valeur_neuf") else \
                (round(x["usd"] * USD_EUR, 2) if x["usd"] else None, "BrickLink (Brickset)")
            fixe = (ancien.get(x["code"]) or {}).get("prix_fixe")
            lignes.append({"code": x["code"], "nom": x["nom"], "cote": cote, "src": src,
                           "prix": float(fixe) if fixe else prix_grille(cote, cout), "prix_fixe": fixe,
                           "qte": max(0, par_fig - max(series_vendues, reserve) - vendues.get(x["code"], 0)), "vendues": vendues.get(x["code"], 0),
                           **{k: (ancien.get(x["code"]) or {}).get(k) for k in ("photo", "photo_url", "alias")
                              if (ancien.get(x["code"]) or {}).get(k) is not None}})
        e = doc.get(s) or {}
        e.update({"nom": NOMS.get(s, s), "articles": [a["id"] for a in arts], "cartons": cartons,
                  "cout": round(cout, 2), "figs": lignes, "maj": dt.date.today().isoformat()})
        e.setdefault("valide", False)
        if e.get("inventaire") or e.get("surprise"):
            stock_a_jour(e)
        doc[s] = e
        print(f"{s} {e['nom']} : {cartons} carton(s), {sum(x['qte'] for x in lignes)} figurines, coût {cout:.2f} €/boîte")
    base.doc_ecrire("ebay/series", doc)


def liste():
    doc = base.doc("ebay/series") or {}
    pub = base.doc("ebay/series_annonces") or {}
    for s, e in doc.items():
        etat = "en ligne" if (pub.get(s) or {}).get("listing") else ("validée" if e.get("valide") else "à valider")
        print(f"{s} {e['nom']} ({etat}) : coût {e['cout']:.2f} €/boîte")
        if e.get("surprise"):
            print(f"  surprise : {e.get('qte_surprise')} × {float(e.get('prix_surprise') or 9):.0f} €")
            continue
        for x in e["figs"]:
            c = f"{x['cote']:.2f} €" if x.get("cote") is not None else "?"
            print(f"  {x['nom']:<32} {x['code']:<9} cote {c:<8} → {x['prix']:.0f} € × {x['qte']}")


def valider(series: list, oui=True):
    doc = base.doc("ebay/series") or {}
    for s in series:
        if s in doc:
            doc[s]["valide"] = oui
            # Les figurines vont être vendues à l'unité : le carton passe en part-out
            if oui:
                for a in doc[s].get("articles", []):
                    base.modifier("articles", f"id=eq.{a}", {"strategie": "LOT/DETAILS"})
            print(f"{s} {'validée' if oui else 'mise en pause'}")
    base.doc_ecrire("ebay/series", doc)


def photos(series: list):
    """Photos (local, avant publier.sh) : chaque personnage (vignette officielle) + la série complète."""
    import ebay_photos_figs as pf
    from PIL import Image
    import io
    doc = base.doc("ebay/series") or {}
    for s in series:
        def rebrickable(num, f):
            """Image officielle Rebrickable du set <série>-<num>, recadrée sur fond blanc."""
            if f.exists():
                return True
            try:
                with urllib.request.urlopen(urllib.request.Request(f"https://cdn.rebrickable.com/media/sets/{s}-{num}.jpg",
                                                                  headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
                    im = Image.open(io.BytesIO(r.read())).convert("RGB")
            except Exception:
                return False
            k = min(1000 / im.width, 1000 / im.height)
            im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
            fond = Image.new("RGB", (max(im.width, 500), max(im.height, 500)), "white")
            fond.paste(im, ((fond.width - im.width) // 2, (fond.height - im.height) // 2))
            f.parent.mkdir(parents=True, exist_ok=True)
            fond.save(f, "JPEG", quality=88)
            return True
        for x in doc[s]["figs"]:
            if BRICKSET.get(s) and pf.fabriquer(x["code"]):
                x["photo"], x["photo_url"] = True, pf.URL_PAGES + pf.nom_fichier(x["code"])
            else:
                g = pf.DOSSIER / f"serie-{s}-{x['code'].split('-')[-1] if '-' in x['code'] else x['code']}.jpg"
                num = x["code"].split("-")[1] if "-" in x["code"] else None
                x["photo"] = bool(num and rebrickable(num, g))
                x["photo_url"] = pf.URL_PAGES + g.name if x["photo"] else None
        f = pf.DOSSIER / f"serie-{s}.jpg"
        if not rebrickable(13, f):
            raise SystemExit(f"{s} : pas de photo de la série complète")
        doc[s]["photo_serie"] = pf.URL_PAGES + f.name
        print(s, sum(1 for x in doc[s]["figs"] if x["photo"]), "photos de personnages sur", len(doc[s]["figs"]))
    base.doc_ecrire("ebay/series", doc)


# --- Publication (GitHub) ------------------------------------------------------------------

def description(s: str, e: dict) -> str:
    noms = "".join(f"<li>{html.escape(x['nom'])}</li>" for x in e["figs"])
    return (f"<h2>LEGO Minifigures {html.escape(NOMS_EN.get(s, s))} ({s}) – choisissez votre personnage</h2>"
            "<p><b>Neuve</b> : figurine complète avec ses accessoires, sortie de sa boîte LEGO scellée "
            "(carton d'origine), jamais jouée, jamais exposée.</p>"
            f"<p>Personnages de la série :</p><ul>{noms}</ul>"
            "<p>Choisissez le personnage dans le menu. Plusieurs figurines : ajoutez-les au panier, "
            "<b>+1 € seulement de port par figurine en plus</b>, tout part dans le même envoi.</p>"
            "<p>✉️ Envoi en lettre suivie, figurine protégée.</p>"
            "<p>Vendeur particulier passionné, plus de 500 avis positifs sur d'autres plateformes.</p>")


def publier(essai: bool):
    import ebay_annonces as ea
    doc = base.doc("ebay/series") or {}
    faites = base.doc("ebay/series_annonces") or {}
    a_faire = {s: e for s, e in doc.items() if e.get("valide") or essai}   # essai : toutes, rien publié
    if not a_faire:
        print("aucune série validée")
        return
    ea.TOK = ea.jeton()
    pol = ea.politiques()
    ea.lieu()
    journal = []
    for s, e in a_faire.items():
        stock_a_jour(e)
        try:
            faites[s] = publier_serie(ea, pol, s, e, faites.get(s) or {}, essai, journal)
        except ea.Erreur as err:
            journal.append(f"série {s} : {err}")
    base.doc_ecrire("ebay/series_annonces", faites)
    j = base.doc("journal/ebay") or {}
    j.setdefault("lignes", []).extend(journal + ea.JOURNAL)
    base.doc_ecrire("journal/ebay", j)
    print("\n".join(journal) or "rien")


def publier_surprise(ea, pol, s, e, deja, essai, journal) -> dict:
    """Figurine surprise (03/12) : on ne dit pas lesquelles il reste ; une annonce simple, quantité = stock."""
    v = {"titre": f"LEGO Minifigures {NOMS_EN.get(s, s)} {s} - 1 figurine surprise neuve, complète"[:80],
         "description": (f"<h2>LEGO Minifigures {html.escape(NOMS_EN.get(s, s))} ({s}) – figurine surprise</h2>"
                         "<p><b>Neuve</b> : figurine complète avec ses accessoires, sortie de sa boîte LEGO scellée, "
                         "jamais jouée, jamais exposée.</p><p>Comme en magasin, la surprise reste entière : vous recevez "
                         "une figurine de la série tirée au hasard dans mon stock. Plusieurs exemplaires achetés = "
                         "figurines différentes autant que possible.</p>"
                         "<p>✉️ Envoi en lettre suivie, figurine protégée. Plusieurs figurines : <b>+1 € seulement par "
                         "figurine en plus</b>.</p><p>Vendeur particulier passionné, plus de 500 avis positifs sur d'autres plateformes.</p>"),
         "prix": float(e.get("prix_surprise") or 9), "qte": int(e["qte_surprise"]), "port": dict(PORT),
         "images": [e["photo_serie"]], "nom": NOMS_EN.get(s, s), "code": s, "gamme": "Minifigures", "figurine": True}
    res = ea.publier(f"S{s}", v, pol, essai, deja or None)
    journal.append(f"série {s} surprise : {v['qte']} × {v['prix']:.0f} €" + (" (essai)" if essai else f" ({res.get('listing')})"))
    return deja if essai else res


def publier_serie(ea, pol, s, e, deja, essai, journal) -> dict:
    if e.get("surprise"):
        return publier_surprise(ea, pol, s, e, deja, essai, journal)
    groupe = f"LHQS-{s}"
    v0 = {"nom": f"{NOMS_EN.get(s, s)}", "set": s, "code": s, "gamme": "Minifigures", "figurine": True}
    cat, aspects = ea.categorie(v0)
    asp = ea.appel("GET", f"/commerce/taxonomy/v1/category_tree/{ea._ARBRE}/get_item_aspects_for_category?category_id={cat}")
    variables = [a["localizedAspectName"] for a in asp.get("aspects", [])
                 if (a.get("aspectConstraint") or {}).get("aspectEnabledForVariations")]
    cle = next((n for n in variables if "personnage" in n.lower()), None) or \
        next((n for n in variables if "mod" in n.lower()), None) or (variables[0] if variables else "Personnage")
    aspects.pop(cle, None)
    serie_img = ea.images_ok([e["photo_serie"]]) if e.get("photo_serie") else []
    if not serie_img:
        raise ea.Erreur("photo de la série non téléchargeable : rien publié")
    import ebay_photos_figs as pf
    figs, skus = [], []
    for x in e["figs"]:
        img = ea.images_ok([x.get("photo_url") or pf.URL_PAGES + pf.nom_fichier(x["code"])]) if x.get("photo") else []
        sku = f"{groupe}-{x['code']}"
        q = int(x["qte"])
        if q == 0 and not deja.get("listing"):
            continue   # personnage absent du stock : pas dans le menu
        # Jamais remonter une quantité au-dessus de ce qui reste sur eBay : une vente eBay pas
        # encore saisie dans la base compte encore dans le stock calculé
        if deja.get("listing"):
            it = ea.appel("GET", f"/sell/inventory/v1/inventory_item/{sku}", ok_404=True) or {}
            sur_ebay = ((it.get("availability") or {}).get("shipToLocationAvailability") or {}).get("quantity")
            if sur_ebay is not None:
                q = min(q, int(sur_ebay))
        titre = f"LEGO Minifigure {x['nom']} {x['code']} - {s} {NOMS_EN.get(s, '')} - Neuve"[:80]
        produit = {"title": titre, "aspects": {**aspects, cle: [x["nom"]]}, "imageUrls": img or serie_img,
                   "brand": "LEGO", "mpn": x["code"]}
        if not essai:
            ea.appel("PUT", f"/sell/inventory/v1/inventory_item/{sku}", {
                "product": produit, "condition": "NEW",
                "availability": {"shipToLocationAvailability": {"quantity": q}},
                "packageWeightAndSize": {"weight": {"value": PORT["kg"], "unit": "KILOGRAM"}}})
        figs.append((x, sku, q))
        skus.append(sku)
    tous_img = all(x.get("photo") for x, _, _ in figs)
    quoi = "votre voiture" if BRICKSET.get(s, "") is None else "votre personnage"
    titre = f"LEGO Minifigures {NOMS_EN.get(s, s)} {s} - Choisissez {quoi} - Neuve"[:80]
    corps = {"title": titre, "description": description(s, e), "imageUrls": serie_img,
             "aspects": aspects, "variantSKUs": skus,
             "variesBy": {"specifications": [{"name": cle, "values": [x["nom"] for x, _, _ in figs]}]}}
    if tous_img:
        corps["variesBy"]["aspectsImageVariesBy"] = [cle]
    if not essai:
        ea.appel("PUT", f"/sell/inventory/v1/inventory_item_group/{groupe}", corps)
    offres = dict(deja.get("offres") or {})
    for x, sku, q in figs:
        offre = {"sku": sku, "marketplaceId": ea.MARCHE, "format": "FIXED_PRICE", "availableQuantity": q,
                 "categoryId": cat, "merchantLocationKey": ea.LIEU,
                 "pricingSummary": {"price": {"value": f"{x['prix']:.2f}", "currency": "EUR"}},
                 "listingPolicies": {"fulfillmentPolicyId": pol["port"](PORT), "paymentPolicyId": pol["paiement"],
                                     "returnPolicyId": pol["retour"]}}
        if essai:
            continue
        oid = offres.get(x["code"])
        if not oid:
            ex = (ea.appel("GET", f"/sell/inventory/v1/offer?sku={sku}&marketplace_id={ea.MARCHE}", ok_404=True) or {}).get("offers") or []
            oid = ex[0]["offerId"] if ex else None
        if oid:
            ea.appel("PUT", f"/sell/inventory/v1/offer/{oid}", offre)
        else:
            oid = ea.appel("POST", "/sell/inventory/v1/offer", offre)["offerId"]
        offres[x["code"]] = oid
    res = {**deja, "offres": offres, "qte": {x["code"]: q for x, _, q in figs},
           "prix": {x["code"]: x["prix"] for x, _, _ in figs}, "le": dt.datetime.now().isoformat(timespec="minutes")}
    if essai:
        journal.append(f"série {s} (essai) : catégorie {cat}, menu « {cle} », {len(figs)} personnages, "
                       f"{sum(q for _, _, q in figs)} figurines, photos {'par personnage' if tous_img else 'série seule'}")
        return deja
    if not deja.get("listing"):
        r = ea.appel("POST", "/sell/inventory/v1/offer/publish_by_inventory_item_group",
                     {"inventoryItemGroupKey": groupe, "marketplaceId": ea.MARCHE})
        res["listing"] = r.get("listingId")
        res["cree_le"] = ea.jour_paris()
        journal.append(f"série {s} publiée : {len(figs)} personnages, {sum(q for _, _, q in figs)} figurines ({res['listing']})")
    else:
        journal.append(f"série {s} mise à jour")
    return res


if __name__ == "__main__":
    cmd, args = (sys.argv[1] if len(sys.argv) > 1 else "liste"), [a for a in sys.argv[2:] if not a.startswith("--")]
    if cmd == "preparer":
        preparer(args or list(BRICKSET))
    elif cmd == "photos":
        photos(args or list((base.doc("ebay/series") or {})))
    elif cmd == "liste":
        liste()
    elif cmd == "valider":
        valider(args)
    elif cmd == "pause":
        valider(args, False)
    elif cmd == "publier":
        publier("--essai" in sys.argv)
