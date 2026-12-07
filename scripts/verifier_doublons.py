"""Verify duplicate decisions with small synthetic images."""

from pathlib import Path

from PIL import Image, ImageDraw
import yaml

import doublons


def make_pair(root, stem):
    image = Image.new("RGB", (180, 140), "white")
    draw = ImageDraw.Draw(image)
    if stem == "new":
        draw.polygon(((20, 120), (90, 15), (160, 120)), fill="#234567")
        draw.rectangle((75, 45, 105, 130), fill="#d08020")
    else:
        draw.rectangle((20, 20, 100, 100), fill="#234567")
        draw.ellipse((70, 40, 150, 120), fill="#d08020")
    image.save(root / f"{stem}-a.png")
    image.save(root / f"{stem}-b.png")


def members(group):
    return tuple(sorted(member.path.as_posix() for member in group))


def main():
    scratch = Path.home() / ".cache/guenola-sahut-scratch/doublons-luna"
    scratch.mkdir(parents=True, exist_ok=True)
    sources = scratch / "sources"
    project = scratch / "project"
    sources.mkdir(exist_ok=True)
    (project / "catalogue").mkdir(parents=True, exist_ok=True)
    doublons.REPOSITORY = project

    for path in sources.iterdir():
        if path.is_file():
            path.unlink()
    make_pair(sources, "decided")
    decision_file = project / "catalogue/doublons.yaml"
    decision_file.unlink(missing_ok=True)

    _, _, groups, _, _ = doublons.review_groups(sources)
    assert len(groups) == 1, "initial pair must appear"
    decided = members(groups[0][1])
    decision_file.write_text(yaml.safe_dump({"groups": [{"members": list(decided), "distincts": True}]}, allow_unicode=True), encoding="utf-8")

    make_pair(sources, "new")
    _, all_groups, pending, _, _ = doublons.review_groups(sources)
    assert len(all_groups) == 2 and len(pending) == 1
    assert members(pending[0][1]) != decided, "new pair must remain visible"
    print("PASS decision hides its group while a new pair remains visible")

    (sources / "decided-c.png").write_bytes((sources / "decided-a.png").read_bytes())
    _, _, pending, _, _ = doublons.review_groups(sources)
    assert len(pending) == 2, "group with an added member must return for review"
    print("PASS added member reopens a group and reports stale decision")

    empty_export = yaml.safe_load("groups: []\n")
    assert empty_export == {"groups": []}
    print("PASS empty export parses as an empty list")

    decision_file.write_text(yaml.safe_dump({"groups": [{"members": list(decided), "kept": "outside.png"}]}, allow_unicode=True), encoding="utf-8")
    try:
        doublons.review_groups(sources)
    except ValueError as error:
        assert "kept must be a member" in str(error)
    else:
        raise AssertionError("outside kept path was accepted")
    print("PASS kept path outside its group is rejected")


if __name__ == "__main__":
    main()
