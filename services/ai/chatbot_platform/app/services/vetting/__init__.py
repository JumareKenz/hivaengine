"""
AI Vetting Service for Claims Processing.

This module provides AI-assisted claims vetting functionality,
including rule-based checks and LLM-powered recommendations.
"""

from .engine import VettingEngine

__all__ = ["VettingEngine"]
