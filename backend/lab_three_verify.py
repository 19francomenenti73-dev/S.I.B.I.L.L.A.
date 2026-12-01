import json,sys,hashlib
from pathlib import Path
from datetime import datetime,timezone
from shapely.geometry import shape,Point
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
    pts=[transform(project,Point(c["lon"],c["lat"])) for c in o["cells"] if isinstance(c.get("lon"),(float,int)) and isinstance(c.get("lat"),(float,int))]
    row={"id":p.stem,"horizon":d["horizon"],"valid":d["valid"],"observed":t.isoformat(),"n":len(pts)}
    for m in modes:
        g=unary_union([transform(project,make_valid(shape(f["geometry"]))) for f in d[m]["features"]])
        row[m]={"area_km2":g.area/1e6,"inside":sum(g.covers(x) for x in pts) if pts and not g.is_empty else None,"mean_km":sum(g.distance(x) for x in pts)/len(pts)/1000 if pts and not g.is_empty else None,"tracks":d[m]["metadata"]["tracker_count"],"status":"no_geometry" if g.is_empty else "no_centroids" if not pts else "computed"}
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
            pts=[transform(project,Point(c["lon"],c["lat"])) for c in o["cells"] if isinstance(c.get("lon"),(float,int)) and isinstance(c.get("lat"),(float,int))]
            radar_results.append({"id":p.stem,"mode":m,"valid":v,"observed":t.isoformat(),"n":len(pts),"inside":sum(g.covers(x) for x in pts),"area_km2":g.area/1e6,"mean_km":sum(g.distance(x) for x in pts)/len(pts)/1000 if pts else None})
write(out/"summary.json",{"generated_at":now.isoformat(),"latest":latest,"results":rows,"radar_results":radar_results,"note":"Experimental centroid coverage, not object tracking accuracy."})
