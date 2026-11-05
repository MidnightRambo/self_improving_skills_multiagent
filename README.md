# Hive

Geteiltes, selbstpflegendes Wissen für parallel laufende Claude-Code-Sessions. Was du dem Frontend-Agenten sagst, weiß der Backend-Agent kurz danach auch.

Braucht nur Python 3.9+ und die `claude`-CLI, keine weiteren Pakete.

## Einrichten

Einmal pro Projektordner (beide Ordner müssen existieren und verschieden sein):

```
python hive.py attach frontend C:\pfad\zu\frontend
python hive.py attach backend  C:\pfad\zu\backend
```

Das legt dort nur lokale, von Git ignorierte Dateien an: `.claude/settings.local.json` (Hooks) und `CLAUDE.local.md` (Regeln für den Agenten). Vorhandene Inhalte bleiben erhalten, und du kannst den Befehl gefahrlos wiederholen.

## Starten

Drei Terminals:

```
cd C:\pfad\zu\frontend; claude
cd C:\pfad\zu\backend; claude
python hive.py curate              # im Hive-Ordner: der dritte Agent, läuft alle 5 Minuten
```

Beim ersten Start in einem Ordner fragt Claude Code nach Vertrauen, erst danach laufen die Hooks. Sessions, die schon vor `attach` liefen, musst du neu starten.

## Wie es funktioniert

**Wissen** liegt als Markdown in `knowledge/`, eine Datei pro Thema:

- `knowledge/shared/`: bekommen alle Agenten, zum Beispiel `product.md`, `requirements.md` und `interfaces.md`
- `knowledge/frontend/`, `knowledge/backend/`: bekommt nur der jeweilige Agent, zum Beispiel Sprache, Frameworks und Tooling

Eine Agents-MD musst du nicht schreiben. Sag beiden Agenten grob, was die App ist und was ihre Aufgabe ist, sie bauen die Dateien ab dieser ersten Nachricht selbst auf. Jede Aussage wird dabei einzeln einsortiert, entscheidend ist nur, wen sie betrifft. „Benutz TypeScript fürs Frontend“ landet in `frontend/`, „muss getestet sein“ in `shared/`, auch wenn du es nur einem Agenten sagst.

**Zwei Wege hinein:** Die Agenten speichern selbst, sobald du ihnen etwas erklärst, sie korrigierst oder etwas nachreichst. Zusätzlich liest der Kurator regelmäßig die Chatverläufe und trägt nach, was sie übersehen haben. Er räumt auch auf: zusammenführen, aufteilen, Widersprüche ersetzen.

**Der Weg zu den anderen Agenten:** Hooks liefern das Wissen automatisch aus.

| Zeitpunkt | Was der Agent bekommt |
|---|---|
| Sessionstart, auch nach `/clear` und Compact | den aktuellen Wissensstand |
| Jeder neue Prompt von dir | Änderungen der anderen |
| Nach jedem Tool-Aufruf | Änderungen der anderen, also auch mitten in der Arbeit |

Ein untätiger Agent erfährt es also mit deinem nächsten Prompt. Was nur der Kurator findet, kommt mit bis zu einem Intervall Verzögerung an.

**Hash-Schutz:** `kb read` gibt den Hash der Datei aus, `kb write --expect <hash>` schreibt nur, wenn er noch stimmt. Sonst wird nichts geschrieben (Exit-Code 3), und der Agent bekommt den aktuellen Stand zum Zusammenführen. Für neue Dateien ist der Hash `new`.

Prüfen und Schreiben passieren unter einer kurzen Dateisperre. Ohne sie könnten zwei Agenten zeitgleich denselben Hash sehen und beide schreiben. Die Sperre hält das Betriebssystem, sie bleibt also auch nach einem Absturz nicht hängen. Direkte Änderungen per Edit oder Write blockiert ein Hook. Shell-Umwege wie `echo > datei` kann er nicht erkennen, die verhindert nur die Regel in `CLAUDE.local.md`.

**Kurator:** Er ruft das Modell nur auf, wenn du seit dem letzten Lauf etwas geschrieben hast, und läuft ohne jedes Tool. Er liefert nur JSON, geschrieben wird über denselben Hash-Schutz. Schlägt ein Lauf fehl, wiederholt er denselben Chatabschnitt, es geht also nichts verloren. Er liest deine Nachrichten und die Texte der Agenten, aber keine Tool-Ausgaben.

## Nützliche Befehle

```
python hive.py kb list              # alle Dateien mit Hash und Titel
python hive.py kb log               # wer hat wann was geändert
python hive.py kb read shared/x.md
python hive.py curate --once        # Kurator sofort einmal laufen lassen
python hive.py curate --interval 60
python -m unittest discover -s tests
```

Das Log des Kurators steht in `.hive/curator.log`.

## Anpassen

- `hive.config.json`: weitere Agenten, Intervall und Modell des Kurators. Für einen neuen Agenten den Namen eintragen und `attach` ausführen.
- `prompts/curator.md`: was als Wissen gilt und wo es hingehört.

## Grenzen

- Pro Agent ein eigener Ordner: Die Zuordnung hängt an den Einstellungen des Ordners, zwei Agenten im selben Ordner wären nicht unterscheidbar.
- Beim Sessionstart passen etwa 9.000 Zeichen in den Kontext. Was darüber hinausgeht, erscheint nur als Dateiliste, und der Agent liest es bei Bedarf per `kb read`.
- `attach` trägt absolute Pfade ein. Nach dem Verschieben dieses Ordners `attach` erneut ausführen.
