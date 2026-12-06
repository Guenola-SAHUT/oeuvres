"""Find probable duplicates with a perceptual hash."""

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

from commun import (
    DECODED_LIMIT, IMAGE_SUFFIXES, LOSSLESS_SUFFIXES, REPOSITORY, REVIEW, cv2, estimated_decoded_bytes, load_source, np, pyvips, read_yaml, slug,
    source_root, thumbnail, tifffile,
)


HASH_DISTANCE = 8
SAME_AREA = 0.98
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
    def area(self):
        return self.width * self.height

    @property
    def originals(self):
        return bool({slug(part) for part in self.path.parts[:-1]} & {"originaux", "scans"})

    @property
    def rank(self):
        """Order candidates before grouping: a larger image first, then a lossless file."""
        return (self.derivative, -self.area, not self.lossless, not self.originals, self.path.as_posix())

    def matches(self, other):
        aspect = (self.width * other.height) / (self.height * other.width)
        return 0.87 <= aspect <= 1 / 0.87 and (self.fingerprint ^ other.fingerprint).bit_count() <= HASH_DISTANCE


def fingerprint(pixels):
    grey = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    square = cv2.resize(grey, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    frequencies = cv2.dct(square)[:8, :8].flatten()[1:]
    return int.from_bytes(np.packbits(frequencies > np.median(frequencies)).tobytes())


def preference(group):
    """Order the members of a group: the file to keep comes first.

    Two files have the same definition when their pixel areas differ by at most 2 %, since
    a slightly different crop must not decide between a scan and a JPEG file. Among the
    files of the same definition as the largest, a lossless file comes before a JPEG file,
    then a file in a folder of originals or scans, then the larger area.
    """
    largest = max((member.area for member in group if not member.derivative), default=0)
    return sorted(group, key=lambda member: (member.derivative, member.area < SAME_AREA * largest,
                                             not member.lossless, not member.originals, -member.area,
                                             member.path.as_posix()))


def recommended(group):
    return group[0] if group and not group[0].derivative else None


def group_candidates(candidates):
    groups = []
    for candidate in sorted(candidates, key=lambda member: member.rank):
        for group in groups:
            if all(candidate.matches(member) for member in group):
                group.append(candidate)
                break
        else:
            groups.append([candidate])
    return [preference(group) for group in groups if len(group) > 1]


def review_groups(root):
    """Return stable group numbers and undecided groups for both review commands."""
    candidates, skipped, unreadable = scan(root)
    groups = group_candidates(candidates)
    decision_path = REPOSITORY / "catalogue" / "doublons.yaml"
    decisions = read_yaml(decision_path) if decision_path.is_file() else {"groups": []}
    decisions = decisions.get("groups") or []
    if not isinstance(decisions, list):
        raise ValueError(f"{decision_path}: groups must be a list.")
    decided_members = set()
    for decision in decisions:
        if not isinstance(decision, dict) or not isinstance(decision.get("members"), list):
            raise ValueError(f"{decision_path}: each group needs a members list.")
        members = tuple(sorted(decision["members"]))
        if members in decided_members:
            raise ValueError(f"{decision_path}: members are listed more than once.")
        decided_members.add(members)
        if decision.get("kept") is not None and decision["kept"] not in members:
            raise ValueError(f"{decision_path}: kept must be a member of its group.")
    group_members = {tuple(sorted(member.path.as_posix() for member in group)) for group in groups}
    stale = decided_members - group_members
    undecided = [(number, group) for number, group in enumerate(groups, 1)
                 if tuple(sorted(member.path.as_posix() for member in group)) not in decided_members]
    if stale:
        print(f"Décisions périmées : {len(stale)}. Les groupes modifiés ou absents doivent être revus.")
    return candidates, groups, undecided, skipped, unreadable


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
            pixels = thumbnail(path, 128, decoded=source).numpy()
            candidates.append(Candidate(relative, source.width, source.height, fingerprint(pixels)))
            del source
        except (OSError, ValueError, pyvips.Error, cv2.error, tifffile.TiffFileError):
            unreadable.append(relative)
    return candidates, skipped, unreadable


def gigabytes(value):
    """Format a size in bytes as gigabytes with a decimal comma."""
    return f"{value / 1e9:.1f}".replace(".", ",")


def quote(path):
    return "`` " + path.as_posix().replace("\n", "\\n") + " ``"


def report(root):
    candidates, groups, undecided, skipped, unreadable = review_groups(root)
    lines = [
        "# Doublons probables", "",
        f"{len(candidates)} images analysées. {len(undecided)} groupes à vérifier sur {len(groups)}.", "",
        "La comparaison tolère de petites différences de cadrage ou de couleur. Vérifier les groupes visuellement.",
        "La recommandation retient la définition la plus élevée parmi les fichiers dont le nom ne signale pas de capture ou de montage.",
        "Deux fichiers ont la même définition quand leurs surfaces en pixels diffèrent de 2 % au plus. Dans ce cas, un fichier sans perte (TIFF, PNG) passe avant un JPEG.", "",
    ]
    for index, group in undecided:
        lines.extend([f"## Groupe {index}", ""])
        if group[0].derivative:
            lines.extend(["Aucune source recommandée. Tous les noms signalent une capture ou un montage.", ""])
        for member in group:
            label = "**Source recommandée** " if member is group[0] and not member.derivative else ""
            kind = ", sans perte" if member.lossless else ""
            lines.append(f"- {label}{quote(member.path)} ({member.width} × {member.height} pixels{kind})")
        lines.append("")
    lines.extend([f"## Fichiers ignorés : taille décodée estimée de plus de {gigabytes(DECODED_LIMIT)} Go ({len(skipped)})", ""])
    lines.extend(f"- {quote(path)} ({gigabytes(estimate)} Go)" for path, estimate in skipped)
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
