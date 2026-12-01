"""Run Laurens' original CV/tuning pipeline and the new V8 Real candidate.
Commands: cv (model selection) and final (only frozen winner, 95% conformal).
Run with an isolated --run-dir. Never uses archived V8/Laurens predictions.
"""
from pathlib import Path
import argparse, hashlib, json
import numpy as np
import pandas as pd
from scipy.stats import randint, uniform, loguniform
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBRegressor
import forecast_eval as fe
from adaptive_model import AdaptiveFloodRegressor
from lstm_model import LSTMRegressor
from prepare_moe_data import LAURENS_PATTERN, MOE_PATTERN

WEIGHT_FUNCTION=fe.extreme_bimodal_weights
COMMON=dict(start_date='2000-01-01',end_date='2026-11-24',calibration_fraction=.1,test_fraction=.2,gap=72)
EXPECTED=[('train',164804,'2000-01-01 00:00','2018-10-19 19:00'),
          ('calibration',23564,'2018-10-22 20:00','2021-06-30 15:00'),
          ('test',47128,'2021-07-03 16:00','2026-11-21 11:00')]
EXPERIMENT_L='laurens_bimodal'
EXPERIMENT_M='moe_v8_real_bimodal'


def checked_splits(pattern,data_path):
    s=fe.load_splits(pattern,data_path=data_path,**COMMON)
    summary=s.summary()
    for (name,n,a,b),(_,r) in zip(EXPECTED,summary.iterrows()):
        if r['split']!=name or int(r['rows'])!=n or pd.Timestamp(r['start'])!=pd.Timestamp(a) or pd.Timestamp(r['end'])!=pd.Timestamp(b):
            raise ValueError(f'Exact split mismatch for {name}: expected {(n,a,b)}, got {(r["rows"],str(r["start"]),str(r["end"]))}. Use the original canonical 72h parquet, do not silently change the split.')
    for a,b in [(s.timestamps_train,s.timestamps_cal),(s.timestamps_cal,s.timestamps_test)]:
        if a.iloc[-1]+pd.Timedelta(hours=72)>=b.iloc[0]:raise ValueError('Train/cal/test target windows overlap.')
    for t in (s.timestamps_train,s.timestamps_cal,s.timestamps_test):
        if not t.is_monotonic_increasing or t.duplicated().any():raise ValueError('Origins must be unique and sorted.')
    return s


def candidates_laurens(jobs):
    # Copied from the current models(3).ipynb, with configurable CPU threads only.
    return {
        'Persistence':fe.PersistenceModel(),
        'Linear regression':Pipeline([('imputer',SimpleImputer(strategy='median')),('linear',LinearRegression())]),
        'Ridge regression':{'estimator':Pipeline([('imputer',SimpleImputer(strategy='median')),('scaler',StandardScaler()),('ridge',Ridge())]),
                            'param_distributions':{'ridge__alpha':loguniform(1e-3,1e3)},'n_iter':20},
        'XGBoost':{'estimator':Pipeline([('imputer',SimpleImputer(strategy='median')),('xgb',XGBRegressor(objective='reg:squarederror',tree_method='hist',multi_strategy='multi_output_tree',n_jobs=jobs,random_state=42))]),
                   'param_distributions':{'xgb__n_estimators':randint(100,800),'xgb__max_depth':randint(3,10),'xgb__learning_rate':loguniform(.01,.3),'xgb__subsample':uniform(.6,.4),'xgb__colsample_bytree':uniform(.5,.5),'xgb__min_child_weight':loguniform(1,20),'xgb__reg_lambda':loguniform(.01,10)},'n_iter':25},
    }


def candidate_lstm(device):
    # Copied from the current lstm.ipynb, updated shared weight_function.
    return {'LSTM':{'estimator':LSTMRegressor(epochs=100,patience=10,scheduler='reduce_lr_on_plateau',weight_function=WEIGHT_FUNCTION,random_state=42,device=device),
                    'param_distributions':{'hidden_size':[16,32,64,128],'num_layers':[1,2],'dropout':[0.,.1,.2,.3],'learning_rate':loguniform(1e-4,3e-3),'batch_size':[512,1024,2048]},'n_iter':10}}


def candidate_moe(jobs,use_open_meteo):
    return {'MoE V8 Real (bimodal)':{'estimator':AdaptiveFloodRegressor(n_jobs=jobs,use_open_meteo=use_open_meteo),
            'param_distributions':{'n_estimators':randint(100,800),'learning_rate':loguniform(.01,.3),'num_leaves':[15,23,31,63,127],'max_depth':[-1,4,6,8,10,12],'min_child_samples':randint(20,201),'reg_lambda':loguniform(.01,20),'reg_alpha':[0.,.1,1.,5.,10.],'subsample':uniform(.6,.4),'colsample_bytree':uniform(.5,.5)},'n_iter':25}}


def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(2**20),b''):h.update(chunk)
    return h.hexdigest()


def write_json(path,d):
    path.write_text(json.dumps(d,indent=2,default=str),encoding='utf-8')


def run_cv(data_path,run_dir,jobs=4,device=None,use_open_meteo=True):
    data_path=Path(data_path).resolve();run_dir=Path(run_dir).resolve()
    if run_dir.exists() and any(run_dir.iterdir()):raise ValueError('Choose an empty run directory; old leaderboards must not mix with this run.')
    run_dir.mkdir(parents=True,exist_ok=True)
    out=run_dir/'comparison'
    s=checked_splits(LAURENS_PATTERN,data_path)
    m=checked_splits(MOE_PATTERN,data_path)
    if len(s.feature_columns)!=64:raise ValueError(f'Expected the 64 predictors in Laurens current notebook, got {len(s.feature_columns)}.')
    for k in ('timestamps_train','timestamps_cal','timestamps_test'):
        if not getattr(s,k).equals(getattr(m,k)):raise ValueError('Different model origins.')
    if s.split_id!=m.split_id or not np.array_equal(s.y_train,m.y_train):raise ValueError('Different train targets/splits.')
    s.summary().to_csv(run_dir/'splits.csv',index=False)
    common=dict(weight_function=WEIGHT_FUNCTION,use_weights=True,n_splits=3,gap=72,out_dir=out)
    _,_,best=fe.cv_experiment(EXPERIMENT_L,candidates_laurens(jobs),s,**common)
    super_candidates={'Superlearner (tuned XGBoost + Ridge + Persistence, NNLS)':fe.superlearner({'XGBoost':best['XGBoost'],'Ridge regression':best['Ridge regression'],'Persistence':fe.PersistenceModel()},LinearRegression(positive=True),n_splits=3,gap=72)}
    fe.cv_experiment(EXPERIMENT_L,super_candidates,s,**common)
    fe.cv_experiment(EXPERIMENT_L,candidate_lstm(device),s,**common)
    fe.cv_experiment(EXPERIMENT_M,candidate_moe(jobs,use_open_meteo),m,**common)
    leaderboard,h=fe.load_cv_comparison(out_dir=out,sort_by='weighted_mse')
    if len(leaderboard)!=7 or leaderboard.split_id.nunique()!=1 or not leaderboard.use_weights.all():raise RuntimeError('Incomplete or incompatible leaderboard.')
    if set(leaderboard.weight_function)!= {'extreme_bimodal_weights'}:raise RuntimeError('Mixed weights.')
    if not np.isfinite(leaderboard.weighted_mse).all():raise RuntimeError('Nonfinite ranking scores.')
    leaderboard.to_csv(run_dir/'leaderboard.csv',index=False);h.to_csv(run_dir/'cv_horizons.csv',index=False)
    h[h.horizon.isin([1,3,6,9,12,24,48,72])].to_csv(run_dir/'cv_selected_horizons.csv',index=False)
    winner=leaderboard.iloc[0];experiment=str(winner.experiment);model=str(winner.model)
    specfile=out/f'{fe._safe_name(experiment)}__{fe._safe_name(model)}.joblib'
    write_json(run_dir/'winner.json',dict(experiment=experiment,model=model,weighted_mse=float(winner.weighted_mse),
               split_id=str(winner.split_id),data_path=str(data_path),data_sha256=sha256(data_path),
               candidate_sha256=sha256(specfile),weight='extreme_bimodal_weights',coverage=.95,
               selection='lowest CV weighted MSE, training only'))
    print(leaderboard[['model','weighted_mse','weighted_rmse','weighted_mae','mae','rmse']].to_string(index=False))
    print('Winner frozen in winner.json. No model calibrated or test evaluated. Run final separately.')
    return leaderboard


def run_final(run_dir):
    run_dir=Path(run_dir).resolve();winner=json.loads((run_dir/'winner.json').read_text());out=run_dir/'comparison'
    marker=run_dir/'final_started.json'
    if marker.exists():raise RuntimeError('Final evaluation already started. Do not select or test another candidate in this run.')
    data=Path(winner['data_path']);p=out/f'{fe._safe_name(winner["experiment"])}__{fe._safe_name(winner["model"])}.joblib'
    if sha256(data)!=winner['data_sha256'] or sha256(p)!=winner['candidate_sha256']:raise ValueError('Data or frozen candidate changed since CV.')
    spec=fe.load_candidate(winner['experiment'],winner['model'],out_dir=out)
    if spec['weight_function'].__name__!='extreme_bimodal_weights' or not spec['use_weights']:raise ValueError('Unexpected weight config.')
    if spec['split_id']!=winner['split_id']:raise ValueError('Unexpected split ID.')
    splits=checked_splits(spec['data_config']['predictor_pattern'],data)
    # Marker created exclusively before accessing final model results; prevents accidental second evaluation.
    with marker.open('x') as f:json.dump(winner,f,indent=2)
    final=fe.final_evaluation(spec,splits,coverages=(.95,),out_dir=run_dir/'final')
    final['horizon_metrics'][final['horizon_metrics'].horizon.isin([1,3,6,9,12,24,48,72])].to_csv(run_dir/'final'/'selected_horizons.csv',index=False)
    # Save the frozen winner's point forecasts and horizon-wise 95% bands for later plotting.
    pred=final['test_predictions'];r=final['radii'][.95]
    np.savez_compressed(run_dir/'final'/'winner_test_predictions.npz',timestamp=splits.timestamps_test.to_numpy(dtype='datetime64[ns]'),actual=splits.y_test,prediction=pred,current=splits.current_level_test,radius95=r)
    write_json(run_dir/'final_completed.json',dict(model=winner['model'],coverage=.95,rows=len(splits.y_test)))
    print(final['metrics'].to_string(index=False));return final


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    c=sub.add_parser('cv');c.add_argument('--data',required=True,type=Path);c.add_argument('--run-dir',required=True,type=Path);c.add_argument('--jobs',type=int,default=4);c.add_argument('--device',default=None,help='LSTM: cpu/cuda/mps or auto');c.add_argument('--no-open-meteo',action='store_true',help='Disable optional historical V6 correction')
    f=sub.add_parser('final');f.add_argument('--run-dir',required=True,type=Path)
    a=p.parse_args()
    if a.command=='cv':run_cv(a.data,a.run_dir,a.jobs,a.device,not a.no_open_meteo)
    else:run_final(a.run_dir)
if __name__=='__main__':main()
