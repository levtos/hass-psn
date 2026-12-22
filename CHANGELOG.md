# Changelog

## 1.0.0 – 2026-12-22

**Was sich für dich ändert**

- Alle Spielwerte zeigen immer das laufende oder das zuletzt gespielte Spiel. Sie bleiben auch bei ausgeschalteter Konsole, bei einem PSN-Ausfall und nach einem Neustart sichtbar.
- Der PS5-Player zeigt weiterhin nur, was gerade läuft. Fällt PSN beim Spielen aus, bleibt der Titel bis zu 30 Minuten stehen, solange die Konsole nachweislich an ist.
- Fehlt nur ein Teil der Daten, zum Beispiel bei einem Spiel ohne Trophäen, bleibt alles andere verfügbar.
- Alle Entity-IDs, der Bereich und deine Optionen bleiben erhalten. Die Anzeigenamen sind jetzt deutsch, wenn Home Assistant auf Deutsch steht.

**Geänderte Werte: bitte eigene Vorlagen prüfen**

- „Play Duration“ ist jetzt eine Zahl in Stunden, zum Beispiel 57,0 statt „2 Days 9h“.
- Zähler, Prozentwerte und Bewertung sind echte Zahlen. Titel stehen in der Schreibweise von PSN, Genres sind lesbar („Third Person Shooter“).

**Neu**

- Spiel: zuletzt und zuerst gespielt, Durchschnitt je Start, Trophäen erreicht, gesamt und offen, Fortschritt je DLC, Cover.
- Trophäen: letzte Trophäe mit Bild, seltenste eigene und leichteste offene Trophäe. Versteckte Trophäen bleiben versteckt, bis du sie hast.
- Event „Trophäe erhalten“ für Automationen, genau einmal je neuer Trophäe.
- Konto: Trophäen nach Typ und Summe, zuletzt online, Anzahl Spiele, Gesamtspielzeit, Spiele mit 100 %, meistgespieltes Spiel mit Top 10, PS Plus als Binärsensor.
- Sitzung: Beginn, Dauer, Spielzeit heute und letzte 7 Tage.
- Auf Wunsch in den Optionen: Freunde online und Nachrichten an vorhandene Gruppen.
- Der NPSSO-Code lässt sich über „Neu konfigurieren“ ersetzen. Falsche Codes und fremde Konten werden jetzt richtig gemeldet.

**Behoben**

- „Console Status“ hängt nicht mehr, wenn sich die Leistung ständig ändert.
- Die Diagnose enthält keine Codes, Tokens, Namen oder Adressen mehr.

**Gut zu wissen**

- Braucht Home Assistant 2026.12. Vor dem Update ein Backup machen: Ein Zurück auf 0.11.0 geht nur damit.
- Die Werte zur Bibliothek kommen erstmals etwa 3 Minuten nach dem Start. Bis alle Trophäen gelesen sind, kann es bei vielen Spielen einige Stunden dauern.

## 0.11.0 – 2026-12-22

- Die PS5 und die PlayStation-App haben jetzt je einen eigenen Media-Player. Der PS5-Player zeigt nur noch die Konsole.
- Der PS5-Player bleibt nach jedem Neustart derselbe, auch wenn zuletzt die App online war. Entity-ID, Bereich und Verlauf bleiben erhalten.
- Die App kann die PS5 nicht mehr auf „an“ setzen. Es zählt zuerst die lokale Antwort der PS5, dann die Leistung an der Steckdose und erst danach PSN.
- Ist die Konsole aus, zeigt der PS5-Player keinen alten Spieltitel mehr.
- Neue Option „Konsole gilt als an ab (Watt)“, Standard 40 W.
