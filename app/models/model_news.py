from sqlalchemy import Column, Integer, String, DateTime, JSON, ForeignKey
from app.database import Base


class News(Base):
    __tablename__ = "trade_news"
    id = Column(Integer, primary_key=True)
    payload = Column(JSON, nullable=False)
    release = Column(String(32), unique=True)
    published_at = Column(DateTime, index=True)
    revisions = Column(JSON)


class NewsRead(Base):
    __tablename__ = "trade_news_reads"
    news_id = Column(Integer, ForeignKey("trade_news.id"), primary_key=True)
    actor = Column(String(64), primary_key=True)
