#!/usr/bin/env python3
# ============================================================
# OPSH : Mini-shell développé en Python
#
# Ce programme permet d'exécuter des commandes, de gérer les
# alias, les variables, les redirections, les pipes, les jobs,
# les commandes en arrière-plan et les scripts OPSH.
# ============================================================
import os   # Interactions avec le système : fichiers, processus, répertoires
import re   # Expressions régulières pour analyser les commandes
import shlex   # Découpage correct des commandes en arguments
import signal  # Gestion des signaux et des processus
import sys  # Accès aux entrées/sorties et à la fin du programme

# readline permet d'activer l'historique et la complétion avec Tab.
# S'il n'est pas disponible, le shell fonctionne quand même.

try:
    import readline
except ImportError:
    readline = None

# Alias : noms courts qui remplacent des commandes système classiques.
ALIASES = {
    "list": "ls", "show": "cat", "copy": "cp", "move": "mv",
    "del": "rm", "newdir": "mkdir", "newfile": "touch",
}

# Commandes internes : elles sont exécutées directement par OPSH,
# sans créer un nouveau processus.
BUILTINS = ["go", "quit", "path", "say", "info", "past", "osinfo",
            "export", "jobs", "fg", "bg"]

# Fichier où l'historique des commandes est sauvegardé.
HISTORY_FILE = os.path.expanduser("~/.opsh_history")

# Fichier de configuration chargé au démarrage du shell.
RC_FILE = os.path.expanduser("~/.opshrc")

# Signaux utilisés pour la gestion des jobs et du terminal.
JOB_SIGNALS = (signal.SIGINT, signal.SIGCHLD, signal.SIGTSTP,
               signal.SIGTTIN, signal.SIGTTOU)

class Opsh:
     """
    Classe principale du mini-shell OPSH.

    Elle gère :
    - la lecture des commandes,
    - l'expansion des variables,
    - l'exécution des commandes internes et externes,
    - les pipes, redirections et jobs,
    - l'exécution des scripts OPSH.
    """
    def __init__(self):
        # Variables définies par l'utilisateur dans le shell.
        self.vars = {}

        # Code de retour de la dernière commande exécutée
        self.last_status = 0

        # PID de la dernière commande lancée en arrière-plan.
        self.last_bg_pid = ""

        # Historique des commandes saisies pendant la session.
        self.history = []

        # Dictionnaire des jobs : commandes en arrière-plan ou en pause.
        self.jobs = {}

        # Numéro du prochain job.
        self.next_job = 1

        # Indique si le shell est lancé dans un terminal interactif.
        self.interactive = False

        # Copie du terminal utilisée pour gérer les groupes de processus.
        self.tty = None

        # Identifiant du groupe de processus du shell.
        self.shell_pgid = 0
        
        # Lorsqu'un processus fils se termine, on met à jour la liste des jobs.
        signal.signal(signal.SIGCHLD, self.on_sigchld)

    def on_sigchld(self, signum, frame):
         """
        Fonction appelée lorsqu'un processus fils se termine.

        Elle vérifie les jobs actifs et supprime ceux qui sont terminés.
        """
        for num, job in list(self.jobs.items()):
            alive = []

            # On vérifie chaque processus du job sans bloquer le shell.
            for pid in job["pids"]:
                try:
                    done, status = os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    done = pid

                # Si le processus est toujours actif, on le garde.
                if done != pid:
                    alive.append(pid)
            if alive:
                job["pids"] = alive
            else:
                # Tous les processus du job sont terminés.
                print(f"\n[{num}]+ Done {job['cmd']}")
                del self.jobs[num]

    def get_var(self, name):
        """
        Retourne la valeur d'une variable spéciale ou définie par l'utilisateur.
        """
        if name == "?":
            # $? : code de retour de la dernière commande.
            return str(self.last_status)
            
        if name == "!":
            # $! : PID de la dernière commande en arrière-plan.
            return str(self.last_bg_pid)
        if name == "$":
            # $$ : PID du shell OPSH.
            return str(os.getpid())

        # On cherche d'abord dans les variables du shell,
        # puis dans les variables d'environnement.
         return self.vars.get(name, os.environ.get(name, ""))

    def expand(self, line):
        """
        Remplace les variables, les calculs et les substitutions
        de commandes avant l'exécution de la ligne.
        """
        out, i, quote = "", 0, None

        while i < len(line):
            c = line[i]

             # Gestion des guillemets simples et doubles.
            if c == "'" and quote != '"':
                quote = None if quote == "'" else "'"
                out += c
                i += 1
            elif c == '"' and quote != "'":
                quote = None if quote == '"' else '"'
                out += c
                i += 1
            elif quote == "'":
                out += c
                i += 1

            # $((...)) : calcul arithmétique.
            elif line.startswith("$((", i):
                end = line.index("))", i)
                expr = self.expand(line[i + 3:end])
                
                # On remplace les noms de variables par leurs valeurs.
                expr = re.sub(r"[A-Za-z_][A-Za-z0-9_]*",
                              lambda v: self.get_var(v.group()) or "0", expr)
                
                out += self.arith(expr)
                i = end + 2
                
            # $(commande) : substitution de commande.    
            elif line.startswith("$(", i):
                end = self.matching_paren(line, i + 1)
                out += self.capture(line[i + 2:end])
                i = end + 1

            # `commande` : ancienne syntaxe de substitution de commande.
            elif c == "`":
                end = line.index("`", i + 1)
                out += self.capture(line[i + 1:end])
                i = end + 1

            # ${variable} : autre façon d'utiliser une variable.
            elif line.startswith("${", i):
                end = line.index("}", i)
                out += self.get_var(line[i + 2:end])
                i = end + 1

            # $variable : remplacement simple d'une variable.
            elif c == "$" and i + 1 < len(line):
                m = re.match(r"[A-Za-z_][A-Za-z0-9_]*|[?!$]", line[i + 1:])
                
                if m:
                    out += self.get_var(m.group())
                    i += 1 + len(m.group())
                else:
                    out += c
                    i += 1
                    
            else:
                out += c
                i += 1
        return out

    @staticmethod
    def matching_paren(s, start):
        """
        Trouve la parenthèse fermante correspondante.
        """
        depth = 0

        for j in range(start, len(s)):
            depth += {"(": 1, ")": -1}.get(s[j], 0)
            if depth == 0:
                return j
                
        raise SyntaxError("missing )")

    @staticmethod
    def arith(expr):
        """
        Calcule une expression arithmétique simple.
        Exemple : $((5 + 3))
        """
        # Vérifie que l'expression contient seulement des chiffres
        # et des opérateurs autorisés.
        if not re.fullmatch(r"[\d\s+\-*/%()]*", expr):
            raise SyntaxError(f"bad arithmetic: {expr}")

        # La division devient une division entière.
        return str(int(eval(expr.replace("/", "//"))))
       

    def capture(self, cmdline):
        """
        Exécute une commande et récupère son résultat.

        Cette fonction est utilisée pour $(commande) et `commande`.
        """
        r, w = os.pipe()
        pid = os.fork()

        if pid == 0:
            # Processus fils : il exécute la commande.
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            self.interactive = False
            os.close(r)

            # La sortie standard est redirigée vers le tube.
            os.dup2(w, 1)
            os.close(w)
            
            self.run_line(cmdline)
            sys.stdout.flush()
            os._exit(self.last_status)

        # Processus parent : il lit le résultat envoyé par le fils.
        os.close(w)

        with os.fdopen(r) as f:
            data = f.read()
            
        os.waitpid(pid, 0)

        return data.rstrip("\n")

    @staticmethod
    def split_pipes(line):
        """
        Sépare la ligne en plusieurs commandes selon le symbole '->'.

        Exemple : list -> grep txt
        """
        parts, cur, quote, i = [], "", None, 0

        while i < len(line):
            c = line[i]

            # On ignore les pipes situés entre guillemets.
            if c in "'\"":
                quote = None if quote == c else (c if quote is None else quote)
                
            if quote is None and line.startswith("->", i):
                parts.append(cur)
                cur, i = "", i + 2
                continue
                
            cur += c
            i += 1
            
        parts.append(cur)

        return [p.strip() for p in parts]

    @staticmethod
    def parse_command(text):
        """
        Analyse une commande : arguments, redirections et arrière-plan.
        """
        lex = shlex.shlex(text, posix=True, punctuation_chars="<>&")
        lex.whitespace_split = True
        tokens = list(lex)

        argv, infile, outfile, append, bg = [], None, None, False, False
        i = 0

        while i < len(tokens):
            t = tokens[i]

            # > : écraser un fichier.
            # >> : ajouter à la fin d'un fichier.
            if t in (">", ">>"):
                outfile, append = tokens[i + 1], t == ">>"
                i += 2

            # < : lire l'entrée depuis un fichier.
            elif t == "<":
                infile = tokens[i + 1]
                i += 2

            # & : lancer la commande en arrière-plan.
            elif t == "&":
                bg = True
                i += 1
                
            else:
                argv.append(t)
                i += 1

            # Remplacement de l'alias par la commande réelle.
            if argv and argv[0] in ALIASES:
                 argv[0] = ALIASES[argv[0]]
                
        return argv, infile, outfile, append, bg

    def give_terminal(self, pgid):
        """
        Donne le contrôle du terminal à un groupe de processus.
        """
        if self.interactive and pgid:
            try:
                os.tcsetpgrp(self.tty, pgid)
            except OSError:
                pass

    @staticmethod
    def signal_job(job, sig):
         """
        Envoie un signal à tous les processus d'un job.
        """
        try:
            os.killpg(job["pgid"], sig)
        except (ProcessLookupError, PermissionError, TypeError, OSError):
            # Si l'envoi au groupe échoue, on envoie le signal
            # processus par processus.
            for pid in job["pids"]:
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass

    def find_job(self, args):
        """
        Recherche un job à partir de son numéro.

        Exemple : fg 1 ou bg %1
        """
        if args:
            try:
                num = int(args[0].lstrip("%"))
            except ValueError:
                return None
        else:
            # Sans numéro, on prend le dernier job.
            num = max(self.jobs, default=None)
        return num if num in self.jobs else None

    def run_foreground(self, job):
        """
        Remet un job au premier plan et attend sa fin.
        """
        signal.signal(signal.SIGINT, signal.SIG_IGN)

        try:
            self.give_terminal(job["pgid"])
            self.signal_job(job, signal.SIGCONT)
            return self.wait_for(job["pids"], job["cmd"], job["pgid"])
            
        finally:
            # Le shell récupère le contrôle du terminal.
            self.give_terminal(self.shell_pgid)
            signal.signal(signal.SIGINT, signal.default_int_handler)

    def kill_stopped_jobs(self):
        """
        Termine les jobs encore en pause lorsque le shell se ferme.
        """
        for job in list(self.jobs.values()):
            if job["state"] == "Stopped":
                self.signal_job(job, signal.SIGHUP)
                self.signal_job(job, signal.SIGCONT)

    def builtin(self, argv):
        """
        Exécute une commande interne d'OPSH.
        """
        cmd, args = argv[0], argv[1:]

        if cmd == "go":
            # go : change de répertoire courant.
            target = args[0] if args else os.path.expanduser("~")
            
            try:
                os.chdir(os.path.expanduser(target))
            except OSError as e:
                print(f"go: {target}: {e.strerror}", file=sys.stderr)
                return 1
                
        elif cmd == "quit":
            # quit : ferme le shell et sauvegarde l'historique.
            self.kill_stopped_jobs()
            self.save_history()
            sys.exit(int(args[0]) if args else 0)
            
        elif cmd == "path":
            # path : affiche le répertoire courant.
            print(os.getcwd())
            
        elif cmd == "say":
            # say : affiche du texte à l'écran.
            print(" ".join(args))
            
        elif cmd == "osinfo":
            # osinfo : affiche les informations du module.
            print("Systèmes d'Exploitation -- UIR/ESIN")
            
        elif cmd == "info":
            # info : affiche l'aide et les fonctionnalités d'OPSH.
            print("builtins : " + ", ".join(BUILTINS))
            print("aliases  : " + ", ".join(f"{k}={v}" for k, v in ALIASES.items()))
            print("pipe : cmd1 -> cmd2   redirections: > >> <   background: &")
            print("jobs : Ctrl-Z stops the foreground job, jobs / fg / bg manage it")
        elif cmd == "past":
            # past : affiche l'historique des commandes.
            for n, h in enumerate(self.history, 1):
                print(f"{n:>4}  {h}")
                
        elif cmd == "export":
            # export : définit une variable d'environnement.
            for a in args:
                name, _, value = a.partition("=")
                os.environ[name] = value if "=" in a else self.vars.get(name, "")
                
        elif cmd == "jobs":
            # jobs : affiche les commandes en arrière-plan ou en pause.
            for num, job in list(self.jobs.items()):
                print(f"[{num}] {job['pids'][-1]} {job['state']} {job['cmd']}")
                
        elif cmd == "fg":
            # fg : ramène un job au premier plan.
            num = self.find_job(args)
            
            if num is None:
                print("fg: no such job", file=sys.stderr)
                return 1
                
            job = self.jobs.pop(num)
            print(job["cmd"])
            return self.run_foreground(job)
            
        elif cmd == "bg":
            # bg : relance un job en arrière-plan.
            num = self.find_job(args)
            
            if num is None:
                print("bg: no such job", file=sys.stderr)
                return 1
                
            job = self.jobs[num]
            job["state"] = "Running"
            self.signal_job(job, signal.SIGCONT)
            print(f"[{num}]+ {job['cmd']} &")
            
        return 0

    def run_line(self, line):
        """
        Analyse et exécute une ligne de commande saisie par l'utilisateur.
        """
        line = line.strip()

        # Ignore les lignes vides et les commentaires.
        if not line or line.startswith("#"):
            return
            
        try:
            # Remplacement des variables et des substitutions.
            line = self.expand(line)
            
            # Affectation d'une variable : nom=valeur
            m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
            
            if m:
                self.vars[m.group(1)] = shlex.split(m.group(2))[0] if m.group(2) else ""
                
                if m.group(1) in os.environ:
                    os.environ[m.group(1)] = self.vars[m.group(1)]
                    
                self.last_status = 0
                return

            # Séparation des commandes selon les pipes.
            commands = [self.parse_command(p) for p in self.split_pipes(line)]
            
        except (SyntaxError, ValueError, IndexError, ZeroDivisionError) as e:
            print(f"opsh: syntax error: {e}", file=sys.stderr)
            self.last_status = 2
            return

        # Vérifie qu'aucune partie du pipe n'est vide.
        if any(not c[0] for c in commands):
            print("opsh: syntax error near '->'", file=sys.stderr)
            self.last_status = 2
            return
            
        self.last_status = self.run_pipeline(commands, line)

    def run_pipeline(self, commands, text):
         """
        Exécute une ou plusieurs commandes, avec ou sans pipe.
        """
        background = commands[-1][4]

        # Si c'est une seule commande interne, elle est exécutée directement.
        if len(commands) == 1 and commands[0][0][0] in BUILTINS and not background:
            return self.run_builtin_redirected(commands[0])

        # Pour les commandes externes, on crée des processus fils.
        signal.signal(signal.SIGINT, signal.SIG_IGN)

        try:
            return self.fork_pipeline(commands, text, background)
            
        finally:
            signal.signal(signal.SIGINT, signal.default_int_handler)

    def fork_pipeline(self, commands, text, background):
        """
        Crée les processus nécessaires à l'exécution des commandes.

        Cette fonction gère aussi les pipes et les commandes en arrière-plan.
        """
        pids, prev_read = [], None

        use_pg = self.interactive or background
        pgid = 0

        for idx, (argv, infile, outfile, append, _) in enumerate(commands):
            last = idx == len(commands) - 1

            # Création d'un tube pour relier les commandes d'un pipe.
            if not last:
                r, w = os.pipe()

            # Création d'un processus fils.
            pid = os.fork()
            if pid == 0:

                # Code exécuté par le processus fils.
                if use_pg:
                    try:
                        os.setpgid(0, pgid)
                        
                        if self.interactive and not background:
                            self.give_terminal(os.getpgrp())
                            
                    except OSError:
                        pass

                # Le fils utilise les signaux par défaut.
                for s in JOB_SIGNALS:
                    signal.signal(s, signal.SIG_DFL)

                # Connexion de l'entrée du processus au tube précédent.
                if prev_read is not None:
                    os.dup2(prev_read, 0)
                    os.close(prev_read)

                # Connexion de la sortie du processus au tube suivant.
                if not last:
                    os.close(r)
                    os.dup2(w, 1)
                    os.close(w)
                try:
                    # Application des redirections <, > et >>.
                    self.apply_redirections(infile, outfile, append)

                    # Commande interne exécutée directement.
                    if argv[0] in BUILTINS:
                        status = self.builtin(argv)
                        sys.stdout.flush()
                        os._exit(status)

                    # Commande externe : remplacement du processus fils.
                    os.execvp(argv[0], argv)
                    
                except FileNotFoundError as e:
                    if e.filename:
                        msg = f"{e.filename}: no such file"
                    else:
                        msg = f"command not found: {argv[0]}"
                        
                    print(f"opsh: {msg}", file=sys.stderr)
                    os._exit(127)
                    
                except OSError as e:
                    print(f"opsh: {e.filename or argv[0]}: {e.strerror}", file=sys.stderr)
                    os._exit(126)

            # Le parent enregistre les processus créés.
            if use_pg:
                if pgid == 0:
                    pgid = pid
                    
                try:
                    os.setpgid(pid, pgid)
                except OSError:
                    pass
                    
            pids.append(pid)
            
            if prev_read is not None:
                os.close(prev_read)
                
            if not last:
                os.close(w)
                prev_read = r

        # Commande lancée en arrière-plan.
        if background:
            num = self.next_job
            self.next_job += 1
            
            self.jobs[num] = {"pids": list(pids), "cmd": text.rstrip("& "),
                              "state": "Running", "pgid": pgid}
            
            self.last_bg_pid = pids[-1]
            print(f"[{num}] {pids[-1]}")
            return 0

        # Commande au premier plan : le shell attend la fin.
        try:
            self.give_terminal(pgid)
            return self.wait_for(pids, text, pgid)
            
        finally:
            self.give_terminal(self.shell_pgid)

    def wait_for(self, pids, text="", pgid=None):
        """
        Attend la fin des processus d'une commande au premier plan.
        """
        status, stopped = 0, []

        for pid in pids:
            try:
                _, st = os.waitpid(pid, os.WUNTRACED)
            except ChildProcessError:
                continue

            # Si le processus a été mis en pause avec Ctrl+Z.
            if os.WIFSTOPPED(st):
                stopped.append(pid)
                status = 128 + os.WSTOPSIG(st)
                continue
                
            status = os.waitstatus_to_exitcode(st)
            
            if status < 0:
                print()
                status = 128 - status

        # Les processus arrêtés deviennent des jobs.
        if stopped:
            num = self.next_job
            self.next_job += 1
            
            self.jobs[num] = {"pids": stopped, "cmd": text.rstrip("& "),
                              "state": "Stopped", "pgid": pgid}
            
            print(f"\n[{num}]+ Stopped {text.rstrip('& ')}")
            
        return status

    @staticmethod
    def apply_redirections(infile, outfile, append):
        """
        Applique les redirections d'entrée et de sortie.
        """
        if infile:
            # < fichier : lit l'entrée depuis un fichier.
            fd = os.open(infile, os.O_RDONLY)
            os.dup2(fd, 0)
            os.close(fd)
            
        if outfile:
            # > fichier : écrase le fichier.
            # >> fichier : ajoute à la fin du fichier.
            flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
            fd = os.open(outfile, flags, 0o644)
            os.dup2(fd, 1)
            os.close(fd)

    def run_builtin_redirected(self, cmd):
        """
        Exécute une commande interne avec redirection.
        """
        argv, infile, outfile, append, _ = cmd

        # Sauvegarde des entrées/sorties originales.
        saved = os.dup(0), os.dup(1)

        try:
            sys.stdout.flush()
            self.apply_redirections(infile, outfile, append)
            status = self.builtin(argv)
            sys.stdout.flush()
            
        except (OSError, ValueError) as e:
            print(f"opsh: {e}", file=sys.stderr)
            status = 1
        finally:
            # Restauration des entrées/sorties originales.
            os.dup2(saved[0], 0)
            os.dup2(saved[1], 1)
            os.close(saved[0])
            os.close(saved[1])
            
        return status

    def parse_block(self, lines, i, ends):
        """
        Analyse les blocs d'un script OPSH.

        Elle gère :
        - if / then / else / fi,
        - for / do / done,
        - while / do / done.
        """
        nodes = []

        while i < len(lines):
            line = lines[i].strip()
            word = line.split()[0] if line else ""

            # Fin du bloc courant.
            if word in ends:
                return nodes, i
                
            if word == "if":
                # Condition if : on récupère then et else.
                cond = line[2:].strip()
                then_part, i = self.parse_block(lines, i + 2, ("else", "fi"))
                else_part = []
                
                if lines[i].strip() == "else":
                    else_part, i = self.parse_block(lines, i + 1, ("fi",))
                    
                nodes.append(("if", cond, then_part, else_part))
                
            elif word == "for":
                # Boucle for : for variable in valeurs.
                parts = line.split()
                body, i = self.parse_block(lines, i + 2, ("done",))
                nodes.append(("for", parts[1], " ".join(parts[3:]), body))
                
            elif word == "while":
                # Boucle while : répète tant que la commande réussit.
                body, i = self.parse_block(lines, i + 2, ("done",))
                nodes.append(("while", line[5:].strip(), body))
                
            elif line and not line.startswith("#"):
                # Commande simple.
                nodes.append(("cmd", line))
                
            i += 1
            
        return nodes, i

    def run_nodes(self, nodes):
        """
        Exécute les instructions d'un script OPSH.
        """
        for node in nodes:
            kind = node[0]
            
            if kind == "cmd":
                # Exécution d'une commande simple.
                self.run_line(node[1])
                
            elif kind == "if":
                # Si la commande retourne 0, on exécute then.
                # Sinon, on exécute else s'il existe.
                self.run_line(node[1])
                self.run_nodes(node[2] if self.last_status == 0 else node[3])
                
            elif kind == "for":
                # Boucle for : chaque valeur est stockée dans la variable.
                for value in shlex.split(self.expand(node[2])):
                    self.vars[node[1]] = value
                    self.run_nodes(node[3])
                    
            elif kind == "while":
                # Boucle while : répète tant que la condition réussit.
                while True:
                    self.run_line(node[1])
                    
                    if self.last_status != 0:
                        break
                        
                    self.run_nodes(node[2])

    def run_script(self, path):
        """
        Exécute un fichier script OPSH.
        """
        with open(path) as f:
            text = f.read()
            
        # Permet d'écrire then ou do sur la même ligne que if ou for.
        text = re.sub(r";\s*(then|do)\b", r"\n\1", text)

        nodes, _ = self.parse_block(text.splitlines(), 0, ())
        self.run_nodes(nodes)

        return self.last_status

    def setup_readline(self):
        """
        Configure l'historique et la complétion avec Tab.
        """
        if not readline:
            return
            
        try:
            # Chargement de l'historique précédent.
            readline.read_history_file(HISTORY_FILE)
            
            self.history = [readline.get_history_item(i)
                            for i in range(1, readline.get_current_history_length() + 1)]
        except OSError:
            pass
        # Mots proposés par la complétion.
        words = BUILTINS + list(ALIASES)

        def complete(text, state):
            """
            Fonction de complétion avec la touche Tab.
            """
            # Si l'utilisateur tape le début d'une commande,
            # on propose les commandes internes et les alias.
            if readline.get_line_buffer().split()[:1] in ([], [text]):
                options = [w for w in words if w.startswith(text)]
            else:
                # Sinon, on propose les fichiers du répertoire courant.
                d, base = os.path.split(text)
                
                try:
                    options = [os.path.join(d, f) + ("/" if os.path.isdir(os.path.join(d or ".", f)) else "")
                               for f in os.listdir(d or ".") if f.startswith(base)]
                except OSError:
                    options = []
                    
            return options[state] if state < len(options) else None

        readline.set_completer(complete)
        readline.set_completer_delims(" \t")

        if "libedit" in (readline.__doc__ or ""):
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")

    def save_history(self):
        """
        Sauvegarde l'historique dans un fichier.
        """
        if readline:
            try:
                readline.write_history_file(HISTORY_FILE)
            except OSError:
                pass

    def load_rc(self):
        """
        Charge le fichier de configuration ~/.opshrc au démarrage.
        """
        if os.path.exists(RC_FILE):
            with open(RC_FILE) as f:
                for line in f:
                    self.run_line(line)

    def setup_job_control(self):
        """
        Active la gestion des jobs si OPSH est lancé dans un terminal.
        """
        if os.isatty(0):
            self.interactive = True
            self.tty = os.dup(0)
            self.shell_pgid = os.getpgrp()

            # Le shell garde le contrôle des signaux liés au terminal.
            for s in (signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):
                signal.signal(s, signal.SIG_IGN)

    def repl(self):
        """
        Boucle principale du shell.

        Le shell lit une commande, l'analyse puis l'exécute.
        """
        self.setup_readline()
        self.setup_job_control()
        self.load_rc()
        while True:
            try:
                line = input("opsh> ")
            except KeyboardInterrupt:
                # Ctrl+C : ne ferme pas le shell, affiche un nouveau prompt.
                print()
                continue
            except EOFError:
                # Ctrl+D : ferme le shell.
                print()
                break
                
            if line.strip():
                self.history.append(line)
            self.run_line(line)
        self.kill_stopped_jobs()
        self.save_history()

def main():
    """
    Point d'entrée du programme.
    """
    shell = Opsh()

    # Si un fichier script est donné, OPSH l'exécute.
    if len(sys.argv) > 1:
        sys.exit(shell.run_script(sys.argv[1]))

    # Sinon, OPSH démarre en mode interactif.
    shell.repl()



# Le programme démarre uniquement lorsqu'il est exécuté directement.
if __name__ == "__main__":
    main()
