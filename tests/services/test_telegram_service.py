from unittest.mock import patch, MagicMock

from flask import Flask

from backend.services.telegram_service import TelegramService


def _app():
    app = Flask(__name__)
    app.config.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="1")
    return app


def _post(**kwargs):
    with patch("backend.services.telegram_service.requests.post", return_value=MagicMock(status_code=200)) as post:
        TelegramService.send_message(_app(), "hi", **kwargs)
    return post.call_args.kwargs["json"]


def test_send_message_plain_text_by_default():
    assert "parse_mode" not in _post()


def test_send_message_forwards_parse_mode():
    assert _post(parse_mode="HTML")["parse_mode"] == "HTML"
