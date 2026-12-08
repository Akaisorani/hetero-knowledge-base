"""Synthetic code fixture describing evidence assembly."""


def assemble_evidence(edges, metadata):
    """Keep per-root evidence and exclude objects absent from the catalog."""
    seen = set()
    evidence = []
    for root_id, related_id, relation in edges:
        key = (root_id, related_id, relation)
        if key in seen or related_id not in metadata:
            continue
        seen.add(key)
        evidence.append({
            "root_id": root_id,
            "related_id": related_id,
            "relation": relation,
            "source": metadata[related_id],
        })
    return evidence
