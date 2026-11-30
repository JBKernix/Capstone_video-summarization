from __future__ import annotations

# User presets pick the Whisper model. Summarizers use the standard policy except
# for "detailed", which also applies the GPU server's detailed summary preset.
SUMMARY_LEVELS = ("simple", "standard", "detailed")
DEFAULT_SUMMARY_LEVEL = "standard"
SUMMARY_LEVEL_LABELS = {"simple": "간단", "standard": "기본", "detailed": "상세"}
SUMMARY_LEVEL_STT_MODELS = {"simple": "small", "standard": "medium", "detailed": "large"}
SUMMARY_LEVEL_CAPTIONS = {
    "simple": "Whisper small · 빠른 음성 인식. OCR·화면 분석도 함께 실행합니다.",
    "standard": "Whisper medium · 음성 인식 속도와 정확도의 균형을 고려한 선택입니다.",
    "detailed": "Whisper large · 가장 큰 음성 인식 모델과 더 자세한 요약 설정을 사용합니다. 처리 시간이 늘어날 수 있습니다.",
}


def summarizer_level(summary_level: str | None) -> str:
    """요약 단계(STT·VLM·최종)에 전달할 프리셋을 고릅니다.

    simple 프리셋은 최종 노트 JSON이 잘릴 수 있어 쓰지 않고 standard로 대체합니다.
    detailed만 GPU 서버의 상세 요약 프리셋을 그대로 적용합니다.
    """
    return "detailed" if summary_level == "detailed" else DEFAULT_SUMMARY_LEVEL
