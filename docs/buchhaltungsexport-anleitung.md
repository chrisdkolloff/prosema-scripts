# Buchhaltungsexport – Anleitung & FAQ

*Stand: Dezember 2026. Für die Schulungs-Website / interne Hilfe.*

Der Buchhaltungsexport holt Buchungen aus weclapp für einen Datumsbereich und erzeugt eine CSV im Rombro-Format für die Treuhand. Es wird nichts in weclapp geändert — nur gelesen und lokal als Datei abgelegt.

Adresse: [https://tools.prosema.ch/buchhaltung-export](https://tools.prosema.ch/buchhaltung-export)

Unter «Finanzen» in der Navigation.


## Kurz: Ablauf

1. Von- und Bis-Datum wählen (Kalenderfelder, Format ISO im Browser).
2. Bei Bedarf «Entwürfe einschliessen» abwählen. Stornos werden immer mitgenommen.
3. «Export starten» — ein Hintergrundjob liest weclapp.
4. Status abwarten, dann «CSV herunterladen». Bei nicht darstellbaren Sätzen bleibt der Download gesperrt.
5. Hinweise aufklappen, wenn Buchungen übersprungen oder auffällig waren.


## Voraussetzungen

- Angemeldet auf PROSEMA.
- Gültiges weclapp-Token unter «Einstellungen» mit Zugriff auf Buchhaltung (`accountingTransaction`, Kontenplan, Währungen). Ohne Token erscheint eine rote Meldung statt des Formulars.
- weclapp-Lizenz für den API-Zugriff (wie bei anderen Schreib-/Lesetools).

Der Export läuft mit deinem persönlichen Token — nicht geteilt zwischen Benutzern. Download-Link und Job-Status gehören nur dir.


## Formular

| Feld | Bedeutung |
| --- | --- |
| Von / Bis | Buchungsdatum in weclapp (`transactionDate`), inklusive Endtag bis 23:59:59 (Europe/Zurich) |
| Entwürfe einschließen | Standard: an — Entwürfe (`draft` / Status DRAFT) mit exportieren |
| Storno-Buchungen | Immer enthalten, sofern im gewählten Zeitraum und im gewählten Entwurfsfilter |

«Von» darf nicht nach «Bis» liegen.


## CSV-Inhalt (Rombro)

Spalten der Datei:

Belegnummer, Datum, Beschreibung, Betrag, Währung, Wechselkurs, Soll, Haben, MWST Code, MWST Konto.

Wichtig:

- Die externe Belegnummer aus weclapp (`externalRecordNumber`) hat Vorrang. Fehlt sie, nutzt der Export `WC-TX-<Transaktionsnummer>` oder ersatzweise `WC-ID-<weclapp-ID>`. Der Export kennzeichnet jede Ersatzreferenz in den Hinweisen.
- Soll/Haben = Kontonummern aus dem weclapp-Kontenplan.
- MWST Code und MWST Konto sind in PROSEMA derzeit immer leer — ggf. in Rombro nachpflegen.
- CHF: Wechselkurs-Spalte leer; Fremdwährung: Kurs aus weclapp, wenn gesetzt.

Einfache Buchungen ergeben eine CSV-Zeile. Bei ausgeglichenen Mehrzeilenbuchungen bleiben die Kontosalden erhalten; die CSV zerlegt sie in Zeilen mit je einem Soll- und einem Habenkonto. Die Paarung ist technisch bedingt und stellt keine fachlich nachgewiesene Gegenkontenzuordnung dar. Die Zeilen eines Satzes behalten dieselbe Belegreferenz. Es wird kein Verrechnungskonto ergänzt. Ist eine vollständige Aufteilung ohne Buchung eines Kontos gegen sich selbst unmöglich, werden die gegenläufigen Soll- und Habenbeträge je Konto saldiert und im Exporthinweis betragsgenau ausgewiesen. Die Originalbuchung in weclapp bleibt unverändert. Pro Buchung vergleicht der Export zusätzlich die Nettobewegung je Konto mit dem Journal; eine Abweichung sperrt den Download.


## Job-Status

| Status | Was tun |
| --- | --- |
| Wartet / Läuft | Seite offen lassen oder später mit `?job=…` in der URL zurück |
| Erfolgreich | Zusammenfassung der berücksichtigten Buchungen + Download |
| Nicht zur Übergabe freigegeben | Nicht darstellbare Buchungen prüfen; kein Teil-CSV |
| Fehlgeschlagen | Fehlertext; «Erneut versuchen», Token/Lizenz prüfen |

Die CSV liegt serverseitig unter einer Job-ID. Wenn die Datei später fehlt («Exportdatei nicht mehr vorhanden»), Export erneut starten.


---

## FAQ

### Warum sehe ich kein Formular?

weclapp-Zugriff fehlt — Meldung und Link zu «Einstellungen». Token hinterlegen und testen.

### Export startet, aber Download fehlt

Job noch nicht «Erfolgreich» — warten. Bei Fehler: Hinweise und «Erneut versuchen». Nur der Benutzer, der den Export gestartet hat, darf die Datei laden.

### 0 Zeilen, obwohl Buchungen da sein sollten

Zeitraum prüfen (weclapp-Datum, nicht Belegdatum anderer Systeme). Entwürfe standardmässig ein — wenn alles Entwurf war und du sie abgewählt hast, kann leer rauskommen. Hinweis «Keine exportierbaren Zeilen» wenn Buchungen da waren, aber keine Zeile gebaut werden konnte.

### Buchungen «übersprungen»

Typische Gründe in «Hinweise»:

- weder Belegnummer noch eindeutige Ersatzreferenz vorhanden;
- unvollständige, ungültige oder unausgeglichene Buchungszeilen;
- fehlendes Konto oder vollständiger Ausgleich innerhalb desselben Kontos ohne Nettobuchung.

Die Ursache fachlich prüfen. Mehrzeilige Buchungen nicht allein für den Export in weclapp umschreiben.

### Soll ≠ Haben in der Hinweisliste

Der gesamte Lauf bleibt für den Download gesperrt. Es werden keine Differenzbeträge ergänzt und keine Teil-CSV bereitgestellt.

### Storno mit exportieren?

Ja. Stornos können nicht mehr separat abgewählt werden.

### Entwürfe absichtlich weglassen?

«Entwürfe einschließen» abhaken — dann nur gebuchte (nicht-DRAFT) Transaktionen.

### Ändert der Export etwas in weclapp?

Nein. Read-only über die API.

### Welches Encoding?

UTF-8 CSV mit Kopfzeile — für Rombro/Excel üblich öffnen.

### Kann ich den gleichen Zeitraum nochmal exportieren?

Ja, neuer Job, neue Datei. Alte Server-Datei kann weggeräumt sein — immer die frische Download-Schaltfläche nutzen.

### Unterschied zu Artikel- oder Bezugsquellen-Tools?

Buchhaltungsexport ist nur Finanz-Buchungsjournal → Rombro. Kein Bezug zu [Artikelregistrierung](artikel-registrierung-anleitung.md) oder [Bezugsquellenregistrierung](bezugsquellenregistrierung-anleitung.md).


## Kurz für die Schulung

> Token setzen, Von/Bis wählen, prüfen ob Entwürfe eingeschlossen sein sollen, Export starten, Hinweise lesen. Stornos sind immer enthalten. Ersatzreferenzen und übersprungene Sätze in den Hinweisen prüfen. Vor dem Import ins Zielsystem einen Probeimport ausführen.
