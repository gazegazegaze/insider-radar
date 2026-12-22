# Insider-Radar

Beobachtet öffentliche Pflichtmeldungen und meldet auffällige Käufe:

- **Form-4-Radar (SEC EDGAR):** nur echte Börsenkäufe (Transaktionscode **P**) ab 250.000 $.
  Zuteilungen (A), Optionsausübungen (M), Schenkungen (G) und Verkäufe fallen weg.
- **Kongress-Radar:** Periodic Transaction Reports von House Clerk und Senate eFD (STOCK Act),
  abgeglichen mit den Ausschüssen der Abgeordneten.
- **Score 0–100** je Signal, **Sofort-Push per ntfy** ab Score 75, **Tagesbrief per E-Mail** ab Score 50.
- **Paper-Trading-Log:** Jedes Signal wird zum Schlusskurs des ersten Handelstags *nach* dem Signal
  „gekauft“ und nach 5/20/60 Handelstagen gegen SPY bewertet. So siehst du mit eigenen Daten,
  ob das System etwas taugt, bevor echtes Geld fließt.
- **Dashboard** (`index.html`) mit Signalen, Filtern und Paper-Trading-Kennzahlen.

Kosten: 0 €. Läuft auf GitHub Actions, kein eigener Server nötig.

> Keine Anlageberatung. Kongress-Trades werden bis zu 45 Tage nach dem Trade gemeldet;
> Insider-Käufe binnen zwei Geschäftstagen.

---

## Einrichtung (ca. 15 Minuten)

### 1. Repository anlegen
Neues GitHub-Repository erstellen (privat oder öffentlich) und den Inhalt dieses Ordners hochladen.

*Privat oder öffentlich?* Öffentliche Repos haben unbegrenzte Actions-Minuten. Private Repos haben
2.000 Minuten/Monat gratis; der Abruf alle 20 Minuten (nur werktags zu EDGAR-Zeiten) braucht
grob 1.100–1.500 Minuten. Wird es knapp, in `.github/workflows/poll.yml` `*/20` auf `*/30` ändern.
Geheimnisse (E-Mail-Passwort, ntfy-Thema) liegen in beiden Fällen sicher in den Secrets.

### 2. ntfy aufs Handy
1. App **ntfy** installieren (Android/iOS).
2. Ein Thema mit **langem Zufallsnamen** abonnieren, z. B. `radar-7f3k9q2m8x`.
   Auf ntfy.sh kann jeder mitlesen, der den Namen kennt – daher nichts Erratbares wählen.

### 3. E-Mail für den Tagesbrief
Bei Gmail ein **App-Passwort** anlegen (Google-Konto → Sicherheit → App-Passwörter).
Andere Anbieter funktionieren ebenso (Apprise unterstützt SMTP allgemein).

### 4. Secrets setzen
Im Repo: *Settings → Secrets and variables → Actions → New repository secret*

| Name | Beispiel |
|---|---|
| `SEC_USER_AGENT` | `Insider-Radar deine.mail@example.de` (SEC verlangt eine Kontaktadresse) |
| `APPRISE_PUSH_URLS` | `ntfys://ntfy.sh/radar-7f3k9q2m8x` |
| `APPRISE_DIGEST_URLS` | `mailtos://deinname:APP-PASSWORT@gmail.com?to=deine.mail@example.de` |

Mehrere Ziele kommagetrennt. Andere Kanäle (Telegram, Discord, Pushover, Signal …) gehen ebenfalls,
siehe https://github.com/caronc/apprise/wiki.

### 5. Insider-Historie laden (einmalig, wichtig)
*Actions → „Insider-Historie laden (einmalig)“ → Run workflow.* Dauert etwa 10–30 Minuten.

Ohne diese Historie kann das System Routine-Käufer nicht von „opportunistischen“ Käufern
unterscheiden; viele Signale stehen dann auf „Routine-Status unbekannt“ und erreichen seltener
die Push-Schwelle.

### 6. Testen
*Actions → „Abruf (alle 20 Min.)“ → Run workflow.* Danach existiert ein Branch **`data`** mit
`radar.db` und `index.html`. Ab jetzt läuft alles automatisch:

- **Abruf:** werktags alle 20 Minuten zu EDGAR-Annahmezeiten
- **Tagesbrief + Paper-Trading:** Di–Sa um 06:37 Uhr MEZ (07:37 Uhr MESZ)

Eine Testnachricht an alle Kanäle: lokal `python -m radar test-alert` (mit gesetzten
Umgebungsvariablen) – oder einfach auf den ersten echten Push warten.

### 7. Dashboard als Webseite (optional)
Das Dashboard landet im Branch **`site`** – aber nur, wenn sich sein Inhalt geändert hat
(neue Signale oder neue Paper-Trading-Werte). So bleibt man unter Build-Limits.

- **Cloudflare Pages** (auch für private Repos, kostenlos): *Workers & Pages → Create → Pages →
  Connect to Git* → dieses Repo wählen. Production branch: `site`, Framework: None,
  Build command: leer, Build output directory: `/`. Die Seite ist dann unter
  `https://<projektname>.pages.dev` erreichbar – für jeden, der den Link kennt.
  Wer das nicht will, schützt sie mit **Cloudflare Access** (Zero Trust, gratis bis 50 Nutzer):
  Login dann per Einmal-Code an deine E-Mail.
- **GitHub Pages:** *Settings → Pages → Source: GitHub Actions*, dann unter *Variables* `PAGES=true`
  anlegen. Bei privaten Repos nur mit kostenpflichtigem GitHub-Plan.

Benachrichtigungen sind optional: Ohne `APPRISE_PUSH_URLS`/`APPRISE_DIGEST_URLS` verschickt der
Radar nichts; die Signale stehen dann nur im Dashboard.

---

## So entsteht der Score

| Baustein | Punkte | Grundlage |
|---|---|---|
| **Insider (Form 4)** | | |
| Kaufsumme 100 Tsd. / 250 Tsd. / 500 Tsd. / 1 Mio. / 5 Mio. $ | 8 / 15 / 20 / 25 / 30 | Heuristik |
| Opportunistisch / keine Handelshistorie / Routinekäufer | +20 / +8 / −20 | Cohen, Malloy & Pomorski (Journal of Finance 2012) |
| Officer oder Direktor | +5 | Heuristik |
| Position um ≥ 20 % / ≥ 50 % aufgestockt | +10 / +15 | Heuristik |
| Cluster: 2 / 3+ Insider derselben Firma binnen 14 Tagen | +15 / +25 | Heuristik |
| Auch Kongress-Kauf binnen 30 Tagen | +10 | Heuristik |
| Vorab geplanter 10b5-1-Kauf | −30 | Heuristik |
| Form 4 mehr als 7 Tage nach dem Kauf gemeldet | −20 | Heuristik (Frist: 2 Geschäftstage) |
| **Kongress** | | |
| Untergrenze 15 Tsd. / 50 Tsd. / 100 Tsd. / 250 Tsd. / 1 Mio. $ | 10 / 15 / 20 / 25 / 30 | Heuristik |
| Ausschuss beaufsichtigt die Branche der Aktie | +25 | Heuristik |
| Vorsitz/Ranking Member in diesem Ausschuss | +10 | Heuristik |
| Führungsrolle im Kongress | +15 | VoxEU/CEPR-Analyse 1995–2021 |
| 2 / 3+ Abgeordnete kaufen binnen 30 Tagen | +10 / +20 | Heuristik |
| Auch Insider-Kauf (Form 4) binnen 30 Tagen | +20 | Heuristik |
| Gemeldet ≤ 10 Tage nach Trade / > 45 Tage | +10 / −5 | Heuristik |

„Routine“ heißt nach Cohen/Malloy/Pomorski: Der Insider hat in den drei Vorjahren jeweils im
selben Kalendermonat gehandelt. In der Studie hatten nur die übrigen, opportunistischen Trades
Vorhersagekraft. Die heuristischen Gewichte sind Startwerte – das Paper-Trading-Log zeigt nach
einigen Monaten, welche Score-Bänder tatsächlich besser als SPY abschneiden. Anpassen in
`radar/scoring.py`, Schwellen in `config.yaml`.

---

## Vollständigkeit

Der Tageslauf vergleicht die gesehenen Form-4-Meldungen mit dem SEC-Tagesverzeichnis der letzten 10 Tage und
holt Fehlendes nach. Solche Signale sind im Dashboard als „nachgeholt“ markiert und lösen weder Push noch
Paper-Trading noch Planspiel aus. Gezählt werden nur Käufe von Stammaktien.

## Grenzen – bitte lesen

- **Kongressdaten sind alt**, wenn sie erscheinen (bis 45 Tage). Schneller Abruf ändert daran nichts.
- **Eingescannte Papiermeldungen** (House-DocIDs meist mit 8…, Senate „paper“) sind Bilder ohne Text.
  Sie erscheinen im Tagesbrief nur als Link.
- **House-PDFs** werden per Textmuster gelesen. Ungewöhnliche Layouts können einzelne Zeilen
  verfehlen; im Zweifel gilt immer die verlinkte Originalmeldung.
- **Senate eFD** hat keine offizielle API; ändert der Senat die Seite, schlägt nur dieser Teil fehl
  (der Rest läuft weiter, der Fehler steht im Actions-Log).
- **Kurse** kommen von inoffiziellen Gratisquellen (Yahoo, ersatzweise Stooq).
- **Branchen-Ausschuss-Zuordnung** (`radar/reference.py`) ist eine Näherung über SIC-Codes.
- Nicht live gegen die Behördenseiten getestet (siehe unten): Der erste Lauf auf GitHub ist der
  eigentliche Praxistest. Schau dir danach das Actions-Log an.

## Lokal ausführen

```bash
pip install -r requirements.txt pytest
python -m pytest -q                 # Tests mit nachgebauten Meldungen
export SEC_USER_AGENT="Insider-Radar deine.mail@example.de"
python -m radar poll                # Abruf; Dashboard landet in site/index.html
python -m radar daily               # Paper-Trading + Tagesbrief
python -m radar backfill --years 3  # Insider-Historie
```

## Aufbau

```
radar/sources/sec_form4.py   EDGAR-Atom-Feed + Form-4-XML
radar/sources/house.py       House-Index (ZIP/XML) + PTR-PDFs
radar/sources/senate.py      Senate eFD (Suche + PTR-HTML)
radar/reference.py           Abgeordnete/Ausschüsse, Ticker -> SIC -> Branche
radar/scoring.py             Score + Routine-Erkennung
radar/pipeline.py            Abruf, Speichern, Signale
radar/paper.py               Paper-Trading und Kennzahlen
radar/notify.py              ntfy-Push und E-Mail-Brief (Apprise)
radar/dashboard.py           statisches Dashboard
radar/backfill.py            Insider-Historie aus SEC-Quartalsdatensätzen
scripts/state.sh             Zustand im Branch "data" (ein Commit, Historie wächst nicht)
```
