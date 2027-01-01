# electricity-data-relay

Public electricity signals copied a few times a day into static JSON files, for an electricity-timing app by
Atria.Eponym. Phones download these files from GitHub Pages; they never call the sources themselves, so the sources
receive a handful of calls a day whatever the number of users. **No user data reaches this repository**: it holds
public data and the job that copies it.

Files (`https://atriaeponym.github.io/electricity-data-relay/v1/…`):

| File | Content | Source and licence |
|---|---|---|
| `tempo.json` | Tempo day colours (BLUE / WHITE / RED), current and previous season; a day runs 06:00 → 06:00 Paris | RTE public calendar (services-rte.com); reuse allowed with the source named (RTE terms, art. 9). Fallback: api-couleur-tempo.fr |
| `prices/<zone>.json` | Day-ahead prices, EUR/MWh, 15-minute steps, last 8 days to tomorrow | Bundesnetzagentur \| SMARD.de, CC BY 4.0, via Energy-Charts (Fraunhofer ISE), or read from SMARD.de directly for FR, PL, SE4 and HU when Energy-Charts fails (`via` names the one used). Only zones Energy-Charts serves under CC BY; a zone whose licence changes is emptied automatically |
| `config.json` | Manual switches: a price zone set to `false` is emptied and hidden in the apps | — |

Run: `.github/workflows/relay.yml` (scheduled), or locally `python3 relay.py tempo|prices|config`.
Tests: `python3 -m unittest -v`. Standard library only.

Contact: atria.eponym@gmail.com — Atria.Eponym, independent developer based in France.
