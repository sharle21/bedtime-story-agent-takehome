"""Build a blind human-rating sheet from saved story pairs, and (separately) score the answers.

Usage (from the project root):
    python -m experiments.make_human_sheet [--source results/comparison.json] [--seed 7]
        -> results/human/human_rating.html  (open in a browser; answers are kept in the page and can be exported)
        -> results/human/human_key.json     (which side was which system; do NOT open this before rating)

    python -m experiments.make_human_sheet --score path/to/ratings.json
        -> compares the human preferences with each automated measure

The page shows only the request and two stories, in random order, with no system names.
"""

import argparse
import html
import json
import random
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bedtime story ratings</title>
<style>
 body{font-family:system-ui,sans-serif;max-width:1100px;margin:0 auto;padding:16px;line-height:1.5;color:#222;background:#fafafa}
 h1{font-size:1.4rem} .pair{background:#fff;border:1px solid #ddd;border-radius:10px;padding:16px;margin:20px 0}
 .req{background:#eef3ff;padding:10px 12px;border-radius:8px;margin-bottom:12px}
 .cols{display:grid;grid-template-columns:1fr 1fr;gap:16px} @media(max-width:800px){.cols{grid-template-columns:1fr}}
 .story{border:1px solid #e3e3e3;border-radius:8px;padding:12px;background:#fcfcfc} .story h3{margin-top:0}
 .choices label{margin-right:18px;font-weight:600;cursor:pointer} textarea{width:100%;margin-top:8px}
 #bar{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:8px 0;z-index:5}
 button{padding:8px 14px;border-radius:8px;border:1px solid #888;background:#fff;cursor:pointer}
 .done{border-color:#7bbf7b}
</style></head><body>
<div id="bar"><b>Progress:</b> <span id="count">0</span> / __N__ rated
 &nbsp; <button onclick="exportRatings()">Download my ratings (JSON)</button></div>
<h1>Which bedtime story would you rather read aloud to this child?</h1>
<p>For each request, read both stories and choose the one you prefer as a parent reading aloud. Judge the whole experience:
imagination, warmth, how well it fits the request and the child's age, and how it ends. If you cannot tell, choose
&ldquo;About equal&rdquo;. Your answers save automatically in this browser.</p>
__PAIRS__
<script>
const N=__N__; const KEY="__STORAGE__"; let data=JSON.parse(localStorage.getItem(KEY)||"{}");
function save(){localStorage.setItem(KEY,JSON.stringify(data));document.getElementById("count").textContent=Object.values(data).filter(d=>d.choice).length;
 document.querySelectorAll(".pair").forEach(p=>p.classList.toggle("done",!!(data[p.dataset.id]&&data[p.dataset.id].choice)));}
function setChoice(id,v){data[id]=Object.assign(data[id]||{},{choice:v});save();}
function setNote(id,v){data[id]=Object.assign(data[id]||{},{note:v});save();}
function exportRatings(){const blob=new Blob([JSON.stringify(data,null,2)],{type:"application/json"});
 const a=document.createElement("a");a.href=URL.createObjectURL(blob);a.download="human_ratings.json";a.click();}
document.querySelectorAll(".pair").forEach(p=>{const d=data[p.dataset.id];if(d){if(d.choice){const r=p.querySelector(`input[value="${d.choice}"]`);if(r)r.checked=true;}
 if(d.note)p.querySelector("textarea").value=d.note;}});save();
</script></body></html>"""


def paragraphs(text: str) -> str:
    return "".join(f"<p>{html.escape(p)}</p>" for p in text.strip().split("\n\n") if p.strip())


def build(
    source: Path, seed: int, systems: tuple[str, str] | None = None, storage: str = "bedtime_ratings_v1", min_gap: float = 0.0
) -> tuple[str, list[dict[str, Any]]]:
    """``systems`` selects two systems from an ablation file (results/ablation.json); by default the
    B1+ vs. B4 pairs of results/comparison.json are used. ``min_gap`` keeps only pairs whose word
    counts differ by at least that fraction."""
    rows = json.loads(source.read_text())
    rng = random.Random(seed)
    pairs, key = [], []
    for i, r in enumerate(rows):
        if systems:
            if not all(s in r["stories"] for s in systems):
                continue
            sx = {"title": "", "story": r["stories"][systems[0]]}
            sy = {"title": "", "story": r["stories"][systems[1]]}
            wx, wy = len(sx["story"].split()), len(sy["story"].split())
            if abs(wx - wy) / max(wx, wy) < min_gap:
                continue
            first_is_x = rng.random() < 0.5
            a, b = (sx, sy) if first_is_x else (sy, sx)
            first_label, second_label = (systems if first_is_x else systems[::-1])
        else:
            if "story" not in r.get("b1plus", {}) or not r["b4"].get("story"):
                continue
            b4_first = rng.random() < 0.5
            a, b = (r["b4"], r["b1plus"]) if b4_first else (r["b1plus"], r["b4"])
            first_label, second_label = ("B4", "B1+") if b4_first else ("B1+", "B4")
        pid = f"pair{i + 1:02d}"
        age = f" (for a child aged {r['target_age']})" if r.get("target_age") else ""
        pairs.append(
            f'<div class="pair" data-id="{pid}"><div class="req"><b>{i + 1}. Request:</b> {html.escape(r["request"])}{age}</div>'
            f'<div class="cols"><div class="story"><h3>Story A: {html.escape(a["title"] or "")}</h3>{paragraphs(a["story"])}</div>'
            f'<div class="story"><h3>Story B: {html.escape(b["title"] or "")}</h3>{paragraphs(b["story"])}</div></div>'
            f'<div class="choices"><label><input type="radio" name="{pid}" value="A" onchange="setChoice(\'{pid}\',\'A\')"> A is better</label>'
            f'<label><input type="radio" name="{pid}" value="B" onchange="setChoice(\'{pid}\',\'B\')"> B is better</label>'
            f'<label><input type="radio" name="{pid}" value="equal" onchange="setChoice(\'{pid}\',\'equal\')"> About equal</label></div>'
            f'<textarea rows="2" placeholder="Optional: what made the difference?" oninput="setNote(\'{pid}\',this.value)"></textarea></div>'
        )
        key.append({"pair": pid, "case": r["id"], "A": first_label, "B": second_label,
                    "words_A": len(a["story"].split()), "words_B": len(b["story"].split())})
    return PAGE.replace("__N__", str(len(pairs))).replace("__STORAGE__", storage).replace("__PAIRS__", "\n".join(pairs)), key


def score_systems(ratings_path: Path, key_path: Path, source: Path, x: str, y: str) -> None:
    """Score a sheet built from an ablation file: human preference vs. the blind evaluator and vs. length."""
    ratings = json.loads(ratings_path.read_text())
    key = {k["pair"]: k for k in json.loads(key_path.read_text())}
    rows = {r["id"]: r for r in json.loads(source.read_text())}
    human = {}
    for pid, k in key.items():
        choice = ratings.get(pid, {}).get("choice")
        if choice:
            human[pid] = k[choice] if choice in ("A", "B") else "equal"
    decisive = [p for p in human if human[p] in (x, y)]
    longer = {p: (key[p]["A"] if key[p]["words_A"] > key[p]["words_B"] else key[p]["B"]) for p in key}
    print(f"\nHUMAN PREFERENCE over {len(human)} rated pairs: {x} {sum(human[p] == x for p in decisive)}, {y} {sum(human[p] == y for p in decisive)}, equal {len(human) - len(decisive)}")
    print(f"  the humans preferred the LONGER story in {sum(human[p] == longer[p] for p in decisive)}/{len(decisive)} decisive pairs")
    ev = {}
    for p in decisive:
        c = next(c for c in rows[key[p]["case"]]["comparisons"] if (c["x"], c["y"]) == (x, y))
        if c["verdict"] in (x, y):
            ev[p] = c["verdict"]
    print(f"  the blind evaluator agreed with the humans in {sum(ev[p] == human[p] for p in ev)}/{len(ev)} pairs where both were decisive")


def score(ratings_path: Path, key_path: Path, comparison_path: Path) -> None:
    ratings = json.loads(ratings_path.read_text())
    key = {k["pair"]: k for k in json.loads(key_path.read_text())}
    comp = {r["id"]: r for r in json.loads(comparison_path.read_text())}
    human, evaluator, longer, ingain = {}, {}, {}, {}
    for pid, k in key.items():
        choice = ratings.get(pid, {}).get("choice")
        if not choice:
            continue
        human[pid] = k[choice] if choice in ("A", "B") else "equal"
        row = comp[k["case"]]
        votes = [p["winner"] for p in row["pairwise"]]
        evaluator[pid] = "B4" if votes == ["B4", "B4"] else "B1+" if votes == ["B1+", "B1+"] else "split"
        wa, wb = k["words_A"], k["words_B"]
        longer[pid] = k["A"] if wa > wb else k["B"] if wb > wa else "equal"
        gain = None
        s1, s4 = row["b1plus"].get("inloop"), row["b4"].get("inloop")
        if s1 and s4 and s1["scores"] and s4["scores"]:
            gain = sum(s4["scores"].values()) / len(s4["scores"]) - sum(s1["scores"].values()) / len(s1["scores"])
        ingain[pid] = "B4" if gain is not None and gain > 0 else "split"
    n = len(human)
    decisive = [p for p in human if human[p] in ("B4", "B1+")]
    wins = sum(human[p] == "B4" for p in decisive)
    print(f"\nHUMAN PREFERENCE over {n} rated pairs: B4 {wins}, B1+ {len(decisive) - wins}, equal {n - len(decisive)}")
    for name, measure in (("held-out evaluator", evaluator), ("longer story", longer), ("in-loop judges (B4 always scores higher)", ingain)):
        both = [p for p in decisive if measure[p] in ("B4", "B1+")]
        agree = sum(measure[p] == human[p] for p in both)
        print(f"  agreement with {name:42} {agree}/{len(both)} of the pairs where both are decisive")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", default="results/comparison.json")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", default="results/human/human_rating.html")
    parser.add_argument("--key", default="results/human/human_key.json")
    parser.add_argument("--score", help="path to the exported human_ratings.json")
    parser.add_argument("--systems", nargs=2, metavar=("X", "Y"), help="compare two systems from an ablation file")
    parser.add_argument("--min-gap", type=float, default=0.0, help="keep pairs whose lengths differ by at least this fraction")
    parser.add_argument("--storage", default="bedtime_ratings_v1", help="browser storage key, so two sheets do not mix")
    args = parser.parse_args()
    if args.score:
        if args.systems:
            score_systems(Path(args.score), ROOT / args.key, ROOT / args.source, *args.systems)
        else:
            score(Path(args.score), ROOT / args.key, ROOT / args.source)
        return
    page, key = build(ROOT / args.source, args.seed, tuple(args.systems) if args.systems else None, args.storage, args.min_gap)
    (ROOT / args.out).write_text(page, encoding="utf-8")
    (ROOT / args.key).write_text(json.dumps(key, indent=2), encoding="utf-8")
    print(f"wrote {args.out} with {len(key)} pairs; the answer key is in {args.key} (do not open it before rating)")


if __name__ == "__main__":
    main()
