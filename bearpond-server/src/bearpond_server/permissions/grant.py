from typing import Self

from pydantic import BaseModel, model_validator

from . import permission_definition_catalog


# ======================================================================================================================
class Grant(BaseModel):

    # ==================================================================================================================
    # CLASS
    # ==================================================================================================================

    # ==================================================================================================================
    # INSTANCE
    # ==================================================================================================================
    permission: str
    subject: str | None = None
    subject_kind: str | None = None

    # ------------------------------------------------------------------------------------------------------------------
    @model_validator(mode="after")
    def _check_subject_and_kind_go_together(self) -> Self:
        if (self.subject is None) != (self.subject_kind is None):
            raise ValueError("give both the subject and its kind, or neither")
        return self

    # ------------------------------------------------------------------------------------------------------------------
    def does_cover(
        self,
        permission_name: str,
        subject_ids: list[str],
        catalog: permission_definition_catalog.PermissionDefinitionCatalog,
    ) -> bool:
        # a global administrator grant covers everything everywhere, a scoped administrator grant covers every
        # permission on its subject, and any grant covers the baseline permission
        result: bool = False
        if permission_name == catalog.baseline_name:
            result = True
        elif self.permission == catalog.admin_name:
            result = self.subject is None or self.subject in subject_ids
        elif self.permission == permission_name:
            result = self.subject is None or self.subject in subject_ids
        return result
