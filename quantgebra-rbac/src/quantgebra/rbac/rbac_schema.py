import sqlalchemy


# ----------------------------------------------------------------------------------------------------------------------
def get_metadata() -> sqlalchemy.MetaData:
    from quantgebra.auth.core import base
    from . import role_mapping_record, role_record, user_role_record  # noqa: F401

    return base.Base.metadata
