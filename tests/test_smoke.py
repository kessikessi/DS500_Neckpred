"""Synthetic smoke tests only; never load the actual calibration or test data."""
import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'code'))
import joblib
import numpy as np
import pandas as pd
from sklearn.base import clone
from adaptive_model import AdaptiveFloodRegressor
import forecast_eval as fe
from prepare_moe_data import build_features, RAW_FILES


def synthetic(n=2400):
    rng=np.random.default_rng(42);t=np.arange(n+72)
    c=130+28*np.sin(t/65)+90*np.maximum(0,np.sin(t/180))**7
    y=np.column_stack([c[h:h+n] for h in range(1,73)])
    X=pd.DataFrame({'water_level':c[:n],'moe__clock_hour':t[:n]%24,'moe__clock_dow':t[:n]//24%7,'moe__clock_doy':1+t[:n]//24%365,
                    'moe__base_target_w_lag0':c[:n],'moe__flood_target_w_lag0':c[:n], 'moe__corr_target_w':c[:n], 'moe__om_rain':rng.random(n)})
    X=pd.concat([X,pd.DataFrame({f'moe__phase_{k}_{j}':np.zeros(n) for k in ['d1','d3','d7','d14','center'] for j in range(24)}),pd.DataFrame({'moe__phase_qdev':rng.random(n)})],axis=1)
    return X,y

class Smoke(unittest.TestCase):
    def test_weights(self):
        y=np.array([[90,100,120,130,140,180,190,200,210,220,500]])
        self.assertAlmostEqual(fe.extreme_bimodal_weights(y)[0],25/11)
    def test_moe_and_shared_pipeline(self):
        X,y=synthetic();m=AdaptiveFloodRegressor(n_estimators=2,min_child_samples=5,n_jobs=1,use_open_meteo=True,min_weather_rows=20)
        self.assertEqual(clone(m).get_params(),m.get_params())
        # Synthetic CV only. Same evaluation entry point as the actual run.
        p,metrics,h=fe.evaluate_model(m,'MoE synthetic',X,y,weight_function=fe.extreme_bimodal_weights,use_weights=True,verbose=False)
        self.assertEqual(p.shape,y.shape);self.assertEqual(len(h),72)
        self.assertTrue(np.isfinite(metrics.mae.iloc[0]));self.assertIn('mae_project_low_90_130',h)
        m.fit(X.iloc[:1800],y[:1800],sample_weight=fe.extreme_bimodal_weights(y[:1800]))
        a=m.predict(X.iloc[2000:2010]);s=m.predict_flood_score(X.iloc[2000:2010]);w=m.predict_flood_warning(X.iloc[2000:2010])
        self.assertEqual(a.shape,(10,72));self.assertTrue(np.isfinite(a).all());self.assertTrue(((s>=0)&(s<=1)).all());self.assertEqual(w.dtype,bool)
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'m.joblib';joblib.dump(m,path);np.testing.assert_allclose(a,joblib.load(path).predict(X.iloc[2000:2010]))
        r,c=fe.conformal_radii(y[2000:2010],a,.95);self.assertEqual(r.shape,(72,));self.assertTrue((r>=0).all())
    def test_feature_causality(self):
        ts=pd.date_range('2000-01-01',periods=100,freq='h');base=pd.DataFrame({'timestamp':ts,'water_level':np.arange(100)+100,'horb_water_level':np.arange(100)+50})
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);d=pd.DataFrame({'Messzeitpunkt':ts.strftime('%d.%m.%Y %H:%M'),'Messwert':np.arange(100)+1})
            for f in RAW_FILES.values():d.to_csv(p/f,sep=';',index=False)
            rain=pd.DataFrame({'timestamp':ts,'station_id':'02074','precipitation_amount':1.,'temperature_air_2m':10.});rain.to_csv(p/'dwd_hourly.csv',index=False)
            a=build_features(base,p);changed=base.copy();changed.loc[60:,'water_level']+=999
            d.loc[60:,'Messwert']+=999;d.to_csv(p/RAW_FILES['oberndorf_q'],sep=';',index=False)
            rain.loc[60:,'precipitation_amount']+=999;rain.to_csv(p/'dwd_hourly.csv',index=False)
            b=build_features(changed,p);pd.testing.assert_frame_equal(a.iloc[:60],b.iloc[:60])
            self.assertEqual(float(a.loc[59,'moe__flood_oberndorf_q_lag0']),60)

if __name__=='__main__':unittest.main()
