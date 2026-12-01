"""Check that each permit's route is DRAWN the way the permit describes it.

    python audit_routes.py "C:\\path\\to\\permits"            # every PDF in the folder, one by one
    python audit_routes.py "C:\\path\\to\\permits" --trip     # also all of them together as one trip

For each permit: reads it the same way the app does, builds the route the same way the app does,
then compares the drawing with the permit road by road.  Distances printed on permits are often
rough, so a road only counts as WRONG when the drawing is far off (see SUSPECT_* below); every
other warning the server gives is listed too.  Needs internet for map data (or the download cache).
"""
import argparse
import glob
import json
import os
import sys

import app as A
import extract_route as X
import reader

# a drawn road is suspect when it is this far off the permit's miles (both must hold)
SUSPECT_RATIO = (0.5, 1.8)
SUSPECT_MILES = 2.0


def audit_geojson(out):
    """[(problem text)] for one /v1/route answer."""
    problems = []
    for f in out["geojson"]["features"]:
        p = f["properties"]
        pm, mm = p.get("permit_miles") or 0.0, p.get("map_miles") or 0.0
        if pm and abs(mm - pm) >= SUSPECT_MILES and not (SUSPECT_RATIO[0] <= (mm / pm) <= SUSPECT_RATIO[1]):
            problems.append(f"road #{p.get('seq')} {p.get('road')}: drawn {mm:.1f} mi, permit {pm:.1f} mi")
    for w in out.get("warnings", []):
        if "map length" in w:
            continue          # covered above, with the tolerance
        problems.append(w)
    return problems


def read_leg(path):
    data = open(path, "rb").read()
    leg, text, method = reader.read_permit(data, llm=None)
    issues, _ = X.validate(leg, text)
    return X.enrich(leg), method, issues


def route(legs):
    try:
        return A.route(A.RouteRequest(legs=legs)), None
    except Exception as e:  # noqa: BLE001  (HTTPException with the break details)
        return None, getattr(e, "detail", None) or f"{type(e).__name__}: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--trip", action="store_true", help="also route all permits together, in travel order")
    ap.add_argument("--json", help="write the full report here")
    a = ap.parse_args()
    pdfs = sorted(glob.glob(os.path.join(a.folder, "*.pdf")))
    if not pdfs:
        sys.exit(f"No PDF files in {a.folder}")
    report, legs, bad = [], [], 0
    for path in pdfs:
        name = os.path.basename(path)
        try:
            leg, method, issues = read_leg(path)
        except Exception as e:  # noqa: BLE001
            print(f"\n=== {name}\n  NOT READ: {e}")
            report.append({"file": name, "read_error": str(e)}); bad += 1
            continue
        legs.append(leg)
        out, err = route([leg])
        probs = [f"NOT DRAWN: {json.dumps(err)[:300]}"] if err else audit_geojson(out)
        print(f"\n=== {name}  [{leg['state']}, {len(leg['steps'])} steps, reader: {method}]")
        for i in issues:
            print(f"  read check: {i}")
        for p in probs:
            print(f"  - {p}")
        if not probs:
            print("  OK")
        bad += bool(probs)
        report.append({"file": name, "state": leg["state"], "read_checks": issues, "problems": probs})
    if a.trip and len(legs) > 1:
        ordered = A.order(A.OrderRequest(legs=legs))["legs"]
        out, err = route(ordered)
        probs = [f"NOT DRAWN: {json.dumps(err)[:300]}"] if err else audit_geojson(out)
        print(f"\n=== whole trip ({' -> '.join(l['state'] for l in ordered)})")
        for p in probs:
            print(f"  - {p}")
        report.append({"file": "(whole trip)", "problems": probs})
    if a.json:
        json.dump(report, open(a.json, "w"), indent=1)
    print(f"\n{len(pdfs) - bad} of {len(pdfs)} permits drawn without problems.")


if __name__ == "__main__":
    main()
