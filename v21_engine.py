"""V2.1 dual. All array timestamps are UTC seconds at candle open."""
import numpy as np
import datetime as dt
resolution=300
PROFILE_BINS=24
EDGE_BINS=6
def utc(y,m,d):return int(dt.datetime(y,m,d,tzinfo=dt.timezone.utc).timestamp())
import calendar as dates
from functools import lru_cache
hol=set("20220117 20220221 20220415 20220530 20220620 20220704 20220905 20221124 20221226 20230102 20230116 20230220 20230407 20230529 20230619 20230704 20230904 20231123 20231225 20240101 20240115 20240219 20240329 20240527 20240619 20240704 20240902 20241128 20241225 20250101 20250109 20250120 20250217 20250418 20250526 20250619 20250704 20250901 20251127 20251225 20260101 20260119 20260216 20260403 20260525 20260619 20260703 20260907 20261126 20261225".split())
early=set("20221125 20230703 20231124 20240703 20241129 20241224 20250703 20251128 20251224 20261127 20261224".split())
@lru_cache(None)
def dst(year):
 def sund(m,i):
  return [x[6] for x in dates.monthcalendar(year,m) if x[6]][i]
 return utc(year,3,sund(3,1)),utc(year,11,sund(11,0)),utc(year,3,sund(3,-1)),utc(year,10,sund(10,-1))
def phase(t,sym):
 day=dt.datetime.fromtimestamp(t,dt.timezone.utc)
 if day.weekday()>=5:return ''
 us1,us2,eu1,eu2=dst(day.year)
 h=t%86400/3600;uk=h+(eu1<=t<eu2);ny=h-5+(us1<=t<us2)
 if sym=='MEDIATEK':return 'A' if 1<h<=5.5 else ''
 if sym=='LLY':
  key=day.strftime('%Y%m%d')
  return 'U' if key not in hol and 9.5<ny<=(13 if key in early else 16) else ''
 if sym in ['MINIMAX','ZHIPU','ZHONGJI','KUAISHOU']:
  return 'A' if 1.5<h<=4 or 5<h<=8 else ''
 if 0<h<=7 and sym!='ASML':return 'A'
 if 8<uk<=13:return 'E'
 if sym=='ASML':return ''
 key=day.strftime('%Y%m%d')
 if key in hol:return ''
 close=13 if key in early else 16
 if 8<ny<=9.5:return 'P'
 if 9.5<ny<=close:return 'U'
 if close<ny<=close+3:return 'L'
 return ''
def calendar(a,tf):
    t=a[:,0].astype(np.int64)
    open_times=(t//tf)*tf
    completed=open_times+tf
    starts=np.r_[0,1+np.flatnonzero(np.diff(open_times))]
    stops=np.r_[starts[1:],len(t)]
    data=np.column_stack([open_times[starts],a[starts,1],
                          np.maximum.reduceat(a[:,2],starts),np.minimum.reduceat(a[:,3],starts),
                          a[stops-1,4],np.add.reduceat(a[:,5],starts)])
    return data,starts,stops,completed[starts]

def extrema(a,n):
    return np.lib.stride_tricks.sliding_window_view(a,n)

def baseline_ratio(bars, usable):
    observed = np.flatnonzero(usable)
    volumes = bars[observed, 5]
    cumulative = np.r_[0., np.cumsum(volumes)]
    baseline = (cumulative[20:-1] - cumulative[:-21]) / 20
    ratios = np.full(len(baseline), np.nan)
    np.divide(volumes[20:], baseline, out=ratios, where=baseline > 0)
    result = np.full(len(bars), np.nan)
    result[observed[20:]] = ratios
    return result

def pivots(bars, complete, ratio):
    """Use confirmed DOWN swings for trend and high-volume opposing zones."""
    high, low = bars[:, 2:4].T
    complete_window = extrema(complete, 5).all(1)
    spread = np.r_[np.zeros(13), extrema(high - low, 14).mean(1)]
    j = np.arange(2, len(bars) - 2)
    zones, moves = {}, []
    for side, edge in ((1, high), (-1, low)):
        pivot = j[complete_window & (side * edge[j] == extrema(side * edge, 5).max(1))
                  & (side * (edge[j] - edge[j - 1]) > 0)]
        k = np.searchsorted(pivot + 2, np.arange(len(bars)), side="right")
        move = np.zeros(len(bars))
        have = k >= 2
        move[have] = edge[pivot[k[have] - 1]] - edge[pivot[k[have] - 2]]
        moves.append(move)
        strong = pivot[(ratio[pivot] >= 1) & (spread[pivot] > 0)]
        zones[side] = (strong, side * edge[strong] - .15 * spread[strong],
                       side * edge[strong] + .15 * spread[strong])
    up, down = moves
    trend = np.where((up > 0) & (down > 0), 1, np.where((up < 0) & (down < 0), -1, 0))
    return trend, zones

def next_barrier(index, side, close, zones, opposite):
    pivot, inner, outer = zones[side]
    start, end = np.searchsorted(pivot, [index - 119, index - 1])
    price = side * close
    ends_ahead = outer[start:end] >= price
    first = min(inner[start:end][ends_ahead], default=np.inf)
    # A zone containing the current close leaves no usable room.
    return side * min(max(price, first), max(price, side * opposite))

def volume_zones(upper, lower, regime, floor, cap):
    """Approximate the range's volume profile with lower-bar typical prices."""
    starts = np.searchsorted(lower[:, 0], upper[:, 0])
    typical = lower[:, 2:5].mean(axis=1)
    volume = lower[:, 5]
    support_inner, resistance_inner = floor.copy(), cap.copy()
    usable = np.zeros(len(upper), dtype=bool)
    for i in np.flatnonzero(regime == 2):
        part = slice(starts[i - 24], starts[i])
        price, weight = typical[part], volume[part]
        step = (cap[i] - floor[i]) / PROFILE_BINS
        valid = (price >= floor[i]) & (price <= cap[i]) & (weight > 0)
        indices = np.minimum(PROFILE_BINS - 1, ((price[valid] - floor[i]) / step).astype(int))
        profile = np.bincount(indices, weights=weight[valid], minlength=PROFILE_BINS)
        support = profile[:EDGE_BINS]
        resistance = profile[-EDGE_BINS:]
        if support.max() == 0 or resistance.max() == 0:
            continue
        support_inner[i] = floor[i] + (support.argmax() + 1) * step
        resistance_inner[i] = cap[i] - (EDGE_BINS - resistance.argmax()) * step
        usable[i] = True
    return usable, support_inner, resistance_inner

def states(b,n):
    h,l,c=b[:,2:5].T
    result=np.zeros(len(b),np.int8)
    hh,ll=[],[]
    active=0; edge=0.
    for i in range(n,len(b)):
        if i>=4:
            if h[i-2]==max(h[i-4:i+1]):hh.append(h[i-2])
            if l[i-2]==min(l[i-4:i+1]):ll.append(l[i-2])
        highs,lows=h[i-n:i],l[i-n:i]
        cap,floor=max(highs),min(lows)
        slack=.1*(cap-floor)
        if c[i]>cap:active,edge=1,cap
        elif c[i]<floor:active,edge=-1,floor
        elif active*(c[i]-edge)<=0:active=0
        if active:
            result[i]=active
            continue
        a,bb=highs>=cap-slack,lows<=floor+slack
        top=int(a[0])+np.count_nonzero(a[1:]&~a[:-1])
        bottom=int(bb[0])+np.count_nonzero(bb[1:]&~bb[:-1])
        if slack>0 and min(top,bottom)>=1 and max(top,bottom)>=2:
            result[i]=2
        elif len(hh)>=2 and len(ll)>=2:
            if hh[-1]>hh[-2] and ll[-1]>ll[-2]:result[i]=1
            if hh[-1]<hh[-2] and ll[-1]<ll[-2]:result[i]=-1
    return result

def confirm_price(bars):
    raw = states(bars, 24)
    out = raw.copy()
    if len(raw) > 1:
        trend = abs(raw[1:]) == 1
        out[1:][trend & (raw[1:] != raw[:-1])] = 0
    return out

def upper_state(bars):
    _,_,high,low,close,_=bars.T
    j=np.arange(24,len(bars))
    top=extrema(high,24)[j-24]
    bottom=extrema(low,24)[j-24]
    cap,floor=top.max(1),bottom.min(1)
    width=cap-floor
    slack=.1*width
    avg=extrema(high-low,14).mean(1)[j-14]

    def contacts(touched):
        return touched[:,0].astype(int)+(touched[:,1:]&~touched[:,:-1]).sum(1)

    upper=contacts(top>=cap[:,None]-slack[:,None])
    lower=contacts(bottom<=floor[:,None]+slack[:,None])
    price=confirm_price(bars)
    is_box=((width>0)&(width<=6*avg)&(close[j]>floor)&(close[j]<cap)
            &(np.minimum(upper,lower)>=1)&(np.maximum(upper,lower)>=2)&(abs(price[j])!=1))
    regime=np.where(abs(price)==1,price,0)
    regime[j[is_box]]=2
    return regime,None,np.r_[np.zeros(24),floor],np.r_[np.zeros(24),cap]

def fvg_levels(bars, valid, segment):
    """Reconstruct the zone attached to each existing FVG rejection."""
    o, h, l, c = bars[:, 1:5].T
    n = len(bars)
    levels = np.full((2, n), np.nan)
    stops = np.full((2, n), np.nan)
    origins = np.full((2,n), -1, dtype=int)
    birth = np.arange(24, n-1)
    for row, side in enumerate((1, -1)):
        gaps = birth[valid[birth] & (c[birth-2] > 0)
                     & (l[birth] > h[birth-2] if side == 1 else h[birth] < l[birth-2])]
        low, high = (h[gaps-2], l[gaps]) if side == 1 else (h[gaps], l[gaps-2])
        origin_stop = np.zeros(len(gaps))
        for offset in range(2, 7):
            i = gaps-offset
            use = (origin_stop == 0) & (side*(c[i]-o[i]) < 0)
            origin_stop[use] = (l if side == 1 else h)[i[use]]
        active = np.ones(len(gaps), dtype=bool)
        for delay in range(1, 25):
            j = np.minimum(gaps+delay, n-1)
            active &= (j < n-1) & (segment[j] == segment[gaps])
            active &= ~(valid[j] & (c[j] < low if side == 1 else c[j] > high))
            tested = active & valid[j] & (l[j] <= high) & (h[j] >= low) & (side*(c[j]-o[j]) > 0)
            latest = tested & np.isnan(levels[row, j])
            levels[row, j[latest]] = (high if side == 1 else low)[latest]
            origins[row, j[latest]] = gaps[latest]
            stops[row, j[latest]] = origin_stop[latest]
            active &= ~tested
    return levels, stops, origins

def generate(x,live,candidates,charts):
 a=x[:,:6];signals=[]
 for mid,small in [(3600,300),(14400,900)]:
  B,start,b,d=calendar(a,small);M,ms,me,md=calendar(a,mid)
  ok=(b-start==small//resolution)&(a[start,0]==B[:,0])&(a[b-1,0]==d-resolution)
  isvol=ok&(np.add.reduceat(live.astype(int),start)==small//resolution)
  vol=baseline_ratio(B,isvol)
  tr,z=pivots(B,ok,vol)
  _,mz=pivots(M,me-ms==mid//resolution,baseline_ratio(M,(me-ms==mid//resolution)&(np.add.reduceat(live.astype(int),ms)>0)))
  m=np.maximum(0,np.searchsorted(md,B[:,0],'right')-1)
  state,_,floor,cap=upper_state(M);st=state[m]
  time,O,H,L,C,_=B.T
  seg=np.r_[0,np.cumsum((np.diff(time)!=small)|~ok[:-1]|~ok[1:])]
  valid=ok.copy();valid[2:] &= seg[2:]==seg[:-2]
  levels,stops,origins=fvg_levels(B,valid,seg)
  usable=(m>=25)&valid&(b<len(a))&(a[b.clip(max=len(a)-1),0]==d)
  has,sup,rez=volume_zones(M,B,state,floor,cap)
  for row,s in enumerate((1,-1)):
   near=L if s==1 else H
   def add(j,model,first,raw,wall=np.inf):
    if j>=len(B) or not np.isfinite(vol[j]) or not usable[j] or seg[j]!=seg[first]:return
    if model!='Bounce':
     wall=min(s*next_barrier(j,s,C[j],z,s*np.inf),s*next_barrier(m[j],s,C[j],mz,s*np.inf))
    stop=raw if model=='FVG' else raw-s*C[j]*.0001
    risk=s*(C[j]-stop);entry=a[b[j],1]
    if charts is not None and d[j]==a[-1,0]:
     k=m[first]
     left=j-47
     if model=='FVG':
      g=origins[row,first]
      bottom,top=(H[g-2],L[g]) if s==1 else (H[g],L[g-2])
      begin=g-left
     else:
      bottom,top=floor[k],cap[k]
      begin=0
     key=(int(d[j]),-mid,model,s)
     charts.setdefault(key,dict(bars=B[left:j+1].copy(),upper=M[k-24:k+1].copy(),
         bottom=bottom,top=top,begin=begin,first=first-left,
         support=sup[k],resistance=rez[k],small=small))
    if model=='Bounce':
     if stop>0 and risk>0 and s*(entry-stop)>.001*entry and s*(entry-inner)>0:
      candidates.append([int(d[j]),-mid,model,s,entry,stop,vol[j],C[j],vol[first],wall*s,width,inner])
     return
    if stop>0 and risk>0 and wall-s*C[j]>4*risk and s*(entry-stop)>.001*entry and wall>s*(entry+4*(entry-stop)):
     fall=int(B[j-2:j+1,5].sum()<B[j-5:j-2,5].sum()) if isvol[j-5:j+1].all() else -1
     signals.append((int(d[j]),-mid,model,s,entry,stop,vol[j],fall,vol[first] if model=='Bounce' else 0))
   for i in np.flatnonzero(usable&(st==s)&(tr==s)&(stops[row]>0)&np.isfinite(levels[row])):
    if i+1<len(B) and s*(C[i+1]-C[i])>0 and s*(near[i+1]-near[i])>=0:
     add(i+1,'FVG',i,stops[row,i])
   for i in np.flatnonzero(usable&(st==2)):
    k=m[i];edge=cap[k] if s==1 else floor[k]
    width=cap[k]-floor[k]
    if s*(C[i-1]-edge)<=0 and s*(C[i]-edge)>0:
     j=i+1
     if j<len(B) and s*(C[j]-edge)>0 and s*(C[j]-O[j])>0 and vol[j]>1:
      add(j,'Break',i,s*min(s*edge-.1*width,s*near[j]))
    if not has[k] or not np.isfinite(vol[i]):continue
    outer,inner,opp=(floor[k],sup[k],rez[k]) if s==1 else (cap[k],rez[k],sup[k])
    if s*(C[i-1]-inner)>0 and s*(near[i]-inner)<=0 and s*(C[i]-outer)>=0:
     for j in range(i,min(len(B),i+5)):
      if s*(C[j]-outer)<0 or s*(C[j]-opp)>=0:break
      if s*(C[j]-inner)>0 and s*(C[j]-O[j])>0:
       add(j,'Bounce',i,s*min(s*outer,s*min(s*near[i:j+1])),s*opp)
       break
 return sorted(signals)

def oneasset(x,live,y,sym,start,charts=None):

 candidates=[]
 ev=[(*u[:8],4) for u in generate(x,live,candidates,charts)]
 for t,f,m,s,e,stop,v,c,first,w,width,inner in candidates:
  if f!=-14400 or not first>1 or v>1:continue
  for rr in [4,3,2]:
   if max(s*(c+rr*(c-stop)),s*(e+rr*(e-stop)))<s*w-.05*width:
    ev.append((t,f,m,s,e,stop,v,first,rr));break
 ev=sorted(u for u in ev if u[0]>=start and phase(u[0],sym))
 return ev
