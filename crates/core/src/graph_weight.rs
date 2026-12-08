//! Retrieval strength is separate from confidence that a relationship exists.

pub(crate) fn strength(relation: &str, confidence: f64) -> f64 {
    if !confidence.is_finite() {
        return 0.0;
    }
    let prior = match relation {
        "CITES" | "SUPPORTED_BY" | "DERIVED_FROM" | "REPLIES_TO" => 1.0,
        "IMPORTS" | "CALLS" | "IMPLEMENTS" | "HAS_ATTACHMENT" => 0.9,
        "IN_THREAD" => 0.50,
        "MENTIONS" | "RELATED_TO" => 0.40,
        "NEXT_MESSAGE" | "PREVIOUS_MESSAGE" => 0.25,
        "CONTAINS" | "DEFINED_IN" => 0.15,
        "POSSIBLE_RESTATEMENT" => 0.20,
        "CHECK_HANDOFF_EVIDENCE" => 0.25,
        "SAME_ACTOR_TOPIC" => 0.55,
        "CONFLICTS_WITH" | "SUPERSEDES" => 0.0,
        "SHARES_EVIDENCE" => 1.0, // already weighted by shared evidence
        _ => 0.7,
    };
    prior * confidence.clamp(0.0, 1.0)
}

pub(crate) fn hub_discount(degree: usize) -> f64 {
    1.0 / (1.0 + (degree as f64 / 4.0).max(1.0).ln())
}
