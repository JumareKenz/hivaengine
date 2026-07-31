"""HIVA Clinical Documentation Intelligence — protocol layer (Phase 2B). See
docs/platform/PHASE2.md §5.

No CDI capability is registered by this package: every protocol here (`TerminologyProvider`,
`ClinicalNlpEngine`, `ClinicalRulePack`, `GrouperService`) ships only a `Null*`/no-op default.
This package exists to be the stable target a real backend plugs into later, not to pretend one
exists today."""

__version__ = "0.1.0"
