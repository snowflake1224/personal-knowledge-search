"""Offline golden relevance checks for the fusion/ranking contract."""
from app.services import reciprocal_rank_fusion


GOLDEN = [
    {
        "query": "postgres vector index",
        "keyword": ["pg-basics", "hnsw-guide", "redis"],
        "semantic": ["hnsw-guide", "pg-basics", "embeddings"],
        "relevant": {"pg-basics", "hnsw-guide"},
    },
    {
        "query": "recover failed background job",
        "keyword": ["celery-runbook", "api-design"],
        "semantic": ["celery-runbook", "redis-ops"],
        "relevant": {"celery-runbook"},
    },
]


def test_golden_precision_at_two():
    for case in GOLDEN:
        top = {x[0] for x in reciprocal_rank_fusion([case["keyword"], case["semantic"]])[:2]}
        assert len(top & case["relevant"]) / 2 >= 0.5, case["query"]
