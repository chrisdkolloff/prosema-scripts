# Lageretiketten

Unter **Artikelverwaltung → Lageretiketten** (`/etiketten`) lassen sich die freigegebenen
Lageretiketten ohne Excel-Aufbereitung erstellen.

## Ablauf

1. «Suchen nach» wählen: **Artikelnummer**, **Matchcode** oder **Warengruppe**.
2. Suchbegriff eingeben. Teilbegriffe sind möglich, beispielsweise `020.020.1850`, `DSAC`
   oder `Winkelprofile`. Für Warengruppen funktionieren auch `020` und `020.020`.
3. Treffer prüfen und die gewünschten Artikel mit den Kontrollkästchen auswählen.
   Mit «Weiter» / «Zurück» lassen sich grosse Warengruppen durchblättern; die Auswahl bleibt
   im aktuellen Browser-Tab für diese Suche erhalten. «Auswahl löschen» leert auch die Auswahl
   auf anderen Trefferseiten. Das Häkchen in der Kopfzeile betrifft nur die angezeigte Seite.
4. **PDF herunterladen**. Die Anzeige nennt die Anzahl der Artikel und Etikettenseiten.

Das PDF enthält zwei aufeinanderfolgende Seiten pro Artikel, jede genau **57 × 19 mm**:

- Barcode (Code 128) und Prosema-Artikelnummer, ohne zusätzliche Überschrift.
- Produktbild, Matchcode und Kurztext I.

Führende Nullen und Punkte gehören zum Barcodeinhalt. Zum Drucken das Papierformat
57 × 19 mm, **Tatsächliche Grösse / 100 %** und einseitigen Druck einstellen.
Das PDF hinterlegt zusätzlich die Druckempfehlungen «keine Skalierung» und «einseitig»;
die tatsächlichen Einstellungen im Druckertreiber prüfen.

## Datenquelle und fehlende Angaben

Die Suche verwendet den neuesten vollständig geladenen Artikelstand des eigenen weclapp-Tenants
aus der Artikelübersicht. Der Zeitpunkt wird angezeigt. Vor der Suche bei Bedarf dort eine neue
Abfrage starten. Ein weclapp-Token ist für das Lesen eines vorhandenen Artikelstands nicht nötig.
Die Suche schliesst Artikel ohne Lagerbestand ein, damit auch einzelne neue Artikel beschriftet
werden können. Es gibt keine Schreibzugriffe auf weclapp oder Shopify und keine Schemaänderung.

Der Download verwendet genau den bei der Suche angezeigten Artikelstand. Wird dieser inzwischen
gelöscht, muss erneut gesucht werden. Ausgewählte IDs werden auf Zugehörigkeit zu diesem Stand,
zum Tenant und zur Suche geprüft. Pro PDF sind maximal 500 Artikel / 1000 Seiten möglich.
Die Trefferliste zeigt 100 Artikel pro Seite; alle Treffer sind über die Blätterfunktion erreichbar.

**Kurztext I** kommt aus `Kurzbeschreibung` (weclapp `shortDescription1`), der Matchcode aus
`Referenz (Matchcode)`. Alte Exportbezeichnungen werden ebenfalls unterstützt. Fehlende Angaben
bleiben leer. Kurztexte werden umbrochen, bei Bedarf bis 5,75 pt verkleinert und bei mehr als vier
Zeilen mit `...` gekürzt. Die Trefferliste markiert diese Fälle. Zu lange Matchcodes oder Barcodes
führen zu einem verständlichen Fehler, statt unlesbare Etiketten zu erzeugen.

## Bilder einmal zentral hinterlegen

Die Bildquelle ist eine Servereinstellung. Benutzer geben beim Erstellen der Etiketten keine
Ordnerpfade oder Links ein.

**Lokal / Netzlaufwerk:** `LABEL_IMAGES_DIR` auf den Bilderordner setzen, beispielsweise auf den
bereits verwendeten OneDrive-Ordner `03_Lieferanten/D/Dural/Bilder Preisliste`. Der Pfad muss
für den laufenden Server erreichbar sein; ein Mac-OneDrive-Pfad ist auf Azure nicht verfügbar.

**Azure / SharePoint:** Der bestätigte Ordner `Prosema AG / Dokumente / 03_Lieferanten/D/Dural/Bilder Preisliste`
ist als Standard hinterlegt. Mit `LABEL_IMAGES_SHAREPOINT_URL` kann ein anderer SharePoint-Ordnerlink
hinterlegt werden. Der Zugriff nutzt den delegierten Microsoft-Zugang des angemeldeten Benutzers, wie die
vorhandene Shopify-Bilderfunktion. Bei fehlender Zustimmung erneut anmelden und SharePoint-Lesen
bestätigen. Eine bereits vorhandene lokale Datei wird bevorzugt; SharePoint ergänzt fehlende Bilder.
Grosse Ordner können den ersten Download deutlich verlängern.

Unterordner werden durchsucht. Der Dateiname muss mit der vollständigen Artikelnummer beginnen,
z. B. `020.020.1850-1.JPG`. Unterstützt sind JPG, JPEG und PNG. Strichzeichnungsordner und
Dateiindex `-2` werden bevorzugt, danach vorhandene Farbfotos. Die bestehende Graph-Dateiliste
enthält keine Ordnernamen; für SharePoint wird daher nur der Dateiname / Index zur Priorisierung
verwendet. Bilder werden im PDF proportional eingepasst, überschüssige weisse Ränder ausgeblendet.
Originaldateien bleiben unverändert. Fehlende, unlesbare oder zu grosse Bilder bleiben frei.

Bekannte falsche Bildzuordnungen können zentral mit `LABEL_IMAGES_EXCLUDED_ARTICLES` ausgenommen
werden. In den bisherigen Testdaten zeigt `060.040.0040` auf Drainagematten, obwohl der Artikel
eine Haftgrundierung ist; bis zur Korrektur der Bilder empfiehlt sich:

```dotenv
LABEL_IMAGES_EXCLUDED_ARTICLES=["060.040.0040"]
```

Ohne konfigurierte Bildquelle funktioniert die PDF-Erstellung mit freien Bildfeldern. Die Oberfläche
zeigt das an. Bei nicht erreichbarer Bildquelle wird das PDF trotzdem erzeugt; der Downloadstatus
weist auf unvollständige Bilder hin und nennt, wie viele Artikel tatsächlich ein Bild enthalten.

## Technik und Tests

- `app/labels.py`: Suche im Artikelstand, Feldzuordnung und PDF-Layout.
- `app/label_images.py`: lokale / delegierte SharePoint-Bildsuche, keine Uploads.
- `app/routes/labels.py`: authentifizierte Such- und Downloadrouten.
- Die PDFs werden im Arbeitsspeicher erzeugt und nicht als gemeinsame Downloads gespeichert.
- Neue Laufzeitabhängigkeiten: ReportLab und Pillow; `requirements.txt` über pip-compile erzeugen.
- Tests: `pytest tests/test_labels.py tests/test_route_auth.py tests/test_branding.py`.

Der produktive Release folgt dem üblichen Ablauf. Der zentrale SharePoint-Bilderordner ist vorbelegt; abweichende Quellen
werden in der Zielumgebung konfiguriert. Es sind keine DB-Migrationen nötig.
