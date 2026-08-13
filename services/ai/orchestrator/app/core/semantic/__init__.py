"""
Semantic Intelligence — working out what an unfamiliar dataset's fields MEAN, before computing
over them.

The problem this package exists for is not that HIVADOX computed anything wrong. It computes
correctly: `tabular_query_engine` runs real SQL over every matching row and prints exactly what
Postgres returned. The problem is that a correct number over a misunderstood field is a wrong
answer, and nothing upstream of the SQL had any way to understand a field.

What stood in for understanding was `dataset_profile.infer_metric_kind` — five branches over
min/max/integrality — plus `metric_catalog`, a table of name patterns. Both are useful and both
are now demoted to EVIDENCE (`evidence.py`) rather than verdicts, because both fail on the same
class of case, and the case is common:

    Days with Appointments — named for a count, observed 0.0357–0.7857.

The ladder calls it a proportion. The catalogue has no entry. Both outputs are defensible and both
are wrong: every one of its 22 distinct values is an exact multiple of 1/28, so it is the count the
name promised, divided by a four-week reporting window. Recovering that needs a hypothesis and a
test — which is what a reasoner does and what a lookup table cannot.

    interpretation.py  the belief: readings, alternatives, evidence for and against, contradictions,
                       status, provenance — plus the referee that checks any reading against the
                       distribution it claims to describe
    evidence.py        deterministic evidence: distribution, name structure, outside documentation
    probes.py          six bounded investigation tools the reasoner may call
    reasoner.py        the OBSERVE→…→RECONCILE loop and the general-purpose reasoning prompt
    memory.py          in-process cache + `dataset_semantic_interpretations`
    validation.py      plan critique before the query, result critique after it
    service.py         `understand(...)` — the only entry point callers outside this package need

Two invariants hold everywhere:

  RAW IS NEVER MUTATED. Interpretation decides what a number means and has no authority over what
  it is. 0.79 stays 0.79 and gains a display form beside it.

  THE DATA IS THE REFEREE. `SemanticInterpretation.settled()` runs after every model call; a reading
  the numbers refute cannot be returned as resolved, whatever confidence the model attached to it.
"""

from app.core.semantic.interpretation import (  # noqa: F401
    Coherence,
    Contradiction,
    EvidenceItem,
    ObservedShape,
    Provenance,
    Reading,
    SemanticInterpretation,
    Status,
)
from app.core.semantic.service import understand, understand_named  # noqa: F401
from app.core.semantic.validation import annotate, critique_plan, critique_result  # noqa: F401
