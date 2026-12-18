import json,sys,hashlib
from pathlib import Path
from datetime import datetime,timezone
from shapely.geometry import shape,Point,box
from shapely.ops import unary_union,transform
from shapely import make_valid
from pyproj import Transformer
src,out=map(Path,sys.argv[1:3])
out.mkdir(parents=True,exist_ok=True)
now=datetime.now(timezone.utc)
dt=lambda s:datetime.fromisoformat(s.replace("Z","+00:00"))
read=lambda p:json.loads(p.read_text())
def write(p,x): p.write_text(json.dumps(x,allow_nan=False,separators=(",",":")))
project=Transformer.from_crs(4326,3035,always_xy=True).transform

import urllib.request, zipfile, io, struct
with urllib.request.urlopen("https://naturalearth.s3.amazonaws.com/50m_physical/ne_50m_land.zip",timeout=45) as response:
    raw=response.read(12000001)
if len(raw)>12000000: raise ValueError("Land mask too large")
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    shp=z.read("ne_50m_land.shp")
from shapely.geometry import Polygon
land_parts=[]
pos=100
while pos+8<=len(shp):
    length=struct.unpack_from(">i",shp,pos+4)[0]*2
    rec=shp[pos+8:pos+8+length];pos+=8+length
    if len(rec)<44 or struct.unpack_from("<i",rec)[0]!=5: continue
    nparts,npoints=struct.unpack_from("<2i",rec,36)
    starts=list(struct.unpack_from("<"+"i"*nparts,rec,44))+[npoints]
    coords=list(struct.iter_unpack("<dd",rec[44+4*nparts:44+4*nparts+16*npoints]))
    rings=[Polygon(coords[a:b]) for a,b in zip(starts,starts[1:]) if b-a>=4]
    # Shapefile outer rings clockwise; holes counterclockwise.
    outer=[p for p in rings if not p.exterior.is_ccw]
    holes=[p for p in rings if p.exterior.is_ccw]
    for p in outer:
        g=make_valid(p).intersection(box(-5,38,30,48))
        if not g.is_empty: land_parts.append(g.difference(unary_union([q for q in holes if p.covers(q.representative_point())])))
land_geo=unary_union(land_parts)
rome=land_geo.covers(Point(12.5,41.9))
sea=land_geo.covers(Point(18.5,38.5))
print("Land mask checks: Rome",rome,"Ionian Sea",sea)
if not rome or sea: raise ValueError("Land mask sanity check failed")

domain=transform(project,land_geo)
def observed_points(o):
    all_pts=[transform(project,Point(c['lon'],c['lat'])) for c in o['cells'] if isinstance(c.get('lon'),(float,int)) and isinstance(c.get('lat'),(float,int)) and -180<=c['lon']<=180 and -90<=c['lat']<=90]
    return [p for p in all_pts if domain.covers(p)],len(all_pts)
modes=("A","B","AB")
latest=[]
for h in (4,8,16,24,36):
    paths=[src/"experimental_forecast"/m/f"{h}h.geojson" for m in modes]
    if not all(p.exists() for p in paths): continue
    products=dict(zip(modes,map(read,paths)))
    valid=products["A"]["metadata"]["forecast_valid_at"]
    if any(p["metadata"]["forecast_valid_at"]!=valid for p in products.values()) or dt(valid)<=now: continue
    key=hashlib.sha256(b"".join(p.read_bytes() for p in paths)).hexdigest()[:20]
    archive={"horizon":h,"valid":valid,"captured":now.isoformat(),**products}
    p=out/f"forecast_{h}_{key}.json"
    if not p.exists(): write(p,archive)
    latest.append({"horizon":h,"valid":valid,"archive":p.name,**{m:{"features":len(products[m]["features"]),"tracks":products[m]["metadata"]["tracker_count"],"radar_features":len(products[m].get("radar_reference",{}).get("features",[]))} for m in modes}})
obs=[]
for p in (src/"observations").glob("*.json"):
    try:
        o=read(p);obs.append((dt(o["observed_at"]),o))
    except (ValueError,KeyError): pass
rows=[]
radar_results=[]
for p in sorted(out.glob("forecast_*.json")):
    d=read(p);valid=dt(d["valid"])
    if not obs or (now-valid).total_seconds()<7200: continue
    t,o=min(obs,key=lambda x:abs((x[0]-valid).total_seconds()))
    if abs((t-valid).total_seconds())>1800: continue
    pts,total_pts=observed_points(o)
    row={"id":p.stem,"horizon":d["horizon"],"valid":d["valid"],"captured":d.get("captured"),"observed":t.isoformat(),"n":len(pts),"n_full_domain":total_pts,"n_excluded":total_pts-len(pts)}
    for m in modes:
        g=unary_union([transform(project,make_valid(shape(f["geometry"]))) for f in d[m]["features"]])
        row[m]={"area_km2":g.area/1e6,"inside":sum(g.covers(x) for x in pts) if pts and not g.is_empty else None,"mean_km":sum(g.distance(x) for x in pts)/len(pts)/1000 if pts and not g.is_empty else None,"tracks":d[m]["metadata"]["tracker_count"],"status":"no_centroids_in_domain" if not pts else "no_geometry" if g.is_empty else "computed"}
    rows.append(row)
for p in sorted(out.glob("forecast_4_*.json")):
    d=read(p)
    for m in modes:
        groups={}
        for f in d[m].get("radar_reference",{}).get("features",[]):
            groups.setdefault(f["properties"]["valid_at"],[]).append(f)
        for v,fs in groups.items():
            target=dt(v)
            if not obs or (now-target).total_seconds()<7200: continue
            t,o=min(obs,key=lambda x:abs((x[0]-target).total_seconds()))
            if abs((t-target).total_seconds())>1800: continue
            g=unary_union([transform(project,make_valid(shape(f["geometry"]))) for f in fs])
            pts,total_pts=observed_points(o)
            radar_results.append({"id":p.stem,"mode":m,"valid":v,"observed":t.isoformat(),"n":len(pts),"n_full_domain":total_pts,"n_excluded":total_pts-len(pts),"inside":sum(g.covers(x) for x in pts) if pts else 0,"status":"computed" if pts else "no_centroids_in_domain","area_km2":g.area/1e6,"mean_km":sum(g.distance(x) for x in pts)/len(pts)/1000 if pts else None})
write(out/"summary.json",{"generated_at":now.isoformat(),"latest":latest,"results":rows,"radar_results":radar_results,"verification_domain":"Natural Earth 50m land within lon -5..30, lat 38..48; same as experimental engine; applied to both polygon and land-clipped radar reference diagnostics","note":"Experimental centroid coverage, not object tracking accuracy. No centroids in domain does not establish absence of precipitation. Historical archives preserved and re-evaluated."})

# Append-only, paired A/B/AB forecast-verification ledger.
# The evaluation starts on 2026-12-18 UTC. Older archives remain in the
# historical summary but are deliberately excluded from this new series.
evaluation_start = datetime(2026, 12, 18, tzinfo=timezone.utc)
protocol_path = out / "evaluation_protocol.json"
if not protocol_path.exists():
    write(protocol_path, {
        "series": "SIBILLA LAB A-B-AB forecast deviation",
        "started_at": evaluation_start.isoformat(),
        "metric": "mean distance from observed radar centroids to each forecast polygon union, in km",
        "secondary_metric": "number of observed radar centroids covered by forecast polygon union",
        "comparison_rule": "A, B and AB are compared only within the same archived forecast, horizon, valid time and observation timestamp",
        "verification_rule": "nearest observation to forecast valid time, maximum time difference 30 minutes; verification only after forecast valid time plus 2 hours",
        "missing_data": "null values and non-computable statuses remain missing; they are never replaced with zero",
        "immutability": "verification_ledger.jsonl is append-only; each forecast archive ID is recorded once",
        "scope": "new evaluation series only; no forecast algorithm, acquisition or historical archive is modified"
    })
ledger_path = out / "verification_ledger.jsonl"
recorded = set()
if ledger_path.exists():
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        try:
            recorded.add(json.loads(line)["forecast_id"])
        except (ValueError, KeyError, TypeError):
            continue
new_records = []
for row in rows:
    captured = row.get("captured")
    if not captured or dt(captured) < evaluation_start or row["id"] in recorded:
        continue
    modes_data = {}
    for mode in modes:
        result = row[mode]
        modes_data[mode] = {
            "mean_km": result["mean_km"],
            "centroids_inside": result["inside"],
            "centroids_observed": row["n"],
            "tracks": result["tracks"],
            "status": result["status"]
        }
    comparable = all(
        modes_data[m]["status"] == "computed"
        and modes_data[m]["mean_km"] is not None
        and modes_data[m]["centroids_inside"] is not None
        for m in modes
    )
    new_records.append({
        "forecast_id": row["id"],
        "captured_at": captured,
        "horizon_hours": row["horizon"],
        "forecast_valid_at": row["valid"],
        "observed_at": row["observed"],
        "observed_centroids_in_domain": row["n"],
        "observed_centroids_full_domain": row["n_full_domain"],
        "excluded_centroids": row["n_excluded"],
        "comparison_status": "comparable" if comparable else "incomplete",
        "A": modes_data["A"],
        "B": modes_data["B"],
        "AB": modes_data["AB"]
    })
if new_records:
    with ledger_path.open("a", encoding="utf-8") as stream:
        for record in new_records:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\\n")
    print("New immutable A/B/AB verification records:", len(new_records))
else:
    print("No new A/B/AB verification records to append")

