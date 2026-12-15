"""Agent 1.21 (Paket A0 + A): Wächter-Matrix «gleiche Lage, gleiche Antwort» für vier NAS-Typen.

Je Lage baut FakeNas einen Scheinbaum (Container-Seite plus Einhängelisten) auf, lenkt die Pfade des Agenten darauf um und fragt
den echten Handler (Server115). Geprüft werden drei Regeln:
- Regel 1: /api/today, /api/appdata, /api/discover und /api/files/status sagen dasselbe über appdata/apps/docker.
- Regel 2: gleiche Lage gibt gleiche Antwort (Unraid = TrueNAS = Synology = Linux), nach dem Normalisieren.
- Regel 3: kein Hinweisfeld nennt, was schon eingebunden ist; Pool-Namen nur [A-Za-z0-9._-]; nie /mnt als Ganzes.
Die erwartete (richtige) Antwort je Lage steht in LAGEN und als JSON in test_fixtures/layout/<Kennung>.json (die App-Tests
lesen dieselben Dateien). Neu schreiben nur mit NZBLAB_UPDATE_FIXTURES=1.

Fälle, die vor Paket B an bekannten Fehlern scheitern, sind als erwartete Fehler festgehalten (unittest.expectedFailure):
B behebt sie und nimmt die Marken heraus (sonst meldet der Lauf «unexpected success»)."""
import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

import nzblab_agent as a
from testhelp import Server115

FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_fixtures", "layout")
UPDATE = os.environ.get("NZBLAB_UPDATE_FIXTURES") == "1"

KERNEL = {
    "unraid": "Linux version 6.1.64-Unraid (root@Develop) (gcc) #1 SMP PREEMPT_DYNAMIC\n",
    "truenas": "Linux version 6.6.44-production+truenas (root@tn) (gcc) #1 SMP PREEMPT_DYNAMIC\n",
    "synology": "Linux version 4.4.302+ (root@build) (gcc) #72806 SMP\n",
    "linux": "Linux version 6.1.0-18-amd64 (builder@debian) (gcc) #1 SMP PREEMPT_DYNAMIC Debian\n",
}
OS_RELEASE = {
    "unraid": 'NAME=Slackware\nID=slackware\nPRETTY_NAME="Unraid OS"\n',
    "truenas": 'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nID=debian\n',
    "synology": 'PRETTY_NAME="DSM"\nID=synology\n',
    "linux": 'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nID=debian\n',
}


def mountinfo_lines(entries):
    """[(Einhängepunkt, Wurzel, Dateisystem, Quelle, Gerät)] → mountinfo-Zeilen (Aufbau wie der Kernel)."""
    out = ["1 0 0:1 / / rw - overlay overlay rw"]
    for i, (mount, root, fstype, source, dev) in enumerate(entries, start=2):
        out.append(f"{i} 1 {dev} {root} {mount} rw - {fstype} {source} rw")
    return "\n".join(out) + "\n"


class FakeNas:
    """Scheinbaum für eine Lage. Pfade (tree, own, host, env) sind Pfade im Container wie /host/mnt/user/appdata.
    tree: Einträge «d:/pfad» (Ordner), «f:/pfad» (Datei), «l:/pfad=/ziel» (Verweis, Ziel wörtlich wie auf dem NAS).
    own: [(Einhängepunkt, Wurzel, Dateisystem, Quelle, Gerät)] des Containers; host: dasselbe für PID 1 des Hosts."""

    def __init__(self, platform, tree=(), own=(), host=(), env=None, files_root="/host/mnt/user", ix_apps="/host/ix-apps"):
        self.platform, self.tree, self.own, self.host = platform, list(tree), list(own), list(host)
        self.env, self.files_root, self.ix_apps = dict(env or {}), files_root, ix_apps
        self.d = None
        self.srv = None
        self._stack = None

    def p(self, path):
        return self.d + path

    def _build(self):
        for e in self.tree:
            kind, _, rest = e.partition(":")
            if kind == "d":
                os.makedirs(self.p(rest), exist_ok=True)
            elif kind == "f":
                os.makedirs(os.path.dirname(self.p(rest)), exist_ok=True)
                open(self.p(rest), "w").close()
            elif kind == "l":
                link, _, target = rest.partition("=")
                os.makedirs(os.path.dirname(self.p(link)), exist_ok=True)
                os.symlink(target, self.p(link))      # Ziel wörtlich (z. B. /mnt/nvme/appdata), wie Unraid es anlegt
        # Nach-Review B: die eigene Einhängeliste nennt die Pfade im Scheinbaum (wie die umgelenkten Konstanten)
        own = [(self.p(m),) + tuple(rest) for m, *rest in self.own]
        for path, text in (("/proc-self/mountinfo", mountinfo_lines(own)),
                           ("/host/proc/1/mountinfo", mountinfo_lines(self.host)),
                           ("/proc-self/version", KERNEL[self.platform]),
                           ("/host/os-release", OS_RELEASE[self.platform])):
            os.makedirs(os.path.dirname(self.p(path)), exist_ok=True)
            with open(self.p(path), "w") as f:
                f.write(text)

    def __enter__(self):
        self.d = tempfile.mkdtemp(prefix="nzblab-layout-")
        self._build()
        st = self._stack = contextlib.ExitStack()
        roots = [self.p(r) for r in self.env.get("DISCOVER_ROOTS", [])]
        for name, val in (("FILES_ROOT", self.p(self.files_root)), ("FILES_ROOT_ENV", ""),
                          ("CACHE_ROOTS", [self.p("/host/mnt/cache")]), ("CACHE_ROOTS_FROM_ENV", False),
                          ("DISCOVER_ROOTS", roots), ("HOST_MNT", self.p("/host/mnt")), ("HOST_PROC", self.p("/host/proc")),
                          ("SELF_MOUNTINFO", self.p("/proc-self/mountinfo")), ("PROC_VERSION", self.p("/proc-self/version")),
                          ("HOST_OS_RELEASE", self.p("/host/os-release")), ("HOST_FS", self.p("/host/fs")),
                          ("FILES_EXCLUDE", a.FILES_EXCLUDE)):
            st.enter_context(patch.object(a, name, val))
        # ab Paket B vorhanden; vorher nur gesetzt (create=True), damit dieselbe Lage vor und nach B gilt
        st.enter_context(patch.object(a, "HOST_IX_APPS", self.p(self.ix_apps), create=True))
        a._SHARE_MEMO.clear()
        st.enter_context(patch.object(a, "APPDATA_SIZES", a.AppdataSizes()))
        st.enter_context(patch.object(a, "CACHE_SHARES", a.CacheShares()))
        store = a.Store(":memory:")
        today = a.Today(store, files_root=self.p(self.files_root), notify_dir=self.p("/host/notifications"),
                        log_dir=self.p("/host/log"), docker_dir=self.p("/host/docker/containers"))
        index = a.FileIndex(self.p("/config-files.db"), root=self.p(self.files_root), exclude=a.FILES_EXCLUDE)
        self.srv = Server115(store, today=today, index=index, discover=a.Discover(cache_s=0))
        return self

    def __exit__(self, *exc):
        try:
            self.srv.close()
        finally:
            self._stack.close()
            a._SHARE_MEMO.clear()
            shutil.rmtree(self.d, ignore_errors=True)
        return False

    def get(self, path):
        code, body, _ = self.srv.get(path)
        return code, body

    def answers(self):
        """Die Antworten der vier Endpunkte (plus info und layout, falls es sie gibt)."""
        out = {}
        for key, path in (("today", "/api/today"), ("appdata", "/api/appdata"), ("discover", "/api/discover?keys=0"),
                          ("files", "/api/files/status"), ("info", "/api/info"), ("layout", "/api/layout")):
            out[key] = self.get(path)
        return out


def _state_of(res, available):
    """Zustand und Pool aus einer Antwort: pool_missing hat Vorrang, dann appdata_state, sonst ok/missing nach «available»."""
    if res.get("pool_missing"):
        return {"state": "pool_missing", "pool": res["pool_missing"]}
    if res.get("appdata_state"):
        return {"state": res["appdata_state"], "pool": ""}
    return {"state": "ok" if available else "missing", "pool": ""}


def normalize(ans):
    """Antworten der Endpunkte → {today, appdata, discover, files}: nur Zustand und Pool, keine Pfade, keine Plattform."""
    t, ap, di, fi = ans["today"][1], ans["appdata"][1], ans["discover"][1], ans["files"][1]
    today = {"state": t.get("appdata_state") or "ok", "pool": t.get("appdata_pool_missing") or ""}
    if today["pool"] and today["state"] == "ok":
        today["state"] = "pool_missing"
    return {"today": today, "appdata": _state_of(ap, ap.get("available")), "discover": _state_of(di, di.get("available")),
            "files": {"pools_missing": dict(sorted((fi.get("pools_missing") or {}).items()))}}


# ------------------------------------------------------------------ die 22 Lagen (19 aus dem Plan, L5 = Linux-Vorlage aus Review B, 1.21.1: L6, T6)
UNRAID_HOST = [("/mnt/user", "/", "fuse.shfs", "shfs", "0:60"), ("/mnt/cache", "/", "btrfs", "/dev/nvme0n1p1", "0:50")]
UNRAID_OWN = [("/host/mnt/user", "/", "fuse.shfs", "shfs", "0:60"), ("/host/mnt/cache", "/", "btrfs", "/dev/nvme0n1p1", "0:50")]


def U(**kw):
    return dict(platform="unraid", **kw)


LAGEN = {
    "U1": U(titel="Unraid, /mnt/user eingebunden, appdata normal", tree=["d:/host/mnt/user/appdata/radarr", "d:/host/mnt/user/Filme",
            "d:/host/mnt/cache"], own=UNRAID_OWN, host=UNRAID_HOST, erwartet=("ok", "")),
    "U2": U(titel="Unraid, appdata exklusiv auf nvme, nvme eingebunden",
            tree=["l:/host/mnt/user/appdata=/mnt/nvme/appdata", "d:/host/mnt/nvme/appdata/radarr", "d:/host/mnt/user/Filme"],
            own=UNRAID_OWN + [("/host/mnt/nvme", "/", "btrfs", "/dev/nvme1n1p1", "0:70")],
            host=UNRAID_HOST + [("/mnt/nvme", "/", "btrfs", "/dev/nvme1n1p1", "0:70")], erwartet=("ok", "")),
    "U3": U(titel="Unraid, appdata exklusiv auf nvme, nvme fehlt im Container",
            tree=["l:/host/mnt/user/appdata=/mnt/nvme/appdata", "d:/host/mnt/user/Filme"], own=UNRAID_OWN,
            host=UNRAID_HOST + [("/mnt/nvme", "/", "btrfs", "/dev/nvme1n1p1", "0:70")], erwartet=("pool_missing", "nvme")),
    "U4": U(titel="Unraid, ZFS-Dataset /mnt/tank/appdata ohne Verweis, tank fehlt",
            tree=["d:/host/mnt/user/Filme"], own=UNRAID_OWN,
            host=UNRAID_HOST + [("/mnt/tank", "/", "zfs", "tank", "0:80"), ("/mnt/tank/appdata", "/", "zfs", "tank/appdata", "0:81")],
            erwartet=("pool_missing", "tank")),
    "U5": U(titel="Unraid, /mnt/user unter /data eingebunden", files_root="/data",
            tree=["d:/data/appdata/radarr", "d:/data/Filme"], own=[("/data", "/", "fuse.shfs", "shfs", "0:60")],
            host=UNRAID_HOST, erwartet=("ok", "")),
    "U6": U(titel="Unraid, Freigabe «AppData» gross geschrieben", tree=["d:/host/mnt/user/AppData/radarr", "d:/host/mnt/user/Filme"],
            own=UNRAID_OWN, host=UNRAID_HOST, erwartet=("ok", "")),
    "U7": U(titel="Unraid, nur /mnt/user/Filme eingebunden", files_root="/host/mnt/user", tree=["d:/movies/Film"],
            own=[("/movies", "/Filme", "fuse.shfs", "shfs", "0:60")], host=UNRAID_HOST, erwartet=("missing", "")),
    "T1": dict(platform="truenas", titel="TrueNAS, Pool tank nach /host/mnt/user, Dataset apps",
               tree=["d:/host/mnt/user/apps/sonarr", "d:/host/mnt/user/Medien"],
               own=[("/host/mnt/user", "/", "zfs", "tank", "0:90")],
               host=[("/mnt/tank", "/", "zfs", "tank", "0:90"), ("/mnt/tank/apps", "/", "zfs", "tank/apps", "0:91")],
               erwartet=("ok", "")),
    "T2": dict(platform="truenas", titel="TrueNAS, apps auf fast, /mnt/fast eingebunden",
               tree=["d:/host/mnt/user/Medien", "d:/host/mnt/fast/apps/sonarr"],
               own=[("/host/mnt/user", "/", "zfs", "tank", "0:90"), ("/host/mnt/fast", "/", "zfs", "fast", "0:92")],
               host=[("/mnt/tank", "/", "zfs", "tank", "0:90"), ("/mnt/fast", "/", "zfs", "fast", "0:92"),
                     ("/mnt/fast/apps", "/", "zfs", "fast/apps", "0:93")], erwartet=("ok", "")),
    "T3": dict(platform="truenas", titel="TrueNAS, apps auf fast, fast fehlt im Container",
               tree=["d:/host/mnt/user/Medien"], own=[("/host/mnt/user", "/", "zfs", "tank", "0:90")],
               host=[("/mnt/tank", "/", "zfs", "tank", "0:90"), ("/mnt/fast", "/", "zfs", "fast", "0:92"),
                     ("/mnt/fast/apps", "/", "zfs", "fast/apps", "0:93")], erwartet=("pool_missing", "fast")),
    "T4": dict(platform="truenas", titel="TrueNAS, nur Katalog-Apps (/host/ix-apps eingebunden)",
               tree=["d:/host/ix-apps/sonarr/config"], own=[("/host/ix-apps", "/", "zfs", "ix-apps", "0:95")],
               host=[("/mnt/.ix-apps/app_mounts", "/", "zfs", "ix-apps", "0:95")], erwartet=("ok", "")),
    "T5": dict(platform="truenas", titel="TrueNAS, nur Katalog-Apps, ohne Einbindung",
               tree=["d:/tmp"], own=[], host=[("/mnt/.ix-apps/app_mounts", "/", "zfs", "ix-apps", "0:95")],
               erwartet=("missing", ""), hinweis="ix-apps"),
    # 1.21.1 (VM-Test 12.12.): Vorlage mit /host/ix-apps, aber ohne Katalog-App (leerer Ordner); apps auf «fast», fast fehlt.
    # Der leere Ordner ist kein Fund: weiter pool_missing wie T3 (bis 1.21.0 hiess es «ok»)
    "T6": dict(platform="truenas", titel="TrueNAS, leerer ix-apps-Ordner eingebunden, apps auf fast, fast fehlt",
               tree=["d:/host/mnt/user/Medien", "d:/host/ix-apps/.hidden"],
               own=[("/host/mnt/user", "/", "zfs", "tank", "0:90"), ("/host/ix-apps", "/", "zfs", "ix-apps", "0:95")],
               host=[("/mnt/tank", "/", "zfs", "tank", "0:90"), ("/mnt/fast", "/", "zfs", "fast", "0:92"),
                     ("/mnt/fast/apps", "/", "zfs", "fast/apps", "0:93"), ("/mnt/.ix-apps/app_mounts", "/", "zfs", "ix-apps", "0:95")],
               erwartet=("pool_missing", "fast")),
    "S1": dict(platform="synology", titel="Synology, /volume1 nach /host/mnt/user, docker",
               tree=["d:/host/mnt/user/docker/sonarr", "d:/host/mnt/user/video"],
               own=[("/host/mnt/user", "/", "btrfs", "/dev/vg1/volume_1", "0:100")],
               host=[("/volume1", "/", "btrfs", "/dev/vg1/volume_1", "0:100")], erwartet=("ok", "")),
    "S2": dict(platform="synology", titel="Synology, Ordner «Docker» gross geschrieben",
               tree=["d:/host/mnt/user/Docker/sonarr", "d:/host/mnt/user/video"],
               own=[("/host/mnt/user", "/", "btrfs", "/dev/vg1/volume_1", "0:100")],
               host=[("/volume1", "/", "btrfs", "/dev/vg1/volume_1", "0:100")], erwartet=("ok", "")),
    # Review B: echte Synology-Pfade (/volumeN, Freigaben ohne eigene Einhängung). Welches Volume docker hat, ist von aussen nicht
    # erkennbar: ehrlich «missing» mit Hinweis auf das nicht eingebundene Volume
    "S3": dict(platform="synology", titel="Synology, docker auf volume2, nicht eingebunden",
               tree=["d:/host/mnt/user/video"], own=[("/host/mnt/user", "/", "btrfs", "/dev/vg1/volume_1", "0:100")],
               host=[("/volume1", "/", "btrfs", "/dev/vg1/volume_1", "0:100"), ("/volume2", "/", "btrfs", "/dev/vg2/volume_2", "0:101")],
               erwartet=("missing", ""), hinweis="volume2"),
    "L1": dict(platform="linux", titel="Debian, appdata unter /host/fs/appdata (DISCOVER_ROOTS)",
               tree=["d:/host/fs/appdata/radarr"], own=[("/host/fs/appdata", "/srv/appdata", "ext4", "/dev/sda1", "8:1")],
               host=[("/", "/", "ext4", "/dev/sda1", "8:1")], env={"DISCOVER_ROOTS": ["/host/fs/appdata"]},
               erwartet=("ok", "")),
    "L2": dict(platform="linux", titel="Debian, /opt/stacks unter /host/fs/stacks (DISCOVER_ROOTS)",
               tree=["d:/host/fs/stacks/sonarr"], own=[("/host/fs/stacks", "/opt/stacks", "ext4", "/dev/sda1", "8:1")],
               host=[("/", "/", "ext4", "/dev/sda1", "8:1")], env={"DISCOVER_ROOTS": ["/host/fs/stacks"]},
               erwartet=("ok", "")),
    "L3": dict(platform="linux", titel="Debian, DISCOVER_ROOTS zeigt ins Leere", tree=["d:/host/fs/appdata/radarr"],
               own=[("/host/fs/appdata", "/srv/appdata", "ext4", "/dev/sda1", "8:1")],
               host=[("/", "/", "ext4", "/dev/sda1", "8:1")], env={"DISCOVER_ROOTS": ["/host/fs/x"]},
               erwartet=("env_missing", ""), hinweis="DISCOVER_ROOTS"),
    "L5": dict(platform="linux", titel="Debian wie die Vorlage: FILES_ROOT=/host/fs, /opt/stacks unter /host/fs/stacks, ohne DISCOVER_ROOTS",
               files_root="/host/fs", tree=["d:/host/fs/stacks/sonarr", "d:/host/fs/data/x"],
               own=[("/host/fs/stacks", "/opt/stacks", "ext4", "/dev/sda1", "8:1"), ("/host/fs/data", "/srv", "ext4", "/dev/sda1", "8:1")],
               host=[("/", "/", "ext4", "/dev/sda1", "8:1")], erwartet=("ok", "")),
    # 1.21.1 (E6b, Echttest Debian mit 1.21.0): Vorlage /srv:/host/fs/data:ro, appdata auf dem Host unter /srv/appdata
    "L6": dict(platform="linux", titel="Debian wie die Vorlage: /srv nach /host/fs/data, appdata unter /srv/appdata, ohne DISCOVER_ROOTS",
               files_root="/host/fs", tree=["d:/host/fs/data/appdata/sonarr", "d:/host/fs/data/appdata/sabnzbd",
                                            "d:/host/fs/data/appdata/jellyfin", "d:/host/fs/data/backup"],
               own=[("/host/fs/data", "/srv", "ext4", "/dev/sda1", "8:1")],
               host=[("/", "/", "ext4", "/dev/sda1", "8:1")], erwartet=("ok", "")),
    "L4": dict(platform="linux", titel="Debian, nichts eingebunden", tree=["d:/tmp"], own=[], host=[("/srv/appdata", "/", "ext4", "/dev/sda1", "8:1")],
               erwartet=("missing", ""), hinweis="DISCOVER_ROOTS"),
}
# Regel 2: diese Lagen sind «gleich» und müssen normalisiert dieselbe Antwort geben
GLEICH = (("U1", "T1", "S1", "L1", "L5", "L6"), ("U3", "T3", "T6"), ("U7", "T5", "L4", "S3"))


def make_nas(lage):
    s = LAGEN[lage]
    return FakeNas(s["platform"], s.get("tree", ()), s.get("own", ()), s.get("host", ()), s.get("env"), s.get("files_root", "/host/mnt/user"))


_CACHE = {}


def antworten(lage):
    """Antworten aller Endpunkte der Lage (einmal geholt, der Server-Start kostet je 0,5 s): (answers, Pools unter HOST_MNT)."""
    if lage not in _CACHE:
        with make_nas(lage) as nas:
            da = sorted(os.listdir(a.HOST_MNT)) if os.path.isdir(a.HOST_MNT) else []
            _CACHE[lage] = (nas.answers(), da)
    return _CACHE[lage]


def erwartet_norm(lage):
    """Richtige normierte Antwort (alle Endpunkte gleich). Die Datei test_fixtures/layout/<Kennung>.json hält sie fest."""
    state, pool = LAGEN[lage]["erwartet"]
    one = {"state": state, "pool": pool}
    return {"today": dict(one), "appdata": dict(one), "discover": dict(one), "files": {"pools_missing": {}}}


def fixture_doc(lage):
    s = LAGEN[lage]
    return {"id": lage, "platform": s["platform"], "titel": s["titel"], "erwartet": erwartet_norm(lage),
            "hinweis": s.get("hinweis", "")}


def fixture_path(lage):
    return os.path.join(FIXTURE_DIR, f"{lage}.json")


# Vor Paket B rot (bekannte Fehler). 1.21 B (locate_apps) hat alle behoben, die Mengen bleiben als Ort für neue bekannte Fehler.
RED_ERWARTET = set()
# bis 1.20.13 fragte /api/today nur share_location("appdata"), die anderen Endpunkte app_roots(): ab B alle locate_apps()
RED_EINIG = set()


class LagenMatrixTest(unittest.TestCase):
    """Die Tests je Lage werden unten erzeugt (test_<Kennung>_einig, _erwartet, _regel3)."""

    def test_fixtures_stimmen_mit_den_lagen_ueberein(self):
        """Die JSON-Dateien (von den App-Tests gelesen) sind genau die erwartete Antwort dieser Tabelle."""
        if UPDATE:
            os.makedirs(FIXTURE_DIR, exist_ok=True)
            for lage in LAGEN:
                with open(fixture_path(lage), "w", encoding="utf-8") as f:
                    json.dump(fixture_doc(lage), f, ensure_ascii=False, indent=2, sort_keys=True)
                    f.write("\n")
        for lage in LAGEN:
            with open(fixture_path(lage), encoding="utf-8") as f:
                self.assertEqual(json.load(f), fixture_doc(lage), f"{lage}: Datei weicht ab (NZBLAB_UPDATE_FIXTURES=1 schreibt neu)")
        self.assertEqual(sorted(os.listdir(FIXTURE_DIR)), sorted(f"{x}.json" for x in LAGEN))

    def test_20_lagen_nach_typ(self):
        n = {}
        for s in LAGEN.values():
            n[s["platform"]] = n.get(s["platform"], 0) + 1
        self.assertEqual(n, {"unraid": 7, "truenas": 6, "synology": 3, "linux": 6})

    def test_lagen_ohne_zugriff_auf_echte_pfade(self):
        """Die Test-Nähte lenken alles um: kein Lagen-Test sieht den echten /host."""
        with make_nas("U1") as nas:
            self.assertTrue(a.FILES_ROOT.startswith(nas.d))
            self.assertTrue(a.HOST_MNT.startswith(nas.d))
            self.assertTrue(a.SELF_MOUNTINFO.startswith(nas.d))
        self.assertEqual(a.HOST_MNT, "/host/mnt")
        self.assertEqual(a.SELF_MOUNTINFO, "/proc/self/mountinfo")

    # Plattform und /api/layout ab Paket C
    def test_info_platform_stimmt_je_lage(self):
        """/api/info.platform und /api/layout.platform je Lage"""
        for lage, s in LAGEN.items():
            self.assertEqual(antworten(lage)[0]["info"][1].get("platform"), s["platform"], lage)
            self.assertEqual(antworten(lage)[0]["layout"][1].get("platform"), s["platform"], lage)

    def test_layout_apps_check_stimmt_je_lage(self):
        """/api/layout, Check «apps» sagt dasselbe wie die anderen Endpunkte (Regel 1)"""
        for lage in LAGEN:
            code, lay = antworten(lage)[0]["layout"]
            self.assertEqual(code, 200, lage)
            apps = {c["id"]: c for c in lay["checks"]}["apps"]
            state, pool = LAGEN[lage]["erwartet"]
            self.assertEqual((apps["state"], apps.get("pool", "")), (state, pool), lage)

    def test_hinweis_nennt_fehlende_einbindung(self):
        """Lagen mit Hinweis (T5 ix-apps, L3/L4 DISCOVER_ROOTS, S3 volume2) nennen ihn im Check «apps» (Feld hint); alle anderen
        Lagen haben keinen Hinweis (genau, nicht nur «kommt irgendwo vor»)."""
        for lage, s in LAGEN.items():
            apps = {c["id"]: c for c in antworten(lage)[0]["layout"][1]["checks"]}["apps"]
            self.assertEqual(apps["hint"], s.get("hinweis", ""), lage)

    # Regel 2
    def _regel2(self, gruppe):
        # 1.21 B: der Pool-Name gehört zur Lage (nvme, fast, volume2) wie ein Pfad: für den Vergleich nur «ein Pool fehlt»
        def ohne_pool(n):
            return {k: ({**v, "pool": "<pool>"} if isinstance(v, dict) and v.get("pool") else v) for k, v in n.items()}
        live = {lage: ohne_pool(normalize(antworten(lage)[0])) for lage in gruppe}
        erste = live[gruppe[0]]
        for lage in gruppe[1:]:
            self.assertEqual(live[lage], erste, f"{lage} weicht von {gruppe[0]} ab")

    def test_regel2_gruppe_ok(self):
        self.assertTrue(set(GLEICH[0]) <= set(LAGEN))
        self._regel2(GLEICH[0])

    def test_regel2_gruppe_pool_fehlt(self):
        self._regel2(GLEICH[1])

    def test_regel2_gruppe_nichts_eingebunden(self):
        self._regel2(GLEICH[2])



class LocateAppsTest(unittest.TestCase):
    """1.21 B: der Baustein locate_apps() selbst (Reihenfolge, Zustände, Regel 3), unabhängig von den Endpunkten."""

    def nas(self, tree, env=None, own=(), host=(), files_root="/host/mnt/user"):
        return FakeNas("unraid", tree, own, host, env, files_root)

    def test_ohne_gross_klein_und_alle_funde_zaehlen(self):
        # leeres appdata plus volles Docker: beide zählen (bis 1.20.13 endete die Suche bei appdata)
        with self.nas(["d:/host/mnt/user/appdata", "d:/host/mnt/user/Docker/sonarr"]) as n:
            loc = a.locate_apps()
            self.assertEqual(loc["state"], "ok")
            self.assertEqual(loc["roots"], [n.p("/host/mnt/user/appdata"), n.p("/host/mnt/user/Docker")])
            self.assertEqual(loc["main"], n.p("/host/mnt/user/appdata"))        # appdata pro Container: appdata zuerst
            self.assertEqual(a.app_roots(), loc["roots"])

    def test_appdata_geht_vor_discover_roots_fuer_main(self):
        with self.nas(["d:/host/fs/eigen/x", "d:/host/mnt/user/AppData/y"], env={"DISCOVER_ROOTS": ["/host/fs/eigen"]}) as n:
            loc = a.locate_apps()
            self.assertEqual(loc["roots"][0], n.p("/host/fs/eigen"))
            self.assertEqual((loc["main"], loc["via"]), (n.p("/host/mnt/user/AppData"), "files"))

    def test_env_missing_auch_mit_anderen_funden(self):
        with self.nas(["d:/host/mnt/user/appdata/radarr"], env={"DISCOVER_ROOTS": ["/host/fs/tippfehler"]}) as n:
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["hint"]), ("env_missing", "DISCOVER_ROOTS"))
            # Review B: DISCOVER_ROOTS ersetzt die Suche (wie bis 1.20.13): keine Funde für die Dienste-Suche ...
            self.assertEqual(loc["roots"], [])
            # ... aber «appdata pro Container» misst weiter <FILES_ROOT>/appdata (ab 1.20.11 dokumentiert)
            self.assertEqual(loc["main"], n.p("/host/mnt/user/appdata"))
            self.assertEqual(loc["env_missing"], [n.p("/host/fs/tippfehler")])

    def test_discover_roots_ersetzt_die_suche(self):
        with self.nas(["d:/host/fs/eigen/x", "d:/host/mnt/user/appdata/y", "d:/host/mnt/user/docker/z"],
                      env={"DISCOVER_ROOTS": ["/host/fs/eigen"]}) as n:
            self.assertEqual(a.locate_apps()["roots"], [n.p("/host/fs/eigen")])
            self.assertEqual(a.Discover().roots(), [n.p("/host/fs/eigen")])

    def test_kein_pool_mit_gueltigem_discover_roots(self):
        """Review B, Fehler 1: appdata exklusiv auf nvme, der Nutzer bindet /mnt/nvme/appdata selbst ein und setzt DISCOVER_ROOTS
        (der Ausweg, den die App empfiehlt): dann nie «pool_missing», auf keinem Endpunkt."""
        with self.nas(["l:/host/mnt/user/appdata=/mnt/nvme/appdata", "d:/host/appdata/sonarr"],
                      env={"DISCOVER_ROOTS": ["/host/appdata"]}) as n:
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"]), ("ok", ""))
            ans = n.answers()
            for k in ("appdata", "discover"):
                self.assertNotIn("pool_missing", ans[k][1], k)
                self.assertNotIn("appdata_state", ans[k][1], k)
            self.assertEqual((ans["today"][1]["appdata_pool_missing"], ans["today"][1]["appdata_state"]), ("", "ok"))

    def test_truenas_pool_unter_anderem_namen_nie_fehlend(self):
        """Review B, Punkt 5: tank hängt als /host/mnt/user, das Dataset apps ist im Container nicht sichtbar: kein «pool_missing:tank»
        (tank ist eingebunden, nur unter anderem Namen), sondern «missing»."""
        with FakeNas("truenas", ["d:/host/mnt/user/Medien"], [("/host/mnt/user", "/", "zfs", "tank", "0:90")],
                     [("/mnt/tank", "/", "zfs", "tank", "0:90"), ("/mnt/tank/apps", "/", "zfs", "tank/apps", "0:91")]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"]), ("missing", ""))
        with FakeNas("truenas", ["d:/host/mnt/user/Medien"], [("/host/mnt/user", "/", "zfs", "tank", "0:90")],
                     [("/mnt/tank", "/", "zfs", "tank", "0:90"), ("/mnt/fast", "/", "zfs", "fast", "0:92"),
                      ("/mnt/fast/apps", "/", "zfs", "fast/apps", "0:93")]):
            self.assertEqual(a.locate_apps()["pool"], "fast")                  # fehlt wirklich: weiter nennen

    def test_pool_anderswo_eingehaengt_bleibt_fehlend(self):
        """Nach-Review B: Pool versehentlich ausserhalb der Suchorte eingehängt (/host/nvme statt /host/mnt/nvme, «fast» nach /data):
        weiter «pool_missing» mit Namen, nicht still «missing»."""
        with FakeNas("unraid", ["l:/host/mnt/user/appdata=/mnt/nvme/appdata", "d:/host/nvme/appdata/x", "d:/host/mnt/user/Filme"],
                     UNRAID_OWN + [("/host/nvme", "/", "btrfs", "/dev/nvme1n1p1", "0:70")],
                     UNRAID_HOST + [("/mnt/nvme", "/", "btrfs", "/dev/nvme1n1p1", "0:70")]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"]), ("pool_missing", "nvme"))
        with FakeNas("truenas", ["d:/host/mnt/user/Medien", "d:/data/apps/x"],
                     [("/host/mnt/user", "/", "zfs", "tank", "0:90"), ("/data", "/", "zfs", "fast", "0:92")],
                     [("/mnt/tank", "/", "zfs", "tank", "0:90"), ("/mnt/fast", "/", "zfs", "fast", "0:92"),
                      ("/mnt/fast/apps", "/", "zfs", "fast/apps", "0:93")]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"]), ("pool_missing", "fast"))

    def test_verweis_in_den_container_zaehlt_nicht(self):
        """Review B, Punkt 6: apps unter FILES_ROOT als Verweis auf einen Container-Ordner (z. B. /config) → link_outside."""
        with self.nas(["d:/cfg/geheim", "d:/host/mnt/user/Filme"]) as n:
            os.symlink(n.p("/cfg"), n.p("/host/mnt/user/apps"))
            a._SHARE_MEMO.clear()
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["roots"]), ("link_outside", []))

    def test_ergebnis_kurz_gemerkt(self):
        with self.nas(["d:/host/mnt/user/Filme"]) as n:
            self.assertEqual(a.locate_apps()["state"], "missing")
            os.makedirs(n.p("/host/mnt/user/appdata/x"))
            self.assertEqual(a.locate_apps()["state"], "missing")                # gemerkt (LOCATE_MEMO_S)
            self.assertEqual(a.locate_apps(fresh=True)["state"], "ok")           # SABnzbd-Suche sucht neu
            a._SHARE_MEMO.clear()
            self.assertEqual(a.locate_apps()["state"], "ok")
        self.assertTrue(30 <= a.LOCATE_MEMO_S <= 60)

    def test_pool_missing_vor_env_missing(self):
        with self.nas(["l:/host/mnt/user/appdata=/mnt/nvme/appdata"], env={"DISCOVER_ROOTS": ["/host/fs/x"]}) as n:
            self.assertEqual((a.locate_apps()["state"], a.locate_apps()["pool"]), ("pool_missing", "nvme"))

    def test_gleicher_ordner_nur_einmal(self):
        # derselbe Ordner zweimal (DISCOVER_ROOTS und Standard) zählt nur einmal
        with self.nas(["d:/host/mnt/user/appdata/radarr"], env={"DISCOVER_ROOTS": ["/host/mnt/user/appdata"]}) as n:
            self.assertEqual(a.locate_apps()["roots"], [n.p("/host/mnt/user/appdata")])

    def test_weitere_pools_ohne_unraid_teile(self):
        # Pools unter HOST_MNT ja; user0, diskN und Namen, die es unter FILES_ROOT schon gibt (Unraid-Cache), nicht
        with self.nas(["d:/host/mnt/user/appdata/a", "d:/host/mnt/cache/appdata/a", "d:/host/mnt/disk1/apps/b",
                       "d:/host/mnt/user0/docker/c", "d:/host/mnt/fast/Apps/d"]) as n:
            self.assertEqual(a.locate_apps()["roots"], [n.p("/host/mnt/user/appdata"), n.p("/host/mnt/fast/Apps")])

    def test_ix_apps_nur_als_ordner(self):
        with self.nas(["d:/host/ix-apps/sonarr"]) as n:
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["via"], loc["roots"]), ("ok", "ix-apps", [n.p("/host/ix-apps")]))
        with self.nas(["d:/woanders/sonarr", "l:/host/ix-apps=/woanders"]):
            self.assertEqual(a.locate_apps()["state"], "missing")                # Verweis statt Ordner: nie folgen

    def test_ix_apps_leer_zaehlt_nicht(self):
        """1.21.1 (VM-Test 12.12.): leerer /host/ix-apps (oder nur Versteckte, nur Dateien, nur Verweise) ist kein App-Ordner."""
        for tree in (["d:/host/ix-apps"], ["d:/host/ix-apps/.zfs"], ["f:/host/ix-apps/liesmich"],
                     ["d:/woanders/x", "l:/host/ix-apps/sonarr=/woanders"]):
            with self.nas(tree):
                loc = a.locate_apps()
                self.assertEqual((loc["state"], loc["roots"]), ("missing", []), tree)
        with self.nas(["d:/host/ix-apps", "l:/host/mnt/user/appdata=/mnt/nvme/appdata"],
                      host=UNRAID_HOST + [("/mnt/nvme", "/", "btrfs", "/dev/nvme1n1p1", "0:70")]):
            self.assertEqual((a.locate_apps()["state"], a.locate_apps()["pool"]), ("pool_missing", "nvme"))
        with self.nas(["d:/host/ix-apps/sonarr"]):
            self.assertEqual(a.locate_apps()["state"], "ok")

    def test_kein_hinweis_ix_apps_wenn_schon_eingebunden(self):
        """1.21.1, Regel 3: ist /host/ix-apps eingebunden (nur leer), nie «ix-apps» empfehlen."""
        with self.nas(["d:/host/ix-apps"], host=[("/mnt/.ix-apps/app_mounts", "/", "zfs", "ix-apps", "0:95")]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["hint"]), ("missing", ""))

    def test_pool_missing_nennt_host_pfad(self):
        """1.21.1: fehlender Pool ohne Fund: host = /mnt/<Pool> aus der Einhängeliste des Hosts, sonst leer (nie geraten)."""
        with make_nas("U3"):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"], loc["host"]), ("pool_missing", "nvme", "/mnt/nvme"))
        with make_nas("T3"):
            self.assertEqual(a.locate_apps()["host"], "/mnt/fast")
        # ZFS-Dataset ohne eigenen Einhängepunkt /mnt/<Pool> beim Host: nichts nennen
        with self.nas(["d:/host/mnt/user/Filme"], own=UNRAID_OWN,
                      host=UNRAID_HOST + [("/mnt/tank/appdata", "/", "zfs", "tank/appdata", "0:81")]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"], loc["host"]), ("pool_missing", "tank", ""))
        with make_nas("U3"):
            self.assertEqual(a.locate_apps(mounts=([], True))["host"], "")     # ohne Host-Liste nie raten
        self.assertEqual(a._host_pool_path("../x", ([{"mount": "/mnt/../x"}], False)), "")

    def test_linux_eine_ebene_tiefer(self):
        """1.21.1 (E6b): /host/fs/<Name>/{appdata,…} ohne Gross/Klein; nicht tiefer, nicht über Verweise, nichts Verstecktes."""
        with self.nas(["d:/host/fs/data/AppData/sonarr", "d:/host/fs/opt/Stacks/x", "d:/host/fs/tief/a/appdata/y",
                       "d:/host/fs/.versteckt/appdata/z", "d:/woanders/appdata/w", "l:/host/fs/link=/woanders"],
                      files_root="/host/fs") as n:
            loc = a.locate_apps()
            self.assertEqual(loc["state"], "ok")
            self.assertEqual(sorted(loc["roots"]), sorted([n.p("/host/fs/data/AppData"), n.p("/host/fs/opt/Stacks")]))
            self.assertEqual(loc["via"], "fs")

    def test_linux_vorlage_srv_appdata_dienste_gefunden(self):
        """1.21.1 (E6b, Echttest Debian): mit der Vorlage /srv:/host/fs/data:ro findet /api/discover die Dienste in /srv/appdata,
        /api/layout meldet apps ok mit Host-Pfad /srv/appdata."""
        here = os.path.dirname(os.path.abspath(__file__))
        with make_nas("L6") as n:
            shutil.copy(os.path.join(here, "test_fixtures", "discover", "appdata", "radarr", "config.xml"),
                        n.p("/host/fs/data/appdata/sonarr/config.xml"))
            a._SHARE_MEMO.clear()
            code, body = n.get("/api/discover?keys=0")
            self.assertEqual(code, 200)
            self.assertTrue(body.get("available"), body)
            self.assertTrue(body.get("services"), body)
            apps = {c["id"]: c for c in n.get("/api/layout")[1]["checks"]}["apps"]
            self.assertEqual((apps["state"], apps["host"]), ("ok", "/srv/appdata"))

    def test_linux_eine_ebene_tiefer_verweis_nach_aussen(self):
        with self.nas(["d:/woanders/x", "d:/host/fs/data/frei"], files_root="/host/fs") as n:
            os.symlink(n.p("/woanders"), n.p("/host/fs/data/appdata"))
            a._SHARE_MEMO.clear()
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["roots"]), ("link_outside", []))
            os.makedirs(n.p("/host/fs/data/apps/sonarr"))
            os.symlink(n.p("/host/fs/data/apps"), n.p("/host/fs/data/docker"))       # Verweis eine Ebene tiefer: nie folgen
            a._SHARE_MEMO.clear()
            self.assertEqual(a.locate_apps()["roots"], [n.p("/host/fs/data/apps")])

    def test_linux_eine_ebene_tiefer_verweis_innerhalb_zaehlt_nie(self):
        """1.21.1 (Review, Befund 3): appdata -> . bzw. -> ../media machte den Daten- bzw. Medienordner zur App-Wurzel."""
        with self.nas(["d:/host/fs/data/frei", "d:/host/fs/media/Filme"], files_root="/host/fs") as n:
            os.symlink(".", n.p("/host/fs/data/appdata"))
            os.symlink("../media", n.p("/host/fs/data/docker"))
            a._SHARE_MEMO.clear()
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["roots"]), ("missing", []))

    def test_linux_tiefer_nur_unter_host_fs(self):
        # Unraid: eine Ebene unter /host/mnt/user (z. B. Filme/docker) ist nie ein App-Ordner
        with self.nas(["d:/host/mnt/user/Filme/docker/x", "d:/host/mnt/user/Filme/appdata"]):
            self.assertEqual(a.locate_apps()["roots"], [])

    def test_linux_tiefer_begrenzt(self):
        with self.nas([f"d:/host/fs/o{i:03d}" for i in range(a.FS_NESTED_MAX + 5)] + ["d:/host/fs/zzz/appdata/x"],
                      files_root="/host/fs"):
            self.assertEqual(a.locate_apps()["roots"], [])                       # nach FS_NESTED_MAX Ordnern Schluss
        self.assertTrue(16 <= a.FS_NESTED_MAX <= 200)

    def test_hinweis_ix_apps(self):
        with self.nas(["d:/tmp"], host=[("/mnt/.ix-apps/app_mounts", "/", "zfs", "ix-apps", "0:95")]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["hint"]), ("missing", "ix-apps"))

    def test_linux_namen_unter_host_fs(self):
        with self.nas(["d:/host/fs/compose/sonarr", "d:/host/mnt/user/compose/x"]) as n:
            # stacks/compose nur unter HOST_FS (Linux-Vorlage), nie unter /host/mnt/user
            self.assertEqual(a.locate_apps()["roots"], [n.p("/host/fs/compose")])

    def test_eingebundener_pool_nie_als_fehlend(self):
        # Verweis auf nvme, nvme ist eingebunden, aber ohne appdata: nicht «pool_missing:nvme» (Regel 3)
        with self.nas(["l:/host/mnt/user/appdata=/mnt/nvme/appdata", "d:/host/mnt/nvme/anderes"]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"]), ("missing", ""))

    def test_appdata_pool_fehlt_auch_bei_anderem_fund(self):
        # wie bis 1.20.13: appdata selbst auf fehlendem Pool wird gemeldet, auch wenn docker da ist
        with self.nas(["l:/host/mnt/user/appdata=/mnt/nvme/appdata", "d:/host/mnt/user/docker/x"]):
            loc = a.locate_apps()
            self.assertEqual((loc["state"], loc["pool"]), ("ok", "nvme"))
            self.assertEqual(a.locate_into({}, loc), {"pool_missing": "nvme"})

    def test_nur_locate_apps_kennt_die_ordnernamen(self):
        """Wächter: die Ordnernamen stehen nur in APP_DIR_NAMES und im Baustein. «apps» kommt sonst nirgends als Text vor,
        «appdata» nur an bekannten Stellen (Rückfall, Thread-Name, Backup-Ausschluss), und keine andere Funktion nennt «appdata»
        zusammen mit «apps» oder «docker» (sonst sucht sie selbst)."""
        import ast
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nzblab_agent.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        uses = {}          # Funktion (mit Klasse) → gefundene Namen als Text

        def visit(node, stack):
            for c in ast.iter_child_nodes(node):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    visit(c, stack + [c.name])
                    continue
                if isinstance(c, ast.Constant) and c.value in ("appdata", "apps", "docker"):
                    uses.setdefault(".".join(stack) or "<module>", set()).add(c.value)
                visit(c, stack)
        visit(ast.parse(src), [])
        self.assertIn("appdata", uses.get("_search_std", set()))                # der Wächter sieht die Texte wirklich
        self.assertEqual(uses.get("<module>"), {"appdata", "apps", "docker"})   # nur APP_DIR_NAMES
        self.assertEqual(src.count('APP_DIR_NAMES = ("appdata", "apps", "docker")'), 1)
        erlaubt_appdata = {"_search_std", "_search_std.add", "app_root", "AppdataSizes.get", "scan_backups"}
        self.assertNotIn("appdata", uses.get("layout", set()))
        for fn, names in uses.items():
            if fn == "<module>":
                continue
            if fn != "layout":      # 1.21 C: in layout() ist «apps» nur die Kennung des Checks (Ergebnis aus locate_apps)
                self.assertNotIn("apps", names, f"{fn} nennt «apps» selbst")
            if "appdata" in names:
                self.assertIn(fn, erlaubt_appdata, f"{fn} nennt «appdata» selbst")
                self.assertNotIn("docker", names, f"{fn} sucht selbst nach appdata/docker")


class IndexOhneAppOrdnerTest(unittest.TestCase):
    """1.21.1 (Review, Befund 1, Datenschutz): Einstellungen der Container (.env, Schlüssel) kommen nie in Datei-Index, Suche und
    Duplikate, auch wenn der App-Ordner tiefer liegt (Linux /srv/appdata = /host/fs/data/appdata) oder per DISCOVER_ROOTS genannt ist."""

    def index_paths(self, nas):
        idx = a.FileIndex(nas.p("/idx.db"), root=a.FILES_ROOT, exclude=a.FILES_EXCLUDE)
        idx.build()
        with idx.lock:
            paths = [r[0] for r in idx.db.execute("SELECT p FROM files")]
        idx.db.close()
        return paths

    def build(self, lage, extra=()):
        s = LAGEN[lage]
        tree = list(s.get("tree", ())) + list(extra)
        return FakeNas(s["platform"], tree, s.get("own", ()), s.get("host", ()), s.get("env"), s.get("files_root", "/host/mnt/user"))

    def test_l6_index_ohne_appdata(self):
        with self.build("L6", ["f:/host/fs/data/appdata/plex/.env", "f:/host/fs/data/appdata/sonarr/server.key",
                               "f:/host/fs/data/backup/a.tar"]) as n, \
                patch.object(a, "FILES_EXCLUDE", a.files_exclude_default("linux")):
            paths = self.index_paths(n)
            self.assertIn("data/backup/a.tar", paths)
            self.assertFalse([p for p in paths if "appdata" in p.lower()], paths)

    def test_keine_datei_unter_einer_app_wurzel_je_lage(self):
        """Wächter je Lage (alle Plattformen): keine Datei unter einem Ordner, den locate_apps() als App-Ordner findet."""
        for lage, s in LAGEN.items():
            with self.build(lage) as n, patch.object(a, "FILES_EXCLUDE", a.files_exclude_default(s["platform"])):
                for r in a.locate_apps()["roots"]:
                    os.makedirs(os.path.join(r, "geheim"), exist_ok=True)
                    open(os.path.join(r, "geheim", ".env"), "w").close()
                a._SHARE_MEMO.clear()
                roots = [os.path.realpath(r) for r in a.locate_apps()["roots"]]
                for p in self.index_paths(n):
                    real = os.path.realpath(os.path.join(a.FILES_ROOT, p))
                    self.assertFalse(any(real == r or real.startswith(r + os.sep) for r in roots), f"{lage}: {p}")

    def test_discover_roots_auch_tiefer_ausgelassen(self):
        with FakeNas("linux", ["d:/host/fs/data/meine-container/sonarr", "f:/host/fs/data/meine-container/sonarr/.env",
                               "f:/host/fs/data/film.mkv"], env={"DISCOVER_ROOTS": ["/host/fs/data/meine-container"]},
                     files_root="/host/fs") as n:
            paths = self.index_paths(n)
            self.assertIn("data/film.mkv", paths)
            self.assertFalse([p for p in paths if "meine-container" in p], paths)

    def test_discover_roots_ist_der_ausweg_fuer_normale_ordner(self):
        """Linux: ein normaler Ordner /srv/docker fällt ohne Variable aus dem Index; mit DISCOVER_ROOTS zählen nur die genannten."""
        tree = ["f:/host/fs/data/docker/film.mkv", "d:/host/fs/data/meine/sonarr", "f:/host/fs/data/meine/sonarr/.env"]
        with FakeNas("linux", tree, files_root="/host/fs") as n:
            self.assertNotIn("data/docker/film.mkv", self.index_paths(n))
        with FakeNas("linux", tree, env={"DISCOVER_ROOTS": ["/host/fs/data/meine"]}, files_root="/host/fs") as n:
            paths = self.index_paths(n)
            self.assertIn("data/docker/film.mkv", paths)
            self.assertFalse([p for p in paths if "meine" in p], paths)

    def test_unraid_freigaben_docker_und_apps_bleiben_im_index(self):
        """Unraid: «docker» oder «apps» können normale Freigaben sein, nur appdata fällt heraus (wie bis 1.21.0)."""
        with FakeNas("unraid", ["d:/host/mnt/user/appdata/radarr", "f:/host/mnt/user/appdata/radarr/x.key",
                                "f:/host/mnt/user/docker/film.mkv", "f:/host/mnt/user/apps/a.iso"],
                     UNRAID_OWN, UNRAID_HOST) as n:
            paths = self.index_paths(n)
            self.assertIn("docker/film.mkv", paths)
            self.assertIn("apps/a.iso", paths)
            self.assertFalse([p for p in paths if p.startswith("appdata")], paths)

    def test_kein_ordner_unter_anderem_namen_ausgelassen(self):
        """Fund der Standardsuche zählt im Index nur unter einem App-Namen: ein Medienordner wird nie als App-Ordner ausgelassen."""
        with FakeNas("linux", ["f:/host/fs/data/Filme/a.mkv", "d:/host/fs/data/appdata/x"], files_root="/host/fs") as n:
            with patch.object(a, "app_dir_ids", lambda: (set(), {(os.stat(n.p("/host/fs/data/Filme")).st_dev,
                                                                     os.stat(n.p("/host/fs/data/Filme")).st_ino)})):
                self.assertIn("data/Filme/a.mkv", self.index_paths(n))


class AlterIndexTest(unittest.TestCase):
    """1.21.1 (Nach-Review): ein Index aus 1.21.0 (ohne meta «fmt», mit Einträgen unter /host/fs/data/appdata) wird beim Start
    bereinigt und gilt als fällig; Suche und Duplikate liefern die alten App-Einträge schon vor dem Neubau nicht mehr aus."""

    TREE = ["f:/host/fs/data/appdata/plex/.env", "f:/host/fs/data/appdata/sonarr/server.key", "f:/host/fs/data/film.mkv",
            "f:/host/fs/data/app_data_x/a.txt"]

    def alter_index(self, n, rows):
        db = n.p("/idx.db")
        idx = a.FileIndex(db, root=a.FILES_ROOT, exclude=a.FILES_EXCLUDE)
        idx.build()
        with idx.lock:
            idx.db.execute("DELETE FROM meta WHERE k='fmt'")                  # wie 1.21.0: kein Stand
            idx.db.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)", rows)
            idx.db.executemany("INSERT OR REPLACE INTO hashes VALUES (?,?,?,?)", [(r[0], r[3], r[4], "x") for r in rows if not r[2]])
            idx.db.commit()
        idx.db.close()
        return db

    def rows(self):
        return [("data/appdata", "appdata", 1, 0, 1), ("data/appdata/plex", "plex", 1, 0, 1),
                ("data/appdata/plex/.env", ".env", 0, 10, 1), ("data/appdata/sonarr/server.key", "server.key", 0, 10, 1)]

    def test_alter_index_bereinigt_und_faellig(self):
        with FakeNas("linux", self.TREE, files_root="/host/fs") as n, \
                patch.object(a, "FILES_EXCLUDE", a.files_exclude_default("linux")):
            db = self.alter_index(n, self.rows())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                idx = a.FileIndex(db, root=a.FILES_ROOT, exclude=a.FILES_EXCLUDE)
            self.assertIn("älterer Index", out.getvalue())
            self.assertFalse(idx.has_sizes)
            self.assertTrue(a.files_due(int(idx.meta("last", "0")), time.time(), idx.has_sizes))     # sofort neu bauen
            self.assertEqual(idx.search("env"), [])
            self.assertEqual(idx.search("server.key"), [])
            self.assertEqual(idx.search("appdata"), [])
            self.assertEqual([r["path"] for r in idx.search("film")], ["data/film.mkv"])           # Rest bleibt nutzbar
            self.assertIn("data/app_data_x/a.txt", [r["path"] for r in idx.search("app_data_x")])   # «_» im Löschen wörtlich
            with idx.lock:
                self.assertEqual(idx.db.execute("SELECT count(*) FROM hashes WHERE p LIKE 'data/appdata%'").fetchone()[0], 0)
            idx.build()
            self.assertEqual(idx.meta("fmt"), str(a.INDEX_FMT))
            self.assertTrue(idx.has_sizes)
            self.assertEqual(idx.search("env"), [])
            idx.db.close()
            idx2 = a.FileIndex(db, root=a.FILES_ROOT, exclude=a.FILES_EXCLUDE)       # neuer Stand: nichts mehr zu tun
            self.assertTrue(idx2.has_sizes)
            idx2.db.close()

    def test_alter_index_ohne_bestimmbare_app_ordner_wird_geleert(self):
        with FakeNas("linux", self.TREE, files_root="/host/fs") as n:
            db = self.alter_index(n, self.rows())
            with patch.object(a, "app_dir_paths", side_effect=OSError("x")), \
                    contextlib.redirect_stdout(io.StringIO()):
                idx = a.FileIndex(db, root=a.FILES_ROOT, exclude=a.FILES_EXCLUDE)
            self.assertEqual(idx.search("film"), [])
            self.assertFalse(idx.has_sizes)
            idx.db.close()

    def test_run_indexer_baut_alten_index_sofort_neu(self):
        with FakeNas("linux", self.TREE, files_root="/host/fs") as n:
            db = self.alter_index(n, self.rows())
            idx = a.FileIndex(db, root=a.FILES_ROOT, exclude=a.FILES_EXCLUDE)
            calls = []
            stop = __import__("threading").Event()
            with patch.object(idx, "build", lambda: (calls.append("build"), stop.set())), \
                    patch.object(idx, "precompute", lambda *x, **k: (calls.append("precompute"), stop.set())):
                a.run_indexer(idx, stop)
            self.assertEqual(calls, ["build"])           # kein precompute auf dem alten Stand
            idx.db.close()


class LayoutPlattformTest(unittest.TestCase):
    """1.21 C: host_path_of, detect_platform, /api/layout (Token, keine fremden Pfade), FILES_EXCLUDE je Plattform."""

    def test_host_path_of(self):
        def m(mount, root, dev):
            return {"mount": mount, "root": root, "dev": dev, "fstype": "x", "source": "x"}
        own = [m("/", "/", "0:1"), m("/host/mnt/user", "/", "0:90"), m("/host/fs/apps", "/srv/apps", "8:1"),
               m("/host/ix-apps", "/", "0:95"), m("/host/fs/b\x01d", "/x", "8:1")]
        host = ([{"mount": "/", "root": "/", "dev": "8:1"}, {"mount": "/mnt/tank", "root": "/", "dev": "0:90"},
                 {"mount": "/mnt/rootshare", "root": "/", "dev": "0:90"},
                 {"mount": "/mnt/.ix-apps/app_mounts", "root": "/", "dev": "0:95"}], False)
        self.assertEqual(a.host_path_of("/host/mnt/user/apps", own, host), "/mnt/tank/apps")         # Dataset, kürzester Host-Pfad
        self.assertEqual(a.host_path_of("/host/fs/apps/sonarr", own, host), "/srv/apps/sonarr")      # Bind mit Unterordner
        self.assertEqual(a.host_path_of("/host/ix-apps", own, host), "/mnt/.ix-apps/app_mounts")
        self.assertEqual(a.host_path_of("/config", own, host), "")                                  # nur das Wurzel-Overlay
        self.assertEqual(a.host_path_of("/host/mnt/user/x", own, ([], True)), "")                   # ohne Host-Liste nie raten
        self.assertEqual(a.host_path_of("/host/fs/apps/" + "y" * 300, own, host), "")               # zu lang
        self.assertEqual(a.safe_host_path("/mnt/a\nb"), "")                                          # Steuerzeichen
        self.assertEqual(a.safe_host_path("relativ"), "")

    def test_detect_platform_je_lage(self):
        for lage, s in LAGEN.items():
            with make_nas(lage):
                self.assertEqual(a.detect_platform(), s["platform"], lage)

    def test_detect_platform_kernel_und_unbekannt(self):
        with FakeNas("linux", ["d:/tmp"]) as n:
            for text, want in (("Linux version 6.12.24-Unraid", "unraid"), ("Linux version 6.6.32-production+truenas", "truenas")):
                with open(a.PROC_VERSION, "w") as f:
                    f.write(text)
                a._SHARE_MEMO.clear()
                self.assertEqual(a.detect_platform(), want)
            with open(a.PROC_VERSION, "w") as f:
                f.write("Linux version 4.4.302+")
            os.makedirs(n.p("/host/proc/sys/kernel"))
            open(n.p("/host/proc/sys/kernel/syno_hw_version"), "w").close()
            a._SHARE_MEMO.clear()
            self.assertEqual(a.detect_platform(), "synology")
            os.remove(n.p("/host/proc/sys/kernel/syno_hw_version"))
            os.remove(a.HOST_OS_RELEASE)
            a._SHARE_MEMO.clear()
            self.assertEqual(a.detect_platform(), "unknown")             # nichts bekannt: nie raten

    def test_layout_nur_mit_token_und_ohne_fremde_pfade(self):
        with make_nas("U3") as n:
            code, _b, _h = n.srv.get("/api/layout", tok=None)
            self.assertEqual(code, 401)
            code, _b, _h = n.srv.get("/api/layout", tok="falsch")
            self.assertEqual(code, 401)
            code, body = n.get("/api/layout")
            self.assertEqual(code, 200)
            txt = json.dumps(body)
            for fremd in ("Filme", "radarr", "geheim"):                 # keine Freigaben, keine Ordnerinhalte, kein Token
                self.assertNotIn(fremd, txt)
            ids = [c["id"] for c in body["checks"]]
            self.assertEqual(ids, ["files", "apps", "pools", "docker", "notify", "syslog", "hostname", "config", "sys", "proc"])
            for c in body["checks"]:
                self.assertEqual(set(c) >= {"id", "state", "env", "container", "host", "pool"}, True, c["id"])
                self.assertRegex(c["pool"], r"^[A-Za-z0-9._-]{0,64}$")
            self.assertEqual(body["api_level"], 19)

    def _standard(self, lage, extra=()):
        """Lage plus alles, was die Vorlage Pflicht einbindet (sys, proc, Meldungen bei Unraid), freiwillige Teile weggelassen."""
        s = LAGEN[lage]
        tree = list(s.get("tree", ())) + ["d:/host/sys/class", "f:/host/proc/stat", "d:/host/notifications"] + list(extra)
        return FakeNas(s["platform"], tree, s.get("own", ()), s.get("host", ()), s.get("env"), s.get("files_root", "/host/mnt/user"))

    def test_standardinstallation_ohne_probleme(self):
        """Review C: Standardinstallation je Plattform → problems == 0 (docker, syslog, hostname sind freiwillig: «off»)."""
        for lage in ("U1", "T1", "S1", "L5", "L6"):
            with self._standard(lage) as n, patch.object(a, "HOST_SYS", n.p("/host/sys")), patch.dict(os.environ, {}, clear=False):
                os.environ.pop("DOCKER_DIR", None)
                body = n.get("/api/layout")[1]
                states = {c["id"]: c["state"] for c in body["checks"]}
                self.assertEqual(body["problems"], 0, f"{lage}: {states}")
                self.assertEqual((states["docker"], states["syslog"], states["hostname"]), ("off", "off", "off"), lage)

    def test_freiwilliges_eingeschaltet_aber_fehlt(self):
        with self._standard("U1") as n, patch.object(a, "HOST_SYS", n.p("/host/sys")), patch.object(a, "LOGS_ON", True), \
                patch.dict(os.environ, {"DOCKER_DIR": n.p("/host/docker/containers")}):
            body = n.get("/api/layout")[1]
            states = {c["id"]: c["state"] for c in body["checks"]}
            self.assertEqual((states["docker"], states["syslog"], body["problems"]), ("missing", "missing", 2))

    def test_sys_proc_eigener_pfad_und_container_sicht(self):
        with self._standard("U1", ["d:/eigen/sys/class"]) as n:
            with patch.object(a, "HOST_SYS", n.p("/eigen/sys")):
                c = {x["id"]: x for x in n.get("/api/layout")[1]["checks"]}
                self.assertEqual((c["sys"]["state"], c["sys"]["container"]), ("ok", n.p("/eigen/sys")))
                self.assertEqual(c["proc"]["state"], "ok")
            with patch.object(a, "HOST_SYS", "/sys"), patch.object(a, "HOST_PROC", "/proc"):
                c = {x["id"]: x for x in n.get("/api/layout")[1]["checks"]}
                self.assertEqual((c["sys"]["state"], c["proc"]["state"]), ("missing", "missing"))
                self.assertEqual(c["sys"]["container"], "/host/sys")

    def test_layout_linux_ohne_unraid_checks(self):
        with make_nas("L5") as n:
            ids = [c["id"] for c in n.get("/api/layout")[1]["checks"]]
            self.assertNotIn("pools", ids)
            self.assertNotIn("notify", ids)

    def test_files_exclude_je_plattform(self):
        """Review C: jeder Standard schliesst alle Ordner aus, die locate_apps() als App-Ordner sucht (Linux: auch stacks, compose),
        die Vorlagen (auch auskommentierte Beispiele) ebenso; dazu die Systemordner je Plattform."""
        self.assertEqual(a.files_exclude_default("unraid"), {"appdata", "system", "domains", "isos"})   # Nach-Review: wie bis 1.20.x
        self.assertEqual(a.files_exclude_default("unknown"), a.files_exclude_default("unraid"))     # wie Unraid
        self.assertEqual(a.FILES_EXCLUDE if not a.FILES_EXCLUDE_FROM_ENV else a.files_exclude_default("unraid"),
                         a.files_exclude_default("unraid"))
        self.assertTrue({"@*", "#*"} <= a.files_exclude_default("synology"))
        self.assertTrue({"ix-applications", ".ix-apps", ".system"} <= a.files_exclude_default("truenas"))
        for plat in set(a.PLATFORMS) - {"unraid", "unknown"}:     # Unraid: «apps»/«docker» können normale Freigaben sein
            names = set(a.APP_DIR_NAMES_FS if plat == "linux" else a.APP_DIR_NAMES)
            self.assertTrue(names <= a.files_exclude_default(plat), plat)
        self.assertEqual(set(a.FILES_EXCLUDE_DEFAULTS), set(a.PLATFORMS) - {"unknown"})
        here = os.path.dirname(os.path.abspath(__file__))
        for t in ("compose/truenas.yml", "compose/synology.yml", "compose/linux.yml", "docker-compose.yml"):
            with open(os.path.join(here, t), encoding="utf-8") as f:
                for val in re.findall(r'^\s*#?\s*FILES_EXCLUDE:\s*"([^"]*)"', f.read(), re.M):
                    got = {x.strip().lower() for x in val.split(",")}
                    self.assertTrue(set(a.APP_DIR_NAMES) <= got, f"{t}: FILES_EXCLUDE «{val}» lässt App-Ordner in den Index")
        src = _agent_src()
        self.assertIn("if not FILES_EXCLUDE_FROM_ENV:", src)                                        # die Variable gewinnt
        self.assertIn('FileIndex(f"{CONFIG}/files.db", exclude=FILES_EXCLUDE)', src)

    def test_info_feature_layout(self):
        self.assertIn("layout", a.agent_features())


API_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_fixtures", "layout_api")


def _ohne_prefix(v, prefix):
    """Pfade im Scheinbaum ohne den Ordner des Tests (so wie im echten Container)."""
    if isinstance(v, dict):
        return {k: _ohne_prefix(x, prefix) for k, x in v.items()}
    if isinstance(v, list):
        return [_ohne_prefix(x, prefix) for x in v]
    if isinstance(v, str) and v.startswith(prefix):
        return v[len(prefix):] or "/"
    return v


def layout_api_doc(lage):
    """2.122 G: echte /api/layout-Antwort der Lage wie bei einer Standardinstallation (sys, proc, Unraid-Meldungen eingebunden,
    freiwillige Teile aus, /config bleibt erhalten). Die App-Tests (GleichFuerAlleTest) lesen genau diese Antworten."""
    s = LAGEN[lage]
    tree = list(s.get("tree", ())) + ["d:/host/sys/class", "f:/host/proc/stat", "d:/host/notifications"]
    nas = FakeNas(s["platform"], tree, s.get("own", ()), s.get("host", ()), s.get("env"), s.get("files_root", "/host/mnt/user"))
    with nas, patch.object(a, "HOST_SYS", nas.p("/host/sys")), patch.object(a, "LOGS_ON", False), \
            patch.object(a, "HOST_HOSTNAME_FILE", nas.p("/host/etc/hostname")), \
            patch.dict(a.CONFIG_STATE, {"persistent": True}), patch.dict(os.environ, {}, clear=False):
        os.environ.pop("DOCKER_DIR", None)
        code, body = nas.get("/api/layout")
        assert code == 200, (lage, code)
        body = _ohne_prefix(body, nas.d)
    return {"id": lage, "titel": s["titel"], "erwartet": {"state": s["erwartet"][0], "pool": s["erwartet"][1]}, "layout": body}


class LayoutApiFixtureTest(unittest.TestCase):
    """2.122 G: test_fixtures/layout_api/<Lage>.json = echte /api/layout-Antwort je Lage (für die App). Neu schreiben nur mit
    NZBLAB_UPDATE_FIXTURES=1; sonst muss jede Datei genau der heutigen Antwort entsprechen (Agent und App bleiben gleich)."""

    def test_layout_antworten_fuer_die_app(self):
        if UPDATE:
            os.makedirs(API_DIR, exist_ok=True)
            for lage in LAGEN:
                with open(os.path.join(API_DIR, f"{lage}.json"), "w", encoding="utf-8") as f:
                    json.dump(layout_api_doc(lage), f, ensure_ascii=False, indent=2, sort_keys=True)
                    f.write("\n")
        self.assertEqual(sorted(os.listdir(API_DIR)), sorted(f"{x}.json" for x in LAGEN))
        for lage in LAGEN:
            with open(os.path.join(API_DIR, f"{lage}.json"), encoding="utf-8") as f:
                doc = json.load(f)
            self.assertEqual(doc, layout_api_doc(lage), f"{lage}: Datei weicht ab (NZBLAB_UPDATE_FIXTURES=1 schreibt neu)")
            txt = json.dumps(doc)
            self.assertNotIn("nzblab-layout-", txt, f"{lage}: Pfad des Tests in der Datei")
            apps = {c["id"]: c for c in doc["layout"]["checks"]}["apps"]
            self.assertEqual((apps["state"], apps["pool"]), tuple(LAGEN[lage]["erwartet"]), lage)

    def test_export_nimmt_die_dateien_mit(self):
        here = os.path.dirname(os.path.abspath(__file__))
        exp_path = os.path.join(here, "..", "tool", "export-agent-public.sh")
        if not os.path.exists(exp_path):
            self.skipTest("nur im privaten Repo (öffentliches Repo hat kein tool/)")
        with open(exp_path, encoding="utf-8") as f:
            exp = f.read()
        for lage in LAGEN:
            self.assertIn(f"test_fixtures/layout_api/{lage}.json", exp, lage)


def _agent_src():
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "nzblab_agent.py"), encoding="utf-8") as f:
        return f.read()

def _add_lage_tests():
    def einig(lage):
        def t(self):
            n = normalize(antworten(lage)[0])
            self.assertEqual(n["today"], n["appdata"], f"{lage}: /api/today und /api/appdata weichen ab")
            self.assertEqual(n["appdata"], n["discover"], f"{lage}: /api/appdata und /api/discover weichen ab")
        return t

    def erw(lage):
        def t(self):
            self.assertEqual(normalize(antworten(lage)[0]), erwartet_norm(lage), lage)
        return t

    def regel3(lage):
        def t(self):
            ans, pools_da = antworten(lage)
            strings = []

            def walk(v, key=""):
                if isinstance(v, dict):
                    for k, x in v.items():
                        walk(x, k)
                elif isinstance(v, list):
                    for x in v:
                        walk(x, key)
                elif isinstance(v, str):
                    strings.append((key, v))
            for k in ("today", "appdata", "discover", "files", "layout"):
                walk(ans[k][1])
            for key, v in strings:
                if v.startswith("/"):
                    self.assertNotIn(v.rstrip("/"), ("/mnt", "/host/mnt", "/host"), f"{lage}: {key} nennt /mnt als Ganzes")
                if key in ("pool_missing", "appdata_pool_missing", "pool"):
                    self.assertRegex(v, r"^[A-Za-z0-9._-]{0,64}$", f"{lage}: unsicherer Pool-Name in {key}")
                    if v:    # was schon eingebunden ist, darf nie als fehlend gemeldet werden
                        self.assertNotIn(v, pools_da, f"{lage}: Pool {v} ist eingebunden")
            for k in ("today", "appdata", "discover"):
                for key in ("pool_missing", "appdata_pool_missing"):
                    v = ans[k][1].get(key)
                    if v:
                        self.assertEqual(v, LAGEN[lage]["erwartet"][1], f"{lage}: {k}.{key}")
        return t

    for lage in LAGEN:
        for name, mk, red in (("einig", einig, RED_EINIG), ("erwartet", erw, RED_ERWARTET), ("regel3", regel3, set())):
            fn = mk(lage)
            fn.__doc__ = f"{lage}: {LAGEN[lage]['titel']}" + (" (wird mit B behoben)" if lage in red else "")
            if lage in red:
                fn = unittest.expectedFailure(fn)
            setattr(LagenMatrixTest, f"test_{lage}_{name}", fn)


_add_lage_tests()

if __name__ == "__main__":
    unittest.main()
