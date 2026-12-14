import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main  # register SQLAlchemy relationships
from app.routes import news


class NewsTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        news.News.__table__.create(engine)
        news.NewsRead.__table__.create(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.actor = SimpleNamespace(id=7, is_main_user=True)

    def post(self, **opts):
        data = news.Edit(title="Test", changes=[{"fr": "Bonjour", "target": "assemblies"}],
                         **{"kind": "announcement", "publish": True, **opts})
        return news.save(data, self.db, self.actor)

    def test_feed(self):
        self.post(publish=False)
        self.post(schedule=datetime.now(timezone.utc)+timedelta(days=1))
        self.post(popup=False)
        item = self.post(kind="release", version="3.1.3")
        self.assertEqual(len(news.feed("", False, self.db, self.actor)), 2)
        self.assertFalse(news.feed("3.1.2", True, self.db, self.actor))
        self.assertEqual(len(news.feed("3.1.3", True, self.db, self.actor)), 1)
        for _ in range(2):
            news.mark_read(item["id"], self.db, self.actor)
        self.assertFalse(news.feed("3.1.3", True, self.db, self.actor))
        self.assertEqual(news.admin(self.db, self.actor)[0]["reads"], 1)
        self.actor.is_main_user = False
        self.assertEqual(len(news.feed("3.1.3", True, self.db, self.actor)), 1)

    def test_en(self):
        article = news.Publication(kind="announcement", title="Bonjour",
                     changes=[{"fr":"texte", "en":"custom"}, {"fr":"nouveau"}])
        with patch.object(news.settings, "NEWS_TRANSLATION_PORT", None):
            with self.assertRaises(HTTPException) as err:
                news.translate(article)
            self.assertEqual(err.exception.status_code, 503)
        with patch.object(news.settings, "NEWS_TRANSLATION_PORT", 5000), patch.object(news,"HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"translatedText":["Hello","new"]}'
            result = news.translate(article)
            self.assertEqual(result["title_en"], "Hello")
            self.assertEqual([x["en"] for x in result["changes"]], ["custom","new"])

    def test_message_limits(self):
        for size in (915, 10000):
            entry = news.Change(fr="é" * size, en="A" * size)
            self.assertEqual(len(entry.fr), size)
        for field in ("fr", "en"):
            with self.assertRaises(ValidationError):
                news.Change(**{"fr": "Bonjour", field: "x" * 10001})

    def test_translation_errors(self):
        article = news.Publication(kind="announcement", title="Titre", title_en="Title",
                                   changes=[{"fr": "a" * 915}])
        with patch.object(news.settings, "NEWS_TRANSLATION_PORT", 5005), patch.object(news, "HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 429
            with self.assertRaises(HTTPException) as err:
                news.translate(article)
            self.assertEqual(err.exception.detail["code"], "NEWS_REFUSED")
            self.assertIn("429", err.exception.detail["message"])
            response.status = 200
            response.read.return_value = b'{"translatedText":"English"}'
            self.assertEqual(news.translate(article)["changes"][0]["en"], "English")
            for error, code in [(TimeoutError(), "NEWS_TIMEOUT"), (ConnectionRefusedError(), "NEWS_CONNECTION")]:
                conn.return_value.request.side_effect = error
                with self.assertRaises(HTTPException) as err:
                    news.translate(article)
                self.assertEqual(err.exception.detail["code"], code)

    def test_unique_version(self):
        self.post(kind="release", version="3.1.3")
        with self.assertRaises(HTTPException) as err:
            self.post(kind="release", version="3.1.3")
        self.assertEqual(err.exception.status_code, 409)
