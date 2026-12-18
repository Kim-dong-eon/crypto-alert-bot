"""Price only. All array timestamps are UTC seconds at candle open."""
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
# NYSE core session calendar: https://www.nyse.com/trade/hours-calendars
hol.update("20270101 20270118 20270215 20270326 20270531 20270618 20270705 20270906 20271125 20271224 "
           "20280117 20280221 20280414 20280529 20280619 20280704 20280904 20281123 20281225".split())
early.update("20271126 20280703 20281124".split())
@lru_cache(None)
def dst(year):
 def sund(m,i):
  return [x[6] for x in dates.monthcalendar(year,m) if x[6]][i]
 return utc(year,3,sund(3,1)),utc(year,11,sund(11,0)),utc(year,3,sund(3,-1)),utc(year,10,sund(10,-1))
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

def pivots(bars, complete, ratio):
    """Use confirmed DOWN swings for trend and opposing zones."""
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

def generate(x,charts):
 a=x[:,:6];signals=[]
 for mid,small in [(3600,300),(14400,900)]:
  B,start,b,d=calendar(a,small);M,ms,me,md=calendar(a,mid)
  ok=(b-start==small//resolution)&(a[start,0]==B[:,0])&(a[b-1,0]==d-resolution)
  tr,z=pivots(B,ok,np.ones(len(B)))
  _,mz=pivots(M,me-ms==mid//resolution,np.ones(len(M)))
  m=np.maximum(0,np.searchsorted(md,B[:,0],'right')-1)
  state,_,floor,cap=upper_state(M);st=state[m]
  time,O,H,L,C,_=B.T
  seg=np.r_[0,np.cumsum((np.diff(time)!=small)|~ok[:-1]|~ok[1:])]
  valid=ok.copy();valid[2:] &= seg[2:]==seg[:-2]
  levels,stops,origins=fvg_levels(B,valid,seg)
  usable=(m>=25)&valid&(b<len(a))&(a[b.clip(max=len(a)-1),0]==d)

  for row,s in enumerate((1,-1)):
   near=L if s==1 else H
   def add(j,model,first,raw,wall=np.inf):
    if j>=len(B) or not usable[j] or seg[j]!=seg[first]:return
    if d[j]!=a[-1,0]:return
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
         small=small))
    if stop>0 and risk>0 and wall-s*C[j]>4*risk and s*(entry-stop)>.001*entry and wall>s*(entry+4*(entry-stop)):
     signals.append((-mid,model,s,entry,stop))
   for i in np.flatnonzero(usable&(st==s)&(tr==s)&(stops[row]>0)&np.isfinite(levels[row])):
    if i+1<len(B) and s*(C[i+1]-C[i])>0 and s*(near[i+1]-near[i])>=0:
     add(i+1,'FVG',i,stops[row,i])
   for i in np.flatnonzero(usable&(st==2)):
    k=m[i];edge=cap[k] if s==1 else floor[k]
    width=cap[k]-floor[k]
    if s*(C[i-1]-edge)<=0 and s*(C[i]-edge)>0:
     j=i+1
     if j<len(B) and s*(C[j]-edge)>0 and s*(C[j]-O[j])>0:
      add(j,'Break',i,s*min(s*edge-.1*width,s*near[j]))
 return sorted(signals)

def fixed(M,n):
 h,l=M[:,2:4].T
 x=extrema(h,n)[:-1];y=extrema(l,n)[:-1]
 hi=x.max(1);lo=y.min(1);w=hi-lo
 def count(b):return b[:,0].astype(int)+(b[:,1:]&~b[:,:-1]).sum(1)
 u=count(x>=hi[:,None]-.1*w[:,None]);d=count(y<=lo[:,None]+.1*w[:,None])
 avg=np.r_[np.zeros(14),extrema(h-l,14)[:-1].mean(1)][n:]
 ok=(u*d>=2)&(w>0)&(w<=avg*6)&(M[n:,4]>lo)&(M[n:,4]<hi)
 return np.r_[np.zeros(n,bool),ok],np.r_[np.zeros(n),lo],np.r_[np.zeros(n),hi],np.arange(len(h))-n
def dynamic(M):
 _,o,h,l,c,vv=M.T
 N=len(M);win=extrema
 span=h-l;avg=np.r_[np.zeros(14),win(span,14).mean(1)[:-1]]
 pivotH=np.r_[False,False,h[2:-2]==win(h,5).max(1),False,False]
 pivotL=np.r_[False,False,l[2:-2]==win(l,5).min(1),False,False]
 starts=[];levels=[]
 for k in range(22,N):
  z=k-2
  for side,p,edge in [(1,pivotL,l),(-1,pivotH,h)]:
   if p[z] and span[z]>0:levels.append((side,edge[z],z))
  tol=.15*avg[k]
  levels=[(d,p,j) for d,p,j in levels if k-j<=120 and d*(c[k]-p)>=-tol]
  if any(l[k]<=p+tol and h[k]>=p-tol and d*(c[k-1]-p)>tol for d,p,j in levels if j<z):
   starts.append((k+1,k))
 def ct(x):return int(x[0])+int(np.sum(x[1:]&~x[:-1]))
 ok=np.zeros(N,bool);lo=np.zeros(N);hi=lo.copy();left=np.zeros(N,int)
 busy=-1;pending=[]
 for known,beg in starts:
  if beg<=busy:continue
  for k in range(max(known,beg+6),min(N,beg+49)):
   top=h[beg:k];bot=l[beg:k];u=max(top);d=min(bot);w=u-d
   if w<=0 or w>6*avg[k] or not d<c[k]<u:continue
   if ct(top>=u-.1*w)*ct(bot<=d+.1*w)<2:continue
   pending.append((k,beg,u,d));break
 for k,beg,u,d in sorted(pending):
   if beg<=busy:continue
   end=k+1
   while end<N:
    if (c[end]>u and c[end-1]>u) or (c[end]<d and c[end-1]<d):break
    end+=1
   sl=slice(k,end);ok[sl]=(c[sl]>d)&(c[sl]<u);lo[sl]=d;hi[sl]=u;left[sl]=beg
   busy=end
 return ok,lo,hi,left

def rebounds(x, charts):
    t=int(x[-1,0])
    if t%900:
        return []
    B,_,_,_=calendar(x,900)
    M,_,_,md=calendar(x,14400)
    trend=confirm_price(M)
    j=len(B)-2
    e=x[-1,1]
    out=[]
    for name,boxes in [('Bounce',fixed(M,24)),('Flex',dynamic(M))]:
        ok,lo,hi,left=boxes
        for i in range(j-4,j):
            k=np.searchsorted(md,B[i,0],'right')-1
            if not ok[k] or abs(trend[k])==1:
                continue
            a,b=lo[k],hi[k]
            w=b-a
            sup,rez=a+.1*w,b-.1*w
            for side,outer,inner,opp,col in [(1,a,sup,rez,3),(-1,b,rez,sup,2)]:
                if not (side*(B[i-1,4]-inner)>0 and side*(B[i,col]-inner)<=0 and side*(B[i,4]-outer)>=0):
                    continue
                q=B[i+1:j+1]
                if np.any(side*(q[:,4]-outer)<0) or np.any(side*(q[:,4]-opp)>=0):
                    continue
                reaction=(side*(q[:,4]-inner)>0)&(side*(q[:,4]-q[:,1])>0)
                if not reaction[-1] or reaction[:-1].any():
                    continue
                c=B[j,4]
                sl=side*min(side*outer,min(side*B[i:j+1,col]))-side*c*.0001
                risk=side*(e-sl)
                if risk<=.001*e or side*(e-inner)<=0 or max(side*c+2*side*(c-sl),side*e+2*risk)>=side*opp-.05*w:
                    continue
                key=(t,-14400,name,side)
                if key in charts:
                    continue
                charts[key]=dict(bars=B[j-47:j+1],upper=M[left[k]:k+1],bottom=a,top=b,
                    support=sup,resistance=rez,small=900,first=47+i-j,begin=0)
                out.append((-14400,name,side,e,sl))
    return out
