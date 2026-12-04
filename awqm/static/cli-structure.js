"use strict";

const structureReasons = {
  CAPTURE_INCOMPLETE: "응답 완결성 미확인",
  AMBIGUOUS_TABLE_BLOCKS: "표 블록 연결 근거 부족",
  AMBIGUOUS_COLUMN_BOUNDARY: "열 경계 불명확",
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
    if ("full_response_footer_count" in first) {
      const totalLines=first.full_response_footer_count;
      lines.push("전체 응답에서 찾은 합계 줄 · " + (totalLines == null ? "미확인" : totalLines + "개"));
    }
    if (Number.isInteger(first.stopped_header_number) && first.stopped_header_number > 0) {
      lines.push(first.stopped_header_number + "번째 머리글에서 파싱 중단");
    }
    if (first.missing_columns.length) lines.push("누락된 필수 열 · " + first.missing_columns.join(", "));
  }
  if (info.columns.length) {
    lines.push("머리글 (" + info.segment_count + "열) · " + info.columns.join(" | "));
    if (info.unknown_header_count) lines.push("미등록 열 " + info.unknown_header_count + "개");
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
  for (const [reason, value] of Object.entries(info.stage2?.optional_null_reasons || {})) {
    lines.push(reason + " · " + value + "개");
  }
  if (info.trace) {
    const t = info.trace;
    const stages = {unconfirmed:"미확정", receive:"수신", normalization:"정규화", table:"표 분리", conversion:"필드 변환"};
    lines.push("첫 불일치 단계 · " + (stages[t.first_mismatch] || "미확정"));
    lines.push("기대 " + count(t.expected_rows) + " · 분리 " + count(t.separated_rows) +
               " · 변환 " + count(t.converted_rows) + " · 저장 " + count(t.stored_rows) +
               " · 전체 표시 대상 " + count(t.projected_rows) + " · 현재 페이지 행 " + count(t.displayed_rows));
  }
  return lines;
}
