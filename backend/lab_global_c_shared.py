"""Lab C shared acquisition adapter: consumes existing Global tracker centroid
snapshots, never contacts RainViewer. Snapshots must use identical coverage,
zoom and algorithm revision. Browser-to-server authenticated transport is separate.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
import math
from lab_global_c import vectors

def stamp(s):
    t=datetime.fromisoformat(s.replace("Z","+00:00"))
    if t.tzinfo is None: raise ValueError("Timezone required")
    return t

def validate(s):
    if s["zoom"]!=6 or s["palette"]!=2 or s["options"]!="1_1":
        raise ValueError("Incompatible acquisition")
    if s["algorithm"]!="global-original-v1": raise ValueError("Algorithm mismatch")
    if not s["complete"]: raise ValueError("Incomplete radar coverage")
    stamp(s["timestamp"])
    if not isinstance(s["coverage"],list) or not s["coverage"]: raise ValueError("Coverage required")
    if len(s["cells"])>10000: raise ValueError("Too many cells")
    for c in s["cells"]:
        if not all(type(c[k]) in (int,float) and math.isfinite(c[k]) for k in ("lat","lon","color_dbz_estimate")):
            raise ValueError("Invalid centroid")
        if not -90<=c["lat"]<=90 or not -180<=c["lon"]<=180: raise ValueError("Invalid coordinates")
    return s

def compare(previous,current,now=None):
    a,b=validate(previous),validate(current)
    if a["coverage"]!=b["coverage"]: raise ValueError("Coverage changed")
    t0,t1=a["timestamp"],b["timestamp"]
    dt=(stamp(t1)-stamp(t0)).total_seconds()/60
    age=((now or datetime.now(timezone.utc))-stamp(t1)).total_seconds()/60
    if not 4<=dt<=30 or not -5<=age<=45: raise ValueError("Invalid radar timing")
    v=vectors(a["cells"],b["cells"],t0,t1)
    return {"source":"global","status":"experimental","observed_at":t1,
            "previous_at":t0,"cell_count":len(b["cells"]),"cells":b["cells"],
            "independent_vectors":v,"validated_vectors":len(v),
            "acquisition":"shared_centroid_snapshots","additional_radar_requests":0,
            "attribution":"Weather data by RainViewer"}

if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("previous",type=Path)
    p.add_argument("current",type=Path)
    p.add_argument("output",type=Path)
    a=p.parse_args()
    result=compare(json.loads(a.previous.read_text()),json.loads(a.current.read_text()))
    a.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=a.output.with_suffix(".tmp")
    tmp.write_text(json.dumps(result,allow_nan=False))
    tmp.replace(a.output)
