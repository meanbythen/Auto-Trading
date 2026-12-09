"""
ML 模型集成：因子重要性排序 / 弱因子筛选 / 信号生成。

路线图 3.2.1 完整落地：sklearn（LassoCV / MLP / StandardScaler）+ lightgbm（LGBMRegressor/LGBMClassifier）+ statsmodels（因子中性化辅助）。

依赖边界（importlinter 契约不禁止这些库）：
- 本目录 → 可以 import sklearn / lightgbm / statsmodels / numpy / pandas
- 不反过来依赖 src.scheduler / src.ui / src.trader / src.risk / src.research
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd


def _align_dropna(
    features: pd.DataFrame,
    labels: pd.Series,
) -> tuple[pd.DataFrame, pd.Series]:
    """features / labels 对齐后同时 drop NaN（rolling 窗口前几根）。"""
    common_idx = features.index.intersection(labels.index)
    X = features.reindex(common_idx).astype(float)
    y = labels.reindex(common_idx).astype(float)
    mask = X.notna().all(axis=1) & y.notna() & np.isfinite(X).all(axis=1) & np.isfinite(y)
    return X[mask], y[mask]


# ── 模型封装（轻量 dataclass，不继承 sklearn 原生类） ────────────────────────

@dataclass
class ModelTrainResult:
    """模型训练结果 + 元信息。"""

    model: Any                       # sklearn / lightgbm 原生模型
    feature_names: list[str]
    train_r2: float | None = None
    valid_r2: float | None = None
    train_mse: float | None = None
    valid_mse: float | None = None
    feature_importance: pd.Series | None = None  # 按重要性降序
    metadata: dict[str, Any] = field(default_factory=dict)


# ── MLStrategySignal 主类 ─────────────────────────────────────────────────────

class MLStrategySignal:
    """路线图 3.2.1 的核心：因子集 → 模型 → 信号序列。

    用法::

        ml = MLStrategySignal()
        # 1. 用 factor 包的 Alpha101/158 + eval_factor_expr 跑出 features 矩阵
        # 2. 用 forward_return(close, horizon) 当 labels
        result = ml.train_lightgbm(features, labels, valid_ratio=0.2)
        signals = ml.predict_signals(result, features_new)   # -1 / 0 / 1
        importance = ml.feature_importance(result)            # 因子重要性排序
    """

    def __init__(self, random_state: int = 42) -> None:
        self.random_state = int(random_state)

    # ── 训练 ─────────────────────────────────────────────────────────────────

    def train_lasso(
        self,
        features: pd.DataFrame,
        labels: pd.Series,
        *,
        cv_folds: int = 5,
        alphas: np.ndarray | None = None,
    ) -> ModelTrainResult:
        """LassoCV 线性因子重要性。稀疏约束把弱因子系数压到 0。

        返回 ModelTrainResult，feature_importance = |coef| 降序。
        """
        from sklearn.linear_model import LassoCV
        from sklearn.preprocessing import StandardScaler

        features, labels = _align_dropna(features, labels)
        if len(features) < 50:
            raise ValueError(f"有效样本太少: {len(features)} < 50")

        scaler = StandardScaler()
        X = scaler.fit_transform(features.to_numpy(dtype=float))
        y = labels.to_numpy(dtype=float)

        if alphas is None:
            alphas = np.logspace(-4, 1, 50)

        model = LassoCV(alphas=alphas, cv=cv_folds, random_state=self.random_state, max_iter=5000)
        model.fit(X, y)

        coef = np.abs(model.coef_)
        importance = pd.Series(coef, index=features.columns).sort_values(ascending=False)

        y_hat = model.predict(X)
        r2 = float(model.score(X, y))
        mse = float(np.mean((y - y_hat) ** 2))

        return ModelTrainResult(
            model=model,
            feature_names=list(features.columns),
            train_r2=r2,
            train_mse=mse,
            feature_importance=importance,
            metadata={"alpha_best": float(model.alpha_), "scaler": scaler},
        )

    def train_lightgbm(
        self,
        features: pd.DataFrame,
        labels: pd.Series,
        *,
        valid_ratio: float = 0.2,
        n_estimators: int = 500,
        learning_rate: float = 0.05,
        max_depth: int = 6,
        classification: bool = False,
    ) -> ModelTrainResult:
        """LightGBM 非线性因子重要性。树模型天然捕获非线性交互。

        classification=True 时用 LGBMClassifier（labels ∈ {-1, 0, 1}）；否则 LGBMRegressor。
        训练中自动 early stopping（valid set 上连续 30 轮指标不提升就停）。
        """
        import lightgbm as lgb

        from sklearn.model_selection import train_test_split

        features, labels = _align_dropna(features, labels)
        if len(features) < 50:
            raise ValueError(f"有效样本太少: {len(features)} < 50")

        X = features.to_numpy(dtype=float)
        y = labels.to_numpy(dtype=float)

        X_tr, X_va, y_tr, y_va = train_test_split(
            X, y, test_size=valid_ratio, shuffle=False,  # 时序不打乱
        )

        params = {
            "n_estimators": n_estimators,
            "learning_rate": learning_rate,
            "max_depth": max_depth,
            "random_state": self.random_state,
            "verbose": -1,
            "n_jobs": 1,
        }

        if classification:
            model = lgb.LGBMClassifier(**params, objective="multiclass")
        else:
            model = lgb.LGBMRegressor(**params, objective="regression")

        model.fit(
            X_tr, y_tr,
            eval_set=[(X_va, y_va)],
            callbacks=[lgb.early_stopping(30, verbose=False)],
        )

        importance = pd.Series(
            model.feature_importances_,
            index=features.columns,
        ).sort_values(ascending=False)

        result = ModelTrainResult(
            model=model,
            feature_names=list(features.columns),
            train_r2=float(model.score(X_tr, y_tr)),
            valid_r2=float(model.score(X_va, y_va)),
            train_mse=float(np.mean((y_tr - model.predict(X_tr)) ** 2)),
            valid_mse=float(np.mean((y_va - model.predict(X_va)) ** 2)),
            feature_importance=importance,
            metadata={"classification": classification},
        )
        return result

    def train_mlp(
        self,
        features: pd.DataFrame,
        labels: pd.Series,
        *,
        hidden_layers: list[int] | None = None,
        max_iter: int = 500,
        classification: bool = False,
    ) -> ModelTrainResult:
        """MLP（多层感知机）筛选弱因子。

        MLP 的 hidden layer 1 权重矩阵的列 L2 norm 可以用作因子重要性指标。
        用 StandardScaler + 时序不打乱 train_test_split。
        """
        from sklearn.model_selection import train_test_split
        from sklearn.neural_network import MLPClassifier, MLPRegressor
        from sklearn.preprocessing import StandardScaler

        features, labels = _align_dropna(features, labels)
        if len(features) < 50:
            raise ValueError(f"有效样本太少: {len(features)} < 50")

        if hidden_layers is None:
            hidden_layers = [64, 32]

        scaler = StandardScaler()
        X = scaler.fit_transform(features.to_numpy(dtype=float))
        y = labels.to_numpy(dtype=float)

        X_tr, X_va, y_tr, y_va = train_test_split(
            X, y, test_size=0.2, shuffle=False,
        )

        if classification:
            model = MLPClassifier(
                hidden_layer_sizes=tuple(hidden_layers),
                max_iter=max_iter,
                random_state=self.random_state,
                early_stopping=True,
                n_iter_no_change=20,
            )
        else:
            model = MLPRegressor(
                hidden_layer_sizes=tuple(hidden_layers),
                max_iter=max_iter,
                random_state=self.random_state,
                early_stopping=True,
                n_iter_no_change=20,
            )

        model.fit(X_tr, y_tr)

        # 第 1 层权重的列 L2 norm 作为因子重要性
        first_layer_weights = model.coefs_[0]  # shape: (n_features, hidden_layers[0])
        norm = np.linalg.norm(first_layer_weights, axis=1)
        importance = pd.Series(norm, index=features.columns).sort_values(ascending=False)

        result = ModelTrainResult(
            model=model,
            feature_names=list(features.columns),
            train_r2=float(model.score(X_tr, y_tr)),
            valid_r2=float(model.score(X_va, y_va)),
            feature_importance=importance,
            metadata={"scaler": scaler, "hidden_layers": hidden_layers},
        )
        return result

    # ── 统一入口 ──────────────────────────────────────────────────────────────

    def train(
        self,
        features: pd.DataFrame,
        labels: pd.Series,
        *,
        model_type: str = "lightgbm",
        **kwargs: Any,
    ) -> ModelTrainResult:
        """统一训练入口：model_type ∈ {"lasso", "lightgbm", "mlp"}。"""
        if model_type == "lasso":
            return self.train_lasso(features, labels, **kwargs)
        if model_type == "lightgbm":
            return self.train_lightgbm(features, labels, **kwargs)
        if model_type == "mlp":
            return self.train_mlp(features, labels, **kwargs)
        raise ValueError(f"unknown model_type: {model_type!r}")

    # ── 预测信号 ──────────────────────────────────────────────────────────────

    def predict_signals(
        self,
        result: ModelTrainResult,
        new_features: pd.DataFrame,
        *,
        long_threshold: float = 0.3,
        short_threshold: float = -0.3,
    ) -> pd.Series:
        """把模型的回归预测值转换成离散信号：-1 (空) / 0 (空仓) / +1 (多)。

        - 回归模型：直接用预测值和阈值比较
        - 分类模型：argmax({-1, 0, 1})
        """
        model = result.model
        # Lasso 训练时用了 StandardScaler，推理也要用
        scaler = result.metadata.get("scaler")
        X = new_features.to_numpy(dtype=float)
        if scaler is not None:
            X = scaler.transform(X)

        if result.metadata.get("classification"):
            pred_classes = model.predict(X)
            return pd.Series(pred_classes.astype(int), index=new_features.index)

        pred = model.predict(X)
        signals = np.where(pred >= long_threshold, 1,
                  np.where(pred <= short_threshold, -1, 0))
        return pd.Series(signals.astype(int), index=new_features.index)

    # ── 重要性 ────────────────────────────────────────────────────────────────

    def feature_importance(self, result: ModelTrainResult, top_k: int | None = None) -> pd.Series:
        """返回 feature importance（已降序）。top_k=None 返回全部。"""
        imp = result.feature_importance
        if imp is None:
            return pd.Series(dtype=float)
        if top_k is not None:
            return imp.head(top_k)
        return imp.copy()


# 训练集 R² 低于此值时，importance 权重近似噪声（见 60.23.x 诊断 train_r2≈0.003）
MIN_USABLE_TRAIN_R2 = 0.02


def ml_weights_trusted(
    train_r2: float | None,
    valid_r2: float | None = None,
    *,
    min_train_r2: float = MIN_USABLE_TRAIN_R2,
) -> tuple[bool, str]:
    """判断 LightGBM/Lasso importance 是否可信。

    返回 (可用, 白话原因)。不可用时应强制等权。
    """
    if train_r2 is None or (isinstance(train_r2, float) and not np.isfinite(train_r2)):
        return False, "没有 train_r2，不能用模型权重"
    if float(train_r2) + 1e-12 < float(min_train_r2):
        return (
            False,
            f"train_r2={float(train_r2):.4f} < {float(min_train_r2):.2f}，模型几乎没学到结构，权重不可信，已改用等权",
        )
    if valid_r2 is not None and np.isfinite(valid_r2) and float(valid_r2) < 0:
        return (
            False,
            f"valid_r2={float(valid_r2):.4f} 为负，样本外更差，已改用等权",
        )
    return True, f"train_r2={float(train_r2):.4f}，可用模型权重（仍建议与等权对照）"


__all__ = [
    "MLStrategySignal",
    "ModelTrainResult",
    "MIN_USABLE_TRAIN_R2",
    "ml_weights_trusted",
]
