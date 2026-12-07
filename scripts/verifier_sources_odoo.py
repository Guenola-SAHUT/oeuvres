"""Fetch the provisional Odoo sources and check their recorded fingerprints."""

import sys

from commun import artwork_source, catalogue_files, load_settings, source_digest, source_root


def main():
    root = source_root()
    count = 0
    for path in catalogue_files([]):
        settings = load_settings(path)
        if "source_url" not in settings:
            continue
        source = artwork_source(root, settings)
        if source_digest(source) != settings["source_sha256"]:
            raise ValueError(f"{path} : l’empreinte de la source Odoo a changé.")
        count += 1
    print(f"Sources Odoo vérifiées : {count}.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
