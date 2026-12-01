"""Tests solve()/build_runs()/to_geojson() on small synthetic road networks."""
import sys
sys.path.insert(0, "/home/claude/out/server")
import route_builder as rb


def way(wid, node_ids, coords, **tags):
    return {"type": "way", "id": wid, "nodes": node_ids,
            "geometry": [{"lat": la, "lon": lo} for la, lo in coords], "tags": tags}


def leg(state, steps):
    return {"state": state, "steps": [dict(road=r, miles=m, kind="road", text=t or r) for r, m, t in steps]}


def graph(*ways, legidx=0):
    g = rb.Graph(); g.add_overpass({"elements": list(ways)}, legidx); return g


A, B, C, D, E = (32.0, -91.0), (32.0, -90.9), (32.0, -90.8), (32.0, -90.7), (32.0, -90.6)
P6, P7 = (32.1, -90.88), (32.1, -90.72)
I20 = way(100, [1, 2, 3, 4, 5], [A, B, C, D, E], highway="motorway", ref="I 20", oneway="no")
I220 = way(200, [2, 6, 7, 4], [B, P6, P7, D], highway="motorway", ref="I 220", oneway="no")

ok = True
def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, extra)

# 1. detour I-20 -> I-220 -> I-20 must be followed even though I-20 straight is shorter
L = [leg("LA", [("I-20 W", 5.8, None), ("I-220 W", 23.0, None), ("I-20 W", 5.8, None)])]
runs = rb.build_runs(L)
res = rb.solve(graph(I20, I220), runs, A, E)
used6 = any(abs(c[1] - -90.88) < 1e-9 for c in res[1]["coords"])
check("detour followed through I-220", used6 and len(runs) == 3, f"runs={[r.key for r in runs]}")
gj, warns = rb.to_geojson(runs, res)
check("geojson has one feature per road", len(gj["features"]) == 3, f"map_miles={[f['properties']['map_miles'] for f in gj['features']]}")

# 2. without the I-220 requirement the router would go straight (control)
runs2 = rb.build_runs([leg("LA", [("I-20", 40, None)])])
res2 = rb.solve(graph(I20, I220), runs2, A, E)
check("control: plain I-20 stays on I-20", all(abs(c[0] - 32.0) < 1e-9 for c in res2[0]["coords"]))

# 3. roads that do not connect -> NoPath, not a guess
I220b = way(200, [2, 6, 7, 40], [B, P6, P7, (32.0, -90.7001)], highway="motorway", ref="I 220", oneway="no")
I20b = way(100, [1, 2, 3, 4, 5], [A, B, C, (32.0, -90.7), E], highway="motorway", ref="I 20", oneway="no")
try:
    rb.solve(graph(I20b, I220b), runs, A, E); check("disconnected roads rejected", False)
except rb.NoPath as e:
    check("disconnected roads rejected", True, str(e)[:60])

# 4. ramp link between two roads
R1 = way(300, [11, 12], [(33.0, -90.0), (33.0, -89.9)], highway="motorway", ref="I 20", oneway="no")
LK = way(350, [12, 13, 14], [(33.0, -89.9), (33.01, -89.89), (33.02, -89.9)], highway="motorway_link", oneway="yes")
R2 = way(400, [14, 15], [(33.02, -89.9), (33.1, -89.8)], highway="primary", ref="US 80", oneway="no")
runs4 = rb.build_runs([leg("MS", [("I-20", 5, None), ("US-80", 7, None)])])
res4 = rb.solve(graph(R1, LK, R2), runs4, (33.0, -90.0), (33.1, -89.8))
check("ramp (link) joins I-20 to US-80", len(res4[1]["coords"]) >= 2)
try:
    rb.solve(graph(R1, R2), runs4, (33.0, -90.0), (33.1, -89.8)); check("no link -> no path", False)
except rb.NoPath:
    check("no link -> no path", True)

# 5. one-way carriageway cannot be driven backwards
ONE = way(100, [1, 2, 3, 4, 5], [A, B, C, D, E], highway="motorway", ref="I 20", oneway="yes")
try:
    rb.solve(graph(ONE), rb.build_runs([leg("LA", [("I-20", 40, None)])]), E, A); check("wrong-way travel rejected", False)
except rb.NoPath:
    check("wrong-way travel rejected", True)

# 6. TX-style names normalise to the same road as OSM refs
for printed, osm in [("IH20", "I 20"), ("SH43", "TX 43"), ("US79", "US 79"), ("FM107", "FM 107"), ("SL256", "Loop 256"), ("IH45WFR", "I 45")]:
    r = rb.build_runs([leg("TX", [(printed, 1, None)])])[0]
    check(f"{printed} matches OSM ref '{osm}'", rb.way_matches(r, {"ref": osm}, {0}))
r = rb.build_runs([leg("TX", [("US79", 1, None)])])[0]
check("same number, other road type does not match", not rb.way_matches(r, {"ref": "FM 79"}, {0}) and not rb.way_matches(r, {"ref": "I 79"}, {0}))
check("multi-ref OSM way matches", rb.way_matches(r, {"ref": "US 79;TX 43"}, {0}))

# 7. local street found by name (SC-style 'GLENN ST')
rn = rb.build_runs([leg("SC", [("L-166", 0.1, "Turn LEFT onto L-166 (GLENN ST)(Route not Permitable)")])])[0]
check("street matched by name", rb.way_matches(rn, {"name": "Glenn St"}, {0}) and "not_permitted" not in rn.flags)

# 8. length mismatch is reported
bad = rb.build_runs([leg("LA", [("I-20", 200.0, None)])])
gj, w = rb.to_geojson(bad, rb.solve(graph(I20), bad, A, E))
check("length mismatch warned", len(w) == 1, w[0] if w else "")

# 9. not_permitted flag surfaces
legs9 = [{"state": "SC", "steps": [{"road": "L-166", "miles": 0.1, "kind": "not_permitted", "text": "L-166"}]}]
check("not_permitted carried to run", "not_permitted" in rb.build_runs(legs9)[0].flags)

# 10. overpass query is well-formed text
q = rb.overpass_query("TX", rb.build_runs([leg("TX", [("IH20", 1, None), ("SH43", 1, "Turn left onto SH43 (MARSHALL AVE)")])]))
check("overpass query built", "ISO3166-2\"=\"US-TX" in q and "out geom" in q
      and "(I|IH|Interstate)[ -]?0*(20)" in q and "(TX|SH|SR|" in q and ")[ -]?0*(43)" in q)
check("query asks for road type + number, not bare numbers", "(20|43)" not in q)
check("spur: permit SS 16 and map 'Spur 16' are the same road", rb.canon("SS16")[0] == rb.canon("Spur 16")[0])
nm = rb._names("Turn onto US-281 [AMERICAN LEGION MEMORIAL HIGHW] [TRUCK] [LOADED ROUTE DESTINATION SH 0178 NM LINE] [CRAIG W FR]")
check("junk bracket text is not a street name", nm == {"AMERICAN LEGION MEMORIAL HIGHW"}, nm)
r_trunc = rb.Run("US281", "US-281", 0, "TX"); r_trunc.names = nm
check("cut-off permit name matches the full map name",
      rb.way_matches(r_trunc, {"name": "American Legion Memorial Highway"}, {0}))

# 11. saved downloads: a road counts as already downloaded only when a download recorded it, or an
#     old (unrecorded) download holds enough of it.  Scraps that came along as cross streets of
#     other roads' downloads do not count (US-82 west of Sherman TX was missing that way).
def us82_piece(wid, lon0, lon1):
    return way(wid, [wid * 10, wid * 10 + 1], [(33.67, lon0), (33.67, lon1)], highway="trunk", ref="US 82")
long82 = {"elements": [us82_piece(500, -96.6, -97.2)]}          # ~35 mi
runs11 = rb.build_runs([leg("TX", [("US82", 18.6, None)])])
check("old download with enough of the road: no new download",
      "US82" in rb._saved_roads(long82, set(), runs11, "TX"))
check("road recorded as complete: no new download",
      "US82" in rb._saved_roads({"elements": []}, {"US82"}, runs11, "TX"))
check("cross-street scraps in recorded downloads: download the road",
      "US82" not in rb._saved_roads({"elements": []}, set(), runs11, "TX"))

# 12. a short permit road (FM 678, 0.5 mi) that the map labels where the permit's miles point is
#     driven there; a nearer unlabelled cross street must not stand in for it just because the
#     drive is shorter (it drew the FM 678 turnaround 7-10 miles short).
MI = 0.01725                                    # degrees of longitude per mile at 33 N
x = lambda mi: -96.70 - mi * MI
S, N = 33.0, 33.0072                            # US-82 and SH 99, 0.5 mi apart
U82 = way(600, [1, 2, 3, 4], [(S, x(0)), (S, x(11.5)), (S, x(18)), (S, x(21))], highway="trunk", ref="US 82")
S99 = way(610, [10, 11, 12, 13, 14], [(N, x(6)), (N, x(8)), (N, x(11.5)), (N, x(18)), (N, x(21))],
          highway="primary", ref="TX 99")
CROSS = way(620, [2, 12], [(S, x(11.5)), (N, x(11.5))], highway="tertiary")
FM678 = way(630, [3, 13], [(S, x(18)), (N, x(18))], highway="tertiary", ref="FM 678")
runs12 = rb.build_runs([leg("TX", [("US82", 18, None), ("FM678", 0.5, None), ("SH99", 6, None)])])
res12 = rb.solve(graph(U82, S99, CROSS, FM678), runs12, (S, x(0)), (N, x(8)))
fm_lons = [c[1] for c in res12[1]["coords"]]
check("labelled FM 678 used, not the nearer cross street",
      fm_lons and all(abs(lo - x(18)) < 1e-6 for lo in fm_lons) and not res12[1].get("substitute"), fm_lons)

# 13. a permit that ends a road on its frontage road ('Merge onto US82SFR e', 0.28 mi, 'Take US377
#     Ramp') may drive that much unnamed frontage road (450 m, over the usual 400 m hop).  Without
#     it the route drove 4 miles past the exit on US-82 and turned back (TX: exit 624, Whitesboro).
E82 = way(700, [1, 2, 3], [(S, x(0)), (S, x(9.7)), (S, x(14))], highway="trunk", ref="US 82", oneway="yes")
SFR = way(710, [2, 20], [(S, x(9.7)), (S - 0.0005, x(9.98))], highway="tertiary")
U377 = way(720, [20, 21], [(S - 0.0005, x(9.98)), (S - 0.07, x(9.98))], highway="primary", ref="US 377")
fr_steps = [("US82", 9.7, "Take Exit 624 toward US-377"), ("US82", 0.05, "Merge onto US82SFR e"),
            ("US82", 0.28, "Take US377 Ramp se"), ("US377", 4.8, "Arrive at destination.")]
runs13 = rb.build_runs([leg("TX", fr_steps)])
check("frontage miles read from the permit", abs(runs13[0].frontage_miles - 0.28) < 1e-9 and runs13[1].frontage_miles == 0,
      [r.frontage_miles for r in runs13])
try:
    res13 = rb.solve(graph(E82, SFR, U377), runs13, (S, x(0)), (S - 0.07, x(9.98)))
    check("permit frontage road used to reach the next road", res13[1]["coords"] and
          max(abs(c[1] - x(0)) for c in res13[0]["coords"]) < 10 * MI, res13[0]["metres"])   # not on to mile 14
except rb.NoPath as e:
    check("permit frontage road used to reach the next road", False, str(e))
plain = [(r, m, "Take US377 Ramp se" if "SFR" in t else t) for r, m, t in fr_steps]
try:
    rb.solve(graph(E82, SFR, U377), rb.build_runs([leg("TX", plain)]), (S, x(0)), (S - 0.07, x(9.98)))
    check("control: 450 m unnamed road not allowed without a permit frontage road", False)
except rb.NoPath:
    check("control: 450 m unnamed road not allowed without a permit frontage road", True)

# 14. TX junction addresses: 'FM0423, 1.0mi S of FM0423 & US0380' is found where the two roads meet
#     in the map data, then 1 mile south along FM 423 (a place-name search cannot find it).
j = rb.parse_junction("FM0423, 1.0mi S of FM0423 & US0380", "TX")
check("junction address read", j and (j["road"], j["miles"], j["dir"], j["a"], j["b"]) == ("FM423", 1.0, "S", "FM423", "US380"), j)
check("other addresses are not junctions", rb.parse_junction("Waskom, TX", "TX") is None
      and rb.parse_junction("LA STATE LINE", "TX") is None)
lats = [33.25 - 0.005 * i for i in range(15)]                       # FM 423 north-south, every ~550 m
fm423 = way(800, list(range(800, 815)), [(la, -96.88) for la in lats], highway="secondary", ref="FM 423")
us380 = way(810, [820, 806, 821], [(lats[6], -96.95), (lats[6], -96.88), (lats[6], -96.80)], highway="primary", ref="US 380")
p = rb.locate_junction("FM0423, 1.0mi S of FM0423 & US0380", "TX", near=[(lats[6], -96.90)],
                       fetch_roads=lambda st, keys, raws: {"elements": [fm423, us380]})
mi_s = (lats[6] - p[0]) * 69.0 if p else None
check("junction found, then 1 mile south along FM 423", p and abs(p[1] + 96.88) < 1e-9 and 0.9 < mi_s < 1.3, (p, mi_s))
sh91 = way(830, [830, 831], [(33.30, -96.70), (33.30, -96.65)], highway="primary", ref="TX 91")
us75 = way(840, [840, 841], [(33.40, -96.6512), (33.20, -96.6512)], highway="motorway", ref="US 75")
p0 = rb.locate_junction("SH0091, 0.0mi N of SH0091 & US0075", "TX", near=None,
                        fetch_roads=lambda st, keys, raws: {"elements": [sh91, us75]})
check("interchange (roads only joined by ramps): closest approach used", p0 and abs(p0[0] - 33.30) < 1e-9, p0)

# 15. permit detour 'Exit 70 ...; Take Next Entrance after ...': off at the exit, the frontage road,
#     back on at the next entrance, even though staying on the highway is shorter.
yl = lambda mi: 33.80 - mi * 0.0145                              # southbound, ~1 mile per 0.0145 deg
HWY = way(900, [1, 2, 3, 4, 5], [(yl(0), -96.58), (yl(2), -96.58), (yl(2.3), -96.58), (yl(2.6), -96.58), (yl(4), -96.58)],
          highway="motorway", ref="US 75", oneway="yes")
OFF = way(910, [2, 21], [(yl(2), -96.58), (yl(2.1), -96.581)], highway="motorway_link", oneway="yes")
FRT = way(920, [21, 22], [(yl(2.1), -96.581), (yl(2.5), -96.581)], highway="tertiary", name="North Highway 75", oneway="yes")
ON = way(930, [22, 4], [(yl(2.5), -96.581), (yl(2.6), -96.58)], highway="motorway_link", oneway="yes")
det_steps = [("US75", 2.0, "Continue straight on US75 sw"),
             ("US75", 2.0, "DETOUR: Exit 70 toward FM-84; Take Next Entrance after FM84/TEXOMA DRIVE")]
runs15 = rb.build_runs([leg("TX", det_steps)])
check("detour exit read from the permit", runs15[0].detour_exits == ["70"], runs15[0].detour_exits)
g15 = graph(HWY, OFF, FRT, ON)
res15 = rb.solve(g15, runs15, (yl(0), -96.58), (yl(4), -96.58), detour_nodes={0: {2}})
lons15 = {c[1] for c in res15[0]["coords"]}
check("detour drives the frontage road, not the closed highway", -96.581 in lons15
      and (yl(2.3), -96.58) not in res15[0]["coords"], res15[0]["coords"])
res15b = rb.solve(graph(HWY, OFF, FRT, ON), runs15, (yl(0), -96.58), (yl(4), -96.58))
check("control: without the detour the highway is driven", (yl(2.3), -96.58) in res15b[0]["coords"])

# 16. a long road with a ramp loop at every interchange must not blow up the search
# (LA I-20, 162 mi: every lap of a cloverleaf counted as "more miles on I-20", a new search label
# each time, until the server ran out of memory)
N16, ways16 = 200, []
lon16 = [-92.0 + i * 0.01 for i in range(N16 + 1)]           # ~0.58 mi apart, ~116 mi in all
ways16.append(way(1600, list(range(1, N16 + 2)), [(31.0, lo) for lo in lon16],
                  highway="motorway", ref="I 20", oneway="no"))
for i in range(1, N16 + 1, 2):                                 # a one-way ramp loop at every other node
    lo = lon16[i - 1]
    ways16.append(way(17000 + i, [i, 10000 + i, 20000 + i, i],
                      [(31.0, lo), (31.003, lo + 0.002), (31.003, lo - 0.002), (31.0, lo)],
                      highway="motorway_link", oneway="yes"))
runs16 = rb.build_runs([leg("LA", [("I-20 W", 116.0, None)])])
saved16 = rb.MAX_LABELS
rb.MAX_LABELS = 60_000          # the old exact comparison needed far more than this here
try:
    res16 = rb.solve(graph(*ways16), runs16, (31.0, lon16[0]), (31.0, lon16[-1]))
    check("ramp loops on a long road: route found within the search limit",
          all(abs(c[0] - 31.0) < 1e-9 for c in res16[0]["coords"]))
except Exception as e:  # noqa: BLE001
    check("ramp loops on a long road: route found within the search limit", False, f"{type(e).__name__}: {e}")
# a search that still grows too large is retried without the permit's minimum miles, not a crash
rb.MAX_LABELS = 5
try:
    g16 = graph(*ways16)
    masks16 = {wid: ({0} if wid == 1600 else set()) for wid in g16.ways}
    out16 = rb._search_or_none(g16, 1, masks16, [set(range(1, N16 + 2))], [1], lambda s: 0.0,
                               {N16 + 1}, None, [150000.0], None)
    check("search over the limit reports 'not found' (caller falls back)", out16 == (None, 0), out16)
except Exception as e:  # noqa: BLE001
    check("search over the limit reports 'not found' (caller falls back)", False, f"{type(e).__name__}: {e}")
finally:
    rb.MAX_LABELS = saved16

if __name__ == "__main__":
    print("\nALL PASS" if ok else "\nFAILURES")
    sys.exit(0 if ok else 1)
