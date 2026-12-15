"""Agent 1.21 (Paket D): Doku-Wächter «Anleitung immer aktuell».

Prüft, dass Code, README (Deutsch und Englisch), compose-Vorlagen und Unraid-Vorlage dasselbe sagen:
- Jede Umgebungsvariable, die nzblab_agent.py liest (per AST gesammelt), steht in README.md UND README.de.md.
- Umgekehrt kennt der Agent jede Variable, die in compose-Vorlagen, Unraid-XML oder README als Variable genannt wird.
- Jeder Container-Pfad aus den Vorlagen (rechte Seite der Volumes, Unraid-Target) steht in beiden READMEs.
- Die API-Stufe in den READMEs («API level N» / «API-Stufe N») ist die des Codes.
Neue Variable im Code ohne README-Eintrag = roter Test. Ausnahmen nur in den Listen unten, mit Grund."""
import ast
import os
import re
import unittest
import xml.etree.ElementTree as ET

import nzblab_agent as a

HERE = os.path.dirname(os.path.abspath(__file__))

# Funktionen, die ihr erstes Argument als Variablennamen lesen
ENV_HELPERS = {"env_num", "_env_int", "_env_on", "media_dirs_env"}

# Vom Agenten gelesen, aber bewusst nicht in der README (Grund je Eintrag). Leer lassen, wenn möglich.
NOT_IN_README = {}

# In Vorlage/README als GROSSBUCHSTABEN genannt, aber keine Umgebungsvariable des Agenten (Grund je Eintrag)
NOT_ENV = {
    "O_NOFOLLOW": "Flag von os.open (Token-Datei), keine Variable",
    "PRICE_SOURCES": "Tabelle im Code (Preisquellen), nicht PRICE_SOURCES_OFF",
    "MODEL_SERIES": "Konstante im Code (Garantie-Tabelle), steht in der README als Quellenhinweis",
    "CAP_SYS_RAWIO": "Linux-Capability (README nennt sie mit CAP_-Vorsatz), keine Variable",
    "SYS_RAWIO": "Linux-Capability für SMART (cap_add), keine Variable",
    "SYS_ADMIN": "Linux-Capability für NVMe-SMART, keine Variable",
    "NET_ADMIN": "Linux-Capability, keine Variable",
    "NET_RAW": "Linux-Capability, keine Variable",
    "DAC_OVERRIDE": "Linux-Capability (cap_add), keine Variable",
    "CHOWN": "Linux-Capability (cap_add), keine Variable",
    "FOWNER": "Linux-Capability (cap_add), keine Variable",
    "SETUID": "Linux-Capability (cap_add), keine Variable",
    "SETGID": "Linux-Capability (cap_add), keine Variable",
}


def _s(n):
    return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None


def agent_env_names():
    tree = ast.parse(read("nzblab_agent.py"))
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Attribute) and f.attr in ("get", "getenv", "pop") and n.args and _s(n.args[0]):
                v = f.value
                if (isinstance(v, ast.Attribute) and v.attr == "environ") or (isinstance(v, ast.Name) and v.id == "os" and f.attr == "getenv"):
                    names.add(_s(n.args[0]))
            if isinstance(f, ast.Name) and f.id in ENV_HELPERS and n.args and _s(n.args[0]):
                names.add(_s(n.args[0]))
        elif isinstance(n, ast.Subscript) and isinstance(n.value, ast.Attribute) and n.value.attr == "environ" and _s(n.slice):
            names.add(_s(n.slice))
        elif (isinstance(n, ast.Compare) and isinstance(n.ops[0], (ast.In, ast.NotIn)) and isinstance(n.comparators[0], ast.Attribute)
              and n.comparators[0].attr == "environ" and _s(n.left)):
            names.add(_s(n.left))
    return names


def read(*p):
    with open(os.path.join(HERE, *p), encoding="utf-8") as f:
        return f.read()


TEMPLATES = ["compose/truenas.yml", "compose/synology.yml", "compose/linux.yml", "docker-compose.yml"]
NAME = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|PUID|PGID|TZ"


def template_env_names():
    """Variablen aus compose (Schlüssel unter environment, auch auskommentierte Beispiele) und Unraid-XML (Type=Variable)."""
    out = {}
    for t in TEMPLATES:
        for m in re.finditer(r"^\s*#?\s*(%s):\s" % NAME, read(t), re.M):
            out.setdefault(m.group(1), set()).add(t)
    for c in ET.fromstring(read("unraid/nzblab-agent.xml")).iter("Config"):
        if c.get("Type") == "Variable":
            out.setdefault(c.get("Target"), set()).add("unraid/nzblab-agent.xml")
    return out


def readme_env_names(text):
    """GROSSBUCHSTABEN_MIT_UNTERSTRICH in Backticks (so steht jede Variable in der README)."""
    return set(re.findall(r"`(%s)(?:=[^`]*)?`" % NAME, text))


def template_container_paths():
    paths = {}
    for t in TEMPLATES:
        for line in read(t).splitlines():
            # Review C: auch auskommentierte optionale Volumes («# - /var/log:/host/log:ro»)
            m = re.match(r"^\s*(?:#\s*)?-\s+(\S+?):(/\S+?)(?::ro|:rw)?\s*(?:#.*)?$", line)
            if m:
                paths.setdefault(m.group(2), set()).add(t)
    for c in ET.fromstring(read("unraid/nzblab-agent.xml")).iter("Config"):
        if c.get("Type") == "Path":
            paths.setdefault(c.get("Target"), set()).add("unraid/nzblab-agent.xml")
    return paths


class DocsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.readmes = {"README.md": read("README.md"), "README.de.md": read("README.de.md")}

    def test_sammler_findet_bekannte_variablen(self):
        # Wächter für den Wächter: findet die AST-Suche die verschiedenen Schreibweisen noch?
        names = agent_env_names()
        for must in ("PUID", "NZBLAB_AGENT_TOKEN", "DISCOVER_ROOTS", "NZBLAB_NET_INTERVAL", "DISCOVER_KEYS", "FILES_EXCLUDE", "MEDIA_MOVIE_DIRS"):
            self.assertIn(must, names)
        self.assertGreater(len(names), 40)

    def test_jede_variable_des_agenten_steht_in_beiden_readme(self):
        for name in sorted(agent_env_names() - set(NOT_IN_README)):
            for fn, text in self.readmes.items():
                self.assertRegex(text, r"(?<![A-Z0-9_])%s(?![A-Z0-9_])" % re.escape(name), "%s fehlt in %s" % (name, fn))

    def test_jede_genannte_variable_kennt_der_agent(self):
        known = agent_env_names()
        unknown = []
        for name, where in sorted(template_env_names().items()):
            if name not in NOT_ENV and name not in known:
                unknown.append("%s (%s)" % (name, ", ".join(sorted(where))))
        for fn, text in self.readmes.items():
            for name in sorted(readme_env_names(text)):
                if name not in NOT_ENV and name not in known:
                    unknown.append("%s (%s)" % (name, fn))
        self.assertEqual([], unknown, "genannt, aber vom Agenten nicht gelesen")

    def test_ausnahmelisten_sind_nicht_veraltet(self):
        known = agent_env_names()
        for name in NOT_IN_README:
            self.assertIn(name, known)
        for name in NOT_ENV:
            self.assertNotIn(name, known, "%s ist jetzt eine echte Variable: von NOT_ENV streichen" % name)

    def test_container_pfade_der_vorlagen_stehen_in_beiden_readme(self):
        paths = template_container_paths()
        self.assertIn("/config", paths)
        self.assertIn("/host/ix-apps", paths)       # TrueNAS-Katalog-Apps, aktiv und nur lesend
        for p, where in sorted(paths.items()):
            # Pfade unter /host/fs/<frei gewählter Name> stehen als /host/fs/<name> in der README; ebenso Beispiele für weitere
            # Pools (/host/mnt/<Pool>) und Backups (/host/backup/<Name>). Geräte (/dev/…) sind keine Volumes.
            if p.startswith("/dev/"):
                continue
            shown = p
            for base in ("/host/fs", "/host/backup"):
                if p.startswith(base + "/"):
                    shown = base
            if re.fullmatch(r"/host/mnt/(?!user$|cache$)[^/]+", p):
                shown = "/host/mnt/<"
            # Review C: mit Wortgrenzen (/config ≠ /host/boot/config/wireguard, /host/log ≠ /host/logs)
            pat = r"(?<![\w./-])%s(?![\w.-])" % re.escape(shown) if not shown.endswith("<") else re.escape(shown)
            for fn, text in self.readmes.items():
                self.assertRegex(text, pat, "%s (%s) fehlt in %s" % (p, sorted(where), fn))

    def test_pfad_suche_mit_wortgrenzen(self):
        pat = r"(?<![\w./-])%s(?![\w.-])" % re.escape("/host/log")
        self.assertIsNone(re.search(pat, "nur /host/logs und /x/host/log"))
        self.assertIsNotNone(re.search(pat, "`/var/log:/host/log:ro`"))
        self.assertIn("/host/log", template_container_paths())       # auskommentiert in den Vorlagen, wird mitgeprüft

    def test_truenas_vorlage_bindet_ix_apps_nur_lesend(self):
        self.assertRegex(read("compose/truenas.yml"), r"(?m)^\s*-\s+/mnt/\.ix-apps/app_mounts:/host/ix-apps:ro\s")
        self.assertEqual(a.HOST_IX_APPS, "/host/ix-apps")

    def test_nie_ganz_mnt_oder_wurzel_einbinden(self):
        for t in TEMPLATES:
            for line in read(t).splitlines():
                m = re.match(r"^\s*(?:#\s*)?-\s+(\S+?):/\S+", line)
                if m:
                    self.assertNotIn(m.group(1), ("/", "/mnt", "/mnt/"), "%s bindet %s ein" % (t, m.group(1)))

    def test_api_stufe_in_readme_ist_die_des_codes(self):
        for fn, text in self.readmes.items():
            # 1.22: ältere Stufen dürfen in der Versionsgeschichte stehen bleiben, die neuste genannte = die des Codes
            found = [int(n) for n in re.findall(r"API[- ](?:level|Stufe) (\d+)", text)]
            self.assertTrue(found, "%s nennt die aktuelle API-Stufe nicht" % fn)
            self.assertEqual(max(found), a.API_LEVEL, "%s: API-Stufe %s, Code %s" % (fn, max(found), a.API_LEVEL))

    def test_beide_readme_haben_den_abschnitt_eigene_ordner(self):
        self.assertIn("## Own folders", self.readmes["README.md"])
        self.assertIn("## Eigene Ordner", self.readmes["README.de.md"])
        for fn, text in self.readmes.items():
            self.assertIn("/api/layout", text)


    def test_vorpruefung_122_in_vorlagen_und_readme(self):
        """1.22: NZBLAB_PRECHECK in jeder Vorlage (Unraid mit Standard 60), /api/snapshot und Abschnitt in beiden README."""
        for t in TEMPLATES:
            self.assertIn("NZBLAB_PRECHECK", read(t), t)
        self.assertRegex(read("unraid/nzblab-agent.xml"), r'Target="NZBLAB_PRECHECK" Default="60"[^>]*>60</Config>')
        self.assertIn("1.22.0:", read("unraid/nzblab-agent.xml"))
        self.assertIn("### Ab 1.22", self.readmes["README.de.md"])
        self.assertIn("### From 1.22", self.readmes["README.md"])
        for fn, text in self.readmes.items():
            self.assertIn("GET /api/snapshot", text, fn)
            for k in ("enabled", "interval_s", "age_s", "duration_ms", "/api/today?hours=24", "precheck_s"):
                self.assertIn(k, text, (fn, k))
        self.assertEqual(a.PRECHECK_DEFAULT_S, 60)


if __name__ == "__main__":
    unittest.main()
