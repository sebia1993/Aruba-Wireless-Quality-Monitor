"use strict";

const structureReasons = {
  NO_DASH_LINE_FOUND: "열 구분선을 찾을 수 없음",
  HEADER_MISMATCH: "필수 열 누락 또는 열 이름 불일치",
  LINE_WRAP_SUSPECTED: "머리글 또는 데이터 행 줄바꿈 의심",
  ZERO_DATA_ROWS: "합계에 해당하는 데이터 행 없음",
  PROMPT_TRUNCATION_SUSPECTED: "프롬프트 경계에서 응답이 끊긴 것으로 추정",
  SCHEMA_VALIDATION_FAILED: "유효한 레코드로 변환한 행 없음"
};

function cliStructureLines(info) {
  if (!info) return [];
  const lines = [];
  const count = value => value ?? "미확인";
  if (structureReasons[info.reason_code]) {
    lines.push(info.reason_code + " · " + structureReasons[info.reason_code]);
  }
  lines.push("수신 " + count(info.raw_bytes) + "바이트 · 전처리 전 → 후 줄 수 " +
             count(info.raw_line_count) + " → " + count(info.clean_line_count) + " · 최장 줄 " +
             count(info.raw_max_line_length) + " → " + count(info.clean_max_line_length) + "자");
  lines.push("페이지 표시 " + count(info.pager_count) + "회 · 서식 ANSI " + count(info.format_ansi_count) +
             "회 · 커서 이동 " + count(info.cursor_ansi_count) + "회");
  lines.push("비ASCII 문자 포함 " + count(info.non_ascii_line_count) + "줄 · 탭 포함 " +
             count(info.tab_line_count) + "줄");
  if (info.stage1) {
    const first = info.stage1;
    if (first.status === "not_applicable") {
      lines.push("1단계 · CPU 텍스트 응답에는 표 분리 미적용");
    } else if (first.status === "not_run") {
      lines.push("1단계 · 표 분리 미실행");
    } else {
      lines.push("1단계 · 표 분리 · 구분선 " + count(first.dash_block_count) + "개 · 추출 " +
                 count(first.raw_row_count) + "행 · 경계 보정 " + count(first.boundary_collision_count) + "회");
    }
    if (first.missing_columns.length) lines.push("누락된 필수 열 · " + first.missing_columns.join(", "));
  }
  if (info.columns.length) {
    lines.push("머리글 (" + info.segment_count + "열) · " + info.columns.join(" | "));
    lines.push("열 시작 위치 · " + info.dash_starts.join(", "));
    if (info.first_row.length) {
      lines.push("첫 행 · " + info.first_row.map((cell, i) =>
        info.columns[i] + " " + (cell.empty ? "빈 셀" : cell.length + "자 " + cell.pattern)).join(" | "));
    }
  }
  if (info.stage2) {
    const second = info.stage2;
    lines.push(second.status === "not_run" ? "2단계 · 필드 변환 미실행" :
      "2단계 · 필드 변환 · 유효 " + count(second.parsed_record_count) + "건 · 제외 " +
      count(second.dropped_row_count) + "행");
    for (const [reason, value] of Object.entries(second.drop_reasons)) {
      lines.push(reason + " · " + value + "행");
    }
  }
  if (info.block_layouts?.length > 1) {
    info.block_layouts.forEach((layout, i) => {
      lines.push("열 배치 " + (i + 1) + " · " +
        layout.columns.map((name, col) => name + " (" + layout.dash_starts[col] + ")").join(" | "));
    });
  }
  return lines;
}
