"""Lab C offline acquisition adapter. Consumes authorized cached RainViewer
RGBA tiles in original Global palette 2 / options 1_1. No extra HTTP calls.
Manifest: {"zoom":6,"palette":2,"options":"1_1","frames":[
{"timestamp":"...Z","tiles":[{"x":32,"y":23,"path":"tile.png"}]}]}
Paths are relative to manifest directory. Both frames must cover identical tiles.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image
import numpy as np
from lab_global_c import detect, vectors

def stamp(s):
    t=datetime.fromisoformat(s.replace("Z","+00:00"))
    if t.tzinfo is None: raise ValueError("Timezone required")
    return t

def run(manifest):
    obj=json.loads(manifest.read_text())
    if (obj["zoom"],obj["palette"],obj["options"])!=(6,2,"1_1"):
        raise ValueError("Original Global radar rendering required")
    frames=sorted(obj["frames"],key=lambda f:stamp(f["timestamp"]))[-2:]
    if len(frames)!=2: raise ValueError("Two frames required")
    dt=(stamp(frames[1]["timestamp"])-stamp(frames[0]["timestamp"])).total_seconds()/60
    age=(datetime.now(timezone.utc)-stamp(frames[1]["timestamp"])).total_seconds()/60
    if not 4<=dt<=30 or not -5<=age<=45: raise ValueError("Invalid radar timing")
    sets=[]
    cells=[]
    for f in frames:
        tiles=[]
        keys=set()
        for item in f["tiles"]:
            x,y=item["x"],item["y"]
            if type(x)!=int or type(y)!=int or not 0<=x<64 or not 0<=y<64 or (x,y) in keys:
                raise ValueError("Invalid tile index")
            keys.add((x,y))
            p=(manifest.parent/item["path"]).resolve()
            if not p.is_relative_to(manifest.parent.resolve()): raise ValueError("Invalid tile path")
            with Image.open(p) as im:
                if im.size!=(256,256): raise ValueError("Invalid tile dimensions")
                tiles.append((x,y,np.array(im.convert("RGBA"))))
        if not keys: raise ValueError("Empty tile set")
        sets.append(keys)
        cells.append(detect(tiles,6))
    if sets[0]!=sets[1]: raise ValueError("Radar coverage differs")
    t0,t1=[f["timestamp"] for f in frames]
    v=vectors(*cells,t0,t1)
    return {"source":"global","status":"experimental","observed_at":t1,
            "previous_at":t0,"cell_count":len(cells[1]),"cells":cells[1],
            "independent_vectors":v,"validated_vectors":len(v),
            "tile_count":len(sets[0]),"palette":2,"options":"1_1",
            "attribution":"Weather data by RainViewer",
            "limitations":["Color-derived reflectivity estimates only","Two-frame candidate associations; not validated physical trajectories"]}

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("manifest",type=Path)
    p.add_argument("output",type=Path)
    a=p.parse_args()
    result=run(a.manifest)
    a.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=a.output.with_suffix(".tmp")
    tmp.write_text(json.dumps(result,allow_nan=False))
    tmp.replace(a.output)
