"""Narrow test fixture ownership; never relax the M1 verification guard."""

from __future__ import annotations

import os
import re

LEGACY_PROJECT = "gridcrew-m1-m2s3"
VERIFICATION_PROJECT = re.compile(r"gridcrew-m2-verify-[0-9a-f]{12}")


def isolated_project() -> str:
    project = os.environ.get("GRIDCREW_M2_VERIFICATION_PROJECT")
    if project is None:
        return LEGACY_PROJECT
    if not VERIFICATION_PROJECT.fullmatch(project):
        raise RuntimeError("M2 fixtures require a dedicated UUID verification source project")
    return project
