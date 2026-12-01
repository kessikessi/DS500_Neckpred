"""Fold-local V8 Real adaptation for Laurens' sklearn-compatible pipeline.
No external pretrained models, OOF predictions or future observed precipitation.
"""
import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, RegressorMixin
from sklearn.model_selection import TimeSeriesSplit
from sklearn.utils.validation import check_is_fitted
from lightgbm import LGBMRegressor, LGBMClassifier
from forecast_eval import extreme_bimodal_weights

BANDS = [(1,6),(7,12),(13,24),(25,48),(49,72)]
GATES = [('risk',.05,.35),('risk',.1,.5),('risk',.02,.25),('risk',.15,.6),('risk',.03,.15),('risk',.2,.7),('old',0,0)]

class Features:
    def __init__(self, X):
        self.current=X.water_level.to_numpy(np.float32)
        self.hour=X['moe__clock_hour'].to_numpy(np.int32)
        self.dow=X['moe__clock_dow'].to_numpy(np.int32)
        self.doy=X['moe__clock_doy'].to_numpy(np.float32)
        self.groups={k:X.loc[:,X.columns.str.startswith('moe__'+k+'_')].to_numpy(np.float32) for k in ['base','flood','corr','om']}
        self.phase={k:X[[f'moe__phase_{k}_{j}' for j in range(24)]].to_numpy(np.float32) for k in ['d1','d3','d7','d14','center']}
        self.qdev=X['moe__phase_qdev'].to_numpy(np.float32)
        self.om_ok=np.isfinite(self.groups['om']).all(1)&(self.groups['om'].shape[1]>0)
        if not np.isfinite(self.current).all(): raise ValueError('Current water levels must be finite.')
    def design(self,i,h,group):
        hour=(self.hour[i]+h)%24
        sin=np.sin(2*np.pi*hour/24);cos=np.cos(2*np.pi*hour/24)
        if group=='flood': return np.column_stack([self.groups[group][i],h,sin,cos]).astype(np.float32)
        lag=(-h)%24;dow=(self.dow[i]+(self.hour[i]+h)//24)%7
        return np.column_stack([self.groups['base'][i],h,sin,cos,dow>=5,
           *[self.phase[k][i,lag] for k in ['d1','d3','d7','d14','center']],self.phase['center'][i,0],self.qdev[i]]).astype(np.float32)
    def correction(self,i,h,g,b):
        c=self.current[i];hour=(self.hour[i]+h)%24;doy=self.doy[i]
        return np.column_stack([self.groups['corr'][i],h,c,g,b,g-c,b-c,np.sin(2*np.pi*hour/24),np.cos(2*np.pi*hour/24),np.sin(2*np.pi*doy/365.25),np.cos(2*np.pi*doy/365.25),self.groups['om'][i]]).astype(np.float32)


def _cells(g,c):
    return np.searchsorted([90,110,130,150,200],g)*2+((c[:,None]>=90)&(c[:,None]<=130))

def _base(g,l,c,W):
    out=g.copy();cells=_cells(g,c)
    for k,(lo,hi) in enumerate(BANDS):
        sl=slice(lo-1,hi);a=W[k,cells[:,sl]];out[:,sl]+=a*(l[:,sl]-g[:,sl])
    return out

def _gate(b,z,s,c,param):
    name,a,hi=param
    if name=='old': alpha=np.maximum(np.clip((z-140)/60,0,1),np.clip((c[:,None]-150)/70,0,1))
    else: alpha=np.maximum(np.clip((s-a)/(hi-a),0,1),np.clip((c[:,None]-170)/60,0,1))
    return b+alpha*(z-b)

class AdaptiveFloodRegressor(RegressorMixin, BaseEstimator):
    """Predict all 72 horizons. Shared row weights replace V8's old extra weights.

    General (two horizon bands), conditional low specialist (five bands),
    upstream flood expert and risk classifier. V6 past-weather residual correction
    is fitted only on internal OOF observations if coverage is sufficient.
    All training origins are used; sampled horizons keep scalar LightGBM feasible.
    """
    def __init__(self,n_estimators=100,learning_rate=.085,num_leaves=31,max_depth=-1,
                 min_child_samples=85,reg_lambda=10.,reg_alpha=0.,max_bin=63,
                 colsample_bytree=1.,subsample=1.,horizons_per_band=3,
                 flood_horizon_samples=4,inner_splits=3,gap=72,n_jobs=4,
                 random_state=42,use_open_meteo=True,min_weather_rows=500):
        self.n_estimators=n_estimators;self.learning_rate=learning_rate;self.num_leaves=num_leaves
        self.max_depth=max_depth;self.min_child_samples=min_child_samples;self.reg_lambda=reg_lambda
        self.reg_alpha=reg_alpha;self.max_bin=max_bin;self.colsample_bytree=colsample_bytree;self.subsample=subsample
        self.horizons_per_band=horizons_per_band;self.flood_horizon_samples=flood_horizon_samples
        self.inner_splits=inner_splits;self.gap=gap;self.n_jobs=n_jobs;self.random_state=random_state
        self.use_open_meteo=use_open_meteo;self.min_weather_rows=min_weather_rows
    def _params(self):
        return dict(n_estimators=self.n_estimators,learning_rate=self.learning_rate,num_leaves=self.num_leaves,max_depth=self.max_depth,
                    min_child_samples=self.min_child_samples,reg_lambda=self.reg_lambda,reg_alpha=self.reg_alpha,max_bin=self.max_bin,
                    colsample_bytree=self.colsample_bytree,subsample=self.subsample,subsample_freq=1 if self.subsample<1 else 0,
                    n_jobs=self.n_jobs,verbosity=-1,random_state=self.random_state,force_col_wise=True)
    def _sample(self,rows,lo,hi,n,rng):
        # Every origin contributes n sampled horizons, stratified if possible.
        edges=np.linspace(lo,hi+1,n+1,dtype=int)
        h=np.column_stack([rng.integers(edges[j],max(edges[j]+1,edges[j+1]),len(rows)) for j in range(n)]).ravel()
        return np.repeat(rows,n),np.minimum(h,hi)
    def _train(self,F,y,w,rows):
        rng=np.random.default_rng(self.random_state);params=self._params();models={'general':{},'low':{}}
        for lo,hi in [(1,12),(13,72)]:
            i,h=self._sample(rows,lo,hi,self.horizons_per_band,rng)
            m=LGBMRegressor(objective='regression_l1',**params)
            m.fit(F.design(i,h,'base'),y[i,h-1]-F.current[i],sample_weight=w[i]);models['general'][lo,hi]=m
        for lo,hi in BANDS:
            i,h=self._sample(rows,lo,hi,self.horizons_per_band,rng);t=y[i,h-1];keep=(t>=90)&(t<=130)
            if keep.sum()<max(2,self.min_child_samples): models['low'][lo,hi]=None;continue
            m=LGBMRegressor(objective='regression_l1',**params)
            m.fit(F.design(i[keep],h[keep],'base'),t[keep],sample_weight=w[i[keep]]);models['low'][lo,hi]=m
        i,h=self._sample(rows,1,72,self.flood_horizon_samples,rng);t=y[i,h-1];A=F.design(i,h,'flood')
        m=LGBMRegressor(objective='regression_l1',**params);m.fit(A,t-F.current[i],sample_weight=w[i]);models['flood']=m
        target=(t>200).astype(int)
        if np.unique(target).size==1: models['risk']=float(target[0])
        else:
            m=LGBMClassifier(**params);m.fit(A,target,sample_weight=w[i]);models['risk']=m
        return models
    def _raw(self,F,rows,models):
        n=len(rows);out={k:np.empty((n,72),np.float32) for k in ['g','l','z','s']}
        for start in range(0,n,2048):
            rr=rows[start:start+2048];dest=slice(start,start+len(rr))
            for k,bandmodels in [('g',models['general']),('l',models['low'])]:
                for (lo,hi),m in bandmodels.items():
                    for h0 in range(lo,hi+1,8):
                        hs=np.arange(h0,min(h0+8,hi+1));sl=slice(h0-1,h0-1+len(hs))
                        if m is None: v=np.clip(out['g'][dest,sl],90,130)
                        else:
                            v=m.booster_.predict(F.design(np.repeat(rr,len(hs)),np.tile(hs,len(rr)),'base'),num_threads=self.n_jobs).reshape(len(rr),len(hs))
                            v=v+F.current[rr,None] if k=='g' else np.clip(v,90,130)
                        out[k][dest,sl]=v
            for h0 in range(1,73,8):
                hs=np.arange(h0,min(h0+8,73));sl=slice(h0-1,h0-1+len(hs));A=F.design(np.repeat(rr,len(hs)),np.tile(hs,len(rr)),'flood')
                out['z'][dest,sl]=F.current[rr,None]+models['flood'].booster_.predict(A,num_threads=self.n_jobs).reshape(len(rr),len(hs))
                m=models['risk'];out['s'][dest,sl]=m if isinstance(m,float) else m.booster_.predict(A,num_threads=self.n_jobs).reshape(len(rr),len(hs))
        return out
    def _fit_low_gate(self,d):
        W=np.zeros((5,12));C=_cells(d['g'],d['c']);grid=np.arange(0,1.01,.2)
        for k,(lo,hi) in enumerate(BANDS):
            sl=slice(lo-1,hi);cell=C[:,sl];g=d['g'][:,sl];l=d['l'][:,sl];y=d['y'][:,sl];w=np.broadcast_to(d['w'][:,None],g.shape)
            for j in range(12):
                mask=cell==j;cap=.8 if 2<=j<6 else (.2 if j<8 else 0.)
                if mask.sum()<100 or cap==0: continue
                options=grid[grid<=cap+1e-8];loss=[np.average((g[mask]+a*(l[mask]-g[mask])-y[mask])**2,weights=w[mask]) for a in options]
                W[k,j]=options[np.argmin(loss)]
        return W
    def _fit_correction(self,F,ds):
        if not self.use_open_meteo: return None
        As=[];ys=[];ws=[];n=0
        for d in ds:
            loc=np.flatnonzero(F.om_ok[d['ix']]);n+=len(loc)
            if not len(loc):continue
            j=np.repeat(loc,24);h=np.tile(np.arange(3,73,3),len(loc));b=_base(d['g'],d['l'],d['c'],self.low_gate_)
            g=d['g'][j,h-1];base=b[j,h-1]
            As.append(F.correction(d['ix'][j],h,g,base));ys.append(d['y'][j,h-1]-base);ws.append(d['w'][j])
        if n<self.min_weather_rows:return None
        m=LGBMRegressor(objective='regression_l1',n_estimators=70,learning_rate=.05,num_leaves=15,min_child_samples=150,reg_lambda=15,max_bin=63,n_jobs=self.n_jobs,verbosity=-1,random_state=self.random_state,force_col_wise=True)
        m.fit(np.concatenate(As),np.concatenate(ys),sample_weight=np.concatenate(ws));return m
    def _correct(self,F,d,b,m):
        if m is None:return b
        out=b.copy();loc=np.flatnonzero(F.om_ok[d['ix']])
        for start in range(0,len(loc),2048):
            ll=loc[start:start+2048]
            for h0 in range(1,73,8):
                hs=np.arange(h0,min(h0+8,73));j=np.repeat(ll,len(hs));h=np.tile(hs,len(ll));g=d['g'][j,h-1];base=b[j,h-1]
                cor=m.booster_.predict(F.correction(d['ix'][j],h,g,base),num_threads=self.n_jobs)
                gate=np.clip((base-75)/15,0,1)*np.clip((155-base)/25,0,1)
                out[j,h-1]=base+.5*gate*np.clip(cor,-8,8)
        return out
    def fit(self,X,y,sample_weight=None):
        if not isinstance(X,pd.DataFrame):raise TypeError('AdaptiveFloodRegressor requires the named feature DataFrame.')
        if self.inner_splits!=3:raise ValueError('Three internal OOF folds required for the low gate, residual model and flood gate.')
        y=np.asarray(y,dtype=np.float32);F=Features(X);n=len(X)
        if y.shape!=(n,72) or not np.isfinite(y).all():raise ValueError('Expected finite (n,72) targets.')
        w=np.asarray(extreme_bimodal_weights(y) if sample_weight is None else sample_weight,dtype=np.float32)
        if w.shape!=(n,) or not np.isfinite(w).all() or np.any(w<=0):raise ValueError('Invalid sample_weight.')
        ds=[]
        for tr,va in TimeSeriesSplit(n_splits=3,gap=self.gap).split(X):
            # Omit trailing rows in earlier internal meta blocks so their 72h targets
            # cannot overlap the next block. This does not affect the outer CV rows.
            rr=va[:-self.gap] if len(ds)<2 else va
            if not len(rr):raise ValueError('Not enough rows for the internal OOF blocks.')
            d=self._raw(F,rr,self._train(F,y,w,tr));d.update(ix=rr,y=y[rr],c=F.current[rr],w=w[rr]);ds.append(d)
        self.low_gate_=self._fit_low_gate(ds[0])
        # Gate tuning sees only OOF predictions. Correction fitted on earlier meta rows.
        early_corr=self._fit_correction(F,[ds[1]])
        d=ds[2];b=self._correct(F,d,_base(d['g'],d['l'],d['c'],self.low_gate_),early_corr)
        loss=[np.average(np.mean((_gate(b,d['z'],d['s'],d['c'],p)-d['y'])**2,axis=1),weights=d['w']) for p in GATES]
        self.flood_gate_=GATES[int(np.argmin(loss))]
        self.warning_thresholds_=[]
        for lo,hi in BANDS:
            v=[]
            for q in ds:
                sl=slice(lo-1,hi);mask=(q['y'][:,sl]>200)&(q['c'][:,None]<=200);v.extend(q['s'][:,sl][mask])
            self.warning_thresholds_.append(float(np.quantile(v,.2)) if v else .1)
        # Refit weather correction on all later internal OOF data; no calibration or test labels.
        self.correction_=self._fit_correction(F,ds[1:]);self.models_=self._train(F,y,w,np.arange(n))
        self.feature_names_in_=np.asarray(X.columns,dtype=object);self.n_features_in_=X.shape[1]
        return self
    def _predict_details(self,X):
        check_is_fitted(self,'models_')
        if list(X.columns)!=list(self.feature_names_in_):raise ValueError('Feature columns differ from fit.')
        F=Features(X);d=self._raw(F,np.arange(len(X)),self.models_);d.update(ix=np.arange(len(X)),c=F.current)
        b=self._correct(F,d,_base(d['g'],d['l'],d['c'],self.low_gate_),self.correction_)
        return _gate(b,d['z'],d['s'],d['c'],self.flood_gate_),d['s']
    def predict(self,X):return self._predict_details(X)[0]
    def predict_flood_score(self,X):return self._predict_details(X)[1]
    def predict_flood_warning(self,X):
        s=self.predict_flood_score(X);th=np.empty(72)
        for (lo,hi),v in zip(BANDS,self.warning_thresholds_):th[lo-1:hi]=v
        return s>=th[None,:]
