"""Convenient self-contained launcher; run from any working directory."""
from pathlib import Path
import argparse, os, subprocess, sys
ROOT=Path(__file__).resolve().parent
CODE=ROOT/'code'; DATA=ROOT/'data'; OUT=ROOT/'out'
CANON=DATA/'final/pegel_weather_6_hourly_lags12_days_weather_lags_forecast_72h.parquet'
AUG=DATA/'final/neckar_unified_moe_72h.parquet'

def run(*args):
    subprocess.run([sys.executable,*map(str,args)],cwd=ROOT,check=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['check','smoke','prepare','cv','final'])
    p.add_argument('--jobs',type=int,default=4);p.add_argument('--device',default=None,choices=['cpu','cuda','mps']);p.add_argument('--run-name',default='official_bimodal_v8')
    a=p.parse_args(); sys.path.insert(0,str(CODE))
    if a.stage=='smoke':
        run('-m','unittest','discover','-s','tests','-v');return
    if a.stage=='check':
        if not CANON.is_file():raise SystemExit(f'Missing official file: {CANON}\nExtract the complete project ZIP again.')
        from unified_pipeline import checked_splits, LAURENS_PATTERN
        s=checked_splits(LAURENS_PATTERN,CANON)
        if len(s.feature_columns)!=64:raise SystemExit(f'Expected 64 predictors; found {len(s.feature_columns)}.')
        print('Official data split and feature count OK. No fitting or scoring performed.');return
    if a.stage=='prepare':
        if not CANON.is_file():raise SystemExit(f'Missing official file: {CANON}')
        run('run_project.py','check')
        if AUG.is_file():
            from unified_pipeline import checked_splits, MOE_PATTERN
            checked_splits(MOE_PATTERN,AUG)
            print('Prepared dataset already exists; using it unchanged.')
            return
        run(CODE/'prepare_moe_data.py','--base',CANON,'--raw-dir',DATA/'moe_raw','--target-history',DATA/'intermediate/pegel_kirchentellinsfurt.csv','--horb-history',DATA/'intermediate/pegel_horb.csv','--output',AUG);return
    dest=OUT/a.run_name
    if a.stage=='cv':
        if not AUG.exists():raise SystemExit('Run prepare first.')
        args=[CODE/'unified_pipeline.py','cv','--data',AUG,'--run-dir',dest,'--jobs',a.jobs]
        if a.device:args+=['--device',a.device]
        run(*args);return
    if a.stage=='final':
        if not (dest/'winner.json').is_file():raise SystemExit('Run official CV first.')
        run(CODE/'unified_pipeline.py','final','--run-dir',dest)
if __name__=='__main__':main()
