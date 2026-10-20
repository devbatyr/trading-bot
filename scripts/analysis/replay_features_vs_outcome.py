"""Replay dataset analysis used for the Phase 2 data review (docs/reviews/phase-2-data-review.md).
Reads replay shards (card_inputs + label) and prints gross/net R, reach-1R rate and positive share by feature.
Run with the signal-generator venv: python -I scripts/analysis/replay_features_vs_outcome.py
"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import pandas as pd, numpy as np
from common import LEGACY_RUN, iter_shards
RUN = sys.argv[1] if len(sys.argv) > 1 else LEGACY_RUN  # run id under REPLAY_DATA_DIR
rows=[]
for d in iter_shards(RUN):
    if True:
        lab=d.get('label'); ci=d['card_inputs']
        if not lab: continue
        rows.append(dict(sym=d['symbol'],dir=d['direction'],ts=d['signal_ts'],conf=d['confidence'],tscore=d.get('technical_score'),
            r=lab['r_multiple'],fees=lab.get('fees_r'),mfe=lab['mfe_r'],outcome=lab['outcome'],amb=lab.get('ambiguous_bar'),
            entry=d['entry_price'],sl=d['stop_loss'],atr_pct=ci.get('atr_pct'),adx=ci.get('adx'),htf1=ci.get('htf_1h'),htf4=ci.get('htf_4h'),
            ema=ci.get('ema_alignment'),rsi=ci.get('rsi'),nconf=len(ci.get('confluences') or []),vol=ci.get('volume_ratio'),btc=ci.get('btc_alignment'),
            struct=ci.get('structure_state'),bos=ci.get('bos'),bb=ci.get('bb_state'),obv=ci.get('obv_trend'),atrp=ci.get('atr_percentile'),
            fund=ci.get('funding_rate'),oi=ci.get('oi_change_4h_pct'),qv=ci.get('quote_volume_24h'),sess=ci.get('session_mode'),mh=ci.get('macd_hist'),mhp=ci.get('macd_hist_prev')))
df=pd.DataFrame(rows); df['ts']=pd.to_datetime(df.ts); df['hour']=df.ts.dt.hour; df['dow']=df.ts.dt.dayofweek
df['net']=df.r-df.fees; df['sl_pct']=(df.entry-df.sl).abs()/df.entry*100; df['sl_atr']=df.sl_pct/df.atr_pct
df['reach1']=df.mfe>=1
pd.set_option('display.width',220); pd.set_option('display.max_rows',200)
def S(g): return pd.Series(dict(n=len(g), gross=round(g.r.mean(),3), net=round(g.net.mean(),3), reach1=round(g.reach1.mean()*100,1), pos=round((g.r>0).mean()*100,1)))
print("fees_r: mean %.3f median %.3f p90 %.3f | ambiguous %.1f%% | sl_pct median %.2f%% p10 %.2f p90 %.2f | sl_atr median %.2f" % (df.fees.mean(),df.fees.median(),df.fees.quantile(.9),df.amb.mean()*100,df.sl_pct.median(),df.sl_pct.quantile(.1),df.sl_pct.quantile(.9),df.sl_atr.median()))
print("GROSS %.3f NET %.3f per trade; total net R all trades: %.0f" % (df.r.mean(), df.net.mean(), df.net.sum()))
def T(name,col,bins=None):
    g = pd.cut(df[col],bins) if bins else df[col]
    print(f"\n== {name}"); print(df.groupby([g] if bins else [col],observed=True).apply(S))
print("\n== htf_4h x dir"); print(df.groupby(['dir','htf4']).apply(S))
print("\n== htf_1h x dir"); print(df.groupby(['dir','htf1']).apply(S))
print("\n== ema_alignment x dir"); print(df.groupby(['dir','ema']).apply(S))
T("ADX","adx",[0,15,20,25,30,40,100]); T("RSI","rsi",[0,30,40,50,60,70,100])
print("\n== RSI x dir"); print(df.groupby(['dir',pd.cut(df.rsi,[0,30,40,50,60,70,100])],observed=True).apply(S))
T("volume ratio","vol",[0,0.7,1,1.5,2,3,100]); T("confluence count","nconf"); T("btc alignment","btc"); T("structure","struct"); T("bb_state","bb"); T("obv","obv")
T("ATR percentile","atrp",[0,20,40,60,80,100]); T("ATR % of price","atr_pct",[0,0.3,0.5,0.8,1.2,2,10]); T("SL % of price","sl_pct",[0,0.5,0.8,1.2,2,3,100]); T("SL in ATR","sl_atr",[0,1.2,1.5,2,2.5,10])
T("24h quote volume","qv",[0,5e7,1e8,3e8,1e9,5e9,1e12]); T("OI change 4h %","oi",[-100,-3,-1,0,1,3,100]); T("hour UTC","hour"); T("day of week","dow"); T("session","sess")
df['macd_dir']=np.where(df.mh>df.mhp,'expanding','contracting'); df['macd_sign']=np.where(df.mh>0,'pos','neg')
print("\n== MACD sign x dir"); print(df.groupby(['dir','macd_sign']).apply(S))
# combos
al = (df.dir.eq('long')&df.htf4.eq('bullish')&df.htf1.eq('bullish'))|(df.dir.eq('short')&df.htf4.eq('bearish')&df.htf1.eq('bearish'))
print("\n== fully HTF-aligned (1h & 4h):"); print(S(df[al])); print("not aligned:"); print(S(df[~al]))
strong = al & (df.adx>25) & (df.vol>1.2)
print("\n== aligned & ADX>25 & vol>1.2:"); print(S(df[strong]))
# quick LightGBM-free check: logistic on a few features for reach1, time split
try:
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    X=pd.get_dummies(df[['dir','htf1','htf4','ema','btc','struct','bb','obv','sess']].astype(str)).astype(float)
    for c in ['adx','rsi','vol','nconf','atrp','atr_pct','sl_atr','oi','hour','conf']: X[c]=df[c].astype(float).fillna(df[c].median())
    tr=df.ts<'2026-08-01'; te=~tr
    m=LogisticRegression(max_iter=2000).fit(X[tr],df.reach1[tr]); p=m.predict_proba(X[te])[:,1]
    print("\n== logistic reach1, train<Aug, test Aug-Oct: AUC %.3f" % roc_auc_score(df.reach1[te],p))
    q=pd.qcut(p,5,duplicates='drop'); print(df[te].groupby(q,observed=True).apply(S))
    m2=LogisticRegression(max_iter=2000).fit(X[tr],(df.net[tr]>0)); p2=m2.predict_proba(X[te])[:,1]
    print("== logistic net>0: AUC %.3f" % roc_auc_score(df.net[te]>0,p2)); q2=pd.qcut(p2,5,duplicates='drop'); print(df[te].groupby(q2,observed=True).apply(S))
except Exception as e: print("sklearn n/a", e)
