"""Render the exact levels captured by the signal engine, with no future bars."""
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import numpy as np

BG, PANEL, INK, MUTED = "#0A101B","#111D2E","#F2F6FF","#A9BCD1"
UP, DOWN, BLUE, GOLD = "#36D7AF","#FF7186","#77B8FF","#FFCE76"
KST = timezone(timedelta(hours=9))


@lru_cache(None)
def font(size,bold=False):
    for path in ("runtime/v21_fonts/NanumGothic"+("Bold" if bold else "")+".ttf",
                 f"C:/Windows/Fonts/malgun{'bd' if bold else ''}.ttf",
                 "/usr/share/fonts/truetype/nanum/NanumGothic"+("Bold" if bold else "")+".ttf"):
        if Path(path).exists():
            return ImageFont.truetype(path,size)
    raise RuntimeError("Install fonts-nanum for the Korean alert chart")


def render(sym,t,hit,ctx,feed,replay=False):
    side,f,model,entry,sl,tp,rr,ratio,body,q,prev,extra=hit
    img=Image.new("RGB",(1200,1120),BG)
    d=ImageDraw.Draw(img)
    def txt(x,y,label,color=INK,size=23,bold=False,anchor="lm"):
        d.text((x,y),str(label),font=font(size,bold),fill=color,anchor=anchor)
    def dash(x,y,end,c):
        for i in range(int(x),int(end),16):
            d.line((i,y,min(i+9,end),y),fill=c,width=2)
    def fmt(v):
        return f"{v:,.{max(2,5-int(np.floor(np.log10(max(abs(entry),1e-10)))))}f}".rstrip("0").rstrip(".")
    stamp=datetime.fromtimestamp(t,KST)
    color=UP if side==1 else DOWN
    label={"Bounce":"BOX 반등","Break":"BOX 돌파","FVG":"FVG 되돌림"}[model]
    tf="4H" if f==-14400 else "1H"
    small=ctx["small"]
    txt(42,46,sym+"USDT",INK,37,True)
    txt(445,46,label+"   /   "+("LONG" if side==1 else "SHORT")+f"   {rr}R",color,30,True)
    txt(1154,46,stamp.strftime("%m.%d  %H:%M KST"),MUTED,23,False,"rm")
    txt(43,96,("과거 신호 재현  ·  기존 검증 데이터" if replay else "Bitget  ·  USDT 무기한")+"     /     "+tf+f" → {small//60}분     /     마감 기준",MUTED,22)
    bottom,top=ctx["bottom"],ctx["top"]
    a=ctx["bars"]
    initial=ctx["first"]
    headline={"Bounce":"① 경계 접촉    ② 박스 안쪽 회복","Break":"① 경계 돌파    ② 다음 봉 유지","FVG":"① 갭 재접촉    ② 추세 방향 확인"}[model]
    for upper,bars,y0,y1 in [(True,ctx["upper"],201,382),(False,a,496,853)]:
        d.rounded_rectangle((26,y0-67,1174,y1+24),20,fill=PANEL)
        txt(49,y0-34,tf+"   /   "+("추세" if model=="FVG" else "박스 구간") if upper else f"{small//60}분   /   진입 근거",INK,25,True)
        info=(("상승 추세" if side==1 else "하락 추세") if model=="FVG" else f"하단  {fmt(bottom)}     상단  {fmt(top)}") if upper else headline
        if upper and model=="FVG":
            info+=f"    /    FVG   {fmt(bottom)} ~ {fmt(top)}"
        txt(1147,y0-34,info,BLUE if upper else GOLD,22,True,"rm")
        l,r=51,891
        step=(r-l)/len(bars)
        def X(i):return int(l+(i+.5)*step)
        lo,hi=min(bars[:,3]),max(bars[:,2])
        if not upper:
            lo,hi=min(lo,sl,tp),max(hi,sl,tp)
        pad=max((hi-lo)*.08,1e-10)
        lo-=pad
        hi+=pad
        def Y(price):return round(y1-(price-lo)*(y1-y0)/(hi-lo))
        if not upper or model!="FVG":
            x0=l if upper else max(l,X(ctx["begin"])-int(step/2))
            ytop,ybottom=max(y0,Y(top)),min(y1,Y(bottom))
            if ybottom>=ytop:
                d.rectangle((x0,ytop,r,ybottom),fill="#1C3654" if model!="FVG" else "#423A30")
                if model=="Bounce":
                    for v,w in [(top,ctx["resistance"]),(ctx["support"],bottom)]:
                        if min(y1,Y(w))>=max(y0,Y(v)):
                            d.rectangle((l,max(y0,Y(v)),r,min(y1,Y(w))),fill="#304C69")
                for v in (bottom,top):
                    if lo<=v<=hi:
                        d.line((x0,Y(v),r,Y(v)),fill=GOLD if model=="FVG" else BLUE,width=2)
        for i,(_,o,h,low,c,_) in enumerate(bars):
            x=X(i)
            k=UP if c>=o else DOWN
            w=int(.31*step)
            d.line((x,Y(h),x,Y(low)),fill=k,width=2)
            y=min(Y(o),Y(c))
            d.rectangle((x-w,y,x+w,max(y+2,Y(o),Y(c))),fill=k)
        if upper:
            for v,tag in [(max(bars[:,2]),"고가"),(min(bars[:,3]),"저가")]:
                txt(927,Y(v),tag+"  "+fmt(v),MUTED,21)
        else:
            levels=sorted([(Y(px),tag,px,col) for tag,px,col in [("진입",entry,INK),("목표",tp,UP),("손절",sl,DOWN)]])
            last=y0-54
            for idx,(y,tag,v,k) in enumerate(levels):
                dash(l,y,r,k)
                pos=min(y1-10-49*(2-idx),max(y,last+49,y0+12))
                last=pos
                d.line((r,y,r+26,pos),fill=k,width=2)
                d.rounded_rectangle((917,pos-21,1152,pos+21),8,fill="#0C1421",outline=k)
                txt(930,pos,tag,k,20,True)
                txt(1139,pos,fmt(v),k,22,True,"rm")
            for i,num in [(initial,"1"),(len(bars)-1,"2")]:
                x=X(i)
                y=Y(bars[i,3 if side==1 else 2])
                cy=max(y0+16,min(y1-16,y+(35 if num=="1" else 78)*side))
                if num=="1":
                    x-=20
                d.line((X(i),y,x,cy),fill=GOLD,width=2)
                d.ellipse((x-15,cy-15,x+15,cy+15),fill=GOLD)
                txt(x,cy,num,BG,19,True,"mm")
            for i in [0,12,24,36,47]:
                txt(X(i),906,datetime.fromtimestamp(bars[i,0]+small,KST).strftime("%H:%M"),MUTED,18,False,"mm")
    txt(48,956,"거래량  /  "+feed,INK,23,True)
    txt(1147,956,f"확인봉  {ratio:.2f}배",GOLD,23,True,"rm")
    maxvol=max(max(a[:,5]),1)
    for i,v in enumerate(a[:,5]):
        if v>0:
            x=X(i)
            d.rectangle((x-5,1060-int(76*v/maxvol),x+5,1060),fill=GOLD if i in (initial,47) else "#6084A9")
    unit = "USDT" if feed=="Bitget" else "TWD" if feed.endswith(".TW") else "HKD" if feed.endswith(".HK") else "EUR" if feed=="ASML.AS" else "USD"
    title = "거래대금" if feed=="Bitget" else "추정 거래대금"
    amount = f"{prev:,.0f}  →  {q:,.0f} {unit}" if np.isfinite([prev,q]).all() else "자료 부족 · 반등 필터 제외"
    txt(48,1090,title+"  ·  직전 → 최근 60거래분",MUTED,20)
    txt(1147,1090,amount,INK,20,True,"rm")
    buf=BytesIO()
    img.save(buf,format="PNG")
    return buf.getvalue()
