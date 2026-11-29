# 9.4 Fail-closed: test- en impactrapport

Stand op 29-11-2026. Er staat nergens een geheim of identificatienummer in.

## 1. Migratietest na PR #40 (gemeten)

Er is na PR #40 geen nieuwe run van "Stand verhuizen". De laatste run is 45923954455 (27-11, 01:41 UTC). Die zei:

- token geldig: HTTP 200;
- repo zichtbaar en privé: HTTP 200;
- git `ls-remote`: `Repository not found`.

Zo reageert GitHub als een fine-grained token Metadata heeft, maar geen Contents. Dat is nog niet bevestigd, want de Contents-API-check uit PR #40 heeft nog niet gedraaid. Pas de volgende controle-run geeft het bewijs (`contents_api: geweigerd` of `ok`).

## 2. Wat deze PR doet

Er zijn twee soorten stop:

| | Handmatige noodstop (KILL) | Technische veiligheidspauze |
|---|---|---|
| Wie zet hem | Phil: `/noodstop` of de werkflow Noodstop | Het systeem, als de noodstop-status niet vast te stellen is |
| Opheffen | Alleen Phil: `/hervat` of werkflow + `HERVAT` | Vanzelf, zodra de status weer vast te stellen is |
| Effect | Geen orders, ook geen verkoop | Geen orders, ook geen verkoop |
| Posities | Blijven staan | Blijven staan |
| Afdelingspauzes | Ongemoeid | Ongemoeid |
| Logboek | `noodstop-log.jsonl` + git | `logs/veiligheid.jsonl` + de risicocheck in het journaal |
| Command Center | "Noodstop (handmatig)" | "Veiligheidspauze (technisch)" en de laatste reden |

**Hoe het werkt** (alleen als de repository-variabele `FAIL_CLOSED` op `aan` staat):

1. Vóór **elke** order draait de risicocheck `kill-probe.sh`. Die haalt de actuele stand op en zet een eventuele KILL lokaal neer.
2. Mislukt dat binnen 15 s, of is de laatste bevestiging ouder dan 30 s, dan geldt een technische veiligheidspauze. De risicocheck `veiligheidspauze` faalt en de order gaat niet door.
3. De probe haalt een KILL **nooit** weg. Een handmatige noodstop heft zichzelf dus nooit op, ook niet als hij op de opslag al hervat is: dat telt pas bij de volgende ronde.
4. Gelijktijdige probes (de wachter en de risicocheck) wachten op elkaar via `flock`.

**Zonder `FAIL_CLOSED=aan`** verandert er niets aan het handelsgedrag. Alleen de dashboardregel en het logboek zijn nieuw. Backtests en de holdout hebben geen `base_dir`, dus de check doet daar nooit iets.

## 3. Tests (209 geslaagd, waarvan 9 nieuw in `tests/test_failclosed.py`)

De tests gebruiken de echte `kill-probe.sh`, de echte werkflow-stappen en de echte orderketen (afdeling → risico → broker) tegen echte git-repo's.

| Test | Uitkomst |
|---|---|
| Standaard uit | Geen nieuwe check; backtest/holdout nooit geraakt |
| Netwerk in orde | Order gaat door de check; status bevestigd |
| Netwerkuitval | Order geweigerd (`veiligheidspauze`), niets gekocht of verkocht, geen KILL gezet, logregel en dashboardstatus aanwezig |
| Herstel | Netwerk terug: pauze weg zonder handeling |
| Verouderde of ontbrekende bevestiging | Technische pauze |
| Hangende probe | Technische pauze na de time-out |
| GitHub-noodstop midden in de ronde | De **volgende order** is al geweigerd (`noodstop`), niet pas de volgende ronde |
| Handmatige noodstop opheffen | Na hervatten op de opslag blijft KILL in de lopende ronde staan |
| Telegram `/noodstop` en `/hervat` | Order geweigerd, daarna weer vrij |
| 6 gelijktijdige probes | Alle 6 geslaagd |

## 4. Centrale vergrendeling: onderzoek

**Het resterende race-venster** is de tijd tussen de probe en het uitvoeren van de order. Bij paper trading is dat dezelfde Python-aanroep (`submit`: risicocheck → broker), dus milliseconden. Een noodstop die in díe milliseconden binnenkomt, telt vanaf de volgende order. Met de wachter van 9.3 was het venster ± 5 s, en zonder wachter de hele ronde.

| Optie | Sluit de race | Kosten / nadeel | Advies |
|---|---|---|---|
| A. Probe per order (deze PR) | Tot op milliseconden | Per order ± 0,5–1 s extra | **Doen** |
| B. GitHub-concurrency gedeeld met de noodstop | Ja | Een wachtende noodstop kan geannuleerd worden (zie 9.3). Onveilig | Niet doen |
| C. Commit-poort: een ronde telt pas als de push lukt én er sinds de start geen KILL kwam. Anders worden de trades van die ronde verworpen | Volledig | Verworpen paper-trades verdwijnen uit de geschiedenis. Ingrijpend | Pas bij echt geld heroverwegen |
| D. Externe lock-dienst (bijv. Cloudflare Durable Object of Redis) | Volledig | Nieuw account, extra storingsbron | Niet nodig voor paper |

**Conclusie.** Optie A haalt de race praktisch weg zonder nieuwe dienst. Volledig sluiten kan alleen met C of D, en dat heeft pas zin bij echt geld.

## 5. Impact als je `FAIL_CLOSED=aan` zet

- **Rondes duren langer.** Per order ± 0,5–1 s extra (één git-fetch). Bij 0–5 orders per ronde is dat verwaarloosbaar.
- **Minder handel bij storing.** Als GitHub of de opslag hapert, worden in die ronde géén orders geplaatst. Er wordt dan ook niet verkocht op een stop-signaal. Dat is de bewuste keuze van fail-closed: niets doen is veiliger dan blind doen.
- **Geen effect op** strategieën, risicolimieten, holdout, bestaande posities en afdelingspauzes.
- **Terugdraaien:** de variabele leegmaken. Dan geldt direct weer het gedrag van vóór deze PR.

**Activeren** (pas na jouw akkoord): ga naar Settings → Secrets and variables → Actions → Variables → New repository variable. Name: `FAIL_CLOSED`, value: `aan`.
