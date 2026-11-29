from core.errors import DomainError
from domain import surveys


def run(kind, payload, job_id=None):
    if kind == "reflection_survey":
        return surveys.execute(int(payload["survey_id"]), job_id=job_id)
    raise DomainError(400, "Unsupported task kind")
