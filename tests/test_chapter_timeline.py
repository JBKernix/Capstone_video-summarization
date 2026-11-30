"""장 시간 정리(시간 표시된 강의 흐름 → 장 시간) 테스트입니다. 실제 강의가 아닌 합성 데이터만 씁니다."""
import json
from unittest.mock import MagicMock, patch

from modules.llm.chapter_alignment import (
    align_chapters_to_stt,
    finalize_chapter_times,
    tidy_chapter_timeline,
)
from modules.llm.claude_backend import ClaudeFinalClient
from modules.llm.lecture_note import flow_times_to_seconds
from scripts import run_final_summary
from scripts.run_final_summary import run_final_summary_step
from scripts.run_llm_summary import run_llm_summary_step


def chapter(title, start, end=None, points=("설명",)):
    return {"title": title, "start": start, "end": end, "points": list(points), "screen_notes": []}


def test_flow_times_become_seconds_and_are_collected():
    text, times = flow_times_to_seconds("- [00:05] 도입\n- [12:30] 본론\n- [1:02:03] 정리\n- [3:75] 잘못된 표시")
    assert text == "- [5] 도입\n- [750] 본론\n- [3723] 정리\n- [3:75] 잘못된 표시"
    assert times == [5.0, 750.0, 3723.0]


def test_tidy_sorts_chapters_and_fills_or_trims_end_times():
    note = {"chapters": [chapter("둘", 300, 900), chapter("하나", 0), chapter("셋", 600, None)]}
    tidy, warnings = tidy_chapter_timeline(note)
    assert [c["title"] for c in tidy["chapters"]] == ["하나", "둘", "셋"]
    assert [(c["start"], c["end"]) for c in tidy["chapters"]] == [(0, 300), (300, 600), (600, None)]
    assert any("순서" in w for w in warnings) and any("겹쳐" in w for w in warnings)
    assert note["chapters"][0]["title"] == "둘"  # 원본은 바꾸지 않습니다.


def synthetic_lecture():
    topics = ["광합성 엽록체 빛에너지", "세포호흡 미토콘드리아 포도당", "유전자 염색체 단백질합성"]
    return [{"start": float(i * 10), "end": float(i * 10 + 9), "text": f"{topics[i // 20]} 설명 {i}"}
            for i in range(60)]


def test_finalize_keeps_llm_flow_times_when_most_chapters_have_them():
    note = {"chapters": [chapter("광합성", 0), chapter("세포호흡", 200), chapter("유전자", None)]}
    result, report = finalize_chapter_times(note, synthetic_lecture())
    assert report["method"] == "llm_flow_times"
    assert [c["start"] for c in result["chapters"]] == [0, 200, None]


def test_finalize_falls_back_to_stt_alignment_when_times_are_missing():
    note = {"chapters": [chapter("광합성 엽록체", None, points=["빛에너지"]),
                         chapter("세포호흡 미토콘드리아", None, points=["포도당"]),
                         chapter("유전자 염색체", None, points=["단백질합성"])]}
    result, report = finalize_chapter_times(note, synthetic_lecture())
    assert report["method"] == "stt_alignment"
    starts = [c["start"] for c in result["chapters"]]
    assert starts[0] == 0 and 150 <= starts[1] <= 250 and 350 <= starts[2] <= 450


def test_alignment_leaves_note_unchanged_when_chapters_cannot_be_found():
    note = {"chapters": [chapter("우주", 5), chapter("항공", 50)]}
    lecture = [{"start": float(i), "end": float(i) + 1, "text": "같은 문장 반복"} for i in range(0, 600, 5)]
    result, report = align_chapters_to_stt(note, lecture)
    assert report["applied"] is False
    assert [c["start"] for c in result["chapters"]] == [5, 50]


def claude_reply(answer):
    response = MagicMock(status_code=200)
    response.json.return_value = {"stop_reason": "tool_use", "usage": {},
                                  "content": [{"type": "tool_use", "name": "submit_result", "input": answer}]}
    return response


def test_final_step_sends_flow_seconds_and_tidies_chapters(tmp_path, monkeypatch):
    stt = tmp_path / "stt_summary_result.json"
    stt.write_text(json.dumps({"summary": "### 강의 흐름\n- [00:00] 도입\n- [05:00] 본론"}, ensure_ascii=False),
                   encoding="utf-8")
    vlm = tmp_path / "vlm_summary_result.json"
    vlm.write_text(json.dumps({"results": [{"timestamp": 1.0, "vlm_summary": "화면"}]}), encoding="utf-8")
    answer = {"title": "강의", "key_points": [], "terms": [], "visuals": [], "conclusion": [], "emphasis": [],
              "notices": [], "chapters": [chapter("본론", 300), chapter("도입", 0, 400)],
              "classification": {"category": "OTHER", "confidence": 0.5, "reason": "테스트", "tags": []}}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-secret")
    monkeypatch.setattr(run_final_summary, "get_summary_client", lambda stage: ClaudeFinalClient("haiku"))
    with patch("requests.post", return_value=claude_reply(answer)) as post:
        _, json_path = run_final_summary_step(stt, vlm, tmp_path / "final" / "final_summary.txt")

    prompt = post.call_args.kwargs["json"]["messages"][0]["content"][0]["text"]
    assert "- [0] 도입\n- [300] 본론" in prompt
    assert "강의 흐름' 항목을 시간 순서대로" in prompt
    result = json.loads(json_path.read_text(encoding="utf-8"))
    assert [(c["title"], c["start"], c["end"]) for c in result["lecture_note"]["chapters"]] == [
        ("도입", 0, 300), ("본론", 300, None)]
    assert "### 1. 도입" in result["summary"]
    assert result["chapter_timeline"]["method"] == "llm_flow_times"


def test_summary_level_reaches_the_summary_clients(tmp_path):
    stt_json = tmp_path / "stt_result.json"
    stt_json.write_text(json.dumps({"segments": []}), encoding="utf-8")
    client = MagicMock()
    client.summarize_stt_file_result.return_value = {"summary": "요약", "important_segments": []}
    with patch("scripts.run_llm_summary.get_summary_client", return_value=client):
        run_llm_summary_step(stt_json, tmp_path / "llm" / "stt_summary.txt", summary_level="detailed")
    client.summarize_stt_file_result.assert_called_once_with(stt_json_path=stt_json, summary_level="detailed")

    final_client = MagicMock()
    final_client.summarize_files_result.return_value = {"summary": "노트"}
    with patch("scripts.run_final_summary.get_summary_client", return_value=final_client):
        run_final_summary_step(stt_json, stt_json, tmp_path / "final.txt", summary_level="detailed")
    assert final_client.summarize_files_result.call_args.kwargs["summary_level"] == "detailed"


def test_short_last_chapter_is_merged_into_previous():
    from modules.llm.chapter_alignment import merge_short_last_chapter

    segments = [{"start": 0.0, "end": 2132.0, "text": "강의"}]  # 마지막 장 18초 < 45초
    note = {"chapters": [chapter("본론", 0, 1700, points=("가", "나")),
                         chapter("종합", 1700, 2114, points=("다",)),
                         chapter("강의 종료", 2114, None, points=("다", "라"))]}
    result, report = finalize_chapter_times(note, segments)
    assert [(c["title"], c["start"], c["end"]) for c in result["chapters"]] == [("본론", 0, 1700), ("종합", 1700, None)]
    assert result["chapters"][-1]["points"] == ["다", "라"]  # 겹치는 요점은 한 번만 옮깁니다.
    assert any("앞 장에 합침" in w for w in report["warnings"])
    # 내용 있는 마지막 장(60초 이상)과 영상 길이를 모를 때는 그대로 둡니다.
    long_end = {"chapters": [chapter("본론", 0, 600), chapter("정리", 600, None)]}
    assert len(merge_short_last_chapter(long_end, 662.0)[0]["chapters"]) == 2
    assert len(merge_short_last_chapter(note, None)[0]["chapters"]) == 3


def test_merged_chapter_respects_point_limit():
    from modules.llm.chapter_alignment import MERGED_POINTS_LIMIT, merge_short_last_chapter

    full = [f"요점{i}" for i in range(MERGED_POINTS_LIMIT)]
    note = {"chapters": [chapter("본론", 0, 600, points=full), chapter("끝", 600, None, points=("추가",))]}
    merged, _ = merge_short_last_chapter(note, 620.0)
    assert merged["chapters"] == [{**chapter("본론", 0, None, points=full)}]
