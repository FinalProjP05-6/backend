from sqlalchemy.orm import Session

from app.models import Job


class PostgresJobQueue:
    def enqueue(self, session: Session, *, kind: str, document_id: int, input_sha256: str) -> int:
        job = Job(kind=kind, document_id=document_id, input_sha256=input_sha256)
        session.add(job)
        session.flush()
        return job.id
