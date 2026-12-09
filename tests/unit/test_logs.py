import json
import logging

from telco.observability import logs


def test_server_errors_go_through_the_json_logs(capsys):
    """uvicorn's own messages, such as an exception inside a request, must reach our JSON logs."""
    logging.getLogger("uvicorn.error").addHandler(logging.NullHandler())  # as uvicorn leaves it
    logging.getLogger("uvicorn.error").propagate = False
    logs.configure("api")
    logging.getLogger("uvicorn.error").error("Exception in ASGI application")
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (line["logger"], line["level"], line["msg"]) == ("uvicorn.error", "ERROR", "Exception in ASGI application")
