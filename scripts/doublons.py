"""Find probable duplicates with a perceptual hash."""

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

from commun import (
    DECODED_LIMIT, IMAGE_SUFFIXES, LOSSLESS_SUFFIXES, REVIEW, cv2, estimated_decoded_bytes, load_source, np, pyvips, slug,
    source_root, thumbnail,
)


HASH_DISTANCE = 8
DERIVATIVE = re.compile(r"(?:^|-)(?:captures?(?:-d-ecran)?|screenshots?|collages?|montages?|planches?|mosaiques?|triptyques?|diptyques?)(?:-|$)")


@dataclass(frozen=True)
class Candidate:
    path: Path
    width: int
    height: int
    fingerprint: int

    @property
    def derivative(self):
        return bool(DERIVATIVE.search(slug(self.path.as_posix())))

    @property
    def lossless(self):
        return self.path.suffix.lower() in LOSSLESS_SUFFIXES

    @property
    def rank(self):
        # A larger image comes first. For the same pixel size, a lossless file comes before a JPEG file.
        folders = {slug(part) for part in self.path.parts[:-1]}
        return (self.derivative, -(self.width * self.height), not self.lossless,
                not bool(folders & {"originaux", "scans"}), self.path.as_posix())

    def matches(self, other):
        aspect = (self.width * other.height) / (self.height * other.width)
        return 0.87 <= aspect <= 1 / 0.87 and (self.fingerprint ^ other.fingerprint).bit_count() <= HASH_DISTANCE


def fingerprint(pixels):
    grey = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    square = cv2.resize(grey, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    frequencies = cv2.dct(square)[:8, :8].flatten()[1:]
    return int.from_bytes(np.packbits(frequencies > np.median(frequencies)).tobytes())


def group_candidates(candidates):
    groups = []
    for candidate in sorted(candidates, key=lambda member: member.rank):
        for group in groups:
            if all(candidate.matches(member) for member in group):
                group.append(candidate)
                break
        else:
            groups.append([candidate])
    return [group for group in groups if len(group) > 1]


def scan(root):
    candidates, skipped, unreadable = [], [], []
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() not in IMAGE_SUFFIXES or not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        try:
            estimate = estimated_decoded_bytes(path)
            if estimate > DECODED_LIMIT:
                skipped.append((relative, estimate))
                continue
            source = load_source(path)
            pixels = thumbnail(path, 128).numpy()
            candidates.append(Candidate(relative, source.width, source.height, fingerprint(pixels)))
        except (OSError, pyvips.Error, cv2.error):
            unreadable.append(relative)
    return candidates, skipped, unreadable


def quote(path):
    return "`` " + path.as_posix().replace("\n", "\\n") + " ``"


def report(root):
    candidates, skipped, unreadable = scan(root)
    groups = group_candidates(candidates)
    lines = [
        "# Doublons probables", "",
        f"{len(candidates)} images analysées. {len(groups)} groupes à vérifier.", "",
        "La comparaison tolère de petites différences de cadrage ou de couleur. Vérifier les groupes visuellement.",
        "La recommandation retient la définition la plus élevée parmi les fichiers dont le nom ne signale pas de capture ou de montage.",
        "À définition égale, un fichier sans perte (TIFF, PNG) passe avant un JPEG.", "",
    ]
    for index, group in enumerate(groups, 1):
        lines.extend([f"## Groupe {index}", ""])
        if group[0].derivative:
            lines.extend(["Aucune source recommandée. Tous les noms signalent une capture ou un montage.", ""])
        for member in group:
            label = "**Source recommandée** " if member is group[0] and not member.derivative else ""
            kind = ", sans perte" if member.lossless else ""
            lines.append(f"- {label}{quote(member.path)} ({member.width} × {member.height} pixels{kind})")
        lines.append("")
    lines.extend([f"## Fichiers ignorés : taille décodée estimée de plus de {DECODED_LIMIT / 1e9:.1f} Go ({len(skipped)})", ""])
    lines.extend(f"- {quote(path)} ({estimate / 1e9:.1f} Go)" for path, estimate in skipped)
    lines.extend(["", f"## Fichiers illisibles ({len(unreadable)})", ""])
    lines.extend(f"- {quote(path)}" for path in unreadable)
    lines.append("")
    REVIEW.mkdir(parents=True, exist_ok=True)
    destination = REVIEW / "doublons.md"
    destination.write_text("\n".join(lines), encoding="utf-8")
    return destination


def main():
    parser = argparse.ArgumentParser(description="Recherche les photographies d’œuvres probablement en double.")
    parser.parse_args()
    try:
        print(report(source_root()))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
