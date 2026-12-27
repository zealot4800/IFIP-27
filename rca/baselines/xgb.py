"""Classic ML baseline: XGBoost on aggregated counters for the fault type,
plus the graph heuristic (rca.graph.localize) for the location."""
import warnings

import numpy as np

from ..graph import rank_locations
from ..incident import root_layer
from .features import matrix

PARAMS = dict(n_estimators=300, max_depth=4, learning_rate=0.1, subsample=0.9,
              colsample_bytree=0.9, min_child_weight=1, reg_lambda=1.0,
              tree_method="hist", eval_metric="mlogloss")


class XGBTypeModel:
    def __init__(self, seed=0, **kw):
        self.seed = seed
        self.params = {**PARAMS, **kw}
        self.model = None
        self.classes = None
        self.names = None

    def fit(self, feats, labels):
        from xgboost import XGBClassifier
        X, self.names = matrix(feats)
        self.classes = sorted(set(labels))
        y = np.array([self.classes.index(l) for l in labels])
        if len(self.classes) == 1:
            self.model = None
            return self
        self.model = XGBClassifier(random_state=self.seed, n_jobs=0, **self.params)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.model.fit(X, y)
        return self

    def _X(self, feats):
        return np.array([[float(d.get(n, 0.0)) for n in self.names] for d in feats], dtype=float)

    def predict_proba(self, feats):
        if self.model is None:
            return np.ones((len(feats), 1))
        return self.model.predict_proba(self._X(feats))

    def predict(self, feats):
        P = self.predict_proba(feats)
        return [self.classes[int(i)] for i in P.argmax(axis=1)]

    def importances(self, top=15):
        if self.model is None:
            return []
        imp = self.model.feature_importances_
        order = np.argsort(-imp)[:top]
        return [(self.names[i], float(imp[i])) for i in order]


def locate(inc, compiled):
    devices, ifaces = rank_locations(inc, compiled["graph"], compiled["evidence"])
    return devices[:5], ifaces[:5]


def predict_one(ftype, inc, compiled):
    devices, ifaces = locate(inc, compiled) if ftype != "normal" else ([], [])
    return {"type": ftype, "layer": root_layer(ftype), "devices": devices, "ifaces": ifaces,
            "detected": ftype != "normal", "t_detect": None, "rule": "xgboost"}
