"""Base for features read from the sim, with an optional offline stand-in"""


class BaseFeature:
    """A subclass declared with offline=True stands in for its parent with
    --offline, taking the same arguments"""

    _offline_class: type | None = None

    def __init_subclass__(cls, offline: bool = False, **kwargs):
        super().__init_subclass__(**kwargs)
        if offline:
            cls.__bases__[0]._offline_class = cls

    @classmethod
    def create(cls, offline: bool, *args, **kwargs):
        """The class itself, or its offline stand-in when offline"""
        chosen = cls._offline_class if offline and cls._offline_class else cls
        return chosen(*args, **kwargs)
