"""Private SSH command. No public import endpoint."""
import json
import sys
from app.database import SessionLocal
from app.models.model_news import News
from app.routes.news import Publication
from datetime import datetime
from sqlalchemy import select


def process(db, command):
    if command == "baseline":
        for row in db.execute(select(News.__table__).where(News.published_at <= datetime.utcnow(),
                                         News.release.isnot(None)).order_by(News.published_at.desc())):
            if row.revisions:
                return row.revisions
        return {}
    if command != "draft":
        raise ValueError(command)
    data = json.load(sys.stdin)
    payload = Publication.model_validate(data["payload"])
    if payload.kind != "release" or not payload.version:
        raise ValueError("Expected release version")
    if db.execute(select(News.__table__).where(News.release == payload.version)).first():
        raise ValueError("Existing draft or publication: no changes made")
    db.execute(News.__table__.insert().values(payload=payload.model_dump(mode="json"), release=payload.version,
                revisions=data["revisions"]))
    db.commit()
    return {"draft": payload.version}


if __name__ == "__main__":
    with SessionLocal() as session:
        print(json.dumps(process(session, sys.argv[1])))
