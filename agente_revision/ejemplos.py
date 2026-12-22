"""Manuscritos de ejemplo (inventados) para la demo y los tests."""

LARGO = (
    "Credit risk models in retail banking must be accurate and explainable, because regulators "
    "and customers need to understand why an application is rejected. This work studies how "
    "gradient boosting models can be combined with post-hoc explanation methods to produce "
    "decisions that are both competitive in accuracy and auditable by risk analysts."
)

MANUSCRITO_CON_PROBLEMAS = {
    "titulo": "Explainable Credit Scoring with Gradient Boosting",
    "secciones": {
        "Introduction": LARGO,
        "Methodology": "We train a model and evaluate it.",
        "Results": LARGO + " The AUC improves over teh logistic baseline in all folds.",
    },
}

MANUSCRITO_CORRECTO = {
    "titulo": "Monitoring LLM Agents with OpenTelemetry",
    "secciones": {"Introduction": LARGO, "Conclusions": LARGO},
}
