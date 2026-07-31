"""HIVA Unified Healthcare Ontology — protocol layer (Phase 3 proposal, scoped increment). See
docs/platform/PHASE3-DATA-FABRIC.md.

No ontology capability is registered by this package: `ProviderResolver` ships only a
`NullProviderResolver` default. This package exists to be the stable target a real
cross-system provider-identity backend plugs into later — see the module docstring in
resolver.py for exactly why no real implementation ships yet even though a real provider
identifier (`provider_id`) exists in this codebase."""

__version__ = "0.1.0"
