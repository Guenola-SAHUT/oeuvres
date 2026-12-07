"""Generate and publish the working versions as a single root commit."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from commun import REPOSITORY, SCRATCH


REF = "refs/heads/apercus"
AUTHOR = "Alix ANNERAUD"
EMAIL = "alix@anneraud.fr"


def git(*arguments, env=None):
    return subprocess.check_output(["git", *arguments], cwd=REPOSITORY, env=env, text=True).strip()


def published_main():
    if git("branch", "--show-current") != "main" or git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Publiez les aperçus depuis la branche main sans modification locale.")
    current = git("rev-parse", "HEAD")
    remote = git("ls-remote", "--refs", "origin", "refs/heads/main").split()
    if not remote or current != remote[0]:
        raise ValueError("La branche main locale doit correspondre à origin/main.")
    return current


def main():
    if git("config", "user.name") != AUTHOR or git("config", "user.email") != EMAIL:
        raise ValueError(f"Configurez l’identité Git sur {AUTHOR} <{EMAIL}> avant de publier.")

    catalogue_commit = published_main()
    remote = git("ls-remote", "--refs", "origin", REF)
    previous = remote.split()[0] if remote else ""
    with TemporaryDirectory(prefix="publication-apercus-", dir=SCRATCH) as scratch:
        directory = Path(scratch)
        previews = directory / "apercus"
        subprocess.run(
            [sys.executable, "scripts/generer.py", "--versions-de-travail-seulement",
             "--dossier-apercus", str(previews)],
            cwd=REPOSITORY, check=True,
        )
        environment = os.environ | {"GIT_INDEX_FILE": str(directory / "index")}
        if previews.is_dir():
            git(f"--work-tree={directory}", "add", "-f", "--", "apercus", env=environment)
        tree = git("write-tree", env=environment)
        commit = git("commit-tree", tree, "-m", "chore(previews): publish working artwork images")
        identity = git("log", "-1", "--format=%an <%ae> %cn <%ce>", commit)
        if identity != f"{AUTHOR} <{EMAIL}> {AUTHOR} <{EMAIL}>":
            raise ValueError(f"Identité du commit inattendue : {identity}")
        print(git("log", "-1", "--format=%B", commit), flush=True)
        if published_main() != catalogue_commit:
            raise ValueError("La branche main a changé pendant la génération.")
        git("push", "origin", f"--force-with-lease={REF}:{previous}", f"{commit}:{REF}")
        print(f"Aperçus publiés : {commit}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
