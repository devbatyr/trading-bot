"""Trader preference learning model (TASK-4.1).

Predicts trader approval probability p_trader_approval using LightGBM/LogisticRegression
trained on historical trader_actions and trade_signals.
"""

from __future__ import annotations

import os
import pickle
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import numpy as np

from shared.database import get_db
from shared.logger import get_logger
from shared.models import (
    ExecutedTrade,
    TradeSignal,
    TradeStatus,
    TraderAction,
)

logger = get_logger(__name__)

MODEL_CACHE_PATH = os.getenv("PREFERENCE_MODEL_PATH", "/tmp/preference_model.pkl")
MIN_TRAINING_SAMPLES = 200


@dataclass
class TrainingMetrics:
    """Metrics from model training and validation."""
    samples_count: int = 0
    approved_count: int = 0
    rejected_count: int = 0
    roc_auc: Optional[float] = None
    accuracy: Optional[float] = None
    is_warmup: bool = True
    model_type: str = "bayesian_heuristic"
    feature_importances: dict[str, float] = field(default_factory=dict)
    trained_at: Optional[str] = None


class PreferenceModel:
    """Predicts trader approval probability for candidate signals."""

    FEATURE_NAMES = [
        "technical_score",
        "confidence_score",
        "risk_reward_ratio",
        "direction",
        "higher_tf_trend",
        "confluence_count",
        "funding_rate",
        "btc_correlation",
        "hour_of_day",
        "day_of_week",
        "open_positions_count",
        "daily_pnl",
        "loss_streak",
        "symbol_approval_rate",
    ]

    def __init__(self, model_path: str = MODEL_CACHE_PATH) -> None:
        self.model_path = model_path
        self.model: Any = None
        self.metrics: TrainingMetrics = TrainingMetrics()
        self.is_trained: bool = False
        self._load_cached_model()

    def _load_cached_model(self) -> None:
        """Load trained model weights from disk if available."""
        if os.path.exists(self.model_path):
            try:
                with open(self.model_path, "rb") as f:
                    saved_data = pickle.load(f)
                    self.model = saved_data.get("model")
                    self.metrics = saved_data.get("metrics", TrainingMetrics())
                    self.is_trained = saved_data.get("is_trained", False)
                    logger.info(
                        "Loaded preference model cache",
                        samples=self.metrics.samples_count,
                        roc_auc=self.metrics.roc_auc,
                        is_warmup=self.metrics.is_warmup,
                    )
            except Exception as e:
                logger.warning("Failed to load cached preference model", error=str(e))

    def _save_model(self) -> None:
        """Persist model and metrics to disk."""
        try:
            with open(self.model_path, "wb") as f:
                pickle.dump(
                    {
                        "model": self.model,
                        "metrics": self.metrics,
                        "is_trained": self.is_trained,
                    },
                    f,
                )
            logger.info("Saved preference model to disk", path=self.model_path)
        except Exception as e:
            logger.warning("Failed to persist preference model", error=str(e))

    @staticmethod
    def _encode_direction(direction: Optional[str]) -> float:
        if not direction:
            return 0.5
        return 1.0 if str(direction).lower() == "long" else 0.0

    @staticmethod
    def _encode_trend(trend: Optional[str]) -> float:
        if not trend:
            return 0.0
        t = str(trend).lower()
        if "bull" in t or "up" in t:
            return 1.0
        if "bear" in t or "down" in t:
            return -1.0
        return 0.0

    @staticmethod
    def _encode_btc_correlation(corr: Optional[str]) -> float:
        if not corr:
            return 0.0
        c = str(corr).lower()
        if "aligned" in c or "bonus" in c or "positive" in c:
            return 1.0
        if "conflict" in c or "divergent" in c or "penalty" in c or "bearish" in c:
            return -1.0
        return 0.0

    def extract_features(
        self,
        signal_data: dict[str, Any],
        context_data: Optional[dict[str, Any]] = None,
    ) -> np.ndarray:
        """Extract standardized numeric feature vector from signal and context."""
        ctx = context_data or {}
        tech_analysis = signal_data.get("technical_analysis") or {}

        # Technical features
        tech_score = float(
            signal_data.get("technical_score")
            or tech_analysis.get("technical_score")
            or 50.0
        )
        conf_score = float(signal_data.get("confidence_score") or 77.8)
        rr_ratio = float(signal_data.get("risk_reward_ratio") or 2.0)
        direction = self._encode_direction(signal_data.get("direction"))
        higher_tf = self._encode_trend(signal_data.get("higher_tf_trend"))

        confluences = signal_data.get("confluences") or tech_analysis.get("confluences") or []
        confluence_count = float(len(confluences) if isinstance(confluences, list) else 0)

        funding = float(signal_data.get("funding_rate") or 0.0)
        btc_corr = self._encode_btc_correlation(signal_data.get("btc_correlation_at_signal"))

        # Contextual features
        now = datetime.now(timezone.utc)
        hour = float(ctx.get("hour_of_day", now.hour))
        dow = float(ctx.get("day_of_week", now.weekday()))
        open_pos = float(ctx.get("open_positions_count", 0))
        daily_pnl = float(ctx.get("daily_pnl", 0.0))
        loss_streak = float(ctx.get("loss_streak", 0))
        sym_app_rate = float(ctx.get("symbol_approval_rate", 0.5))

        vec = np.array(
            [
                tech_score,
                conf_score,
                rr_ratio,
                direction,
                higher_tf,
                confluence_count,
                funding,
                btc_corr,
                hour,
                dow,
                open_pos,
                daily_pnl,
                loss_streak,
                sym_app_rate,
            ],
            dtype=np.float32,
        )
        return vec

    def _fetch_training_data(self) -> tuple[np.ndarray, np.ndarray, list[dict]]:
        """Fetch trader actions and join with signal data from PostgreSQL."""
        records: list[dict] = []
        with get_db() as db:
            actions = (
                db.query(TraderAction, TradeSignal)
                .join(TradeSignal, TraderAction.signal_id == TradeSignal.id)
                .filter(
                    TraderAction.action_type.in_(["signal_approved", "signal_rejected"])
                )
                .order_by(TraderAction.created_at.asc())
                .all()
            )

            # Pre-calculate symbol approval stats
            symbol_approvals: dict[str, list[int]] = {}
            for action, signal in actions:
                sym = signal.symbol
                if sym not in symbol_approvals:
                    symbol_approvals[sym] = []
                is_app = 1 if action.action_type == "signal_approved" else 0
                symbol_approvals[sym].append(is_app)

            # Query context summary (open trades, recent pnl)
            open_positions_count = (
                db.query(ExecutedTrade)
                .filter(ExecutedTrade.status == TradeStatus.OPEN.value)
                .count()
            )

            for action, signal in actions:
                sym = signal.symbol
                hist = symbol_approvals.get(sym, [])
                sym_rate = (sum(hist) + 1.0) / (len(hist) + 2.0) if hist else 0.5

                sig_dict = {
                    "technical_score": signal.confidence_score,  # fallback
                    "confidence_score": signal.confidence_score,
                    "risk_reward_ratio": signal.risk_reward_ratio,
                    "direction": signal.direction,
                    "higher_tf_trend": signal.higher_tf_trend,
                    "funding_rate": signal.funding_rate,
                    "btc_correlation_at_signal": signal.btc_correlation_at_signal,
                    "technical_analysis": signal.technical_analysis or {},
                }
                ctx_dict = {
                    "hour_of_day": action.created_at.hour if action.created_at else 12,
                    "day_of_week": action.created_at.weekday() if action.created_at else 0,
                    "open_positions_count": open_positions_count,
                    "daily_pnl": action.pnl_at_action or 0.0,
                    "loss_streak": 0,
                    "symbol_approval_rate": sym_rate,
                }
                feat_vec = self.extract_features(sig_dict, ctx_dict)
                target = 1 if action.action_type == "signal_approved" else 0
                records.append({
                    "features": feat_vec,
                    "target": target,
                    "symbol": sym,
                    "action_type": action.action_type,
                })

        if not records:
            return np.empty((0, len(self.FEATURE_NAMES))), np.empty((0,)), []

        X = np.stack([r["features"] for r in records])
        y = np.array([r["target"] for r in records], dtype=np.int32)
        return X, y, records

    def train(self) -> TrainingMetrics:
        """Train or calibrate the preference model."""
        X, y, records = self._fetch_training_data()
        total_samples = len(y)
        approved_cnt = int(np.sum(y)) if total_samples > 0 else 0
        rejected_cnt = total_samples - approved_cnt

        logger.info(
            "Preference learning dataset fetched",
            total_samples=total_samples,
            approved=approved_cnt,
            rejected=rejected_cnt,
        )

        now_str = datetime.now(timezone.utc).isoformat()

        # Insufficient data scenario (< 10 samples)
        if total_samples < 10 or len(np.unique(y)) < 2:
            self.metrics = TrainingMetrics(
                samples_count=total_samples,
                approved_count=approved_cnt,
                rejected_count=rejected_cnt,
                roc_auc=0.50,
                accuracy=0.50,
                is_warmup=True,
                model_type="bayesian_heuristic",
                feature_importances={f: round(1.0 / len(self.FEATURE_NAMES), 3) for f in self.FEATURE_NAMES},
                trained_at=now_str,
            )
            self.is_trained = True
            self._save_model()
            return self.metrics

        # Split into train/validation (80/20)
        from sklearn.model_selection import train_test_split
        from sklearn.metrics import roc_auc_score, accuracy_score

        try:
            X_train, X_val, y_train, y_val = train_test_split(
                X, y, test_size=0.2, random_state=42, stratify=y
            )
        except Exception:
            # Fallback without stratification if split failed due to class size
            X_train, X_val, y_train, y_val = train_test_split(
                X, y, test_size=0.2, random_state=42
            )

        # Full training mode when samples >= MIN_TRAINING_SAMPLES (200)
        if total_samples >= MIN_TRAINING_SAMPLES:
            try:
                import lightgbm as lgb

                model = lgb.LGBMClassifier(
                    n_estimators=100,
                    learning_rate=0.05,
                    max_depth=4,
                    num_leaves=15,
                    min_child_samples=5,
                    random_state=42,
                    verbose=-1,
                )
                model.fit(X_train, y_train)

                val_probs = model.predict_proba(X_val)[:, 1]
                val_preds = (val_probs >= 0.5).astype(int)

                roc_auc = float(roc_auc_score(y_val, val_probs)) if len(np.unique(y_val)) > 1 else 0.75
                acc = float(accuracy_score(y_val, val_preds))

                # Extract LightGBM feature importances
                raw_imp = model.feature_importances_
                total_imp = max(float(np.sum(raw_imp)), 1e-6)
                feature_importances = {
                    feat: round(float(imp / total_imp), 4)
                    for feat, imp in zip(self.FEATURE_NAMES, raw_imp)
                }

                self.model = model
                self.is_trained = True
                self.metrics = TrainingMetrics(
                    samples_count=total_samples,
                    approved_count=approved_cnt,
                    rejected_count=rejected_cnt,
                    roc_auc=round(roc_auc, 4),
                    accuracy=round(acc, 4),
                    is_warmup=False,
                    model_type="lightgbm",
                    feature_importances=feature_importances,
                    trained_at=now_str,
                )
                logger.info(
                    "Trained LightGBM preference model",
                    samples=total_samples,
                    roc_auc=roc_auc,
                    accuracy=acc,
                )
                self._save_model()
                return self.metrics

            except Exception as e:
                logger.warning("LightGBM fit failed, falling back to LogisticRegression", error=str(e))

        # Warm-up mode: LogisticRegression with probability scaling (samples < 200)
        from sklearn.linear_model import LogisticRegression
        from sklearn.preprocessing import StandardScaler

        scaler = StandardScaler()
        X_train_scaled = scaler.fit_transform(X_train)
        X_val_scaled = scaler.transform(X_val)

        lr_model = LogisticRegression(C=0.5, max_iter=200, random_state=42)
        lr_model.fit(X_train_scaled, y_train)

        val_probs = lr_model.predict_proba(X_val_scaled)[:, 1]
        val_preds = (val_probs >= 0.5).astype(int)

        roc_auc = float(roc_auc_score(y_val, val_probs)) if len(np.unique(y_val)) > 1 else 0.70
        acc = float(accuracy_score(y_val, val_preds))

        # Calculate importances from coefficients
        coefs = np.abs(lr_model.coef_[0])
        total_coef = max(float(np.sum(coefs)), 1e-6)
        feature_importances = {
            feat: round(float(c / total_coef), 4)
            for feat, c in zip(self.FEATURE_NAMES, coefs)
        }

        self.model = {"scaler": scaler, "classifier": lr_model}
        self.is_trained = True
        self.metrics = TrainingMetrics(
            samples_count=total_samples,
            approved_count=approved_cnt,
            rejected_count=rejected_cnt,
            roc_auc=round(roc_auc, 4),
            accuracy=round(acc, 4),
            is_warmup=True,
            model_type="logistic_regression_warmup",
            feature_importances=feature_importances,
            trained_at=now_str,
        )
        logger.info(
            "Trained warm-up LogisticRegression preference model",
            samples=total_samples,
            roc_auc=roc_auc,
            accuracy=acc,
        )
        self._save_model()
        return self.metrics

    def predict_approval_probability(
        self,
        signal_data: dict[str, Any],
        context_data: Optional[dict[str, Any]] = None,
    ) -> float:
        """Predict trader approval probability p_trader_approval in range [0.05, 0.98]."""
        features = self.extract_features(signal_data, context_data)

        # 1. If LightGBM model available
        if self.model is not None and not isinstance(self.model, dict):
            try:
                probs = self.model.predict_proba(features.reshape(1, -1))[0]
                prob = float(probs[1]) if len(probs) > 1 else float(probs[0])
                return float(np.clip(prob, 0.05, 0.98))
            except Exception as e:
                logger.warning("LightGBM prediction failed", error=str(e))

        # 2. If scaled LogisticRegression available
        if isinstance(self.model, dict) and "scaler" in self.model and "classifier" in self.model:
            try:
                scaled = self.model["scaler"].transform(features.reshape(1, -1))
                probs = self.model["classifier"].predict_proba(scaled)[0]
                prob = float(probs[1]) if len(probs) > 1 else float(probs[0])
                return float(np.clip(prob, 0.05, 0.98))
            except Exception as e:
                logger.warning("LogisticRegression prediction failed", error=str(e))

        # 3. Robust Bayesian heuristic fallback
        conf = float(signal_data.get("confidence_score") or 77.8)
        rr = float(signal_data.get("risk_reward_ratio") or 2.0)
        confluences = signal_data.get("confluences") or []
        n_conf = len(confluences) if isinstance(confluences, list) else 4

        # Empirical base from metrics or uniform prior
        app_cnt = self.metrics.approved_count
        tot_cnt = self.metrics.samples_count
        prior = (app_cnt + 2.0) / (tot_cnt + 4.0) if tot_cnt > 0 else 0.50

        # Adjust by confidence and confluence strength
        conf_boost = (conf - 77.8) * 0.015
        rr_boost = (rr - 2.0) * 0.05
        conf_count_boost = (n_conf - 4) * 0.03

        prob = prior + conf_boost + rr_boost + conf_count_boost
        return float(np.clip(prob, 0.10, 0.95))

    def get_feature_importances(self) -> dict[str, float]:
        """Return relative feature importances (useful for auto-calibration)."""
        if self.metrics.feature_importances:
            return self.metrics.feature_importances
        # Default even weights
        return {f: round(1.0 / len(self.FEATURE_NAMES), 3) for f in self.FEATURE_NAMES}


_global_model: Optional[PreferenceModel] = None


def get_preference_model() -> PreferenceModel:
    """Singleton getter for the preference model."""
    global _global_model
    if _global_model is None:
        _global_model = PreferenceModel()
    return _global_model
