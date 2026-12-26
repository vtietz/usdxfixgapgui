"""
Chart alignment: find the GAP at which the charted phrases line up with the detected vocals.

Pure logic without I/O. The current GAP is only a search hint. Each candidate GAP is scored by how consistently
the opening phrases start on a vocal onset and by how well charted singing and rests match the voice activity.
"""

import logging
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

from model.usdx_file import Note
from utils.result_types import DetectionOutcome, VocalActivity

logger = logging.getLogger(__name__)

# Charted rest that separates two phrases. Shorter rests rarely leave an audible pause.
PHRASE_REST_MS = 300.0
# Opening phrases used as evidence
MAX_PHRASES = 8
# Phrases that must agree on one shift before it can be offered
MIN_SUPPORTING_PHRASES = 3
MIN_SUPPORT_SHARE = 0.4
# An onset this close to a phrase start can support it
ONSET_TOLERANCE_MS = 300.0
# Spread of residuals around their median that still counts as consistent
RESIDUAL_SIGMA_MS = 120.0
# A phrase without an onset is contradicted when its opening is mostly silent
PHRASE_OPENING_MS = 1500.0
MIN_PHRASE_ACTIVITY = 0.35
UNSUPPORTED_PENALTY = 0.6
# Weight of the agreement between charted and detected activity, per phrase
ACTIVITY_WEIGHT = 0.5
# Vocals right before the first phrase suggest the shift is too late
LEAD_IN_MS = 6000.0
LEAD_IN_GUARD_MS = 300.0
LEAD_IN_PENALTY = 0.4
# Score lead, in phrases, required over competing alignments
MIN_SCORE_MARGIN = 0.8
# Score per phrase required to keep the current GAP, and the higher one required to correct it
MIN_SCORE_SHARE = 0.25
MIN_CORRECTION_SCORE_SHARE = 0.5
CANDIDATE_STEP_MS = 20.0

NoteTiming = Tuple[float, float]


@dataclass(frozen=True)
class ChartTiming:
    """Opening phrases of a chart as (start_ms, end_ms) relative to the GAP."""

    phrases: Tuple[NoteTiming, ...] = ()

    @property
    def first_start_ms(self) -> float:
        return self.phrases[0][0] if self.phrases else 0.0

    @property
    def end_ms(self) -> float:
        return self.phrases[-1][1] if self.phrases else 0.0

    @property
    def can_be_verified(self) -> bool:
        """Whether the chart has enough phrases for several of them to agree."""
        return len(self.phrases) >= MIN_SUPPORTING_PHRASES

    @classmethod
    def from_notes(cls, notes: Sequence[Note], bpm: float) -> "ChartTiming":
        """
        Group notes of every type, including freestyle and rap, into phrases separated by charted rests.

        Stops where beats run backwards (second duet voice or relative timing), as later beats are not
        comparable with the opening ones.
        """
        if not bpm or bpm <= 0:
            return cls()

        ms_per_beat = 15000.0 / float(bpm)
        phrases: List[NoteTiming] = []
        previous_beat: Optional[int] = None
        for note in notes:
            if note.StartBeat is None or note.Length is None or note.NoteType == "-":
                continue
            if previous_beat is not None and note.StartBeat < previous_beat:
                break
            previous_beat = note.StartBeat
            start_ms = note.StartBeat * ms_per_beat
            end_ms = start_ms + note.Length * ms_per_beat
            if not phrases or start_ms - phrases[-1][1] >= PHRASE_REST_MS:
                if len(phrases) == MAX_PHRASES:
                    break
                phrases.append((start_ms, end_ms))
            else:
                phrases[-1] = (phrases[-1][0], max(phrases[-1][1], end_ms))
        return cls(tuple(phrases))


@dataclass(frozen=True)
class AlignmentResult:
    """Outcome of aligning a chart with the detected vocals."""

    outcome: DetectionOutcome
    reason: str
    gap_ms: Optional[float] = None
    confidence: Optional[float] = None


@dataclass(frozen=True)
class _ScoredGap:
    gap_ms: float
    score: float
    supporting: int
    unsupported: int
    residual_ms: float  # Median distance from phrase starts to their onsets


class ChartAligner:
    """Scores candidate GAPs of one chart against one region of voice activity."""

    def __init__(self, activity: VocalActivity, chart: ChartTiming):
        self._hop_ms = activity.hop_ms
        self._start_ms = activity.start_ms
        self._onsets = np.asarray(activity.onsets_ms, dtype=float)
        self._active_sum = np.concatenate(([0], np.cumsum(activity.active)))
        self._phrases = np.asarray(chart.phrases, dtype=float).reshape(-1, 2)
        # The GAP may be negative as long as the first phrase starts within the recording
        self._earliest_gap_ms = -chart.first_start_ms

    def align(self, current_gap_ms: float, radius_ms: float, tolerance_ms: float) -> AlignmentResult:
        """
        Find the best supported GAP within radius_ms around the current one.

        Args:
            current_gap_ms: GAP currently stored in the chart
            radius_ms: How far the GAP may move
            tolerance_ms: Shifts closer than this count as the same alignment
        """
        if len(self._onsets) == 0:
            return AlignmentResult(DetectionOutcome.NO_ONSET, "No usable vocal onset found")
        total = len(self._phrases)
        if total < MIN_SUPPORTING_PHRASES:
            return AlignmentResult(
                DetectionOutcome.UNCERTAIN, "Too few separate phrases in the chart to verify the GAP"
            )

        scored = [self._score_refined(gap) for gap in self._candidates(current_gap_ms, radius_ms)]
        best = max(scored, key=lambda s: s.score)
        rival_scores = [s.score for s in scored if abs(s.gap_ms - best.gap_ms) > tolerance_ms]
        rival_score = max(rival_scores, default=float("-inf"))

        # Keep the current alignment unless another one is clearly better
        nearby = [s for s in scored if abs(s.gap_ms - current_gap_ms) <= tolerance_ms]
        current = max(nearby, key=lambda s: s.score, default=None)
        if current and self._is_supported(current, MIN_SCORE_SHARE) and best.score - current.score < MIN_SCORE_MARGIN:
            return self._supported(current)

        # The onsets can center a candidate outside the searched range. A wider search has to verify it.
        if abs(best.gap_ms - current_gap_ms) > radius_ms:
            return AlignmentResult(DetectionOutcome.UNCERTAIN, "The best match is outside the search range")
        if not self._is_supported(best, MIN_CORRECTION_SCORE_SHARE):
            reason = f"Only {best.supporting} of {total} opening phrases match the vocals"
            return AlignmentResult(DetectionOutcome.UNCERTAIN, reason)
        if best.score - rival_score < MIN_SCORE_MARGIN:
            return AlignmentResult(DetectionOutcome.UNCERTAIN, "Several alignments fit the vocals about equally well")
        return self._supported(best)

    def _candidates(self, current_gap_ms: float, radius_ms: float) -> np.ndarray:
        """Return the current GAP and every shift that puts a phrase start on an onset."""
        shifts = (self._onsets[None, :] - self._phrases[:, :1]).ravel()
        shifts = np.unique(np.round(shifts / CANDIDATE_STEP_MS) * CANDIDATE_STEP_MS)
        in_range = (np.abs(shifts - current_gap_ms) <= radius_ms) & (shifts >= self._earliest_gap_ms)
        return np.append(shifts[in_range], current_gap_ms)

    def _score_refined(self, gap_ms: float) -> _ScoredGap:
        """Score a GAP and its variant centered on the matched onsets, return the better one."""
        scored = self._score(gap_ms)
        centered = self._score(max(self._earliest_gap_ms, gap_ms + scored.residual_ms))
        return centered if centered.score >= scored.score else scored

    def _score(self, gap_ms: float) -> _ScoredGap:
        starts = gap_ms + self._phrases[:, 0]
        ends = gap_ms + self._phrases[:, 1]

        residuals = self._match_onsets(starts)
        matched = ~np.isnan(residuals)
        center = float(np.median(residuals[matched])) if matched.any() else 0.0
        timing = np.exp(-0.5 * ((residuals[matched] - center) / RESIDUAL_SIGMA_MS) ** 2).sum()

        opening_activity = self._active_share(starts, np.minimum(ends, starts + PHRASE_OPENING_MS))
        unsupported = int((~matched & (opening_activity < MIN_PHRASE_ACTIVITY)).sum())

        lead_in_end = starts[:1] - LEAD_IN_GUARD_MS
        lead_in = self._active_share(np.maximum(lead_in_end - LEAD_IN_MS, 0.0), lead_in_end)[0]

        per_phrase = ACTIVITY_WEIGHT * self._activity_agreement(starts, ends) - LEAD_IN_PENALTY * lead_in
        score = float(timing - UNSUPPORTED_PENALTY * unsupported + len(starts) * per_phrase)
        return _ScoredGap(gap_ms, score, int(matched.sum()), unsupported, center)

    def _match_onsets(self, starts: np.ndarray) -> np.ndarray:
        """Pair phrase starts with distinct onsets, closest first. Return the distances, NaN without an onset."""
        distances = self._onsets[None, :] - starts[:, None]
        phrases, onsets = np.nonzero(np.abs(distances) <= ONSET_TOLERANCE_MS)
        residuals = np.full(len(starts), np.nan)
        used_onsets = set()
        for pair in np.argsort(np.abs(distances[phrases, onsets]), kind="stable"):
            phrase, onset = phrases[pair], onsets[pair]
            if np.isnan(residuals[phrase]) and onset not in used_onsets:
                residuals[phrase] = distances[phrase, onset]
                used_onsets.add(onset)
        return residuals

    def _activity_agreement(self, starts: np.ndarray, ends: np.ndarray) -> float:
        """Return agreement of charted singing and rests with voice activity, from -1 to 1."""
        sung_ms = (ends - starts).sum()
        rest_ms = (starts[1:] - ends[:-1]).sum()
        active_while_sung = self._active_share(starts, ends) @ (ends - starts)
        active_while_resting = self._active_share(ends[:-1], starts[1:]) @ (starts[1:] - ends[:-1])
        agreeing_ms = active_while_sung + rest_ms - active_while_resting
        return float(2.0 * agreeing_ms / (sung_ms + rest_ms) - 1.0)

    def _active_share(self, starts_ms: np.ndarray, ends_ms: np.ndarray) -> np.ndarray:
        """Return the share of active frames per interval. Frames outside the region count as silent."""
        last = len(self._active_sum) - 1
        first_frames = np.round((starts_ms - self._start_ms) / self._hop_ms).astype(int)
        end_frames = np.maximum(np.round((ends_ms - self._start_ms) / self._hop_ms).astype(int), first_frames + 1)
        active = self._active_sum[np.clip(end_frames, 0, last)] - self._active_sum[np.clip(first_frames, 0, last)]
        return active / (end_frames - first_frames)

    def _is_supported(self, scored: _ScoredGap, min_score_share: float) -> bool:
        total = len(self._phrases)
        required = max(MIN_SUPPORTING_PHRASES, MIN_SUPPORT_SHARE * total)
        return scored.supporting >= required and scored.score >= min_score_share * total

    def _supported(self, scored: _ScoredGap) -> AlignmentResult:
        total = len(self._phrases)
        logger.debug(
            "GAP %.0fms: score=%.2f, %d of %d phrases supported, %d unsupported",
            scored.gap_ms,
            scored.score,
            scored.supporting,
            total,
            scored.unsupported,
        )
        # A perfect fit scores one point per phrase for timing plus full activity agreement
        confidence = min(1.0, max(0.0, scored.score / (total * (1.0 + ACTIVITY_WEIGHT))))
        reason = f"{scored.supporting} of {total} opening phrases match the vocals"
        return AlignmentResult(DetectionOutcome.SUPPORTED, reason, scored.gap_ms, confidence)
