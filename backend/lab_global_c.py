"""Experimental Global Storm Tracker C: geographic clustering, real scan pairs.
Input: two timestamped lists of RGBA radar tiles, at zoom 6, ordered x then y.
No network acquisition or production writes in this module.
"""
import math
import numpy as np
from scipy.optimize import linear_sum_assignment
from datetime import datetime

def distance(a,b):
    p,q=map(math.radians,(a["lat"],b["lat"]))
    d=math.radians(b["lon"]-a["lon"])
    h=math.sin((q-p)/2)**2+math.cos(p)*math.cos(q)*math.sin(d/2)**2
    return 12742*math.asin(math.sqrt(min(1,max(0,h))))

def bearing(a,b):
    p,q=map(math.radians,(a["lat"],b["lat"]))
    d=math.radians(b["lon"]-a["lon"])
    return math.degrees(math.atan2(math.sin(d)*math.cos(q),math.cos(p)*math.sin(q)-math.sin(p)*math.cos(q)*math.cos(d)))%360

def detect(tiles, zoom=6):
    clusters=[]
    step=12 if zoom<5 else 6
    threshold=75 if zoom<5 else 45
    n=256*2**zoom
    for x,y,img in sorted(tiles,key=lambda t:(t[0],t[1])):
        img=np.asarray(img)
        if img.shape!=(256,256,4): raise ValueError("Invalid RGBA tile")
        for px in range(0,256,step):
            for py in range(0,256,step):
                r,g,b,a=map(int,img[py,px])
                if not (a>120 and r>200 and (g>100 or b<100)): continue
                lon=(x*256+px)/n*360-180
                lat=math.degrees(math.atan(math.sinh(math.pi*(1-2*(y*256+py)/n))))
                dbz=52 if r>230 and g<100 and b<100 else 58 if r>180 and b>180 else 42 if r>220 and g>180 else 40
                pt={"lat":lat,"lon":lon}
                for c in clusters:
                    if distance(pt,c)<threshold:
                        k=c["count"]
                        c["lat"]=(c["lat"]*k+lat)/(k+1)
                        c["lon"]=(c["lon"]*k+lon)/(k+1)
                        c["count"]+=1
                        c["color_dbz_estimate"]=max(c["color_dbz_estimate"],dbz)
                        break
                else:
                    clusters.append(dict(pt,count=1,color_dbz_estimate=dbz))
    return clusters

def vectors(old,new,t0,t1):
    a=datetime.fromisoformat(t0.replace("Z","+00:00"))
    b=datetime.fromisoformat(t1.replace("Z","+00:00"))
    minutes=(b-a).total_seconds()/60
    if not 4<=minutes<=30 or not old or not new: return []
    gate=130*minutes/60
    cost=np.full((len(old),len(new)),1e8)
    for i,p in enumerate(old):
        for j,q in enumerate(new):
            d=distance(p,q)
            if d<=gate: cost[i,j]=d
    rows,cols=linear_sum_assignment(cost)
    out=[]
    for i,j in zip(rows,cols):
        d=cost[i,j]
        if d>=1e8: continue
        row=sorted(x for x in cost[i] if x<1e8)
        col=sorted(x for x in cost[:,j] if x<1e8)
        if d!=row[0] or d!=col[0]: continue
        if any(len(v)>1 and v[1]-v[0]<5 for v in (row,col)): continue
        p,q=old[i],new[j]
        out.append({"id":f"C:{t1}:{j}","source":"global","observed_at":t1,
                    "lat":q["lat"],"lon":q["lon"],"speed_kmh":float(d)*60/minutes,
                    "direction_deg":bearing(p,q),"interval_min":minutes,
                    "track_points":[dict(lat=p["lat"],lon=p["lon"],timestamp=t0),
                                    dict(lat=q["lat"],lon=q["lon"],timestamp=t1)],
                    "max_dbz":None,"color_dbz_estimate":q["color_dbz_estimate"]})
    return out
