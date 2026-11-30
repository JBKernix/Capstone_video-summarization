"""강의 노트 장(chapter) 시간을 정리합니다.

장 시간은 기본적으로 최종 요약 LLM이 STT 요약 '강의 흐름'의 시각 표시를 보고 정합니다.
``finalize_chapter_times``는 그 결과를 시간 순서로 정리하고, 시작 시각이 있는 장이 절반에
못 미칠 때만 아래 STT 원문 기반 정렬(``align_chapters_to_stt``)로 대신 채웁니다.

STT 원문 기반 정렬은 LLM이 쓴 장 제목·요점이 STT 원문 어디에서 나왔는지 찾아 장 시간을 정합니다.

어떤 영상에도 같은 규칙을 적용하도록 영상별 고정값을 두지 않습니다.

1. STT 문장을 영상 길이에 비례하는 시간 창(window)으로 묶습니다.
2. 장 텍스트와 각 창의 유사도를 글자 2-gram TF-IDF 코사인으로 계산합니다.
   한국어 조사·어미 변화에 덜 민감하도록 단어 대신 글자 2-gram을 씁니다.
3. 창마다 장 평균보다 얼마나 높은지(상대 점수)로 바꾼 뒤, 장 순서를 지키며 연속 구간으로
   나누는 동적 계획법으로 각 장의 시작·끝을 정합니다.
4. 맡은 구간 안에서 한 번도 가장 높은 점수를 얻지 못한 장은 "찾지 못한 장"으로 보고
   이웃 장과 겹치지 않으면 LLM이 쓴 시간을 그대로 둡니다.
5. 찾은 장이 절반에 못 미치면 정렬 전체를 믿을 수 없다고 보고 노트를 바꾸지 않습니다.
"""

from __future__ import annotations

import copy
import math
import re
from collections import Counter
from typing import Any, Mapping, Sequence

# 영상 하나를 이 개수 안팎의 시간 창으로 나눕니다(영상 길이에 비례).
TARGET_WINDOW_COUNT = 60
# 짧은 영상에서 창이 너무 잘게 쪼개지지 않도록 하는 최소 창 길이(초)입니다.
MIN_WINDOW_SEC = 15.0
# 장 제목은 요점보다 주제를 잘 나타내므로 가중치를 더 줍니다.
TITLE_WEIGHT = 2
# 이 비율 이상의 장을 찾아야 정렬 결과를 적용합니다.
MIN_MATCHED_RATIO = 0.5
# 영상 끝의 장이 이 길이(초)보다 짧으면 앞 장에 합칩니다. 지난 실행 52건 실측: 마지막 "정리"
# 장은 1~39초였고, 내용 있는 마지막 장은 48초 이상이었습니다. 영상 길이 비율 기준은 긴 영상의
# 내용 있는 짧은 장(56분 영상의 57초 장)까지 합쳐 쓰지 않습니다.
SHORT_LAST_CHAPTER_SEC = 45.0
# 합칠 때 앞 장에 남길 요점·화면 메모 수 상한입니다(서버 강의 노트 상한과 같음).
MERGED_POINTS_LIMIT = 6
MERGED_SCREEN_NOTES_LIMIT = 4

_TOKEN_RUN = re.compile(r"[0-9A-Za-z가-힣]+")


def _bigrams(text: str) -> Counter:
    grams: Counter = Counter()
    for run in _TOKEN_RUN.findall(str(text or "").lower()):
        if len(run) < 2:
            continue
        grams.update(run[i : i + 2] for i in range(len(run) - 1))
    return grams


def _seconds(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def build_windows(segments: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """STT segment를 영상 길이에 비례하는 시간 창으로 묶습니다."""
    rows = []
    for segment in segments:
        start, end = _seconds(segment.get("start")), _seconds(segment.get("end"))
        text = str(segment.get("text") or "").strip()
        if start is None or not text:
            continue
        rows.append((start, max(start, end if end is not None else start), text))
    if not rows:
        return []
    rows.sort(key=lambda row: row[0])
    duration = rows[-1][1] - rows[0][0]
    target = max(MIN_WINDOW_SEC, duration / TARGET_WINDOW_COUNT)

    windows: list[dict[str, Any]] = []
    current: list[tuple[float, float, str]] = []
    for row in rows:
        current.append(row)
        if current[-1][1] - current[0][0] >= target:
            windows.append(_window(current))
            current = []
    if current:
        windows.append(_window(current))
    return windows


def _window(rows: list[tuple[float, float, str]]) -> dict[str, Any]:
    return {"start": rows[0][0], "end": rows[-1][1], "grams": _bigrams(" ".join(row[2] for row in rows))}


def _chapter_grams(chapter: Mapping[str, Any]) -> Counter:
    grams = Counter()
    for _ in range(TITLE_WEIGHT):
        grams.update(_bigrams(chapter.get("title", "")))
    for point in chapter.get("points") or []:
        grams.update(_bigrams(point))
    return grams


def _tfidf(grams: Counter, idf: Mapping[str, float]) -> dict[str, float]:
    vector = {gram: count * idf[gram] for gram, count in grams.items() if gram in idf}
    norm = math.sqrt(sum(value * value for value in vector.values()))
    return {gram: value / norm for gram, value in vector.items()} if norm else {}


def similarity_matrix(chapters: Sequence[Mapping[str, Any]], windows: Sequence[Mapping[str, Any]]) -> list[list[float]]:
    """장 × 창 코사인 유사도 행렬을 만듭니다(IDF는 창 기준)."""
    document_frequency: Counter = Counter()
    for window in windows:
        document_frequency.update(window["grams"].keys())
    total = len(windows)
    idf = {gram: math.log((total + 1) / (count + 1)) + 1.0 for gram, count in document_frequency.items()}
    window_vectors = [_tfidf(window["grams"], idf) for window in windows]
    matrix = []
    for chapter in chapters:
        chapter_vector = _tfidf(_chapter_grams(chapter), idf)
        matrix.append([
            sum(weight * vector.get(gram, 0.0) for gram, weight in chapter_vector.items())
            for vector in window_vectors
        ])
    return matrix


def _relative_scores(matrix: list[list[float]]) -> list[list[float]]:
    """창마다 장 평균을 빼서, 어느 장과도 비슷하지 않은 창이 결과를 흔들지 않게 합니다."""
    chapters, windows = len(matrix), len(matrix[0])
    scores = [[0.0] * windows for _ in range(chapters)]
    for w in range(windows):
        mean = sum(matrix[k][w] for k in range(chapters)) / chapters
        for k in range(chapters):
            scores[k][w] = matrix[k][w] - mean
    return scores


def segment_in_order(scores: list[list[float]]) -> list[tuple[int, int]]:
    """장 순서를 지키며 창을 연속 구간으로 나눠 상대 점수 합을 최대화합니다.

    Returns:
        장마다 ``(첫 창 index, 마지막 창 index)``입니다. 모든 장은 창을 1개 이상 맡습니다.
    """
    chapters, windows = len(scores), len(scores[0])
    prefix = [[0.0] * (windows + 1) for _ in range(chapters)]
    for k in range(chapters):
        for w in range(windows):
            prefix[k][w + 1] = prefix[k][w] + scores[k][w]

    negative = float("-inf")
    # best[k][w]: 장 0..k가 창 0..w-1을 나눠 맡을 때의 최댓값
    best = [[negative] * (windows + 1) for _ in range(chapters)]
    cut = [[0] * (windows + 1) for _ in range(chapters)]
    for w in range(1, windows + 1):
        best[0][w] = prefix[0][w]
    for k in range(1, chapters):
        for w in range(k + 1, windows + 1):
            for split in range(k, w):
                value = best[k - 1][split] + prefix[k][w] - prefix[k][split]
                if value > best[k][w]:
                    best[k][w], cut[k][w] = value, split

    ranges = []
    end = windows
    for k in range(chapters - 1, 0, -1):
        split = cut[k][end]
        ranges.append((split, end - 1))
        end = split
    ranges.append((0, end - 1))
    return list(reversed(ranges))


def align_chapters_to_stt(
    note: Mapping[str, Any],
    segments: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """강의 노트의 장 시간을 STT 타임스탬프에 맞춘 새 노트와 정렬 보고서를 반환합니다.

    Args:
        note: ``chapters``(title, points, start, end)를 가진 강의 노트입니다.
        segments: STT segment 목록(start, end, text)입니다.

    Returns:
        ``(새 노트, 보고서)``. 정렬을 적용하지 않으면 노트는 원본 복사본입니다.
        보고서의 ``applied``가 적용 여부, ``chapters``가 장별 원래/새 시간입니다.
    """
    aligned = copy.deepcopy(dict(note))
    chapters = aligned.get("chapters") or []
    report: dict[str, Any] = {"applied": False, "matched": 0, "total": len(chapters), "chapters": []}

    windows = build_windows(segments)
    if len(chapters) < 2 or len(windows) < len(chapters):
        report["reason"] = "장이 2개 미만이거나 STT 창이 장 수보다 적음"
        return aligned, report

    matrix = similarity_matrix(chapters, windows)
    scores = _relative_scores(matrix)
    ranges = segment_in_order(scores)

    matched = []
    for k, (first, last) in enumerate(ranges):
        wins = any(
            scores[k][w] > 0 and matrix[k][w] >= max(matrix[j][w] for j in range(len(chapters)))
            for w in range(first, last + 1)
        )
        matched.append(wins)
    report["matched"] = sum(matched)
    if report["matched"] < math.ceil(len(chapters) * MIN_MATCHED_RATIO):
        report["reason"] = "STT에서 찾은 장이 절반에 못 미쳐 LLM 시간을 그대로 둠"
        return aligned, report

    stt_end = windows[-1]["end"]
    new_times = []
    for k, (first, _last) in enumerate(ranges):
        start = windows[first]["start"]
        end = windows[ranges[k + 1][0]]["start"] if k + 1 < len(ranges) else stt_end
        new_times.append((round(start, 2), round(end, 2)))

    for k, chapter in enumerate(chapters):
        original = (_seconds(chapter.get("start")), _seconds(chapter.get("end")))
        start, end = new_times[k]
        source = "stt"
        if not matched[k]:
            # 찾지 못한 장은 이웃 장(새 시간)과 겹치지 않을 때만 LLM 시간을 유지합니다.
            lower = new_times[k - 1][1] if k > 0 else 0.0
            upper = new_times[k + 1][0] if k + 1 < len(new_times) else stt_end
            o_start, o_end = original
            if o_start is not None and lower <= o_start and (o_end or o_start) <= upper:
                start, end, source = o_start, o_end, "llm"
            else:
                source = "stt_gap"
        chapter["start"], chapter["end"] = start, end
        report["chapters"].append({
            "title": chapter.get("title"),
            "llm_start": original[0],
            "llm_end": original[1],
            "start": start,
            "end": end,
            "source": source,
        })
    report["applied"] = True
    return aligned, report


def tidy_chapter_timeline(note: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """장을 시작 시각 순서로 정렬하고, 비어 있거나 다음 장과 겹치는 끝 시각을 다음 장 시작으로 맞춥니다."""
    tidy = copy.deepcopy(dict(note))
    chapters = list(tidy.get("chapters") or [])
    warnings: list[str] = []
    order = sorted(range(len(chapters)), key=lambda i: (_seconds(chapters[i].get("start")) is None,
                                                         _seconds(chapters[i].get("start")) or 0.0, i))
    if order != list(range(len(chapters))):
        warnings.append("장 순서를 시작 시각 순서로 바꿈")
        chapters = [chapters[i] for i in order]
    for k, chapter in enumerate(chapters):
        nxt = _seconds(chapters[k + 1].get("start")) if k + 1 < len(chapters) else None
        start, end = _seconds(chapter.get("start")), _seconds(chapter.get("end"))
        if start is None or nxt is None:
            continue
        if end is None or end > nxt:
            if end is not None:
                warnings.append(f"'{chapter.get('title')}' 끝 시각이 다음 장과 겹쳐 다음 장 시작으로 맞춤")
            chapter["end"] = nxt
    tidy["chapters"] = chapters
    return tidy, warnings


def finalize_chapter_times(
    note: Mapping[str, Any],
    segments: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """최종 노트의 장 시간을 정리합니다.

    장 시간은 LLM이 STT 요약의 시각 표시를 보고 정한 값을 기본으로 씁니다. 시작 시각이 있는 장이
    절반에 못 미칠 때만 STT 원문 기반 정렬(``align_chapters_to_stt``)로 대신 채웁니다.
    """
    chapters = note.get("chapters") or []
    timed = sum(1 for chapter in chapters if _seconds(chapter.get("start")) is not None)
    report: dict[str, Any] = {"method": "llm_flow_times", "timed_chapters": timed, "total": len(chapters)}
    result = note
    if chapters and timed < math.ceil(len(chapters) * MIN_MATCHED_RATIO) and segments:
        result, alignment = align_chapters_to_stt(note, segments)
        report["alignment"] = alignment
        if alignment.get("applied"):
            report["method"] = "stt_alignment"
    result, warnings = tidy_chapter_timeline(result)
    result, merged = merge_short_last_chapter(result, _video_end(segments))
    warnings.extend(merged)
    report["warnings"] = warnings
    return result, report


def _video_end(segments: Sequence[Mapping[str, Any]] | None) -> float | None:
    ends = [end for end in (_seconds(segment.get("end")) for segment in segments or []) if end is not None]
    return max(ends) if ends else None


def merge_short_last_chapter(
    note: Mapping[str, Any],
    video_end: float | None,
) -> tuple[dict[str, Any], list[str]]:
    """영상 끝의 아주 짧은 장을 앞 장에 합칩니다.

    LLM이 강의 흐름의 마지막 항목 하나로 "정리" 장을 따로 만들면 15~40초짜리 장이 생깁니다.
    장 길이가 ``SHORT_LAST_CHAPTER_SEC``보다 짧으면
    앞 장의 끝을 늘리고, 앞 장에 없는 요점·화면 메모를 개수 상한 안에서 옮깁니다.
    영상 길이를 모르거나 장이 하나뿐이면 그대로 둡니다.
    """
    merged = copy.deepcopy(dict(note))
    chapters = list(merged.get("chapters") or [])
    if len(chapters) < 2 or video_end is None:
        return merged, []
    last, previous = chapters[-1], chapters[-2]
    start = _seconds(last.get("start"))
    if start is None or _seconds(previous.get("start")) is None:
        return merged, []
    end = _seconds(last.get("end"))
    length = (end if end is not None else video_end) - start
    if length >= SHORT_LAST_CHAPTER_SEC:
        return merged, []
    previous["end"] = last.get("end")
    for key, limit in (("points", MERGED_POINTS_LIMIT), ("screen_notes", MERGED_SCREEN_NOTES_LIMIT)):
        items = list(previous.get(key) or [])
        for item in last.get(key) or []:
            if len(items) >= limit:
                break
            if item not in items:
                items.append(item)
        previous[key] = items
    merged["chapters"] = chapters[:-1]
    return merged, [f"마지막 장 '{last.get('title')}'이(가) {int(length)}초로 짧아 앞 장에 합침"]
