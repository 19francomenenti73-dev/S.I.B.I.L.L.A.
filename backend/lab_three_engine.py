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
    vectors=aligned.get("independent_vectors",[]) if mode=="AB" else [v for v in aligned.get("independent_vectors",[]) if v["source"]==("iride" if mode=="A" else "argo")]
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
# Experimental one-to-one cross-source association at a common observation time.
# Gates are provisional, not calibrated; preserve unmatched tracks.
fusion_pairs=[]
if mode=="AB":
    candidates=[]
    for i,a in enumerate(tracks):
        for j,b in enumerate(tracks):
            if a[0]["source"]!="iride" or b[0]["source"]!="argo": continue
            lag=abs((a[1]-b[1]).total_seconds())
            if lag>900: continue
            t=max(a[1],b[1])
            def aligned_position(tr):
                return geod.fwd(tr[2],tr[3],tr[5],tr[4]*(t-tr[1]).total_seconds()/3.6)[:2]
            ax,ay=aligned_position(a)
            bx,by=aligned_position(b)
            az,_,dist=geod.inv(ax,ay,bx,by)
            dv=abs(a[4]-b[4])
            da=abs((a[5]-b[5]+180)%360-180)
            # Adaptive gates; long-range matches require actual footprint overlap.
            moving=min(a[4],b[4])>=5
            if dist<=20000:
                band="0-20"; vmax=30; amax=45
            elif dist<=35000:
                band="20-35"; vmax=20; amax=30
                if not moving or lag>600: continue
            elif dist<=50000:
                band="35-50"; vmax=10; amax=15
                if not moving or lag>300: continue
                # No synthetic buffers: only explicit observed GeoJSON footprints.
                def footprint(tr):
                    try:
                        from shapely.affinity import translate
                        g=make_valid(transform(forward,shape(tr[0]["geometry"])))
                        x,y=aligned_position(tr)
                        p=transform(forward,Point(tr[2],tr[3]))
                        q=transform(forward,Point(x,y))
                        return translate(g,xoff=q.x-p.x,yoff=q.y-p.y)
                    except (KeyError,ValueError,TypeError):
                        return None
                ga,gb=footprint(a),footprint(b)
                if ga is None or gb is None or min(ga.area,gb.area)<=0: continue
                if ga.intersection(gb).area/min(ga.area,gb.area)<0.2: continue
            else: continue
            if dv>vmax or (moving and da>amax): continue
            cost=dist/20000+dv/vmax+lag/900+(da/amax if moving else 0)
            candidates.append((cost,i,j,t,ax,ay,az,dist,band))
    used=set()
    merged=[]
    for cost,i,j,t,ax,ay,az,dist,band in sorted(candidates,key=lambda x:(x[0],x[1],x[2])):
        if i in used or j in used: continue
        a,b=tracks[i],tracks[j]
        lon,lat,_=geod.fwd(ax,ay,az,dist/2)
        east=sum(tr[4]*math.sin(math.radians(tr[5])) for tr in (a,b))/2
        north=sum(tr[4]*math.cos(math.radians(tr[5])) for tr in (a,b))/2
        speed=math.hypot(east,north)
        bearing=math.degrees(math.atan2(east,north))%360
        v=dict(a[0],id="AB:"+str(a[0]["id"])+":"+str(b[0]["id"]),source="fused_ab",lon=lon,lat=lat,speed_kmh=speed,direction_deg=bearing,observed_at=t.isoformat(),track_points=[],component_ids=[a[0]["id"],b[0]["id"]])
        merged.append((v,t,lon,lat,speed,bearing))
        fusion_pairs.append({"id":v["id"],"component_ids":v["component_ids"],"distance_km":dist/1000,"association_cost":cost,"distance_band_km":band})
        used.update((i,j))
    tracks=[tr for i,tr in enumerate(tracks) if i not in used]+merged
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
    fields={}
    model_diagnostics={}
    for name in mw:
        try:
            p=read(root/"models"/name/f"{h}h.geojson"); m=p["metadata"]
            gap=abs((dt(m["forecast_valid_at"])-valid).total_seconds())
            eligible=m["status"]=="ready" and m["land_mask"] and gap==0 and -900<=(now-dt(m["generated_at"])).total_seconds()<=43200
            model_diagnostics[name]={"valid_at":m["forecast_valid_at"],"gap_minutes":gap/60,"eligible":bool(eligible),"features":len(p["features"]),"diagnostics":m.get("diagnostics",{})}
            if not eligible: continue
            fields[name]=p.get("lab_fields",[])
            models[name]={c:union(g for f in p["features"] if f["properties"]["class"]==c for g in polys(make_valid(transform(forward,shape(f["geometry"]))))) for c in "ABC"}
        except (OSError,ValueError,KeyError,TypeError): continue
    if not models: print("No temporally compatible numerical models",h)
    from shapely.affinity import translate
    from shapely.ops import nearest_points
    land=transform(forward,land_geo)
    # Compare only at actual model validity; no extrapolation beyond four hours.
    projected=[]
    for tr in tracks:
        age=(valid-tr[1]).total_seconds()/3600
        if h!=4 or not 0<=age<=4: continue
        x,y,_=geod.fwd(tr[2],tr[3],tr[5],tr[4]*age*1000)
        p=transform(forward,Point(x,y))
        if land.covers(p): projected.append((tr,p))
    scores={}
    supports={n:union(m.values()).intersection(land) for n,m in models.items()}
    # Compare common CAPE and column water proxies at identical projected points.
    # CAPE parcel definitions and spatial aggregation differ: diagnostic only.
    samples={}
    for n,rows in fields.items():
        local={}
        for tr,p in projected:
            q=transform(back,p)
            matches=[r for r in rows if r[0]<=q.x<r[0]+r[2] and r[1]<=q.y<r[1]+r[2]]
            if len(matches)!=1: continue
            x,y,res,cape,water,cin=matches[0]
            if not all(math.isfinite(v) for v in (cape,water)) or cape<0 or water<0: continue
            local[tr[0]["id"]]={"cape":cape,"water":water,"cin":cin,"score":min(1,cape/250)*min(1,water/15)}
        samples[n]=local
    common=set.intersection(*(set(v) for v in samples.values())) if len(samples)==3 else set()
    for n,g in supports.items():
        distances=[p.distance(g)/1000 for tr,p in projected if tr[0]["id"] in common] if not g.is_empty else []
        local=samples.get(n,{})
        scores[n]={"mean_distance_km":sum(distances)/len(distances) if distances else None,"samples":len(common),"empty":g.is_empty,"grid_cells":len(fields.get(n,[])),"environment_score":sum(local[k]["score"] for k in common)/len(common) if common else None,"point_samples":{k:local[k] for k in sorted(common)}}
    ranked=sorted(((v["environment_score"],n) for n,v in scores.items() if v["environment_score"] is not None),reverse=True)
    selected=ranked[0][1] if len(ranked)==3 and ranked[0][0]>0 and ranked[0][0]>ranked[1][0] else None
    # Beyond radar range use a fixed, shared numerical baseline, not radar samples.
    selection_method = 'radar_environment_proxy'
    if h != 4:
        selected = next((name for name in ('ecmwf','gfs','icon') if name in models), None)
        selection_method = 'fixed_numerical_priority_unvalidated'
    baseline=[]
    features=[]
    corrections=[]
    if selected:
        for c,g in models[selected].items():
            for poly in polys(g.intersection(land)):
                baseline.append(feature(transform(back,poly),{"class":c,"model":selected}))
                offsets=[]
                for tr,p in projected:
                    if poly.distance(p)>50000: continue
                    if supports[selected].distance(p)+1<poly.distance(p): continue
                    q=nearest_points(poly,p)[0]
                    offsets.append((p.x-q.x,p.y-q.y))
                dx=dy=0
                if offsets:
                    dx=sum(x for x,y in offsets)/len(offsets)*.5
                    dy=sum(y for x,y in offsets)/len(offsets)*.5
                    length=math.hypot(dx,dy)
                    if length>15000: dx*=15000/length;dy*=15000/length
                corrections.append({"class":c,"samples":len(offsets),"shift_km":math.hypot(dx,dy)/1000})
                for part in polys(translate(poly,xoff=dx,yoff=dy).intersection(land)):
                    features.append(feature(transform(back,part),{"class":c,"model":selected,"experimental":True}))
    radar_reference=[feature(transform(back,g),{"track_id":tr[0]["id"],"source":tr[0]["source"],"observed_at":tr[1].isoformat(),"valid_at":(tr[1]+__import__("datetime").timedelta(hours=4)).isoformat(),"experimental":True}) for tr in tracks for g in polys(disk(tr,4).intersection(land))] if h==4 else []
    metadata=dict(meta,lab_variant="model_selection_v2_"+mode,tracker_mode=mode,tracker_count=len(tracks),numerical_models_available=list(models),model_diagnostics=model_diagnostics,model_scores=scores,selected_model=selected,selection_method=selection_method,combined_status=("ready" if selected and features else "selected_no_classified_area" if selected else "selection_unavailable"),projected_samples=len(projected),corrections=corrections,probability_calibrated=False,fused_track_count=len(fusion_pairs),fusion_pairs=fusion_pairs,fusion_method='greedy_one_to_one_adaptive_gates_v2',fusion_calibrated=False,radar_added_polygons=0,limitations=["Experimental CAPE and column-water compatibility proxy, not validated forecast skill; parcel definitions and grid aggregation differ","50 km association gate, half displacement, 15 km cap provisional","No radar-based selection beyond four hours; historical skill selection not yet implemented"])
    product={"type":"FeatureCollection","features":features,"metadata":metadata,"baseline":{"type":"FeatureCollection","features":baseline},"model_controls":{n:{"type":"FeatureCollection","features":[feature(transform(back,p),{"class":c,"model":n}) for c,g in m.items() for p in polys(g.intersection(land))]} for n,m in models.items()},"radar_reference":{"type":"FeatureCollection","features":radar_reference},"observed_vectors":[v for v,t,lon,lat,speed,bearing in tracks],"cones":{"type":"FeatureCollection","features":[]}}
    (out/f"{h}h.geojson").write_text(json.dumps(product,separators=(",",":"),allow_nan=False))
