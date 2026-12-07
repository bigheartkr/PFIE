"""Stress grid: inflation x return (+ optional shocks)."""
from __future__ import annotations

import copy
from dataclasses import dataclass

from .model import Assumptions, OneOff
from .simulator import simulate

DEFAULT_INFLATIONS = ("0.01", "0.02", "0.03")
DEFAULT_RETURNS = ("0", "0.02", "0.04")


@dataclass
class StressCell:
    inflation: str
    annual_return: str
    first_shortfall_ym: str | None
    total_unfunded: int
    end_balance: int
    emergency_maintained: bool


def stress_grid(base: Assumptions, inflations=DEFAULT_INFLATIONS, returns=DEFAULT_RETURNS, *,
                initial_loss: str | None = None, care_cost: OneOff | None = None) -> list[StressCell]:
    out = []
    for i in inflations:
        for r in returns:
            a = copy.deepcopy(base)
            a.inflation, a.annual_return = i, r
            if initial_loss is not None:
                a.initial_loss = initial_loss
            if care_cost is not None:
                a.one_offs = [*a.one_offs, care_cost]
            res = simulate(a)
            out.append(StressCell(i, r, res.first_shortfall_ym, res.total_unfunded, res.end_balance,
                                  res.emergency_maintained))
    return out
