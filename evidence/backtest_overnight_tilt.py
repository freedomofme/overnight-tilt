import numpy as np, pandas as pd, yfinance as yf, warnings
warnings.filterwarnings("ignore")
raw = yf.download(["QQQ"], start="1999-03-01", auto_adjust=True, progress=False)
o = raw["Open"]["QQQ"].dropna(); c = raw["Close"]["QQQ"].dropna()
on = (o/c.shift(1)-1); intra=(c/o-1)
ma50=c.rolling(50).mean(); ma200=c.rolling(200).mean()
trend=(ma50>ma200).shift(1).fillna(False)
prev=(c/c.shift(1)-1).shift(1)
df=pd.DataFrame(dict(on=on,intra=intra,trend=trend,prev=prev)).dropna()
print("last date",df.index[-1].date(),"n",len(df))
def strat(wo,wi,skip_bigup=False,tr=True):
    wi_s=pd.Series(wi,index=df.index,dtype=float)
    if skip_bigup: wi_s[df.prev>0.015]=0.0
    r=wo*df.on+wi_s*df.intra
    if tr: r=r.where(df.trend,0.0)
    return r
def stats(r,label,sub):
    r=r[sub]
    ann=r.mean()*252; vol=r.std()*np.sqrt(252)
    w=((1+r).rolling(6).apply(np.prod,raw=True)-1).dropna()
    eq=(1+r).cumprod(); dd=(eq/eq.cummax()-1).min()
    print(f"{label:38s} ann {ann:6.1%} vol {vol:5.1%} sharpe {ann/vol:5.2f} maxDD {dd:6.1%} | 6d: mean {w.mean():+.2%} med {w.median():+.2%} p5 {w.quantile(.05):+.2%} p95 {w.quantile(.95):+.2%} worst {w.min():+.1%} win {(w>0).mean():.0%}")
for name,sub in [("ALL",df.index>="1999"),("2010+",df.index>="2010"),("2020+",df.index>="2020")]:
    print("==",name)
    stats(strat(1,1,tr=False),"buy&hold 1.0x (no switch)",sub)
    stats(strat(1,1),"trend switch 1.0x",sub)
    stats(strat(1.3,0.4),"overnight 1.3x / intraday 0.4x",sub)
    stats(strat(1.3,0.4,True),"  + skip intraday after +1.5% day",sub)
    stats(strat(1.0,0.4,True),"overnight 1.0x / intraday 0.4x +skip",sub)
    stats(strat(1.3,0.0),"overnight 1.3x only",sub)
    stats(strat(2.0,2.0),"max leverage 2.0x all day",sub)
t=df[df.trend]
print("trend-on days:",len(t),"on bp %.1f intra bp %.1f on vol %.3f intra vol %.3f"%(t.on.mean()*1e4,t.intra.mean()*1e4,t.on.std()*np.sqrt(252),t.intra.std()*np.sqrt(252)))
t2=t[t.index>="2020"]
print("trend-on 2020+:",len(t2),"on bp %.1f intra bp %.1f"%(t2.on.mean()*1e4,t2.intra.mean()*1e4))
print("now: ma50>ma200",bool(ma50.iloc[-1]>ma200.iloc[-1]),"last close",c.index[-1].date(),"last day ret %.4f"%float(c.iloc[-1]/c.iloc[-2]-1), "close",float(c.iloc[-1]),"vs ma200 %.4f"%float(c.iloc[-1]/ma200.iloc[-1]-1))
