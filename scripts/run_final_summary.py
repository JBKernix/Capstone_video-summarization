from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT_ROOT))

from modules.llm.backends import add_backend_arguments, get_summary_client, options_from_args, use_backend

from modules.common import (  # noqa: E402
    DEFAULT_RUN_DIR_RELATIVE_PATH,
    load_json,
    project_path,
    run_path,
    save_json,
)
from modules.llm.category import (  # noqa: E402
    default_classification,
    format_video_info,
    normalize_classification,
)
from modules.llm.chapter_alignment import finalize_chapter_times  # noqa: E402
from modules.llm.final_summarizer_client import GPUFinalSummaryClient  # noqa: E402
from modules.llm.lecture_note import render_note_markdown  # noqa: E402
from modules.llm.summary_levels import (  # noqa: E402
    DEFAULT_SUMMARY_LEVEL,
    SUMMARY_LEVELS,
)
from scripts.run_llm_summary import (  # noqa: E402
    DEFAULT_LLM_SUMMARY_JSON_RELATIVE_PATH,
)
from scripts.run_vlm_summary import (  # noqa: E402
    DEFAULT_VLM_SUMMARY_JSON_RELATIVE_PATH,
)

DEFAULT_FINAL_SUMMARY_RELATIVE_PATH = Path("final") / "final_summary.txt"
DEFAULT_FINAL_SUMMARY_JSON_RELATIVE_PATH = Path("final") / "final_summary_result.json"


def run_final_summary_step(
    stt_summary_json_path: str | Path,
    vlm_summary_json_path: str | Path,
    output_path: str | Path,
    output_json_path: str | Path | None = None,
    summary_level: str = DEFAULT_SUMMARY_LEVEL,
    video_context: dict | None = None,
    stt_json_path: str | Path | None = None,
) -> tuple[Path, Path]:
    """``video_context``(제목·채널·설명)는 최종 요약 요청에 함께 넣어 카테고리 분류에 참고합니다.

    강의 노트가 있으면 장 시간을 시간 순서로 정리하고, 시간이 대부분 비어 있으면
    ``stt_json_path``의 STT 원문으로 장 시간을 채웁니다(``finalize_chapter_times``).
    """
    output_path = Path(output_path)
    output_json_path = Path(output_json_path or output_path.with_name("final_summary_result.json"))

    client = get_summary_client("final")
    result = client.summarize_files_result(
        stt_summary_json_path=stt_summary_json_path,
        vlm_summary_json_path=vlm_summary_json_path,
        summary_level=summary_level,
        video_info=format_video_info(video_context),
    )
    note = result.get("lecture_note")
    if isinstance(note, dict) and note.get("chapters"):
        segments = load_json(stt_json_path).get("segments") if stt_json_path else None
        note, timeline = finalize_chapter_times(note, segments)
        markdown = render_note_markdown(note)
        result = {**result, "lecture_note": note, "summary": markdown, "chapter_timeline": timeline}
        if "final_summary" in result:
            result["final_summary"] = markdown

    result = {
        "source": {
            "stt_summary_json_path": Path(stt_summary_json_path).as_posix(),
            "vlm_summary_json_path": Path(vlm_summary_json_path).as_posix(),
        },
        **result,
        # 분류 결과가 없거나 잘못되어도 요약은 그대로 저장하고 미분류(OTHER/NEEDS_REVIEW)로 둡니다.
        "classification": normalize_classification(result.get("classification")),
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(result["summary"], encoding="utf-8")

    save_json(result, output_json_path)
    return output_path, output_json_path


def write_stt_only_final_summary_step(
    stt_summary_json_path: str | Path,
    output_path: str | Path,
    output_json_path: str | Path | None = None,
) -> tuple[Path, Path]:
    """명시적인 --skip-ocr/--skip-vlm 옵션으로 VLM 요약이 없을 때 STT 요약을 최종 요약 대신 사용합니다.

    서버에 최종 요약 병합 요청을 보내지 않으므로 네트워크 호출과 LLM 생성이 줄어
    선택한 단계 생략 옵션을 반영합니다.
    """
    stt_summary_json_path = Path(stt_summary_json_path)
    output_path = Path(output_path)
    output_json_path = Path(output_json_path or output_path.with_name("final_summary_result.json"))

    stt_result = load_json(stt_summary_json_path)
    summary_text = str(stt_result.get("summary", "")).strip()
    if not summary_text:
        raise ValueError(f"STT 요약 내용이 비어 있습니다: {stt_summary_json_path}")

    result = {
        "source": {
            "stt_summary_json_path": stt_summary_json_path.as_posix(),
            "vlm_summary_json_path": None,
            "mode": "stt_only",
        },
        "summary": summary_text,
        # 최종 요약 LLM을 부르지 않으므로 분류 결과가 없습니다.
        "classification": default_classification("최종 요약 단계를 건너뜀"),
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(summary_text, encoding="utf-8")

    save_json(result, output_json_path)
    return output_path, output_json_path


def parse_args() -> argparse.Namespace:
    run_dir = project_path(PROJECT_ROOT, DEFAULT_RUN_DIR_RELATIVE_PATH)

    parser = argparse.ArgumentParser(
        description="Request final summary from STT and VLM summary outputs."
    )
    parser.add_argument(
        "--stt-summary-json",
        default=str(run_path(run_dir, DEFAULT_LLM_SUMMARY_JSON_RELATIVE_PATH)),
        help="Path to the STT summary result JSON file.",
    )
    parser.add_argument(
        "--vlm-summary-json",
        default=str(run_path(run_dir, DEFAULT_VLM_SUMMARY_JSON_RELATIVE_PATH)),
        help="Path to the VLM summary result JSON file.",
    )
    parser.add_argument(
        "--output",
        default=str(run_path(run_dir, DEFAULT_FINAL_SUMMARY_RELATIVE_PATH)),
        help="Path to save the final summary text.",
    )
    parser.add_argument(
        "--output-json",
        default=str(run_path(run_dir, DEFAULT_FINAL_SUMMARY_JSON_RELATIVE_PATH)),
        help="Path to save the full final summary result JSON.",
    )
    parser.add_argument(
        "--summary-level",
        choices=SUMMARY_LEVELS,
        default=DEFAULT_SUMMARY_LEVEL,
        help="호환 옵션입니다. 단독 요약 단계는 항상 동일한 standard 정책을 사용합니다.",
    )
    add_backend_arguments(parser)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    with use_backend(options_from_args(args)):
        output_path, output_json_path = run_final_summary_step(
            stt_summary_json_path=args.stt_summary_json,
            vlm_summary_json_path=args.vlm_summary_json,
            output_path=args.output,
            output_json_path=args.output_json,
            summary_level=args.summary_level,
        )
    print(f"Final summary saved: {output_path}")
    print(f"Final summary JSON saved: {output_json_path}")


if __name__ == "__main__":
    main()
