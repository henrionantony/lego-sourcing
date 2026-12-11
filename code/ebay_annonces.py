"""Publie sur eBay.fr les annonces préparées par ebay_preparer.py (document « ebay/a_publier »).

API officielles eBay (Sell Inventory / Account), avec l'autorisation du vendeur
(EBAY_REFRESH_TOKEN) ; lieu d'expédition EBAY_LIEU (« Ville CodePostal »). Une fois pour toutes :
politiques de paiement, de retour (non acceptés) et de port (une par grille France / UE / RU),
lieu d'expédition. Puis par set : fiche produit, offre, publication. Résultat dans « ebay/annonces »
{set: {"sku", "offre", "listing", "prix", "qte", "le"}} ; aucune donnée d'acheteur n'est gardée.
Journal public : seulement des compteurs ; le détail des erreurs va dans « journal/ebay ».

Usage : python3 ebay_annonces.py [--essai]   (--essai : tout sauf la publication)
"""
import base64
import datetime as dt
import json
import os
import html
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import base

API = "https://api.ebay.com"
MARCHE = "EBAY_FR"
SCOPES = " ".join(["https://api.ebay.com/oauth/api_scope"]  # catégories (Taxonomy)
                  + ["https://api.ebay.com/oauth/api_scope/" + s for s in ("sell.inventory", "sell.account")])
LIEU = "legohq"
ISO3 = {"AUT": "AT", "BEL": "BE", "BGR": "BG", "HRV": "HR", "CYP": "CY", "CZE": "CZ", "DNK": "DK", "EST": "EE",
        "FIN": "FI", "DEU": "DE", "GRC": "GR", "HUN": "HU", "IRL": "IE", "ITA": "IT", "LVA": "LV", "LTU": "LT",
        "LUX": "LU", "MLT": "MT", "NLD": "NL", "POL": "PL", "PRT": "PT", "ROU": "RO", "SVK": "SK", "SVN": "SI",
        "ESP": "ES", "SWE": "SE", "CHE": "CH", "GBR": "GB", "FRA": "FR"}
UE = ["AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU",
      "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "CH"]
JOURNAL = []
PAR_JOUR = int(os.environ.get("EBAY_PAR_JOUR") or 5)
MAX_EN_LIGNE = 150   # annonces gratuites déposables par mois (compteur eBay remis à zéro le 1er)


class Erreur(Exception):
    pass


def jeton() -> str:
    cle = f"{os.environ['EBAY_CLIENT_ID']}:{os.environ['EBAY_CLIENT_SECRET']}".encode()
    # Jeton de renouvellement obtenu avec ebay_jeton.py (rangé chiffré), sinon le secret GitHub
    import ebay_jeton
    rt = ebay_jeton.jeton_range() or os.environ.get("EBAY_REFRESH_TOKEN", "").strip()
    print(f"::add-mask::{rt}")
    corps = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt, "scope": SCOPES}).encode()
    req = urllib.request.Request(API + "/identity/v1/oauth2/token", data=corps, method="POST", headers={
        "Authorization": "Basic " + base64.b64encode(cle).decode(), "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        if len(rt) > 1000:
            # Jeton d'accès (User Token, valable 2 h) collé à la place du jeton de renouvellement : on s'en sert tel quel
            print("jeton d'accès utilisé directement (valable 2 h)")
            return rt
        sorte = "inconnue"
        sys.exit(f"autorisation vendeur refusée ({e.code}) : jeton {sorte}, longueur {len(rt)}, "
                 f"réponse {e.read()[:200].decode(errors='replace')}")


TOK = None


def appel(methode: str, chemin: str, corps=None, ok_404=False, _relance=False):
    data = json.dumps(corps).encode() if corps is not None else None
    req = urllib.request.Request(API + chemin, data=data, method=methode, headers={
        "Authorization": "Bearer " + TOK, "Content-Type": "application/json", "Accept": "application/json",
        "Content-Language": "fr-FR", "Accept-Language": "fr-FR", "X-EBAY-C-MARKETPLACE-ID": MARCHE})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            t = r.read()
            return json.loads(t) if t else {}
    except urllib.error.HTTPError as e:
        t = e.read().decode(errors="replace")
        if ok_404 and e.code == 404:
            return None
        if e.code >= 500 and not _relance:
            import time
            time.sleep(3)
            return appel(methode, chemin, corps, ok_404, True)
        raise Erreur(f"{methode} {chemin.split('?')[0]} → {e.code} {t[:600]}")
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        # Coupure réseau passagère (07/11 : « Connection reset by peer » a arrêté tout le passage)
        if not _relance:
            import time
            time.sleep(5)
            return appel(methode, chemin, corps, ok_404, True)
        raise Erreur(f"{methode} {chemin.split('?')[0]} → réseau : {e}")


def creer(chemin: str, corps: dict, champ: str) -> str:
    """Crée une politique ; si eBay en a déjà une identique (« Conditions en double »), reprend celle-là."""
    try:
        return appel("POST", chemin, corps)[champ]
    except Erreur as e:
        m = re.search(r'"duplicatePolicyId","value":"(\d+)"', str(e))
        if m:
            return m.group(1)
        raise


def politiques() -> dict:
    """Paiement et retour (créés une fois), plus la fonction qui donne la politique de port d'une grille."""
    try:
        appel("POST", "/sell/account/v1/program/opt_in", {"programType": "SELLING_POLICY_MANAGEMENT"})
    except Erreur as e:
        if "already" not in str(e).lower() and "20403" not in str(e) and "409" not in str(e):
            JOURNAL.append(f"opt_in : {e}")
    q = f"?marketplace_id={MARCHE}"
    pay = (appel("GET", "/sell/account/v1/payment_policy" + q) or {}).get("paymentPolicies", [])
    pay = next((p["paymentPolicyId"] for p in pay if p["name"] == "LegoHQ paiement"), None) or creer(
        "/sell/account/v1/payment_policy", {"name": "LegoHQ paiement", "marketplaceId": MARCHE,
        "categoryTypes": [{"name": "ALL_EXCLUDING_MOTORS_VEHICLES"}], "immediatePay": True}, "paymentPolicyId")
    ret = (appel("GET", "/sell/account/v1/return_policy" + q) or {}).get("returnPolicies", [])
    ret = next((p["returnPolicyId"] for p in ret if p["name"] == "LegoHQ sans retour"), None) or creer(
        "/sell/account/v1/return_policy", {"name": "LegoHQ sans retour", "marketplaceId": MARCHE,
        "categoryTypes": [{"name": "ALL_EXCLUDING_MOTORS_VEHICLES"}], "returnsAccepted": False}, "returnPolicyId")
    pols = (appel("GET", "/sell/account/v1/fulfillment_policy" + q) or {}).get("fulfillmentPolicies", [])
    ful = {p["name"]: p["fulfillmentPolicyId"] for p in pols}
    # Délai d'expédition : DELAI jours ouvrés partout (27/10), y compris les politiques déjà créées
    for p in pols:
        if p["name"].startswith("LegoHQ") and (p.get("handlingTime") or {}).get("value") != DELAI:
            corps = {k: v for k, v in p.items() if k not in ("fulfillmentPolicyId", "warnings")}
            corps["handlingTime"] = {"value": DELAI, "unit": "DAY"}
            try:
                appel("PUT", f"/sell/account/v1/fulfillment_policy/{p['fulfillmentPolicyId']}", corps)
                JOURNAL.append(f"délai {DELAI} j : {p['name']}")
            except Erreur as e:
                JOURNAL.append(f"délai {p['name']} : {e}")
    services = services_port()
    remise = remise_groupee()

    pays_ue = list(UE)   # réduit aux destinations qu'eBay.fr accepte une par une (sinon refus 216347)

    def port(p: dict) -> str:
        # Figurine : lettre suivie, France seulement. « add » = port de chaque exemplaire en plus (même annonce)
        lettre, add = bool(p.get("lettre")), p.get("add")
        nom = (f"LegoHQ lettre FR {p['fr']:.2f}" if lettre else f"LegoHQ port FR {p['fr']:.2f} UE {p['ue']:.2f} RU {p['uk']:.2f}") \
            + (f" +{add:.2f}" if add else "") + (" groupé" if remise else "") \
            + (f" MR {p['mr']:.2f}" if p.get("mr") and services.get("mr") and not lettre else "")
        if nom in ful:
            return ful[nom]
        eur = lambda x: {"value": f"{x:.2f}", "currency": "EUR"}
        plus = lambda x: {"additionalShippingCost": eur(add or x)}
        for _ in range(3):
            fr = {"shippingServiceCode": services["lettre"] if lettre else services["fr"], "shippingCost": eur(p["fr"]),
                  "sortOrder": 1, **plus(p["fr"])}
            options = [{"optionType": "DOMESTIC", "costType": "FLAT_RATE", "shippingServices": [fr]}]
            # Mondial Relay en option France, annonce par annonce (« mondial_relay » dans ebay/reglages, 18/11)
            if p.get("mr") and services.get("mr") and not lettre:
                options[0]["shippingServices"].append({"shippingServiceCode": services["mr"], "shippingCost": eur(p["mr"]),
                                                       "sortOrder": 2, **plus(p["mr"])})
            if remise:
                options[0]["shippingDiscountProfileId"] = remise
            if not lettre:
                options.append({"optionType": "INTERNATIONAL", "costType": "FLAT_RATE", "shippingServices": [
                    {"shippingServiceCode": services["int"], "shippingCost": eur(p["ue"]), "sortOrder": 1, **plus(p["ue"]),
                     "shipToLocations": {"regionIncluded": [{"regionName": c} for c in pays_ue]}},
                    {"shippingServiceCode": services["int"], "shippingCost": eur(p["uk"]), "sortOrder": 2, **plus(p["uk"]),
                     "shipToLocations": {"regionIncluded": [{"regionName": "GB"}]}}]})
            corps = {
                "name": nom, "marketplaceId": MARCHE, "categoryTypes": [{"name": "ALL_EXCLUDING_MOTORS_VEHICLES"}],
                "handlingTime": {"value": DELAI, "unit": "DAY"}, "shippingOptions": options,
                "shipToLocations": {"regionIncluded": [{"regionName": c} for c in (["FR"] if lettre else pays_ue + ["GB", "FR"])]}}
            try:
                ful[nom] = creer("/sell/account/v1/fulfillment_policy", corps, "fulfillmentPolicyId")
                return ful[nom]
            except Erreur as e:
                m = re.search(r'"name":"([A-Z,]{3,})","value":"[^"]*destinations', str(e))
                if not m:
                    raise
                refus = {ISO3.get(x, x) for x in m.group(1).split(",")}
                pays_ue[:] = [c for c in pays_ue if c not in refus]
                JOURNAL.append(f"destinations refusées par eBay.fr : {' '.join(sorted(refus))}")
        raise Erreur("politique de port impossible")
    return {"paiement": pay, "retour": ret, "port": port}


def services_port() -> dict:
    """Codes eBay des services Colissimo (France et international), lus dans les détails du site eBay.fr
    (API Trading GeteBayDetails, site 71)."""
    import re
    corps = ('<?xml version="1.0" encoding="utf-8"?><GeteBayDetailsRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
             '<DetailName>ShippingServiceDetails</DetailName></GeteBayDetailsRequest>').encode()
    req = urllib.request.Request(API + "/ws/api.dll", data=corps, method="POST", headers={
        "X-EBAY-API-SITEID": "71", "X-EBAY-API-COMPATIBILITY-LEVEL": "1225", "X-EBAY-API-CALL-NAME": "GeteBayDetails",
        "X-EBAY-API-IAF-TOKEN": TOK, "Content-Type": "text/xml"})
    liste = []
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            x = r.read().decode(errors="replace")
        for b in re.findall(r"<ShippingServiceDetails>(.*?)</ShippingServiceDetails>", x, re.S):
            g = lambda t: (re.search(rf"<{t}>(.*?)</{t}>", b, re.S) or [None, ""])[1]
            if g("ValidForSellingFlow") == "true":
                liste.append((g("ShippingService"), g("Description"), g("InternationalService") == "true"))
    except Exception as e:
        JOURNAL.append(f"services de port : {e}")
    choisir = lambda inter: next((c for c, d, i in liste if i == inter and "colissimo" in (c + d).lower()), None)
    fr, it = choisir(False), choisir(True)
    # Figurines : lettre suivie (« lettre » et « suivi » dans le nom), sinon Colissimo
    lettres = [(c, d) for c, d, i in liste if not i and "lettre" in (c + d).lower()]
    lettre = next((c for c, d in lettres if "suivi" in (c + d).lower()), None) or (lettres[0][0] if lettres else fr)
    JOURNAL.append(f"services : {fr} / {it} / lettre {lettre} parmi {len(liste)} ; colissimo et lettres : "
                   + ", ".join(f"{c}{'*' if i else ''}" for c, d, i in liste if "coli" in (c + d).lower() or "lettre" in (c + d).lower()))
    mr = next((c for c, d, i in liste if not i and "mondial" in (c + d).lower()), None)
    JOURNAL.append(f"Mondial Relay : {mr or 'introuvable'} ; " + ", ".join(f"{c} ({d})" for c, d, i in liste if not i and "relais" in (c + d).lower() or "relay" in (c + d).lower()))
    if not fr or not it:
        raise Erreur("services Colissimo introuvables")
    return {"fr": fr, "int": it, "lettre": lettre, "mr": mr}


DELAI = 3      # délai d'expédition en jours ouvrés (3 minimum, demandé le 27/10)
REMISE = 3.0   # envoi groupé : chaque article en plus coûte son port moins 3 € (figurine 4 € → +1 €)


def trading(appel_nom: str, corps: str) -> str:
    req = urllib.request.Request(API + "/ws/api.dll", data=(
        f'<?xml version="1.0" encoding="utf-8"?><{appel_nom}Request xmlns="urn:ebay:apis:eBLBaseComponents">'
        f'{corps}</{appel_nom}Request>').encode(), method="POST", headers={
        "X-EBAY-API-SITEID": "71", "X-EBAY-API-COMPATIBILITY-LEVEL": "1225", "X-EBAY-API-CALL-NAME": appel_nom,
        "X-EBAY-API-IAF-TOKEN": TOK, "Content-Type": "text/xml"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode(errors="replace")


def remise_groupee() -> str | None:
    """Règle d'envoi groupé du compte (API Trading) : « déduire REMISE € du port de chaque article en plus ».
    Créée une fois ; sans elle, chaque article garde son port plein."""
    nom = f"LegoHQ groupe -{REMISE:.0f}"
    try:
        x = trading("GetShippingDiscountProfiles", "")
        for b in re.findall(r"<DiscountProfile>(.*?)</DiscountProfile>", x, re.S):
            if f"<DiscountProfileName>{nom}</DiscountProfileName>" in b:
                return re.search(r"<DiscountProfileID>(.*?)</DiscountProfileID>", b).group(1)
        x = trading("SetShippingDiscountProfiles",
                    "<CurrencyID>EUR</CurrencyID><CombinedDuration>Days_14</CombinedDuration><ModifyActionCode>Add</ModifyActionCode><FlatShippingDiscount>"
                    "<DiscountName>EachAdditionalAmountOff</DiscountName><DiscountProfile>"
                    f"<DiscountProfileName>{nom}</DiscountProfileName>"
                    f'<EachAdditionalAmountOff currencyID="EUR">{REMISE:.2f}</EachAdditionalAmountOff>'
                    "</DiscountProfile></FlatShippingDiscount>")
        if "<Ack>Failure</Ack>" in x:
            JOURNAL.append("remise groupée refusée : " + " | ".join(re.findall(r"<LongMessage>(.*?)</LongMessage>", x))[:400])
            return None
        x = trading("GetShippingDiscountProfiles", "")
        for b in re.findall(r"<DiscountProfile>(.*?)</DiscountProfile>", x, re.S):
            if f"<DiscountProfileName>{nom}</DiscountProfileName>" in b:
                JOURNAL.append("remise groupée créée")
                return re.search(r"<DiscountProfileID>(.*?)</DiscountProfileID>", b).group(1)
        JOURNAL.append("remise groupée introuvable après création")
    except Exception as e:
        JOURNAL.append(f"remise groupée : {e}")
    return None


def reviser(item: str, prix: float, qte: int):
    """Prix et quantité d'une annonce par l'API Trading (annonces dont l'offre n'est plus rattachée)."""
    x = trading("ReviseInventoryStatus", f"<InventoryStatus><ItemID>{item}</ItemID>"
                f"<StartPrice>{prix:.2f}</StartPrice><Quantity>{int(qte)}</Quantity></InventoryStatus>")
    if "<Ack>Failure</Ack>" in x:
        raise Erreur(" | ".join(re.findall(r"<LongMessage>(.*?)</LongMessage>", x))[:300])


def jour_paris() -> str:
    from zoneinfo import ZoneInfo
    return dt.datetime.now(ZoneInfo("Europe/Paris")).date().isoformat()


def manuelles(faites: dict) -> dict:
    """Annonces en ligne sur le compte eBay qui ne viennent pas de l'outil (mises à la main) :
    {numéro de set: [annonces]}. Leurs sets ne reçoivent pas de nouvelle annonce (pas de doublon).
    Liste gardée dans ebay/manuelles (titre, prix, quantité : jamais de données d'acheteur)."""
    nos = {str(v.get("listing")) for v in faites.values() if v.get("listing")}
    # Annonces déjà terminées par l'outil : GetMyeBaySelling les renvoie encore un temps comme actives
    t = base.doc("ebay/manuelles_terminees") or {}
    nos |= {str(x.get("id")) for x in (t.get("terminees") or []) + [e for e in t.get("erreurs") or []
                                                                     if "terminée" in (e.get("erreur") or "")] if isinstance(x, dict)}
    out, page = [], 1
    try:
        while page <= 20:
            x = trading("GetMyeBaySelling", "<ActiveList><Include>true</Include><Pagination>"
                        f"<EntriesPerPage>200</EntriesPerPage><PageNumber>{page}</PageNumber></Pagination></ActiveList>"
                        "<DetailLevel>ReturnAll</DetailLevel>")
            if "<Ack>Failure</Ack>" in x:
                JOURNAL.append("annonces du compte illisibles : " + " | ".join(re.findall(r"<LongMessage>(.*?)</LongMessage>", x))[:300])
                return {}
            act = x.split("<ActiveList>", 1)[-1]
            for b in re.findall(r"<Item>(.*?)</Item>", act, re.S):
                i = re.search(r"<ItemID>(\d+)</ItemID>", b)
                if not i or i.group(1) in nos:
                    continue
                t = html.unescape((re.search(r"<Title>(.*?)</Title>", b, re.S) or [None, ""])[1])
                pr = re.search(r"<CurrentPrice[^>]*>([\d.]+)</CurrentPrice>", b)
                q = re.search(r"<QuantityAvailable>(\d+)</QuantityAvailable>", b)
                out.append({"id": i.group(1), "titre": t, "prix": float(pr.group(1)) if pr else None,
                            "qte": int(q.group(1)) if q else None, "sets": re.findall(r"\b(\d{4,7})\b", t)})
            pages = re.search(r"<TotalNumberOfPages>(\d+)</TotalNumberOfPages>", act)
            if not pages or page >= int(pages.group(1)):
                break
            page += 1
    except Exception as e:
        JOURNAL.append(f"annonces du compte : {e}")
        return {}
    base.doc_ecrire("ebay/manuelles", {"le": dt.datetime.now().isoformat(timespec="minutes"), "annonces": out})
    par: dict[str, list] = {}
    for a in out:
        for n in a["sets"]:
            par.setdefault(n, []).append(a)
    return par


def terminer_manuelles(faites: dict, doublons: bool = False):
    """Termine sur eBay toutes les annonces faites à la main (pas par l'outil), à ta demande :
    on repart de zéro avec les prix calculés. Titres gardés dans ebay/manuelles_terminees."""
    manuelles(faites)
    liste = (base.doc("ebay/manuelles") or {}).get("annonces", [])
    if doublons:
        # Seulement les sets que l'outil remet en vente, ou que tu n'as plus (« absents » des réglages)
        garde = {k.split("-")[0] for k in base.doc("ebay/a_publier") or {}} | set((base.doc("ebay/reglages") or {}).get("absents", []))
        liste = [a for a in liste if set(a["sets"]) & garde]
    fini, ko = [], []
    for a in liste:
        try:
            x = trading("EndItem", f"<ItemID>{a['id']}</ItemID><EndingReason>NotAvailable</EndingReason>")
            (ko if "<Ack>Failure</Ack>" in x else fini).append(a if "<Ack>Failure</Ack>" not in x else
                {**a, "erreur": " | ".join(re.findall(r"<LongMessage>(.*?)</LongMessage>", x))[:200]})
        except Exception as e:
            ko.append({**a, "erreur": str(e)[:200]})
    base.doc_ecrire("ebay/manuelles_terminees", {"le": dt.datetime.now().isoformat(timespec="minutes"), "terminees": fini, "erreurs": ko})
    print(f"{len(fini)} annonces faites à la main terminées, {len(ko)} erreurs")



def empreinte(v: dict) -> str:
    """Empreinte du titre et de la description : une annonce en ligne est mise à jour quand ils changent."""
    import hashlib
    return hashlib.sha1((v.get("titre", "") + v.get("description", "")).encode()).hexdigest()[:12]

_IMG = {}


_RAISON = {}  # hôte -> première raison d'échec (journal)


def images_ok(urls: list) -> list:
    """Garde les photos qu'eBay pourra télécharger (réponse 200 et vraie image), 24 au plus."""
    out = []
    for u in urls:
        if u not in _IMG:
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    ct, n = r.headers.get("Content-Type", ""), len(r.read())
                    _IMG[u] = r.status == 200 and ct.startswith("image") and n > 2000
                    if not _IMG[u]:
                        _RAISON[u.split("/")[2]] = f"{r.status} {ct} {n} o"
            except Exception as e:
                _IMG[u] = False
                _RAISON[u.split("/")[2]] = str(e)[:120]
        if _IMG[u] and u not in out:
            out.append(u)
    return out[:24]


def lieu():
    if appel("GET", f"/sell/inventory/v1/location/{LIEU}", ok_404=True):
        return
    ville, cp = os.environ["EBAY_LIEU"].strip().rsplit(" ", 1)
    appel("POST", f"/sell/inventory/v1/location/{LIEU}", {
        "location": {"address": {"city": ville, "postalCode": cp, "country": "FR"}},
        "locationTypes": ["WAREHOUSE"], "name": "LegoHQ", "merchantLocationStatus": "ENABLED"})


_ARBRE = None


def categorie(v: dict) -> tuple[str, dict]:
    """Catégorie suggérée par eBay et caractéristiques remplies (obligatoires d'abord)."""
    global _ARBRE
    if _ARBRE is None:
        _ARBRE = appel("GET", f"/commerce/taxonomy/v1/get_default_category_tree_id?marketplace_id={MARCHE}")["categoryTreeId"]
    fig = bool(v.get("figurine"))
    sug = appel("GET", f"/commerce/taxonomy/v1/category_tree/{_ARBRE}/get_category_suggestions?q="
                + urllib.parse.quote(f"LEGO minifigure {v['nom']}" if fig else f"LEGO {v['nom']} set complet"))
    cats = [c["category"]["categoryId"] for c in sug.get("categorySuggestions", [])]
    noms = [c["category"]["categoryName"] for c in sug.get("categorySuggestions", [])]
    # Préférer « ensembles complets » LEGO, ou la catégorie des minifigs
    mots = ("minifig", "figurine") if fig else ("complet", "complete")
    i = next((k for k, n in enumerate(noms) if any(m in n.lower() for m in mots)), 0)
    cat = cats[i]
    asp = appel("GET", f"/commerce/taxonomy/v1/category_tree/{_ARBRE}/get_item_aspects_for_category?category_id={cat}")
    connu = {"marque": "LEGO", "numéro": v["set"], "mpn": v["set"], "référence": v["set"], "gamme": v.get("gamme"),
             "thème": v.get("gamme"), "nombre de pièces": v.get("pieces"), "année": v.get("annee"), "ean": v.get("ean"),
             "type": "Ensemble complet", "caractéristiques": "Boîte scellée", "nom": v["nom"]}
    if fig:
        connu.update({"numéro": v["code"], "mpn": v["code"], "référence": v["code"], "type": "Minifigurine",
                      "caractéristiques": None, "personnage": v["nom"], "nombre de pièces": None})
    out = {}
    for a in asp.get("aspects", []):
        n = a["localizedAspectName"]
        val = next((str(x) for k, x in connu.items() if x and k in n.lower()), None)
        valeurs = [x["localizedValue"] for x in a.get("aspectValues", [])]
        if val and a.get("aspectConstraint", {}).get("aspectMode") == "SELECTION_ONLY":
            val = next((x for x in valeurs if x.lower() == val.lower()), None)
        if val:
            out[n] = [val]
        elif a.get("aspectConstraint", {}).get("aspectRequired"):
            # Obligatoire sans valeur connue : première valeur proposée qui ne dit rien de faux
            sur = next((x for x in valeurs if x.lower() in ("lego", "non applicable", "ne s'applique pas", "sans objet")), None)
            if sur:
                out[n] = [sur]
            else:
                raise Erreur(f"caractéristique obligatoire « {n} » inconnue (catégorie {noms[i]})")
    return cat, out


def publier(s: str, v: dict, pol: dict, essai: bool, deja: dict | None = None) -> dict:
    v = {**v, "set": s}
    sku = f"LHQ-{s}"
    cat, aspects = categorie(v)
    images = images_ok(v["images"])
    # Règle (07/11) : jamais d'annonce sans photo vérifiée. Une photo que le serveur ne peut pas
    # télécharger, eBay non plus : l'annonce partait sans image. On refuse et on le note au journal.
    if not images:
        raise Erreur("aucune photo téléchargeable (" + "; ".join(f"{h} : {r}" for h, r in _RAISON.items()) + ")")
    produit = {"title": v["titre"], "description": v["description"], "aspects": aspects, "imageUrls": images,
               "brand": "LEGO", "mpn": v.get("code") or s}
    if v.get("ean"):
        produit["ean"] = [v["ean"]]
    corps = lambda: {"product": produit, "condition": v.get("condition") or "NEW",
                     "availability": {"shipToLocationAvailability": {"quantity": int(v["qte"])}},
                     "packageWeightAndSize": {"weight": {"value": v["port"]["kg"], "unit": "KILOGRAM"}}}
    try:
        appel("PUT", f"/sell/inventory/v1/inventory_item/{sku}", corps())
    except Erreur as e:
        # 11/12 : 25002 « code JavaScript » aussi sur la mise à jour de la fiche (40779) :
        # vient de la fiche catalogue eBay liée à l'EAN ; on réessaie une fois sans EAN
        if "25002" not in str(e) or "ean" not in produit:
            raise
        del produit["ean"]
        appel("PUT", f"/sell/inventory/v1/inventory_item/{sku}", corps())
    offre = {"sku": sku, "marketplaceId": MARCHE, "format": "FIXED_PRICE", "availableQuantity": int(v["qte"]),
             "categoryId": cat, "listingDescription": v["description"], "merchantLocationKey": LIEU,
             "pricingSummary": {"price": {"value": f"{v['prix']:.2f}", "currency": "EUR"}},
             "listingPolicies": {"fulfillmentPolicyId": pol["port"](v["port"]), "paymentPolicyId": pol["paiement"],
                                 "returnPolicyId": pol["retour"]}}
    # « Faire une offre » : accepte seul à ~7 % sous le prix, refuse seul sous 80 % du prix
    # ou sous le plancher de marge ; entre les deux, l'offre attend ta réponse
    if v.get("plancher") and v["plancher"] + 1 < v["prix"]:
        refus = float(max(v["plancher"], round(v["prix"] * 0.80)))
        accepte = max(refus + 1, round(v["prix"] * 0.93))
        if accepte < v["prix"]:
            offre["listingPolicies"]["bestOfferTerms"] = {
                "bestOfferEnabled": True,
                "autoAcceptPrice": {"value": f"{accepte:.2f}", "currency": "EUR"},
                "autoDeclinePrice": {"value": f"{refus:.2f}", "currency": "EUR"}}
    try:
        ex = appel("GET", f"/sell/inventory/v1/offer?sku={sku}&marketplace_id={MARCHE}", ok_404=True) or {}
    except Erreur:
        ex = {}
    ex = (ex.get("offers") or [None])[0]
    if ex and not (deja and deja.get("listing")) and (ex.get("status") == "PUBLISHED" or (deja or {}).get("anciennes")):
        # offre encore rattachée à une annonce terminée (vendue, ou remise en vente) : eBay refuse
        # de la republier (erreur 500) ; on l'efface et on en crée une neuve
        appel("DELETE", f"/sell/inventory/v1/offer/{ex['offerId']}", ok_404=True)
        ex = None
    if ex:
        oid = ex["offerId"]
        appel("PUT", f"/sell/inventory/v1/offer/{oid}", offre)
    else:
        oid = appel("POST", "/sell/inventory/v1/offer", offre)["offerId"]
    res = {"sku": sku, "offre": oid, "prix": v["prix"], "qte": v["qte"], "port": v["port"], "img": len(v["images"]), "desc": empreinte(v), "plancher": v.get("plancher"),
           "le": dt.datetime.now().isoformat(timespec="minutes")}
    if deja and deja.get("listing"):
        res["listing"] = deja["listing"]          # annonce en ligne : la mise à jour de l'offre suffit
    elif not essai:
        res["cree_le"] = jour_paris()   # compte dans le quota du mois
        try:
            res["listing"] = appel("POST", f"/sell/inventory/v1/offer/{oid}/publish")["listingId"]
        except Erreur as e:
            # 25002 « code JavaScript » sans rien de tel chez nous : vient de la fiche catalogue
            # eBay rattachée à l'EAN ; on republie une fois sans EAN
            if "25002" not in str(e) or "ean" not in produit:
                raise
            del produit["ean"]
            appel("PUT", f"/sell/inventory/v1/inventory_item/{sku}", {
                "product": produit, "condition": v.get("condition") or "NEW",
                "availability": {"shipToLocationAvailability": {"quantity": int(v["qte"])}},
                "packageWeightAndSize": {"weight": {"value": v["port"]["kg"], "unit": "KILOGRAM"}}})
            res["listing"] = appel("POST", f"/sell/inventory/v1/offer/{oid}/publish")["listingId"]
    return res


def vendue_et_reste(s: str, v: dict) -> bool:
    """Annonce terminée par une vente (stock eBay à 0, pas un retrait à la main) et au moins
    une autre boîte en stock. Tant que la vente n'est pas saisie dans la base, la boîte vendue
    y compte encore : il en faut alors 2 pour ne jamais vendre deux fois la dernière."""
    if not s.isdigit():
        return False
    try:
        item = appel("GET", f"/sell/inventory/v1/inventory_item/{v.get('sku') or 'LHQ-' + s}", ok_404=True) or {}
    except Erreur:
        return False
    q = ((item.get("availability") or {}).get("shipToLocationAvailability") or {}).get("quantity")
    if q != 0:
        return False
    # Vue « stock » : achats moins ventes saisies (le statut des articles n'est pas tenu à jour,
    # 18/11 : 76907 remis en vente alors que la dernière boîte était vendue)
    stock = sum(int(x.get("reste") or 0) for x in base.lire("stock", f"select=reste&id_set=eq.{s}&livre=eq.true") or [])
    depuis = str(v.get("le") or "")[:10] or "2000-01-01"
    saisie = base.lire("ventes", f"select=id&plateforme=eq.EBAY&nom_article=ilike.*{s}*&date_vente=gte.{depuis}") or []
    return stock >= (1 if saisie else 2)


def retirer(faites: dict, essai: bool) -> int:
    """Retire d'eBay (annonce retirée, offre gardée) : les sets encore moins chers chez LEGO ou
    exclus à la main (ebay/a_retirer), et ce qui est déjà vendu ailleurs (ebay_ventes)."""
    import ebay_ventes
    vendues = ebay_ventes.a_retirer(faites)
    retirees = 0
    for s in list(dict.fromkeys(list(base.doc("ebay/a_retirer") or []) + list(vendues))):
        v = faites.get(s)
        if v and v.get("listing") and not v.get("retire") and not essai:
            try:
                appel("POST", f"/sell/inventory/v1/offer/{v['offre']}/withdraw")
                v.update(retire=True, retire_le=dt.date.today().isoformat(), par="vendu ailleurs" if s in vendues else "regle")
                retirees += 1
                if s in vendues:
                    JOURNAL.append(f"{s} retiré : {vendues[s]}")
            except Erreur as e:
                if s in vendues and ("ENDED" in str(e) or "25002" in str(e) or "not published" in str(e).lower()):
                    v.update(retire=True, retire_le=dt.date.today().isoformat(), par="vendeur")
                JOURNAL.append(f"retrait {s} : {e}")
    if vendues and not essai:
        ebay_ventes.noter(vendues)
    return retirees


def main():
    global TOK
    essai = "--essai" in sys.argv
    TOK = jeton()
    if "--terminer-manuelles" in sys.argv or "--terminer-doublons" in sys.argv:
        terminer_manuelles(base.doc("ebay/annonces") or {}, "--terminer-doublons" in sys.argv)
        return
    if "--lister-manuelles" in sys.argv:
        print(f"{sum(1 for _ in (manuelles(base.doc('ebay/annonces') or {})))} sets en vente à la main")
        return
    a_faire = base.doc("ebay/a_publier") or {}
    faites = base.doc("ebay/annonces") or {}
    # Annonces retirées à la main sur eBay : notées « retire », jamais republiées ni mises à jour
    for s, v in faites.items():
        if v.get("listing") and not v.get("retire") and not v.get("trading"):
            try:
                o = appel("GET", f"/sell/inventory/v1/offer/{v['offre']}", ok_404=True) or {}
            except Erreur:
                continue
            etat = (o.get("listing") or {}).get("listingStatus") or ""
            if not o or o.get("status") != "PUBLISHED" or etat in ("ENDED", "INACTIVE", "OUT_OF_STOCK"):
                if o and vendue_et_reste(s, v):
                    # Terminée par une vente (quantité tombée à 0) et il reste du stock : une seule
                    # boîte par annonce (choix du vendeur 01/11), on en redépose une ce soir
                    v.setdefault("anciennes", []).append(v.pop("listing"))
                    v["vendu_le"] = dt.date.today().isoformat()
                    JOURNAL.append(f"{s} : vendu sur eBay, remis en vente (il en reste)")
                else:
                    v.update(retire=True, retire_le=dt.date.today().isoformat(), par="vendeur")
    # Sets à remettre en vente une fois (« relancer » dans ebay/reglages) : vendus sur eBay alors
    # qu'il en reste en stock. L'annonce terminée par la vente est oubliée, une nouvelle est déposée
    # sur la même offre (compte dans le quota du mois)
    relance = [s for s in (base.doc("ebay/reglages") or {}).get("relancer", []) if s in faites]
    for s in relance:
        v = faites[s]
        if v.get("listing"):
            v.setdefault("anciennes", []).append(v.pop("listing"))
        for k in ("retire", "retire_le", "par"):
            v.pop(k, None)
    retirees = retirer(faites, essai)
    if "--retraits" in sys.argv:
        # Passage rapide demandé après une vente ailleurs : seulement les retraits
        base.doc_ecrire("ebay/annonces", faites)
        base.doc_ecrire("journal/ebay", {"le": dt.datetime.now().isoformat(timespec="minutes"), "lignes": JOURNAL})
        print(f"{retirees} annonces retirées")
        return
    a_faire = {s: v for s, v in a_faire.items() if not (faites.get(s) or {}).get("retire")}
    # Option Mondial Relay par annonce (18/11) : {"<set>": prix} dans ebay/reglages.mondial_relay
    mrel = (base.doc("ebay/reglages") or {}).get("mondial_relay") or {}
    for s, v in a_faire.items():
        if mrel.get(s.split("-")[0]) and v.get("port"):
            v["port"] = {**v["port"], "mr": float(mrel[s.split("-")[0]])}
    # « --seul 10359 » : ne traiter que ces annonces (mise à jour ciblée en journée)
    if "--seul" in sys.argv:
        seuls = set(sys.argv[sys.argv.index("--seul") + 1].split(","))
        a_faire = {s: v for s, v in a_faire.items() if s.split("-")[0] in seuls}
    # Annonces créées par l'outil (SKU LHQ-<set>) mais absentes de ebay/annonces : reprises en main,
    # sinon elles passent pour « faites à la main » et gardent leurs anciens prix et quantités
    deja = manuelles(faites)
    for s in [s for s in a_faire if s.split("-")[0] in deja and not (faites.get(s) or {}).get("listing")]:
        try:
            ex = (appel("GET", f"/sell/inventory/v1/offer?sku=LHQ-{s}&marketplace_id={MARCHE}", ok_404=True) or {}).get("offers") or []
        except Erreur as e:
            JOURNAL.append(f"{s} : offre LHQ-{s} illisible ({e})")
            continue
        lid = str(((ex[0].get("listing") or {}).get("listingId")) or "") if ex else ""
        if lid and lid in {a["id"] for a in deja[s.split("-")[0]]} and ex[0].get("status") != "PUBLISHED":
            # Annonce en ligne mais offre détachée : prix et quantité corrigés par l'API Trading
            v = a_faire[s]
            try:
                if not essai:
                    reviser(lid, v["prix"], v["qte"])
                faites[s] = {"sku": f"LHQ-{s}", "offre": ex[0]["offerId"], "listing": lid, "trading": True, "prix": v["prix"],
                             "qte": v["qte"], "port": v["port"], "img": len(v["images"]), "desc": empreinte(v),
                             "plancher": v.get("plancher"), "le": dt.datetime.now().isoformat(timespec="minutes")}
                deja[s.split("-")[0]] = [a for a in deja[s.split("-")[0]] if a["id"] != lid]
                JOURNAL.append(f"{s} : annonce reprise, {v['prix']:.0f} € × {v['qte']} ({lid})")
            except Erreur as e:
                JOURNAL.append(f"{s} : correction {lid} refusée ({e})")
                if "terminée" in str(e):   # ancienne annonce terminée (renvoyée à tort comme active) : on en refait une
                    deja[s.split("-")[0]] = [a for a in deja[s.split("-")[0]] if a["id"] != lid]
        elif not (lid and ex[0].get("status") == "PUBLISHED" and lid in {a["id"] for a in deja[s.split("-")[0]]}):
            JOURNAL.append(f"{s} : pas reprise ({len(ex)} offre, {ex[0].get('status') if ex else '-'}, annonce {lid or '-'})")
        else:
            faites[s] = {"sku": f"LHQ-{s}", "offre": ex[0]["offerId"], "listing": lid, "repris": dt.date.today().isoformat()}
            deja[s.split("-")[0]] = [a for a in deja[s.split("-")[0]] if a["id"] != lid]
            JOURNAL.append(f"{s} : annonce de l'outil reprise ({lid})")
    # Annonces en ligne dont le prix ou le port a changé : mises à jour ; nouvelles : PAR_JOUR au plus
    # (rythme choisi, et 150 annonces gratuites par mois sur eBay.fr)
    maj = {s: v for s, v in a_faire.items() if (faites.get(s) or {}).get("listing")
           and (faites[s].get("prix") != v["prix"] or faites[s].get("port") != v["port"]
                or faites[s].get("qte") != v["qte"] or faites[s].get("img", 1) != len(v["images"])
                or faites[s].get("desc", "?") != empreinte(v) or faites[s].get("plancher") != v.get("plancher"))}
    en_ligne = sum(1 for v in faites.values() if v.get("listing") and not v.get("retire"))   # les retirées ne comptent plus
    # Sets déjà en vente sur le compte par une annonce faite à la main : pas de seconde annonce
    for s in [s for s in a_faire if deja.get(s.split("-")[0]) and not (faites.get(s) or {}).get("listing")]:
        JOURNAL.append(f"{s} : déjà en vente à la main sur eBay, pas de nouvelle annonce")
        del a_faire[s]
    # Rythme réglable sans code : « par_jour » dans ebay/reglages (sinon EBAY_PAR_JOUR, 5 par défaut)
    # par_jour 0 = pause des nouvelles annonces (quota gratuit épuisé) ; les mises à jour continuent
    pj = (base.doc("ebay/reglages") or {}).get("par_jour")
    par_jour = int(PAR_JOUR if pj is None else pj)
    # Quota eBay : 150 annonces DÉPOSÉES par mois (remis à zéro le 1er) ; une vente ou un retrait ne rend pas de place
    mois = jour_paris()[:7]   # eBay remet le compteur à zéro le 1er, heure de Paris
    deposees = sum(1 for v in faites.values() if str(v.get("cree_le", "")).startswith(mois))
    reste_mois = int((base.doc("ebay/reglages") or {}).get("max_mois") or MAX_EN_LIGNE) - deposees
    # Dans l'ordre choisi (figurines d'abord) : la base ne garde pas l'ordre des clés
    neuves = [s for s in sorted(a_faire, key=lambda s: a_faire[s].get("ordre", 1000)) if not (faites.get(s) or {}).get("listing")][:max(0, min(par_jour, reste_mois))]
    a_faire = {s: a_faire[s] for s in list(maj) + neuves}
    if not a_faire:
        base.doc_ecrire("ebay/annonces", faites)
        base.doc_ecrire("journal/ebay", {"le": dt.datetime.now().isoformat(timespec="minutes"), "lignes": JOURNAL})
        print(f"rien à publier, {retirees} annonces retirées")
        return
    try:
        pol = politiques()
        lieu()
    except Erreur as e:
        JOURNAL.append(f"préparation : {e}")
        base.doc_ecrire("journal/ebay", {"le": dt.datetime.now().isoformat(timespec="minutes"), "lignes": JOURNAL})
        sys.exit("préparation du compte eBay impossible (détail dans la base)")
    ok = err = 0
    for s, v in a_faire.items():
        try:
            if (faites.get(s) or {}).get("trading"):
                if not essai:
                    reviser(faites[s]["listing"], v["prix"], v["qte"])
                faites[s].update(prix=v["prix"], qte=v["qte"], port=v["port"], img=len(v["images"]), desc=empreinte(v),
                                 plancher=v.get("plancher"), le=dt.datetime.now().isoformat(timespec="minutes"))
            else:
                faites[s] = publier(s, v, pol, essai, faites.get(s))
            ok += 1
        except Erreur as e:
            err += 1
            JOURNAL.append(f"{s} : {e}")
    base.doc_ecrire("ebay/annonces", faites)
    base.doc_ecrire("journal/ebay", {"le": dt.datetime.now().isoformat(timespec="minutes"), "lignes": JOURNAL})
    faits = [s for s in relance if (faites.get(s) or {}).get("listing")]
    if faits and not essai:   # relance faite : retirée de la liste
        reg = base.doc("ebay/reglages") or {}
        reg["relancer"] = [s for s in reg.get("relancer", []) if s not in faits]
        base.doc_ecrire("ebay/reglages", reg)
    print(f"{retirees} retirées, {ok} annonces traitées ({len(maj)} mises à jour, {len(neuves)} nouvelles{', essai' if essai else ''}), {err} erreurs")
    if err and not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
