from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from repo2ree_ree.primitives import VariableName

VariableSetBy = Literal["inherited", "activation"]


class _VariableModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ObservedVariable(_VariableModel):
    name: VariableName
    set_by: VariableSetBy = "inherited"
    value: str | None = None


class ObservedVariables(_VariableModel):
    variables: tuple[ObservedVariable, ...] = ()
    unset_by_activation: tuple[VariableName, ...] = ()

    @model_validator(mode="after")
    def _one_entry_per_name_in_order(self) -> Self:
        names = [variable.name for variable in self.variables]
        if names != sorted(set(names)):
            raise ValueError("observed variables are listed once each, in name order")
        if list(self.unset_by_activation) != sorted(set(self.unset_by_activation)):
            raise ValueError("variables the activation unset are listed once each, in name order")
        if set(names) & set(self.unset_by_activation):
            raise ValueError("a variable the activation unset is not among those the script saw")
        return self

    def named(self, name: str) -> ObservedVariable | None:
        return next((variable for variable in self.variables if variable.name == name), None)


def _differ(author: ObservedVariable | None, reviewer: ObservedVariable | None) -> bool:
    if author is None or reviewer is None:
        return author is not reviewer
    if author.set_by != reviewer.set_by:
        return True
    return author.value is not None and reviewer.value is not None and author.value != reviewer.value


class VariableDifference(_VariableModel):
    name: VariableName
    author: ObservedVariable | None = None
    reviewer: ObservedVariable | None = None

    @model_validator(mode="after")
    def _a_difference(self) -> Self:
        if not _differ(self.author, self.reviewer):
            raise ValueError("a difference is in presence, in what set the variable, or in values both recorded")
        return self


class VariableComparison(_VariableModel):
    differences: tuple[VariableDifference, ...] = ()
    unrecorded: tuple[VariableName, ...] = ()


def compared(author: ObservedVariables, reviewer: ObservedVariables) -> VariableComparison:
    names = sorted({variable.name for variable in (*author.variables, *reviewer.variables)})
    differences = tuple(
        VariableDifference(name=VariableName(name), author=author.named(name), reviewer=reviewer.named(name))
        for name in names
        if _differ(author.named(name), reviewer.named(name))
    )
    unrecorded = tuple(
        VariableName(name)
        for name in names
        if (theirs := author.named(name)) is not None
        and (ours := reviewer.named(name)) is not None
        and (theirs.value is None) != (ours.value is None)
        and not _differ(theirs, ours)
    )
    return VariableComparison(differences=differences, unrecorded=unrecorded)
