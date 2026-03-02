"""
State-aware visualization wrapper.
Wraps existing visualization_service with state-specific chart titles and annotations.
"""
from typing import List, Dict, Any, Optional
from app.models.state_models import StateConfig
from app.services.visualization_service import visualization_service


class StateVisualization:
    """Wraps visualization_service with state-specific annotations"""

    def generate(
        self,
        data: List[Dict[str, Any]],
        state: StateConfig,
        query: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Generate visualization with state-specific context"""
        if not data:
            return None

        try:
            viz = visualization_service.analyze_data(data)
        except Exception:
            return None

        if not viz or viz.get("type") == "empty":
            return None

        # Add state context to metadata
        viz["state_context"] = {
            "state_name": state.name,
            "state_code": state.code,
            "region": state.region,
        }

        # Update chart titles if present
        if "chart_config" in viz:
            chart_config = viz["chart_config"]
            if chart_config:
                # Update plotly config title
                if "plotly" in chart_config and chart_config["plotly"]:
                    plotly_cfg = chart_config["plotly"]
                    if isinstance(plotly_cfg, dict) and "layout" in plotly_cfg:
                        title = plotly_cfg["layout"].get("title", "")
                        if title and state.name not in str(title):
                            plotly_cfg["layout"]["title"] = f"{title} - {state.name}"

                # Update chartjs config title
                if "chartjs" in chart_config and chart_config["chartjs"]:
                    chartjs_cfg = chart_config["chartjs"]
                    if isinstance(chartjs_cfg, dict):
                        options = chartjs_cfg.get("options", {})
                        plugins = options.get("plugins", {})
                        title_cfg = plugins.get("title", {})
                        if isinstance(title_cfg, dict):
                            existing = title_cfg.get("text", "")
                            if existing and state.name not in str(existing):
                                title_cfg["text"] = f"{existing} - {state.name}"

        # Add state annotation to suggestions
        if "suggestions" in viz and isinstance(viz["suggestions"], list):
            viz["suggestions"] = [
                f"{s} (filtered for {state.name})" if isinstance(s, str) else s
                for s in viz["suggestions"]
            ]

        return viz


# Global instance
state_visualization = StateVisualization()
