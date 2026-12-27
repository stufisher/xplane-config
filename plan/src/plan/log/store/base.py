"""The base of the classes that are both dataclasses and flight log tables"""

from sqlalchemy import Double
from sqlalchemy import Text
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import MappedAsDataclass

# Text compares case-sensitively on MariaDB, as it does on SQLite
TABLE_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_bin",
}


class Base(MappedAsDataclass, DeclarativeBase):
    # MariaDB's FLOAT is single precision
    type_annotation_map = {float: Double(), str: Text()}
    __table_args__ = TABLE_OPTIONS
