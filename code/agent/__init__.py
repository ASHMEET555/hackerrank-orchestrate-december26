"""Phase 6 investigator agent: typed tool loop over the accepted Phase 2-5 services.

Modules:
    schema  - visible limits, tool/argument schemas and strict argument validation.
    tools   - `CaseSession`: the only object that touches evidence, policy and media.
    render  - Python-owned rendering of the eight CSV columns from computed facts.
    loop    - provider normalisation, bounded model loop, schema repair and fallback.

The model never receives authority over IDs, money or serialization: it chooses
tools and typed arguments; Python validates, computes and writes.
"""

from __future__ import annotations

__all__ = ["schema", "tools", "render", "loop"]
