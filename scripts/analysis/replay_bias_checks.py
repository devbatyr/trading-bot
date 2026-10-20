"""Bias checks for the Phase 2 data review: ambiguous bars, weekends, exit speed, fee model, simple filters."""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
import pandas as pd, numpy as np
from common import LEGACY_RUN, iter_shards
RUN = sys.argv[1] if len(sys.argv) > 1 else LEGACY_RUN  # run id under REPLAY_DATA_DIR
rows=[]
for d in iter_shards(RUN):
    if True:
        lab=d.get('label'); ci=d['card_inputs']
        if not lab: continue
        ci=d['card_inputs']
        rows.append(dict(sym=d['symbol'],dir=d['direction'],ts=d['signal_ts'],r=lab['r_multiple'],fees=lab['fees_r'],amb=lab['ambiguous_bar'],mfe=lab['mfe_r'],bars=lab['bars_to_outcome'],outcome=lab['outcome'],sl_pct=abs(d['entry_price']-d['stop_loss'])/d['entry_price']*100,atr_pct=ci.get('atr_pct')))
df=pd.DataFrame(rows); df['ts']=pd.to_datetime(df.ts); df['net']=df.r-df.fees; df['wk']=df.ts.dt.dayofweek>=5
print("ambiguous rows: %d (%.1f%%) gross %.3f net %.3f | non-ambiguous: gross %.3f net %.3f" % (df.amb.sum(), df.amb.mean()*100, df[df.amb].r.mean(), df[df.amb].net.mean(), df[~df.amb].r.mean(), df[~df.amb].net.mean()))
print("if ambiguous excluded entirely: net %.3f ; if ambiguous counted as +0.5R (TP1 first): gross %.3f" % (df[~df.amb].net.mean(), np.where(df.amb, 0.5, df.r).mean()))
print("weekday: n %d net %.3f | weekend: n %d net %.3f" % ((~df.wk).sum(), df[~df.wk].net.mean(), df.wk.sum(), df[df.wk].net.mean()))
print("bars_to_outcome: median %.0f, share exit within 2 bars %.1f%%, within 4 bars %.1f%%" % (df.bars.median(), (df.bars<=2).mean()*100, (df.bars<=4).mean()*100))
# fee model sanity: fills count
print("fees_r by sl_pct bucket:"); print(df.groupby(pd.cut(df.sl_pct,[0,0.5,0.8,1.2,2,3,100]),observed=True).fees.mean().round(3))
# simulate: only one signal per symbol per 24h, weekdays, sl_pct>=1.2
df=df.sort_values(['sym','ts']); df['gap']=df.groupby('sym').ts.diff().dt.total_seconds()/3600
sub=df[(df.gap.isna()|(df.gap>24))&(~df.wk)&(df.sl_pct>=1.2)]
print("filter (1/symbol/24h, weekdays, SL>=1.2%%): n %d gross %.3f net %.3f total net %.0f" % (len(sub), sub.r.mean(), sub.net.mean(), sub.net.sum()))
# BTC drift check
btc=df[df.sym=='BTCUSDT'].sort_values('ts'); print("BTC signals long share %.1f%% ; long net %.3f short net %.3f" % ((btc.dir=='long').mean()*100, btc[btc.dir=='long'].net.mean(), btc[btc.dir=='short'].net.mean()))
