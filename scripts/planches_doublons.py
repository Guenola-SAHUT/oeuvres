"""Build contact sheets and a local page to review probable duplicates."""

import argparse
import html
import json
from pathlib import Path
import textwrap

from PIL import Image, ImageDraw, ImageFont

from commun import REVIEW, source_root, thumbnail
from doublons import recommended, review_groups


SHEET_DIRECTORY = REVIEW / "doublons"
INDEX_PATH = SHEET_DIRECTORY / "index.html"
THUMBNAIL_LIMIT = 400
CELL_WIDTH = 470
CELL_HEIGHT = 540
PADDING = 24
try:
    FONT = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 15)
    TITLE_FONT = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 19)
except OSError:
    FONT = TITLE_FONT = ImageFont.load_default()


def contact_sheet(number, group, root):
    columns = min(3, len(group))
    rows = (len(group) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * CELL_WIDTH + PADDING * 2, rows * CELL_HEIGHT + PADDING * 2), "white")
    draw = ImageDraw.Draw(sheet)
    font, title_font = FONT, TITLE_FONT
    for index, member in enumerate(group):
        column, row = index % columns, index // columns
        left, top = PADDING + column * CELL_WIDTH, PADDING + row * CELL_HEIGHT
        is_recommended = member is recommended(group)
        draw.rectangle((left, top, left + CELL_WIDTH - 12, top + CELL_HEIGHT - 12), outline="#176b45" if is_recommended else "#b8b8b8", width=4 if is_recommended else 1)
        label = "SOURCE RECOMMANDÉE" if is_recommended else ("AUCUNE RECOMMANDATION" if index == 0 else "")
        if label:
            draw.text((left + 10, top + 8), label, fill="#176b45" if is_recommended else "#8a3600", font=title_font)
        image = thumbnail(root / member.path, THUMBNAIL_LIMIT).numpy()
        image = Image.fromarray(image)
        image.thumbnail((CELL_WIDTH - 36, 340), Image.Resampling.LANCZOS)
        image_left = left + (CELL_WIDTH - image.width) // 2
        image_top = top + 42 + (340 - image.height) // 2
        sheet.paste(image, (image_left, image_top))
        del image
        details_top = top + 390
        path_text = member.path.as_posix()
        path_lines = textwrap.wrap(path_text, width=58, break_long_words=True, break_on_hyphens=False)
        for line_number, path_line in enumerate(path_lines):
            draw.text((left + 10, details_top + line_number * 20), path_line, fill="#111111", font=font)
        source = root / member.path
        details_line = details_top + len(path_lines) * 20 + 4
        draw.text((left + 10, details_line), f"{member.width} × {member.height} pixels", fill="#333333", font=font)
        size_text = f"{source.stat().st_size:,}".replace(",", " ")
        draw.text((left + 10, details_line + 22), f"{size_text} octets | {source.suffix.lstrip('.').upper()}", fill="#333333", font=font)
    destination = SHEET_DIRECTORY / f"{number}.jpg"
    sheet.save(destination, "JPEG", quality=88, optimize=True)
    return destination


def write_index(groups, root):
    records = []
    for number, group in groups:
        sheet_path = contact_sheet(number, group, root)
        records.append({
            "number": number,
            "sheet": sheet_path.name,
            "recommended": recommended(group).path.as_posix() if recommended(group) else None,
            "members": [member.path.as_posix() for member in group],
        })
    data = json.dumps(records, ensure_ascii=False).replace("<", "\\u003c").replace("</", "<\\/")
    INDEX_PATH.write_text(PAGE.replace("__GROUPS__", data), encoding="utf-8")
    return INDEX_PATH


PAGE = r'''<!doctype html>
<html lang="fr"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Revue des doublons</title>
<style>
body{font:16px system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#222}h1{font-size:2rem}article{border-top:1px solid #bbb;padding:1.5rem 0}article img{max-width:100%;height:auto}fieldset{display:flex;flex-wrap:wrap;gap:1rem;border:0;padding:1rem 0}label{display:inline-flex;gap:.45rem;align-items:center}select{max-width:100%;padding:.4rem}button{position:sticky;bottom:1rem;padding:.8rem 1.2rem;background:#176b45;color:white;border:0;border-radius:.3rem;font-weight:bold;cursor:pointer}small{color:#555}.recommended{font-weight:bold;color:#176b45}
</style>
<h1>Revue des doublons</h1><p>Choisissez une décision pour chaque groupe. Les choix restent dans ce navigateur.</p>
<p><button id="export">Exporter</button> <span id="status" aria-live="polite"></span></p>
<main id="groups"></main>
<script>
const groups = __GROUPS__;
const key = "guenola-doublons-decisions-v1";
let choices;
try { choices = JSON.parse(localStorage.getItem(key) || "{}"); } catch { choices = {}; }
const escapeText = value => String(value).replace(/[&<>"']/g, character => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;", "'":"&#39;"}[character]));
const main = document.querySelector("main");
for (const group of groups) {
  const article = document.createElement("article");
  const recommended = group.recommended ? `<p class="recommended">Source recommandée : ${escapeText(group.recommended)}</p>` : `<p>Aucune source recommandée.</p>`;
  const options = group.members.map((member, index) => `<option value="${escapeText(member)}" ${member === group.recommended ? "selected" : ""}>${index + 1}. ${escapeText(member)}</option>`).join("");
  article.innerHTML = `<h2>Groupe ${group.number}</h2><img src="${escapeText(group.sheet)}" alt="Planche du groupe ${group.number}">${recommended}<fieldset aria-label="Décision du groupe ${group.number}"><label><input type="radio" name="g${group.number}" value="recommendation" ${group.recommended ? "" : "disabled"}> garder la recommandation</label><label><input type="radio" name="g${group.number}" value="other"> garder une autre version <select aria-label="Version à garder">${options}</select></label><label><input type="radio" name="g${group.number}" value="distincts"> ce ne sont pas des doublons</label></fieldset>`;
  main.append(article);
  const memberKey = JSON.stringify([...group.members].sort());
  const state = choices[memberKey];
  if (state) {
    const radio = article.querySelector(`input[value="${state.choice}"]`);
    if (radio) radio.checked = true;
    if (state.kept) article.querySelector("select").value = state.kept;
  }
  article.addEventListener("change", () => {
    const selected = article.querySelector("input:checked");
    choices[memberKey] = {choice: selected ? selected.value : "", kept: article.querySelector("select").value};
    localStorage.setItem(key, JSON.stringify(choices));
  });
}
document.querySelector("#export").addEventListener("click", () => {
  const result = ["groups:"];
  let exported = 0;
  for (const group of groups) {
    const memberKey = JSON.stringify([...group.members].sort());
    const state = choices[memberKey];
    if (!state || !state.choice) continue;
    result.push(`  - members: [${group.members.map(member => JSON.stringify(member).replace(/[\u2028\u2029]/g, character => character === "\u2028" ? "\\u2028" : "\\u2029")).join(", ")}]`);
    if (state.choice === "distincts") result.push("    distincts: true");
    else {
      const kept = state.choice === "recommendation" ? group.recommended : state.kept;
      if (!kept || !group.members.includes(kept)) { document.querySelector("#status").textContent = "Version choisie invalide. Vérifiez le groupe."; continue; }
      result.push(`    kept: ${JSON.stringify(kept)}`);
      result.push("    discarded:");
      for (const member of group.members.filter(member => member !== kept)) result.push(`      - ${JSON.stringify(member)}`);
    }
    exported++;
  }
  if (!exported) { document.querySelector("#status").textContent = "Aucun choix à exporter."; return; }
  const blob = new Blob([result.join("\n") + "\n"], {type:"text/yaml;charset=utf-8"});
  const link = document.createElement("a"); link.href = URL.createObjectURL(blob); link.download = "doublons.yaml"; link.click(); setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  document.querySelector("#status").textContent = "Fichier téléchargé. Placez-le dans catalogue/doublons.yaml.";
});
</script></html>'''


def main():
    parser = argparse.ArgumentParser(description="Crée les planches de revue des doublons probables.")
    parser.parse_args()
    try:
        SHEET_DIRECTORY.mkdir(parents=True, exist_ok=True)
        _, _, groups, _, _ = review_groups(source_root())
        print(write_index(groups, source_root()))
        print(f"{len(groups)} groupes à vérifier")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
