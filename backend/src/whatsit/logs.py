import logging


class StripQuery(logging.Filter):
    """Access-log paths without the query string: callbacks carry a one-time code and state."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            record.args = (client, method, str(path).split("?", 1)[0], version, status)
        return True


# Their request lines include full URLs, query strings too.
QUIET_LOGGERS = ("httpx", "httpcore", "authlib")


def apply() -> None:
    """For servers started without our log config (`uvicorn --factory whatsit.main:app`)."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, StripQuery) for f in access.filters):
        access.addFilter(StripQuery())
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
