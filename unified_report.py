#!/usr/bin/env python3
"""One human-readable Markdown report per CI attempt. No external code execution."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
from urllib.parse import quote
from publish_report import read_report, SHA
from report_markdown import plain, read_log, findings, location, TRACE, COMPILER, CMAKE, ERROR, REPO, diagnostic_match, runtime_frontier
from audit_context import ANCHORS

MARK = {"PASS":"🟢 PASS", "FAIL":"🔴 FAIL", "TIMEOUT":"🔴 TIMEOUT", "BLOCKED":"🟠 BLOQUÉ", "NOT_TESTED":"⚪ NON TESTÉ"}
LABEL = {"host":"Sources, loaders, mémoire et GPU", "radv":"RADV PS5 — sources et composants", "guest":"Jeux NS1 / NS2 — préparation"}
ACTIONS = {
    "host-runtime-link": ("Compilation du runtime Linux", "Corriger les premières erreurs C++ du propriétaire effectivement compilé ; ne pas assimiler un échec Linux à un crash PS5."),
    "boot-kprocess-metadata": ("Intégration NPDM / KProcess", "Distinguer erreur de préparation du témoin et échec comportemental ; examiner la première étape non validée."),
    "boot-dynarmic-public-nso": ("Exécution AArch64 sur JIT hôte", "Vérifier le graphe C++ et les ABI Xbyak/Dynarmic sélectionnés avant toute conclusion sur le runtime PS5."),
    "nso-zbic-owner": ("Parité historique NSO/ZBIC", "Comparer la différence avec le générateur historique, puis tester le décodage et les limites. Un échec de parité ne démontre pas à lui seul un bug de décompression."),
    "ns2-qmd-deferred-fence": ("Contrat du traitement d'exception", "Comparer l'assertion du test avec les callbacks actuels, vérifier la propagation des fautes et conserver les cas négatifs."),
    "ns2-qmd-vulkan-compute": ("Contrat de retirement Vulkan", "Vérifier QueueNativeSemaphoreRelease et SignalNativeFence ; adapter le témoin au propriétaire actuel sans accepter une soumission non terminée."),
    "ns2-ampere-vulkan-semaphore": ("ABI du témoin Ampere", "Comparer les déclarations du témoin généré avec Puller, DmaPusher et les registres de processus réels ; ne pas assimiler un échec de compilation du témoin à un crash GPU."),
    "ns2-kprocess-owner": ("Provenance du propriétaire KProcess", "Comparer le blob courant au reçu historique et auditer le changement de sélection NS2. Ne pas assouplir les SHA sans revue."),
}

def exact_diagnostics(paths, runtime_link=False):
    """Keep distinct linker errors beyond the ordinary five-line summary."""
    exact, linker = [], []
    for path in paths:
        for line in read_log(path).splitlines():
            if not diagnostic_match(line, re.compile(r"AssertionError|(?:fatal )?error:|CMake Error|undefined reference|RuntimeError:|ValueError:|No space left|\bTIMEOUT\b|timed out after|<Critical>", re.I)):
                continue
            clean = line.strip()[:500]
            if clean and clean not in exact and len(exact) < 5:
                exact.append(clean)
            if runtime_link and re.search(r"undefined symbol:|undefined reference|too many errors emitted", line, re.I):
                if clean not in linker:
                    linker.append(clean)
    if runtime_link and linker:
        return linker[:100] + (["[Additional linker diagnostics in the CI artifact]"] if len(linker) > 100 else [])
    return exact

SYNCPT_TARGET = re.compile(
    r"\bEDEN_HOST_NS2_SYNCPT_TARGET sample=(\d+) id=(\d+) target=(\d+) increment=(\d+) completion=(\d+) entries=(\d+)\s*$")
SYNCPT_QUERY = re.compile(
    r"\bEDEN_HOST_NS2_SYNCPT_QUERY sample=(\d+) id=(\d+) guest=(\d+) retired=(\d+)\s*$")


def syncpoint_evidence(paths):
    """Retain first/last observed reservation and query per syncpoint, not a verdict."""
    groups = {}
    seen = set()
    for path in paths:
        for line in read_log(path).splitlines():
            for kind, pattern in (("TARGET", SYNCPT_TARGET), ("QUERY", SYNCPT_QUERY)):
                match = pattern.search(line)
                if not match:
                    continue
                row = match.group(0).strip()
                if row in seen:
                    break
                seen.add(row)
                key = (int(match.group(2)), kind)
                groups.setdefault(key, []).append(row)
                break
    output = []
    for key in sorted(groups)[:24]:
        rows = groups[key]
        output.append(rows[0])
        if len(rows) > 1:
            output.append(rows[-1])
    if len(groups) > 24:
        output.append("[Additional syncpoint IDs in CI artifact]")
    return output


def load(root, name, kind):
    try:
        return read_report(root/name,kind)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"source_pair":None,"cases":[],"status":"BLOCKED","error":str(exc)[:500]}

def load_context(path):
    try:
        if path.is_symlink() or path.stat().st_size>500_000:
            return {}
        raw=json.loads(path.read_text())
        return raw if isinstance(raw,dict) else {}
    except (OSError,ValueError):
        return {}

def source_links(case, report, ctx):
    allow={(o,p) for o,p,_ in ANCHORS.get(case,[])}
    pair=report.get("source_pair") or {}
    rows=ctx.get(case,[])
    if not isinstance(rows,list):
        return
    for x in rows[:15]:
        if not isinstance(x,dict) or (x.get("owner"),x.get("path")) not in allow:
            continue
        owner=x["owner"]
        sha=pair.get(owner)
        repo=os.environ.get("REPORT_ENGINE_REPO" if owner=="engine" else "REPORT_VENDOR_REPO","")
        n=x.get("line")
        if not SHA.fullmatch(str(sha)) or not REPO.fullmatch(repo) or type(n)!=int or not 1<=n<=1000000:
            continue
        yield f"[{plain(x['path'])}:{n}](https://github.com/{repo}/blob/{sha}/{quote(x['path'],safe='/')}#L{n})",str(x.get("code",""))[:3000]

def block(s):
    # Indented code prevents log content from introducing Markdown or HTML.
    return ["    "+l[:1000] for l in s.splitlines()]+[""]

def diagnostic_cases(report, kind, game_ids):
    # Corpus failures must be diagnosed, not hidden behind the inventory table.
    # Ordinary observation deadlines marked BLOCKED stay in the corpus summary.
    return [c for c in report["cases"]
            if c["status"] in ("FAIL", "TIMEOUT", "BLOCKED")
            and not (kind == "guest" and c["id"] in game_ids and c["status"] == "BLOCKED")]

def focused_guest_ids(root, runnable, scope="ns2-graphics"):
    """Match the EXACT game selection made by guest.py on this run."""
    from game_pool import select_scope_games
    games = select_scope_games(root, runnable, scope=scope,
                               rotation=int(os.environ.get("GITHUB_RUN_NUMBER", "0")))
    # All selected games use their own Vulkan case; no fixed 2048 receipt.
    selected = {"host-runtime-link", "host-runtime-ipc-fixture"}
    selected.update(game["id"] + "-input" for game in games)
    selected.update(game["id"] for game in games)
    return selected


def complete_inventory(report, expected, selected=None):
    expected=set(expected)
    selected=expected if selected is None else set(selected)
    if not selected <= expected:
        raise ValueError("invalid focused inventory")
    seen={c["id"] for c in report["cases"]}
    missing=sorted(selected-seen)
    # A focused run may execute additional genuine host checks. Those are
    # valid evidence, not unexpected receipts; only IDs absent from the
    # complete manifest are invalid.
    unexpected=sorted(seen-expected)
    for ident in sorted(expected-seen):
        report["cases"].append({"id":ident,"status":"NOT_TESTED",
                                "reason":("Contrôle prévu mais reçu absent." if ident in selected
                                          else "Hors périmètre de la passe graphique ciblée.")})
    if missing or unexpected:
        report.setdefault("errors",[]).append(
            f"Inventaire incomplet : {len(missing)} reçu(s) manquant(s), {len(unexpected)} inattendu(s).")
        if report["status"]=="PASS":
            report["status"]="BLOCKED"
    return report

def suite_status(report, kind, selected=None):
    """Distinguish a completed targeted suite from out-of-scope NOT_TESTED.

    The full suite still requires ALL expected receipts. In a targeted run,
    only explicitly selected requirements may contribute to a targeted PASS;
    any real failure or inventory error remains blocking.
    """
    cases = report.get("cases", [])
    if any(c.get("status") in ("FAIL", "TIMEOUT") for c in cases):
        return "FAIL"
    if report.get("errors"):
        return "BLOCKED"
    if selected is not None and len(selected) == 0:
        # complete_inventory adds the out-of-scope RADV expected IDs as
        # NOT_TESTED. They are not missing mandatory targeted receipts.
        return ("NOT_TESTED" if all(c.get("status") == "NOT_TESTED" for c in cases)
                else "BLOCKED")
    if report.get("status") != "PASS":
        return "BLOCKED"
    expected = set(selected) if selected is not None else {c["id"] for c in cases}
    observed = {c["id"]: c.get("status") for c in cases}
    if not expected or any(observed.get(key) != "PASS" for key in expected):
        return "BLOCKED"
    if selected is None and any(c.get("status") != "PASS" for c in cases):
        return "BLOCKED"
    return "PASS"

def jit_witness_status(log, label, receipt):
    # The aggregate case may fail after one successful independent witness.
    # A missing receipt is never promoted from the aggregate case status.
    lines=log.splitlines()
    started=[i for i,line in enumerate(lines) if line=="INTEGRATION WITNESS: "+label]
    passed=[i for i,line in enumerate(lines) if line=="INTEGRATION WITNESS PASS: "+label]
    failed=[i for i,line in enumerate(lines) if line.startswith("INTEGRATION WITNESS FAIL: "+label+" ")]
    if failed:
        return "FAIL"
    if len(started)==len(passed)==1 and started[0]<passed[0]:
        if any(line.startswith(receipt) for line in lines[started[0]+1:passed[0]]):
            return "PASS"
    return "NOT_TESTED"

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--incoming",type=Path,required=True)
    p.add_argument("--job-result",required=True)
    p.add_argument("--scope", choices=("full", "ns2-graphics", "ns2-vi2", "ns1-gdx", "ns1-graphics", "ns1-after-splash", "ns2-after-splash", "ns1-late-title", "ns1-pixelwheels", "p0-regression"), default="full")
    a=p.parse_args()
    focused=a.scope!="full"
    run,attempt,sha=(os.environ[k] for k in ("GITHUB_RUN_ID","GITHUB_RUN_ATTEMPT","GITHUB_SHA"))
    repo=os.environ["GITHUB_REPOSITORY"]
    if not run.isdigit() or not attempt.isdigit() or not SHA.fullmatch(sha) or not REPO.fullmatch(repo):
        raise SystemExit("invalid CI identity")
    root=a.incoming
    suites={k:load(root,n,k) for k,n in (("host","host/report.json"),("radv","radv/radv-report.json"),("guest","guest/guest-report.json"))}
    manifest=json.loads(Path(__file__).with_name("cases.json").read_text())
    games=json.loads(Path(__file__).with_name("games.json").read_text())
    from radv import CHECKS
    expected={"host":[c["id"] for c in manifest],
              "radv":[c[0] for c in CHECKS],
              "guest":["host-runtime-link","host-runtime-ipc-fixture","host-runtime-ns2-exefs"]+[ident for game in games for ident in (game["id"],game["id"]+"-input")]}
    selected = {
        "host": {"boot-canonical-host-configure", "ns2-ampere-vulkan-semaphore",
                 "ns2-gpfifo-coherent-resume", "gpu-vulkan-present-handoff", "ns2-vi2-present-order"},
        "guest": focused_guest_ids(Path(__file__).resolve().parent, games, scope=a.scope),
        "radv": set(),
    } if focused else expected
    if focused:
        suites["radv"]={"source_pair":None,"cases":[],"status":"BLOCKED"}
    for k,s in suites.items():
        complete_inventory(s,expected[k],selected[k])
        s["status"]=suite_status(s,k,selected[k] if focused else None)
    pairs=[s["source_pair"] for s in suites.values() if s.get("source_pair")]
    same=len(pairs)==(2 if focused else 3) and all(x==pairs[0] for x in pairs)
    ctx=load_context(root/"source-context.json") if same else {}
    required_suites=("host","guest") if focused else ("host","guest","radv")
    overall=("FAIL" if any(s["status"]=="FAIL" for s in suites.values())
             else "BLOCKED" if not same or a.job_result!="success" or
                     any(suites[k]["status"]!="PASS" for k in required_suites)
             else "PASS")
    out=["# Encore TestBench — Rapport automatique", "",
         f"## {MARK[overall]} — Run {run} / tentative {attempt}", "",
         f"Généré automatiquement par [GitHub Actions](https://github.com/{repo}/actions/runs/{run}). Compilation Linux conditionnelle ; aucun build PS5 ni modification des dépôts liés.", "",
         "> [!IMPORTANT]", "> Un test de source ou un témoin compilé ne valide pas l'exécution d'un jeu. Les résultats NS1, NS2 et GPU matériel restent distincts.", "",
         "## 1. Synthèse", "", "| Périmètre | Résultat | Réussis | Échecs | Bloqués / autres |", "|---|---|---:|---:|---:|"]
    if focused:
        out[2] += (" — qualification VI2 NS2 uniquement (sans relecture des crashs NS1)"
                   if a.scope == "ns2-vi2" else
                   " — progression après entrée, trois images sur dix secondes (pas une certification de gameplay)"
                   if a.scope in ("p0-regression", "ns1-pixelwheels") else
                   " — qualification graphique ciblée (rotation NS1/NS2, sans témoins déjà validés)")
        out[8:8] = ["> **PASS ciblé uniquement** : le statut global concerne les contrôles réellement sélectionnés. RADV, PS5 et tout contrôle hors périmètre restent NON TESTÉS ; ce n’est PAS une validation de l’audit intégral."]
    for k,s in suites.items():
        n=Counter(c["status"] for c in s["cases"])
        out.append(f"| {LABEL[k]} | {MARK.get(s['status'],s['status'])} | {n['PASS']}/{len(s['cases'])} | {n['FAIL']+n['TIMEOUT']} | {len(s['cases'])-n['PASS']-n['FAIL']-n['TIMEOUT']} |")
    registered={c["id"]:c for c in manifest}
    out+=["","### Couverture par étape — tests hôtes, pas un démarrage complet","","| Étape | Réussis / prévus | Échecs | Non testés / bloqués |","|---|---:|---:|---:|"]
    states={c["id"]:c["status"] for c in suites["host"]["cases"]}
    for stage in dict.fromkeys(c.get("stage","Autres") for c in manifest):
        ids=[c["id"] for c in manifest if c.get("stage","Autres")==stage]
        counts=Counter(states.get(i,"NOT_TESTED") for i in ids)
        passed=counts["PASS"]
        failed=counts["FAIL"]+counts["TIMEOUT"]
        mark="🔴" if failed else "🟢" if passed==len(ids) else "🟠"
        out.append(f"| {mark} {plain(stage)} | {passed}/{len(ids)} | {failed} | {len(ids)-passed-failed} |")
    out+=["","### Chaîne de démarrage : preuves réelles et limites","","| Jalon | Contrôle associé | Résultat | Ce qui reste non démontré |","|---|---|---|---|"]
    for ident,label,limit in (
        ("boot-kprocess-metadata","NSO/NPDM et mémoire","Le mapping et les allocations sont des témoins hôtes."),
        ("boot-kprocess-joined","Chaîne KProcess + OS Process","Les appels de lancement/thread restent simulés."),
        ("boot-cpu6-behavior","CPU6 / comportement du scheduler","Pas de threads invités PS5 exécutés."),
        ("boot-canonical-host-configure","Configuration du runtime Linux canonique","Configuration CMake uniquement : ni lien complet, ni jeu exécuté.")):
        out.append(f"| {label} | {ident} | {MARK[states.get(ident,'NOT_TESTED')]} | {limit} |")
    jitlog=read_log(root/"host/report-logs/boot-dynarmic-public-nso.log") if same else ""
    if not jitlog and same:
        jitlog=read_log(root/"host/boot-dynarmic-public-nso.log")
    for label,witness,receipt,limit in (
        ("Instructions AArch64 et SVC d'un NSO public","public-nso","NS2 A64 real NSO0 text -> maintained Dynarmic JIT -> HOS SVC callbacks: PASS","Kernel HLE complet et jeu non exécutés."),
        ("Wrappers ABI SVC actifs","public-nso","Active SVC A64 ABI wrappers: PASS;","Noyau HLE complet non exécuté."),
        ("Quatre implémentations SVC actives","public-nso","Active SVC implementations: PASS (OutputDebugString, SleepThread, GetSystemTick, ExitProcess; Break simulated).","Horloge, mémoire, scheduler et sortie adaptés sur hôte ; Break simulé."),
        ("LSE / RETAA / LDAPR et moniteur six cœurs","lse","Actual Dynarmic NS2 LSE/RETA/LDAPR JIT PASS","Exécution hôte ; ordonnanceur natif non testé.")):
        status=jit_witness_status(jitlog,witness,receipt)
        out.append(f"| {label} | boot-dynarmic-public-nso / {witness} | {MARK[status]} | {limit} |")
    runtime_states={c["id"]:c["status"] for c in suites["guest"]["cases"]} if same else {}
    for ident,label,limit in (("host-runtime-link","Lien du véritable eden-headless Linux","Binaire Linux, pas un eboot PS5."),("host-runtime-ipc-fixture","NRO invité : kernel, IPC SM/FS et arrêt","Homebrew de qualification Encore, pas un jeu commercial ni un rendu GPU."),("host-runtime-ns2-exefs","ExeFS public : classification KProcess NS2 et exécution","NPDM de recherche ; pas de firmware, jeu commercial ou rendu GPU.")):
        out.append(f"| {label} | {ident} | {MARK[runtime_states.get(ident,'NOT_TESTED')]} | {limit} |")
    if same:
        aggregate = next((c for c in suites["guest"]["cases"] if c["id"]=="host-runtime-ns2-exefs"), {})
        for name, variant in aggregate.get("variants", {}).items():
            out.append(f"| Variante {plain(name)} | host-runtime-ns2-exefs | {MARK.get(variant.get('status'),'⚪ NON TESTÉ')} | {plain(variant.get('reason') or 'Exécution invitée ; pas de preuve GPU/PS5.')} |")
    for label in ("Première instruction d'un jeu NS1/NS2 réel","Premier IPC réel du jeu","Première soumission GPU du jeu","Première image invitée PS5"):
        out.append(f"| {label} | Aucun runtime compatible | ⚪ NON TESTÉ | Pas de preuve de boot complet. |")
    out+=["","Chaque étape agrège des témoins indépendants ; aucune étape verte ne constitue une preuve de boot intégral.","",
          "## 2. Alertes prioritaires — erreurs, fichiers, lignes",""]
    any_error=False
    for k,s in suites.items():
        bad=diagnostic_cases(s,k,{g["id"] for g in games})
        if not bad and s["status"]!="PASS" and k!="guest" and (not focused or (selected[k] and (s.get("errors") or s.get("error")))):
            bad=[{"id":"preparation-"+k,"status":"BLOCKED","reason":s.get("error","Rapport absent ou préparation interrompue.")}]
        for c in bad:
            any_error=True
            ident=c["id"]
            title,action=ACTIONS.get(ident,("Contrôle non validé","Vérifier la première erreur du journal ; cause racine non établie automatiquement."))
            out += [f"### {MARK[c['status']]} — {plain(ident)}","",f"**Étape :** {plain(registered.get(ident,{}).get('stage',LABEL[k]))}  ",f"**Nature :** {title}  ",f"**Message :** {plain(c.get('reason') or 'Voir le diagnostic ci-dessous.')}",""]
            paths=[root/k/"report-logs"/(ident+".log"),root/k/(ident+".log")]
            # Never mix other cases into this error. Global logs belong only to a suite-level preparation failure.
            if ident.startswith("preparation-"):
                paths=[root/k/"build.log",root/k/"suite.log"]
            pair=s.get("source_pair") or {}
            configure_receipt=f"ENCORE_HOST_CANONICAL_CONFIGURE_PASS engine={pair.get('engine')} vendor={pair.get('vendor')}"
            staged_canonical=(ident=="host-runtime-link" and same and
                              states.get("boot-canonical-host-configure")=="PASS" and
                              any(configure_receipt in read_log(path).splitlines() for path in paths))
            loc,snippets=findings(paths,s,staged_canonical)
            # Scan every diagnostic line, not just the first traceback frame.
            for path in paths:
                for line in read_log(path).splitlines():
                    m=TRACE.search(line) or COMPILER.search(line) or CMAKE.search(line)
                    if m:
                        raw=m.group(1)
                        # This case configures a byte-verified staged copy of
                        # encore-active/eden, so CMake's relative src/ path is
                        # vendor-owned, not a path in the launcher repository.
                        if ident=="boot-canonical-host-configure" and CMAKE.search(line) and raw.startswith("src/"):
                            raw="vendor/encore-active/eden/"+raw
                        link=location(raw,int(m.group(2)),s,staged_canonical)
                        if link not in loc and len(loc)<20:
                            loc.append(link)
            frontier = (c.get("runtime_frontier") or runtime_frontier(paths)) if k == "guest" else {}
            if frontier:
                source = ("flux bruts, avant réduction de l'artefact" if c.get("runtime_frontier")
                          else "extraits conservés, éventuellement tronqués")
                out += ["**Frontière d'exécution — dernière capture, flux séparés :** " + source, ""]
                for key, label in (
                    ("last_pass", "Dernier reçu PASS (stdout)"),
                    ("first_fail", "Premier reçu FAIL (stdout)"),
                    ("last_stage", "Dernier jalon observé (stderr ; début ≠ fin)"),
                    ("first_critical", "Premier Critical conservé (journal invité)"),
                    ("first_error", "Premier Error conservé (peut être récupérable)"),
                    ("first_unmapped_write", "Première écriture non mappée : PC producteur invité"),
                    ("last_ipc_reply", "Dernière réponse IPC NS2 observée"),
                    ("last_syncpoint_target", "Dernière réservation de syncpoint observée"),
                    ("last_syncpoint_query", "Dernière lecture de syncpoint observée"),
                    ("pending_syncpoints", "Syncpoints GPU encore en attente au relevé des threads (à confirmer)"),
                    ("main_wait_stack", "Pile du thread principal invité, au relevé du blocage"),
                    ("last_record", "Dernier événement C++ complet observé (pas nécessairement fautif)"),
                ):
                    if frontier.get(key):
                        out += ["**" + label + " :**", ""] + block(frontier[key])
                if not frontier.get("first_fail") and not frontier.get("first_critical"):
                    out += ["Aucune rupture fatale explicite dans les reçus conservés ; premier contrat fautif NON ÉTABLI.", ""]
                out += ["Les flux et captures ne sont pas fusionnés chronologiquement ; les lignes C++ signalent des observations, pas automatiquement leur cause.", ""]
            exact=exact_diagnostics(paths, runtime_link=(ident=="host-runtime-link"))
            if exact:
                out+=["**Erreur exacte (journal de ce seul contrôle) :**",""]
                out+=block("\n".join(exact))
            out+=["**Localisations signalées par le test :**",""]
            out+=["- "+l for l in loc] if loc else ["Aucune ligne d'erreur fournie par le journal."]
            out+=["","**Extraits du journal :**",""]
            if snippets:
                for snippet in snippets[:6]:
                    out+=block(snippet)
            else:
                out+=["Aucun extrait d'erreur disponible pour ce contrôle.",""]
            if k=="guest" and any(g["id"]==ident and g["generation"]=="NS2" for g in games):
                syncpoints=syncpoint_evidence(paths)
                out+=["**Syncpoints NVDRV/GSV observés (premier et dernier échantillon par ID et type) :**",""]
                if syncpoints:
                    out+=block("\n".join(syncpoints))
                    out+=["Réservations TARGET et lectures QUERY sont des observations indépendantes ; elles ne certifient ni la causalité du blocage ni la fin d'une soumission GPU.",""]
                else:
                    out+=["Aucun marqueur NVDRV/GSV retenu dans ce journal ; cela ne prouve pas l'absence de soumission.",""]
            # Loader navigation anchors are irrelevant once guest dispatch is observed.
            # Do not replace them with guessed GPU owners.
            anchors=[] if frontier.get("last_stage") == "EDEN_BOOT_STAGE stage=guest_run_begin" and ident in {g["id"] for g in games} else list(source_links(ident,s,ctx))
            if anchors:
                out+=["**Code réellement présent au SHA testé — points à examiner (pas une preuve de défaut) :**",""]
                for link,code in anchors[:6]:
                    out += ["- "+link,""]+block(code)
            out+=["**Action proposée :** "+action,""]
        if s.get("error"):
            out+=["**Blocage de suite :** "+plain(s["error"]),""]
        for error in s.get("errors",[]):
            out+=["**Erreur de suite :** "+plain(error),""]
    if not any_error:
        out+=["Aucune erreur enregistrée.",""]
    out+=["## 3. Jeux de référence et exécution réelle","","| Génération | Jeu | Format | Reconnaissance du fichier réel | Exécution |","|---|---|---|---|---|"]
    for game in games:
        c=next((x for x in suites["guest"]["cases"] if x["id"]==game["id"]),None)
        state=MARK.get(c["status"],"⚪ NON TESTÉ") if c else "⚪ NON TESTÉ"
        inp=next((x for x in suites["guest"]["cases"] if x["id"]==game["id"]+"-input"),None)
        checked=MARK[inp["status"]] if inp else "⚪ NON TESTÉ"
        out.append(f"| {plain(game['generation'])} | [{plain(game['name'])}]({game['url']}) | NRO | {checked} | {state} |")
    out+=["","### Runtime Linux — preuves distinctes du corpus",""]
    for c in suites["guest"]["cases"]:
        if c["id"] in ("host-runtime-link","host-runtime-ipc-fixture","host-runtime-ns2-exefs"):
            out.append(f"- **{plain(c['id'])} — {MARK[c['status']]} :** {plain(c.get('reason',''))}")
    for key in ("binary_sha256","compile_commands_sha256","compile_units"):
        if key in suites["guest"]:
            out.append(f"- {plain(key)} : {plain(suites['guest'][key])}")
    out+=["","### Provenance et prérequis du corpus","","Les NRO compilés pour NS2 ne certifient pas seuls la génération KProcess : le loader NRO emploie les métadonnées par défaut. La qualification ExeFS est indépendante et exige la génération réellement reconnue."]
    for game in games:
        if game.get("note"):
            out.append(f"- **{plain(game['name'])} :** {plain(game['note'])}")
        if game.get("reference"):
            out.append("  [Référence historique](https://yuzu-mirror.github.io/entry/yuzu-progress-report-2018-p1/)")
    out+=["","### Preuves de reconnaissance des fichiers",""]
    for c in suites["guest"]["cases"]:
        if c["id"].endswith("-input"):
            out.append(f"- **{plain(c['id'])} — {MARK[c['status']]} :** {plain(c.get('reason',''))}")
    out.append("")
    out+=["","La reconnaissance du fichier réel exécute uniquement le propriétaire IdentifyType extrait des sources Encore, avec un VFS minimal et deux témoins négatifs. Elle ne certifie ni chargement de processus, ni GPU, ni exécution. Les fichiers NRO ne sont jamais publiés.","",
          "## 4. Résultats détaillés","","| Suite | Contrôle | Statut | Niveau de preuve | Durée (s) |","|---|---|---|---|---:|"]
    for k,s in suites.items():
        for c in s["cases"]:
            out.append(f"| {k} | {plain(c['id'])} | {MARK[c['status']]} | {plain(c.get('evidence','préparation'))} | {plain(c.get('seconds','—'))} |")
    out+=["","## 5. Provenance et limites","","| Élément | Valeur |","|---|---|",
          f"| TestBench | {sha} |",f"| Couple de sources identique dans les suites exécutées | {'🟢 OUI' if same else '🔴 NON / inconnu'} |"]
    native=suites["guest"].get("existing_native_run")
    engine_repo=os.environ.get("REPORT_ENGINE_REPO","")
    if native and REPO.fullmatch(engine_repo):
        match=native["engine_sha"]==(suites["guest"].get("source_pair") or {}).get("engine")
        out.append(f"| Dernier build natif vert | [Run {native['run_id']}](https://github.com/{engine_repo}/actions/runs/{native['run_id']}) — {native['engine_sha']} |")
        out.append(f"| Sources auditées = build vert | {'OUI' if match else 'NON — révisions différentes'} |")
    else:
        out.append("| Dernier build natif vert | Non vérifié |")
    for k,s in suites.items():
        for name,value in (s.get("source_pair") or {}).items():
            out.append(f"| {k} / {plain(name)} | {plain(value)} |")
    for name,value in suites["radv"].get("driver_pins",{}).items():
        out.append(f"| RADV / {plain(name)} | {plain(value)} |")
    out += ["| Compilation RADV pendant cet audit | ⚪ NON TESTÉE (interdite par défaut) |","| Exécution GPU PS5 | ⚪ NON TESTÉE |","| Première image GPU | ⚪ NON TESTÉE |","| Exécution NS2 native | ⚪ NON TESTÉE |","",
            "Les rapports détaillés et journaux bruts sont conservés dans l'artefact du run ; seul ce fichier Markdown est publié dans le dépôt.",""]
    target=Path("reports")/f"audit-{run}-{attempt}.md"
    target.parent.mkdir(exist_ok=True)
    target.write_text("\n".join(out)+"\n",encoding="utf-8")
    print(target)

if __name__=="__main__":
    main()
