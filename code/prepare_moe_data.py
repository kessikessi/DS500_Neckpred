"""Augment Laurens' canonical 72h parquet, never replace its labels or rows.
All added predictors use observations at or before issue time. Run from repo root.
"""
from pathlib import Path
import argparse, re, json
import numpy as np
import pandas as pd
from dateutil.easter import easter

LAURENS_PATTERN = (r'^(?:(?:water_level|horb_water_level)(?:_lag_[1-6]h)?|'
                   r'precipitation_amount_\d{5}(?:_lag_[1-6]h)?|'
                   r'precipitation_amount_\d{5}_rolling_24h_offset_[0-2]d)$')
MOE_PATTERN = r'^(?:water_level|moe__.*)$'
RAW_FILES = {
    'target_q': 'kirchentellinsfurt_q.csv', 'horb_q': 'horb_q.csv',
    'ammer_q': 'ammer_q.csv', 'steinlach_q': 'steinlach_q.csv',
    'oberndorf_w': 'oberndorf_w.csv', 'oberndorf_q': 'oberndorf_q.csv',
    'rottweil_w': 'rottweil_w.csv', 'rottweil_q': 'rottweil_q.csv',
}
# Rottweil starts after training. Keep columns to make schema stable; model discards
# features with no training observations and never learns from calibration/test.


def read_gauge(path, idx, discharge=False):
    d = pd.read_csv(path, sep=';', usecols=['Messzeitpunkt', 'Messwert'], dtype=str)
    t = pd.to_datetime(d.Messzeitpunkt, format='%d.%m.%Y %H:%M', errors='coerce')
    v = pd.to_numeric(d.Messwert.str.replace(',', '.', regex=False), errors='coerce')
    v = v.mask(v <= -999)
    if discharge: v = v.mask(v < 0)
    return pd.Series(v.to_numpy(), index=t).dropna().groupby(level=0).last().reindex(idx)


def weather_grid(path, idx):
    w = pd.read_csv(path, parse_dates=['timestamp'], dtype={'station_id': str},
                    usecols=['timestamp','station_id','precipitation_amount','temperature_air_2m'])
    if w.timestamp.dt.tz is not None:
        raise ValueError('Weather timestamps must be normalized to the same naive fixed-hour clock as the canonical parquet first.')
    w = w[w.timestamp.between(idx[0], idx[-1])].copy()
    w['precipitation_amount'] = pd.to_numeric(w.precipitation_amount, errors='coerce').mask(lambda x:x<0)
    w['temperature_air_2m'] = pd.to_numeric(w.temperature_air_2m, errors='coerce').mask(lambda x:x<=-999)
    # Match the previous V8 historical DWD convention: lag by one full hour.
    return {k: w.pivot_table(index='timestamp', columns='station_id', values=k).reindex(idx).shift(1).mean(axis=1)
            for k in ['precipitation_amount','temperature_air_2m']}


def build_features(base, raw_dir, target_history=None, horb_history=None):
    raw_dir = Path(raw_dir)
    ts = pd.DatetimeIndex(pd.to_datetime(base.timestamp))
    if ts.tz is not None or ts.has_duplicates or not ts.is_monotonic_increasing:
        raise ValueError('Canonical timestamps must be naive, unique and sorted.')
    idx = pd.date_range(ts.min()-pd.Timedelta(days=31), ts.max(), freq='h')
    obs = pd.DataFrame(index=idx)
    for key, col, path in [('target_w','water_level',target_history),('horb_w','horb_water_level',horb_history)]:
        canonical = pd.Series(pd.to_numeric(base[col],errors='coerce').to_numpy(), index=ts).reindex(idx)
        history = read_gauge(path,idx) if path else pd.Series(np.nan,index=idx)
        # Never replace the current value at a canonical origin. Supplemental history
        # only fills timestamps absent from the source table (e.g. before first origin).
        history.loc[ts] = canonical.loc[ts]
        obs[key] = history
    for k, f in RAW_FILES.items():
        p = raw_dir/f
        if not p.exists():
            if k.startswith('rottweil_'): obs[k]=np.nan; continue
            raise FileNotFoundError(p)
        obs[k] = read_gauge(p,idx,k.endswith('_q'))
    for k,s in weather_grid(raw_dir/'dwd_hourly.csv',idx).items(): obs[k]=s
    F={}
    def add(group,name,val): F['moe__'+group+'_'+name]=val
    target=obs.target_w
    for k in ['target_w','target_q','horb_w','horb_q','ammer_q','steinlach_q']:
        s=obs[k]
        for h in [0,1,3,6,12,24,48,72]: add('base',f'{k}_lag{h}',s.shift(h))
        for h in [1,3,6,24]: add('base',f'{k}_diff{h}',s-s.shift(h))
        for h in [6,24]: add('base',f'{k}_mean{h}',s.rolling(h,min_periods=h).mean())
    for k in ['target_w','target_q','horb_q','ammer_q','steinlach_q']:
        s=obs[k]
        for h in [48,168,720]: add('base',f'{k}_mean{h}',s.rolling(h,min_periods=h//2).mean())
        for h in [24,72]: add('base',f'{k}_range{h}',s.rolling(h,min_periods=h//2).max()-s.rolling(h,min_periods=h//2).min())
    r=obs.precipitation_amount; temp=obs.temperature_air_2m
    for h in [3,6,12,24,48,72,168,336,720]: add('base',f'rain{h}',r.rolling(h,min_periods=h if h<=168 else h//2).sum())
    add('base','temp',temp);add('base','temp_avg24',temp.rolling(24,min_periods=24).mean())
    for name,z,p in [('hour',idx.hour,24),('dow',idx.dayofweek,7),('annual',idx.dayofyear,365.25)]:
        add('base',name+'_sin',np.sin(2*np.pi*z/p));add('base',name+'_cos',np.cos(2*np.pi*z/p))
    hol=set()
    for y in range(idx[0].year,idx[-1].year+1):
        e=pd.Timestamp(easter(y));hol.update(pd.Timestamp(y,m,d) for m,d in [(1,1),(1,6),(5,1),(10,3),(11,1),(12,25),(12,26)])
        hol.update(e+pd.Timedelta(days=d) for d in [-2,1,39,50,60])
    add('base','holiday',idx.normalize().isin(hol));add('base','weekend',idx.dayofweek>=5)
    add('clock','hour',idx.hour);add('clock','dow',idx.dayofweek);add('clock','doy',idx.dayofyear)
    dev=target-target.rolling(24,min_periods=12).mean()
    for lag in range(24):
        for days in [1,3,7,14]:
            add('phase',f'd{days}_{lag}',pd.concat([target.shift(lag+24*j) for j in range(days)],axis=1).mean(axis=1)-target)
        add('phase',f'center_{lag}',pd.concat([dev.shift(lag+24*j) for j in range(7)],axis=1).mean(axis=1))
    add('phase','qdev',obs.target_q-obs.target_q.rolling(24,min_periods=6).mean())
    for k in ['target_w','target_q','horb_w','horb_q','ammer_q','steinlach_q','oberndorf_w','oberndorf_q','rottweil_w','rottweil_q']:
        s=obs[k]
        for h in [0,3,6,12,24,48,72]: add('flood',f'{k}_lag{h}',s.shift(h))
        for h in [3,6,12,24,48]: add('flood',f'{k}_diff{h}',s-s.shift(h))
        for h in [6,24,72]:
            add('flood',f'{k}_max{h}',s.rolling(h,min_periods=h//2).max())
            if k.endswith('_q'): add('flood',f'{k}_mean{h}',s.rolling(h,min_periods=h//2).mean())
    for h in [3,6,12,24,48,72,168]: add('flood',f'rain{h}',r.rolling(h,min_periods=max(1,h//2)).sum())
    add('flood','temp',temp);add('flood','sin_year',np.sin(idx.dayofyear*2*np.pi/365.25));add('flood','cos_year',np.cos(idx.dayofyear*2*np.pi/365.25))
    for up,down in [('rottweil_q','oberndorf_q'),('oberndorf_q','horb_q')]:
        for h in [6,12,24]: add('flood',f'{down}_minus_{up}_lag{h}',obs[down]-obs[up].shift(h))
    for k in ['target_w','target_q','horb_w','horb_q','ammer_q','steinlach_q','precipitation_amount','temperature_air_2m']:
        s=obs[k];add('corr',k,s)
        for h in [6,24,72]: add('corr',f'{k}_diff{h}',s-s.shift(h));add('corr',f'{k}_mean{h}',s.rolling(h,min_periods=h//2).mean())
    for h in [6,24,72,168]: add('corr',f'dwd_rain{h}',r.rolling(h,min_periods=h//2).sum())
    om=raw_dir/'open_meteo.csv'
    if om.exists():
        w=pd.read_csv(om,skiprows=3);w['time']=pd.to_datetime(w.time);w=w.set_index('time')
        if w.index.has_duplicates or w.index.tz is not None: raise ValueError('Normalize Open-Meteo time coordinates first.')
        w=w.reindex(idx).shift(3);rain=w['precipitation (mm)']; t=w['temperature_2m (°C)']
        for h in [3,6,12,24,48,72,168]: add('om',f'rain{h}',rain.rolling(h,min_periods=h).sum())
        for h in [6,24,72]: add('om',f'temp{h}',t.rolling(h,min_periods=h).mean())
        add('om','temperature',t);add('om','rain',rain);add('om','wet24',(rain>0).where(rain.notna()).rolling(24,min_periods=24).sum())
    return pd.DataFrame(F,index=idx,dtype=np.float32).loc[ts].reset_index(drop=True)


def main():
    import pyarrow.parquet as pq
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base',type=Path,required=True,help='Laurens original 72h parquet')
    p.add_argument('--raw-dir',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--target-history',type=Path,help='optional original pegel_kirchentellinsfurt.csv')
    p.add_argument('--horb-history',type=Path,help='optional original pegel_horb.csv')
    a=p.parse_args()
    if a.base.resolve()==a.output.resolve() or a.output.exists(): raise ValueError('Use a new output file; original parquet is never modified.')
    cols=pq.read_schema(a.base).names
    selected=[c for c in cols if c in ['timestamp','water_level','water_levels','horb_water_level'] or re.fullmatch(LAURENS_PATTERN,c)]
    base=pd.read_parquet(a.base,columns=selected)
    base['timestamp']=pd.to_datetime(base.timestamp)
    base=base.loc[base.timestamp.between('2000-01-01','2026-11-24')].sort_values('timestamp').reset_index(drop=True)
    extra=build_features(base,a.raw_dir,a.target_history,a.horb_history)
    out=pd.concat([base,extra],axis=1)
    a.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=a.output.with_suffix('.tmp.parquet')
    try:
        out.to_parquet(tmp,index=False)
        tmp.replace(a.output)
    finally:
        tmp.unlink(missing_ok=True)
    print(f'Saved {len(out):,} canonical origins, {len(extra.columns)} additional columns to {a.output}')
    print('No target values or canonical features modified; missing auxiliary values retained.')

if __name__=='__main__': main()
