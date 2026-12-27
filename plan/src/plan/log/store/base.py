"""The base of the classes that are both dataclasses and flight log tables"""

from sqlalchemy import Double
from sqlalchemy import Text
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import MappedAsDataclass

# Text compares case-sensitively on MariaDB, as it does on SQLite. SQLAlchemy
# reads the options of the URL's own scheme, mariadb:// or mysql://
TABLE_OPTIONS = {
    f"{scheme}_{option}": value
    for scheme in ("mariadb", "mysql")
    for option, value in (
        ("engine", "InnoDB"),
        ("charset", "utf8mb4"),
        ("collate", "utf8mb4_bin"),
    )
}


class Base(MappedAsDataclass, DeclarativeBase):
    # MariaDB's FLOAT is single precision
    type_annotation_map = {float: Double(), str: Text()}
    __table_args__ = TABLE_OPTIONS
