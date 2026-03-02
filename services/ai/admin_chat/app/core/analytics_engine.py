"""
Pure Python analytics engine - anomaly detection and trend analysis.
No numpy dependency: uses z-score/IQR for anomalies, least-squares for trends.
"""
import math
from typing import List, Dict, Any, Optional
from app.models.query_models import Anomaly, Trend, AnalyticsResult


class AnalyticsEngine:
    """Pure Python statistical analytics on query results"""

    def analyze(self, data: List[Dict[str, Any]]) -> AnalyticsResult:
        """Run anomaly detection and trend analysis on query results"""
        if not data or len(data) < 2:
            return AnalyticsResult()

        anomalies = []
        trends = []
        summary_stats = {}

        # Find numeric columns
        numeric_cols = self._find_numeric_columns(data)

        for col in numeric_cols:
            values = [self._to_float(row.get(col)) for row in data]
            values = [v for v in values if v is not None]
            if not values:
                continue

            # Summary statistics
            stats = self._compute_stats(values)
            summary_stats[col] = stats

            # Anomaly detection (need at least 3 values)
            if len(values) >= 3:
                col_anomalies = self._detect_anomalies(col, values, data)
                anomalies.extend(col_anomalies)

            # Trend analysis (need at least 3 ordered values)
            if len(values) >= 3:
                trend = self._detect_trend(col, values)
                if trend:
                    trends.append(trend)

        return AnalyticsResult(
            anomalies=anomalies,
            trends=trends,
            summary_stats=summary_stats,
        )

    def _find_numeric_columns(self, data: List[Dict[str, Any]]) -> List[str]:
        """Identify columns with numeric values"""
        if not data:
            return []
        cols = []
        for key in data[0].keys():
            # Check first few rows
            numeric_count = 0
            for row in data[:5]:
                val = row.get(key)
                if self._to_float(val) is not None:
                    numeric_count += 1
            if numeric_count > len(data[:5]) / 2:
                cols.append(key)
        return cols

    def _to_float(self, val: Any) -> Optional[float]:
        """Safely convert value to float"""
        if val is None:
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    def _compute_stats(self, values: List[float]) -> Dict[str, Any]:
        """Compute basic statistics"""
        n = len(values)
        if n == 0:
            return {}
        mean = sum(values) / n
        sorted_vals = sorted(values)
        median = sorted_vals[n // 2] if n % 2 == 1 else (sorted_vals[n // 2 - 1] + sorted_vals[n // 2]) / 2
        variance = sum((x - mean) ** 2 for x in values) / n if n > 0 else 0
        std = math.sqrt(variance)
        return {
            "count": n,
            "mean": round(mean, 2),
            "median": round(median, 2),
            "std": round(std, 2),
            "min": round(min(values), 2),
            "max": round(max(values), 2),
        }

    def _detect_anomalies(
        self, col: str, values: List[float], data: List[Dict[str, Any]]
    ) -> List[Anomaly]:
        """Detect anomalies using IQR method"""
        anomalies = []
        sorted_vals = sorted(values)
        n = len(sorted_vals)
        q1 = sorted_vals[n // 4]
        q3 = sorted_vals[3 * n // 4]
        iqr = q3 - q1

        if iqr == 0:
            return anomalies

        lower = q1 - 1.5 * iqr
        upper = q3 + 1.5 * iqr

        mean = sum(values) / n
        std = math.sqrt(sum((x - mean) ** 2 for x in values) / n) if n > 0 else 0

        for i, row in enumerate(data):
            val = self._to_float(row.get(col))
            if val is None:
                continue
            if val < lower or val > upper:
                z = (val - mean) / std if std > 0 else 0
                direction = "unusually high" if val > upper else "unusually low"
                anomalies.append(Anomaly(
                    column=col,
                    value=val,
                    z_score=round(z, 2),
                    description=f"{col} value {val} is {direction} (IQR bounds: {round(lower, 2)} - {round(upper, 2)})",
                ))

        return anomalies

    def _detect_trend(self, col: str, values: List[float]) -> Optional[Trend]:
        """Detect trend using least-squares linear regression"""
        n = len(values)
        if n < 3:
            return None

        # x = 0, 1, 2, ...
        x_vals = list(range(n))
        x_mean = sum(x_vals) / n
        y_mean = sum(values) / n

        # Least squares
        numerator = sum((x - x_mean) * (y - y_mean) for x, y in zip(x_vals, values))
        denominator = sum((x - x_mean) ** 2 for x in x_vals)

        if denominator == 0:
            return None

        slope = numerator / denominator

        # R-squared
        ss_res = sum((y - (slope * x + (y_mean - slope * x_mean))) ** 2 for x, y in zip(x_vals, values))
        ss_tot = sum((y - y_mean) ** 2 for y in values)
        r_squared = 1 - (ss_res / ss_tot) if ss_tot > 0 else 0

        # Only report trends with reasonable fit
        if abs(r_squared) < 0.3:
            return None

        if abs(slope) < 0.001 * abs(y_mean) if y_mean != 0 else abs(slope) < 0.001:
            direction = "stable"
        elif slope > 0:
            direction = "increasing"
        else:
            direction = "decreasing"

        return Trend(
            column=col,
            direction=direction,
            slope=round(slope, 4),
            r_squared=round(r_squared, 4),
            description=f"{col} shows {direction} trend (slope: {round(slope, 4)}, R²: {round(r_squared, 4)})",
        )


# Global instance
analytics_engine = AnalyticsEngine()
