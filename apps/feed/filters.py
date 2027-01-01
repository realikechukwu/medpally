"""Validated, URL-backed feed filters."""

from __future__ import annotations

from dataclasses import dataclass

DESIGN_STUDY_TYPES = {
    "rct": ("RCT",),
    "meta-analysis": ("Meta-analysis",),
    "systematic-review": ("Systematic review",),
    "guideline": ("Guideline",),
    "cohort": ("Prospective cohort", "Retrospective cohort"),
}

# Menu order and wording for the study-design filter.
DESIGN_LABELS = {
    "rct": "RCT",
    "meta-analysis": "Meta-analysis",
    "systematic-review": "Systematic review",
    "guideline": "Guideline",
    "cohort": "Cohort",
}


@dataclass(frozen=True, slots=True)
class FeedFilters:
    tab: str = "all"
    designs: tuple[str, ...] = ()
    sort: str = "feed"
    cursor: str = ""

    @classmethod
    def from_request(cls, request) -> FeedFilters:
        tab = request.GET.get("tab", "all")
        # Keep old bookmarked links working while the new tab URLs roll out.
        if request.GET.get("unseen") == "1":
            tab = "unseen"
        chosen = set(request.GET.getlist("design"))
        sort = request.GET.get("sort", "feed")
        return cls(
            tab=tab if tab in {"all", "unseen", "featured"} else "all",
            # In menu order, so the same choices always make the same filter.
            designs=tuple(design for design in DESIGN_LABELS if design in chosen),
            sort=sort if sort in {"feed", "pub"} else "feed",
            cursor=request.GET.get("cursor", ""),
        )

    def is_default(self) -> bool:
        return self.tab == "all" and not self.designs and self.sort == "feed"

    def is_narrowed(self) -> bool:
        """Anything set in the filter sheet, whichever tab is showing."""
        return bool(self.designs) or self.sort == "pub"

    def design_label(self) -> str:
        return ", ".join(DESIGN_LABELS[design] for design in self.designs)

    def study_types(self) -> tuple[str, ...]:
        return tuple(kind for design in self.designs for kind in DESIGN_STUDY_TYPES[design])
