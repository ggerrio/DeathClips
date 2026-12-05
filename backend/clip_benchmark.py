"""Deterministic Clipping Quality Benchmark & Evaluation Framework (Workstream 7A).

Supports:
- Structured benchmark datasets & human annotation schema
- Temporal IoU, boundary error, Precision@K, Recall@K, candidate redundancy, duration suitability
- Side-by-side baseline (phase2-det-v1) vs improved (phase7-det-v2) comparison

Important: Distinguishes `synthetic_technical` fixtures from `human_annotated` real-world datasets
so technical regression benchmarks are never misrepresented as subjective human quality proof.
"""
from dataclasses import dataclass, field


@dataclass
class ReferenceMoment:
    start_s: float
    end_s: float
    category: str = "general"
    explanation: str = ""
    independently_understandable: bool = True
    compelling_opening: bool = True
    natural_ending: bool = True
    complete_thought: bool = True

    def validate(self):
        if self.end_s <= self.start_s:
            raise ValueError(f"Invalid reference moment: end_s ({self.end_s}) <= start_s ({self.start_s})")
        if self.start_s < 0:
            raise ValueError(f"Invalid reference moment: negative start_s ({self.start_s})")


@dataclass
class BenchmarkFixture:
    id: str
    title: str
    duration_s: float
    profile_id: str = "general"
    source_type: str = "synthetic_technical"  # "synthetic_technical" | "human_annotated"
    media_path: str | None = None
    references: list[ReferenceMoment] = field(default_factory=list)
    notes: str = ""

    def validate(self):
        if self.source_type not in ("synthetic_technical", "human_annotated"):
            raise ValueError(f"Unknown source_type: {self.source_type}")
        if self.duration_s <= 0:
            raise ValueError("duration_s must be > 0")
        for ref in self.references:
            ref.validate()


def temporal_iou(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    inter = max(0.0, min(a_end, b_end) - max(a_start, b_start))
    union = max(0.0, max(a_end, b_end) - min(a_start, b_start))
    return round(inter / union, 4) if union > 0 else 0.0


def evaluate_predictions(
    preds: list[dict],
    refs: list[ReferenceMoment],
    *,
    min_dur: float = 15.0,
    max_dur: float = 65.0,
    iou_threshold: float = 0.5,
    k: int = 5,
) -> dict:
    """Evaluate ranked candidate predictions against reference intervals."""
    top_k = preds[: max(1, int(k))]

    # 1. Precision@K, Recall@K, mean IoU, boundary error
    matched_refs: set[int] = set()
    hits = 0
    best_ious: list[float] = []
    start_errs: list[float] = []
    end_errs: list[float] = []

    for p in top_k:
        ps, pe = float(p["start_s"]), float(p["end_s"])
        best_i = -1
        best_iou = 0.0
        for ri, r in enumerate(refs):
            iou = temporal_iou(ps, pe, r.start_s, r.end_s)
            if iou > best_iou:
                best_iou = iou
                best_i = ri
        best_ious.append(best_iou)
        if best_i >= 0:
            start_errs.append(abs(ps - refs[best_i].start_s))
            end_errs.append(abs(pe - refs[best_i].end_s))
            if best_iou >= iou_threshold and best_i not in matched_refs:
                matched_refs.add(best_i)
                hits += 1

    precision_at_k = round(hits / len(top_k), 4) if top_k else 0.0
    recall_at_k = round(len(matched_refs) / len(refs), 4) if refs else 0.0
    mean_iou = round(sum(best_ious) / len(best_ious), 4) if best_ious else 0.0
    mean_start_err = round(sum(start_errs) / len(start_errs), 3) if start_errs else None
    mean_end_err = round(sum(end_errs) / len(end_errs), 3) if end_errs else None

    # 2. Candidate redundancy (mean pairwise IoU among returned predictions)
    pair_ious = []
    for i in range(len(top_k)):
        for j in range(i + 1, len(top_k)):
            pair_ious.append(
                temporal_iou(
                    float(top_k[i]["start_s"]), float(top_k[i]["end_s"]),
                    float(top_k[j]["start_s"]), float(top_k[j]["end_s"]),
                )
            )
    redundancy = round(sum(pair_ious) / len(pair_ious), 4) if pair_ious else 0.0

    # 3. Duration suitability (fraction of candidates inside [min_dur, max_dur])
    if top_k:
        in_range = sum(1 for p in top_k if min_dur <= (float(p["end_s"]) - float(p["start_s"])) <= max_dur)
        dur_suitability = round(in_range / len(top_k), 4)
    else:
        dur_suitability = 0.0

    return {
        "k": k,
        "prediction_count": len(top_k),
        "reference_count": len(refs),
        "precision_at_k": precision_at_k,
        "recall_at_k": recall_at_k,
        "mean_iou": mean_iou,
        "mean_start_err_s": mean_start_err,
        "mean_end_err_s": mean_end_err,
        "candidate_redundancy": redundancy,
        "duration_suitability": dur_suitability,
    }


def compare_engines(
    fixture: BenchmarkFixture,
    baseline_preds: list[dict],
    improved_preds: list[dict],
    *,
    min_dur: float = 15.0,
    max_dur: float = 65.0,
    iou_threshold: float = 0.5,
    k: int = 5,
) -> dict:
    """Compare baseline (phase2-det-v1) vs improved (phase7-det-v2) on one benchmark fixture."""
    fixture.validate()
    base_m = evaluate_predictions(baseline_preds, fixture.references, min_dur=min_dur, max_dur=max_dur, iou_threshold=iou_threshold, k=k)
    imp_m = evaluate_predictions(improved_preds, fixture.references, min_dur=min_dur, max_dur=max_dur, iou_threshold=iou_threshold, k=k)
    return {
        "fixture_id": fixture.id,
        "title": fixture.title,
        "source_type": fixture.source_type,
        "profile_id": fixture.profile_id,
        "baseline": base_m,
        "improved": imp_m,
        "delta": {
            "precision_at_k": round(imp_m["precision_at_k"] - base_m["precision_at_k"], 4),
            "recall_at_k": round(imp_m["recall_at_k"] - base_m["recall_at_k"], 4),
            "mean_iou": round(imp_m["mean_iou"] - base_m["mean_iou"], 4),
            "candidate_redundancy": round(imp_m["candidate_redundancy"] - base_m["candidate_redundancy"], 4),
        },
    }
