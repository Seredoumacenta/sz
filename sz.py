#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Asterisk Dashboard — installation et configuration automatiques.
Version terminal, fichier unique, compatible Ubuntu 20.04+ (Python 3.8+).
Aucune dépendance externe (stdlib uniquement).

Usage :
    sudo python3 asterisk_dashboard.py
"""

import os
import sys
import json
import re
import shutil
import secrets
import subprocess
from pathlib import Path


# ============================================================
# 1. CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
LOG_DIR = BASE_DIR / "logs"
STATE_FILE = BASE_DIR / "state.json"
USERS_FILE = BASE_DIR / "users.json"

ASTERISK_ETC = Path("/etc/asterisk")

PJSIP_SRC = Path("/usr/src/pjproject")
ASTERISK_SRC = Path("/usr/src/asterisk")

MAX_CALLS = 1000
MAX_DIALOGS = 1200
MAX_HANDLES = 3000
RTP_START = 10000
RTP_END = 30000

LOG_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# 2. TEMPLATES
# ============================================================

TEMPLATES = {
    "asterisk.conf.tpl": """[directories]
astetcdir => /etc/asterisk
astmoddir => /usr/lib/asterisk/modules
astvarlibdir => /var/lib/asterisk
astlogdir => /var/log/asterisk
astspooldir => /var/spool/asterisk
astrundir => /var/run/asterisk

[options]
maxcalls = {{ max_calls }}
""",
    "rtp.conf.tpl": """[general]
rtpstart = {{ rtp_start }}
rtpend = {{ rtp_end }}
""",
    "pjsip.conf.tpl": """[transport-udp]
type = transport
protocol = udp
bind = 0.0.0.0:5060

[system]
type = system
threadpool_initial_size = 20
threadpool_max_size = 100

{% for u in users %}
[auth{{ u.username }}]
type = auth
auth_type = userpass
username = {{ u.username }}
password = {{ u.password }}

[aor{{ u.username }}]
type = aor
max_contacts = 1
remove_existing = yes
qualify_frequency = 30

[{{ u.username }}]
type = endpoint
context = from-internal
disallow = all
allow = ulaw
allow = alaw
auth = auth{{ u.username }}
aors = aor{{ u.username }}
direct_media = no
force_rport = yes
rewrite_contact = yes
rtp_symmetric = yes

{% endfor %}
""",
    "extensions.conf.tpl": """[general]
static = yes
writeprotect = no

[from-internal]
{% for u in users %}
exten => {{ u.username }},1,Dial(PJSIP/{{ u.username }},20)
{% endfor %}
exten => i,1,Hangup()
exten => t,1,Hangup()
""",
}


def ensure_templates_on_disk():
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    for name, content in TEMPLATES.items():
        path = TEMPLATES_DIR / name
        if not path.exists():
            path.write_text(content, encoding="utf-8")


# ============================================================
# 3. UTILITAIRES TERMINAL
# ============================================================

def clear_screen():
    os.system("clear")


def print_header(title):
    print("=" * 60)
    print("  " + title)
    print("=" * 60)


def pause():
    try:
        input("\nAppuyez sur Entrée pour continuer…")
    except EOFError:
        pass


def ask(prompt, default=""):
    try:
        val = input(prompt).strip()
    except EOFError:
        return default
    return val if val else default


def progress_bar(step, total, message, percent):
    try:
        filled_char, empty_char = "█", "░"
        "█".encode(sys.stdout.encoding)
    except (UnicodeEncodeError, LookupError, AttributeError):
        filled_char, empty_char = "#", "-"

    bar_len = 40
    filled = int(bar_len * percent / 100)
    bar = filled_char * filled + empty_char * (bar_len - filled)
    msg = message[:40].ljust(40)
    sys.stdout.write("\r[" + bar + "] " + str(percent).rjust(3) + "%  " + msg)
    sys.stdout.flush()
    if percent >= 100:
        sys.stdout.write("\n")


# ============================================================
# 4. STATE
# ============================================================

def is_first_run():
    if not STATE_FILE.exists():
        return True
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return not bool(data.get("installed", False))
    except (json.JSONDecodeError, OSError):
        return True


def mark_installed(version="1.0"):
    STATE_FILE.write_text(
        json.dumps({"installed": True, "version": version}, indent=2),
        encoding="utf-8"
    )


# ============================================================
# 5. USER MANAGER
# ============================================================

def _ensure_users_file():
    if not USERS_FILE.exists():
        USERS_FILE.write_text("[]", encoding="utf-8")


def _load_users():
    if not USERS_FILE.exists():
        return []
    try:
        return json.loads(USERS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def _save_users(users):
    USERS_FILE.write_text(
        json.dumps(users, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )


def list_users():
    return _load_users()


def user_exists(username):
    for u in _load_users():
        if u["username"] == username:
            return True
    return False


def add_user(username, password=None):
    username = username.strip()
    if not username:
        raise ValueError("Le nom d'utilisateur est vide.")
    if user_exists(username):
        raise ValueError("Cet utilisateur existe déjà.")
    if password is None or not str(password).strip():
        pwd = secrets.token_urlsafe(8)
    else:
        pwd = str(password).strip()
    users = _load_users()
    users.append({"username": username, "password": pwd})
    _save_users(users)
    return {"username": username, "password": pwd}


def delete_user(username):
    users = [u for u in _load_users() if u["username"] != username]
    _save_users(users)


# ============================================================
# 6. CONFIGURATOR
# ============================================================

def _render_template(template_name, context):
    raw = (TEMPLATES_DIR / template_name).read_text(encoding="utf-8")

    loop_pattern = re.compile(
        r"{%\s*for\s+u\s+in\s+users\s*%}(.*?){%\s*endfor\s*%}",
        re.DOTALL
    )

    def _expand(match):
        block = match.group(1)
        rendered = ""
        for user in context.get("users", []):
            item = block
            item = item.replace("{{ u.username }}", str(user["username"]))
            item = item.replace("{{ u.password }}", str(user["password"]))
            rendered += item
        return rendered

    raw = loop_pattern.sub(_expand, raw)

    for key, value in context.items():
        if key == "users":
            continue
        raw = raw.replace("{{ " + key + " }}", str(value))

    return raw


def _write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def apply_all(users):
    """Écrit les fichiers dans l'ordre : asterisk.conf d'abord."""
    ASTERISK_ETC.mkdir(parents=True, exist_ok=True)

    base_ctx = {
        "max_calls": MAX_CALLS + 200,
        "rtp_start": RTP_START,
        "rtp_end": RTP_END,
        "users": users,
    }

    _write_file(ASTERISK_ETC / "asterisk.conf",
                _render_template("asterisk.conf.tpl", base_ctx))
    _write_file(ASTERISK_ETC / "rtp.conf",
                _render_template("rtp.conf.tpl", base_ctx))
    _write_file(ASTERISK_ETC / "pjsip.conf",
                _render_template("pjsip.conf.tpl", base_ctx))
    _write_file(ASTERISK_ETC / "extensions.conf",
                _render_template("extensions.conf.tpl", base_ctx))


def reload_asterisk():
    try:
        subprocess.run(["asterisk", "-rx", "pjsip reload"],
                       check=False, capture_output=True, timeout=10)
        subprocess.run(["asterisk", "-rx", "dialplan reload"],
                       check=False, capture_output=True, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass


# ============================================================
# 7. INSTALLER
# ============================================================

def _run(cmd, cwd=None, check=True):
    subprocess.run(
        cmd, cwd=cwd, check=check,
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
    )


def _check_universe():
    try:
        r = subprocess.run(
            ["apt-cache", "policy", "asterisk"],
            capture_output=True, text=True, timeout=10
        )
        if "Candidate: (none)" in r.stdout or "Candidat : (aucun)" in r.stdout:
            _run(["add-apt-repository", "universe", "-y"], check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass


def _apt_update():
    _run(["apt-get", "update", "-y"])


def _apt_install_deps():
    deps = [
        "build-essential", "libssl-dev", "libncurses5-dev",
        "uuid-dev", "libjansson-dev", "libxml2-dev",
        "libsqlite3-dev", "libedit-dev", "pkg-config",
        "asterisk",
    ]
    try:
        r = subprocess.run(
            ["apt-cache", "show", "asterisk-dev"],
            capture_output=True, text=True, timeout=10
        )
        if r.returncode == 0 and r.stdout.strip():
            deps.append("asterisk-dev")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    _run(["apt-get", "install", "-y"] + deps)

    if not shutil.which("asterisk"):
        raise RuntimeError("Le paquet 'asterisk' n'a pas pu être installé.")


def _compile_pjproject():
    if not PJSIP_SRC.exists():
        print("\n[pjproject] Sources absentes → paquets Ubuntu utilisés.")
        return
    cfg = PJSIP_SRC / "pjlib" / "include" / "pj" / "config_site.h"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        "#define PJSUA_MAX_CALLS {0}\n"
        "#define PJSUA_MAX_DIALOGS {1}\n"
        "#define PJ_IOQUEUE_MAX_HANDLES {2}\n"
        "#define PJSIP_MAX_TSX_COUNT {1}\n"
        "#define PJSIP_MAX_DIALOG_COUNT {1}\n".format(
            MAX_CALLS, MAX_DIALOGS, MAX_HANDLES
        ),
        encoding="utf-8"
    )
    _run(["make", "distclean"], cwd=PJSIP_SRC, check=False)
    _run(["./configure", "--prefix=/usr/local", "--enable-shared"],
         cwd=PJSIP_SRC)
    _run(["make", "-j", str(os.cpu_count() or 2)], cwd=PJSIP_SRC)
    _run(["make", "install"], cwd=PJSIP_SRC)
    _run(["ldconfig"])


def _recompile_asterisk():
    if not ASTERISK_SRC.exists():
        print("\n[asterisk] Sources absentes → paquets Ubuntu utilisés.")
        return
    _run(["make", "distclean"], cwd=ASTERISK_SRC, check=False)
    _run(["./configure"], cwd=ASTERISK_SRC)
    _run(["make", "-j", str(os.cpu_count() or 2)], cwd=ASTERISK_SRC)
    _run(["make", "install"], cwd=ASTERISK_SRC)


def _write_configs():
    apply_all(list_users())


def _enable_service():
    if shutil.which("systemctl"):
        _run(["systemctl", "enable", "asterisk"], check=False)
        _run(["systemctl", "start", "asterisk"], check=False)
    else:
        _run(["service", "asterisk", "start"], check=False)

    status = asterisk_status()
    if status not in ("active", "activating"):
        raise RuntimeError(
            "Asterisk n'a pas démarré (statut : " + status + ").\n"
            "Consultez : journalctl -u asterisk -n 50"
        )


STEPS = [
    ("Vérification du dépôt universe",   _check_universe),
    ("Mise à jour des paquets",          _apt_update),
    ("Installation des dépendances",     _apt_install_deps),
    ("Compilation pjproject (limites)",  _compile_pjproject),
    ("Recompilation d'Asterisk",         _recompile_asterisk),
    ("Écriture des fichiers de config",  _write_configs),
    ("Activation du service Asterisk",   _enable_service),
]


def run_install(progress_cb=None):
    total = len(STEPS)
    for i, item in enumerate(STEPS):
        label, fn = item
        pct = int((i / total) * 100)
        if progress_cb:
            progress_cb(i, total, label, pct)
        fn()
    if progress_cb:
        progress_cb(total, total, "Installation terminée", 100)


# ============================================================
# 8. ASTERISK MANAGER
# ============================================================

def _systemctl(action):
    try:
        subprocess.run(["systemctl", action, "asterisk"],
                       check=False, capture_output=True, timeout=15)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass


def asterisk_status():
    try:
        r = subprocess.run(["systemctl", "is-active", "asterisk"],
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or "inconnu"
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "inconnu"


def asterisk_start():
    _systemctl("start")


def asterisk_stop():
    _systemctl("stop")


def asterisk_restart():
    _systemctl("restart")


# ============================================================
# 9. MENUS TERMINAL
# ============================================================

def menu_server():
    while True:
        clear_screen()
        print_header("GESTION DU SERVEUR ASTERISK")
        print("  Statut actuel      : " + asterisk_status())
        print("  Limite configurée  : " + str(MAX_CALLS) + " appels simultanés")
        print()
        print("  1. Démarrer")
        print("  2. Arrêter")
        print("  3. Redémarrer")
        print("  4. Rafraîchir le statut")
        print("  0. Retour")
        choice = ask("\nChoix : ")

        if choice == "1":
            asterisk_start()
        elif choice == "2":
            asterisk_stop()
        elif choice == "3":
            asterisk_restart()
        elif choice == "4":
            continue
        elif choice == "0":
            return
        else:
            print("Choix invalide.")
            pause()


def menu_users():
    while True:
        clear_screen()
        print_header("GESTION DES UTILISATEURS")
        users = list_users()
        if not users:
            print("  (aucun utilisateur)")
        else:
            print("  " + "Utilisateur".ljust(20) + "Mot de passe".ljust(25))
            print("  " + "-" * 45)
            for u in users:
                print("  " + u["username"].ljust(20) + u["password"].ljust(25))
        print()
        print("  1. Ajouter un utilisateur")
        print("  2. Supprimer un utilisateur")
        print("  3. Rafraîchir l'affichage")
        print("  0. Retour")
        choice = ask("\nChoix : ")

        if choice == "1":
            name = ask("Nom d'utilisateur : ")
            if not name:
                print("Nom vide, annulé.")
                pause()
                continue
            pwd = ask("Mot de passe (vide = auto) : ")
            pwd = pwd if pwd else None
            try:
                u = add_user(name, pwd)
            except ValueError as e:
                print("Erreur : " + str(e))
                pause()
                continue
            try:
                apply_all(list_users())
                reload_asterisk()
            except OSError as e:
                print("Erreur d'écriture : " + str(e))
                pause()
                continue
            print("Utilisateur '" + u["username"] + "' ajouté.")
            print("Mot de passe : " + u["password"])
            pause()

        elif choice == "2":
            name = ask("Nom d'utilisateur à supprimer : ")
            if not name or not user_exists(name):
                print("Utilisateur introuvable.")
                pause()
                continue
            delete_user(name)
            try:
                apply_all(list_users())
                reload_asterisk()
            except OSError as e:
                print("Erreur d'écriture : " + str(e))
                pause()
                continue
            print("Utilisateur '" + name + "' supprimé.")
            pause()

        elif choice == "3":
            continue
        elif choice == "0":
            return
        else:
            print("Choix invalide.")
            pause()


def menu_main():
    while True:
        clear_screen()
        print_header("ASTERISK DASHBOARD — 1000 APPELS SIMULTANÉS")
        print("  Statut serveur : " + asterisk_status())
        print("  Utilisateurs   : " + str(len(list_users())))
        print()
        print("  1. Gestion du serveur")
        print("  2. Gestion des utilisateurs")
        print("  3. Réappliquer toute la configuration")
        print("  0. Quitter")
        choice = ask("\nChoix : ")

        if choice == "1":
            menu_server()
        elif choice == "2":
            menu_users()
        elif choice == "3":
            try:
                apply_all(list_users())
                reload_asterisk()
                print("Configuration réappliquée.")
            except OSError as e:
                print("Erreur : " + str(e))
            pause()
        elif choice == "0":
            print("Au revoir.")
            return
        else:
            print("Choix invalide.")
            pause()


# ============================================================
# 10. BOOTSTRAP + MAIN
# ============================================================

def bootstrap_install():
    clear_screen()
    print_header("PREMIER LANCEMENT — INSTALLATION AUTOMATIQUE")
    print("Aucune saisie requise. L'installation démarre…\n")

    print("\nLancement de l'installation (peut prendre 10–20 min)…\n")

    def cb(step, total, message, percent):
        progress_bar(step, total, message, percent)

    try:
        run_install(cb)
        reload_asterisk()
        mark_installed()
        print("\n✅ Installation et configuration terminées.")
        print("   Le système est prêt pour 1000 appels simultanés.")
        pause()
        return True
    except Exception as e:
        print("\n❌ Échec de l'installation : " + str(e))
        print("   L'état n'a PAS été marqué comme installé.")
        print("   Relancez le script pour réessayer.")
        pause()
        return False


def main():
    if sys.platform != "linux":
        print("Ce script est prévu pour Linux (Ubuntu).")
        sys.exit(1)

    try:
        if os.geteuid() != 0:
            print("Ce script doit être lancé avec sudo (droits root requis).")
            sys.exit(1)
    except AttributeError:
        print("Impossible de vérifier les droits root sur ce système.")
        sys.exit(1)

    if not ASTERISK_ETC.exists():
        ASTERISK_ETC.mkdir(parents=True, exist_ok=True)

    ensure_templates_on_disk()
    _ensure_users_file()

    if is_first_run():
        if not bootstrap_install():
            sys.exit(1)

    menu_main()


if __name__ == "__main__":
    main()