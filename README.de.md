# NASlab Agent

[English](README.md) · **Deutsch**

## NASlab auf einen Blick

**NASlab sagt dir, ob dein NAS in Ordnung ist, und was du tun sollst, wenn nicht.** Android-App für Unraid (voll unterstützt) sowie TrueNAS, Synology und Linux (Beta). Die NAS-Gesundheit steht an erster Stelle; Downloads und Medien sind ein Bonus. Keine Werbung, kein Konto, kein Tracking.

<p>
<img src="docs/img/de-home.png" width="200" alt="NASlab-Startseite mit offenen Aufgaben und Kennzahlen">
<img src="docs/img/de-nas-check.png" width="200" alt="NAS-Prüfung mit fünf Säulen">
<img src="docs/img/de-problem.png" width="200" alt="Ein Problem Schritt für Schritt erklärt">
</p>

**Dieses Repo ist der NASlab-Agent**: ein kleiner Container auf deinem NAS, der rund um die Uhr misst (Temperaturen, CPU pro Kern, Grafikchip, Arbeitsspeicher, Plattenzugriffe, Top-Prozesse; optional SMART und Logs) und den Verlauf aufbewahrt, auch wenn dein Handy schläft. Er ist freiwillig; die App läuft auch ohne ihn.
- **Nur lesen:** Host-Pfade sind nur lesend eingebunden, er schreibt nur in seinen eigenen Ordner `/config` und ändert nie etwas an deinem NAS.
- **Open Source:** GNU AGPL-3.0-only, siehe [`LICENSE`](LICENSE).

**Installieren in 3 Schritten** (Image `ghcr.io/tuxxler/nzblab-agent:latest`, amd64 und arm64):
1. Unraid: Docker › Template repositories › `https://github.com/Tuxxler/unraid-templates` › Save, dann Add Container › «NASlab-Agent». Sonst: `docker compose up -d` mit [`docker-compose.yml`](docker-compose.yml) oder den Dateien in [`compose/`](compose/) (TrueNAS, Synology, Linux).
2. Den Token einmal aus dem Container-Log ablesen.
3. In der App: Einstellungen › Server-Verbindungen › NASlab-Agent, `https://<NAS-IP>:8099` und den Token eintragen.

**Links:** [NASlab bei Google Play](https://play.google.com/store/apps/details?id=ch.nzblab.app) · [Webseite](https://tuxxler.github.io/nzblab/) · Details unten.

## Überblick

**Was es ist.** Ein kleiner, kostenloser Open-Source-Dienst für dein NAS, der rund um die Uhr misst und die NASlab-Android-App beliefert: Temperaturen aller Sensoren, CPU-Last (gesamt und pro Kern), Grafikchip, Arbeitsspeicher, Plattenzugriffe (wann eine Platte nach einer Pause anläuft) und die Programme mit der höchsten CPU-Last. 8 Tage volle Auflösung (alle 30 s), 2 Jahre Stundenwerte. Optional: SMART, Logs, Backup-Stand, Dienste finden («alles in einer Minute verbunden»), Datei-Index, Duplikat-Suche. Der Agent ist freiwillig; die App läuft auch ohne ihn.

**Was er liest.** Host-Daten über nur lesend eingebundene Pfade (`/proc`, `/sys`, deine Freigaben, optional Logs und SMART). Er schreibt nur in seinen eigenen Ordner `/config` (Verlauf und Token). Er ändert nie etwas am NAS. Das Auslesen der Dienst-Schlüssel für die automatische Verbindung ist standardmässig an und lässt sich mit `DISCOVER_KEYS=0` abschalten.

**App bekommen.** Die NASlab-Android-App gibt es bei Google Play: <https://play.google.com/store/apps/details?id=ch.nzblab.app>.

**Installieren.** Image: `ghcr.io/tuxxler/nzblab-agent:latest` (amd64 und arm64). Image-, Container- und Ordnernamen bleiben `nzblab-agent`.
- Unraid: Docker › «Template repositories» › `https://github.com/Tuxxler/unraid-templates` › Save, dann Docker › Add Container › Vorlage «NASlab-Agent» (die Vorlage liegt auch in `unraid/nzblab-agent.xml`). Sobald er in Community Apps freigegeben ist, geht es auch über Apps › Suche ‹NASlab-Agent›.
- TrueNAS SCALE 24.10+: `compose/truenas.yml` (Install via YAML). Der Agent läuft dort; die NASlab-App spricht die TrueNAS-Schnittstelle ab TrueNAS 25.04 an. Synology DSM 7.2+: `compose/synology.yml` (Projekt im Container Manager). Linux oder beliebiger Docker-Host: `compose/linux.yml` oder `docker-compose.yml`, dann `docker compose up -d`.
- Danach `https://<NAS-IP>:8099` und den Token in der App eintragen (Mehr › Meine Dienste › NASlab-Agent › Einrichten). Ab 1.20.0 spricht derselbe Port HTTPS (selbst erzeugtes Zertifikat) und in einer Übergangszeit noch Klartext-HTTP; die App (ab 2.77) prüft das Zertifikat selbst mit einem an den Token gebundenen Beweis; den SHA-256-Fingerabdruck im Container-Log kannst du zum Vergleich nehmen.

**Sicherheit.**
- Nur lesen: Alle Host-Pfade sind nur lesend eingebunden; schreibbar ist nur `/config`.
- Token: Beim ersten Start entsteht ein zufälliger Token (`/config/token.txt`, Rechte 600), der **genau einmal** ins Container-Log geschrieben wird. Alle Endpunkte ausser ping/health/hello brauchen `Authorization: Bearer <Token>`. Falsche Tokens werden gebremst.
- HTTPS (ab 1.20.0): Beim ersten Start erzeugt der Agent in `/config/tls` ein eigenes Zertifikat (EC P-256, 10 Jahre) und schreibt dessen SHA-256-Fingerabdruck ins Log. Eigenes Zertifikat: `cert.pem` und `key.pem` nach `/config/tls` legen. `NZBLAB_HTTP=0` schaltet Klartext-HTTP ab. Dienst-Schlüssel (`/api/discover?keys=1`) und Token erneuern (`POST /api/token/rotate`) gibt es nur über HTTPS; Schlüssel nur in einem 30-Minuten-Fenster nach dem Start (oder 10 Minuten nach dem Anlegen der leeren Datei `keys-unlock` in `/config`); ein Token allein entsperrt nie.
- Port 8099 ist nur für dein Heimnetz oder VPN; nie ins Internet freigeben.
- Lizenz: GNU AGPL-3.0-only, siehe [`LICENSE`](LICENSE). Kostenlos nutzbar, auch geschäftlich; wer eine veränderte Version weitergibt oder als Netzwerkdienst anbietet, muss seine Änderungen unter derselben Lizenz veröffentlichen.
- Beta: Die Unterstützung für TrueNAS, Synology und Linux ist Beta (mit virtuellen Maschinen und Testdaten geprüft, nicht auf echter Hardware).

**Was den Server verlässt.** Vom NAS geht nichts an den Entwickler. Der Agent selbst kontaktiert nur diese Adressen:
- `1.1.1.1` Port 443: einmal pro Minute ein einfacher TCP-Verbindungsaufbau, um die Internet-Latenz zu messen; es werden keine Daten gesendet (`NZBLAB_NET=0` schaltet ab).
- Plattenpreis-Seiten (Toppreise.ch, Geizhals.de/.at, diskprices.com): nur wenn ein Preisland gesetzt ist; die Suchbegriffe sind deine eigenen Plattenmodelle (`PRICE_SOURCES_OFF` schaltet Quellen ab).
- `speed.cloudflare.com`: nur wenn du in der App einen Speedtest startest.
- Dein ntfy-Server: nur wenn du `NTFY_URL` setzt.

Jede dieser Stellen sieht die IP-Adresse deines Anschlusses. Die NASlab-App hat eine eigene Adressliste (in der App: Bildschirm «Vertrauen», und die Datenschutzerklärung auf der Website).

**Deinstallieren.** Container stoppen und entfernen (Unraid: Docker › Container › Remove; sonst `docker compose down`). Danach den Ordner `/config` löschen (z. B. `appdata/nzblab-agent`): Er enthält Verlauf, Datei-Index und Token. Sonst ändert der Agent nichts am NAS. In der App die NASlab-Agent-Verbindung unter Mehr › Meine Dienste › Server-Verbindungen entfernen.

---

Container, Image (`ghcr.io/tuxxler/nzblab-agent`), Ordner und Pfade heissen weiter `nzblab-agent`; die Log-Zeile mit dem Token lautet weiterhin «NZBLab-Agent Token: …».

Kleiner Dienst auf dem NAS, der rund um die Uhr misst und die Werte der NASlab-App liefert:
Temperaturen aller Sensoren, CPU-Last (gesamt und pro Kern), Grafikchip (Grafik- und Medien-Einheit, die Medien-Einheit
rechnet Videos für Plex um), Arbeitsspeicher, Plattenzugriffe (wann eine Platte nach einer Pause anläuft) und welche
Programme die meiste CPU brauchen. 8 Tage volle Auflösung (alle 30 s), 2 Jahre Stundenwerte.

**Nur lesen.** Der Agent ändert nichts am NAS. Alle Host-Pfade sind nur lesend eingebunden, schreibbar ist nur `/config`.

## Installieren (für alle, ab Agent 1.10.0)

Fertiges Image: **`ghcr.io/tuxxler/nzblab-agent:latest`** (amd64 und arm64, gebaut von `.github/workflows/agent-image.yml`,
Grundlage `python:3.12-alpine3.22`, nur Python-Standardbibliothek). Kostenlos, Quellcode öffentlich einsehbar:
<https://github.com/Tuxxler/nzblab-agent> (Lizenz siehe unten).
Gleiche Anleitung in der App (Mehr › Meine Dienste › NASlab-Agent › Einrichten) und auf der
Website <https://tuxxler.github.io/nzblab/agent.html>.

| System | Datei | Kurz |
|---|---|---|
| Unraid | `unraid/nzblab-agent.xml` | Docker › «Template repositories» › `https://github.com/Tuxxler/unraid-templates` › Save, dann Docker › Add Container › Vorlage «NASlab-Agent» |
| TrueNAS SCALE (24.10+) | `compose/truenas.yml` | Apps › Discover Apps › ⋮ › Install via YAML; `tank` = eigener Pool. Der Agent läuft ab 24.10; die App spricht die TrueNAS-Schnittstelle erst ab 25.04 an |
| Synology DSM 7.2+ | `compose/synology.yml` | Ordner `docker/nzblab-agent` anlegen; Container Manager › Projekt › Erstellen |
| Linux (Debian, Ubuntu …, ab 1.14.0) | `compose/linux.yml` | Ordner anlegen, Datei als `docker-compose.yml` speichern, `docker compose up -d`; siehe unten |
| Docker allgemein / alle in einer Datei (ab 1.15.0) | `docker-compose.yml` | Block A–D für deinen Server einkommentieren, freiwillige Blöcke S (SMART), L (Logs), B2 (Backups); `docker compose up -d` |

**Token:** Beim ersten Start erzeugt der Agent einen zufälligen Token (`/config/token.txt`, Rechte 600) und schreibt ihn
**genau einmal** ins Container-Log:

```
================================================================
NZBLab-Agent Token: …
In der App eintragen: Mehr › Meine Dienste › NASlab-Agent › Einrichten.
================================================================
```

Danach steht er nur noch in der Datei. Wer das Container-Log lesen kann, ist ohnehin Admin des NAS. Bewusst **keine**
Setup-Seite, die den Token im Browser zeigt: sonst könnte ihn jedes Gerät im Heimnetz abholen. Neuer Token: `token.txt`
löschen und Container neu starten. Eigener Token: Variable `NZBLAB_AGENT_TOKEN` (dann nichts im Log, sie hat Vorrang): **mindestens 32 zufällige Zeichen ohne
Leerzeichen, besser leer lassen** (ab 1.16.1; kürzere Werte oder Werte mit weniger als 8 verschiedenen Zeichen, z. B.
`aaaa…`, lehnt der Agent mit `503`/`token_error` ab).

**Pfad `/config` ist Pflicht:** Hier speichert der Agent Token und Verlauf. Ohne eigenen Pfad liegt beides nur im
Container und ist nach jedem Update weg: Dann gibt es jedes Mal einen neuen Token, die App verbindet sich nicht mehr. Unraid:
Docker › NASlab-Agent › Bearbeiten › Pfad `/config` → `/mnt/user/appdata/nzblab-agent` (Lesen/Schreiben) › Übernehmen.
Compose: `- ./nzblab-agent:/config` (bzw. der Pfad in den Vorlagen).

Ab 1.13.0 sichert der Agent das ab:

- Ein neuer Token entsteht **nur**, wenn `token.txt` fehlt. Ist die Datei leer, beschädigt, zu kurz (unter 32 Zeichen, ab 1.16.1), ein Symlink (ab 1.16.1 mit `O_NOFOLLOW` nie gelesen) oder nicht lesbar (Rechte),
  überschreibt er sie nie: Fehlermeldung im Log, und alle Anfragen mit Token antworten `503` mit dem genauen Grund
  (`{"error": …, "token_error": …}`). Lösung: alten Token in die Datei schreiben, Datei löschen (dann neuer Token) oder
  `NZBLAB_AGENT_TOKEN` setzen.
- Beim Start prüft er in `/proc/self/mountinfo`, ob `/config` (oder ein Ordner darüber, ausser `/`) ein eigener Mount ist.
  Nicht bleibend sind: nur das Dateisystem des Containers, tmpfs, ein anonymer Docker-Volume (`VOLUME /config` im Image
  ohne eigenen Pfad, wird beim Neuerstellen ersetzt) und ein nur lesender Mount. Dann: laute Warnung mit Lösung im Log
  (Deutsch und Englisch), `config_persistent: false` in `/api/ping` und `/api/info` (dort dazu `warnings`) und ein Hinweis
  auf der Browser-Seite.
- Ist `settings.json` beschädigt (kein gültiges JSON), hebt er sie vor dem nächsten Speichern als
  `settings.json.broken-<Zeit>` auf und meldet das im Log, statt sie still zu überschreiben.

**Ohne root:** Das Image setzt `PUID=8099`, `PGID=100` (eigene, sonst unbenutzte Nummer: andere Container laufen auf Unraid als 99, auf TrueNAS als 568 oder mit deiner eigenen Nummer auf Synology; ein Prozess mit gleicher Benutzer- und Gruppennummer käme über `/host/proc` an deren Dateien). Der Agent startet als root, legt den Token an, liest die
Container-Namen (`/host/docker/containers`, nur root lesbar), gibt `/config` diesem Benutzer und läuft dann ohne root weiter.
Kann er `/config` nicht übergeben (z. B. NFS mit root_squash), bleibt er mit Hinweis im Log root. `PUID=0` = immer root:
nötig nur für appdata-Grössen anderer Container mit engen Rechten. TrueNAS-Vorlage: 8099:568;
Synology-Vorlage: 8099:100 (eigene Nummer; nur wenn DSM-Rechte den Ordnern den Zugriff verwehren, die Nummer deines DSM-Benutzers eintragen, SSH `id`). **`PUID=0` (root) wird abgeraten**, nur falls DSM-ACLs den Datei-Index sonst blockieren.

**Härtung in allen Vorlagen:** `--read-only` (Root-Dateisystem), `/tmp` als tmpfs, `no-new-privileges`, 512 MB RAM, 1 CPU,
kein `privileged`, `cap_drop: ALL` und nur fünf Capabilities für den Start (`CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETUID`, `SETGID`; danach läuft der Agent ohne root). HEALTHCHECK im Image: `--healthcheck` des Agenten, der `/api/health` prüft.

Weitere Variablen für andere Systeme: `FILES_EXCLUDE` (oberste Ordner, auch Muster wie `@*`), `FILES_SKIP` (in jeder Ebene,
Standard `@eaDir,#recycle,#snapshot`), `CACHE_ROOTS` (leer = kein Cache).

Optional: Push-Meldung bei Hitze auch unterwegs: Variable `NTFY_URL` = `https://ntfy.sh/<langes-geheimes-wort>` und in der
App «ntfy» dasselbe Thema abonnieren. Schwelle: `HEAT_ALERT_C` (Standard 95 °C) und `HEAT_ALERT_MINUTES` (Standard 5 Minuten). Ab 1.18.0 schickt ntfy
standardmässig nur noch Kritisches (siehe Abschnitt 1.18.0, `NZBLAB_NTFY_ALL`).

## Eigene Ordner (ab 1.21)

Alles zu Ordnern an einem Ort. Der Agent erkennt die Plattform selbst (`platform` in `/api/info` und `/api/layout`: `unraid`, `truenas`,
`synology`, `linux`, `unknown`), und `GET /api/layout` (API-Stufe 18, nur mit Token) listet auf, was er sieht und was fehlt, samt
Host-Pfad zum Ergänzen. Die App zeigt diese Liste unter Einrichtung. **Nie ganz `/mnt` oder `/` einbinden**: nur einzelne Ordner, nur lesend.

| Pfad im Container | Wofür | Vorlage |
|---|---|---|
| `/config` | Token, Verlauf, Datei-Index (lesen/schreiben, Pflicht) | alle |
| `/host/mnt/user` | Freigaben und Datei-Index (`FILES_ROOT`) | Unraid, TrueNAS, Synology |
| `/host/mnt/<Pool>` | ein weiterer Pool (TrueNAS `fast`, Unraid-Pools ausser `cache`) | optional |
| `/host/mnt/cache` | Mover-Ansicht | Unraid |
| `/host/fs/<Name>` | Ordner deiner Wahl (Belegung, Datei-Index) | Linux |
| `/host/ix-apps` | TrueNAS-Katalog-Apps (Sonarr, SABnzbd …), nur lesend | TrueNAS |
| `/host/sys`, `/host/proc` | Sensoren, Platten, CPU, RAM, Netz | alle |
| `/host/os-release`, `/host/etc/hostname`, `/host/etc/localtime` | Systemname, NAS-Name, Zeitzone | Linux (os-release), die anderen |
| `/host/notifications` | Unraid-Benachrichtigungen | Unraid |
| `/host/log` | Systemprotokoll für «Heute» (nur mit `NZBLAB_LOGS=1`) | optional |
| `/host/docker/containers` | Container-Namen (`PUID=0`) | optional |
| `/host/docker-root` | Belegung des Docker-Datenordners | optional |
| `/host/boot/config/wireguard` | WireGuard-Namen | Unraid, optional |

Variablen für Ordner (alle Pfade sind Container-Pfade; die Standardwerte passen zu den Vorlagen, nur ändern, wenn du etwas anders eingebunden hast):

| Variable | Standard | Bedeutung |
|---|---|---|
| `FILES_ROOT` | `/host/mnt/user` | Wurzel des Datei-Index (Linux-Vorlage: `/host/fs`) |
| `FILES_EXCLUDE` | je Plattform (Unraid `appdata,system,domains,isos`, Synology `@*,#*,appdata,apps,docker`, TrueNAS `ix-applications,.ix-apps,.system,appdata,apps,docker`, Linux `appdata,apps,docker,stacks,compose`; Plattform `unknown` = wie Unraid). Auf Synology, TrueNAS und Linux immer dabei: alle Ordner, die der Agent als App-Ordner sucht (Einstellungen der Container kommen nicht in den Index); auf Unraid nur appdata, weil «apps» oder «docker» dort normale Freigaben sein können. Ab 1.21.1 lässt der Index zusätzlich in jeder Ebene die App-Ordner aus, die der Agent findet (z. B. `/host/fs/data/appdata`), und alle Ordner aus `DISCOVER_ROOTS`; unter Linux, Synology und TrueNAS gilt damit auch ein normaler Ordner wie `/srv/docker` oder `/srv/apps` als App-Ordner und fehlt im Index (Ausweg: den Ordner umbenennen oder die App-Ordner mit `DISCOVER_ROOTS` selbst nennen; dann lässt der Index nur diese und die Namen aus `FILES_EXCLUDE` aus) | oberste Ordner, die der Index auslässt; ein gesetzter Wert gewinnt |
| `DISCOVER_ROOTS` | leer | Ordner mit den Einstellungen deiner Dienste (Komma); gesetzt, ersetzt es die automatische Suche. Ein falscher Pfad wird gemeldet |
| `CACHE_ROOTS` | `/host/mnt/cache` | Cache-Pools für die Mover-Ansicht (leer = keine) |
| `CONFIG_DIR` | `/config` | wo Token und Verlauf liegen |
| `HOST_SYS`, `HOST_PROC` | `/host/sys`, `/host/proc` | Sensoren und Prozesse des Hosts (fehlen sie: `/sys`, `/proc` des Containers) |
| `HOST_FS` | `/host/fs` | Ordner für die Belegung unter Linux |
| `HOST_OS_RELEASE`, `HOST_HOSTNAME_FILE`, `HOST_LOCALTIME_FILE` | `/host/os-release`, `/host/etc/hostname`, `/host/etc/localtime` | die einzelnen Dateien des Hosts |
| `NOTIFY_DIR`, `LOG_DIR` | `/host/notifications`, `/host/log` | Unraid-Benachrichtigungen, Systemprotokoll |
| `DOCKER_DIR`, `DOCKER_ROOT` | `/host/docker/containers`, `/host/docker-root` | Container-Namen, Docker-Datenordner |
| `WG_CONFIG_DIR` | `/host/boot/config/wireguard` | WireGuard-Namen |
| `PRICES_FILE` | leer | externe Preisliste |
| `MEDIA_MOVIE_DIRS`, `MEDIA_SERIES_DIRS` | automatisch | eigene Film- und Serien-Ordner (relativ zur Wurzel des Datei-Index) |
| `DATASET_SIZES` | `0` | ZFS-Dataset-Grössen (1 = an) |
| `NZBLAB_PRECHECK` | `60` | ab 1.22: Vorprüfung alle so viele Sekunden (15–3600), `0` = aus; ungültig → 60 und eine Zeile im Log. Holt 30 Min. lang niemand den Stand ab, nur noch alle 300 s; nach 24 h ohne Abruf pausiert sie ganz. Siehe «Ab 1.22» |

Unter Linux rät der Agent unter `/host/fs` nicht: Er sucht `appdata`, `apps`, `docker`, `stacks` und `compose`, sonst bittet er dich
um `DISCOVER_ROOTS`. Bei TrueNAS mit Apps auf einem zweiten Pool ergänzt du `/mnt/<Pool>:/host/mnt/<Pool>:ro` (die Vorlage hat eine Beispielzeile).
Die Variablen für alles andere (Token, ntfy, SMART, Logs, Netz, Grenzen) stehen bei ihren Funktionen.

## Linux (Debian, Ubuntu …) (ab 1.14.0)

Für Linux-Server ohne eigene NAS-Schnittstelle (Debian, Ubuntu, Raspberry Pi OS und ähnliche). In der App heisst der
Server-Typ **«Linux (Beta)»** (Mehr › Meine Dienste › Server-Verbindungen › NAS-Server). Übersicht, Speicher, Temperaturen und
Meldungen kommen vom Agenten; Docker-Container steuert die App optional über **Portainer** (eigener Dienst in der App,
Zugriffstoken aus Portainer › Mein Konto › Zugriffstoken). Der Agent selbst bekommt **kein** `docker.sock`.

**Beta:** nur mit Testdaten geprüft (nachgebautes `/proc`, `/sys` und `os-release` in `test_agent.py`, Demo-Agent in der App),
noch nie an einem echten Debian- oder Ubuntu-Server.

Vorlage `compose/linux.yml`:

1. Ordner anlegen und den Ordner für Token und Verlauf dem Agenten-Benutzer geben:
   `mkdir -p ~/nzblab-agent/nzblab-agent-config && sudo chown 65534:65534 ~/nzblab-agent/nzblab-agent-config`,
   dann in `~/nzblab-agent` die Datei als `docker-compose.yml` speichern.
2. Ordner mit Daten anpassen (siehe unten), dann `docker compose up -d`.
3. Token: `docker logs nzblab-agent 2>&1 | grep "NZBLab-Agent Token"`. In der App den Dienst «NASlab-Agent» eintragen und
   beim NAS-Server den Typ «Linux (Beta)» wählen.

**Sicherheit zuerst: nie das ganze System (`/`) einbinden.** Der Agent braucht es nicht. Er liest:

| Pfad im Container | vom Host | wofür |
|---|---|---|
| `/host/proc` | `/proc` (nur lesen) | CPU, RAM, Last, Betriebszeit, Einhängepunkte (`/host/proc/1/mountinfo`, sonst `mounts`, sonst die eigenen des Containers), Netz |
| `/host/sys` | `/sys` (nur lesen) | Platten (Modell, Grösse, drehend, Temperatur über `drivetemp`/NVMe), Netzwerkkarten, Sensoren |
| `/host/os-release` | `/etc/os-release` (nur lesen, **eine Datei**) | Name und Version des Systems |
| `/host/fs/<Name>` | ein Ordner deiner Wahl (nur lesen) | **Belegung** (belegt, frei, gesamt per `os.statvfs`) und Datei-Index |
| `/host/docker-root` | optional | Belegung des Docker-Datenordners. Vorsicht: `/var/lib/docker` enthält die Einstellungen aller Container (auch Passwörter); nur einbinden, wenn nötig |

Belegung gibt es nur für Ordner unter `/host/fs` (Beispiel `- /srv:/host/fs/data:ro`, weitere mit eigenem Namen). Alle anderen
Dateisysteme stehen ohne Belegung in der Liste, die Grösse kommt aus `/sys/class/block`. Pseudo-Dateisysteme (proc, tmpfs,
overlay, squashfs …), `/proc`, `/sys`, `/dev`, `/run`, `/boot/efi` und Docker-Overlays sind ausgeblendet. Mit
`FILES_ROOT=/host/fs` indexiert der Agent genau diese Ordner (Speicher-Analyse, Suche, Duplikate).

`network_mode: host`: So sieht der Agent die echten Netzwerkkarten und IP-Adressen des Servers und die Geräte im Heimnetz.
Port 8099 liegt dann direkt auf dem Server: nie ins Internet freigeben.

**Benutzer (wichtig):** Die Vorlage startet den Agenten direkt als `65534:65534` (nobody, kein Login) mit `cap_drop: ALL`
und `no-new-privileges`; er wechselt also nie von root weg, sondern hat root gar nicht erst. **Nicht** als root und
**nicht** als deinen eigenen Benutzer (z. B. 1000) starten: Mit `/proc` des Servers kann ein Prozess über
`/proc/<pid>/root` in das Dateisystem anderer Prozesse **desselben** Benutzers schauen, mit dessen Schreibrechten. Als
nobody betrifft das höchstens Programme, die selbst als nobody laufen. Noch strenger: eine eigene, sonst unbenutzte Nummer
(z. B. `user: "8099:8099"`, Ordner entsprechend `chown 8099:8099`). Ordner unter `/host/fs` müssen für diesen Benutzer
lesbar sein (meist «für alle lesbar»); die Belegung (`statvfs`) geht auch ohne Leserecht.

Optional härter: `/proc` auf dem Server mit `hidepid=invisible` (früher `hidepid=2`) einhängen
(`proc /proc proc defaults,hidepid=invisible 0 0` in `/etc/fstab`). Dann sieht der Agent keine fremden Prozesse mehr:
Die Liste «meiste Last» bleibt leer, und die Einhängepunkte kommen nur noch aus den eingebundenen Ordnern.

Hängt ein Netzwerk-Mount unter `/host/fs` (NFS/SMB weg), wartet der Agent höchstens `STATVFS_TIMEOUT` Sekunden (Standard 2)
und markiert ihn mit `timeout: true`. `/api/host` und `/api/filesystems` rechnet er höchstens alle `HOST_CACHE_S`
Sekunden neu (Standard 15).

Die Vorlagen für Unraid, TrueNAS und Synology nehmen ab 1.20.2 die eigene Nummer 8099 (bestehende Installationen behalten ihre gespeicherte Nummer; wer wechselt, dem übergibt der Agent seinen `/config`-Ordner beim nächsten Start selbst).

Unraid, TrueNAS und Synology ändern sich dadurch nicht: Die neuen Pfade sind nur zusätzlich.

## Übersicht im Browser (ab 1.4.0)

`https://<NAS-IP>:8099` (z. B. `https://192.168.1.10:8099`) im Browser öffnen (PC, Tablet, Handy im WLAN oder über
WireGuard). Der Browser warnt einmal, weil der Agent ein eigenes Zertifikat benutzt: Vergleiche den Fingerabdruck mit der Zeile im Container-Log. Die Einrichtung (Dienste suchen) geht nur innert 30 Minuten nach dem ersten Start; sonst Container neu starten. Wurden schon einmal Schlüssel ausgegeben, öffnet ein Neustart das Fenster nicht mehr: dann die leere Datei `keys-unlock` in `/config` anlegen. Beim ersten Mal den Token einfügen (siehe «Token» oben); er bleibt nur in diesem Browser gespeichert, «Abmelden» löscht ihn.

Zu sehen, live alle 5 Sekunden: CPU und CPU-Temperatur mit Verlauf (12 Std.), Arbeitsspeicher, Netzwerk, Array mit
Platten, Internet-Tempo (Knopf «Jetzt messen»), alle Temperaturen, meiste Last, Festplatten-Zugriffe, Grafikchip,
Geräte im Heimnetz und Datei-Index. **Nur Anzeige**: Steuern (Container, Downloads, Array) geht in der App.

Ganz oben **«Heute auf dem NAS»** (letzte 24 Stunden, Filter Probleme · Downloads · Unraid-Meldungen · Container · System):
Unraid-Meldungen, fertige und fehlgeschlagene Downloads (aus dem Verlauf von SABnzbd in appdata, nur lesend), abgestürzte
oder gestoppte Container, Fehler im Systemprotokoll (gleiche Meldungen zusammengefasst) und die Alarme des Agenten
(Hitze, Array, neue Geräte, angelaufene Platten, Speedtest). Ohne Passwörter oder API-Keys. Dafür zwei zusätzliche
Pfade, beide **nur lesen**: `/tmp/notifications` → `/host/notifications` und `/var/log` → `/host/log`.
Fehlt eine Quelle, sagt die Seite unten in der Karte, welcher Pfad fehlt.

Die Seite selbst braucht keinen Token, alle Werte schon. Sie lädt nichts aus dem Internet (strenge Content-Security-Policy).
Nicht ins Internet freigeben; von unterwegs über WireGuard.

Ab 1.9.0: Der Token gilt nur noch für den offenen Browser-Tab (`sessionStorage`, weg nach dem Schliessen). Die Seite
aktualisiert sich alle 30 Sekunden, der Verlauf von CPU und Temperatur zeigt 24 Stunden. Neu dazu die Karten
**«Cache & Mover»** (läuft der Mover, Belegung der Freigaben auf dem Cache) und **«Agent»** (Version, misst seit,
Anzahl Absturzberichte der App, letzte Aktualisierung). Die HTML-Seite selbst enthält keine Werte vom NAS.

## Schnittstelle

Alle Anfragen ausser `/api/ping`, `/api/health` (ab 1.19.0 mit Host-Prüfung) und `/api/hello` (ab 1.16.1 höchstens 30 pro Minute und Absender) mit `Authorization: Bearer <Token>`. Falscher Token: `401`;
ab 1.15.0 nach 10 falschen Tokens in einer Minute von derselben Adresse `429` mit `Retry-After` für 5 Minuten
(`NZBLAB_AUTH_FAILS`). Anfragen über 64 KiB: `413` (Absturzberichte bis 128 000 Bytes), `Transfer-Encoding`: `411`. Konnte der
Agent selbst keinen Token laden (ab 1.13.0, `token.txt` leer/kaputt/nicht lesbar): `503` mit `token_error`.

Ausnahme ohne Token: `GET /api/prices/watch` (nur Plattenserien), nur aus privaten Netzen **und** nur mit IP-Adresse oder
lokalem Namen im `Host`-Header (`nas`, `*.local`, `*.lan`, `*.home.arpa`, `*.internal`), damit fremde Websites sie nicht über
DNS-Rebinding lesen können. `GET /api/crashes` (Absturzberichte der App) braucht ab 1.16.1 immer den Token, auch vom NAS
selbst. Die App sendet den Token ohnehin. Neue Berichte schwärzt der Agent beim Speichern (Zugangsdaten in Adressen,
Bearer-Tokens, Cookie-Zeilen, Schlüssel und Passwörter, lange Zufallsketten). Der Token wird in konstanter Zeit verglichen (`secrets.compare_digest`); `token.txt` und `settings.json` haben Rechte 600.

| Pfad | Inhalt |
|---|---|
| `GET /api/tls` | ohne Token (Host-Prüfung wie `/api/health`), ab 1.20.0: `{"tls", "fingerprint", "algorithm": "sha256", "source": "auto"/"user", "http", "secure"}`; den Fingerabdruck hat auch `/api/health` |
| `GET /api/keys/status` | mit Token, ab 1.20.0: `{"mode": "window"/"always"/"off", "open", "seconds_left", "tls", …}`; entsperren geht nur auf dem NAS (siehe 1.20.0) |
| `POST /api/token/rotate` | mit Token, nur über HTTPS, ab 1.20.0: neuer Token `{"ok": true, "token": "…"}`, der alte ist sofort ungültig; `409 token_fixed`, wenn der Token per `NZBLAB_AGENT_TOKEN` fest gesetzt ist |
| `GET /api/ping` | lebt der Agent? Ab 1.13.0 dazu `config_persistent` (`false` = `/config` geht beim Update verloren), ab 1.15.0 `api_level` und `sampling_ok`, sonst nichts |
| `GET /api/hello?nonce=<32 Hex-Zeichen>` | ohne Token, ab 1.11.0: Heimnetz-Prüfung der App, siehe unten |
| `GET /api/info` | Version, Hostname, Messintervall, seit wann gemessen wird; ab 1.13.0 `config_persistent`, `token_source` (`env`, `file`, `new`) und `warnings` (`[{"code": "config_not_persistent", "de": …, "en": …}]`, mit Lösung); ab 1.14.0 `host_os` (os-release eingebunden) und `host_fs` (Ordner unter `/host/fs`); ab 1.15.0 `api_level` (Zahl, 15), `features` (eingeschaltete Zusätze: `boots`, `disktemps`, `health`, `smart`, `backups`, `raid`, `net`, `logs`; ab 1.16.0 `discover` und `discover_keys`, `api_level` 16), `last_boot`, `boots_7d`, `sampling_ok` |
| `GET /api/layout` | Ab 1.21 (API-Stufe 18): eine Prüfliste «was der Agent sieht und was fehlt»: `platform` (unraid, truenas, synology, linux, unknown) und `checks` (files, apps, pools, docker, notify, syslog, hostname, config, sys, proc) je mit `state`, `env`, `container`, `host` (Host-Pfad aus den Einhängelisten, sonst leer), `pool`; bei apps zusätzlich `hint`. Nur mit Token, ohne Freigaben-Liste. `/api/info` hat ab 1.21 `platform` |
| `GET /api/snapshot` | mit Token, ab 1.22 (API-Stufe 19): was die Vorprüfung zuletzt gerechnet hat, siehe «Ab 1.22» |
| `GET /api/now` | aktuelle Werte (höchstens alle 2 s neu gemessen) |
| `GET /api/history?hours=24` | bis 192 h alle Messungen, darüber Stundenwerte (`res=hour` erzwingt Stundenwerte) |
| `GET /api/today?hours=24` | «Heute»: Ereignisse aller Quellen, neueste zuerst, mit Zusammenfassung und welche Quellen fehlen |
| `GET /api/prices` | Plattenpreise (ab 1.5.0): pro Platte im NAS der Preis des eigenen Modells (ab 1.12.0, mit günstigster Alternative), sonst pro Grösse bester Preis mit Shop, Schweizer Shops, Ausland, Verlauf, Tief/Hoch 90 Tage, «günstig» |
| `GET /api/prices/watch` | ohne Token, nur aus privaten Netzen: welche Plattenserien die App zusätzlich beobachtet (für eine externe Preisliste, siehe unten) |
| `POST /api/config` | `ntfy_url`, `price_alerts` (`{"hdd28": 900}`), `price_watch` (`[{"series": "ironwolfpro", "tb": 16}]`), `price_country` (`"DE"`, ab 1.10.0; mit `price_country_if_unset: true` nur, wenn noch keins gewählt ist). `price_alerts` und `price_watch` ersetzen jeweils die ganze Liste; ein leerer Wert (`{}`, `[]`, `null`) löscht alle Preisgrenzen bzw. beobachteten Serien |
| `GET /api/wakes?hours=168` | Platten, die nach `DISK_IDLE_MINUTES` (30) Ruhe angelaufen sind, mit den Programmen in diesem Moment |
| `GET /api/files/tree?path=` · `GET /api/files/largest?path=&limit=` | Speicher-Analyse (ab 1.7.0) |
| `GET /api/files/duplicates?min_mb=100&limit=100` | doppelte Dateien (ab 1.8.0), siehe unten |
| `GET /api/inventory` | Medien-Bestand: Filme, Serien, Lücken, neu seit dem letzten Index (ab 1.8.0) |
| `GET /api/cache/shares` | Belegung jeder Freigabe auf dem Cache (ab 1.8.1; Pfad `/mnt/cache` → `/host/mnt/cache` nur lesen, mehrere Pools mit `CACHE_ROOTS`; ab 1.20.11 ohne `CACHE_ROOTS` auch jeder als `/host/mnt/<Pool>` eingebundene Pool; `not_mounted` = leere Cache-Ordner ohne Pool dahinter, `state: "not_mounted"`, wenn keiner bleibt, `host_pools` = echte Pool-Namen des Hosts, nur mit lesbarer Einhängeliste und gesetzten `CACHE_ROOTS`) |
| `GET /api/discover` | ab 1.16.0: gefundene Dienste mit Port, SSL, URL-Basis und API-Key (siehe «Ab 1.16.0»); `DISCOVER_KEYS=0` oder Abfrage `?keys=0` ohne Schlüssel (`apiKey: null`, Codes unverändert; die App zählt so nur), `Cache-Control: no-store`, höchstens 10 Abrufe pro Minute (`429`); ab 1.20.11 `pool_missing` = Pool, wenn appdata (bzw. apps/docker) eine exklusive Freigabe ist, deren Pool im Container fehlt (sonst fehlt das Feld) |
| `GET /api/appdata` | Grösse jedes Container-Ordners unter appdata (ab 1.8.2; misst im Hintergrund höchstens alle 6 Std., braucht `/mnt/user` → `/host/mnt/user` nur lesen; ab 1.20.9 auch bei exklusiver Freigabe über `/mnt/<pool>` → `/host/mnt/<pool>`, sonst nennt `pool_missing` den Pool; ab 1.20.11 `<FILES_ROOT>/appdata` zuerst, sonst dieselben Wurzeln wie `/api/discover` (`DISCOVER_ROOTS`, apps, docker), `root` = tatsächlich gemessener Ordner) |
| `GET /api/wireguard` | WireGuard-Tunnel und Geräte, ohne Schlüssel (ab 1.8.0) |
| `GET /api/host` | Linux-Server (ab 1.14.0): `hostname`, `os` (aus `/host/os-release`: `name`, `version`, `id`, `pretty`, `available`), `kernel`, `uptime_s`, `boot_time`, `cpu` (`model`, `cores`, `threads`), `load` (1/5/15 Min.), `mem` (Bytes), `net` (Schnittstellen mit MAC, Zustand, Tempo, IPv4) |
| `GET /api/filesystems` | Linux-Server (ab 1.14.0): `filesystems` (`device`, `mount`, `fstype`, `size`, `used`/`free` nur bei `measured: true`, `label`), `disks` (`dev`, `model`, `size`, `rotational`, `kind`, `temp`), `mounts_from` (`host` oder `container`), `measured` (Namen unter `/host/fs`) |
| `GET /api/health` | ohne Token, ab 1.15.0: `200 {"ok": true, "sample_age_s", "interval"}`, `503`, wenn die Messschleife länger als 2 Intervalle (+15 s) steht (Docker-Gesundheitsprüfung) |
| `GET /api/boots?days=30` | ab 1.15.0: `boots: [{boot_time, previous_uptime_s (oder null), planned: "unknown"}]`, neueste zuerst |
| `GET /api/disktemps?days=7&res=` | ab 1.15.0: `devices: {sda: {model, latest, points}}`, `res` = `raw` (bis 2 Tage, Punkte `[t, °C]` alle 5 Min.), `hour` (bis 14 Tage) oder `day` (Punkte `[t, Mittel, Höchstwert]`), `fields`, `interval_s` |
| `GET /api/net?days=1&res=` | ab 1.15.0: `enabled`, `targets` (`gateway`, `internet`), `latest` (`{gateway: {t, rtt, loss}}`), `series` (`{gateway: {rtt: [...], loss: [...]}}`, ms bzw. %), `res`/`fields` wie oben |
| `GET /api/smart` | ab 1.15.0, nur mit `NZBLAB_SMART=1`: `enabled`, `checked`, `error`, `disks: [{device, device_name, model_name, serial_number, firmware, capacity, rotational_speed, device_protocol, smart_passed, power_on_hours, power_cycle_count, temp, reallocated, pending, uncorrectable, crc, media_errors, percentage_used, unsafe_shutdowns, standby, attrs}]` (`attrs` wie Scrutiny: nach ID `"5"` bzw. bei NVMe nach Namen `media_errors`, `percentage_used` …, je `raw_value`) |
| `GET /api/smart/history?days=90` | ab 1.15.0: ein Tageswert pro Platte (letzter Stand, Temperatur = Höchstwert): `disks: [{serial, model, device, rows: [{day, realloc, pending, uncorr, crc, media, temp_max, hours, wear, passed}]}]`, 2 Jahre |
| `GET /api/backups` | ab 1.15.0: `backups: [{kind (restic, borg, kopia, rsync, log, unknown), name, path, last_success, last_error, error_text, snapshots, source, found_by (path, auto)}]`, `checked`, `paths`; unbekannt = `null` |
| `GET /api/raid` | ab 1.15.0: `pools: [...]` (mdadm: `level`, `devices`, `total`, `active`, `degraded`, `sync {action, percent, finish_min}`; ZFS: `state`; Btrfs: `profiles`, `devices` mit `missing` und `errors`; Unraid: Verweis auf `/api/array`), `degraded`, `sources {mdadm, zfs: kstat/zpool/none/unavailable, btrfs}` |
| `GET /api/logs?hours=24&max=200` | ab 1.15.0, nur mit `NZBLAB_LOGS=1`: `lines: [{t, level (err, warn), src, text, n}]`, `files`, `redacted: true`; sonst `403` |

## Heimnetz-Prüfung (ab 1.11.0)

Bevor die App Schlüssel über `http://` an eine Adresse im Heimnetz schickt, prüft sie, ob dort wirklich das eigene NAS
antwortet (ein fremdes WLAN kann denselben Adressbereich haben, z. B. 192.168.1.x). Dazu fragt sie ohne Token
`GET /api/hello?nonce=<32 Zeichen 0-9a-f>`. Der Agent antwortet mit:

- `id`: feste Zufalls-Kennung, beim ersten Start in `settings.json` angelegt (keine Namen, keine Adressen)
- `proof`: HMAC-SHA256 mit dem Token als Schlüssel über `nzblab-hello:<nonce>`, als Hex-Text
- `tls_proof` (ab 1.20.0, nur über HTTPS): HMAC-SHA256 mit dem Token über `nzblab-tls:<nonce>|<Fingerabdruck>`, wobei der
  Fingerabdruck der SHA-256 des ausgelieferten Zertifikats ist («AB:CD:…»). Die App rechnet mit dem Fingerabdruck, den sie
  selbst in der TLS-Verbindung gesehen hat; stimmt der Wert, heftet sie das Zertifikat ohne Abtippen an.

Ab 1.19.0 ohne `version`. Die App rechnet denselben Wert mit ihrem gespeicherten Token nach und vergleicht in konstanter Zeit. Der Token selbst
verlässt weder App noch Agent. Andere Nonce als 32 Zeichen `0-9a-f`: 400. Fremder Name im `Host`-Header: 403 (wie bei den
anderen Endpunkten ohne Token). Den Agent deshalb weiterhin nicht ins Internet freigeben.

## Testen

```bash
python3 test_agent.py        # im Ordner mit nzblab_agent.py (im App-Repo: agent/)
```

## Datei-Index (ab 1.1.0)

Mit dem Pfad `/host/mnt/user` (nur lesen) baut der Agent einmal am Tag nachts (3 Uhr Ortszeit des NAS, `FILES_AT_HOUR`; ab 1.20.6, vorher alle 6 Stunden) einen Index aller Ordner und Dateien der Freigaben
(ohne `appdata`, `apps`, `docker`, `system`, `domains`, `isos`, andere Systeme siehe `FILES_EXCLUDE`; änderbar mit `FILES_EXCLUDE`, Intervall in Stunden mit `FILES_EVERY_HOURS`, z. B. 168 = einmal pro Woche; unter 24 ohne feste Stunde).
Die App sucht dann direkt darin. Endpunkte: `GET /api/files/status`, `GET /api/files/search?q=…`, `POST /api/files/refresh`.
Ab 1.20.11: `FILES_EXCLUDE` ohne Gross/Klein (`AppData`, `System` oder `ISOs` fallen wie `appdata`, `system`, `isos` heraus); `/api/files/status` → `pools_missing` = `{Freigabe: Pool}` für exklusive Freigaben, deren Pool im Container fehlt (leer = `{}`); fehlt `/host/mnt/user` und ist `FILES_ROOT` nicht gesetzt, nimmt der Agent den Ort, an dem `/mnt/user` (fuse.shfs) eingebunden ist (Log-Zeile beim Start).


## Plattenpreise selbst holen (ab 1.10.0)

Ab 1.10.0 holt der Agent die Preise **selbst** (nur Python-Standardbibliothek), einmal am Tag ab 06:00, für die
Plattengrössen in diesem NAS (aus `/sys/block`, ab 0.5 TB, HDD/SSD/NVMe getrennt) und die in der App beobachteten Serien.
Das Land wählt man in der App (Plattenpreise › Land); die App schickt beim Einrichten das Land ihrer Spracheinstellung,
ändert aber nie ein schon gewähltes. Ohne App: Variable `PRICE_COUNTRY` (z. B. `DE`). Ohne Land holt der Agent nichts.

| Land | Quelle | Anfragen pro Tag |
|---|---|---|
| CH | Toppreise.ch (Suche nach Preis pro TB) | eine pro Grösse, dazu eine (selten zwei) pro Plattenmodell |
| DE, AT | Geizhals.de / .at, **nur wenn deren robots.txt es erlaubt**; sonst Amazon.de über diskprices.com | eine pro Grösse bzw. eine für alle |
| US, GB, FR, IT, ES, CA, AU, SE, IE, IN | Amazon über diskprices.com (eine Tabelle für alle Grössen) | eine |
| andere | nächster Amazon-Markt (z. B. NL → Amazon.de), sonst Amazon USA | eine |

Höflich: vorher `robots.txt` der Seite lesen (einmal pro Lauf; verbietet sie die Suche, wird nicht abgefragt), ehrlicher
User-Agent `NZBLab-Agent/<Version>`, 20 s Timeout, 5 s Pause zwischen Anfragen (`PRICE_PAUSE_S`), keine Cookies, keine
Wiederholung. Stand 28.10.2026: Geizhals verbietet in seiner robots.txt die Suche (`/?fs=`, `*?*sort=`) für alle Bots,
darum fragt der Agent Geizhals in der Praxis nicht ab.

**Nie erfundene Zahlen:** Ist eine Seite gesperrt (HTTP 403/429), eine Prüfseite («Sichere Verbindung wird überprüft»),
von robots.txt verboten oder hat sie ein unbekanntes Layout, steht bei der Grösse «Preise gerade nicht lesbar» und
`browser_url`: Die App zeigt dann den Knopf «Im Browser suchen». Beträge stehen in der Währung des Landes (`currency`);
das Feld heisst aus Kompatibilität weiter `chf`.

**Quellen und Werbelinks (Plattenpreise P1):** Jede Quelle steht in `PRICE_SOURCES` (`toppreise`, `geizhals`, `diskprices`) mit
Name, Seite, `terms` (`pending` = schriftliche Erlaubnis offen) und `amazon`. Abschalten: Einstellung `price_sources_off`
(Liste von IDs) oder Variable `PRICE_SOURCES_OFF=toppreise,geizhals`; dann kein Abruf, `/api/prices` meldet `search_only: true`
und pro Grösse nur `search_url`. `/api/prices` liefert zusätzlich `sources` (id, label, url, allowed, terms, amazon), pro Grösse
`source`, `source_id`, `fetched_at`, `no_alert` und am Angebot `source` und `t`. Amazon-Preise (diskprices) lösen nie «günstig»
aus und bekommen nie einen Werbelink. Werbelinks: `/config/affiliate.json`, z. B. `{"galaxus": {"id": "…", "program": "…"}}`;
ohne Kennung gibt es kein `ad_link`. Der normale `link` bleibt immer unverändert, `ad_link` kommt nur dazu (https, öffentliche
Ziele, Amazon nie). `ads_available` zeigt der App, ob sie den Schalter «Werbelinks zeigen» anbieten soll.

Ergebnis pro Land in `/config/prices-<Land>.json` (Verlauf 400 Tage). Für die Schweiz hat eine **frische** externe `prices.json`
(höchstens 36 Stunden alt, siehe «Externe Preisliste») Vorrang; ist sie älter oder fehlt sie,
holt der Agent selbst. Die Tests (`test_agent.py`, Klasse `PriceFetchTest`) prüfen die Leser mit Beispielseiten in
`test_fixtures/` (Toppreise-, Geizhals- und diskprices-Seiten nachgebaut nach dem bekannten Aufbau; Sperr-/Prüfseiten und
robots.txt echt, gekürzt), ohne Netz.

`GET /api/prices` liefert dazu: `country`, `country_set`, `currency`, `countries` (Auswahl für die App) und pro Grösse
`unreadable`, `browser_url`.

### Preis des eigenen Modells (ab 1.12.0)

Bis 1.11.0 war der Preis «die günstigste Platte gleicher Grösse», also oft eine Exos statt der IronWolf Pro im NAS. Ab
1.12.0 liest der Agent das **Modell jeder Platte** aus sysfs (nur lesen, nie die Seriennummer):

- SATA: voller Modellname aus der ATA-Information `device/vpd_pg89` (nur die Modell-Bytes), sonst `device/model`
  (höchstens 16 Zeichen, z. B. `ST28000NT000-4AB`); NVMe: `device/model` bzw. `/sys/class/nvme/nvmeX/model`.
  Funktioniert mit `/host/sys` (Container) und `/sys`.
- Teilenummer und Serie per Tabelle: Seagate `ST…NT/NE` IronWolf Pro, `VN` IronWolf, `NM` Exos, `DM` BarraCuda,
  `VX/VE` SkyHawk; WD `EFPX/EFZX/EFRX` Red Plus, `EFAX` Red (SMR), `FFBX/KFBX/KFGX` Red Pro, `PURZ` Purple,
  `WUH…/HUH…` Ultrastar; Toshiba `HDWG` N300, `HDWR` X300, `HDWT` S300, `MG…` Enterprise; SSDs nach Name
  (Samsung 990 PRO, WD Red SN700 …). Garantie aus der Tabelle, nur wo belegt (IronWolf Pro, Exos, Red Pro, Ultrastar,
  MG, 990 PRO 5 Jahre; IronWolf, Red Plus, N300 3; BarraCuda 2). Quellen stehen im Code bei `MODEL_SERIES`.
- Mehrere gleiche Platten = ein Eintrag (`disks` listet alle). Mehrere Modelle gleicher Grösse: das häufigste behält
  den Schlüssel `hdd3`, die anderen heissen z. B. `hdd3-wd30ezrx` (Preisgrenzen aus der App gelten weiter).

Ablauf pro Modell: zuerst die **genaue Teilenummer** suchen (Toppreise `?q=ST28000NT000`, springt meist direkt auf die
Produktseite); zählt nur, was die Teilenummer im Namen trägt (`match: exact`). Nichts gefunden: Suche nach Serie und
Grösse (`Seagate IronWolf Pro 28TB`), nur Angebote derselben Serie (`match: series`, «gleiche Serie»). Unbekannte Modelle:
Suche nach dem Modellnamen selbst. Zusätzlich wie bisher die Suche nach der Grösse: deren günstigstes Angebot eines
**anderen** Modells erscheint als `alternative`, nur wenn es billiger ist als das eigene. Jede Suche höchstens einmal
pro Tag, gleiche Regeln (robots.txt, Pausen, «Preise gerade nicht lesbar»). Ohne lesbares Modell: wie bis 1.11.0.

Neue Felder pro Eintrag in `GET /api/prices`: `model` («Seagate IronWolf Pro 28 TB»), `part` («ST28000NT000»), `series`,
`warranty_years`, `match` (`exact`/`series`), `match_label` («exakt»/«gleiche Serie»), `alternative` (Angebot mit `model`),
`alt_search_url`. `best`, Verlauf, «günstig» und Preisgrenzen gelten für das eigene Modell. Alte `prices-<Land>.json`
laufen weiter: der alte Verlauf (günstigste Platte) wird beim ersten Lauf zu `alt_history`, bis dahin erscheint der
alte Preis als Alternative. Bei einer externen `prices.json` nimmt der Agent den Preis aus `models_now` (Verlauf aus
`model_history`, falls vorhanden) und das dortige `best` als Alternative.

## Externe Preisliste (optional)

Wer Preise lieber selbst sammelt (z. B. mit einem eigenen Skript), legt eine `prices.json` im gleichen Format wie
`/config/prices-CH.json` ab. Der Agent liest sie nur, schreibt nie hinein:

- Variable `PRICES_FILE` = Pfad im Container (z. B. `/host/mnt/user/daten/nzblab-prices/prices.json`), oder
- ohne Variable (ab 1.20.4): `/config/prices.json`.
- Nur mit der Einstellung `prices_scan_shares=1` (oder `NZBLAB_PRICES_SCAN_SHARES=1`; Standard aus) sucht der Agent zusätzlich in der ersten Freigabe
  unter `/host/mnt/user` (alphabetisch), die `nzblab-prices/prices.json` enthält (höchstens alle 6 Stunden).

Hinweis: Bei eingeschalteter Freigaben-Suche gilt eine Freigabe mit `nzblab-prices/prices.json` für Preise als vertrauenswürdig. Wer in diese
Freigabe schreiben darf, bestimmt die Preise in der App. Mit `PRICES_FILE` legst du genau eine Datei fest.

Welche Serien die App zusätzlich beobachtet, liefert `GET /api/prices/watch` (ohne Token, nur aus privaten Netzen).
«Günstig» heisst: unter der eigenen Grenze, oder tiefster Preis seit 90 Tagen und mindestens 3 % unter dem 30-Tage-Mittel
(ab 7 Tagen Verlauf). Der Agent meldet das per ntfy, die App als Benachrichtigung.


## Doppelte Dateien (ab 1.8.0)

`GET /api/files/duplicates?min_mb=100&limit=100`: Kandidaten sind Dateien mit genau gleicher Grösse (ab `min_mb` MB, aus dem
Datei-Index). Ob sie wirklich gleich sind, prüft der Agent mit einer Teil-Prüfsumme (SHA-1 aus dem ersten und letzten MiB
plus Grösse): Er liest also höchstens 2 MiB pro Datei, auch bei einem 40-GB-Film. Das läuft in einem Hintergrund-Thread mit
tiefer Priorität, höchstens `DUP_MAX_FILES` (2000) Dateien pro Lauf, grösste zuerst. Solange er läuft, ist das Ergebnis
unvollständig (`running: true`, `pending` = noch ungeprüfte Dateien); die App fragt einfach später nochmals. Die Prüfsummen
bleiben in `files.db` gespeichert und gelten, solange Grösse und Änderungszeit gleich bleiben.
`wasted` = Platz, der frei würde, wenn von jeder Gruppe nur eine Datei bliebe (über alle Gruppen).

**Nur lesen:** Der Agent löscht und verschiebt nie etwas. Aufräumen macht man selbst.

**Vorgerechnet (ab 1.13.0):** Die Kandidaten (ab 100 MB) und den Medien-Bestand rechnet der Agent nach jedem Index-Lauf
(und einmal nach dem Start) im Hintergrund; eine Anfrage liest nur noch das fertige Ergebnis (`computed_at`, `building: false`).
Gerechnet wird ausserhalb der Sperre des Index (erst Zeilen lesen, dann verarbeiten), Suche und Speicher-Analyse bleiben schnell.
Fehlt das Ergebnis noch (z. B. kleinere Stufe als 100 MB oder direkt nach dem Start), wartet die Anfrage höchstens 2 Sekunden
und antwortet sonst sofort mit `building: true`, leerer Liste und dem Stand des Index (`status`); die App fragt dann nach.

## Medien-Bestand (ab 1.8.0)

`GET /api/inventory` rechnet direkt auf dem NAS aus dem Datei-Index:

- Film-Ordner heissen `Filme`, `Movies` oder `Film`, Serien-Ordner `Serien`, `Series`, `TV` oder `Shows` (Ebene 1 oder 2, z. B. `Media/Filme`).
  Videos: `mkv mp4 avi m4v ts iso`.
- Ab 1.20.12: Namen ohne Gross/Klein, Leer-, Binde- und Unterstriche egal (`TV Shows`, `tv-shows`, `TVShows`), dazu `Movies 4K`,
  `4K Filme`, `Spielfilme`, `Kinderfilme`, `Anime` (Serien), `Anime Movies` (Filme); bis Ebene 3 (TRaSH: `data/media/movies`).
  Ein Ordner in einem schon erkannten zählt nicht doppelt (`TV/Shows`). `Dokus` bewusst nicht (Filme und Serien gemischt). Download-Ordner (`torrents`, `usenet`, `downloads`, `complete` …) zählen nie; Ebene 3 nur unter `media`/`medien` oder wenn es auf Ebene 1–2 keinen Ordner der Art gibt.
  **Eigene Ordner:** `MEDIA_MOVIE_DIRS` bzw. `MEDIA_SERIES_DIRS` (Komma, relativ zur Index-Wurzel, z. B. `data/media/movies`);
  gesetzt = für diese Art nur diese Ordner. Die Antwort nennt in `roots` (`path`, `kind` `movie|series`, `auto`; bei eigenen
  zusätzlich `exists`), wo gesucht wurde – leer = keine Film-/Serienordner gefunden.
- Jeder Unterordner ist ein Film bzw. eine Serie. Titel, Jahr und IMDb-ID aus dem Ordnernamen, z. B. `Babylon 5 (1994) [imdbid-tt0105946]`.
- Folgen aus dem Dateinamen: `S01E02`, `s1e2`, `S01E01E02`, `1x02`. `S01E001` (drei und mehr Stellen) gilt als durchlaufende
  Nummer wie bei One Piece: Lücken dann über die ganze Nummernfolge (`S01E492`, `S01E780-S01E782`). Staffel 0 (Specials) ohne Lücken.
  `mixed_numbering`: in einer Serie gibt es beides.
- «Neu» vergleicht die letzten zwei Index-Läufe (jede Nacht): Am Ende jedes Laufs merkt sich der Agent die Videodateien des
  vorherigen Laufs (Tabelle `inv_prev`). Nach dem ersten Lauf ist noch nichts «neu» (`previous: 0`).

## WireGuard (ab 1.8.0)

`GET /api/wireguard` zeigt die Tunnel (`wg0` …) und pro Gerät: Name, Endpunkt, erlaubte IPs, letzter Handshake, Daten, online
(Handshake vor weniger als 3 Minuten). **Private und Preshared Keys gibt der Agent nie heraus**, vom öffentlichen Schlüssel
nur die ersten 8 Zeichen als Kennung.

Ehrlich: **Im Standard-Aufbau liefert der Endpunkt nichts** (`available: false`). Die App zeigt dann den Grund:

| `reason` | Bedeutung | Abhilfe |
|---|---|---|
| `no_wg` | Das Image `python:3.12-alpine` enthält das Programm `wg` nicht | `wireguard-tools` im Container nachinstallieren (z. B. `apk add --no-cache wireguard-tools` in `start.sh`) |
| `no_interfaces` | `wg` läuft, sieht aber keinen Tunnel: Im Netzwerktyp «Bridge» hat der Container sein eigenes Netz | Netzwerktyp **Host** |
| `no_permission` | `wg show` wird verweigert | zusätzlich die Capability `NET_ADMIN`: Extra Parameters `--cap-add=NET_ADMIN` (nicht «Privilegiert»). Die Vorlage setzt das bewusst nicht |

Peer-Namen (z. B. «Peer 1», «Laptop») sind optional: Pfad `/boot/config/wireguard` **nur lesen** nach
`/host/boot/config/wireguard` einbinden (anderer Ort: Variable `WG_CONFIG_DIR`). Der Agent liest daraus nur die Namen
(Kommentar im `[Peer]`-Block von `wg0.conf` oder `NAME:n`/`PUBLIC:n` in `wg0.cfg`). Achtung: In diesen Dateien steht auch der
private Schlüssel des NAS. Der Agent gibt ihn nie weiter, aber der Container könnte ihn lesen. Ohne den Pfad fehlen nur die Namen.

## Lizenz

Kostenlos und Open Source unter der **GNU Affero General Public License 3.0** (`AGPL-3.0-only`), siehe
[`LICENSE`](LICENSE) und <https://www.gnu.org/licenses/agpl-3.0.html>. Copyright (c) 2026 Tuxxler.

- **Erlaubt:** den Agenten kostenlos nutzen, auch geschäftlich; den Code ansehen, ändern und weitergeben.
- **Pflicht:** Wer den Agenten verändert und die veränderte Version weitergibt oder als Dienst über ein Netzwerk anbietet,
  muss den Quellcode seiner Änderungen ebenfalls unter der AGPL-3.0 offenlegen.

English: free and open source (GNU AGPL-3.0-only). You may use, study, change and share it, also commercially. If you
modify it and distribute it or offer it as a network service, you must make your changes available under the same
license. Full text: [`LICENSE`](LICENSE).


## Changelog (Deutsch)

Funktionen und Korrekturen nach Agent-Version.

### Ab 1.22: Agent rechnet vor
- **Vorprüfung:** Der Agent rechnet die Antworten, die die App bei jeder Prüfung holt, im Hintergrund vor (erste Runde 10 s nach dem Start, dann alle `NZBLAB_PRECHECK` Sekunden, Standard 60, 15–3600, `0` = aus). Holt 30 Min. lang niemand den Stand ab, rechnet er nur noch alle 300 s; beim nächsten Abruf gleich eine frische Runde und wieder der normale Takt. Holt 24 h lang niemand den Stand ab (keine App mehr), pausiert die Vorprüfung ganz, bis die App wieder fragt. Die Vorprüfung fragt selbst keine Platte ab: SMART kommt nur aus dem Speicher, Backups aus dem letzten Suchlauf, «Aufräumen» aus dem Datei-Index (nur neu gerechnet, wenn sich der Index geändert hat, höchstens alle 15 Min.); sonst liest sie nur Dateien, die der Agent ohnehin liest (Systemprotokoll, Download-Verlauf in appdata).
- **Neu:** `GET /api/snapshot` (API-Stufe 19, mit Token wie alle anderen Endpunkte, `Cache-Control: no-store`). Antwort: `enabled`, `interval_s`, `idle` (Leerlauf-Takt), `at` (Unix-Sekunden der letzten Runde), `age_s` (beim Abruf gerechnet), `duration_ms` (Dauer der Runde) und `parts`. Schlüssel in `parts` ist der genaue Pfad, wie die App ihn abruft: `/api/info`, `/api/now`, `/api/today?hours=24`, `/api/raid`, `/api/backups`, `/api/smart`, `/api/files/cleanup` (mit Datei-Index), auf Linux-Servern `/api/host` und `/api/filesystems`. Je Teil `{"ok": true, "ms", "data"}` mit genau der Antwort des Endpunkts (dieselbe Funktion) oder `{"ok": false, "ms", "error"}` mit kurzem Text ohne Pfade. Ein Fehler in einem Teil bricht die Runde nicht ab. Hält gerade ein Index-Lauf den Datei-Index, wartet die Runde höchstens 1 s darauf: dann der gemerkte Stand (höchstens 15 Min. alt) oder `{"ok": false, "error": "Index beschäftigt"}`. Vor der ersten Runde und beim ersten Abruf nach der Pause: `at`, `age_s`, `duration_ms` = `null`, `parts` leer. Mit `NZBLAB_PRECHECK=0`: `{"enabled": false, "interval_s": 0, "parts": {}}`.
- `/api/info` meldet `precheck_s` (0 = aus), `features` enthält `snapshot`, wenn die Vorprüfung läuft. Im Snapshot keine Schlüssel und kein Token; im Speicher nur die letzte Runde (je Teil höchstens 2 MB).

### Ab 1.21.1: Korrekturen aus dem Echttest
- **Linux:** App-Ordner auch eine Ebene unter `/host/fs/<Name>` (Vorlage `/srv:/host/fs/data:ro` mit `/srv/appdata`); vorher fand der Agent dort keine Dienste.
- **TrueNAS:** ein leerer `/host/ix-apps` (ohne Katalog-App) zählt nicht mehr als App-Ordner; ein fehlender Pool wird wieder gemeldet. `/api/layout` nennt beim fehlenden Pool den Host-Pfad `/mnt/<Pool>`, wenn der Host ihn so eingehängt hat.
- **Datei-Index:** App-Ordner (gefundene und aus `DISCOVER_ROOTS`) fehlen jetzt in jeder Ebene im Index, in der Suche und bei den Duplikaten, nicht nur ganz oben (Einstellungen der Container bleiben draussen).
- **Log:** bricht die App eine Anfrage ab (oder schliesst eine TLS-Verbindung ohne Anfrage), schreibt der Agent keinen Fehler-Traceback mehr.

### Ab 1.21: gleich für alle
- **Eine Suche für appdata, apps und docker** auf Unraid, TrueNAS, Synology und Linux (`/api/today`, `/api/appdata`, `/api/discover` und der SABnzbd-Verlauf sagen jetzt dasselbe); Gross/Klein egal; weitere Pools unter `/host/mnt/<Pool>`; TrueNAS-Katalog-Apps über `/host/ix-apps` (neue Zeile in der TrueNAS-Vorlage, nur lesend).
- **Neu:** `GET /api/layout` (API-Stufe 18) und `platform` in `/api/info`; `FILES_EXCLUDE` Standard je Plattform. Siehe «Eigene Ordner».

### Ab 1.20.13: ZFS-Datasets je Freigabe
- **appdata auf einem ZFS-Dataset:** `/api/appdata`, `/api/discover` und `/api/today` nennen den Pool jetzt auch, wenn `/mnt/user/appdata` im Container fehlt, der Host aber ein eigenes Dataset `/mnt/<pool>/appdata` hat (`pool_missing`). Sonst nennt `appdata_state` den Grund: `missing` (nicht da, meist nur einzelne Freigaben statt ganz `/mnt/user` eingebunden), `not_dir`, `link_outside` (Verweis, der nicht nach `/mnt/<pool>/…` zeigt). `/api/today` hat ebenfalls `appdata_state` (`ok`, wenn gefunden).
- **Grösse je Dataset:** `/api/files/status` → `dataset_sizes` = belegter Platz jedes ZFS-Datasets `/mnt/<pool>/<freigabe>` (ohne Snapshots und Unter-Datasets), gemessen mit `statvfs` im Hintergrund (höchstens 10 s, die Anfrage wartet nie), nur mit `DATASET_SIZES=1` (Standard aus, die App nutzt es noch nicht) und nur wo der Pool nur lesend nach `/host/mnt/<pool>` eingebunden ist und die Freigabe dort ein eigener Einhängepunkt ist. 5 Minuten gemerkt.

### Ab 1.20.5: «Heute» wie in der App, klare Hinweise
- **Gleiche Zahlen wie die App:** Probleme = Fehler + fehlgeschlagene Downloads + offene Warnungen. «Neues Gerät im Heimnetz» und in Unraid schon gelesene Meldungen sind Hinweise, keine Probleme. `/api/today` → `summary` hat dazu `problems` und `notices`; `warnings` zählt nur noch offene Warnungen.
- **Browser-Seite:** Die Zahl-Kacheln filtern die Liste (nochmals antippen = Alles), Kacheln mit 0 sind nicht wählbar, unter «Probleme» und «Warnungen» steht, was zählt.
- **Ehrliche Hinweise:** `/api/today` → `source_reasons` nennt je Quelle `true` oder den Grund: Unraid-Meldungen `no_path`, Systemprotokoll `off` / `no_path` / `no_file` / `unreadable` (Datei nur für root lesbar: PUID=0 setzen, das gibt dem Container mehr Rechte, der Agent liest aber weiterhin nur, oder die Datei für die Gruppe des Agenten lesbar machen), Container `no_path` / `empty` (Hostseite falsch) / `unreadable` (braucht PUID=0), Downloads `not_found` (SABnzbd da, Verlauf fehlt) / `unused`, Name des NAS `missing` / `dir` / `invalid`. `sources` bleibt Ja/Nein wie bisher (`docker` ist `false`, wenn der Ordner fehlt oder leer ist; `docker` und `syslog` bleiben bei `unreadable` `true` wie bis 1.20.4, damit ältere Apps keinen Pfad verlangen, der schon da ist). `/api/info` → `hostname_file`. Ab 1.20.11 zusätzlich `source_hints` (`source_reasons` bleibt wie bisher): `syslog: "journald"` = statt syslog/messages nur /var/log/journal (liest der Agent nicht; Grund dort weiter `no_file`), `unraid: "empty"` = Ordner da, aber weder `unread` noch `archive` (Hostseite muss /tmp/notifications sein; Grund dort weiter `true`).
- **Synology und Co.:** «Heute» liest ohne `syslog` die Datei `messages` (auch mit ISO-Zeit), geschwärzt wie bisher.

### Ab 1.20.4: Härtung
- **Verbindungen:** offene Verbindungen werden je Absender gezählt wie bei den Bremsen (IPv6 je /64, nicht je Adresse); 8 Plätze bleiben für 127.0.0.1/::1 (Docker-Gesundheitsprüfung) frei, andere Absender werden früher abgewiesen.
- **Langsame Anfragen:** Anfragezeile und alle Kopfzeilen müssen insgesamt innerhalb von 15 Sekunden eintreffen (nicht je Lesevorgang), sonst wird die Verbindung geschlossen.
- **Preisdatei:** nur `PRICES_FILE` oder `/config/prices.json`; die Freigaben-Suche braucht die Einstellung `prices_scan_shares=1`. Suchadressen in einer externen Preisdatei gelten nur als `https://`.

### Ab 1.20.3: Härtung
- **ntfy** folgt höchstens einer Weiterleitung, und nur auf denselben Host (gleiches Schema oder http auf https); alles andere schlägt fehl (anderer Port, 303 wird nicht erneut gesendet), der Grund steht ohne Adresse im Log.
- **Datei-Index-Schutz:** Ein Lauf mit 0 Dateien ersetzt nie einen vorhandenen Index (und zählt nicht für die Folge); ein Lauf mit unter 10 % der bisherigen Dateizahl behält den alten Index; ist auch der 3. Lauf in Folge gleich klein (höchstens 10 % neben dem vorigen kleinen Lauf), gilt der neue Index (Platten wirklich ausgebaut).
- **SMART-Helfer** nimmt nur lesende `-d`-Gerätetypen an (die, die `smartctl --scan` meldet, dazu `marvell` und Kombinationen wie `sat+megaraid,3`); schreibende Brückentypen (`jmb39x`, `jms56x`, `intelliprop`) und alles mit `force` werden immer abgelehnt.
- **Preisdatei** (`prices.json` aus einer Freigabe): Links nur als `https://`, eine Zeit `updated` in der Zukunft macht die Datei ungültig, die Altersprüfung gilt 36 Stunden, fehlerhafte Einträge werden ignoriert.

### Ab 1.20.2: Korrekturen und Härtung
- **Eigene Benutzernummer 8099** im Image, in der Unraid-Vorlage und in allen Compose-Dateien (statt 99, 568 oder deiner DSM-Nummer), damit der Agent nicht unter derselben Nummer wie deine anderen Container läuft. Bestehende Installationen behalten ihre gespeicherte Nummer; wer wechselt, dem übergibt der Agent seinen `/config`-Ordner selbst.
- **Schlüssel-Fenster.** Bei der Suche wird der Marker «Schlüssel ausgegeben» nur gesetzt, wenn wirklich mindestens ein Dienst ausgegeben wurde (nicht bei leerer Suche); eine bestehende Installation bekommt ihn weiterhin beim ersten Start nach dem Update. Der Hinweis in der App, auf der Browser-Seite und in der API nennt nach der ersten Ausgabe nur noch die Datei `keys-unlock`; `GET /api/info` zeigt `keys.issued`.
- **Feste Fehlertexte.** Ein interner Fehler antwortet mit `500` und einem festen Text; die Einzelheiten stehen (geschwärzt) nur im Container-Log.
- **ntfy** folgt keinen Weiterleitungen mehr.
- **Leere Felder** in der Unraid-Vorlage (z. B. `PORT`, `INTERVAL`) stoppen den Agenten nicht mehr: Eine leere oder ungültige Zahl gilt als nicht gesetzt.
- **`POST /api/config`** prüft Typen streng (Preisserien, Grössen, `price_country_if_unset`).
- **Browser-Seite:** Warnung, wenn der Token über unverschlüsseltes `http://` eingegeben wird; NAS-Name und Fingerabdruck brechen auf schmalen Handys um.
- **Platten bleiben im Schlaf.** Die `drivetemp`-Sensoren werden nicht mehr alle 30 Sekunden gelesen; die Plattentemperatur kommt alle 5 Minuten und nur von Platten, die seit dem letzten Mal Zugriffe hatten (NVMe immer).
- **`/api/history`:** Rohwerte bis 48 Stunden, bis 8 Tage Mittelwerte je 10 Minuten (gleiche Felder, `bucket_s: 600`), darüber Stundenwerte.
- **Heimnetz-Suche:** alle echten Netzwerkschnittstellen (auch `enp…`, `eno…`, `ovs_eth0`), aber nur private Netze (10.x, 172.16–31.x, 192.168.x).
- **Platten:** ZFS-Volumes (`zd0` …) erscheinen nicht als Platten; «Platte angelaufen» nur für drehende, fest eingebaute Platten (auch Synology `sata1` …); `rotational_speed` wird als `null` weitergegeben, wenn die Platte nichts meldet.
- **Plattenpreise:** Platten unter 1 TB werden als `500GB` gesucht; eine neu beobachtete Serie holt nur die neue Serie; der SABnzbd-Verlauf wird auch unter `apps/` (TrueNAS) und `docker/` (Synology) gefunden; ab 1.20.12 auch in einem eigenen Admin-Ordner (`admin_dir` in `sabnzbd.ini`, z. B. `/config/admin` → `<SAB-Ordner>/admin`; nur innerhalb des SAB-Ordners, die INI wird nur dafür gelesen).
- **Datei-Index:** Ein Lauf, der (fast) keine Dateien fand, behält den alten Index. **Cache-Freigaben** werden im Hintergrund gemessen (die Anfrage liefert den letzten Stand und `measuring`).
- **NAS-Name** statt Container-Kennung, wenn `/etc/hostname` nur lesend nach `/host/etc/hostname` eingebunden ist.
- **Zeitzone des NAS** für Logzeiten, wenn `/etc/localtime` nur lesend nach `/host/etc/localtime` eingebunden ist (richtige Uhrzeit in den Logs, ohne `TZ`).
- Texte nennen den Container «NASlab-Agent»; `HEAT_ALERT_MINUTES` ist dokumentiert.

### Ab 1.20.0: HTTPS, Schlüssel-Fenster, Token erneuern
Grund (Gesamtprüfung 14.11.2026): Der Agent sprach nur HTTP. Wer im selben WLAN mithörte, las den Token und holte über `/api/discover?keys=1` alle Dienst-Schlüssel.

- **HTTPS auf demselben Port (8099).** Das erste Byte einer Verbindung entscheidet (`0x16` = TLS-Handshake → HTTPS, sonst Klartext). Alte Apps (`http://…:8099`) laufen weiter, neue nehmen `https://…:8099`. Kein zweiter Port, keine zweite Freigabe in Docker, Unraid, Router.
- **Eigenes Zertifikat.** Beim ersten Start erzeugt der Agent (mit `openssl`, im Image installiert) ein selbstsigniertes Zertifikat (EC P-256, 10 Jahre, SAN: Hostname, `localhost`, Loopback, gefundene LAN-Adressen und `NZBLAB_TLS_SAN`) nach `/config/tls/agent-cert.pem` und `agent-key.pem` (Rechte 600). Es wird wiederverwendet: der Fingerabdruck bleibt gleich, auch wenn sich die IP ändert. Neu erzeugt wird nur, wenn es in unter 30 Tagen abläuft. Im Bridge-Netz kennt der Container die LAN-Adresse des NAS nicht: sie in `NZBLAB_TLS_SAN` eintragen (nur nötig für Browser; die App prüft den Fingerabdruck).
- **Eigenes Zertifikat verwenden:** `cert.pem` und `key.pem` (PEM, Schlüssel ohne Passwort) nach `/config/tls/` legen; der Agent nimmt sie und fasst sie nie an.
- **Fingerabdruck (SHA-256)** steht beim Start im Log («NZBLab-Agent Fingerabdruck: AB:CD:…»), im Browser-Dashboard (Karte «Agent»), in `GET /api/tls` (ohne Token) und in `/api/health`, `/api/info`.
- **`NZBLAB_HTTP`** (Standard `1` in 1.20: Klartext bleibt für alte Apps in der Übergangszeit). `0` = nur noch HTTPS; Klartext-Verbindungen bekommen eine kurze 403-Antwort. Ohne Zertifikat (z. B. `openssl` fehlt) startet der Agent dann nicht.
- **Schlüssel-Ausgabe im Log.** Das Fenster öffnet sich beim ersten Start, bis einmal Schlüssel ausgegeben wurden (danach nur über `keys-unlock`); jede Ausgabe von Schlüsseln steht mit Absender-Adresse und Anzahl Dienste im Log (nie die Schlüssel).
- **Hinter einem TLS-Proxy.** Meldet der Proxy `X-Forwarded-Proto: http` (Gross-/Kleinschreibung egal), gilt die Anfrage für Schlüssel und Token erneuern als unsicher (403). Der Kopf dient nur zum Verbieten, nie zum Erlauben.
- **Zertifikat-Fallen.** `NZBLAB_TLS_SAN`-Einträge mit `%` (Zonen-Kennung) oder Link-lokale Adressen werden mit Warnung übersprungen. Lässt sich ein eigenes `cert.pem`/`key.pem` nicht laden, steht eine laute Warnung im Log und der Agent nimmt das selbst erzeugte Zertifikat. Ist TLS aus, steht eine Warnzeile im Log (`tls: false`).
- **Empfehlung:** `NZBLAB_HTTP=0` (nur HTTPS), sobald alle Apps auf 2.77 oder neuer sind; Standard bleibt vorerst `1`. / Recommended: set `NZBLAB_HTTP=0` once all apps are on 2.77+; the default stays `1` for now.
- **Schlüssel nie über HTTP.** `GET /api/discover` mit Schlüsseln (`keys=1`, auch ohne Angabe) antwortet über Klartext mit `403 {"error": "keys_need_tls"}`. `keys=0` (nur zählen) bleibt über beide Wege offen.
- **Schlüssel-Fenster.** Schlüssel gibt es nur 30 Minuten nach dem Start des Agenten, danach `403 {"error": "keys_locked", "hint": "…"}`. Wieder öffnen (10 Minuten): solange noch nie Schlüssel ausgegeben wurden, Container neu starten (dann wieder 30 Minuten); danach (ab 1.20.1, Marker `/config/keys-issued`) nur noch auf dem NAS die leere Datei `keys-unlock` in `/config` anlegen (der Agent löscht sie beim nächsten Abruf). Ein Token allein entsperrt bewusst nie: sonst nützte die Sperre gegen einen gestohlenen Token nichts. `DISCOVER_KEYS=0` bleibt «nie», neu `DISCOVER_KEYS=always` = ohne Fenster (altes Verhalten, für Fortgeschrittene, weiterhin nur über HTTPS).
- **Token erneuern:** `POST /api/token/rotate` (Token nötig, nur über HTTPS) erzeugt einen neuen Zufalls-Token (`secrets.token_urlsafe(32)`), schreibt ihn atomar nach `/config/token.txt` (Rechte 600) und antwortet damit; der alte Token ist sofort ungültig. Über HTTP `403 tls_required`. Zusätzlich nur bei offenem Schlüssel-Fenster (30 Min. nach dem Start oder 10 Min. nach der Datei `keys-unlock`), sonst `403 keys_locked` mit Hinweis: ein gestohlener Token kann den Besitzer so nicht aussperren. Jede Erneuerung (auch abgelehnte) steht mit der Absender-Adresse im Log, nie der Token. Ist der Token per `NZBLAB_AGENT_TOKEN` fest gesetzt: `409 token_fixed` («Token ist in der Vorlage fest eingetragen»). Höchstens 5 Aufrufe pro Minute und Absender; falsche Tokens zählen in der gewohnten Bremse.
- Neu: `GET /api/keys/status` (mit Token), `features`: `tls`, `token_rotate`, `keys_window`; `api_level` 17; `/api/info` mit `tls`, `fingerprint`, `http`, `secure`, `keys`.
- Gesundheitsprüfung des Images: `python3 nzblab_agent.py --healthcheck` (HTTPS, sonst HTTP).

### Ab 1.15.0: Neustarts, Plattentemperaturen, Netz, SMART, Backups, RAID, Logs

**Versionen:** `/api/info` liefert `api_level` (15 für 1.15.0) und `features`. Die App vergleicht `api_level` mit ihrem
Minimum und zeigt «neuer Agent verfügbar». Der Agent aktualisiert sich **nie selbst**: neue Version = Image neu holen
(Unraid «update ready», Compose `docker compose pull && docker compose up -d`).

Immer an (nur lesen, nichts Neues einzubinden):

- **Neustarts:** beim Start und jede Minute `btime` aus `/proc/stat` und `/proc/uptime`. Neu gespeichert, wenn die
  Betriebszeit kleiner ist als zuletzt gesehen oder das System erst nach dem letzten Lebenszeichen des Agenten gestartet ist.
  `previous_uptime_s` = zuletzt gesehene Betriebszeit davor (war der Agent vorher gestoppt: Mindestwert). Ob ein Neustart
  geplant war, weiss der Agent nicht (`planned: "unknown"`). 2 Jahre.
- **Plattentemperatur pro Gerät:** alle 5 Minuten aus drivetemp (SATA) bzw. nvme-hwmon, mit SMART auch von Platten ohne
  hwmon. Rohwerte 2 Tage, danach Stundenwerte (Mittel, Tief, Hoch) für 400 Tage.
- **RAID/Pools:** mdadm aus `/proc/mdstat` (ausgefallen, Resync/Recovery mit Prozent), ZFS aus `/proc/spl/kstat/zfs/<pool>/state`
  (ohne `zpool`; gibt es `zpool` im Container, wird es gefragt, sonst `unavailable`), Btrfs aus `/sys/fs/btrfs` (Profile,
  fehlende Geräte, Fehlerzähler). Unraid-Array weiter über `/api/array`.
- **Netz/Latenz** (`NZBLAB_NET=0` schaltet aus): jede Minute (`NZBLAB_NET_INTERVAL`) je 3 TCP-Verbindungsaufbauten zum Router
  (Standard-Gateway des NAS, Port `NZBLAB_NET_GATEWAY_PORT` = 53; eine Ablehnung zählt auch als Antwort) und zu
  `NZBLAB_NET_TARGET` (Standard `1.1.1.1:443`). Gespeichert: Median in ms und Verlust in %. Kein ICMP, keine Rechte nötig,
  es werden keine Daten gesendet (nur Verbindungsaufbau und sofort schliessen).
- **Backups** (best effort): Ordner in `NZBLAB_BACKUP_PATHS` (Komma, Pfade im Container, nur lesend eingebunden) und
  Suche unter `/host/mnt/user` bzw. `/host/fs` (`NZBLAB_BACKUP_AUTO=0` schaltet sie aus): oberste Ebene jeder Freigabe, darunter
  nur Ordner mit Backup-Namen (backup, restic, borg, kopia, sicherung, rsync …), höchstens 3 Ebenen, alle 6 Stunden.
  restic (`config` + `snapshots/` + `data/` + `keys/`): neueste Datei in `snapshots/`; borg (`README`): Zeit von
  `index.N`/`hints.N`; Kopia (`kopia.repository.f`): neueste Index-/Metadaten-Blobs. Die Werkzeuge werden nie gestartet, verschlüsselte
  Inhalte nie gelesen. Log-Dateien (rsync, cron-Skripte): letzte Erfolgszeile (`sent … bytes received`, `total size is`,
  `backup completed` …) und letzte Fehlerzeile (gefiltert wie die Logs). Was sich nicht bestimmen lässt, ist `null`.

Freiwillig (eigener Compose-Block in `docker-compose.yml`):

| Block | Schalter | Liest | Braucht |
|---|---|---|---|
| S SMART | `NZBLAB_SMART=1` (`NZBLAB_SMART_MINUTES`, Standard 60) | `smartctl --scan` und `smartctl --json -a -n standby` pro Platte: Modell, Seriennummer, Betriebsstunden, neu zugewiesene, instabile und nicht korrigierbare Sektoren, CRC- und Medienfehler, Verschleiss, Temperatur. Nie Selbsttests, nie Schreiben, schlafende Platten bleiben schlafen | `devices:` jede Platte, `cap_add: SYS_RAWIO` (NVMe zusätzlich `SYS_ADMIN`), Start als root mit PUID (nicht `user:`) |
| L Logs | `NZBLAB_LOGS=1` | (auch «Heute» braucht den Schalter, ab 1.18.0, geschwärzt) Fehler-/Warnzeilen der letzten Stunden aus `syslog`, `messages`, `kern.log`, `daemon.log` (Textdateien; journald-Binärdateien nicht) | `/var/log:/host/log:ro` |
| N Heimnetz | `NZBLAB_LAN=1` (Standard aus, ab 1.18.0) | Geräteliste des Heimnetzes: alle 30 Min ein leeres UDP-Paket an jede Adresse des /24-Netzes, ARP-Tabelle, Reverse-DNS, Push bei neuen Geräten. Router/IDS können das als Port-Scan melden | `/proc:/host/proc:ro` (oder Host-Netz) |
| B2 Backups | `NZBLAB_BACKUP_PATHS` | Repository-Ordner (nur Dateinamen und -zeiten) und Log-Dateien | die Pfade `:ro`, z. B. unter `/host/backup/<Name>` |

**SMART und Rechte:** smartctl braucht root und `CAP_SYS_RAWIO`. Damit der Agent selbst trotzdem ohne Rechte läuft, startet
er (als root gestartet, `NZBLAB_SMART=1`) vor dem Wechsel auf PUID einen kleinen Helfer-Prozess, der root bleibt und über ein
privates Socket-Paar nur zwei Befehle annimmt (`--scan`, `-a -n standby` für Gerätenamen wie `/dev/sda`, `/dev/nvme0`).
Der Agent selbst verliert beim Wechsel auf PUID alle Capabilities. Gruppen-IDs für `/dev` sind darum nicht nötig. Mit
`user:` im Compose (Linux-Einzeldatei) gibt es keinen root-Start: SMART meldet dann einen Rechtefehler (Docker gibt
Nicht-root-Prozessen kein `SYS_RAWIO`, auch nicht mit `group_add: [disk]` = GID 6). Image: `smartmontools` aus Alpine,
rund 3 MB; ohne `NZBLAB_SMART=1` wird es nie gestartet. Mit dem alten Setup (offizielles `python:3.12-alpine`, Code
eingebunden) fehlt smartctl: `/api/smart` meldet «smartctl fehlt im Image».

**Datenschutz der Logs:** Vor der Antwort entfernt der Agent IPv4/IPv6-, MAC- und E-Mail-Adressen, Tokens, Schlüssel und
Passwörter (`key=…`, `password: …`, `Bearer …`, `user:pass@`), Benutzernamen (`user …`, `for invalid user …`),
Heimordner (`/home/<user>`), Datei- und Ordnernamen unter den Freigaben (`/mnt/user/<Freigabe>/…`) und lange Zufallsketten.
Gleiche Meldungen werden zu einer Zeile mit Anzahl. Der Agent schickt Logs nie von selbst irgendwohin; nur die App holt
sie mit Token.

**Weitere Schalter:** `NZBLAB_BIND` (Standard `0.0.0.0`; z. B. die LAN-Adresse oder `127.0.0.1` hinter einem Proxy, IPv6 `::`),
`NZBLAB_AUTH_FAILS` (Token-Bremse, Standard 10 pro Minute).

**Gesundheitsprüfung:** Der `HEALTHCHECK` im Image fragt `/api/health`: Er schlägt auch fehl, wenn die Messschleife hängt
(letzte Messung älter als 2 Intervalle + 15 s). `/api/ping` bleibt billig und ändert sich nicht im Verhalten.

**Getestete Architekturen:** Das Image wird für amd64 und arm64 gebaut (GitHub Actions, Smoke-Test auf amd64). Im Dauereinsatz:
Unraid 7.x (amd64). 1.15.0 ist mit den Tests und einem Probelauf auf Unraid (amd64) geprüft, noch nicht als Image. arm64 (Raspberry Pi 4/5 mit 64-Bit-System) wird gebaut, aber nicht auf echter
Hardware geprüft; 32-Bit-ARM (armv7) gibt es nicht.

### Ab 1.16.0: Dienste finden («Alles in einer Minute verbunden»)

`GET /api/discover` (nur mit Token) sucht **nur lesend** in den appdata-Ordnern nach bekannten Diensten und liest ihre
API-Keys aus den Einstellungsdateien. Die App kann damit «7 Dienste gefunden, alle verbinden?» anbieten. Der Ordnername ist
egal (`binhex-sonarr`, `sonarr`, `tv4k` …), erkannt wird über den Inhalt und den Namen.

**Standard an.** `DISCOVER_KEYS=0` schaltet das Auslesen der Schlüssel aus: Der Endpunkt meldet dann nur, welche Dienste
es gibt (`apiKey: null`, `code: "keys_off"`), `features` enthält nur `discover`, nicht `discover_keys`.

| Dienst (`service`) | Datei | Gelesen | Port ohne Angabe |
|---|---|---|---|
| `sonarr`, `radarr`, `prowlarr` | `config.xml` | `ApiKey`, `Port`, `SslPort`/`EnableSsl`, `UrlBase`; Typ aus `<InstanceName>`, sonst Ordnername, sonst Standard-Port | 8989, 7878, 9696 |
| `sab` (SABnzbd) | `sabnzbd.ini` | `[misc]` `api_key`, `port`, `https_port`/`enable_https`, `url_base` | 8080 |
| `tautulli` | `config.ini` | `[General]` `api_key`, `http_port`, `http_root`, `enable_https` | 8181 |
| `seerr` (`variant` overseerr, jellyseerr, seerr) | `settings.json` | nur `main.apiKey` | 5055 |
| `plex` | `Preferences.xml` im Ordner «Plex Media Server» | **nichts**: die Datei wird nie geöffnet (Konto-Token) → «Token selbst eintragen» | 32400 |
| `jellyfin` (`variant` jellyfin, emby) | `network.xml` (oder Ordnername) | `InternalHttpPort`, `BaseUrl`, `EnableHttps`; ein API-Key steht in keiner Datei → «in der Weboberfläche erstellen» | 8096 |

Lidarr, Readarr, Whisparr und andere Dienste werden nicht gemeldet.

**Wo gesucht wird:** `DISCOVER_ROOTS` (Container-Pfade, Komma), sonst ab 1.21 alles Folgende (Gross/Klein egal, jeder gefundene
Ordner zählt): `appdata`, `apps` und `docker` unter `<FILES_ROOT>` (Unraid `/mnt/user` → `/host/mnt/user`, TrueNAS eigene Datasets wie in
`compose/truenas.yml`, Synology `/volume1/docker`), dieselben Namen in jedem weiteren Pool, der als `/host/mnt/<Pool>` eingebunden ist, unter `/host/fs`
(Linux) auch `stacks` und `compose`, ab 1.21.1 auch eine Ebene tiefer (`/host/fs/<Name>/appdata` usw., z. B. `/srv/appdata` mit der
Linux-Vorlage `/srv:/host/fs/data:ro`; keine tiefere Suche, Verweise nur innerhalb von `/host/fs`), und die TrueNAS-Katalog-Apps in
`/host/ix-apps` (die TrueNAS-Vorlage bindet `/mnt/.ix-apps/app_mounts` dort nur lesend ein; ab 1.21.1 zählt der Ordner nur, wenn
mindestens eine App darin liegt). Mehr unter «Eigene Ordner» weiter oben. Der Agent hat kein `docker.sock` und braucht keins.

**Grenzen und Sicherheit:**

- höchstens 3 Ordner-Ebenen unter jedem Container-Ordner, 3000 Einträge pro Container-Ordner (über alle Ebenen), 500 Ordner
  unter jeder Wurzel (gleiche Ordnernamen unter einer zweiten Wurzel zählen nur einmal); grosse Datenordner (Cache, Logs,
  Backups, MediaCover, Metadata, Datenbank-Ordner wie `pgdata`, `mysql`, `model-cache` …) und versteckte Ordner werden nicht
  betreten; Postgres-/MariaDB-Container werden ganz übersprungen
- höchstens rund 8 Sekunden Suchzeit (App-Zeitlimit 10 s), danach kommt, was bis dahin gefunden wurde, mit `partial: true`; die
  Antwort ohne Schlüssel (`?keys=0`) merkt sich der Agent 60 Sekunden
- `partial: true` heisst ab 1.16.1: Zeitbudget oder Ordnerzahl erreicht, oder ein Ordner, der nach einem bekannten Dienst
  aussieht, wurde abgebrochen, bevor seine Einstellungsdatei gefunden war. Ein abgebrochener fremder Ordner (z. B. Nextcloud
  `data`) zählt nicht mehr
- Symlinks werden nie verfolgt (Ordner nicht, Dateien nicht: `O_NOFOLLOW`), nur normale Dateien bis 1 MB
- eine Ausnahme ab 1.20.9: Ist der Wurzelordner selbst (`appdata`, `apps`, `docker` unter `/host/mnt/user`) eine exklusive Unraid-Freigabe, also ein Verweis auf `/mnt/<pool>/…`, nimmt der Agent `/host/mnt/<pool>/…` oder einen Eintrag aus `CACHE_ROOTS` (nur Ziele unter `/mnt/`, nie andere Pfade)
- ab 1.20.10 gilt dasselbe für Datenfreigaben ganz oben in `/host/mnt/user` im Datei-Index (Suche, Grössen, Duplikate); tiefer liegende Symlinks werden weiterhin nie verfolgt
- XML mit `DOCTYPE`/`ENTITY` wird nicht ausgewertet; Schlüssel nur, wenn sie wie ein Schlüssel aussehen (16–128 Zeichen
  `A-Z a-z 0-9 _ - + / =`)
- Antwort nur mit diesen Feldern, keine anderen Dateiinhalte (Passwörter, Plex-Token, Usenet-Zugänge bleiben liegen), kein
  Pfad ausser dem Ordnernamen; `Cache-Control: no-store`
- höchstens 10 Abrufe pro Minute (für alle zusammen), danach `429` mit `Retry-After`; falsche Tokens bremst weiterhin die
  Token-Bremse
- Schlüssel stehen nie im Log, auch nicht im Fehlerfall (`500 {"error": "Suche fehlgeschlagen"}` ohne Einzelheiten), nicht
  in «Heute», im Verlauf oder in der Weboberfläche
- liest der Agent als PUID 8099 einen Ordner oder eine Datei nicht: `code: "unreadable"` (ab 1.16.1 auch für nicht lesbare
  Ordner, wenn der Ordnername nach Sonarr, Radarr, Prowlarr, SABnzbd, Tautulli, Seerr, Plex, Jellyfin oder Emby aussieht), Abhilfe PUID=0
- Tautulli wird nur erkannt mit Abschnitt `[PMS]` in `config.ini` oder «tautulli» im Ordnernamen (ab 1.16.1; Headphones,
  LazyLibrarian, Mylar & Co. haben auch `[General] http_root`, sind aber keine); Emby und Jellyfin vor 10.9 lesen den Port aus
  `system.xml` (`HttpServerPortNumber`)
- `?keys=` akzeptiert `0`, `false`, `no`, `off`, `nein` (ab 1.16.1, wie die Umgebungsvariablen); `keys` in der Antwort zeigt, ob
  wirklich Schlüssel mitkommen

**Antwort:**

```json
{"available": true, "keys": true, "partial": false, "at": 1762500000,
 "ports_note": "Ports stammen aus den Einstellungsdateien und gelten im Container; …",
 "services": [
  {"service": "sonarr", "folder": "binhex-sonarr", "port": 8989, "ssl": false, "urlBase": "", "apiKey": "<32 Zeichen>",
   "code": "ok", "note": "Schlüssel gefunden", "portSource": "config"},
  {"service": "radarr", "folder": "radarr", "port": 9899, "httpPort": 7878, "ssl": true, "urlBase": "/radarr",
   "apiKey": "<32 Zeichen>", "code": "ok", "note": "Schlüssel gefunden", "portSource": "config"},
  {"service": "plex", "folder": "plex", "port": 32400, "ssl": false, "urlBase": "", "apiKey": null,
   "code": "plex_token", "note": "Gefunden; Plex-Token selbst eintragen …", "portSource": "default"}]}
```

`code`: `ok`, `keys_off`, `plex_token`, `jellyfin_key`, `emby_key`, `unreadable`, `broken` (Datei kaputt oder ohne gültigen
Schlüssel). `port` ist bei SSL der HTTPS-Port, `httpPort` dann der unverschlüsselte. **Wichtig:** Die Ports gelten im
Container. Im Bridge-Netz kann Docker sie am NAS anders abbilden (z. B. 8989 → 18989); das muss die App über die
Containerliste des NAS (Portzuordnung) lösen. `partial: true` = eine Grenze wurde erreicht (siehe oben).

**Teststand:** nur mit erfundenen Testdaten geprüft (`test_fixtures/discover/`, Unit-Tests), **noch nicht gegen echte appdata**
und nicht auf echtem Unraid.

### Ab 1.19.0: Host-Prüfung, knappe Token-Fehler, Bremse je /64

Gleiche Schnittstelle (`api_level` 16). Geändert:

- `/api/ping` und `/api/health` antworten nur, wenn der Host-Header eine IP-Adresse, `localhost`, ein Name ohne Punkt oder ein
  Heimnetz-Name (`.local`, `.lan`, `.home.arpa`, `.internal`, `.localdomain`, `.ts.net` für Tailscale) ist, sonst `403` (gegen DNS-Rebinding).
  Weitere Namen (ZeroTier, WireGuard, eigene Domain): `NZBLAB_HOSTS=nas.example.org,.vpn.example.net` (kommagetrennt, exakt oder mit
  führendem Punkt als Endung). `/api/ping` nennt
  `version` nur mit gültigem Token; `ok`, `api_level`, `config_persistent` und `sampling_ok` bleiben ohne Token.
- `503` bei unbrauchbarer `token.txt`: nach aussen nur `{"error": …, "token_error": "<code>"}` (`short`, `simple`, `chars`, `empty`,
  `corrupt`, `unreadable`, `unwritable`). Länge, Pfad und Fehlertext stehen nur im Log des Containers
  (auch nicht für `127.0.0.1`, weil ein Reverse-Proxy im Host-Modus Internet-Verkehr als 127.0.0.1 weiterreicht).
  `/api/hello` nennt keine Version mehr. `NZBLAB_HOSTS` weist zu breite Einträge (`*`, `.com`) mit Warnung ab.
- **Token-Bremse:** IPv6-Absender zählen je /64 (Token-Bremse und `/api/hello`). Der richtige Token wird weiterhin nie gebremst.
  Ein selbst gewählter Token (`NZBLAB_AGENT_TOKEN`) wird beim Start im Log als weniger sicher als ein zufälliger gemeldet
  (Regel wie bisher: mindestens 32 Zeichen, mindestens 8 verschiedene).
- **ntfy:** Programm- und Container-Namen («Meiste Last») stehen nur in Meldungen an einen ntfy-Server im Heimnetz (private IP oder
  lokaler Name) oder mit `NZBLAB_NTFY_ALL=1` / `NZBLAB_NTFY_NAMES=1` (eigener Server unter eigener Domain). Ein ungültiger
  `NTFY_URL` (nötig: `https://server/thema`, Thema 8–64 Zeichen) wird mit Warnung im Log ignoriert, ntfy bleibt aus.
- Synology-Vorlage läuft nicht mehr als root (siehe oben).

### Ab 1.18.0: Korrekturen aus dem Sicherheits-Audit vom 12.11.2026

Gleiche Schnittstelle (`api_level` 16), neue Felder nur ergänzend (alte Apps lesen sie nicht). Geändert:

- **Heimnetz-Suche ist standardmässig aus (`NZBLAB_LAN=1` schaltet sie ein).** Eingeschaltet schickt der Agent alle 30 Minuten
  ein leeres UDP-Paket (Port 9) an jede Adresse jedes /24-Netzes aus der ARP-Tabelle des NAS, damit die Geräteliste sich füllt,
  fragt per Reverse-DNS nach Namen neuer Geräte und meldet neue Geräte (Name, IP, MAC) per Push, wenn eine ntfy-Adresse gesetzt
  ist. Router oder Einbruchserkennung können das als Port-Scan melden. Aus: kein Paket, keine Geräteliste. `/api/info` meldet
  `lan_enabled`, `/api/devices` meldet `enabled` und `reason: "off"`; `POST /api/devices/scan` antwortet `202` mit `started: false`.
  Die App zeigt dann «LAN-Scan aus» statt eines Fehlers.
- **«Heute» (`/api/today`) liefert Syslog-Zeilen nur noch mit `NZBLAB_LOGS=1`**, dann mit derselben Schwärzung wie `/api/logs`
  (IP, MAC, Benutzer, E-Mail, Pfade, Geheimnisse). Ohne den Schalter: keine Syslog-Inhalte, `sources.syslog` ist `false`.
- **Besitzer von `/config`:** Der Agent ändert den Besitzer rekursiv nur, wenn `/config` leer ist oder auf der obersten
  Ebene nur eigene Einträge liegen (die Markierungsdatei `.nzblab-agent-config` allein genügt nicht) (`token.txt`, `settings.json`, `history.db`, `files.db`,
  `devices.db`, `crashes/`, `prices-*.json`). Liegen fremde Dateien darin (z. B. ganzes `appdata` eingebunden), ändert er nichts an
  ihnen, besitzt nur seine eigenen Einträge um und warnt laut im Log. Eigenen Unterordner nehmen: `/mnt/user/appdata/nzblab-agent`.
- **Warnung statt stilles root:** Kann der Agent `/config` nicht an `PUID` geben (NFS mit root_squash, ACLs, fremde Dateien), läuft er
  weiter als root und meldet das in `/api/info` unter `warnings` (`running_as_root`) und im Log.
- **Token-Bremse:** Ein richtiger Token wird nie gebremst, auch wenn von derselben Adresse (Proxy, Docker-Gateway) falsche kamen.
  Falsche Tokens bleiben nach 10 Fehlversuchen pro Minute 5 Minuten gesperrt.
- **Vorlagen:** `/var/log` und `/var/lib/docker/containers` sind nicht mehr vorausgefüllt (Syslog nur mit `NZBLAB_LOGS=1`; die
  Container-Ordner enthalten die Umgebungsvariablen aller Container, der Agent behält nur die Namen). Neue Variable `NZBLAB_LAN`.

- **ntfy nur noch für Kritisches (Standard).** Der Agent schickt per ntfy nur noch: Platte ausgefallen oder neue Lese-/Schreibfehler,
  Array gestoppt, CPU über der kritischen Grenze (`HEAT_ALERT_C`, Standard 95 °C, während `HEAT_ALERT_MINUTES`, Standard 5 Minuten). Ntfy ist der Notfall-Weg, wenn
  das Handy schläft; die App meldet den Rest. **Info-Meldungen** (günstige Platten, neue Geräte im Heimnetz, «wieder normal») kommen
  per ntfy nur noch mit **`NZBLAB_NTFY_ALL=1`** (Standard `0`). In «Heute» in der App erscheinen sie unverändert. Dieselbe Sache
  höchstens 1× in 24 Stunden, ausser sie wird schlimmer (mehr Fehler, heisser); eine Entwarnung hebt die Sperre auf (Entwarnung selbst:
  nur mit `NZBLAB_NTFY_ALL=1`, ohne Ton). Die Sperre liegt im Speicher und gilt bis zum Neustart. `/api/info` meldet `ntfy_all`.
- **Log-Schwärzung:** Benutzernamen in PAM-/sshd-Zeilen («authentication failure for bob from …», «Accepted … for bob from …»,
  «user bob», `logname=`, `ruser=`, `rhost=`) werden geschwärzt; «login failed for user=bob» lässt «failed» stehen.

**Genau wie dokumentiert, was den Server verlässt:** TCP-Verbindung zum Router (Port 53) und zu `1.1.1.1:443` einmal pro Minute
(Netz-Messung, `NZBLAB_NET=0` schaltet aus); Speedtest zu `speed.cloudflare.com` (25 MB Download, 10 MB Upload) nur auf Knopfdruck;
Preisabruf einmal pro Tag, sobald ein Land gesetzt ist (`PRICE_COUNTRY` oder durch Öffnen der Preis-Seite in der App, die das Land
des Handys einmal übergibt), die Suchbegriffe enthalten die eigenen Plattenmodelle; Push an die selbst gesetzte ntfy-Adresse.
Ohne Token antworten nur die Seite `/`, `/api/ping`, `/api/health`, `/api/hello` (Signatur, kein Token) und `/api/prices/watch`
(nur Heimnetz); alles andere braucht den Token. Der Zugriff läuft unverschlüsselt über HTTP: nur im vertrauten Heimnetz oder über
VPN beziehungsweise einen Reverse-Proxy mit TLS benutzen.

### Ab 1.17.0: Grenzwerte, Synology-Plattennamen, Mover-Stand aus dem Protokoll

Gleiche Schnittstelle (`api_level` 16), drei Ergänzungen:

- **`limits` in `/api/now`:** Grenzwert je Sensor laut hwmon (`temp*_crit`, sonst `temp*_max`, nur 40–150 °C). Die App
  nimmt daraus die Grenze der CPU (vor der Hersteller-Tabelle); fehlt der Wert, bleibt alles wie vorher.
- **Synology DSM 7:** Platten heissen dort `sata1…`, `sas1…` oder `usb1…` statt `sda`. Der Agent erkennt diese Namen jetzt bei
  Plattenzugriffen (`disks`, `disk_rw`, Platten-Wecker), Plattentemperaturen (`/api/disktemps`) und als SMART-Gerät
  (`/dev/sata1`). Nur mit erfundenen Testdaten geprüft, noch nicht auf einem echten Synology.
- **`mover` in `/api/logs`** (nur mit `NZBLAB_LOGS=1` und eingebundenem `/var/log`): letzter Mover-Start und letztes Ende aus
  syslog/messages (`{"state": "running"|"finished"|null, "started": t, "ended": t}`, Start ohne Ende höchstens 12 Stunden
  alt). Die App meldet «Mover hängt» nur, wenn das Protokoll den Lauf noch offen zeigt und 30 Minuten nichts verschoben wurde;
  ohne Protokoll bleibt es eine beschriftete Schätzung. Keine Dateinamen, keine Pfade.

**Teststand:** Unit-Tests mit Testdaten (`test_agent.py`); nicht auf echtem Unraid oder Synology geprüft. Sicherheits-Audit und
Code-Review des Diffs seit 1.16.2 am 11.11.2026: zwei kleine Fehler behoben (Grenzwert: `max`, wenn `crit` unbrauchbar ist;
Mover: doppelte Startzeile in syslog und messages setzt das Ende nicht zurück).

### Ab 1.16.1: Korrekturen aus Sicherheitsaudit und Code-Reviews

Gleiche Schnittstelle (`api_level` 16). Geändert:

- **Token:** `NZBLAB_AGENT_TOKEN` und `token.txt` unter 32 Zeichen (oder mit Leer-/Steuerzeichen) lehnt der Agent mit klarer
  Meldung im Log und `503`/`token_error` ab (nie mit dem Token im Log); `token.txt` wird mit `O_NOFOLLOW` geöffnet.
- **`/api/crashes`:** nur noch mit Token, auch vom NAS selbst (Audit Lauf 2: ein Reverse-Proxy auf dem NAS ohne
  Weiterleitungs-Kopf sah sonst wie Loopback aus); alle Felder werden beim Speichern geschwärzt, kurze Felder auf 200 Zeichen gekürzt.
- **Toppreise:** `og:title` wird auf 500 Zeichen gekappt und linear geteilt (keine quadratische Regex mehr).
- **Dienste finden:** Tautulli-Erkennung strenger, `partial` nur noch bei abgeschnittenem Dienst-Ordner, Datenbank-Ordner
  übersprungen, `unreadable` auch für nicht lesbare Ordner, Zeitbudget 8 s, 60-s-Zwischenspeicher ohne Schlüssel, `?keys=0|false|no|off`
  mit ehrlichem `keys`, Emby-/Jellyfin-Port aus `system.xml`.

### Ab 1.16.1: Härtung (Audit Lauf 2)

- **Kopfzeilen:** Alle Antworten (JSON und Fehlerseiten wie `501` für `HEAD`) mit `Cache-Control: no-store`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY` und
  `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` (die Browser-Seite behält ihre eigene CSP und
  `no-cache`). Server-Kopf ohne Python-Version.
- **Browser-Seite:** CSP ohne `'unsafe-inline'` für Skripte; erlaubt ist nur der SHA-256 des eigenen Skripts (beim Start aus
  `web.html` berechnet). Stile bleiben `'unsafe-inline'` (Balken und Farben über `style="…"`; alle Daten laufen durch `esc()`).
  `X-Frame-Options: DENY`.
- **Token:** zusätzlich mindestens 8 verschiedene Zeichen (`aaaa…`, `1234…` sind trotz 32 Zeichen leicht zu erraten).
- **`/api/hello`:** höchstens 30 Anfragen pro Minute und Absender (danach `429` mit `Retry-After`; die App wertet das als
  «nicht erkannt», nicht als «fremdes Gerät»). Der Beweis bleibt `HMAC-SHA256(Token, "nzblab-hello:" + Nonce)`: Eine langsame
  Ableitung (PBKDF2/scrypt) würde alle bisherigen App-Versionen brechen (sie rechnen genau diesen Wert) und hilft nur, wenn der
  alte Beweis ganz wegfällt. Schutz gegen Offline-Raten sind darum die Mindestlänge, die Zeichenvielfalt und der zufällige
  Standard-Token (192 Bit).
- **Verbindungen:** höchstens 32 gleichzeitig offene Verbindungen je Absender und 256 insgesamt (`NZBLAB_MAX_CONN_PER_IP`,
  `NZBLAB_MAX_CONN`); halbe Anfragen (Slowloris) belegen so nicht beliebig viele Fäden. Token-Bremse räumt höchstens einmal
  pro Sekunde auf.
- **Sammler:** `README` in Backup-Ordnern nur die ersten 300 Bytes, kaputtes UTF-8 bricht die Backup-Suche nicht mehr ab;
  E-Mail-Regel beim Schwärzen linear, Logzeilen vor dem Schwärzen auf 4000 Zeichen gekürzt; Geräteliste: höchstens 64 neue
  Geräte je Suchlauf (der erste Suchlauf übernimmt alle, ohne Meldung), 5 Einzelmeldungen plus eine Sammelmeldung, höchstens 2000 Geräte, Namen nur druckbar (253 Zeichen);
  Syslog-Zeilen für «Heute» werden geschwärzt (key=wert, Bearer, Cookie …); Cookie-Zeilen werden ganz geschwärzt.
- **/config:** neue Dateien nur noch für den Agenten lesbar (`umask 077`: Datei-Index, Verlauf, Absturzberichte).
  Bestehende Dateien behalten ihre Rechte.
- **Container:** Vorlagen (Compose, TrueNAS, Synology, Unraid) mit `cap_drop: ALL` und nur `CHOWN`, `DAC_OVERRIDE`, `FOWNER`,
  `SETUID`, `SETGID` (Start als root für `/config`, dann Wechsel auf PUID ohne Rechte), dazu wie bisher `read_only`,
  `no-new-privileges`. SMART braucht zusätzlich `SYS_RAWIO`. Kein `USER` im Dockerfile: bestehende Installationen besitzen
  `/config` noch als root, und der SMART-Helfer braucht root. Basis-Image per Digest festgenagelt.
- **Workflow:** Rechte nur im Job (`contents: read`, `packages: write`), Actions auf Commit-SHA, Checkout ohne gespeicherte
  Zugangsdaten, kein `pull_request_target`; das Image wird zuerst lokal gebaut und mit den Rechten der Vorlagen getestet,
  erst dann werden Versions-Tag und `latest` hochgeladen. Der Token wird im Log nie ausgegeben.

### Ab 1.16.1: Audit Restteile

- **WireGuard:** Konfiguration höchstens 256 KiB je Datei gelesen; Kommentare oder `NAME`-Felder, die nach Schlüssel aussehen
  («Private Key», «Preshared», «PSK», lange Base64-Folge; «Mein privater Laptop» bleibt ein Name), werden nie Peer-Namen; Fehler beim Auswerten melden nur `reason: "error"`
  ohne Text. Private und Preshared Keys verlassen den Agent wie bisher nie.
- **Doppelte Dateien:** Teil-Prüfsummen nur für echte Dateien innerhalb der Freigaben (`O_NOFOLLOW`, kein Symlink, keine Pipe,
  die `open()` sonst für immer blockierte); solche Einträge gelten als nicht lesbar.
- **Auslöser:** Speedtest und Test-Push höchstens einmal gleichzeitig (sonst `409` «läuft schon»); Gerätesuche und
  Index-Neuaufbau prüfen und setzen «läuft» in einem Schritt, ein zweiter Auslöser antwortet `202` mit `started: false`.
- **Preise:** nur `https` auf öffentliche Adressen, auch bei Weiterleitungen (höchstens 5; nie ins Heimnetz, Loopback,
  Link-local, CGNAT, auch nicht über NAT64 oder IPv4 in IPv6; DNS-Fehler = blockiert); Seite höchstens 4 MB in 60 Sekunden; Links aus fremden Seiten nur `https://`.

**Bestehende Installationen:** Nichts muss geändert werden. Wer einen eigenen Token mit weniger als 8 verschiedenen Zeichen
gesetzt hat, bekommt `503` mit Grund und muss ihn ersetzen (oder leer lassen). Wer `/api/crashes` von Hand ohne Token
abgefragt hat: `curl -H "Authorization: Bearer $(cat /config/token.txt)" http://127.0.0.1:8099/api/crashes`. Die neuen
Container-Rechte gelten nur für neue Vorlagen; eigene Compose-Dateien und gespeicherte Unraid-Vorlagen bleiben, wie sie sind
(freiwillig übernehmen: die Zeilen `cap_drop`/`cap_add` bzw. die «Extra Parameters» aus der neuen Vorlage).
