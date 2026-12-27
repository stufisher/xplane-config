"""The flight log's first tables: flights, with their track, touchdown,
approach gates and landing replays"""

from sqlalchemy import Connection


def migrate(connection: Connection):
    """Nothing to change: a log without a version already has these tables"""
