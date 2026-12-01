"""LAB B v2: independent weighted spatial ensemble and observed-motion cones.
Experimental ordinal scores, not probabilities. No production writes.
"""
import json, sys, math
from pathlib import Path
from datetime import datetime, timezone
from shapely.geometry import Point, shape, mapping, box
from shapely.ops import unary_union, polygonize, transform
from shapely import make_valid
from pyproj import Geod, Transformer

root=Path(sys.argv[1])
mode=sys.argv[2]
assert mode in ("A","B","AB")
out=root/"experimental_forecast"/mode
out.mkdir(parents=True,exist_ok=True)
now=datetime.now(timezone.utc)
# Independent public-domain Natural Earth land mask, fail closed.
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
weights={4:(60,25,10,5),8:(30,50,15,5),16:(10,70,15,5),24:(0,80,15,5),36:(0,85,10,5)}
mw={"ecmwf":40,"gfs":30,"icon":30}
geod=Geod(ellps="WGS84")
forward=Transformer.from_crs(4326,3035,always_xy=True).transform
back=Transformer.from_crs(3035,4326,always_xy=True).transform
def read(p): return json.loads(p.read_text())
def dt(s): return datetime.fromisoformat(s.replace("Z","+00:00"))
def polys(g):
    if g.geom_type=="Polygon":
        if not g.is_empty: yield g
    elif hasattr(g,"geoms"):
        for x in g.geoms: yield from polys(x)
def union(gs): return unary_union(list(gs))
def feature(g,props): return {"type":"Feature","geometry":mapping(g),"properties":props}
try:
    aligned=read(root/"aligned_inputs.json")
    vectors=aligned.get("vectors",[]) if mode=="AB" else [v for v in aligned.get("independent_vectors",[]) if v["source"]==("iride" if mode=="A" else "argo")]
except (OSError,ValueError,KeyError): vectors=[]
tracks=[]
try:
    syn=read(root/"sinottica_intake.json")
    frames=syn["frames"] if 0<=(now-dt(syn["acquired_utc"])).total_seconds()<=5400 and 0<=(now-dt(syn["model_generated_utc"])).total_seconds()<=43200 else []
except (OSError,ValueError,KeyError,TypeError): frames=[]
def wind(grid,lon,lat):
    if not grid: return None
    ys,xs=grid["lat"],grid["lon"]
    if not min(xs)<=lon<=max(xs) or not min(ys)<=lat<=max(ys): return None
    i=min(range(len(ys)),key=lambda i:abs(ys[i]-lat))
    j=min(range(len(xs)),key=lambda j:abs(xs[j]-lon))
    return grid["u"][i][j],grid["v"][i][j]
def terrain():
    import urllib.request, urllib.parse, tempfile
    from datetime import timedelta
    try:
        import eccodes as ec
        run=now-timedelta(hours=8)
        cycle=run.hour//6*6
        query=urllib.parse.urlencode({"file":f"gfs.t{cycle:02d}z.pgrb2.0p25.f000","var_HGT":"on","lev_surface":"on","subregion":"","leftlon":-15,"rightlon":45,"toplat":55,"bottomlat":25,"dir":f"/gfs.{run:%Y%m%d}/{cycle:02d}/atmos"})
        url="https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl?"+query
        with urllib.request.urlopen(url,timeout=35) as response: raw=response.read(8000001)
        if len(raw)>8000000 or not raw.startswith(b"GRIB"): return {}
        with tempfile.TemporaryFile() as f:
            f.write(raw); f.seek(0)
            g=ec.codes_grib_new_from_file(f)
            if g is None: return {}
            try:
                if ec.codes_get(g,"typeOfLevel")!="surface": return {}
                return {(round(float(y),2),round((float(x)+180)%360-180,2)):float(z) for y,x,z in zip(ec.codes_get_array(g,"latitudes"),ec.codes_get_array(g,"longitudes"),ec.codes_get_values(g)) if math.isfinite(z) and -500<=z<=9000}
            finally: ec.codes_release(g)
    except Exception as exc:
        print("Terrain unavailable:",str(exc)[:200]); return {}
heights=terrain()
def oro_score(frame,p):
    if not frame or not heights: return None
    q=transform(back,p)
    y=round(q.y*4)/4; x=round(q.x*4)/4
    uv=wind(frame.get("wind_10m"),q.x,q.y)
    if uv is None: return None
    try:
        dx=(heights[y,x+.25]-heights[y,x-.25])/(55660*math.cos(math.radians(y)))
        dy=(heights[y+.25,x]-heights[y-.25,x])/55660
    except KeyError: return None
    return min(1,max(0,uv[0]*dx+uv[1]*dy)/.3)
def syn_score(frame,p):
    if not frame: return None
    q=transform(back,p)
    a=wind(frame.get("jet_250hpa"),q.x,q.y)
    b=wind(frame.get("wind_10m"),q.x,q.y)
    if a is None or b is None: return None
    return min(1,math.hypot(a[0]-b[0],a[1]-b[1])/40)

for v in vectors:
    try:
        t=dt(v["observed_at"])
        lon,lat,speed,bearing=map(float,(v["lon"],v["lat"],v["speed_kmh"],v["direction_deg"]))
        if not all(map(math.isfinite,(lon,lat,speed,bearing))) or not 0<=speed<=200 or not 0<=(now-t).total_seconds()<=5400: continue
        if not -180<=lon<=180 or not -90<=lat<=90: continue
        points=sorted(v.get("track_points",[]),key=lambda p:dt(p["timestamp"]))
        segments=[]
        for a,b in zip(points,points[1:]):
            hours=(dt(b["timestamp"])-dt(a["timestamp"])).total_seconds()/3600
            if not 0<hours: continue
            az,_,dist=geod.inv(a["lon"],a["lat"],b["lon"],b["lat"])
            s=dist/1000/hours
            if 0<=s<=200: segments.append((s*math.sin(math.radians(az)),s*math.cos(math.radians(az)),hours))
        if segments:
            east=sum(x*z for x,y,z in segments)/sum(z for x,y,z in segments)
            north=sum(y*z for x,y,z in segments)/sum(z for x,y,z in segments)
            speed=math.hypot(east,north)
            bearing=math.degrees(math.atan2(east,north))%360
        tracks.append((v,t,lon,lat,speed,bearing))
    except (KeyError,ValueError,TypeError): continue
def disk(track,h):
    v,t,lon,lat,speed,bearing=track
    x,y,_=geod.fwd(lon,lat,bearing,speed*h*1000)
    # Uncalibrated radius: initial 10 km plus 15 km/h.
    return transform(forward,Point(x,y)).buffer(10000+15000*h)
# Candidate associations between synchronous observed centroid pairs.
# Proximity alone cannot establish physical merging or splitting.
events=[]
pairs=[]
for tr in tracks:
    v,t,*_=tr
    pts=sorted(v.get("track_points",[]),key=lambda p:dt(p["timestamp"]))
    if len(pts)>=2:
        a,b=pts[-2:]
        if 0<(dt(b["timestamp"])-dt(a["timestamp"])).total_seconds():
            pairs.append((v,a,b))
for i,(v,a,b) in enumerate(pairs):
    for u,c,d in pairs[i+1:]:
        if v["source"]!=u["source"] or v["id"]==u["id"]: continue
        if abs((dt(a["timestamp"])-dt(c["timestamp"])).total_seconds())>60 or abs((dt(b["timestamp"])-dt(d["timestamp"])).total_seconds())>60: continue
        _,_,before=geod.inv(a["lon"],a["lat"],c["lon"],c["lat"])
        _,_,after=geod.inv(b["lon"],b["lat"],d["lon"],d["lat"])
        kind="merge_candidate" if before>=20000 and after<=10000 else "split_candidate" if before<=10000 and after>=20000 else None
        if kind:
            events.append({"type":kind,"track_ids":[v["id"],u["id"]],"source":v["source"],"observed_at":b["timestamp"],"before_km":before/1000,"after_km":after/1000,"confirmed":False})
cones=[]
for track in tracks:
    v,t,*_=track
    disks=[disk(track,i/4) for i in range(17)]
    cone=union([union([a,b]).convex_hull for a,b in zip(disks,disks[1:])])
    cones.append(feature(transform(back,cone),{"track_id":v["id"],"source":v["source"],"observed_at":t.isoformat(),"hours":4,"experimental":True}))
for h,w in weights.items():
    targets=read(root/"lab_targets.json")
    valid=dt(targets[str(h)])
    meta={"forecast_valid_at":valid.isoformat(),"horizon_hours":h,"land_mask":True,"status":"experimental","common_validity_grid_hours":3}
    if valid<=now: continue
    models={}
    model_diagnostics={}
    for name in mw:
        try:
            p=read(root/"models"/name/f"{h}h.geojson"); m=p["metadata"]
            gap=abs((dt(m["forecast_valid_at"])-valid).total_seconds())
            eligible=m["status"]=="ready" and m["land_mask"] and gap==0 and -900<=(now-dt(m["generated_at"])).total_seconds()<=43200
            model_diagnostics[name]={"valid_at":m["forecast_valid_at"],"gap_minutes":gap/60,"eligible":bool(eligible),"features":len(p["features"]),"diagnostics":m.get("diagnostics",{})}
            if not eligible: continue
            models[name]={c:union(g for f in p["features"] if f["properties"]["class"]==c for g in polys(make_valid(transform(forward,shape(f["geometry"]))))) for c in "ABC"}
        except (OSError,ValueError,KeyError,TypeError): continue
    if not models: print("No temporally compatible numerical models",h)
    support=union(g for m in models.values() for g in m.values()).intersection(transform(forward,land_geo))
    # Land-clipped model support is the conservative domain until independent land mask is installed.
    endpoint=union(disk(tr,(valid-tr[1]).total_seconds()/3600) for tr in tracks if 0<=(valid-tr[1]).total_seconds()<=14400) if h==4 else union([])
    radar_diagnostics=[{"id":tr[0]["id"],"source":tr[0]["source"],"observed_at":tr[1].isoformat(),"projection_hours":(valid-tr[1]).total_seconds()/3600,"eligible":0<=(valid-tr[1]).total_seconds()<=14400} for tr in tracks] if h==4 else []
    radar_reference=[feature(transform(back,g),{"track_id":tr[0]["id"],"source":tr[0]["source"],"observed_at":tr[1].isoformat(),"valid_at":(tr[1]+__import__("datetime").timedelta(hours=4)).isoformat(),"experimental":True}) for tr in tracks for g in polys(disk(tr,4).intersection(transform(forward,land_geo)))] if h==4 else []
    endpoint=endpoint.intersection(transform(forward,land_geo))
    radar_only=endpoint.difference(support) if h==4 else union([])
    endpoint=endpoint.intersection(support)
    ages=[(valid-tr[1]).total_seconds()/3600 for tr in tracks if 0<=(valid-tr[1]).total_seconds()<=14400]
    # Beyond four hours the endpoint is context, not a predicted position at validity.
    decay=max(0,1-max(0,min(ages,default=6)-4)/2)
    if h in (8,16):
        # Historical observed-motion corridors, not future cell positions.
        endpoint=union(disk(tr,k/2) for tr in tracks for k in range(9)).intersection(support)
        decay=1.0
    cw=w[0]*decay if h in (4,8,16) and not endpoint.is_empty else 0
    nw=w[1] if models else 0
    compatible=[f for f in frames if abs((dt(f["valid_utc"])-valid).total_seconds())<=5400 and f.get("jet_250hpa") and f.get("wind_10m")]
    frame=min(compatible,key=lambda f:abs((dt(f["valid_utc"])-valid).total_seconds())) if compatible else None
    sw=w[2] if frame else 0
    ow=w[3] if heights and frame else 0
    total=cw+nw+sw+ow
    oro_used=0
    syn_used=0
    syn_missing=0
    boundaries=[g.boundary for m in models.values() for g in m.values() if not g.is_empty]
    if not endpoint.is_empty: boundaries.append(endpoint.boundary)
    groups={c:[] for c in "ABC"}
    for cell in polygonize(union(boundaries)):
        p=cell.representative_point()
        if not support.covers(p): continue
        numeric=sum(mw[n]*max((s for c,s in zip("ABC",(1,.66,.33)) if m[c].covers(p)),default=0) for n,m in models.items())/sum(mw[n] for n in models)
        ss=syn_score(frame,p)
        local_sw=sw if ss is not None else 0
        syn_used+=int(ss is not None)
        syn_missing+=int(ss is None)
        os=oro_score(frame,p) if ow else None
        local_ow=ow if os is not None else 0
        oro_used+=int(os is not None)
        score=(nw*numeric+cw*int(endpoint.covers(p))+local_sw*(ss or 0)+local_ow*(os or 0))/(nw+cw+local_sw+local_ow)
        if score>=.2: groups["A" if score>=.75 else "B" if score>=.45 else "C"].append(cell)
    features=[feature(transform(back,g),{"class":c,"experimental":True}) for c,gs in groups.items() for g in polys(union(gs))]
    features.extend(feature(transform(back,g),{"class":"C","experimental":True,"origin":"radar_only","uncertainty_calibrated":False}) for g in polys(radar_only))
    metadata=dict(meta,numerical_models_available=list(models),model_diagnostics=model_diagnostics,fused_track_count=sum(tr[0]["source"]=="fused" for tr in tracks),combined_status="ready" if models else "numerical_unavailable",lab_variant="async_time_v2_"+mode,radar_time_diagnostics=radar_diagnostics,tracker_mode=mode,tracker_count=len(tracks),probability_calibrated=False,requested_weights=list(w),effective_weights={"motion":cw/total if total else 0,"models":nw/total if total else 0,"sinottica":sw/total if total else 0,"orography":ow/total if total else 0},orographic_cells_used=oro_used,terrain_grid_points=len(heights),terrain_source="NOAA NCEP GFS surface HGT 0.25 degree",synoptic_cells_used=syn_used,synoptic_cells_missing=syn_missing,synoptic_valid_at=frame["valid_utc"] if frame else None,model_weights={n:mw[n]/sum(mw[k] for k in models) for n in models},motion_endpoint_available=not endpoint.is_empty,motion_context_decay=decay,motion_context_mode="bounded_endpoint" if h==4 else "observed_motion_corridor" if h in (8,16) else "none",motion_context_max_hours=4,motion_context_validity_gap_hours=max(0,min(ages,default=6)-4) if h==4 else None,association_candidates=events if h==4 else [],association_pairs_count=len(pairs),radar_added_polygons=sum(f["properties"].get("origin")=="radar_only" for f in features),limitations=["Upstream association; independent pairwise motion reconstruction; geometric split/merge candidates only; no confirmed object topology","Model support domain only","Synoptic GFS wind contrast proxy, not independent or validated bulk shear; local weights vary with coverage; orographic upslope proxy on coarse GFS terrain; uncalibrated","Ordinal class thresholds provisional","Radar reference valid four hours after each observation; combined forecast only uses endpoints within four hours of observation"])
    product={"type":"FeatureCollection","features":features,"metadata":metadata,"radar_reference":{"type":"FeatureCollection","features":radar_reference},"observed_vectors":[v for v,t,lon,lat,speed,bearing in tracks],"cones":{"type":"FeatureCollection","features":[]}}
    (out/f"{h}h.geojson").write_text(json.dumps(product,separators=(",",":"),allow_nan=False))
