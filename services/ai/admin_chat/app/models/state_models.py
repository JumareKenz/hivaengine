"""
State configuration models for HIVA Admin Analytics.
Pydantic models loaded from config/states.yaml.
"""
from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class StateHealthContext(BaseModel):
    """Health context information for a state"""
    hospitals: List[str] = Field(default_factory=list)
    health_context: str = ""
    region: str = ""
    capital: str = ""


class StateConfig(BaseModel):
    """Configuration for a single Nigerian state"""
    name: str
    code: str
    region: str
    capital: str
    db_filter: str
    hospitals: List[str] = Field(default_factory=list)
    health_context: str = ""

    def get_health_context(self) -> StateHealthContext:
        return StateHealthContext(
            hospitals=self.hospitals,
            health_context=self.health_context,
            region=self.region,
            capital=self.capital,
        )


class StateRegistry(BaseModel):
    """Registry of all configured states"""
    states: Dict[str, StateConfig] = Field(default_factory=dict)

    def get_state(self, code: str) -> Optional[StateConfig]:
        return self.states.get(code.lower())

    def list_codes(self) -> List[str]:
        return list(self.states.keys())

    def list_states(self) -> List[Dict[str, str]]:
        return [
            {"code": s.code, "name": s.name, "region": s.region, "capital": s.capital}
            for s in self.states.values()
        ]
