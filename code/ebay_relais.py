"""Relais de la mise en ligne eBay du soir : la tâche planifiée GitHub (20:17 UTC) part en retard
ou pas du tout. À partir de 21:00 UTC, si aucune exécution n'a eu lieu depuis 20:00 UTC aujourd'hui,
on la lance à la main (une seule fois : l'exécution lancée compte ensuite)."""
import datetime as dt
import json
import subprocess

DEPOT = "repos/henrionantony/lego-sourcing/actions/workflows/ebay_annonces.yml"


def relayer() -> str:
    m = dt.datetime.now(dt.timezone.utc)
    if m.hour < 21:
        return ""
    depuis = m.strftime("%Y-%m-%dT19:00:00Z")
    runs = json.loads(subprocess.run(["gh", "api", DEPOT + "/runs?per_page=10"], capture_output=True, text=True, check=True).stdout)["workflow_runs"]
    if any(r["created_at"] >= depuis for r in runs):  # une exécution du soir suffit, même en erreur (sinon relance à chaque passage)
        return ""
    subprocess.run(["gh", "api", "-X", "POST", DEPOT + "/dispatches", "-f", "ref=main"], check=True, capture_output=True)
    return "eBay : tâche du soir non partie, relancée à la main"


if __name__ == "__main__":
    print(relayer() or "eBay : rien à relayer")
