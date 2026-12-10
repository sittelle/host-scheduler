# Host Scheduler

Eine Weboberfläche für Linux-Hosts: sofortiges Herunterfahren, optionales RTC-Aufwachen und ein Wochenplan. Die Anwendung läuft in zwei Containern: Weboberfläche und Zeitplanung laufen unprivilegiert; ein isolierter Helfer programmiert das RTC-Gerät und fordert über systemd-logind ein geordnetes Herunterfahren an. Auf dem Host wird kein eigener Dienst installiert.

## Voraussetzungen

- Linux-Host mit systemd-logind, Docker und Docker Compose, `/run/dbus/system_bus_socket` und einem geeigneten RTC-Gerät unter `/dev/rtc0`. Bei abweichendem Gerätepfad nur die linke Seite des `devices`-Mappings in `compose.yaml` anpassen; der Pfad im Helfer bleibt `/dev/rtc0`.
- Für RTC-Wake: unterstütztes RTC-Gerät, aktiviertes Aufwachen im BIOS/UEFI und ein Host, der aus dem ausgeschalteten Zustand aufwachen kann. VMs und manche Hardware unterstützen dies nicht. Vor produktivem Einsatz mit physischem Zugang testen.
- Keiner der Container benötigt den Host-PID-Namespace, den Docker-Socket oder `privileged`. Der Helfer enthält sein eigenes `rtcwake` und programmiert damit das durchgereichte RTC-Gerät.

## Installation

`compose.yaml` aus dem Repository beziehen. Im selben Verzeichnis eine private `.env` für Compose anlegen:

```sh
umask 077
printf 'SCHEDULER_PASSWORD=%s\n' "$(openssl rand -hex 32)" > .env
docker compose up -d
```

Die Oberfläche ist unter `http://127.0.0.1:8080` über ein Passwortformular mit dem Passwort aus `.env` erreichbar. Es gibt keine Mindestlänge oder anderen Passwortvorgaben. Die Anmeldung bleibt bis zur Abmeldung, längstens 12 Stunden und nur bis zum Neustart des Webcontainers bestehen. Der Container bindet standardmäßig ausschließlich an localhost. Für Fernzugriff einen SSH-Tunnel oder einen sicher konfigurierten HTTPS-Reverse-Proxy mit zusätzlicher Zugriffskontrolle verwenden. Die Anmeldung über HTTP verschlüsselt Zugangsdaten nicht; die Oberfläche nicht ungeschützt ins Netzwerk oder Internet exponieren. Das Passwort ist für Docker-Administratoren sichtbar. Beim Betrieb hinter HTTPS kann `SCHEDULER_SECURE_COOKIE=true` für das Secure-Attribut des Sitzungscookies gesetzt werden.

**Sicherheitsgrenze:** Der Webcontainer läuft als Benutzer 10001 ohne Linux-Capabilities und hat keinen direkten Zugang zum Host-D-Bus oder RTC-Gerät. Über ein gemeinsames Docker-Volume erreicht er ausschließlich den Unix-Socket des Helfers. Dieser akzeptiert nur Herunterfahren mit einem optionalen, begrenzten RTC-Weckzeitpunkt; Zugang zum Socket erlaubt damit ausdrücklich die Steuerung des Energiezustands.

Der Helfer läuft als root, ohne Netzwerk, und erhält `CAP_SYS_TIME`, `CAP_CHOWN`, das RTC-Gerät und den Host-System-D-Bus. Er kann bei einer eigenen Kompromittierung je nach Host-Konfiguration privilegierte D-Bus-Operationen und damit möglicherweise eine vollständige Host-Kompromittierung ermöglichen. `:ro` schützt nicht vor D-Bus-Nachrichten. Nur vertrauenswürdige Images einsetzen und Zugang zur Oberfläche und zu Docker strikt beschränken. Der Helfer hat das Daten-Volume zur Migration der Besitzrechte älterer Installationen eingebunden. Beide Images regelmäßig aktualisieren.

## Verhalten

Die Oberfläche prüft über den Helfer, ob das RTC-Gerät lesbar ist und ob systemd-logind das Herunterfahren erlaubt. Die Prüfung setzt keinen Weckalarm und fährt den Host nicht herunter. Sie kann weder das tatsächliche Aufwachen aus dem ausgeschalteten Zustand noch BIOS-/UEFI-Einstellungen oder das spätere erfolgreiche Setzen eines Alarms garantieren. Wenn Docker den Helfer wegen eines fehlenden RTC-Geräts nicht starten kann, ist die Diagnose in der Oberfläche nicht erreichbar; dann `docker compose logs` und den Gerätepfad prüfen.

Der Wochenplan ist zunächst deaktiviert. Ein aktivierter Plan fährt den Host innerhalb etwa einer Minute herunter, wenn er sich außerhalb aller aktiven Zeitfenster befindet; auch direkt nach Start des Webcontainers. Das nächste aktive Zeitfenster wird als RTC-Weckzeit programmiert. Jedes Tagesfenster muss am selben Tag beginnen und enden; über Mitternacht reichende Fenster sind nicht unterstützt. Deaktivierte Tage bleiben aus. Uhrzeiten verwenden die ausgewählte IANA-Zeitzone, z. B. `Europe/Berlin`. Bei der Zeitumstellung übersprungene Startzeiten werden ausgelassen; doppelte Startzeiten verwenden das erste Vorkommen. Der Host muss nach dem Aufwachen regulär booten und Docker beide Container neu starten. Es gibt keine Garantie für das Aufwachen: RTC-Unterstützung und Stromversorgung sind erforderlich.

Manuelles Herunterfahren mit 0 Minuten programmiert keinen neuen Alarm und löscht auch keinen zuvor gesetzten RTC-Alarm. Bei einem Fehler beim Setzen des Alarms fährt die Anwendung nicht herunter. Fehler sind mit `docker compose logs` sichtbar. Beim Upgrade von der ersten Version übernimmt der Helfer die Besitzrechte des bestehenden Daten-Volumes; der Zeitplan bleibt erhalten. Der Plan liegt im Docker-Volume `scheduler-data`. Vor Änderungen an Host- und BIOS-Einstellungen lokale Zugriffsmöglichkeiten sicherstellen.

## Entwicklung und CI

Python 3.9+, Docker und Compose sind erforderlich; es gibt keine Python-Abhängigkeiten. Lokal prüfen:

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q app helper
docker build --target web -t host-scheduler:local .
docker build --target helper -t host-scheduler-helper:local .
docker compose config -q
```

Das Repository verwendet das Git-Objektformat SHA-256; CI setzt `GIT_DEFAULT_HASH=sha256` für den Checkout. GitHub Actions führt auf Pull Requests und auf `main` den Job `verify` mit Tests, Syntaxprüfung und Container-Build aus. Nach erfolgreicher Prüfung auf `main` veröffentlicht der `publish`-Job zwei Images: `ghcr.io/sittelle/host-scheduler` und `ghcr.io/sittelle/host-scheduler-helper`. Beide erhalten jeweils das Tag `latest` und ein Tag mit derselben Commit-SHA, damit zusammengehörige Versionen eindeutig erkennbar sind. Für reproduzierbare Installationen beide Images mit derselben Commit-SHA statt `latest` verwenden. Die Sichtbarkeit beider GHCR-Pakete lässt sich in den jeweiligen GitHub-Paketeinstellungen überprüfen und auf öffentlich setzen.
