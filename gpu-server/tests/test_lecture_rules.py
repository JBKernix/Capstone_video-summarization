import json

import pytest

try:
    # 서비스 모듈은 모델 로더(transformers)를 함께 불러옵니다. 앱 환경처럼 없으면 건너뜁니다.
    from services.final_service import normalize_lecture_note, render_note_markdown
    from services.llm_service import LLMService, strip_char_count
except ImportError:
    LLMService = None

pytestmark = pytest.mark.skipif(LLMService is None, reason="transformers가 있는 서버 환경에서 실행")
CHAPTER = {"title": "개요", "start": 0, "end": 60, "points": ["설명"], "screen_notes": []}


class FakeLoader:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def generate(self, prompt, max_new_tokens):
        self.prompts.append(prompt)
        return self.answer


def test_stt_summary_separates_emphasis_and_drops_char_count():
    loader = FakeLoader("## 강의 요약\n### 강조 사항\n- 시험에 나온다\n### 공지\n- 없음\n(총 1198자)")
    summary = LLMService(loader=loader).summarize_stt("강의 내용")
    assert summary.endswith("- 없음")
    assert "### 강조 사항\n" in loader.prompts[0] and "### 공지\n" in loader.prompts[0]
    assert "글자 수는 출력하지 않기" in loader.prompts[0]
    assert strip_char_count("- 100자 이내로 요약") == "- 100자 이내로 요약"


def test_visuals_keep_board_and_drop_non_material():
    note, _ = normalize_lecture_note({"chapters": [CHAPTER], "visuals": [
        {"type": "판서", "title": "제1법칙", "start": 10, "end": None, "content": ["Q = W + ΔU"], "meaning": ""},
        {"type": "기타", "title": "방송 로고", "start": 20, "end": None, "content": ["YTN"], "meaning": ""},
    ]}, known_times=[0, 60])
    assert [(v["type"], v["title"]) for v in note["visuals"]] == [("판서", "제1법칙")]


def test_emphasis_is_separated_from_notices():
    note, _ = normalize_lecture_note({"chapters": [CHAPTER], "emphasis": ["꼭 기억하라: 열은 고온→저온"],
                                      "notices": ["시험에 나온다: 부호 규칙", "중간시험은 다음 주 화요일"]})
    assert note["emphasis"] == ["꼭 기억하라: 열은 고온→저온", "시험에 나온다: 부호 규칙"]
    assert note["notices"] == ["중간시험은 다음 주 화요일"]
    assert "## 강조 사항" in render_note_markdown(note)


def test_final_note_asks_for_category_and_passes_it_through():
    from threading import Lock
    from types import SimpleNamespace

    from services.final_service import FinalService

    answer = {"title": "명장면", "chapters": [CHAPTER], "classification": {
        "category": "CULTURE_ENTERTAINMENT", "confidence": 0.9, "reason": "드라마 명장면", "tags": ["드라마"]}}
    loader = FakeLoader(json.dumps(answer, ensure_ascii=False))
    service = FinalService(llm_service=SimpleNamespace(loader=loader, _generation_lock=Lock()))
    result = service.summarize_final_note(stt_text="응급 수술 장면", vlm_text="화면",
                                          video_info="- 제목: 낭만닥터 김사부 명장면")
    prompt = loader.prompts[0]
    assert "- 제목: 낭만닥터 김사부 명장면" in prompt and "CULTURE_ENTERTAINMENT" in prompt
    assert "{category_guide}" not in prompt and "{video_section}" not in prompt
    # 검증은 앱에서 하므로 서버는 모델 답을 그대로 넘깁니다. 노트 JSON에는 섞지 않습니다.
    assert result["classification"]["category"] == "CULTURE_ENTERTAINMENT"
    assert "classification" not in result["lecture_note"]


def test_final_note_without_category_still_succeeds():
    from threading import Lock
    from types import SimpleNamespace

    from services.final_service import FinalService

    loader = FakeLoader(json.dumps({"title": "강의", "chapters": [CHAPTER]}, ensure_ascii=False))
    service = FinalService(llm_service=SimpleNamespace(loader=loader, _generation_lock=Lock()))
    result = service.summarize_final_note(stt_text="강의", vlm_text="화면")
    assert result["format"] == "json" and result["classification"] is None
    assert "(영상 정보 없음)" in loader.prompts[0]


def test_final_prompt_uses_flow_times_in_seconds_for_chapters():
    from threading import Lock
    from types import SimpleNamespace

    from services.final_service import FinalService, flow_times_to_seconds

    assert flow_times_to_seconds("- [01:05] 개념")[0] == "- [65] 개념"
    stt_json = {"summary": "### 강의 흐름\n- [00:00] 도입\n- [10:00] 본론\n- [20:00] 정리", "important_segments": []}
    answer = {"title": "강의", "chapters": [dict(CHAPTER, start=1200, end=None)]}
    loader = FakeLoader(json.dumps(answer, ensure_ascii=False))
    service = FinalService(llm_service=SimpleNamespace(loader=loader, _generation_lock=Lock()))
    result = service.summarize_final_note(stt_json=stt_json, vlm_text="화면")
    prompt = loader.prompts[0]
    assert "- [0] 도입\n- [600] 본론\n- [1200] 정리" in prompt
    assert "{chapter_rules}" not in prompt and "강의 흐름' 항목을 시간 순서대로" in prompt
    # 강의 흐름 시각도 입력 시간으로 인정해, 그 범위 안의 장 시작(1200초)을 버리지 않습니다.
    assert result["lecture_note"]["chapters"][0]["start"] == 1200


def test_latex_backslashes_in_note_json_are_kept_as_text():
    from services.final_service import NOTE_PROMPT, extract_json_object

    raw = r'{"a": "\int dz/z = 2\pi i", "b": "\frac{1}{2} \theta \nabla", "c": "줄\n바꿈 \"인용\" é \\", "d": "\t탭"}'
    data = extract_json_object(raw)
    assert data["a"] == r"\int dz/z = 2\pi i"
    assert data["b"] == r"\frac{1}{2} \theta \nabla"
    # 문법상 맞는 이스케이프는 원래 뜻대로 읽습니다.
    assert data["c"] == '줄\n바꿈 "인용" é \\'
    assert data["d"] == "\t탭"
    assert "수식은 역슬래시" in NOTE_PROMPT


def test_truncated_note_keeps_chapters_and_classification():
    from threading import Lock
    from types import SimpleNamespace

    from services.final_service import NOTE_PROMPT, PROMPT_MAX_VISUALS, FinalService

    # 화면 자료는 JSON 맨 끝에 두어, 출력이 잘려도 장과 분류가 먼저 완성되게 합니다.
    structure = NOTE_PROMPT.split("[출력 규칙]")[1]
    assert structure.index('"classification"') < structure.index('"visuals"')
    assert structure.index('"chapters"') < structure.index('"visuals"')
    answer = json.dumps({"title": "수식 강의", "chapters": [CHAPTER], "classification": {
        "category": "SCIENCE_ENGINEERING", "confidence": 0.9, "reason": "수학", "tags": ["수학"]},
        "visuals": [{"type": "수식", "title": "코시 정리", "start": 10, "end": 20, "content": ["∮ f dz = 0"],
                     "meaning": "적분이 0"}]}, ensure_ascii=False)
    cut = answer.index('"meaning"') + 12  # 마지막 화면 자료 중간에서 출력이 끊긴 상황
    loader = FakeLoader(answer[:cut])
    service = FinalService(llm_service=SimpleNamespace(loader=loader, _generation_lock=Lock()))
    result = service.summarize_final_note(stt_text="강의", vlm_text="화면")
    assert f"최대 {PROMPT_MAX_VISUALS}개" in loader.prompts[0]
    assert result["format"] == "json" and len(loader.prompts) == 1
    assert result["lecture_note"]["chapters"][0]["title"] == "개요"
    assert result["classification"]["category"] == "SCIENCE_ENGINEERING"
    assert any("잘려" in warning for warning in result["warnings"])
    assert "_truncated" not in result["lecture_note"]


def test_closed_but_malformed_json_is_not_salvaged():
    from services.final_service import extract_json_object

    # 끝까지 닫혔는데 읽지 못하는 출력은 잘림이 아니므로 복구하지 않고 오류로 둡니다.
    with pytest.raises(ValueError):
        extract_json_object('{"title": "제목" "chapters": []}')
